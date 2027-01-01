"""模拟器自动下棋：把引擎推荐走法换算为屏幕坐标并点击起点/终点

仅用于本地模拟器窗口（pyautogui 截图坐标 = 窗口截图左上角 + 帧内坐标）。
所有鼠标动作都可由调用方注入 clicker，便于无 GUI 环境下测试。
"""

import logging
import math
import time
from typing import Callable, Optional, Sequence, Tuple

from .xiangqi_notation import square_to_rowcol

logger = logging.getLogger(__name__)

DEFAULT_CLICK_DELAY = 0.15
INITIAL_BOARD_FEN = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'


def board_after_move(board, move: str):
    """返回执行 UCI 走法后的棋盘副本；非法输入返回 None

    Args:
        board: FEN 顺序的 10x9 棋盘（`.` 为空，大写红/小写黑）
        move: 形如 h2e2 的 UCI 坐标
    """
    if not board or not isinstance(move, str) or len(move) < 4:
        return None
    try:
        from_row, from_col = square_to_rowcol(move[:2])
        to_row, to_col = square_to_rowcol(move[2:4])
    except ValueError:
        return None

    try:
        if len(board) != 10 or any(len(row) != 9 for row in board):
            return None
        piece = board[from_row][from_col]
    except (TypeError, IndexError):
        return None
    if not piece or piece in ('.', 'x', 'X'):
        return None

    next_board = [list(row) for row in board]
    next_board[from_row][from_col] = '.'
    next_board[to_row][to_col] = piece
    return next_board


def board_to_fen(board) -> Optional[str]:
    """把棋盘副本转成棋盘部分 FEN（不含走子方等后缀）"""
    if not board:
        return None
    parts = []
    for row in board:
        empty = 0
        text = ''
        for cell in row:
            if cell in ('.', 'x', 'X'):
                empty += 1
            else:
                if empty:
                    text += str(empty)
                    empty = 0
                text += cell
        if empty:
            text += str(empty)
        parts.append(text)
    return '/'.join(parts)


def expected_fen_after_move(board, move: str) -> Optional[str]:
    """计算推荐走法执行后的局面 FEN（用于识别己方走子是否已生效）"""
    return board_to_fen(board_after_move(board, move))


def is_initial_position(board) -> bool:
    """判断棋盘是否为标准开局初始局面。"""
    return board_to_fen(board) == INITIAL_BOARD_FEN


def is_opponent_reply(expected_board, observed_board, player_side: str) -> bool:
    """判断 observed_board 是否恰好是 expected_board 上对手走一步后的局面。

    用于自动下棋点击后的等待阶段：只允许己方落子后的确认局面，或对手从
    该局面走一步后的新局面进入引擎；其它稳定画面（动画中间帧、误识别等）
    一律视为过渡局面。这里只验证“对手单步走子”的棋子变化，不承担完整
    走法合法性/将军规则判断；引擎本身仍会校验输入局面的合法性。

    Args:
        expected_board: 己方点击后预期到达的棋盘（FEN 顺序的 10x9 数组）
        observed_board: 当前检测到的棋盘
        player_side: 我方实际执子（red / black）
    """
    if player_side not in ('red', 'black'):
        return False
    try:
        if (len(expected_board) != 10 or len(observed_board) != 10
                or any(len(row) != 9 for row in expected_board)
                or any(len(row) != 9 for row in observed_board)):
            return False
    except TypeError:
        return False

    diffs = []
    for row in range(10):
        for col in range(9):
            if expected_board[row][col] != observed_board[row][col]:
                diffs.append((row, col))
    if len(diffs) != 2:
        return False

    for source_index in range(2):
        source_row, source_col = diffs[source_index]
        dest_row, dest_col = diffs[1 - source_index]
        moving_piece = expected_board[source_row][source_col]
        dest_before = expected_board[dest_row][dest_col]
        if not isinstance(moving_piece, str) or moving_piece in ('.', 'x', 'X'):
            continue
        # 对手棋子颜色与我方相反
        opponent_is_red = (player_side == 'black')
        if moving_piece.isupper() != opponent_is_red:
            continue
        # 走子后起点为空、终点出现同一个对手棋子；其余格子保持不变
        if observed_board[source_row][source_col] != '.':
            continue
        if observed_board[dest_row][dest_col] != moving_piece:
            continue
        if isinstance(dest_before, str) and dest_before not in ('.', 'x', 'X'):
            dest_is_our_piece = (
                dest_before.isupper() if player_side == 'red'
                else dest_before.islower())
            if not dest_is_our_piece:
                continue
        return True
    return False


def move_screen_points(arrow, origin: Sequence[float]):
    """把 arrow.original 的帧内坐标换算为屏幕坐标

    Args:
        arrow: 分析结果中的 arrow 字段
        origin: 截图左上角在屏幕上的 (x, y) 坐标

    Returns:
        tuple | None: ((起点 screen x,y), (终点 screen x,y))；数据无效返回 None
    """
    if not isinstance(arrow, dict) or not origin or len(origin) < 2:
        return None
    original = arrow.get('original')
    if not isinstance(original, dict):
        return None
    start = original.get('from')
    end = original.get('to')
    if not (isinstance(start, (list, tuple)) and len(start) >= 2
            and isinstance(end, (list, tuple)) and len(end) >= 2):
        return None

    try:
        ox, oy = float(origin[0]), float(origin[1])
        points = (
            (ox + float(start[0]), oy + float(start[1])),
            (ox + float(end[0]), oy + float(end[1])),
        )
    except (TypeError, ValueError):
        return None

    if not all(math.isfinite(value) for point in points for value in point):
        return None
    return tuple((int(round(x)), int(round(y))) for x, y in points)


class EmulatorAutoPlayer:
    """执行模拟器窗口上的两次点击（先起点、后终点）"""

    def __init__(self, click_delay: float = DEFAULT_CLICK_DELAY,
                 clicker: Optional[Callable[[int, int], None]] = None,
                 sleeper: Optional[Callable[[float], None]] = None):
        self.click_delay = max(0.0, float(click_delay))
        self._clicker = clicker
        self._sleep = sleeper or time.sleep

    def with_clicker(self, clicker: Callable[[int, int], None]):
        """返回保留点击间隔与休眠实现的同配置播放器，换用指定点击后端。"""
        return EmulatorAutoPlayer(
            click_delay=self.click_delay,
            clicker=clicker,
            sleeper=self._sleep)

    def _click_at(self, x: int, y: int) -> None:
        if self._clicker is not None:
            self._clicker(x, y)
            return
        import pyautogui  # 延迟导入：无 GUI/无 pyautogui 的环境仍可导入分析器
        # pyautogui 默认在每次内部动作后暂停（PAUSE=0.1s），两次点击会额外
        # 增加约 0.2s。仅在本对象点击期间临时置零，并始终恢复现场。
        previous_pause = pyautogui.PAUSE
        pyautogui.PAUSE = 0
        try:
            pyautogui.click(x, y)
        finally:
            pyautogui.PAUSE = previous_pause

    def play(self, arrow, origin: Sequence[float]) -> bool:
        """点击推荐走法的起点和终点；成功返回 True"""
        points = move_screen_points(arrow, origin)
        if points is None:
            logger.warning("自动下棋：箭头或窗口原点无效，跳过点击")
            return False
        try:
            self._click_at(*points[0])
            if self.click_delay:
                self._sleep(self.click_delay)
            self._click_at(*points[1])
        except Exception as e:
            logger.warning(f"自动下棋：鼠标点击失败: {e}")
            return False
        logger.info(
            f"自动下棋：已点击起点 {points[0]} → 终点 {points[1]}")
        return True
