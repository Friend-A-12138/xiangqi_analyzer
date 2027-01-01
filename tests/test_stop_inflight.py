"""R07 回归：停止分析后，进行中的旧搜索不得再推送或写回缓存"""
import threading
import time

import numpy as np
import pytest

import web.app as webapp

FEN = '4k4/9/9/9/9/9/9/9/9/3K5'


class _Capture:
    def __init__(self, frames):
        self.frames = frames

    def capture_window(self, region=None):
        return self.frames[0]


def _prepare_dict(marker):
    return {
        'fen': FEN,
        'confidence': 0.9,
        'occluded_count': 0,
        'detect_time': 0.01,
        'keypoints': None,
        'player_side': 'red',
        'marker': marker,
        'timings': {'detect': 0.01, 'recognize': 0.01},
    }


class _BlockingAnalyzer:
    """finish_analysis 阻塞在 release 事件上，用于模拟“停止时正在搜索”"""

    def __init__(self, marker='old'):
        self.marker = marker
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = 0

    def prepare_analysis(self, image):
        return _prepare_dict(self.marker)

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.calls += 1
        self.started.set()
        self.release.wait(timeout=8)
        if progress_callback:
            progress_callback({'depth': 9, 'score': 0.2, 'move': 'h2e2'})
        result = dict(prepared)
        result.update({'arrow': None, 'best_move': 'h2e2',
                       'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05}})
        return result

    def quit(self):
        pass


class _FastAnalyzer:
    def __init__(self, marker='new'):
        self.marker = marker
        self.calls = 0

    def prepare_analysis(self, image):
        self.calls += 1
        return _prepare_dict(self.marker)

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        result = dict(prepared)
        result.update({'arrow': None, 'best_move': 'h2e2',
                       'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05}})
        return result


def _setup(tmp_path, monkeypatch):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 1,
        'min_confidence': 0.5, 'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture',
                        _Capture([np.zeros((32, 32, 3), dtype=np.uint8)]))
    events = []
    lock = threading.Lock()

    def emit(name, payload=None):
        with lock:
            events.append((name, payload))

    monkeypatch.setattr(webapp.socketio, 'emit', emit)
    webapp.latest_result = None
    webapp.latest_arrow = None
    webapp.running = False
    webapp.metrics.reset()
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client, events


def test_stop_discards_inflight_result(tmp_path, monkeypatch):
    client, events = _setup(tmp_path, monkeypatch)
    analyzer = _BlockingAnalyzer('old')
    webapp.analyzer = analyzer

    assert client.post('/api/start').get_json().get('success') is True
    assert analyzer.started.wait(timeout=5), '分析未进入 finish_analysis'

    stop_response = client.post('/api/stop')
    assert stop_response.status_code == 200
    assert webapp.running is False

    # 停止后再让旧搜索返回
    events.clear()
    analyzer.release.set()
    thread = webapp.analysis_thread
    thread.join(timeout=5)

    assert not thread.is_alive()
    assert analyzer.calls == 1
    assert webapp.latest_result is None
    assert webapp.latest_arrow is None
    assert webapp.last_analyzed_fen is None
    assert webapp.last_analyzed_side is None
    assert webapp.last_analyzed_signature is None
    assert webapp.last_board_roi is None
    names = [n for n, _ in events if n in ('engine_progress', 'analysis_result')]
    assert names == []

    webapp.analyzer = None
    webapp.running = False


def test_restart_old_inflight_result_does_not_overwrite_new(tmp_path, monkeypatch):
    client, events = _setup(tmp_path, monkeypatch)
    old_analyzer = _BlockingAnalyzer('old')
    webapp.analyzer = old_analyzer

    assert client.post('/api/start').get_json().get('success') is True
    assert old_analyzer.started.wait(timeout=5)
    old_thread = webapp.analysis_thread
    old_capture = webapp.capture_thread

    assert client.post('/api/stop').status_code == 200

    # 立即重启，换一个很快返回的新分析器
    new_analyzer = _FastAnalyzer('new')
    webapp.analyzer = new_analyzer
    assert client.post('/api/start').get_json().get('success') is True
    new_thread = webapp.analysis_thread

    # 等新线程拿到新结果
    deadline = time.time() + 5
    while time.time() < deadline:
        if webapp.latest_result and webapp.latest_result.get('marker') == 'new':
            break
        time.sleep(0.02)
    assert webapp.latest_result is not None
    assert webapp.latest_result.get('marker') == 'new'

    # 现在让旧搜索返回
    assert client.post('/api/stop').status_code == 200
    events.clear()
    old_analyzer.release.set()
    old_thread.join(timeout=5)
    new_thread.join(timeout=5)
    assert not old_thread.is_alive()

    assert webapp.latest_result.get('marker') == 'new'
    old_events = [n for n, p in events
                  if n in ('engine_progress', 'analysis_result')
                  and isinstance(p, dict) and p.get('marker') == 'old']
    assert old_events == []

    webapp.analyzer = None
    webapp.running = False
