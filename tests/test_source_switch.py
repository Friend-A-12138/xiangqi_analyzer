"""R08 回归：切换输入源/地址后释放旧对象并按新配置重建"""
import numpy as np
import pytest

import web.app as webapp


class _FakeStream:
    instances = []

    def __init__(self, url):
        self.stream_url = url
        self.running = False
        self.stop_calls = 0
        self.frame = np.full((32, 32, 3), len(url) % 200, dtype=np.uint8)
        _FakeStream.instances.append(self)

    def start(self):
        self.running = True
        return True

    def is_running(self):
        return self.running

    def get_latest_frame(self):
        return self.frame

    def stop(self):
        self.stop_calls += 1
        self.running = False


class _FakeEmulator:
    def __init__(self, name):
        self.emulator_name = name
        self.frame = np.zeros((32, 32, 3), dtype=np.uint8)

    def capture(self, region=None):
        return self.frame


class _StopLoop(Exception):
    pass


def _setup(tmp_path, monkeypatch, source_type='stream', source_value='rtmp://a/live'):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': source_type, 'source_value': source_value,
        'analysis_interval': 1, 'think_time': 100,
    }, config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def test_stop_releases_stream_processor(tmp_path, monkeypatch):
    client = _setup(tmp_path, monkeypatch)
    old = _FakeStream('rtmp://a/live')
    old.running = True
    webapp.stream_processor = old

    assert client.post('/api/stop').status_code == 200

    assert old.stop_calls == 1
    assert webapp.stream_processor is None


def test_config_update_releases_old_source(tmp_path, monkeypatch):
    client = _setup(tmp_path, monkeypatch)
    old = _FakeStream('rtmp://a/live')
    old.running = True
    webapp.stream_processor = old

    response = client.post('/api/config', json={'source_value': 'rtmp://b/live'})

    assert response.status_code == 200
    assert webapp.analysis_config['source_value'] == 'rtmp://b/live'
    assert old.stop_calls == 1
    assert webapp.stream_processor is None


def test_capture_loop_recreates_stream_when_url_changes(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(webapp, 'RTMPStreamProcessor', _FakeStream)

    old = _FakeStream('rtmp://a/live')
    old.running = True
    webapp.stream_processor = old
    webapp.analysis_config['source_value'] = 'rtmp://b/live'

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append(name))
    webapp.last_board_roi = None
    webapp.last_preview_signature = None
    webapp.running = True

    def stop_sleep(seconds):
        raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.capture_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False

    assert old.stop_calls == 1
    new = webapp.stream_processor
    assert new is not None and new is not old
    assert new.stream_url == 'rtmp://b/live'
    assert new.running is True
    assert 'preview' in events


def test_capture_loop_recreates_emulator_when_window_changes(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, source_type='emulator', source_value='MuMu')
    monkeypatch.setattr(webapp, 'EmulatorCapture', _FakeEmulator)

    old = _FakeEmulator('MuMu')
    webapp.emulator_capture = old
    webapp.analysis_config['source_value'] = 'LDPlayer'

    monkeypatch.setattr(webapp.socketio, 'emit', lambda *args, **kwargs: None)
    webapp.last_board_roi = None
    webapp.last_preview_signature = None
    webapp.running = True

    def stop_sleep(seconds):
        raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.capture_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False

    assert webapp.emulator_capture is not old
    assert webapp.emulator_capture.emulator_name == 'LDPlayer'
