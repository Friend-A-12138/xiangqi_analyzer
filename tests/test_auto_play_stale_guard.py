"""自动下棋竞态防护：等待对手过渡局面拦截与搜索完成后的局面复核。"""
import numpy as np

import web.app as webapp
from src.auto_player import (EmulatorAutoPlayer, board_after_move,
                             board_to_fen, is_opponent_reply)
from src.metrics import MetricsCollector
from src.realtime_pipeline import evaluate_prepared
from src.stable_gate import StableFrameGate

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'


class _StopLoop(Exception):
    pass


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        board.append(cells)
    return board


def _prepared(board, confidence=0.9, occluded=0, side='red'):
    return {
        'fen': board_to_fen(board),
        'board': [row[:] for row in board],
        'player_side': side,
        'confidence': confidence,
        'occluded_count': occluded,
    }


def _arrow(from_xy=(10, 20), to_xy=(30, 40), move='h2e2'):
    return {
        'from_square': move[:2],
        'to_square': move[2:4],
        'side': 'red',
        'original': {'from': list(from_xy), 'to': list(to_xy), 'cell': 40},
    }


class _FakeEmulator:
    def __init__(self, frame, origin=(100, 200)):
        self.frame = frame
        self.origin = tuple(origin)
        self.emulator_name = 'MuMu'

    def capture(self, region=None):
        return self.frame

    def get_capture_origin(self):
        return self.origin


def _setup_web(tmp_path, **overrides):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    config = {
        'engine_path': 'x',
        'source_type': 'emulator',
        'source_value': 'MuMu',
        'auto_play': True,
        'emulator_control_mode': 'window',
        'analysis_interval': 1,
        'think_time': 100,
        'stable_frame_count': 1,
        'frame_diff_thresholds': {'emulator': 0.0},
    }
    config.update(overrides)
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))
    webapp.running = False
    webapp.auto_play_expected_fen = None
    webapp.auto_play_expected_board = None
    webapp.auto_play_expected_side = None
    webapp.latest_result = None
    webapp.latest_arrow = None
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.metrics.reset()


def test_is_opponent_reply_accepts_exactly_one_opponent_move():
    board_a = _expand(FEN_START)
    board_b = board_after_move(board_a, 'h2e2')
    board_c = board_after_move(board_b, 'h9g7')

    # 红方视角：B（己方走完）→ C（对手黑马走一步）
    assert is_opponent_reply(board_b, board_c, 'red') is True
    assert is_opponent_reply(board_b, board_b, 'red') is False
    assert is_opponent_reply(board_b, board_a, 'red') is False
    assert is_opponent_reply(
        board_b, board_after_move(board_c, 'a3a4'), 'red') is False
    # 黑方视角：A→B 是红方（对手）走一步
    assert is_opponent_reply(board_a, board_b, 'black') is True
    assert is_opponent_reply(board_b, board_c, 'black') is False
    assert is_opponent_reply(board_a, [[None]], 'red') is False
    assert is_opponent_reply(board_a, board_b, 'auto') is False

    expected = _expand('4k4/9/9/9/9/9/9/9/9/4K4')
    expected[4][4] = 'p'
    expected[5][4] = 'P'
    captured = [row[:] for row in expected]
    captured[4][4] = '.'
    captured[5][4] = 'p'
    assert is_opponent_reply(expected, captured, 'red') is True


def test_evaluate_prepared_rejects_transition_and_allows_opponent_reply():
    board_a = _expand(FEN_START)
    board_b = board_after_move(board_a, 'h2e2')
    board_c = board_after_move(board_b, 'h9g7')
    fen_a, fen_b = board_to_fen(board_a), board_to_fen(board_b)

    def call(board, gate, metrics, expected_board=board_b):
        return evaluate_prepared(
            _prepared(board),
            gate=gate, last_fen=fen_a, last_side='red',
            min_confidence=0.5, metrics=metrics,
            auto_expected_fen=fen_b,
            auto_expected_board=expected_board,
            auto_expected_side='red')

    # 点击后等待对手时，既不是确认局面 B、也不是对手单步回应 C 的过渡帧，
    # 在进入稳定闸门前就拒绝，不能启动引擎。
    gate = StableFrameGate(1)
    metrics = MetricsCollector()
    transition = board_after_move(board_a, 'a3a4')
    result = call(transition, gate, metrics)
    assert result.action == 'auto_transient'
    assert metrics.get('engine_submitted') == 0
    assert metrics.get('auto_transient_rejected') == 1
    assert gate.count == 0 and gate.last_fen is None

    # 己方确认局面只记 auto_own_move，不搜索。
    gate = StableFrameGate(1)
    metrics = MetricsCollector()
    result = call(board_b, gate, metrics)
    assert result.action == 'auto_own_move'
    assert metrics.get('engine_submitted') == 0
    assert metrics.get('auto_own_move_skipped') == 1

    # 对手恰好走一步后的新局面 C 才允许提交引擎。
    gate = StableFrameGate(1)
    metrics = MetricsCollector()
    result = call(board_c, gate, metrics)
    assert result.action == 'submit'
    assert metrics.get('engine_submitted') == 1
    assert metrics.get('auto_transient_rejected') == 0

    # 缺少预期局面棋盘时，宁可不搜索也不冒险点击。
    gate = StableFrameGate(1)
    metrics = MetricsCollector()
    result = call(board_c, gate, metrics, expected_board=None)
    assert result.action == 'auto_transient'
    assert metrics.get('engine_submitted') == 0


def test_analysis_loop_discards_stale_result_instead_of_clicking(
        tmp_path, monkeypatch):
    _setup_web(tmp_path)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    emulator = _FakeEmulator(frame, (100, 200))
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    board_a = _expand(FEN_START)
    board_c = board_after_move(board_a, 'h2e2')
    # 正常检测 A 后进入引擎；引擎返回前再抓一帧复核，这次画面已经变成 C。
    boards = [board_a, board_c]

    class _Analyzer:
        def __init__(self):
            self.prepare_calls = 0
            self.search_calls = 0

        def prepare_analysis(self, image):
            board = [row[:] for row in boards[self.prepare_calls]]
            self.prepare_calls += 1
            return _prepared(board)

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None):
            self.search_calls += 1
            result = dict(prepared)
            result.update({
                'best_move': 'h2e2',
                'best_move_cn': '测试走法',
                'score': 0.42,
                'arrow': _arrow(),
                'timings': {'detect': 0.01, 'recognize': 0.01,
                            'engine': 0.05},
            })
            return result

    analyzer = _Analyzer()
    clicks = []
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp, 'auto_player', EmulatorAutoPlayer(
        click_delay=0, clicker=lambda x, y: clicks.append((x, y)),
        sleeper=lambda _: None))
    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append(name))
    webapp.running = True
    webapp.frame_gate.reset()

    def stop_sleep(seconds):
        raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.prepare_calls == 2
    assert analyzer.search_calls == 1
    assert clicks == []
    assert 'analysis_result' not in events
    assert webapp.latest_result is None
    assert webapp.last_analyzed_fen is None
    counters = webapp.metrics.snapshot()['counters']
    assert counters['engine_submitted'] == 1
    assert counters['auto_stale_result_discarded'] == 1
    assert webapp.frame_gate.count == 0


def test_auto_play_result_still_current_checks_all_conditions(
        tmp_path, monkeypatch):
    _setup_web(tmp_path)
    frame = np.zeros((16, 16, 3), dtype=np.uint8)
    monkeypatch.setattr(webapp, 'emulator_capture', _FakeEmulator(frame))
    board_a = _expand(FEN_START)
    board_b = board_after_move(board_a, 'h2e2')
    board_c = board_after_move(board_b, 'h9g7')
    result = {'fen': board_to_fen(board_a), 'player_side': 'red'}

    class _Analyzer:
        next_prepared = None

        def prepare_analysis(self, image):
            return self.next_prepared

    analyzer = _Analyzer()
    monkeypatch.setattr(webapp, 'analyzer', analyzer)

    analyzer.next_prepared = _prepared(board_a)
    assert webapp._auto_play_result_still_current(result) == (True, '')

    analyzer.next_prepared = _prepared(board_c)
    assert webapp._auto_play_result_still_current(result) == (
        False, '棋盘局面已变化')

    analyzer.next_prepared = _prepared(board_a, occluded=2)
    assert webapp._auto_play_result_still_current(result) == (
        False, '当前画面有遮挡（2 处）')

    analyzer.next_prepared = _prepared(board_a, confidence=0.1)
    ok, reason = webapp._auto_play_result_still_current(result)
    assert ok is False and '置信度不足' in reason

    analyzer.next_prepared = None
    assert webapp._auto_play_result_still_current(result) == (
        False, '当前画面未检测到棋盘')

    # 即使重新识别到的恰好是“己方刚走完的确认局面”，也不允许点击。
    webapp.auto_play_expected_fen = board_to_fen(board_b)
    analysis = {'fen': board_to_fen(board_b), 'player_side': 'red'}
    analyzer.next_prepared = _prepared(board_b)
    assert webapp._auto_play_result_still_current(analysis) == (
        False, '当前是己方走子后的确认局面，尚未轮到己方')
