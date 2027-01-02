"""真实 JJ 输棋棋谱：历史跟踪、回放和引擎命令回归。

棋谱来自 JJ 客户端 2027-01-02 17:24（10 分钟场，黑方“我”负，41 回合），
由公开复盘列表逐手解析为 UCI；第 36 回合进入车/兵反复循环，实战未变招。
"""

from src.chess_analyzer import build_position_command
from src.game_history import GameHistoryTracker, replay_history

INITIAL = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'
FINAL = '3ak1b2/4a4/1P2b4/p1r6/6n2/9/P3R4/4BN3/4A4/3AK4'
MOVES = [
    'h2d2', 'h9g7', 'g3g4', 'i9h9', 'h0g2', 'h7i7',
    'c3c4', 'b7e7', 'b0c2', 'b9c7', 'a0b0', 'a9b9',
    'b2b6', 'h9h5', 'i0h0', 'h5h0', 'g2h0', 'e7e3',
    'c2d4', 'b9b8', 'd4c6', 'e6e5', 'b0b3', 'e3e4',
    'h0i2', 'i7i3', 'b3i3', 'b8b6', 'c4c5', 'c7e6',
    'i3c3', 'b6b2', 'd2c2', 'g6g5', 'g4g5', 'e6g5',
    'i2g3', 'f9e8', 'c5d5', 'c9e7', 'c6e5', 'i6i5',
    'd5d6', 'i5i4', 'g3e4', 'g5e4', 'c3e3', 'b2c2',
    'e3e4', 'c2c0', 'e4i4', 'c0c5', 'i4e4', 'c5d5',
    'd6c6', 'g7i6', 'e5g4', 'i6g5', 'e4e3', 'd5f5',
    'g0e2', 'f5f6', 'c6c7', 'f6c6', 'c7b7', 'c6c8',
    'g4f2', 'c8c6', 'f0e1', 'c6b6', 'b7c7', 'b6c6',
    'c7b7', 'c6b6', 'b7c7', 'b6c6', 'c7b7', 'c6b6',
    'b7c7', 'b6c6', 'c7b7',
]


def test_real_losing_game_replays_through_tracker():
    """黑方最终停在 81 手；每一步都保持基准 FEN + moves 可回放。"""
    tracker = GameHistoryTracker()
    tracker.reset_to_initial()
    for index, move in enumerate(MOVES):
        prefix = MOVES[:index + 1]
        after_fen, after_side, after_board = replay_history(
            INITIAL, 'red', prefix)
        if index % 2 == 0:  # 红方（对手）走完，黑方下一次搜索前
            status = tracker.sync_position(after_fen, 'black', after_board)
            assert status.reset is False
        else:  # 我方黑方点击后记录
            before_fen, _, before_board = replay_history(
                INITIAL, 'red', MOVES[:index])
            status = tracker.record_clicked_move(
                before_fen, 'black', move, before_board)
            assert status.added == (move,)
        current = tracker.snapshot()
        assert current['plies'] == len(prefix)
        assert current['current_fen'] == after_fen
        assert current['current_side'] == after_side
        assert current['discontinuities'] == 0

    history = tracker.engine_history(FINAL, 'black')
    assert history is not None
    assert history['base_fen'] == INITIAL
    assert history['base_side'] == 'w'
    assert history['moves'] == MOVES
    assert history['side_to_move'] == 'b'

    command, used, plies, reason = build_position_command(
        FINAL, 'b', history)
    assert used is True
    assert plies == 81
    assert reason is None
    assert command == (
        f'position fen {INITIAL} w - - 0 1 moves ' + ' '.join(MOVES))
