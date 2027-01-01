"""R04 回归：红帅在九宫任何一行时，方向判断不应翻转合法棋盘"""
import pytest

from src.chess_analyzer import XiangqiAnalyzer
from src.chess_validator import validate_fen


def _expand(fen_rows):
    board = []
    for row in fen_rows:
        cells = []
        for ch in row:
            if ch.isdigit():
                cells.extend(['.'] * int(ch))
            else:
                cells.append(ch)
        board.append(cells)
    return board


def _rotate(layout):
    return [row[::-1] for row in layout[::-1]]


def _analyzer():
    return object.__new__(XiangqiAnalyzer)


@pytest.mark.parametrize('king_row', [7, 8, 9])
def test_red_king_in_any_palace_row_keeps_orientation(king_row):
    """红帅在第 7/8/9 行（九宫三层）都是合法朝下的布局，不应被旋转"""
    rows = ['4k4'] + ['9'] * 9
    rows[king_row] = '3K5'
    expected_fen = '/'.join(rows)

    assert validate_fen(expected_fen)[0] is True

    layout = _expand(rows)
    analyzer = _analyzer()

    # 正向布局 → 保持不变
    fen = analyzer._board_layout_to_fen(layout)
    assert fen == expected_fen

    # 旋转 180° 的反向布局 → 也应还原成同一个规范 FEN
    rotated = _rotate(layout)
    fen_rot = analyzer._board_layout_to_fen(rotated)
    assert fen_rot == expected_fen


def test_row7_case_matches_issue_repro():
    """issue 的具体复现：4k4/.../3K5/9/9 原局面合法，不能变成红帅不在九宫"""
    fen = '4k4/9/9/9/9/9/9/3K5/9/9'
    layout = _expand(fen.split('/'))
    analyzer = _analyzer()

    out_fen = analyzer._board_layout_to_fen(layout)
    assert out_fen == fen
    assert validate_fen(out_fen) == (True, None)


def test_missing_king_does_not_rotate_arbitrarily():
    """找不到红帅时保持原样（交给 validate_fen 拒绝），不盲目旋转"""
    layout = _expand(['4k4'] + ['9'] * 9)
    out = _analyzer()._layout_to_board(layout)
    assert out == layout

    # 红帅在非法行（行 5）同样不旋转
    rows = ['4k4'] + ['9'] * 9
    rows[5] = '3K5'
    out2 = _analyzer()._layout_to_board(_expand(rows))
    assert out2 == _expand(rows)
