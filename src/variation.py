"""规则变招：只处理规则明确的“单方长将”。

规则背景（《象棋竞赛规则 2020》）：
- 双方着法循环反复达三次才进入待判局面（23.1）；
- 单方长将不允许，其他待判局面需要先区分禁止着法/允许着法（25、26条）；
- 本模块只自动处理“我方连续将军形成循环”这一种明确情形；
  普通重复局面、长捉、长杀、联合捉子等复杂棋例不擅自判罚，保持引擎最佳着。

因此触发条件不是“同一局面第 2 次出现”，而是：
- 同一 (FEN, 执子) 至少出现 4 次（首局面 + 3 个完整循环）；
- 最近三个循环的决策局面/我方走法序列一致；
- 循环中我方每一步都将军，且对方没有反将。

放行替代着时只排除“继续将军且不是必胜将杀”的候选；不会因为
“历史出现过这个 FEN”就排除好棋。
"""
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .auto_player import (INITIAL_BOARD_FEN, board_after_move,
                          board_to_fen)
from .xiangqi_rules import is_in_check, opponent_side

# 同一局面出现次数（含首次）。4 次 = 首局面 + 3 个完整循环。
VARIATION_THRESHOLD_RANGE = (4, 10)
DEFAULT_VARIATION_THRESHOLD = 4
DEFAULT_VARIATION_MULTIPV = 4
DEFAULT_VARIATION_MAX_SCORE_LOSS_CP = 100


@dataclass(frozen=True)
class VariationPlan:
    """一次我方决策局面的变招判定结果。"""

    fen: str
    side: Optional[str]
    occurrence: int
    should_vary: bool
    new_arrival: bool
    used_moves: Tuple[str, ...] = ()
    history_reset: bool = False
    reason: str = ''
    cycle_length: int = 0


class VariationTracker:
    """保存整局局面历史，判断是否构成“我方单方长将”循环。"""

    def __init__(self, threshold: int = DEFAULT_VARIATION_THRESHOLD):
        self.threshold = _clamp_threshold(threshold)
        self.reset()

    def reset(self) -> None:
        """新局/停止/重新开始分析时清空全部历史。"""
        self._records: List[dict] = []
        self._counts: Dict[Tuple[str, Optional[str]], int] = {}
        self._key_indices: Dict[Tuple[str, Optional[str]], List[int]] = {}
        self._used_moves: Dict[Tuple[str, Optional[str]], Set[str]] = {}
        self._last_key: Optional[Tuple[str, Optional[str]]] = None
        self._at_game_start = False
        self._undo_resets = 0
        self._last_reason = ''

    def mark_initial_arrival(self) -> bool:
        """检测到标准初始局面时调用；同一局开局阶段重复调用不会反复清空。

        Returns:
            bool: 本次是否真正按新局清空了历史。
        """
        if self._at_game_start:
            return False
        self.reset()
        self._at_game_start = True
        return True

    def _long_check_cycle(self, key, threshold: int):
        """判断该局面是否形成“我方单方长将”的三轮循环。"""
        occurrences = self._key_indices.get(key, [])
        if len(occurrences) < threshold:
            return False, '', 0
        selected = occurrences[-threshold:]
        segments = []
        for start, end in zip(selected, selected[1:]):
            cycle_records = self._records[start:end]
            if not cycle_records:
                return False, 'not_long_check', 0
            moves = tuple(record.get('move') for record in cycle_records)
            keys = tuple(record.get('key') for record in cycle_records)
            if any(move is None for move in moves):
                return False, 'not_long_check', 0
            segments.append((keys, moves))
        # 三个循环必须重复同一组决策局面和我方走法，不能只是“以前来过”。
        if any(segment != segments[0] for segment in segments[1:]):
            return False, 'not_long_check', 0
        # 我方循环中的每一步都必须是将军。
        for start, end in zip(selected, selected[1:]):
            for record in self._records[start:end]:
                if record.get('move_gives_check') is not True:
                    return False, 'not_long_check', 0
        # 对方不能连续反将；否则可能是双方长将，不能单方面判我方变着。
        for record in self._records[selected[0]:selected[-1] + 1]:
            if record.get('our_in_check') is not False:
                return False, 'not_long_check', 0
        cycle_length = selected[1] - selected[0]
        return True, 'long_check', cycle_length

    def begin_position(self, fen: str, side: Optional[str],
                       threshold: Optional[int] = None,
                       board=None) -> VariationPlan:
        """记录一次我方稳定决策局面（同一局面连续稳定帧只计一次到达）。"""
        threshold = (
            self.threshold if threshold is None
            else _clamp_threshold(threshold))
        if not fen:
            return VariationPlan('', side, 0, False, False)
        if fen != INITIAL_BOARD_FEN:
            self._at_game_start = False
        key = (fen, side)
        new_arrival = key != self._last_key
        history_reset = False
        if new_arrival and self._records and key == self._records[-1]['key']:
            # 回到上一次决策局面：正常走子后不可能由对手一步恢复同一
            # 棋盘（我方棋子不会回到原位），因此按悔棋处理，清空局面历史。
            undo_count = self._undo_resets + 1
            self.reset()
            self._undo_resets = undo_count
            self._at_game_start = False
            history_reset = True
            new_arrival = True

        if new_arrival:
            our_in_check = None
            if board is not None and side in ('red', 'black'):
                try:
                    our_in_check = is_in_check(board, side)
                except (TypeError, IndexError, ValueError):
                    our_in_check = None
            self._records.append({
                'key': key,
                'our_in_check': our_in_check,
                'move': None,
                'move_gives_check': None,
            })
            record_index = len(self._records) - 1
            self._key_indices.setdefault(key, []).append(record_index)
            self._counts[key] = self._counts.get(key, 0) + 1
            self._last_key = key

        used = tuple(sorted(self._used_moves.get(key, ())))
        occurrence = self._counts.get(key, 0)
        should_vary = False
        reason = ''
        cycle_length = 0
        if new_arrival and occurrence >= threshold:
            should_vary, reason, cycle_length = self._long_check_cycle(
                key, threshold)
        self._last_reason = reason
        return VariationPlan(
            fen=fen, side=side, occurrence=occurrence,
            should_vary=should_vary, new_arrival=new_arrival,
            used_moves=used, history_reset=history_reset,
            reason=reason, cycle_length=cycle_length)

    def record_move(self, fen: str, side: Optional[str], move: str,
                    board=None) -> bool:
        """记录我方实际点击的走法，并标记该步是否将军。"""
        if not fen or not isinstance(move, str) or len(move) < 4:
            return False
        try:
            record = self._records[-1]
        except IndexError:
            return False
        if record.get('key') != (fen, side) or record.get('move') is not None:
            return False
        self._used_moves.setdefault((fen, side), set()).add(move)
        record['move'] = move
        if board is not None:
            after = board_after_move(board, move)
            opponent = opponent_side(side)
            if after is not None and opponent is not None:
                record['move_gives_check'] = is_in_check(after, opponent)
        # 本次点击后局面已经推进，下一次回到同一局面应算新的到达
        self._last_key = None
        self._at_game_start = False
        return True

    def snapshot(self) -> dict:
        """诊断用摘要（不包含整局 FEN 列表，避免日志过大）。"""
        counts = list(self._counts.values())
        return {
            'positions': len(self._counts),
            'repeated_positions': sum(1 for count in counts if count >= 2),
            'max_occurrence': max(counts) if counts else 0,
            'used_moves': sum(len(moves) for moves in self._used_moves.values()),
            'at_game_start': self._at_game_start,
            'undo_resets': self._undo_resets,
            'last_reason': self._last_reason,
        }


def _clamp_threshold(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = DEFAULT_VARIATION_THRESHOLD
    low, high = VARIATION_THRESHOLD_RANGE
    return max(low, min(high, number))


def _is_winning_mate_score(score) -> bool:
    """引擎返回的 MateInN 是否表示我方可以强制将杀。"""
    if not isinstance(score, str):
        return False
    text = score.strip().lower()
    if not text.startswith('matein'):
        return False
    try:
        return int(text[len('matein'):]) > 0
    except ValueError:
        return False


def score_to_centipawns(score) -> Optional[float]:
    """把引擎评分换算成可按大小比较的 centipawn 数值。

    普通评分从“分”换算为 centipawn（100 = 1.00 分）；MateInN 按必胜/必败
    量级处理，使任何将杀优先于普通评分，同时更短的正向将杀更优。
    """
    if isinstance(score, bool):
        return None
    if isinstance(score, (int, float)):
        return float(score) * 100.0
    if not isinstance(score, str):
        return None
    text = score.strip().lower()
    if not text.startswith('matein'):
        return None
    try:
        moves = int(text[len('matein'):])
    except ValueError:
        return None
    if moves > 0:
        return 100000.0 - min(moves, 999) * 100.0
    if moves < 0:
        return -100000.0 + min(abs(moves), 999) * 100.0
    return 0.0


def filter_long_check_candidates(candidates: Sequence, board,
                                 our_side: str, *,
                                 max_score_loss_cp=None,
                                 original_best_move: Optional[str] = None,
                                 original_score=None):
    """过滤长将变招候选：返回 (可用候选, 被排除候选)。

    只排除“继续将军且不是必胜将杀”的候选，不按历史已走/历史局面排除。
    传入 max_score_loss_cp/original_score 时，还排除相对原最佳评分下降
    超过上限的候选；没有可比评分时不替用户选择未知质量的替代着。
    没有棋盘或无法计算走子结果时保守排除，避免没有证据就自动换步。
    """
    allowed: List[dict] = []
    rejected: List[dict] = []
    seen_moves = set()
    opponent = opponent_side(our_side)
    enforce_score_limit = max_score_loss_cp is not None
    try:
        score_limit = float(max_score_loss_cp) if enforce_score_limit else None
    except (TypeError, ValueError):
        score_limit = None
        enforce_score_limit = False
    original_cp = (
        score_to_centipawns(original_score) if enforce_score_limit else None)
    for raw in candidates or ():
        candidate = {'move': raw} if isinstance(raw, str) else dict(raw or {})
        move = candidate.get('move')
        if not isinstance(move, str) or len(move) < 4:
            rejected.append({'move': move, 'reason': 'invalid_move'})
            continue
        if move in seen_moves:
            continue
        seen_moves.add(move)
        if board is None or opponent is None:
            rejected.append({'move': move, 'reason': 'missing_board'})
            continue
        after = board_after_move(board, move)
        if after is None:
            rejected.append({'move': move, 'reason': 'invalid_move'})
            continue
        if (is_in_check(after, opponent)
                and not _is_winning_mate_score(candidate.get('score'))):
            rejected.append({'move': move, 'reason': 'continues_check'})
            continue
        if enforce_score_limit:
            # 原最佳着本身允许保留；其它候选需要已知评分来证明质量。
            if move != original_best_move:
                candidate_cp = score_to_centipawns(candidate.get('score'))
                if candidate_cp is None:
                    rejected.append({
                        'move': move, 'reason': 'missing_score',
                        'score': candidate.get('score'),
                    })
                    continue
                if original_cp is None:
                    rejected.append({
                        'move': move, 'reason': 'missing_original_score',
                        'score': candidate.get('score'),
                    })
                    continue
                score_loss = original_cp - candidate_cp
                if score_loss > score_limit + 1e-6:
                    rejected.append({
                        'move': move, 'reason': 'score_limit_exceeded',
                        'score': candidate.get('score'),
                        'score_loss_cp': round(score_loss, 1),
                    })
                    continue
                candidate['score_loss_cp'] = max(0.0, round(score_loss, 1))
        candidate['move'] = move
        candidate['outcome_fen'] = board_to_fen(after)
        allowed.append(candidate)
    return allowed, rejected
