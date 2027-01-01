"""metrics 收集器 + 分析循环分段计时日志测试"""
import logging
import time

import cv2
import numpy as np
import pytest

import web.app as webapp
from src.metrics import MetricsCollector, metrics


@pytest.fixture(autouse=True)
def clean_metrics():
    metrics.reset()
    yield
    metrics.reset()


def test_stage_stats_are_milliseconds():
    """阶段统计：count/mean/min/max/last（毫秒）"""
    collector = MetricsCollector()
    collector.record('detect', 0.1)
    collector.record('detect', 0.3)

    stats = collector.stage_stats()['detect']
    assert stats['count'] == 2
    assert stats['mean_ms'] == pytest.approx(200.0)
    assert stats['min_ms'] == pytest.approx(100.0)
    assert stats['max_ms'] == pytest.approx(300.0)
    assert stats['last_ms'] == pytest.approx(300.0)
    assert stats['p95_ms'] >= 100.0


def test_record_ignores_invalid_values():
    """None/NaN/负数/非数值不计入"""
    collector = MetricsCollector()
    for bad in (None, float('nan'), -1, 'abc'):
        collector.record('detect', bad)

    assert collector.stage_stats() == {}


def test_counters_ratio_and_reset():
    """计数器累加、比例与重置"""
    collector = MetricsCollector()
    collector.count('frame_diff_checked')
    collector.count('frame_diff_checked', 3)
    collector.count('frame_diff_skipped', 2)

    assert collector.get('frame_diff_checked') == 4
    assert collector.ratio('frame_diff_skipped', 'frame_diff_checked') == 0.5
    assert collector.ratio('missing', 'frame_diff_checked') == 0.0
    assert collector.ratio('frame_diff_checked', 'missing') == 0.0

    snapshot = collector.snapshot()
    assert snapshot['counters']['frame_diff_checked'] == 4
    assert 'stages' in snapshot

    collector.reset()
    assert collector.snapshot()['counters'] == {}
    assert collector.stage_stats() == {}


def test_metrics_global_is_singleton():
    """模块级 metrics 是同一实例，方便跨模块记录"""
    from src import metrics as metrics_module
    assert metrics_module.metrics is metrics


class _Capture:
    def __init__(self, frame):
        self.frame = frame

    def capture_window(self, region=None):
        return self.frame


class _TimedAnalyzer:
    def __init__(self):
        self.calls = 0

    def prepare_analysis(self, image):
        self.calls += 1
        return {
            'fen': '4k4/9/9/9/9/9/9/9/9/3K5',
            'detect_time': 0.01,
            'confidence': 0.9,
            'occluded_count': 0,
            'keypoints': None,
            'timings': {'detect': 0.01, 'recognize': 0.02},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        result = dict(prepared)
        result.update({
            'arrow': None,
            'best_move': 'h2e2',
            'timings': dict(prepared.get('timings') or {}, engine=0.2),
        })
        return result


class _LoopStop(Exception):
    pass


def test_analysis_loop_logs_stage_timings(tmp_path, monkeypatch, caplog):
    """分析循环输出一行分段耗时日志，并记录 Web 层阶段指标"""
    frame = np.zeros((64, 64, 3), dtype=np.uint8)
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
                     'analysis_interval': 1, 'think_time': 100,
                     'stable_frame_count': 1},
                    config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Capture(frame))

    analyzer = _TimedAnalyzer()
    webapp.analyzer = analyzer
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.running = True

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append(name))

    def stop_sleep(seconds):
        raise _LoopStop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)

    with caplog.at_level(logging.INFO):
        with pytest.raises(_LoopStop):
            webapp.analysis_loop()

    webapp.running = False
    webapp.analyzer = None

    assert analyzer.calls == 1
    assert 'analysis_result' in events
    assert '分段耗时' in caplog.text
    for stage in ('capture=', 'diff=', 'detect=', 'recognize=', 'engine=',
                  'render=', 'total='):
        assert stage in caplog.text

    stats = metrics.stage_stats()
    for stage in ('capture', 'diff', 'render', 'total'):
        assert stage in stats
