"""T02：变招——整局局面历史、重复触发、候选过滤与自动下棋集成。"""
import queue

import numpy as np
import pytest

import src.chess_analyzer as analyzer_module
import web.app as webapp
from src.auto_player import (EmulatorAutoPlayer, board_after_move,
                             board_to_fen, expected_fen_after_move)
from src.chess_analyzer import (PikafishEngine, XiangqiAnalyzer,
                                parse_uci_info)
from src.config import default_config, normalize_config
from src.variation import (VariationTracker,
                           filter_variation_candidates)

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        board.append(cells)
    return board


def _prepared(board, side='red'):
    return {
        'fen': board_to_fen(board),
        'board': [row[:] for row in board],
        'player_side': side,
        'confidence': 0.9,
        'occluded_count': 0,
        'keypoints': None,
        'timings': {'detect': 0.01, 'recognize': 0.01},
    }


def _arrow():
    return {
        'from_square': 'h2', 'to_square': 'e2', 'side': 'red',
        'original': {'from': [10, 20], 'to': [30, 40], 'cell': 40},
    }


def test_variation_tracker_repeat_count_includes_first_and_resets():
    """连续稳定帧不重复计数；同一局面第 2 次到达才触发，阈值 3 时第 3 次。"""
    tracker = VariationTracker(threshold=2)
    assert tracker.mark_initial_arrival() is True
    initial = _expand(FEN_START)
    fen = board_to_fen(initial)

    first = tracker.begin_position(fen, 'red', board=initial)
    assert first.occurrence == 1 and first.new_arrival is True
    assert first.should_vary is False
    same_frame = tracker.begin_position(fen, 'red', board=initial)
    assert same_frame.occurrence == 1 and same_frame.new_arrival is False
    # 同一局初始局面连续出现不会反复清空历史
    assert tracker.mark_initial_arrival() is False
    assert tracker.snapshot()['positions'] == 1

    tracker.record_move(fen, 'red', 'h2e2', initial)
    board_after = board_after_move(initial, 'h2e2')
    after_h2e2 = board_to_fen(board_after)
    # 先经过另一个决策局面（真实循环至少 4 步），再回到初始局面
    tracker.begin_position(after_h2e2, 'red', board=board_after)
    second = tracker.begin_position(fen, 'red', board=initial)
    assert second.occurrence == 2 and second.new_arrival is True
    assert second.should_vary is True
    assert second.used_moves == ('h2e2',)
    outcome = expected_fen_after_move(initial, 'h2e2')
    assert outcome in second.visited_fens

    third_tracker = VariationTracker(threshold=3)
    third_tracker.begin_position(fen, 'red', board=initial)
    third_tracker.record_move(fen, 'red', 'h2e2', initial)
    third_tracker.begin_position(after_h2e2, 'red', board=board_after)
    assert third_tracker.begin_position(
        fen, 'red', board=initial).should_vary is False
    third_tracker.record_move(fen, 'red', 'b2e2', initial)
    third_tracker.begin_position(after_h2e2, 'red', board=board_after)
    third = third_tracker.begin_position(fen, 'red', board=initial)
    assert third.occurrence == 3
    assert third.should_vary is True

    # 已走过一步后再次检测到初始局面（新局）才会清空历史
    assert tracker.mark_initial_arrival() is True
    assert tracker.snapshot()['positions'] == 0


def test_variation_tracker_clears_history_when_browsing_back_to_last_decision():
    """回到上一次决策局面视为悔棋：清空局面历史并从该局面重新计数。"""
    tracker = VariationTracker(threshold=2)
    initial = _expand(FEN_START)
    fen_a = board_to_fen(initial)
    tracker.begin_position(fen_a, 'red', board=initial)
    tracker.record_move(fen_a, 'red', 'h2e2', initial)
    board_b = board_after_move(initial, 'h2e2')
    fen_b = board_to_fen(board_b)
    tracker.begin_position(fen_b, 'red', board=board_b)
    tracker.record_move(fen_b, 'red', 'a3a4', board_b)

    undo = tracker.begin_position(fen_b, 'red', board=board_b)
    assert undo.history_reset is True
    assert undo.new_arrival is True
    assert undo.occurrence == 1
    assert undo.should_vary is False
    snapshot = tracker.snapshot()
    assert snapshot['positions'] == 1
    assert snapshot['used_moves'] == 0
    assert snapshot['undo_resets'] == 1


def test_variation_covers_longer_our_turn_cycles():
    """我们的决策局面经过 2/4/6 个不同局面后回到同一点，第 2 次到达即触发。"""
    for cycle_length in (2, 4, 6):
        tracker = VariationTracker(threshold=2)
        positions = [f'cycle-{index}' for index in range(cycle_length)]
        for index, fen in enumerate(positions):
            plan = tracker.begin_position(fen, 'red')
            assert plan.occurrence == 1
            assert plan.should_vary is False
            tracker.record_move(fen, 'red', f'move{index}')
        back = tracker.begin_position(positions[0], 'red')
        assert back.occurrence == 2
        assert back.should_vary is True
        assert back.used_moves == ('move0',)


def test_filter_variation_candidates_rejects_used_repeated_and_invalid():
    """候选过滤：已用走法、走子后回到已出现局面、无法计算的走法均排除。"""
    initial = _expand(FEN_START)
    after_h2e2 = board_after_move(initial, 'h2e2')
    candidates = [
        {'move': 'h2e2', 'score': 0.5},
        {'move': 'b2e2', 'score': 0.4},
        {'move': 'bad', 'score': 0.1},
    ]
    allowed, rejected = filter_variation_candidates(
        candidates, initial, avoid_moves={'h2e2'},
        avoid_fens={board_to_fen(after_h2e2)})
    assert [item['move'] for item in allowed] == ['b2e2']
    reasons = {item['move']: item['reason'] for item in rejected}
    assert reasons['h2e2'] == 'used_move'
    assert reasons['bad'] == 'invalid_move'

    outcome = expected_fen_after_move(initial, 'h2e2')
    allowed, rejected = filter_variation_candidates(
        [{'move': 'h2e2', 'score': 0.5}], initial, avoid_fens={outcome})
    assert allowed == []
    assert rejected[0]['reason'] == 'repeated_position'


def _fake_engine(reply):
    class _Engine:
        def __init__(self):
            self.calls = []

        def get_best_move(self, fen, **kwargs):
            self.calls.append(dict(kwargs))
            return dict(reply)

    return _Engine()


def _finish_with(reply, prepared, **kwargs):
    analyzer = XiangqiAnalyzer.__new__(XiangqiAnalyzer)
    analyzer.engine = _fake_engine(reply)
    analyzer._ensure_engine_started = lambda: None
    result = analyzer.finish_analysis(prepared, think_time=100, **kwargs)
    return result, analyzer.engine.calls


def test_finish_analysis_variation_only_when_requested_keeps_manual_best():
    """手动分析（默认参数）仍用引擎最佳着；变招请求时过滤并换招。"""
    initial = _expand(FEN_START)
    prepared = _prepared(initial)
    reply = {
        'best_move': 'h2e2', 'score': 0.5,
        'pv': ['h2e2', 'h9g7'],
        'candidates': [
            {'move': 'h2e2', 'score': 0.5, 'pv': ['h2e2']},
            {'move': 'b2e2', 'score': 0.4, 'pv': ['b2e2']},
        ],
    }
    manual, calls = _finish_with(reply, prepared)
    assert manual['best_move'] == 'h2e2'
    assert 'variation' not in manual
    assert 'multipv' not in calls[0]

    varied, calls = _finish_with(
        reply, prepared, multipv=4, avoid_moves=['h2e2'],
        avoid_fens=[board_to_fen(initial),
                    expected_fen_after_move(initial, 'h2e2')])
    assert calls[0]['multipv'] == 4
    assert varied['best_move'] == 'b2e2'
    assert varied['variation']['alternative_found'] is True
    assert varied['variation']['original_best_move'] == 'h2e2'


def test_finish_analysis_variation_without_alternative_marks_autoplay_pause():
    """所有候选都会被排除时保留最佳着（供展示），但标记无替代走法。"""
    initial = _expand(FEN_START)
    prepared = _prepared(initial)
    reply = {
        'best_move': 'h2e2', 'score': 0.5,
        'candidates': [{'move': 'h2e2', 'score': 0.5},
                       {'move': 'b2e2', 'score': 0.4}],
    }
    result, _ = _finish_with(
        reply, prepared, multipv=4,
        avoid_moves=['h2e2', 'b2e2'], avoid_fens=[])
    assert result['best_move'] == 'h2e2'
    assert result['variation']['alternative_found'] is False
    assert result['variation']['reason'] == 'no_alternative'


def test_parse_uci_info_multipv():
    info = parse_uci_info(
        'info depth 12 seldepth 18 multipv 2 score cp 35 nodes 100 pv b2e2 h9g7')
    assert info['multipv'] == 2
    assert info['move'] == 'b2e2'
    assert info['pv'] == ['b2e2', 'h9g7']
    assert info['score'] == pytest.approx(0.35)


class _MultiPvStdout:
    def __init__(self):
        self.lines = queue.Queue()

    def feed(self, *lines):
        for line in lines:
            self.lines.put(line)

    def readline(self):
        return self.lines.get() + '\n'


class _MultiPvStdin:
    def __init__(self, out):
        self.out = out
        self.commands = []
        self.multipv = 1

    def write(self, text):
        command = text.strip()
        self.commands.append(command)
        if command == 'uci':
            self.out.feed('id name Fake', 'uciok')
        elif command == 'isready':
            self.out.feed('readyok')
        elif command.startswith('setoption name MultiPV value '):
            self.multipv = int(command.rsplit(' ', 1)[-1])
        elif command.startswith('go'):
            if self.multipv > 1:
                self.out.feed(
                    'info depth 12 multipv 1 score cp 40 pv h2e2 h9g7',
                    'info depth 12 multipv 2 score cp 25 pv b2e2 h9g7',
                    'info depth 12 multipv 3 score cp 10 pv h0g2 h9g7',
                    'bestmove h2e2')
            else:
                self.out.feed(
                    'info depth 10 score cp 42 pv h2e2 h9g7',
                    'bestmove h2e2')

    def flush(self):
        pass


class _MultiPvProcess:
    def __init__(self):
        self.stdout = _MultiPvStdout()
        self.stdin = _MultiPvStdin(self.stdout)
        self.returncode = None

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = 0


def test_engine_requests_and_parses_multipv(tmp_path, monkeypatch):
    """MultiPV 搜索返回按引擎排序的候选，并在后续普通搜索恢复 MultiPV=1。"""
    engine_path = tmp_path / 'pikafish.exe'
    engine_path.write_bytes(b'fake')
    process = _MultiPvProcess()
    monkeypatch.setattr(analyzer_module.subprocess, 'Popen',
                        lambda *args, **kwargs: process)
    engine = PikafishEngine(str(engine_path))

    result = engine.get_best_move(FEN_START, think_time=10,
                                  side_to_move='w', multipv=3)
    assert result['best_move'] == 'h2e2'
    assert [item['move'] for item in result['candidates']] == [
        'h2e2', 'b2e2', 'h0g2']
    assert result['candidates'][1]['score'] == pytest.approx(0.25)
    assert 'setoption name MultiPV value 3' in process.stdin.commands

    result = engine.get_best_move(FEN_START, think_time=10,
                                  side_to_move='w')
    assert 'setoption name MultiPV value 1' in process.stdin.commands
    assert [item['move'] for item in result['candidates']] == ['h2e2']


def test_variation_config_defaults_and_clamping():
    config = default_config()
    assert config['variation_enabled'] is False
    assert config['variation_threshold'] == 2
    normalized = normalize_config({
        'variation_enabled': 'true', 'variation_threshold': 99})
    assert normalized['variation_enabled'] is True
    assert normalized['variation_threshold'] == 10
    assert normalize_config({'variation_threshold': 1})[
        'variation_threshold'] == 2


def test_settings_page_exposes_variation_controls_and_saves(tmp_path):
    """设置页可开关变招、配置 2–10 阈值，并通过 /api/config 持久化。"""
    _setup_variation_web(tmp_path, variation_enabled=False,
                         variation_threshold=2)
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    page = client.get('/settings').get_data(as_text=True)
    assert 'variation-enabled' in page
    assert 'variation-threshold' in page
    assert '手动分析仍显示最佳着' in page

    response = client.post('/api/config', json={
        'variation_enabled': True,
        'variation_threshold': 3,
    })
    body = response.get_json()
    assert response.status_code == 200
    assert body['success'] is True
    assert webapp.analysis_config['variation_enabled'] is True
    assert webapp.analysis_config['variation_threshold'] == 3
    page = client.get('/settings').get_data(as_text=True)
    assert 'checked' in page
    assert 'value="3"' in page


class _StopLoop(Exception):
    pass


class _FakeEmulator:
    def __init__(self, frames, origin=(100, 200)):
        self.frames = frames
        self.origin = tuple(origin)
        self.control_mode = 'window'
        self.emulator_name = 'MuMu'

    def capture(self, region=None):
        frame = self.frames[min(_FakeEmulator.index, len(self.frames) - 1)]
        _FakeEmulator.index += 1
        return frame

    def get_capture_origin(self):
        return self.origin


_FakeEmulator.index = 0


def _setup_variation_web(tmp_path, **overrides):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    config = {
        'engine_path': 'x',
        'source_type': 'emulator',
        'source_value': 'MuMu',
        'auto_play': True,
        'variation_enabled': True,
        'variation_threshold': 2,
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
    _FakeEmulator.index = 0


def _cycle_boards():
    a = _expand(FEN_START)
    b = board_after_move(a, 'h2e2')
    c = board_after_move(b, 'h9g7')
    d = board_after_move(c, 'e2h2')
    return a, b, c, d


def test_analysis_loop_triggers_variation_on_second_occurrence(
        tmp_path, monkeypatch):
    """自动下棋 4 步循环回到同一局面：第 2 次请求多候选，排除上一步并点击替代着。"""
    _setup_variation_web(tmp_path)
    a, b, c, d = _cycle_boards()
    frames = []
    boards = [a, c, d, a, a]
    for index in range(len(boards)):
        frame = np.zeros((240, 320, 3), dtype=np.uint8)
        frame[0, 0] = (index + 1, index + 1, index + 1)
        frames.append(frame)

    emulator = _FakeEmulator(frames)
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    clicks = []
    monkeypatch.setattr(webapp, 'auto_player', EmulatorAutoPlayer(
        click_delay=0, clicker=lambda x, y: clicks.append((x, y)),
        sleeper=lambda _: None))

    class _Analyzer:
        def __init__(self):
            self.prepare_calls = 0
            self.finish_calls = []

        def prepare_analysis(self, frame):
            index = int(frame[0, 0, 0]) - 1
            self.prepare_calls += 1
            return _prepared(boards[index])

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None, **kwargs):
            self.finish_calls.append(dict(kwargs))
            result = dict(prepared)
            is_variation = 'multipv' in kwargs
            result.update({
                'best_move': 'b2e2' if is_variation else (
                    'e2h2' if prepared['fen'] == board_to_fen(c) else 'h2e2'),
                'score': 0.4,
                'arrow': _arrow(),
                'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.01},
            })
            if is_variation:
                result['variation'] = {
                    'triggered': True,
                    'alternative_found': True,
                    'original_best_move': 'h2e2',
                    'selected_move': 'b2e2',
                }
            return result

    analyzer = _Analyzer()
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp, '_auto_play_result_still_current',
                        lambda result: (True, ''))
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: None)
    webapp.running = True
    sleeps = []

    def stop_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 5:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.prepare_calls == 5
    assert len(analyzer.finish_calls) == 3
    for index, kwargs in enumerate(analyzer.finish_calls):
        if index == 2:
            assert kwargs['multipv'] == 4
            assert 'h2e2' in kwargs['avoid_moves']
            assert board_to_fen(a) in kwargs['avoid_fens']
        else:
            assert 'multipv' not in kwargs
    # 第一次 A 点击 h2e2；C 点击 e2h2；回到 A 时变招点击 b2e2
    assert clicks == [(110, 220), (130, 240)] * 3
    counters = webapp.metrics.snapshot()['counters']
    assert counters['variation_triggered'] == 1
    assert counters['variation_alternative_chosen'] == 1
    assert counters['variation_clicked'] == 1
    assert counters.get('variation_no_alternative', 0) == 0
    assert webapp.variation_tracker.snapshot()['positions'] == 2
    assert webapp.variation_tracker.snapshot()['repeated_positions'] == 1
    assert webapp.variation_tracker.snapshot()['used_moves'] == 3
    assert webapp.variation_pause_reason == ''


def test_maybe_auto_play_pauses_without_alternative(tmp_path, monkeypatch):
    """无替代走法时只跳过点击并给出暂停说明，不消耗点击/预期局面。"""
    _setup_variation_web(tmp_path)
    initial = _expand(FEN_START)
    emulator = _FakeEmulator([np.zeros((16, 16, 3), dtype=np.uint8)])
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    clicks = []
    monkeypatch.setattr(webapp, 'auto_player', EmulatorAutoPlayer(
        click_delay=0, clicker=lambda x, y: clicks.append((x, y)),
        sleeper=lambda _: None))
    result = _prepared(initial)
    result.update({
        'best_move': 'h2e2', 'arrow': _arrow(), 'score': 0.5,
        'variation': {'triggered': True, 'alternative_found': False,
                      'reason': 'no_alternative'},
    })
    assert webapp._maybe_auto_play(result, (100, 200)) is False
    assert clicks == []
    assert webapp.auto_play_expected_fen is None
    assert webapp.variation_pause_reason

    manual = _prepared(initial)
    manual.update({'best_move': 'h2e2', 'arrow': _arrow()})
    assert webapp._maybe_auto_play(manual, (100, 200)) is True
    assert clicks == [(110, 220), (130, 240)]
    assert webapp.variation_pause_reason == ''
