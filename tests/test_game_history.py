"""完整对局历史：双方走子、回放校验、引擎命令和历史失效重置。"""

from src.auto_player import board_after_move, board_to_fen
from src.chess_analyzer import (XiangqiAnalyzer,
                                build_position_command)
from src.game_history import (GameHistoryTracker, board_from_fen,
                              replay_history)

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'
LONG_CHECK_A = '4k4/3R5/9/9/9/9/9/9/9/5K3'
LONG_CHECK_B = '3k5/4R4/9/9/9/9/9/9/9/5K3'


def _prepared(board, side='red'):
    return {
        'fen': board_to_fen(board),
        'board': [row[:] for row in board],
        'player_side': side,
        'confidence': 0.9,
        'occluded_count': 0,
        'timings': {'detect': 0.01, 'recognize': 0.01},
    }


def test_history_tracks_own_click_and_opponent_reply():
    """初始局面 → 我方点击 → 对手一步，完整历史能回放到当前 FEN。"""
    tracker = GameHistoryTracker()
    tracker.reset_to_initial()
    initial = board_from_fen(FEN_START)

    click = tracker.record_clicked_move(
        FEN_START, 'red', 'h2e2', initial)
    assert click.added == ('h2e2',)
    one_ply = tracker.engine_history()
    assert one_ply['moves'] == ['h2e2']
    assert one_ply['side_to_move'] == 'b'
    after_own = board_after_move(initial, 'h2e2')
    after_reply = board_after_move(after_own, 'h9g7')
    reply_fen = board_to_fen(after_reply)

    sync = tracker.sync_position(reply_fen, 'red', after_reply)
    assert sync.added == ('h9g7',)
    assert sync.reset is False

    history = tracker.engine_history(reply_fen, 'red')
    assert history['base_fen'] == FEN_START
    assert history['base_side'] == 'w'
    assert history['moves'] == ['h2e2', 'h9g7']
    assert history['current_fen'] == reply_fen
    assert history['side_to_move'] == 'w'
    assert replay_history(
        history['base_fen'], history['base_side'], history['moves']
    )[0] == reply_fen


def test_history_follows_long_check_cycle_and_replays_exactly():
    """长将循环的双方走法都能逐手补齐，基准 FEN + moves 始终等于当前棋盘。"""
    tracker = GameHistoryTracker()
    a = board_from_fen(LONG_CHECK_A)
    b = board_from_fen(LONG_CHECK_B)
    tracker.sync_position(LONG_CHECK_A, 'red', a)
    tracker.record_clicked_move(LONG_CHECK_A, 'red', 'd8e8', a)
    first_reply = tracker.sync_position(LONG_CHECK_B, 'red', b)
    assert first_reply.added == ('e9d9',)
    tracker.record_clicked_move(LONG_CHECK_B, 'red', 'e8d8', b)
    second_reply = tracker.sync_position(LONG_CHECK_A, 'red', a)
    assert second_reply.added == ('d9e9',)

    history = tracker.engine_history(LONG_CHECK_A, 'red')
    assert history['moves'] == ['d8e8', 'e9d9', 'e8d8', 'd9e9']
    replay = replay_history(
        history['base_fen'], history['base_side'], history['moves'])
    assert replay[0] == LONG_CHECK_A
    assert replay[1] == 'red'
    assert tracker.snapshot()['plies'] == 4


def test_history_resets_on_undo_or_discontinuity():
    """回到点击前局面不能倒放历史；重置为当前 FEN，绝不发送错误历史。"""
    tracker = GameHistoryTracker()
    tracker.reset_to_initial()
    initial = board_from_fen(FEN_START)
    tracker.record_clicked_move(FEN_START, 'red', 'h2e2', initial)

    undo = tracker.sync_position(FEN_START, 'red', initial)
    assert undo.reset is True
    assert undo.reason == 'history_discontinuity'
    snapshot = tracker.snapshot()
    assert snapshot['plies'] == 0
    assert snapshot['base_fen'] == FEN_START
    assert snapshot['discontinuities'] == 1
    assert tracker.engine_history() is None


def test_history_initializes_at_midgame_and_rejects_invalid_move():
    """从残局中途开始分析时以当前局面为基准；非法点击不会污染历史。"""
    tracker = GameHistoryTracker()
    a = board_from_fen(LONG_CHECK_A)
    status = tracker.sync_position(LONG_CHECK_A, 'red', a)
    assert status.initialized is True
    assert tracker.snapshot()['base_fen'] == LONG_CHECK_A
    assert tracker.snapshot()['plies'] == 0

    bad = tracker.record_clicked_move(LONG_CHECK_A, 'red', 'e0e1', a)
    assert bad.reason == 'invalid_click_move'
    assert tracker.snapshot()['plies'] == 0
    assert tracker.engine_history() is None


def test_history_rejects_board_fen_mismatch():
    tracker = GameHistoryTracker()
    a = board_from_fen(LONG_CHECK_A)
    bad = tracker.record_clicked_move(LONG_CHECK_B, 'red', 'd8e8', a)
    assert bad.reason == 'click_board_fen_mismatch'
    assert tracker.snapshot()['plies'] == 0


def test_build_position_command_requires_replay_to_current_position():
    """引擎命令必须由已验证的基准 FEN + moves 生成。"""
    initial = board_from_fen(FEN_START)
    after_own = board_after_move(initial, 'h2e2')
    after_reply = board_after_move(after_own, 'h9g7')
    current = board_to_fen(after_reply)
    history = {
        'base_fen': FEN_START,
        'base_side': 'w',
        'moves': ['h2e2', 'h9g7'],
        'current_fen': current,
        'side_to_move': 'w',
    }
    command, used, plies, reason = build_position_command(
        current, 'w', history)
    assert used is True
    assert plies == 2
    assert reason is None
    assert command == (
        f'position fen {FEN_START} w - - 0 1 moves h2e2 h9g7')

    # 棋盘不一致时只能回退到当前 FEN。
    command, used, plies, reason = build_position_command(
        FEN_START, 'w', history)
    assert used is False
    assert plies == 0
    assert reason == 'history_position_mismatch'
    assert command == f'position fen {FEN_START} w - - 0 1'

    # 轮到哪方不一致时也不能使用历史。
    command, used, plies, reason = build_position_command(
        current, 'b', history)
    assert used is False
    assert reason == 'history_side_mismatch'


def test_finish_analysis_passes_history_and_reports_usage():
    class _Engine:
        def __init__(self):
            self.calls = []

        def get_best_move(self, fen, **kwargs):
            self.calls.append(dict(kwargs))
            return {
                'best_move': 'h2e2', 'score': 0.2,
                'pv': ['h2e2'], 'history_used': True,
                'history_plies': 2, 'history_fallback': None,
            }

    analyzer = XiangqiAnalyzer.__new__(XiangqiAnalyzer)
    analyzer.engine = _Engine()
    analyzer._ensure_engine_started = lambda: None
    initial = board_from_fen(FEN_START)
    current = board_after_move(
        board_after_move(initial, 'h2e2'), 'h9g7')
    current_fen = board_to_fen(current)
    prepared = _prepared(current)
    history = {
        'base_fen': FEN_START, 'base_side': 'w',
        'moves': ['h2e2', 'h9g7'],
        'current_fen': current_fen, 'side_to_move': 'w',
    }
    result = analyzer.finish_analysis(
        prepared, think_time=10, move_history=history)
    assert analyzer.engine.calls[0]['move_history'] == history
    assert result['history'] == {
        'used': True, 'plies': 2, 'fallback': None}
