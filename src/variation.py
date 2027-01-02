"""自动下棋变招：整局局面历史、重复计数与替代走法选择。

设计约定：

- 只记录经过稳定闸门确认的“我方决策局面”，以及我方实际点击后的结果局面；
- 同一 (FEN, 执子) 第 N 次作为我方回合出现时触发，N 默认 2（计数包含首次）；
- 触发时从引擎多候选中排除已经用过的走法/会回到已出现局面的走法，
  按引擎排序选第一个可用替代着；没有替代着时不点击、不随机落子。
"""
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .auto_player import (INITIAL_BOARD_FEN, board_after_move,
                          board_to_fen)

VARIATION_THRESHOLD_RANGE = (2, 10)
DEFAULT_VARIATION_MULTIPV = 4


@dataclass(frozen=True)
class VariationPlan:
    """一次我方决策局面的变招判定结果。"""

    fen: str
    side: Optional[str]
    occurrence: int
    should_vary: bool
    new_arrival: bool
    used_moves: Tuple[str, ...] = ()
    visited_fens: frozenset = frozenset()
    history_reset: bool = False


class VariationTracker:
    """保存整局局面历史，决定是否变招以及需要排除的走法。"""

    def __init__(self, threshold: int = 2):
        self.threshold = _clamp_threshold(threshold)
        self.reset()

    def reset(self) -> None:
        """新局/停止/重新开始分析时清空全部历史。"""
        self._counts: Dict[Tuple[str, Optional[str]], int] = {}
        self._used_moves: Dict[Tuple[str, Optional[str]], Set[str]] = {}
        self._visited_fens: Set[str] = set()
        self._last_key: Optional[Tuple[str, Optional[str]]] = None
        self._sequence: List[Tuple[str, Optional[str]]] = []
        self._at_game_start = False
        self._undo_resets = 0

    def mark_initial_arrival(self) -> bool:
        """检测到标准初始局面时调用；同一局开局阶段重复调用不会反复清空。

        Returns:
            bool: 本次是否真正按新局清空了历史。
        """
        if self._at_game_start:
            return False
        self.reset()
        self._at_game_start = True
        self._visited_fens.add(INITIAL_BOARD_FEN)
        return True

    def begin_position(self, fen: str, side: Optional[str],
                       threshold: Optional[int] = None,
                       board=None) -> VariationPlan:
        """记录一次我方稳定决策局面（同一局面连续稳定帧只计一次到达）。"""
        threshold = self.threshold if threshold is None else _clamp_threshold(threshold)
        if not fen:
            return VariationPlan('', side, 0, False, False)
        if fen != INITIAL_BOARD_FEN:
            self._at_game_start = False
        key = (fen, side)
        new_arrival = key != self._last_key
        history_reset = False
        if new_arrival and self._sequence and key == self._sequence[-1]:
            # 回到上一次我方决策局面：正常走子后不可能由对手一步恢复同一
            # 棋盘（我方棋子不会回到原位），因此按悔棋处理，清空局面历史。
            undo_count = self._undo_resets + 1
            self.reset()
            self._undo_resets = undo_count
            self._at_game_start = False
            self._visited_fens.add(fen)
            history_reset = True
            new_arrival = True
        if new_arrival:
            self._counts[key] = self._counts.get(key, 0) + 1
            self._last_key = key
            self._sequence.append(key)
        self._visited_fens.add(fen)
        if board is not None:
            board_fen = board_to_fen(board)
            if board_fen:
                self._visited_fens.add(board_fen)
        used = tuple(sorted(self._used_moves.get(key, ())))
        occurrence = self._counts.get(key, 0)
        should_vary = bool(used) and occurrence >= threshold
        return VariationPlan(
            fen=fen, side=side, occurrence=occurrence,
            should_vary=should_vary, new_arrival=new_arrival,
            used_moves=used, visited_fens=frozenset(self._visited_fens),
            history_reset=history_reset)

    def record_move(self, fen: str, side: Optional[str], move: str,
                    board=None) -> bool:
        """记录我方实际点击的走法，并把走子后的局面加入已出现集合。"""
        if not fen or not isinstance(move, str) or len(move) < 4:
            return False
        key = (fen, side)
        self._used_moves.setdefault(key, set()).add(move)
        self._visited_fens.add(fen)
        if board is not None:
            after = board_after_move(board, move)
            if after is not None:
                outcome = board_to_fen(after)
                if outcome:
                    self._visited_fens.add(outcome)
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
        }


def _clamp_threshold(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 2
    low, high = VARIATION_THRESHOLD_RANGE
    return max(low, min(high, number))


def filter_variation_candidates(candidates: Sequence, board,
                                avoid_moves: Iterable[str] = (),
                                avoid_fens: Iterable[str] = ()):
    """过滤引擎候选走法，返回 (可用候选, 被排除候选)。

    排除原因：
    - used_move：该局面下已经实际走过这个走法；
    - repeated_position：走子后的 FEN 已经在本局出现过；
    - invalid_move：无法在当前棋盘上计算走子结果。
    """
    avoid = set(avoid_moves or ())
    visited = set(avoid_fens or ())
    allowed: List[dict] = []
    rejected: List[dict] = []
    seen_moves = set()
    for raw in candidates or ():
        candidate = {'move': raw} if isinstance(raw, str) else dict(raw or {})
        move = candidate.get('move')
        if not isinstance(move, str) or len(move) < 4:
            rejected.append({'move': move, 'reason': 'invalid_move'})
            continue
        if move in seen_moves:
            continue
        seen_moves.add(move)
        if move in avoid:
            rejected.append({'move': move, 'reason': 'used_move'})
            continue
        outcome_fen = None
        if board is not None:
            after = board_after_move(board, move)
            if after is None:
                rejected.append({'move': move, 'reason': 'invalid_move'})
                continue
            outcome_fen = board_to_fen(after)
            if outcome_fen and outcome_fen in visited:
                rejected.append({
                    'move': move, 'reason': 'repeated_position',
                    'outcome_fen': outcome_fen})
                continue
        candidate['move'] = move
        candidate['outcome_fen'] = outcome_fen
        allowed.append(candidate)
    return allowed, rejected
