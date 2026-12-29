"""启动预热（dummy GPU/CPU 推理）测试"""
import time
from types import SimpleNamespace

import numpy as np
import pytest

import src.chess_analyzer as chess_analyzer
import web.app as webapp


class FakeSession:
    def __init__(self):
        self.calls = []

    def run(self, outputs, feed):
        self.calls.append(feed)
        return [np.zeros((1,), dtype=np.float32)]


class FakeModel:
    def __init__(self, input_size=(256, 256), input_name='input'):
        self.session = FakeSession()
        self.input_name = input_name
        self.input_size = input_size


class FakeOriginalDetector:
    def __init__(self):
        self.pose = FakeModel((256, 256), 'pose_input')
        self.full_classifier = FakeModel((280, 315), 'classifier_input')


def _bare_detector():
    detector = object.__new__(chess_analyzer.ChessboardDetector)
    detector.detector = FakeOriginalDetector()
    detector.provider_info = {'effective': ['CPUExecutionProvider']}
    return detector


def test_detector_warmup_runs_dummy_for_both_models():
    """warmup 对 pose 与 classifier 各执行一次零输入推理"""
    detector = _bare_detector()

    info = detector.warmup()

    assert info['ok'] is True
    assert info['failed'] == []

    pose_feed = detector.detector.pose.session.calls
    assert len(pose_feed) == 1
    pose_input = pose_feed[0]['pose_input']
    assert pose_input.shape == (1, 3, 256, 256)
    assert pose_input.dtype == np.float32
    assert float(np.abs(pose_input).max()) == 0.0

    cls_feed = detector.detector.full_classifier.session.calls
    assert len(cls_feed) == 1
    cls_input = cls_feed[0]['classifier_input']
    assert cls_input.shape == (1, 3, 315, 280)


def test_detector_warmup_swallows_failure():
    """预热失败不抛异常，只标记 ok=False 与 failed 列表"""
    detector = _bare_detector()

    class BoomSession:
        calls = 0

        def run(self, outputs, feed):
            BoomSession.calls += 1
            raise RuntimeError('CUDA out of memory')

    detector.detector.full_classifier.session = BoomSession()

    info = detector.warmup()

    assert info['ok'] is False
    assert info['failed'] == ['classifier']
    assert 'seconds' in info and info['seconds'] >= 0


def test_detector_warmup_mock_detector_skipped():
    """检测器不可用（模拟模式）时跳过预热"""
    detector = object.__new__(chess_analyzer.ChessboardDetector)
    detector.detector = None
    info = detector.warmup()
    assert info['ok'] is False
    assert info.get('skipped') is True


def test_analyzer_warmup_catches_exception():
    """XiangqiAnalyzer.warmup 不让异常冒到调用方"""
    analyzer = object.__new__(chess_analyzer.XiangqiAnalyzer)

    class BoomDetector:
        def warmup(self):
            raise RuntimeError('driver error')

    analyzer.detector = BoomDetector()
    info = analyzer.warmup()
    assert info['ok'] is False
    assert 'driver error' in info['error']


@pytest.fixture(autouse=True)
def reset_warmup():
    webapp.reset_warmup_state()
    yield
    webapp.reset_warmup_state()


def _wait_done(timeout=3.0):
    deadline = time.time() + timeout
    state = webapp.get_warmup_state()
    while not state['done'] and time.time() < deadline:
        time.sleep(0.01)
        state = webapp.get_warmup_state()
    return state


def test_start_warmup_success(monkeypatch):
    """后台预热成功：状态 done/ok=True"""
    class DummyAnalyzer:
        def warmup(self):
            return {'ok': True, 'seconds': 0.01, 'failed': []}

    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (DummyAnalyzer(), None))

    assert webapp.start_warmup_in_background() is True
    state = _wait_done()

    assert state['done'] is True
    assert state['running'] is False
    assert state['ok'] is True

    # 已完成后再启动不重复执行
    assert webapp.start_warmup_in_background() is False


def test_start_warmup_failure_does_not_raise(monkeypatch):
    """预热抛出异常：只记录状态，不抛出、不影响服务"""
    class BoomAnalyzer:
        def warmup(self):
            raise RuntimeError('CUDA init failed')

    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (BoomAnalyzer(), None))

    assert webapp.start_warmup_in_background() is True
    state = _wait_done()

    assert state['done'] is True
    assert state['ok'] is False
    assert 'CUDA init failed' in state['message']


def test_start_warmup_analyzer_unavailable(monkeypatch):
    """分析器不可用（如引擎路径未配置）时跳过预热并记录状态"""
    monkeypatch.setattr(webapp, 'get_analyzer',
                        lambda: (None, '请先在设置页配置Pikafish引擎路径'))

    assert webapp.start_warmup_in_background() is True
    state = _wait_done()

    assert state['done'] is True
    assert state['ok'] is False
    assert '跳过预热' in state['message']
