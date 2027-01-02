"""中国象棋规则辅助：判断某方将/帅是否正被将军。

这里只实现规则变招所需的“将军”检测，不实现完整棋例裁决
（长捉、长杀、联合捉子等仍需要人工/裁判判断）。
"""
from typing import Optional, Tuple

RED = 'red'
BLACK = 'black'


def opponent_side(side: str) -> Optional[str]:
    if side == RED:
        return BLACK
    if side == BLACK:
        return RED
    return None


def find_king(board, side: str) -> Optional[Tuple[int, int]]:
    target = 'K' if side == RED else 'k'
    try:
        for row, cells in enumerate(board):
            for col, piece in enumerate(cells):
                if piece == target:
                    return row, col
    except (TypeError, IndexError):
        return None
    return None


def _piece_color(piece) -> Optional[str]:
    if not isinstance(piece, str) or piece in ('', '.', 'x', 'X'):
        return None
    if piece.isupper():
        return RED
    if piece.islower():
        return BLACK
    return None


def _in_palace(row: int, col: int, side: str) -> bool:
    if not 3 <= col <= 5:
        return False
    if side == RED:
        return 7 <= row <= 9
    return 0 <= row <= 2


def _pieces_between(board, row1: int, col1: int,
                    row2: int, col2: int) -> Optional[int]:
    """统计两个同线格之间的棋子数；不同线返回 None。"""
    if row1 == row2:
        low, high = sorted((col1, col2))
        return sum(1 for col in range(low + 1, high)
                   if board[row1][col] != '.')
    if col1 == col2:
        low, high = sorted((row1, row2))
        return sum(1 for row in range(low + 1, high)
                   if board[row][col1] != '.')
    return None


def _piece_attacks(board, row: int, col: int, piece: str,
                   target_row: int, target_col: int) -> bool:
    """判断位于 (row, col) 的棋子是否攻击目标格（仅几何/阻挡规则）。"""
    dr = target_row - row
    dc = target_col - col
    adr, adc = abs(dr), abs(dc)
    side = _piece_color(piece)
    if side is None:
        return False
    kind = piece.upper()

    if kind == 'R':
        return ((dr == 0 or dc == 0)
                and _pieces_between(board, row, col,
                                    target_row, target_col) == 0)
    if kind == 'C':
        return ((dr == 0 or dc == 0)
                and _pieces_between(board, row, col,
                                    target_row, target_col) == 1)
    if kind == 'N':
        if (adr, adc) not in ((2, 1), (1, 2)):
            return False
        if adr == 2:
            leg = (row + (1 if dr > 0 else -1), col)
        else:
            leg = (row, col + (1 if dc > 0 else -1))
        try:
            return board[leg[0]][leg[1]] == '.'
        except (TypeError, IndexError):
            return False
    if kind == 'B':
        if adr != 2 or adc != 2:
            return False
        if side == RED and target_row < 5:
            return False
        if side == BLACK and target_row > 4:
            return False
        eye = (row + dr // 2, col + dc // 2)
        try:
            return board[eye[0]][eye[1]] == '.'
        except (TypeError, IndexError):
            return False
    if kind == 'A':
        return (adr == 1 and adc == 1
                and _in_palace(target_row, target_col, side))
    if kind == 'K':
        if dr == 0 and dc == 0:
            return False
        if ((adr + adc) == 1 and _in_palace(target_row, target_col, side)):
            return True
        # 将帅照面：同一列且中间无子，双方帅/将互相攻击。
        return (col == target_col
                and _pieces_between(board, row, col,
                                    target_row, target_col) == 0)
    if kind == 'P':
        if side == RED:
            if target_row == row - 1 and dc == 0:
                return True
            return row <= 4 and dr == 0 and adc == 1
        if target_row == row + 1 and dc == 0:
            return True
        return row >= 5 and dr == 0 and adc == 1
    return False


def is_in_check(board, side: str) -> bool:
    """判断 side 方的帅/将是否正被对方将军。"""
    king = find_king(board, side)
    enemy = opponent_side(side)
    if king is None or enemy is None:
        return False
    target_row, target_col = king
    for row, cells in enumerate(board):
        for col, piece in enumerate(cells):
            if _piece_color(piece) != enemy:
                continue
            if _piece_attacks(board, row, col, piece,
                              target_row, target_col):
                return True
    return False
