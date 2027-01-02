"""分场景稳定确认策略：配置、短窗逐格融合、实时循环与回放一致性。"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

import web.app as webapp
from src.chess_validator import CATEGORY_MAP_REVERSE
from src.config import (analysis_interval_for_config, default_config,
                        normalize_config)
from src.metrics import MetricsCollector
from src.realtime_pipeline import evaluate_stream_consensus
from src.stability import (build_stability_gate, gate_mode,
                           uses_temporal_consensus)
from src.stable_gate import StableFrameGate, TemporalConsensusGate

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'
FEN_B = '3k5/9/9/9/9/9/9/9/9/4K4'
KEYPOINTS = [[5, 5], [55, 5], [5, 40], [55, 40]]


def _board_from_fen(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for char in row:
            if char.isdigit():
                cells.extend(['.'] * int(char))
            else:
                cells.append(char)
        board.append(cells)
    return board


def _prepared(fen=FEN_A, *, score=0.99, occluded=0, orientation=True,
              side='red', mutate=None):
    board = _board_from_fen(fen)
    if mutate is not None:
        mutate(board)
    scores = [[score for _ in range(9)] for _ in range(10)]
    return {
        'fen': fen,
        'board': board,
        'cell_scores': scores,
        'orientation_known': orientation,
        'occluded_count': occluded,
        'player_side': side,
        'confidence': score,
        'keypoints': KEYPOINTS,
        'timings': {'detect': 0.01, 'recognize': 0.02},
    }


class _StopLoop(BaseException):
    pass


class _StreamCapture:
    def __init__(self, frame, count=6):
        self.frame = frame
        self.count = count
        self.reads = 0

    def get_latest_frame(self):
        self.reads += 1
        return self.frame


class _EmulatorCapture:
    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture(self):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame


class _SequenceAnalyzer:
    """返回固定 prepared，并复刻引擎结果的必要字段。"""

    def __init__(self, prepared, fens=None):
        self.prepared = prepared
        self.fens = fens
        self.index = 0
        self.finished = []
        self.finished_prepared = []
        self.raw_fens = []

    def prepare_analysis(self, image):
        index = self.index
        self.index += 1
        prepared = dict(self.prepared)
        if self.fens is not None:
            fen = self.fens[min(index, len(self.fens) - 1)]
            prepared = _prepared(fen)
        self.raw_fens.append(prepared['fen'])
        return prepared

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.finished.append(prepared['fen'])
        self.finished_prepared.append(prepared)
        result = dict(prepared)
        result.update({
            'arrow': None,
            'best_move': 'h2e2',
            'timings': {'detect': 0.01, 'recognize': 0.02, 'engine': 0.05},
        })
        return result


def _init_webapp(tmp_path, **overrides):
    config = {
        'engine_path': 'x',
        'source_type': 'screen',
        'source_value': '',
        'analysis_interval': 1,
        'think_time': 100,
        'stable_frame_count': 3,
        'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0, 'emulator': 0.0},
    }
    config.update(overrides)
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))


def _run_loop(monkeypatch, frame_count):
    state = {'sleeps': 0}
    sleeps = []

    def stop_sleep(seconds):
        sleeps.append(seconds)
        state['sleeps'] += 1
        if state['sleeps'] >= frame_count:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    monkeypatch.setattr(webapp.socketio, 'emit', lambda *args, **kwargs: None)
    webapp.running = True
    webapp.analyzer = webapp.analyzer or _SequenceAnalyzer(_prepared())
    webapp.metrics.reset()
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
    return sleeps


def test_config_defaults_and_scene_clamping():
    defaults = default_config()
    assert defaults['stability_policy'] == 'legacy'
    assert defaults['emulator_stable_frame_count'] == 2
    assert defaults['stream_analysis_interval'] == 0.1
    assert defaults['stream_consensus_window_sec'] == 0.5
    assert defaults['stream_consensus_min_samples'] == 5
    assert defaults['stream_consensus_min_cell_obs'] == 2
    assert defaults['stream_consensus_max_occluded_cells'] == 10
    assert defaults['stream_consensus_confirmations'] == 2
    assert defaults['stream_consensus_min_support'] == 0.9
    example = json.loads(
        (Path(__file__).resolve().parent.parent / 'config'
         / 'config.example.json').read_text(encoding='utf-8'))
    for key in (
            'stability_policy', 'emulator_stable_frame_count',
            'stream_analysis_interval', 'stream_consensus_window_sec',
            'stream_consensus_min_samples', 'stream_consensus_min_cell_obs',
            'stream_consensus_max_occluded_cells',
            'stream_consensus_confirmations',
            'stream_consensus_min_support'):
        assert example[key] == defaults[key]

    normalized = normalize_config({
        'stability_policy': 'unsupported',
        'emulator_stable_frame_count': 99,
        'stream_analysis_interval': 0.01,
        'stream_consensus_window_sec': 9,
        'stream_consensus_min_samples': 99,
        'stream_consensus_min_cell_obs': 0,
        'stream_consensus_max_occluded_cells': 999,
        'stream_consensus_confirmations': 0,
        'stream_consensus_min_support': 2,
    })
    assert normalized['stability_policy'] == 'legacy'
    assert normalized['emulator_stable_frame_count'] == 30
    assert normalized['stream_analysis_interval'] == 0.05
    assert normalized['stream_consensus_window_sec'] == 2.0
    assert normalized['stream_consensus_min_samples'] == 30
    assert normalized['stream_consensus_min_cell_obs'] == 1
    assert normalized['stream_consensus_max_occluded_cells'] == 90
    assert normalized['stream_consensus_confirmations'] == 1
    assert normalized['stream_consensus_min_support'] == 1.0


def test_analysis_interval_is_selected_by_scene():
    base = {'analysis_interval': 1, 'stream_analysis_interval': 0.1}
    assert analysis_interval_for_config({
        **base, 'source_type': 'stream', 'stability_policy': 'legacy'}) == 1
    assert analysis_interval_for_config({
        **base, 'source_type': 'stream', 'stability_policy': 'scene'}) == 0.1
    assert analysis_interval_for_config({
        **base, 'source_type': 'emulator', 'stability_policy': 'scene'}) == 1
    assert analysis_interval_for_config({
        **base, 'source_type': 'screen', 'stability_policy': 'scene'}) == 1


def test_build_gate_by_source_and_policy():
    legacy = {'stability_policy': 'legacy', 'stable_frame_count': 3,
              'emulator_stable_frame_count': 2}
    for source in ('stream', 'emulator', 'screen'):
        gate = build_stability_gate({**legacy, 'source_type': source})
        assert isinstance(gate, StableFrameGate)
        assert gate.stable_frames == 3

    scene = {'stability_policy': 'scene', 'stable_frame_count': 3,
             'emulator_stable_frame_count': 2}
    emulator_gate = build_stability_gate({
        **scene, 'source_type': 'emulator'})
    assert isinstance(emulator_gate, StableFrameGate)
    assert emulator_gate.stable_frames == 2

    screen_gate = build_stability_gate({**scene, 'source_type': 'screen'})
    assert isinstance(screen_gate, StableFrameGate)
    assert screen_gate.stable_frames == 3

    stream_config = {**scene, 'source_type': 'stream'}
    stream_gate = build_stability_gate(stream_config)
    assert isinstance(stream_gate, TemporalConsensusGate)
    assert uses_temporal_consensus(stream_config)
    assert gate_mode(stream_config) == 'consensus'


def test_temporal_consensus_requires_samples_and_confirmations():
    gate = TemporalConsensusGate(
        window_sec=0.5, min_samples=5, min_cell_obs=2,
        max_occluded_cells=10, confirmations=2, min_support=0.9)
    prepared = _prepared()

    for index in range(4):
        result = gate.update(prepared, timestamp=index * 0.1)
        assert result.ready is False
        assert result.sample_used is True
        assert result.candidate_fen is None
        assert result.window_samples == index + 1

    result = gate.update(prepared, timestamp=0.4)
    assert result.candidate_valid is True
    assert result.candidate_fen == FEN_A
    assert result.streak == 1
    assert result.ready is False

    result = gate.update(prepared, timestamp=0.5)
    assert result.ready is True
    assert result.fen == FEN_A
    assert result.streak == 2
    assert result.support_avg == 1.0
    assert result.window_samples == 6


def test_temporal_consensus_tolerates_missing_cells_and_occlusion():
    gate = TemporalConsensusGate(
        window_sec=1.0, min_samples=5, min_cell_obs=2,
        max_occluded_cells=10, confirmations=2, min_support=0.9)
    empty_cells = [(2, 0), (2, 1), (2, 2), (2, 3), (2, 4)]

    for index, (row, col) in enumerate(empty_cells):
        prepared = _prepared(occluded=1, mutate=lambda board, r=row, c=col:
                             board[r].__setitem__(c, 'x'))
        result = gate.update(prepared, timestamp=index * 0.1)
        assert result.sample_used is True

    # 第 6 帧被遮挡格超过上限：跳过该帧但不删除此前窗口样本
    blocked = _prepared(occluded=11)
    result = gate.update(blocked, timestamp=0.5)
    assert result.sample_used is False
    assert result.occluded_over_limit is True
    assert result.window_samples == 5

    # 方向不明帧同样跳过，但已有窗口仍可继续基于历史样本评估
    unknown = _prepared(orientation=False)
    result = gate.update(unknown, timestamp=0.6)
    assert result.sample_used is False
    assert result.orientation_unknown is True
    assert result.window_samples == 5
    assert result.candidate_fen == FEN_A
    assert result.ready is True


def test_temporal_consensus_support_gate_and_window_expiry():
    gate = TemporalConsensusGate(
        window_sec=0.5, min_samples=5, min_cell_obs=2,
        max_occluded_cells=10, confirmations=2, min_support=0.999)

    def remove_king(board):
        board[0][4] = '.'

    for index in range(2):
        gate.update(_prepared(mutate=remove_king), timestamp=index * 0.1)
    for index in range(3):
        gate.update(_prepared(), timestamp=0.2 + index * 0.1)

    result = gate.update(_prepared(), timestamp=0.5)
    assert result.support_rejected is True
    assert result.candidate_valid is False
    assert result.candidate_fen is None
    assert result.ready is False
    assert result.support_avg is not None
    assert 0.99 < result.support_avg < 1.0

    # 超出窗口后旧样本全部过期，需要重新积累
    expired = gate.update(_prepared(), timestamp=2.0)
    assert expired.window_samples == 1
    assert expired.candidate_fen is None
    assert expired.ready is False
    assert expired.support_avg is None


def test_evaluate_stream_consensus_counts_submit_and_dedup():
    gate = TemporalConsensusGate(
        window_sec=0.5, min_samples=2, min_cell_obs=2,
        max_occluded_cells=10, confirmations=2, min_support=0.9)
    metrics = MetricsCollector()
    prepared = _prepared()

    decisions = []
    last_fen = None
    last_side = None
    for index in range(4):
        decision = evaluate_stream_consensus(
            prepared, gate=gate, last_fen=last_fen, last_side=last_side,
            metrics=metrics, sample_time=index * 0.1)
        decisions.append(decision)
        if decision.action == 'submit':
            last_fen, last_side = decision.fen, decision.side
    assert [decision.action for decision in decisions] == [
        'waiting', 'waiting', 'submit', 'dedup']
    assert decisions[2].board == _board_from_fen(FEN_A)
    assert decisions[3].board == _board_from_fen(FEN_A)

    counters = metrics.snapshot()['counters']
    assert counters['gate_checked'] == 4
    assert counters['gate_waiting'] == 2
    assert counters['gate_passed'] == 2
    assert counters['stream_consensus_samples_used'] == 4
    assert counters['stream_consensus_candidates'] == 3
    assert counters['stream_consensus_confirmed'] == 2
    assert counters['fen_dedup_skipped'] == 1
    assert counters['engine_submitted'] == 1

    stale = evaluate_stream_consensus(
        prepared, gate=gate, last_fen=FEN_A, last_side='red',
        metrics=metrics, sample_time=100.0, can_submit=lambda: False)
    assert stale.action == 'stale'
    # stale 判定在写入/过期之前返回，不改动窗口状态。
    assert gate.snapshot()['samples_in_window'] == 4


def test_scene_emulator_uses_two_frames_and_freezes_on_no_change(
        tmp_path, monkeypatch):
    frames = [np.full((32, 48, 3), value, dtype=np.uint8)
              for value in (10, 10, 10, 200)]
    _init_webapp(
        tmp_path, source_type='emulator', stability_policy='scene',
        emulator_stable_frame_count=2,
        frame_diff_thresholds={'emulator': 10.0})
    monkeypatch.setattr(webapp, 'emulator_capture', _EmulatorCapture(frames))
    analyzer = _SequenceAnalyzer(_prepared(), fens=[FEN_A] * 4)
    webapp.analyzer = analyzer
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None

    _run_loop(monkeypatch, 4)

    # 第 2 帧即提交（不是旧规则的 3 帧）；第 3 帧无变化跳过；第 4 帧
    # 复用冻结的稳定计数直接去重，而不是从 1 重新累计。
    assert analyzer.index == 3
    assert analyzer.finished == [FEN_A]
    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_checked'] == 3
    assert counters['gate_waiting'] == 1
    assert counters['gate_passed'] == 2
    assert counters['fen_dedup_skipped'] == 1
    assert counters['frame_diff_skipped'] == 1


def test_scene_stream_loop_bypasses_frame_diff_and_uses_short_interval(
        tmp_path, monkeypatch):
    frame = np.full((48, 64, 3), 120, dtype=np.uint8)
    _init_webapp(
        tmp_path, source_type='stream', stability_policy='scene',
        analysis_interval=1, stream_analysis_interval=0.05,
        stream_consensus_window_sec=2.0,
        frame_diff_thresholds={'stream': 1000.0})
    monkeypatch.setattr(webapp, 'stream_processor', _StreamCapture(frame))
    analyzer = _SequenceAnalyzer(_prepared())
    webapp.analyzer = analyzer
    webapp.last_board_roi = (0, 0, 64, 48)
    webapp.last_analyzed_signature = np.zeros((120, 160), dtype=np.float32)
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None

    sleeps = _run_loop(monkeypatch, 6)

    assert analyzer.index == 6
    assert analyzer.finished == [FEN_A]
    counters = webapp.metrics.snapshot()['counters']
    assert counters['detect_calls'] == 6
    assert counters.get('frame_diff_checked', 0) == 0
    assert counters['stream_consensus_samples_used'] == 6
    assert counters['stream_consensus_candidates'] == 2
    assert counters['stream_consensus_confirmed'] == 1
    assert counters['engine_submitted'] == 1
    assert max(sleeps) <= 0.05 + 1e-9


def test_consensus_engine_uses_fused_board_not_raw_frame(
        tmp_path, monkeypatch):
    frame = np.full((48, 64, 3), 120, dtype=np.uint8)
    _init_webapp(
        tmp_path, source_type='stream', stability_policy='scene',
        analysis_interval=1, stream_analysis_interval=0.05,
        stream_consensus_window_sec=2.0,
        stream_consensus_min_samples=3,
        stream_consensus_min_cell_obs=2,
        stream_consensus_confirmations=1,
        frame_diff_thresholds={'stream': 1000.0})
    monkeypatch.setattr(webapp, 'stream_processor', _StreamCapture(frame))
    # 第 3 帧当前单帧识别为 FEN_B；短窗内 2 票 FEN_A 把它纠正为 FEN_A。
    analyzer = _SequenceAnalyzer(
        _prepared(), fens=[FEN_A, FEN_A, FEN_B, FEN_A])
    webapp.analyzer = analyzer
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.latest_result = None

    _run_loop(monkeypatch, 4)

    assert analyzer.raw_fens[2] == FEN_B
    assert analyzer.finished == [FEN_A]
    engine_prepared = analyzer.finished_prepared[0]
    assert engine_prepared['fen'] == FEN_A
    assert engine_prepared['board'] == _board_from_fen(FEN_A)
    assert engine_prepared['layout_2d'] == [
        [CATEGORY_MAP_REVERSE.get(cell, cell) for cell in row]
        for row in _board_from_fen(FEN_A)]
    assert webapp.latest_result['fen'] == FEN_A
    counters = webapp.metrics.snapshot()['counters']
    assert counters['gate_passed'] == 2
    assert counters['fen_dedup_skipped'] == 1
    assert counters['engine_submitted'] == 1


def test_config_switch_rebuilds_gate_and_diagnostics(tmp_path):
    _init_webapp(tmp_path, source_type='file', stability_policy='legacy')
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})

    response = client.post('/api/config', json={
        'engine_path': 'x',
        'source_type': 'stream',
        'source_value': 'rtmp://127.0.0.1:1935/live/xiangqi',
        'stability_policy': 'scene',
    })
    assert response.status_code == 200
    assert response.get_json()['success'] is True
    assert isinstance(webapp.frame_gate, TemporalConsensusGate)

    diag = webapp._diagnostics_snapshot()
    assert diag['stability']['policy'] == 'scene'
    assert diag['stability']['mode'] == 'consensus'
    assert diag['stability']['analysis_interval'] == 0.1
    assert diag['stability']['gate']['mode'] == 'consensus'

    response = client.post('/api/config', json={
        'stability_policy': 'legacy'})
    assert response.status_code == 200
    assert isinstance(webapp.frame_gate, StableFrameGate)
    assert webapp._diagnostics_snapshot()['stability']['mode'] == 'consecutive'


def test_settings_and_diagnostics_templates_expose_scene_policy():
    templates = Path(__file__).resolve().parent.parent / 'web' / 'templates'
    settings = (templates / 'settings.html').read_text(encoding='utf-8')
    diagnostics = (templates / 'diagnostics.html').read_text(encoding='utf-8')
    assert 'id="stability-policy"' in settings
    assert 'stability_policy: document.getElementById' in settings
    assert 'diag.stability.mode' in diagnostics
    assert 'diag.stability.gate' in diagnostics


def test_rtmp_replay_uses_scene_consensus_by_default_interval(
        tmp_path, monkeypatch):
    from scripts.rtmp import run_rtmp_replay

    video = tmp_path / 'clip.avi'
    writer = cv2.VideoWriter(
        str(video), cv2.VideoWriter_fourcc(*'MJPG'), 10, (64, 48))
    if not writer.isOpened():
        pytest.skip('当前环境无法创建测试视频（VideoWriter 不可用）')
    for _ in range(20):
        writer.write(np.full((48, 64, 3), 120, dtype=np.uint8))
    writer.release()

    config = tmp_path / 'config.json'
    config.write_text(json.dumps({
        'engine_path': 'engine.exe',
        'pose_model_path': 'pose.onnx',
        'classifier_model_path': 'classifier.onnx',
        'source_type': 'stream',
        'source_value': 'rtmp://127.0.0.1:1935/live/xiangqi',
        'player_side': 'red',
        'think_time': 10,
        'analysis_interval': 1,
        'stability_policy': 'scene',
        'stream_analysis_interval': 0.1,
        'stable_frame_count': 3,
        'min_confidence': 0.5,
        'onnx_providers': ['CPUExecutionProvider'],
        'uci_options': {'Threads': 1, 'Hash': 16},
    }), encoding='utf-8')

    class FakeAnalyzer:
        instances = []

        def __init__(self, *args, **kwargs):
            self.detector = type('Detector', (), {
                'provider_info': {'effective': ['CPUExecutionProvider']}})()
            self.prepare_calls = 0
            self.engine_calls = 0
            type(self).instances.append(self)

        def prepare_analysis(self, image):
            self.prepare_calls += 1
            return _prepared()

        def finish_analysis(self, prepared, think_time=2000):
            self.engine_calls += 1
            result = dict(prepared)
            result.update({'best_move': 'h2e2', 'arrow': None})
            return result

        def quit(self):
            pass

    monkeypatch.setattr(run_rtmp_replay, 'XiangqiAnalyzer', FakeAnalyzer)
    output = tmp_path / 'analysis'
    rc = run_rtmp_replay.main([
        '--video', str(video), '--config', str(config),
        '--output', str(output), '--no-ui-guard', '--no-warmup',
        '--think-time', '10',
    ])
    assert rc == 0
    summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    assert summary['meta']['sampling']['stability_mode'] == 'consensus'
    assert summary['meta']['sampling']['every_sec'] == 0.1
    assert summary['meta']['sampling']['frame_diff_enabled'] is False
    assert summary['config']['stability_policy'] == 'scene'
    counters = summary['counts']
    assert counters['detect_calls'] == 20
    assert counters['frame_diff_checked'] == 0
    assert counters['engine_submitted'] == 1
    assert counters['stream_consensus_confirmed'] >= 1
    assert counters['stream_consensus_candidates'] >= 1
