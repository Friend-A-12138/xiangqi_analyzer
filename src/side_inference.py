"""auto 执子推断：基于原图几何 + 连续帧迟滞

检测器输出的 ``cell_labels_str`` 已经被归一化为“红方在下”，无论原图是否旋转，
它给出的布局都相同，无法用来判断用户真实执哪一方。

但检测器同时给出的 ``keypoints``（原图中棋盘四角 A0/A8/J0/J8）和
``board_corners``（450×500 棋盘图中的四角）仍保留真实屏幕朝向：把规范棋盘
（FEN 顺序，红方在下）的格子投影回原图后，y 坐标更大（更靠屏幕下方）的一方
就是用户方 —— JJ象棋等应用始终把用户方显示在屏幕下方。

本模块只做纯计算，不依赖检测器与引擎，便于单独测试。
"""

import statistics
from typing import List, Optional

from .board_render import board_point, to_original

RED = 'red'
BLACK = 'black'

# 连续多少帧推断一致才允许切换执子（首帧无历史时立即生效）
AUTO_WINDOW = 3

__all__ = ['AUTO_WINDOW', 'SideStabilizer', 'infer_user_side_from_geometry']


def _project_y(row: int, col: int, keypoints, corners) -> Optional[float]:
    """把规范棋盘上的 (row, col) 投影回原图，返回其 y 坐标

    Args:
        row / col: FEN 顺序的行列
        keypoints: 原图棋盘四角
        corners: 棋盘图中的四角

    Returns:
        float: 原图 y 坐标；投影失败返回 None
    """
    try:
        points = to_original([board_point(row, col, corners)], keypoints, corners)
    except Exception:
        return None

    if not points:
        return None

    y = float(points[0][1])
    if y != y:  # NaN
        return None
    return y


def _is_piece(cell: str) -> bool:
    """是否是真实棋子（排除空位 . 与遮挡 x）"""
    if not isinstance(cell, str) or len(cell) != 1:
        return False
    return cell.isalpha() and cell not in ('x', 'X')


def infer_user_side_from_geometry(board: List[List[str]], keypoints,
                                  corners) -> Optional[str]:
    """按原图中红帅/黑将的上下位置推断用户执子

    原图里红帅更靠下 → 用户执红；黑将更靠下 → 用户执黑。
    若只有一方将/帅可见，则退化为比较双方所有棋子投影 y 的中位数。

    Args:
        board: FEN 顺序的棋盘（第 0 行黑方底线，红帅在下）
        keypoints: 原图中棋盘四角坐标
        corners: 棋盘图中的四角坐标

    Returns:
        'red' / 'black'；没有足够几何信息时返回 None
    """
    if not board or keypoints is None or corners is None:
        return None

    try:
        if len(keypoints) < 4 or len(corners) < 4:
            return None
    except TypeError:
        return None

    red_king_y = None
    black_king_y = None

    for row, cells in enumerate(board):
        for col, cell in enumerate(cells):
            if cell == 'K' and red_king_y is None:
                red_king_y = _project_y(row, col, keypoints, corners)
            elif cell == 'k' and black_king_y is None:
                black_king_y = _project_y(row, col, keypoints, corners)

    if red_king_y is not None and black_king_y is not None:
        if red_king_y > black_king_y:
            return RED
        if black_king_y > red_king_y:
            return BLACK
        return None

    # 退化路径：某一方将/帅被遮挡或未识别，用双方棋子投影 y 的中位数比较
    red_ys = []
    black_ys = []
    for row, cells in enumerate(board):
        for col, cell in enumerate(cells):
            if not _is_piece(cell):
                continue
            y = _project_y(row, col, keypoints, corners)
            if y is None:
                continue
            if cell.isupper():
                red_ys.append(y)
            else:
                black_ys.append(y)

    if not red_ys or not black_ys:
        return None

    red_median = statistics.median(red_ys)
    black_median = statistics.median(black_ys)
    if red_median > black_median:
        return RED
    if black_median > red_median:
        return BLACK
    return None


class SideStabilizer:
    """执子稳定器：连续 window 帧一致才允许切换

    - 还没有生效执子时：第一帧有效推断立即生效
    - 已有生效执子时：只有连续 window 帧推断为另一方才切换
    - 推断为 None（无有效几何）不改变任何状态
    """

    def __init__(self, window: int = AUTO_WINDOW):
        self.window = max(1, int(window))
        self.side: Optional[str] = None
        self.candidate: Optional[str] = None
        self.count = 0

    def reset(self) -> None:
        """清空状态（例如重新开始分析时）"""
        self.side = None
        self.candidate = None
        self.count = 0

    def update(self, inferred: Optional[str]) -> Optional[str]:
        """输入本帧推断结果，返回当前生效执子

        Args:
            inferred: 本帧推断的 'red' / 'black' / None

        Returns:
            str | None: 当前生效的执子（尚无任何有效推断时为 None）
        """
        if inferred not in (RED, BLACK):
            return self.side

        if self.side is None:
            self.side = inferred
            self.candidate = None
            self.count = 0
            return self.side

        if inferred == self.side:
            self.candidate = None
            self.count = 0
            return self.side

        if inferred == self.candidate:
            self.count += 1
        else:
            self.candidate = inferred
            self.count = 1

        if self.count >= self.window:
            self.side = inferred
            self.candidate = None
            self.count = 0

        return self.side
