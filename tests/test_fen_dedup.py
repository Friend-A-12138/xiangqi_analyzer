"""稳定 FEN 去重：同一 FEN 不重复提交引擎、不重复推送"""
import logging

import numpy as np
import pytest

import web.app as webapp

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'
FEN_B = '3k5/9/9/9/9/9/9/9/9/4K4'


class _Capture:
    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture_window(self, region=None):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame


class _StopLoop(Exception):
    pass


class _DedupAnalyzer:
    def __init__(self, fens, sides=None):
        self.fens = fens
        self.sides = sides
        self.index = 0
        self.finished = []
        self.finished_sides = []

    def prepare_analysis(self, image):
        idx = min(self.index, len(self.fens) - 1)
        fen = self.fens[idx]
        prepared = {
            'fen': fen,
            'confidence': 0.9,
            'occluded_count': 0,
            'detect_time': 0.01,
            'keypoints': None,
            'timings': {'detect': 0.01, 'recognize': 0.01},
        }
        if self.sides is not None:
            prepared['player_side'] = self.sides[min(idx, len(self.sides) - 1)]
            prepared['player_side_mode'] = 'auto'
        self.index += 1
        return prepared

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.finished.append(prepared['fen'])
        self.finished_sides.append(prepared.get('player_side'))
        result = dict(prepared)
        result.update({
            'arrow': None,
            'best_move': 'h2e2',
            'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
        })
        return result


def test_loop_skips_repeated_fen_and_counts(tmp_path, monkeypatch, caplog):
    """连续 5 帧 FEN_A 只提交一次引擎；换 FEN_B 后再次提交"""
    caplog.set_level(logging.INFO)
    frames = [np.full((32, 32, 3), i, dtype=np.uint8) for i in range(8)]
    fens = [FEN_A] * 5 + [FEN_B] * 3

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 1, 'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Capture(frames))

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    analyzer = _DedupAnalyzer(fens)
    webapp.analyzer = analyzer
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.running = True
    webapp.metrics.reset()

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= len(fens):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.index == 8
    assert analyzer.finished == [FEN_A, FEN_B]
    assert webapp.last_analyzed_fen == FEN_B

    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_passed'] == 8
    assert counters['fen_dedup_skipped'] == 6
    assert len([name for name, _ in events if name == 'analysis_result']) == 2
    assert 'FEN 未变化，跳过重复引擎提交' in caplog.text


def test_dedup_key_includes_player_side(tmp_path, monkeypatch, caplog):
    """R02: auto 从红切到黑后，同一 FEN 需按黑方重新搜索，不能命中去重"""
    caplog.set_level(logging.INFO)
    frames = [np.full((32, 32, 3), i, dtype=np.uint8) for i in range(6)]
    fens = [FEN_A] * 6
    sides = ['red'] * 3 + ['black'] * 3

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 3, 'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Capture(frames))

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    analyzer = _DedupAnalyzer(fens, sides)
    webapp.analyzer = analyzer
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.last_analyzed_side = None
    webapp.running = True
    webapp.metrics.reset()

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= len(fens):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.finished == [FEN_A, FEN_A]
    assert analyzer.finished_sides == ['red', 'black']
    assert webapp.last_analyzed_side == 'black'

    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_passed'] == 4
    assert counters['fen_dedup_skipped'] == 2
    assert len([name for name, _ in events if name == 'analysis_result']) == 2


def _logged_in_client(tmp_path, monkeypatch):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'C:/fake/pikafish.exe'},
                    config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def test_dedup_cache_cleared_on_stop_and_config_update(tmp_path, monkeypatch):
    client = _logged_in_client(tmp_path, monkeypatch)

    webapp.last_analyzed_fen = 'OLD'
    assert client.post('/api/stop').status_code == 200
    assert webapp.last_analyzed_fen is None

    webapp.last_analyzed_fen = 'OLD'
    assert client.post('/api/config', json={'think_time': 600}).status_code == 200
    assert webapp.last_analyzed_fen is None


def test_dedup_cache_cleared_on_start(tmp_path, monkeypatch):
    client = _logged_in_client(tmp_path, monkeypatch)
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (object(), None))
    monkeypatch.setattr(webapp, 'capture_loop', lambda: None)
    monkeypatch.setattr(webapp, 'analysis_loop', lambda: None)
    webapp.running = False
    webapp.last_analyzed_fen = 'OLD'

    response = client.post('/api/start')

    assert response.status_code == 200
    assert webapp.last_analyzed_fen is None
    client.post('/api/stop')
    webapp.running = False
