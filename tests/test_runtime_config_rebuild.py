"""R06 回归：运行中保存设置后应继续按新配置重建分析器并分析"""
import numpy as np
import pytest

import web.app as webapp

FEN = '4k4/9/9/9/9/9/9/9/9/3K5'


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


class _FakeAnalyzer:
    def __init__(self):
        self.calls = 0
        self.thought_times = []
        self.quit_calls = 0

    def prepare_analysis(self, image):
        self.calls += 1
        return {
            'fen': FEN,
            'confidence': 0.9,
            'occluded_count': 0,
            'detect_time': 0.01,
            'keypoints': None,
            'player_side': 'red',
            'timings': {'detect': 0.01, 'recognize': 0.01},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.thought_times.append(think_time)
        result = dict(prepared)
        result.update({'arrow': None, 'best_move': 'h2e2',
                       'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05}})
        return result

    def quit(self):
        self.quit_calls += 1


def test_config_save_while_running_rebuilds_analyzer(tmp_path, monkeypatch):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 1, 'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})

    frames = [np.zeros((32, 32, 3), dtype=np.uint8) for _ in range(3)]
    monkeypatch.setattr(webapp, 'screen_capture', _Capture(frames))

    old_analyzer = _FakeAnalyzer()
    webapp.analyzer = old_analyzer
    webapp.running = True
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.metrics.reset()

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    # 运行中保存设置：接口应成功，running 保持 True，旧分析器被丢弃
    response = client.post('/api/config', json={'think_time': 1300})
    assert response.status_code == 200
    assert webapp.analysis_config['think_time'] == 1300
    assert webapp.running is True
    assert webapp.analyzer is None
    assert old_analyzer.quit_calls == 1

    # 配置更新会释放输入源对象（R08）；真实运行时由 capture_loop 重建
    monkeypatch.setattr(webapp, 'screen_capture', _Capture(frames))

    new_analyzer = _FakeAnalyzer()
    get_calls = {'n': 0}

    def fake_get_analyzer():
        get_calls['n'] += 1
        return new_analyzer, None

    monkeypatch.setattr(webapp, 'get_analyzer', fake_get_analyzer)

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= 2:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    # 循环自动按新配置重建了分析器，并使用新的 think_time 进行了分析
    assert get_calls['n'] >= 1
    assert new_analyzer.calls >= 1
    assert new_analyzer.thought_times == [1300]
    assert [name for name, _ in events if name == 'analysis_result']


def test_rebuild_failure_does_not_crash_loop(tmp_path, monkeypatch, caplog):
    """重建失败只告警（去重日志），不抛异常、running 保持 True"""
    import logging
    caplog.set_level(logging.INFO)
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Capture([np.zeros((32, 32, 3), np.uint8)]))

    webapp.analyzer = None
    webapp._analyzer_rebuild_error = None
    webapp.running = True
    webapp.metrics.reset()
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (None, 'Pikafish引擎不存在: x'))

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= 2:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False

    assert caplog.text.count('分析器重建失败') == 1
