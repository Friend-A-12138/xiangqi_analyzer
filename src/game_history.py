"""完整对局走子历史：供 Pikafish 做重复局面、长将和长捉判断。

应用原来每次都只发送当前 FEN，引擎看不到循环过程。本模块只保存
“基准局面 + 双方 UCI 走法”，并在每次使用前回放校验：

    基准 FEN + moves == 当前棋盘

校验包含每步走子后的棋盘、走子方是否交替，以及当前轮到哪一方。
发现历史不连续（漏帧、悔棋、误识别、开局或重启后的残留）时，放弃
旧历史并把基准重置为当前局面；NP 永远不会把无法验证的历史送给引擎。

注意：这里验证的是“走子重放后棋盘完全一致”，不是完整中国象棋合法
着法生成器。我方走法来自引擎推荐，对方走法来自确认前后的棋盘差分并
必须由正确一方的棋子走一步精确到达；引擎仍会校验最终局面/历史序列。
"""

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .auto_player import (INITIAL_BOARD_FEN, board_after_move,
                          board_to_fen)
from .xiangqi_rules import opponent_side

RED = 'red'
BLACK = 'black'


@dataclass(frozen=True)
class HistorySync:
    """一次历史同步的结果（供日志、诊断和测试使用）。"""

    changed: bool = False
    initialized: bool = False
    reset: bool = False
    reason: str = ''
    added: Tuple[str, ...] = ()


def _normalize_side(side: Optional[str]) -> Optional[str]:
    if side in (RED, BLACK):
        return side
    if side in ('r', 'R', 'w', 'W'):
        return RED
    if side in ('b', 'B'):
        return BLACK
    return None


def _side_token(side: Optional[str]) -> Optional[str]:
    normalized = _normalize_side(side)
    if normalized == RED:
        return 'w'
    if normalized == BLACK:
        return 'b'
    return None


def _board_fen(fen) -> Optional[str]:
    if not isinstance(fen, str) or not fen.strip():
        return None
    return fen.strip().split()[0]


def board_from_fen(fen) -> List[List[str]]:
    """把棋盘 FEN（允许带后缀字段）解析为 10×9 棋盘；非法时抛 ValueError。"""
    board_fen = _board_fen(fen)
    if not board_fen:
        raise ValueError('FEN 为空')
    rows = board_fen.split('/')
    if len(rows) != 10:
        raise ValueError(f'FEN 行数应为 10，实际 {len(rows)}')
    board = []
    for row_index, row in enumerate(rows):
        cells = []
        for char in row:
            if char.isdigit():
                count = int(char)
                if count <= 0:
                    raise ValueError(f'FEN 第 {row_index} 行含非法数字')
                cells.extend(['.'] * count)
            elif char in 'KABNRCPkabnrcp.xX':
                cells.append(char)
            else:
                raise ValueError(f'FEN 第 {row_index} 行含未知字符: {char!r}')
        if len(cells) != 9:
            raise ValueError(
                f'FEN 第 {row_index} 行应为 9 列，实际 {len(cells)}')
        board.append(cells)
    return board


def _copy_board(board) -> Optional[List[List[str]]]:
    if board is None:
        return None
    try:
        if len(board) != 10 or any(len(row) != 9 for row in board):
            return None
        return [list(row) for row in board]
    except TypeError:
        return None


def _piece_belongs_to(piece: str, side: str) -> bool:
    if not isinstance(piece, str) or piece in ('.', 'x', 'X'):
        return False
    return piece.isupper() if side == RED else piece.islower()


def _single_move_between(from_board, to_board, side: str) -> Optional[str]:
    """若两个棋盘只差正确一方的一步走子，返回该 UCI 走法。"""
    if from_board is None or to_board is None:
        return None
    try:
        if (len(from_board) != 10 or len(to_board) != 10
                or any(len(row) != 9 for row in from_board)
                or any(len(row) != 9 for row in to_board)):
            return None
    except TypeError:
        return None

    diffs = []
    for row in range(10):
        for col in range(9):
            if from_board[row][col] != to_board[row][col]:
                diffs.append((row, col))
    if len(diffs) != 2:
        return None

    target = [list(row) for row in to_board]
    candidates = set()
    for source, dest in ((diffs[0], diffs[1]), (diffs[1], diffs[0])):
        piece = from_board[source[0]][source[1]]
        if not _piece_belongs_to(piece, side):
            continue
        if _piece_belongs_to(from_board[dest[0]][dest[1]], side):
            continue
        move = ''.join(
            chr(ord('a') + col) + str(9 - row)
            for row, col in (source, dest)
        )
        after = board_after_move(from_board, move)
        if after is not None and after == target:
            candidates.add(move)
    if len(candidates) == 1:
        return next(iter(candidates))
    return None


def replay_history(base_fen, base_side, moves: Sequence[str]):
    """回放基准局面和走法；成功返回 (当前 FEN, 当前走子方, 棋盘)，失败返回 None。"""
    try:
        board = board_from_fen(base_fen)
    except ValueError:
        return None
    side = _normalize_side(base_side)
    if side is None:
        return None
    for move in moves or ():
        if (not isinstance(move, str) or len(move) < 4
                or move[:2] == move[2:4]):
            return None
        after = board_after_move(board, move[:4])
        next_side = opponent_side(side)
        if after is None or next_side is None:
            return None
        board = after
        side = next_side
    return board_to_fen(board), side, board


class GameHistoryTracker:
    """维护当前对局的基准 FEN 和双方完整走子历史。"""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        """停止/重启分析或无可用历史时清空全部状态。"""
        self._base_fen: Optional[str] = None
        self._base_side: Optional[str] = None
        self._moves: List[str] = []
        self._current_fen: Optional[str] = None
        self._current_side: Optional[str] = None
        self._current_board: Optional[List[List[str]]] = None
        self._resets = 0
        self._discontinuities = 0
        self._move_count = 0
        self._last_reason = ''

    def reset_to_initial(self) -> None:
        """新开一局：以标准初始局面和红方走子为基准。"""
        self._base_fen = INITIAL_BOARD_FEN
        self._base_side = RED
        self._moves = []
        self._current_fen = INITIAL_BOARD_FEN
        self._current_side = RED
        self._current_board = board_from_fen(INITIAL_BOARD_FEN)
        self._resets += 1
        self._last_reason = 'new_game_initial'

    def _set_base(self, fen: str, side: str, board):
        self._base_fen = fen
        self._base_side = side
        self._moves = []
        self._current_fen = fen
        self._current_side = side
        self._current_board = [list(row) for row in board]

    def _invalidate(self, fen: str, side: str, board, reason: str) -> HistorySync:
        """丢弃旧历史，以当前已确认局面为新基准。"""
        self._set_base(fen, side, board)
        self._discontinuities += 1
        self._last_reason = reason
        return HistorySync(
            changed=True, reset=True, reason=reason, added=())

    def _append(self, move: str) -> Optional[str]:
        if self._current_board is None or self._current_side is None:
            return None
        after = board_after_move(self._current_board, move[:4])
        next_side = opponent_side(self._current_side)
        if after is None or next_side is None:
            return None
        self._moves.append(move[:4])
        self._move_count += 1
        self._current_board = after
        self._current_fen = board_to_fen(after)
        self._current_side = next_side
        return self._current_fen

    def record_clicked_move(self, fen, side, move, board) -> HistorySync:
        """记录我方已经点击/落下的走法，并推进历史。

        只有在点击前局面与历史当前局面一致时才追加。若历史落后但有
        可验证的棋盘差分，先同步；否则以点击前局面为新基准后再追加。
        """
        fen_part = _board_fen(fen)
        normalized_side = _normalize_side(side)
        board_copy = _copy_board(board)
        if (not fen_part or normalized_side is None or board_copy is None
                or not isinstance(move, str) or len(move) < 4):
            return HistorySync(reason='invalid_click')
        canonical = board_to_fen(board_copy)
        if canonical != fen_part:
            return HistorySync(reason='click_board_fen_mismatch')

        # 同一推荐被重复点击时，历史可能已经处于“己方走完后”的状态；
        # 此时不要再次追加。该判断只在己方刚走、轮到对方时成立。
        after_expected = board_after_move(board_copy, move[:4])
        if (after_expected is not None
                and self._current_fen == board_to_fen(after_expected)
                and self._current_side == opponent_side(normalized_side)
                and self._last_reason in ('own_move', 'duplicate_click')):
            self._last_reason = 'duplicate_click'
            return HistorySync(reason='duplicate_click')

        if (self._current_fen != fen_part
                or self._current_side != normalized_side):
            # 先尝试补齐上一手；若仍不一致，则以当前点击前局面重新开始。
            sync = self.sync_position(fen_part, normalized_side, board_copy)
            if (self._current_fen != fen_part
                    or self._current_side != normalized_side):
                return HistorySync(
                    changed=sync.changed, reset=True,
                    reason=sync.reason or 'click_history_mismatch')

        after = board_after_move(self._current_board, move[:4])
        if after is None:
            return HistorySync(reason='invalid_click_move')
        if board_to_fen(after) == self._current_fen:
            return HistorySync(reason='click_move_makes_same_position')

        self._append(move[:4])
        self._last_reason = 'own_move'
        return HistorySync(
            changed=True, initialized=False, reset=False,
            reason='own_move', added=(move[:4],))

    def sync_position(self, fen, side_to_move, board=None) -> HistorySync:
        """把已确认的当前稳定局面同步到完整历史。

        - 相同局面：只校验走子方；
        - 与历史恰好差正确一方的一步：追加该步；
        - 否则视为历史不连续，重置基准为当前局面，绝不发送错误历史。
        """
        fen_part = _board_fen(fen)
        side = _normalize_side(side_to_move)
        if not fen_part or side is None:
            return HistorySync(reason='invalid_position')
        board_copy = _copy_board(board)
        if board_copy is None:
            try:
                board_copy = board_from_fen(fen_part)
            except ValueError:
                return HistorySync(reason='invalid_board')
        if board_to_fen(board_copy) != fen_part:
            return HistorySync(reason='position_board_fen_mismatch')
        if self._base_fen is None:
            self._set_base(fen_part, side, board_copy)
            self._last_reason = 'history_initialized'
            return HistorySync(
                changed=True, initialized=True,
                reason='history_initialized')

        if self._current_fen == fen_part:
            if self._current_side == side:
                return HistorySync(reason='unchanged')
            return self._invalidate(
                fen_part, side, board_copy, 'side_to_move_changed')

        inferred = _single_move_between(
            self._current_board, board_copy, self._current_side)
        if inferred is not None:
            existing_plies = len(self._moves)
            after_fen = self._append(inferred)
            if after_fen == fen_part and self._current_side == side:
                self._last_reason = 'opponent_move'
                # 同步阶段无法知道具体归属，只把它记为一次普通历史推进。
                if existing_plies == len(self._moves) - 1:
                    return HistorySync(
                        changed=True, reason='history_move',
                        added=(inferred,))

        return self._invalidate(
            fen_part, side, board_copy, 'history_discontinuity')

    def engine_history(self, expected_fen=None, expected_side=None) -> Optional[dict]:
        """返回经回放校验、可直接交给 UCI position 的历史字典。"""
        if (self._base_fen is None or not self._moves
                or self._current_fen is None or self._current_side is None):
            return None
        replayed = replay_history(self._base_fen, self._base_side, self._moves)
        if replayed is None:
            return None
        current_fen, current_side, _ = replayed
        if current_fen != self._current_fen or current_side != self._current_side:
            return None
        if expected_fen is not None:
            expected = _board_fen(expected_fen)
            if expected != current_fen:
                return None
        if expected_side is not None:
            if _normalize_side(expected_side) != current_side:
                return None
        return {
            'base_fen': self._base_fen,
            'base_side': _side_token(self._base_side),
            'moves': list(self._moves),
            'current_fen': current_fen,
            'side_to_move': _side_token(current_side),
        }

    def snapshot(self) -> dict:
        """诊断用摘要；包含完整 move 列表，便于复盘核对。"""
        return {
            'active': self._base_fen is not None,
            'base_fen': self._base_fen,
            'base_side': self._base_side,
            'moves': list(self._moves),
            'plies': len(self._moves),
            'current_fen': self._current_fen,
            'current_side': self._current_side,
            'has_history': bool(self._moves),
            'resets': self._resets,
            'discontinuities': self._discontinuities,
            'move_count': self._move_count,
            'last_reason': self._last_reason,
        }
