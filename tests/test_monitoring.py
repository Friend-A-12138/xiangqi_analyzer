"""T03：监控指标汇总、离线回放口径与监控脚本输出。"""
import json

import numpy as np

import web.app as webapp
import src.stream_processor as stream_module
from src.metrics import metrics
from src.metrics import MetricsCollector
from src.monitoring import (build_monitor_counts, csv_row,
                            summarize_snapshot)
from scripts.monitor import monitor


def test_metrics_stage_stats_include_total_ms():
    collector = MetricsCollector()
    collector.record('detect', 0.1)
    collector.record('detect', 0.3)
    stats = collector.stage_stats()['detect']
    assert stats['count'] == 2
    assert stats['mean_ms'] == 200.0
    assert stats['total_ms'] == 400.0
    assert stats['p95_ms'] >= 100.0


def test_build_monitor_counts_computes_rates_and_breakdown():
    baseline = {
        'detect_calls': 10, 'gate_checked': 8, 'gate_rejected_occluded': 1,
        'gate_rejected_confidence': 0, 'gate_rejected_invalid': 0,
        'gate_waiting': 2, 'gate_passed': 4, 'fen_dedup_skipped': 1,
        'engine_submitted': 2, 'frame_diff_checked': 10,
        'frame_diff_changed': 10, 'frame_diff_skipped': 0,
    }
    current = {
        'detect_calls': 20, 'gate_checked': 16, 'gate_rejected_occluded': 2,
        'gate_rejected_confidence': 1, 'gate_rejected_invalid': 1,
        'gate_waiting': 5, 'gate_passed': 8, 'fen_dedup_skipped': 3,
        'engine_submitted': 5, 'engine_failures': 1,
        'frame_diff_checked': 20, 'frame_diff_changed': 18,
        'frame_diff_skipped': 2, 'ui_guard_blocked': 4,
        'variation_triggered': 2, 'variation_alternative_chosen': 1,
        'variation_clicked': 1, 'variation_no_alternative': 1,
        'auto_own_move_skipped': 3, 'auto_transient_rejected': 0,
        'auto_stale_result_discarded': 0,
        'rtmp_frames_read': 50, 'rtmp_read_failures': 2,
        'rtmp_reconnect_attempts': 1, 'rtmp_reconnect_success': 1,
    }
    counts = build_monitor_counts(current, baseline)
    assert counts['detections'] == 10
    assert counts['detect_successes'] == 8
    assert counts['detect_failures'] == 2
    assert counts['detect_success_rate'] == 0.8
    assert counts['gate_rejected_total'] == 3
    assert counts['gate_pass_rate'] == 0.5
    assert counts['fen_dedup_skipped'] == 2
    assert counts['engine_submitted'] == 3
    assert counts['engine_failures'] == 1
    assert counts['ui_guard_blocked'] == 4
    assert counts['variation_triggered'] == 2
    assert counts['variation_no_alternative'] == 1
    assert counts['rtmp_frames_read'] == 50
    assert counts['rtmp_read_failures'] == 2
    assert counts['rtmp_reconnect_attempts'] == 1


def test_summarize_snapshot_window_uses_counter_and_stage_deltas():
    baseline = {
        'metrics': {
            'uptime_sec': 10.0,
            'counters': {'detect_calls': 4, 'gate_checked': 3,
                         'gate_passed': 2, 'gate_waiting': 1},
            'stages': {
                'detect': {'count': 2, 'mean_ms': 80.0, 'total_ms': 160.0,
                           'p95_ms': 80.0, 'max_ms': 80.0},
                'ui_guard': {'count': 0, 'mean_ms': 0.0, 'total_ms': 0.0,
                             'p95_ms': 0.0, 'max_ms': 0.0},
            },
        },
    }
    current = {
        'metrics': {
            'uptime_sec': 20.0,
            'counters': {'detect_calls': 10, 'gate_checked': 8,
                         'gate_passed': 4, 'gate_waiting': 2},
            'stages': {
                'detect': {'count': 8, 'mean_ms': 100.0, 'total_ms': 800.0,
                           'p95_ms': 130.0, 'max_ms': 150.0},
                'ui_guard': {'count': 10, 'mean_ms': 3.0, 'total_ms': 30.0,
                             'p95_ms': 4.0, 'max_ms': 5.0},
            },
        },
        'ui': {'state': 'playing', 'blocked': False},
        'variation': {'positions': 2, 'pause_reason': ''},
    }
    summary = summarize_snapshot(current, baseline)
    assert summary['window_sec'] == 10.0
    assert summary['counters']['detect_success_rate'] == 0.8333333333333334
    assert summary['counters']['gate_rejected_total'] == 0
    assert summary['stages']['detect']['count'] == 6
    assert summary['stages']['detect']['mean_ms'] == 106.67
    assert summary['stages']['ui_guard']['mean_ms'] == 3.0
    assert summary['ui']['state'] == 'playing'
    assert summary['variation']['positions'] == 2

    cumulative = summarize_snapshot(current)
    assert cumulative['counters']['detections'] == 10
    assert cumulative['stages']['detect']['mean_ms'] == 100.0

    row = csv_row(current)
    assert row['detect_calls'] == 10
    assert row['detect_mean_ms'] == 100.0
    assert row['ui_state'] == 'playing'
    assert row['variation_positions'] == 2


def test_collect_samples_fixed_duration_and_manual_interrupt():
    snapshots = [{'i': 0}, {'i': 1}, {'i': 2}]
    index = {'value': 0}

    def fetch():
        value = snapshots[min(index['value'], len(snapshots) - 1)]
        index['value'] += 1
        return value

    clock_state = {'value': 0.0}

    def clock():
        return clock_state['value']

    def fake_sleep(seconds):
        clock_state['value'] += seconds

    samples, interrupted = monitor.collect_samples(
        fetch, 2.0, 1.0, clock=clock, sleep=fake_sleep)
    assert interrupted is False
    assert [sample['snapshot']['i'] for sample in samples] == [0, 1, 2]

    def interrupt_sleep(seconds):
        raise KeyboardInterrupt()

    samples, interrupted = monitor.collect_samples(
        lambda: {'i': 0}, 0, 1.0, clock=clock, sleep=interrupt_sleep)
    assert interrupted is True
    assert len(samples) == 1


def test_monitor_cli_once_writes_json_and_csv(tmp_path, monkeypatch, capsys):
    snapshot = {
        'metrics': {
            'uptime_sec': 5.0,
            'counters': {
                'detect_calls': 10, 'gate_checked': 8, 'gate_passed': 6,
                'gate_waiting': 2, 'gate_rejected_occluded': 1,
                'gate_rejected_invalid': 1, 'fen_dedup_skipped': 1,
                'engine_submitted': 4,
            },
            'stages': {
                'detect': {'count': 8, 'mean_ms': 20.0, 'total_ms': 160.0,
                           'p95_ms': 25.0, 'max_ms': 30.0},
            },
        },
        'ui': {'state': 'playing', 'blocked': False},
        'variation': {'positions': 0, 'pause_reason': ''},
    }
    calls = {'n': 0}

    def fake_fetch(session, base_url, timeout):
        calls['n'] += 1
        return snapshot

    class _Session:
        pass

    monkeypatch.setattr(monitor, 'create_session', lambda: _Session())
    monkeypatch.setattr(monitor, 'login_session',
                        lambda *args, **kwargs: None)
    monkeypatch.setattr(monitor, 'fetch_diagnostics', fake_fetch)
    out_json = tmp_path / 'monitor.json'
    out_csv = tmp_path / 'monitor.csv'
    rc = monitor.main([
        '--url', 'http://127.0.0.1:5000', '--username', 'admin',
        '--password', 'secret', '--once',
        '--json', str(out_json), '--csv', str(out_csv),
    ])
    assert rc == 0
    assert calls['n'] == 2  # 基线 + 单次样本
    report = json.loads(out_json.read_text(encoding='utf-8'))
    assert report['meta']['once'] is True
    assert report['summary']['counters']['detect_success_rate'] == 0.8
    assert report['summary']['counters']['engine_submitted'] == 4
    assert len(report['samples']) == 1
    csv_text = out_csv.read_text(encoding='utf-8-sig')
    assert 'detect_calls' in csv_text
    assert 'detect_success_rate' in csv_text
    captured = capsys.readouterr().out
    assert '监控汇总' in captured
    assert '成功率 80.0%' in captured


def test_rtmp_reconnect_metrics(monkeypatch):
    """RTMP 重连尝试/成功/失败写入统一 metrics 计数器。"""
    class _Cap:
        def __init__(self, opened):
            self.opened = opened

        def isOpened(self):
            return self.opened

        def release(self):
            pass

    opened = {'value': True}

    class _VideoCapture:
        def __init__(self, url):
            pass

        def isOpened(self):
            return opened['value']

        def release(self):
            pass

    monkeypatch.setattr(stream_module.cv2, 'VideoCapture',
                        lambda url: _VideoCapture(url))
    processor = stream_module.RTMPStreamProcessor('rtmp://example/live')
    processor.cap = _Cap(True)
    before_attempts = metrics.get('rtmp_reconnect_attempts')
    before_success = metrics.get('rtmp_reconnect_success')
    processor._reconnect()
    assert metrics.get('rtmp_reconnect_attempts') == before_attempts + 1
    assert metrics.get('rtmp_reconnect_success') == before_success + 1

    opened['value'] = False
    before_failures = metrics.get('rtmp_reconnect_failures')
    processor._reconnect()
    assert metrics.get('rtmp_reconnect_failures') == before_failures + 1


class _LoopStop(Exception):
    pass


def test_analysis_loop_counts_engine_failures(tmp_path, monkeypatch):
    """分析器在提交后返回 None 时记录 engine_failures。"""
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 1,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))

    frame = np.zeros((32, 32, 3), dtype=np.uint8)

    class _Capture:
        def capture_window(self, region=None):
            return frame

    class _FailAnalyzer:
        def prepare_analysis(self, image):
            return {
                'fen': 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR',
                'board': [[None] * 9 for _ in range(10)],
                'player_side': 'red', 'confidence': 0.9,
                'occluded_count': 0, 'keypoints': None,
                'timings': {'detect': 0.01, 'recognize': 0.01},
            }

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None):
            return None

    monkeypatch.setattr(webapp, 'screen_capture', _Capture())
    monkeypatch.setattr(webapp, 'analyzer', _FailAnalyzer())
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: None)
    webapp.running = True
    webapp.latest_result = None
    webapp.latest_arrow = None
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.metrics.reset()

    def stop_sleep(seconds):
        raise _LoopStop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _LoopStop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None
    assert webapp.metrics.snapshot()['counters'].get('engine_failures') == 1
