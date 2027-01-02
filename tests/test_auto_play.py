"""自动下棋：走法后局面计算、屏幕坐标换算、窗口原点与题目/回合同步"""
import logging
import sys
import types

import numpy as np
import pytest

import web.app as webapp
from src.auto_player import (EmulatorAutoPlayer, board_after_move,
                             board_to_fen, expected_fen_after_move,
                             move_screen_points)
from src.config import default_config, normalize_config
from src.stream_processor import EmulatorCapture, ScreenCapture

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        board.append(cells)
    return board


class _StopLoop(Exception):
    pass


class _FakeWindow:
    left = 100
    top = 200
    width = 800
    height = 600
    isMinimized = False


def _arrow(from_xy, to_xy, move='h2e2'):
    return {
        'from_square': move[:2],
        'to_square': move[2:4],
        'side': 'red',
        'original': {'from': list(from_xy), 'to': list(to_xy), 'cell': 40},
        'board': {'from': [1, 1], 'to': [2, 2], 'cell': 40},
    }


def _result(board, move, from_xy=(10, 20), to_xy=(30, 40)):
    return {
        'fen': board_to_fen(board),
        'board': board,
        'best_move': move,
        'arrow': _arrow(from_xy, to_xy, move),
        'player_side': 'red',
        'player_side_mode': 'red',
        'confidence': 0.9,
        'occluded_count': 0,
        'detect_time': 0.01,
        'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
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
        'analysis_interval': 1,
        'think_time': 100,
        'stable_frame_count': 1,
        'frame_diff_thresholds': {'emulator': 0.0},
        'auto_play': True,
    }
    config.update(overrides)
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))
    webapp.auto_play_expected_fen = None
    webapp.auto_play_expected_board = None
    webapp.auto_play_expected_side = None


def test_expected_fen_after_move_and_capture():
    board = _expand(FEN_START)
    expected_board = _expand(
        'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C2C4/9/RNBAKABNR')

    after = board_after_move(board, 'h2e2')

    assert after == expected_board
    assert board == _expand(FEN_START)       # 原棋盘不被修改
    assert expected_fen_after_move(board, 'h2e2') == board_to_fen(expected_board)
    assert board_after_move(board, 'e5e6') is None   # 起点无棋子
    assert board_after_move(board, 'bad') is None


def test_move_screen_points_adds_window_origin_and_rounds():
    arrow = _arrow((12.4, 34.6), (80.2, 90.8), 'h2e2')
    points = move_screen_points(arrow, (100, 200))
    assert points == ((112, 235), (180, 291))

    assert move_screen_points({'original': None}, (100, 200)) is None
    assert move_screen_points(arrow, None) is None
    assert move_screen_points(arrow, ('bad', 200)) is None


def test_auto_player_clicks_start_then_destination_with_pause():
    clicks = []
    sleeps = []
    player = EmulatorAutoPlayer(click_delay=0.12,
                                clicker=lambda x, y: clicks.append((x, y)),
                                sleeper=sleeps.append)
    arrow = _arrow((10, 20), (30, 40), 'h2e2')

    assert player.play(arrow, (100, 200)) is True
    assert clicks == [(110, 220), (130, 240)]
    assert sleeps == [0.12]
    assert player.play({'original': None}, (100, 200)) is False
    assert clicks == [(110, 220), (130, 240)]


def test_auto_player_click_failure_is_reported_without_raising():
    calls = []

    def bad_click(x, y):
        calls.append((x, y))
        raise RuntimeError('mouse blocked')

    player = EmulatorAutoPlayer(clicker=bad_click, sleeper=lambda _: None)
    assert player.play(_arrow((1, 2), (3, 4)), (10, 20)) is False
    assert calls == [(11, 22)]


def test_auto_player_disables_and_restores_pyautogui_pause(monkeypatch):
    """点击期间临时关闭 pyautogui 的全局 PAUSE，成功或失败后都恢复"""
    fake_pyautogui = types.SimpleNamespace(PAUSE=0.1)
    pauses = []
    clicks = []

    def click_ok(x, y):
        pauses.append(fake_pyautogui.PAUSE)
        clicks.append((x, y))

    fake_pyautogui.click = click_ok
    monkeypatch.setitem(sys.modules, 'pyautogui', fake_pyautogui)
    player = EmulatorAutoPlayer(click_delay=0, sleeper=lambda _: None)
    arrow = _arrow((1, 2), (3, 4))

    assert player.play(arrow, (10, 20)) is True
    assert pauses == [0, 0]
    assert clicks == [(11, 22), (13, 24)]
    assert fake_pyautogui.PAUSE == 0.1

    def click_failed(x, y):
        pauses.append(fake_pyautogui.PAUSE)
        raise RuntimeError('mouse blocked')

    fake_pyautogui.click = click_failed
    assert player.play(arrow, (10, 20)) is False
    assert pauses[-1] == 0
    assert fake_pyautogui.PAUSE == 0.1


def test_window_rect_and_capture_origin_from_pyautogui(monkeypatch):
    window = _FakeWindow()
    fake_pyautogui = types.SimpleNamespace(
        getWindowsWithTitle=lambda title: [window] if title == 'MuMu' else [])
    monkeypatch.setitem(sys.modules, 'pyautogui', fake_pyautogui)
    capture = object.__new__(ScreenCapture)
    capture.capture_method = 'pyautogui'

    assert capture.get_window_rect('MuMu') == (100, 200, 800, 600)
    assert capture.get_window_rect('Unknown') is None
    window.isMinimized = True
    assert capture.get_window_rect('MuMu') is None
    window.isMinimized = False

    emulator = object.__new__(EmulatorCapture)
    emulator.emulator_name = 'MuMu'
    emulator.window_title = 'MuMu'
    emulator.screen_capture = capture
    assert emulator.get_capture_origin() == (100, 200)


def test_auto_play_setting_defaults_off_and_roundtrips(tmp_path, monkeypatch):
    assert default_config()['auto_play'] is False
    assert normalize_config({'auto_play': 'true'})['auto_play'] is True
    _setup_web(tmp_path, auto_play=False)
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})

    response = client.post('/api/config', json={'auto_play': True})
    assert response.status_code == 200
    assert response.get_json()['config']['auto_play'] is True
    page = client.get('/settings').get_data(as_text=True)
    assert 'id="auto-play"' in page
    assert 'auto_play: document.getElementById(\'auto-play\').checked' in page


def test_auto_play_clicks_only_for_emulator_real_result_matching_window(
        tmp_path, monkeypatch):
    _setup_web(tmp_path)
    clicks = []
    monkeypatch.setattr(webapp, 'auto_player',
                        EmulatorAutoPlayer(click_delay=0,
                                           clicker=lambda x, y: clicks.append((x, y)),
                                           sleeper=lambda _: None))
    monkeypatch.setattr(webapp, 'auto_play_expected_fen', None)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    emulator = _FakeEmulator(frame)
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    result = _result(_expand(FEN_START), 'h2e2')

    # 非模拟器、关闭开关、模拟结果、窗口位置变化都不能触发点击
    monkeypatch.setitem(webapp.analysis_config, 'auto_play', False)
    assert webapp._maybe_auto_play(result, (100, 200)) is False
    monkeypatch.setitem(webapp.analysis_config, 'auto_play', True)
    monkeypatch.setitem(webapp.analysis_config, 'source_type', 'stream')
    assert webapp._maybe_auto_play(result, (100, 200)) is False
    monkeypatch.setitem(webapp.analysis_config, 'source_type', 'emulator')
    result_mock = dict(result, mock=True)
    assert webapp._maybe_auto_play(result_mock, (100, 200)) is False
    emulator.origin = (999, 999)
    assert webapp._maybe_auto_play(result, (100, 200)) is False
    assert clicks == []

    emulator.origin = (100, 200)
    assert webapp._maybe_auto_play(result, (100, 200)) is True
    assert clicks == [(110, 220), (130, 240)]


def test_auto_play_waits_for_opponent_after_own_move(tmp_path, monkeypatch):
    _setup_web(tmp_path)
    clicks = []
    monkeypatch.setattr(webapp, 'auto_player',
                        EmulatorAutoPlayer(click_delay=0,
                                           clicker=lambda x, y: clicks.append((x, y)),
                                           sleeper=lambda _: None))
    monkeypatch.setattr(webapp, 'auto_play_expected_fen', None)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    monkeypatch.setattr(webapp, 'emulator_capture', _FakeEmulator(frame))

    board_a = _expand(FEN_START)
    result_a = _result(board_a, 'h2e2')
    board_b = board_after_move(board_a, 'h2e2')
    board_c = board_after_move(board_b, 'h9g7')

    # 第一步：轮到己方，点击并记住点击后应到达的局面 B
    assert webapp._maybe_auto_play(result_a, (100, 200)) is True
    assert clicks == [(110, 220), (130, 240)]
    assert webapp.auto_play_expected_fen == board_to_fen(board_b)

    # 分析到 B：这是己方刚走完的棋盘，轮到对手，不能继续点
    result_b = _result(board_b, 'h9g7', (50, 60), (70, 80))
    assert webapp._maybe_auto_play(result_b, (100, 200)) is False
    assert clicks == [(110, 220), (130, 240)]

    # 对手走子后局面变成 C：轮到己方，才允许再次点击
    result_c = _result(board_c, 'a3a4', (5, 6), (7, 8))
    assert webapp._maybe_auto_play(result_c, (100, 200)) is True
    assert clicks == [(110, 220), (130, 240), (105, 206), (107, 208)]
    assert webapp.auto_play_expected_fen == expected_fen_after_move(board_c, 'a3a4')


def test_analysis_loop_triggers_auto_play_after_engine_result(
        tmp_path, monkeypatch):
    _setup_web(tmp_path)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    origin = (100, 200)
    emulator = _FakeEmulator(frame, origin)
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)
    board = _expand(FEN_START)

    class _Analyzer:
        def __init__(self):
            self.search_calls = 0

        def prepare_analysis(self, image):
            return {
                'fen': FEN_START,
                'board': _expand(FEN_START),
                'player_side': 'red',
                'player_side_mode': 'red',
                'confidence': 0.9,
                'occluded_count': 0,
                'detect_time': 0.01,
                'keypoints': None,
                'timings': {'detect': 0.01, 'recognize': 0.01},
            }

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None, **kwargs):
            self.search_calls += 1
            result = dict(prepared)
            result.update({
                'best_move': 'h2e2',
                'best_move_cn': '炮二平五',
                'score': 0.42,
                'arrow': _arrow((10, 20), (30, 40), 'h2e2'),
                'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
            })
            return result

    analyzer = _Analyzer()
    clicks = []
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp, 'auto_player',
                        EmulatorAutoPlayer(click_delay=0,
                                           clicker=lambda x, y: clicks.append((x, y)),
                                           sleeper=lambda _: None))
    monkeypatch.setattr(webapp, 'auto_play_expected_fen', None)
    monkeypatch.setattr(webapp.socketio, 'emit', lambda *args, **kwargs: None)
    webapp.latest_arrow = None
    webapp.latest_result = None
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.running = True
    webapp.metrics.reset()
    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= 1:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.search_calls == 1
    assert clicks == [(110, 220), (130, 240)]
    assert webapp.auto_play_expected_fen == board_to_fen(board_after_move(board, 'h2e2'))


def test_analysis_loop_skips_engine_for_own_move_and_resumes(
        tmp_path, monkeypatch, caplog):
    """己方点击后的预期局面跳过引擎；对手走子后恢复搜索和自动点击"""
    caplog.set_level(logging.INFO)
    _setup_web(tmp_path)
    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    emulator = _FakeEmulator(frame, (100, 200))
    monkeypatch.setattr(webapp, 'emulator_capture', emulator)

    board_a = _expand(FEN_START)
    board_b = board_after_move(board_a, 'h2e2')
    board_c = board_after_move(board_b, 'h9g7')
    # 每轮主检测之后，引擎返回前还会重新抓帧复核一次，因此 A、C 各出现
    # 两次；B 是己方走子确认局，不进入引擎也不再复核。
    boards = [board_a, board_a, board_b, board_c, board_c]

    class _Analyzer:
        def __init__(self):
            self.prepare_calls = 0
            self.search_calls = 0

        def prepare_analysis(self, image):
            board = [row[:] for row in boards[self.prepare_calls]]
            self.prepare_calls += 1
            return {
                'fen': board_to_fen(board),
                'board': board,
                'player_side': 'red',
                'player_side_mode': 'red',
                'confidence': 0.9,
                'occluded_count': 0,
                'detect_time': 0.01,
                'keypoints': None,
                'timings': {'detect': 0.01, 'recognize': 0.01},
            }

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None, **kwargs):
            self.search_calls += 1
            fen = prepared['fen']
            if fen == board_to_fen(board_a):
                move, from_xy, to_xy = 'h2e2', (10, 20), (30, 40)
            elif fen == board_to_fen(board_c):
                move, from_xy, to_xy = 'a3a4', (5, 6), (7, 8)
            else:
                raise AssertionError('己方点击后的确认性局面不应再提交引擎')
            result = dict(prepared)
            result.update({
                'best_move': move,
                'best_move_cn': '测试走法',
                'score': 0.42,
                'arrow': _arrow(from_xy, to_xy, move),
                'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
            })
            return result

    analyzer = _Analyzer()
    clicks = []
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp, 'auto_player',
                        EmulatorAutoPlayer(click_delay=0,
                                           clicker=lambda x, y: clicks.append((x, y)),
                                           sleeper=lambda _: None))
    monkeypatch.setattr(webapp, 'auto_play_expected_fen', None)
    monkeypatch.setattr(webapp, 'auto_play_expected_board', None)
    monkeypatch.setattr(webapp, 'auto_play_expected_side', None)
    monkeypatch.setattr(webapp.socketio, 'emit', lambda *args, **kwargs: None)
    webapp.latest_arrow = None
    webapp.latest_result = None
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.frame_gate.reset()
    webapp.running = True
    webapp.metrics.reset()
    sleeps = []

    def stop_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    # 局面 A 搜索并点击 -> B 仅识别并跳过引擎 -> C 重新搜索并点击
    assert analyzer.prepare_calls == 5
    assert analyzer.search_calls == 2
    assert clicks == [(110, 220), (130, 240), (105, 206), (107, 208)]
    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_passed'] == 3
    assert counters['engine_submitted'] == 2
    assert counters['auto_own_move_skipped'] == 1
    assert counters.get('fen_dedup_skipped', 0) == 0
    assert '己方走子已生效，跳过引擎搜索，等待对手走子' in caplog.text

    # 循环休眠按“固定开始节拍”扣除本轮处理耗时，而不是固定再睡满 1 秒
    assert len(sleeps) >= 3
    assert all(0.0 <= seconds < 1.0 for seconds in sleeps[:3])
