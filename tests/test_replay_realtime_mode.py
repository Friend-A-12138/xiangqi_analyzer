"""R15 回归：离线回放的实时模式复用实时判定，并输出一致的计数"""
import json

import cv2
import numpy as np

import web.app as webapp
from scripts.replay import run_replay

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'


class _CountingAnalyzer:
    """record 每次 prepare/finish，供回放和 Web 实时循环共用"""

    specs = []
    instances = []

    def __init__(self, *args, **kwargs):
        self.index = 0
        self.prepared = 0
        self.engine_calls = 0
        self.quit_called = False
        self.specs = list(type(self).specs)
        type(self).instances.append(self)

    def prepare_analysis(self, image):
        self.prepared += 1
        spec = self.specs[min(self.index, len(self.specs) - 1)]
        self.index += 1
        if spec is None:
            return None
        return {
            'fen': spec.get('fen', FEN_A),
            'confidence': spec.get('confidence', 0.9),
            'occluded_count': spec.get('occluded', 0),
            'player_side': spec.get('player_side', 'red'),
            'player_side_mode': 'red',
            'detect_time': 0.01,
            'keypoints': spec.get('keypoints'),
            'timings': {'detect': 0.01, 'recognize': 0.02},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.engine_calls += 1
        result = dict(prepared)
        result.update({
            'best_move': 'h2e2',
            'best_move_cn': '炮二平五',
            'score': 0.42,
            'arrow': None,
            'timings': {'detect': 0.01, 'recognize': 0.02, 'engine': 0.05},
        })
        return result

    def quit(self):
        self.quit_called = True


class _Frames:
    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture_window(self, region=None):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame


class _StopLoop(Exception):
    pass


def _write_frames(tmp_path, count=5):
    set_dir = tmp_path / 'set'
    set_dir.mkdir()
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    for i in range(count):
        cv2.imwrite(str(set_dir / f'frame_{i:04d}.png'), frame)
    return set_dir


def _write_config(tmp_path, **overrides):
    config = {
        'engine_path': 'engine.exe',
        'pose_model_path': 'p.onnx',
        'classifier_model_path': 'c.onnx',
        'source_type': 'screen',
        'source_value': '',
        'player_side': 'red',
        'think_time': 100,
        'stable_frame_count': 3,
        'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }
    config.update(overrides)
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    return path


def _run_web_loop(tmp_path, monkeypatch, specs):
    frames = [np.full((48, 64, 3), i, dtype=np.uint8) for i in range(len(specs))]
    _CountingAnalyzer.specs = specs
    _CountingAnalyzer.instances = []
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'engine.exe', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 3, 'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'web-config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Frames(frames))
    monkeypatch.setattr(webapp.socketio, 'emit', lambda name, payload=None: None)

    analyzer = _CountingAnalyzer()
    webapp.analyzer = analyzer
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
    return analyzer, webapp.metrics.snapshot()['counters']


def test_realtime_replay_matches_web_loop_counts(tmp_path, monkeypatch, capsys):
    """5 张相同图、稳定帧 3：回放实时模式与真实 Web 循环都只提交 1 次引擎"""
    specs = [{}] * 5
    _CountingAnalyzer.specs = specs
    _CountingAnalyzer.instances = []
    set_dir = _write_frames(tmp_path, 5)
    config = _write_config(tmp_path)
    monkeypatch.setattr(run_replay, 'XiangqiAnalyzer', _CountingAnalyzer)
    out_json = tmp_path / 'realtime.json'

    rc = run_replay.main([
        '--set', str(set_dir), '--config', str(config), '--realtime',
        '--think-time', '100', '--json', str(out_json),
    ])

    assert rc == 0
    replay_analyzer = _CountingAnalyzer.instances[-1]
    payload = json.loads(out_json.read_text(encoding='utf-8'))
    counts = payload['summary']['realtime_counts']
    actions = [row['action'] for row in payload['rows']]

    assert replay_analyzer.engine_calls == 1
    assert actions == ['waiting', 'waiting', 'submit', 'dedup', 'dedup']
    assert counts['detections'] == 5
    assert counts['frame_diff_checked'] == 5
    assert counts['gate_checked'] == 5
    assert counts['gate_waiting'] == 2
    assert counts['gate_passed'] == 3
    assert counts['fen_dedup_skipped'] == 2
    assert counts['engine_submitted'] == 1
    assert counts['gate_rejected_total'] == 0

    # 用同一序列直接跑真实 Web 实时循环，比较所有判定计数
    web_analyzer, web_counts = _run_web_loop(tmp_path, monkeypatch, specs)
    assert web_analyzer.engine_calls == 1
    assert counts['detections'] == web_counts['detect_calls'] == 5
    assert counts['gate_checked'] == web_counts['gate_checked'] == 5
    assert counts['gate_waiting'] == web_counts['gate_waiting'] == 2
    assert counts['gate_passed'] == web_counts['gate_passed'] == 3
    assert counts['fen_dedup_skipped'] == web_counts['fen_dedup_skipped'] == 2
    assert counts['engine_submitted'] == web_counts['engine_submitted'] == 1
    assert counts['frame_diff_checked'] == web_counts['frame_diff_checked'] == 5
    assert counts['frame_diff_changed'] == web_counts['frame_diff_changed'] == 5


def test_realtime_replay_reports_rejections(tmp_path, monkeypatch, capsys):
    """实时回放输出实际检测、三类拒识、去重和引擎提交次数"""
    specs = [
        {},                                      # 通过并提交引擎
        {'occluded': 2},                         # 遮挡拒识
        {'fen': 'not/a/fen'},                    # FEN 非法拒识
        {'confidence': 0.2},                     # 置信度拒识
        {},                                      # 同 FEN 去重
    ]
    _CountingAnalyzer.specs = specs
    _CountingAnalyzer.instances = []
    set_dir = _write_frames(tmp_path, 5)
    config = _write_config(tmp_path, stable_frame_count=1)
    monkeypatch.setattr(run_replay, 'XiangqiAnalyzer', _CountingAnalyzer)
    out_json = tmp_path / 'rejections.json'

    rc = run_replay.main([
        '--set', str(set_dir), '--config', str(config), '--realtime',
        '--json', str(out_json),
    ])

    assert rc == 0
    payload = json.loads(out_json.read_text(encoding='utf-8'))
    counts = payload['summary']['realtime_counts']
    rows = payload['rows']

    assert [row['action'] for row in rows] == [
        'submit', 'rejected_occluded', 'rejected_invalid',
        'rejected_confidence', 'dedup']
    assert [row['engine_submitted'] for row in rows] == [
        True, False, False, False, False]
    assert counts['detections'] == 5
    assert counts['gate_checked'] == 5
    assert counts['gate_rejected_occluded'] == 1
    assert counts['gate_rejected_confidence'] == 1
    assert counts['gate_rejected_invalid'] == 1
    assert counts['gate_rejected_total'] == 3
    assert counts['gate_passed'] == 2
    assert counts['fen_dedup_skipped'] == 1
    assert counts['engine_submitted'] == 1


def test_default_replay_still_uses_single_image_path(tmp_path, monkeypatch, capsys):
    """未传 --realtime 时保留原单图路径，不产生实时闸门计数"""
    set_dir = _write_frames(tmp_path, 2)
    config = _write_config(tmp_path)

    class SingleAnalyzer(_CountingAnalyzer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.analyze_calls = 0

        def analyze_image(self, image, think_time=2000):
            self.analyze_calls += 1
            return {'timings': {'detect': 0.01, 'recognize': 0.02, 'engine': 0.05}}

    _CountingAnalyzer.instances = []
    monkeypatch.setattr(run_replay, 'XiangqiAnalyzer', SingleAnalyzer)
    out_json = tmp_path / 'single.json'

    rc = run_replay.main([
        '--set', str(set_dir), '--config', str(config), '--json', str(out_json),
    ])

    assert rc == 0
    analyzer = SingleAnalyzer.instances[-1]
    payload = json.loads(out_json.read_text(encoding='utf-8'))
    assert analyzer.analyze_calls == 2
    assert payload['summary']['realtime'] is False
    assert 'realtime_counts' not in payload['summary']
    assert all('action' not in row for row in payload['rows'])
