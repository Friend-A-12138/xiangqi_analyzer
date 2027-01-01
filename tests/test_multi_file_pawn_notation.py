"""R17 回归：多纵线重兵时统一编号，单列规则保持不变"""
from src.voice_output import build_voice_text
from src.xiangqi_notation import move_to_chinese


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        board.append(cells)
    return board


def _board_with(*pieces):
    board = [['.'] * 9 for _ in range(10)]
    for row, col, piece in pieces:
        board[row][col] = piece
    return board


ISSUE_FEN = '4k4/3P1P3/4P4/3P1P3/9/9/9/9/9/4K4'


def test_issue_repro_multi_file_pawns_are_numbered():
    """d/f 两线各两兵，e 线单兵不参与：f8=一、f6=二、d8=三、d6=四"""
    board = _expand(ISSUE_FEN)
    cases = {
        'f8e8': '一兵平五',   # f 线前兵
        'f6e6': '二兵平五',   # f 线后兵
        'e7e8': '兵五进一',   # e 线单兵仍按普通路号
        'd8e8': '三兵平五',   # d 线前兵
        'd6e6': '四兵平五',   # d 线后兵
    }

    results = {}
    for move, expected in cases.items():
        result = move_to_chinese(board, move)
        assert result['ok'] and result['text'] == expected, (move, result)
        results[move] = result

    assert build_voice_text(
        {'best_move_cn': results['f8e8']['text'], 'player_side': 'red'}
    ) == '红方，一兵平五'
    assert build_voice_text(
        {'best_move_cn': results['d8e8']['text'], 'player_side': 'red'}
    ) == '红方，三兵平五'


def test_black_mirror_multi_file_pawns_use_arabic_numbers():
    """镜像黑方：d/f 两线各两卒，按黑方视角 d 在右，编号 1/2/3/4"""
    board = _board_with(
        (8, 3, 'p'), (8, 5, 'p'),   # d1 / f1（前）
        (7, 4, 'p'),                # e2 单卒
        (6, 3, 'p'), (6, 5, 'p'),   # d3 / f3（后）
    )

    cases = {
        'd1e1': '1卒平5',
        'd3e3': '2卒平5',
        'f1e1': '3卒平5',
        'f3e3': '4卒平5',
        'e2e1': '卒5进1',
    }
    for move, expected in cases.items():
        result = move_to_chinese(board, move)
        assert result['ok'] and result['text'] == expected, (move, result)


def test_single_heavy_file_keeps_front_back_and_plain_file():
    """只有一条纵线有多个兵时仍用前/后；其他纵线单兵仍用普通路号"""
    board = _board_with(
        (4, 4, 'P'), (5, 4, 'P'),   # 仅 e 线有两兵
        (2, 3, 'P'),                # d 线单兵
    )

    assert move_to_chinese(board, 'e5e6')['text'] == '前兵进一'
    assert move_to_chinese(board, 'e4e5')['text'] == '后兵进一'
    assert move_to_chinese(board, 'd7d8')['text'] == '兵六进一'
