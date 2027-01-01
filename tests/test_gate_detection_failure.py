"""R11 回归：检测失败必须中断稳定帧连续计数"""
import logging

import numpy as np

import web.app as webapp

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'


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


class _SequenceAnalyzer:
    def __init__(self, specs):
        self.specs = specs
        self.index = 0
        self.finished = []
        self.finished_at_frame = []

    def prepare_analysis(self, image):
        spec = self.specs[min(self.index, len(self.specs) - 1)]
        self.index += 1
        if spec is None:
            return None
        return {
            'fen': spec,
            'confidence': 0.9,
            'occluded_count': 0,
            'player_side': 'red',
            'player_side_mode': 'red',
            'detect_time': 0.01,
            'keypoints': None,
            'timings': {'detect': 0.01, 'recognize': 0.01},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.finished.append(prepared['fen'])
        self.finished_at_frame.append(self.index)
        result = dict(prepared)
        result.update({
            'arrow': None,
            'best_move': 'h2e2',
            'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
        })
        return result


def test_detection_failure_resets_stable_frame_gate(tmp_path, monkeypatch, caplog):
    """A,A,None,A,A,A：只有第 6 帧凑满连续 3 帧并提交引擎"""
    caplog.set_level(logging.INFO)
    frames = [np.full((32, 32, 3), i, dtype=np.uint8) for i in range(6)]
    specs = [FEN_A, FEN_A, None, FEN_A, FEN_A, FEN_A]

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

    analyzer = _SequenceAnalyzer(specs)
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
        if state['sleeps'] >= len(specs):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.index == 6
    assert analyzer.finished == [FEN_A]
    assert analyzer.finished_at_frame == [6]
    assert len([name for name, _ in events if name == 'analysis_result']) == 1

    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_checked'] == 5
    assert counters['gate_waiting'] == 4
    assert counters['gate_passed'] == 1
    assert '检测失败，稳定帧计数已重置' in caplog.text
