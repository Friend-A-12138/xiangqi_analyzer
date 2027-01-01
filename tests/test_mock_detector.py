"""检测器不可用（模拟检测器）时不得产出推荐/语音的回归测试 (issue R03)"""
import logging

import numpy as np
import pytest

import web.app as webapp
from src.chess_analyzer import ChessboardDetector, XiangqiAnalyzer


def _blank_frame():
    return np.zeros((64, 64, 3), dtype=np.uint8)


def _mock_detector():
    """真实的 ChessboardDetector 对象，但 detector=None → 走模拟检测分支"""
    det = object.__new__(ChessboardDetector)
    det.detector = None
    det.validator = None
    det.enable_red_flip = False
    return det


def _bare_analyzer(detector, allow_mock=False):
    """绕过重模型初始化，只构造 prepare_analysis 需要的属性"""
    analyzer = object.__new__(XiangqiAnalyzer)
    analyzer.detector = detector
    analyzer.player_side = 'red'
    analyzer._effective_side = 'red'
    analyzer._side_stabilizer = None
    analyzer.allow_mock_detector = allow_mock
    return analyzer


def test_mock_detect_result_is_marked():
    result = _mock_detector().detect(_blank_frame())
    assert result is not None
    assert result['mock'] is True


def test_prepare_analysis_rejects_mock_by_default():
    """默认（allow_mock_detector=False）：模拟检测结果被直接拒绝，不进后续流程"""
    analyzer = _bare_analyzer(_mock_detector())

    prepared = analyzer.prepare_analysis(_blank_frame())

    assert prepared is None


def test_prepare_analysis_marks_mock_when_explicitly_allowed():
    """显式开启演示模式：结果保留并带 mock=True 标记"""
    analyzer = _bare_analyzer(_mock_detector(), allow_mock=True)

    prepared = analyzer.prepare_analysis(_blank_frame())

    assert prepared is not None
    assert prepared['mock'] is True


def test_serialize_result_mock_has_no_voice_text():
    data = webapp.serialize_result({
        'mock': True,
        'fen': '4k4/9/9/9/9/9/9/9/9/3K5',
        'best_move': 'h2e2',
        'best_move_cn': '炮二平五',
        'player_side': 'red',
        'detect_time': 0.02,
        'confidence': 0.95,
    })
    assert data['mock'] is True
    assert data['voice_text'] is None

    real = webapp.serialize_result({
        'fen': '4k4/9/9/9/9/9/9/9/9/3K5',
        'best_move': 'h2e2',
        'best_move_cn': '炮二平五',
        'player_side': 'red',
    })
    assert real['mock'] is False
    assert real['voice_text'] == '红方，炮二平五'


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


class _CountingEngine:
    def __init__(self):
        self.calls = 0

    def get_best_move(self, fen, think_time=2000, depth=None, side_to_move=None,
                      progress_callback=None):
        self.calls += 1
        return {'best_move': 'h2e2', 'score': 0.1, 'error': None}


def _run_loop(tmp_path, monkeypatch, analyzer):
    frames = [_blank_frame() for _ in range(3)]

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

    analyzer._ensure_engine_started = lambda: None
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
        if state['sleeps'] >= 3:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None
    return events


def test_loop_mock_detector_never_calls_engine_or_voices(tmp_path, monkeypatch, caplog):
    """正常模式+空白帧+模拟检测器：引擎 0 调用、无 analysis_result（无语音）"""
    caplog.set_level(logging.INFO)
    analyzer = _bare_analyzer(_mock_detector(), allow_mock=False)
    engine = _CountingEngine()
    analyzer.engine = engine

    events = _run_loop(tmp_path, monkeypatch, analyzer)

    assert engine.calls == 0
    assert not [name for name, _ in events if name == 'analysis_result']
    assert '模拟棋盘' in caplog.text


def test_loop_mock_detector_demo_mode_is_marked_and_silent(tmp_path, monkeypatch):
    """显式演示模式：引擎被调用一次，但结果带 mock=True 且 voice_text 为 None"""
    analyzer = _bare_analyzer(_mock_detector(), allow_mock=True)
    engine = _CountingEngine()
    analyzer.engine = engine

    events = _run_loop(tmp_path, monkeypatch, analyzer)

    assert engine.calls == 1
    results = [payload for name, payload in events if name == 'analysis_result']
    assert len(results) == 1
    assert results[0]['mock'] is True
    assert results[0]['voice_text'] is None


def test_config_allow_mock_default_false():
    from src.config import default_config, normalize_config
    assert default_config()['allow_mock_detector'] is False
    assert normalize_config({'allow_mock_detector': 'true'})['allow_mock_detector'] is True
