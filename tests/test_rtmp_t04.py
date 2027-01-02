"""T04：RTMP 录制校验、分段重试、回放失败帧与识别率汇总。"""
import csv
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from scripts.rtmp import record_rtmp, run_rtmp_replay
from src.ui_state import UiState

FEN_A = '4k4/9/9/9/9/9/9/9/9/3K5'
KEYPOINTS = [[5, 5], [55, 5], [5, 40], [55, 40]]


def _write_video(path, frame_count=6, fps=10, size=(64, 48), fill=120):
    writer = cv2.VideoWriter(
        str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps, size)
    if not writer.isOpened():
        pytest.skip('当前环境无法创建测试视频（VideoWriter 不可用）')
    for _ in range(frame_count):
        frame = np.full((size[1], size[0], 3), fill, dtype=np.uint8)
        writer.write(frame)
    writer.release()


def _write_config(tmp_path):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({
        'engine_path': 'engine.exe',
        'pose_model_path': 'pose.onnx',
        'classifier_model_path': 'classifier.onnx',
        'source_type': 'stream',
        'source_value': 'rtmp://127.0.0.1:1935/live/xiangqi',
        'player_side': 'red',
        'think_time': 500,
        'analysis_interval': 1,
        'stable_frame_count': 1,
        'min_confidence': 0.5,
        'frame_diff_thresholds': {'stream': 12.0},
        'onnx_providers': ['CPUExecutionProvider'],
        'uci_options': {'Threads': 1, 'Hash': 16},
    }, ensure_ascii=False), encoding='utf-8')
    return path


def _fake_analyzer_class(specs, *, forbid_prepare=False):
    """构造只覆盖检测/引擎边界的假分析器，返回类以便检查调用次数。"""
    class FakeDetector:
        provider_info = {
            'requested': ['CPUExecutionProvider'],
            'available': ['CPUExecutionProvider'],
            'effective': ['CPUExecutionProvider'],
            'sessions': {'pose': ['CPUExecutionProvider']},
        }

    class FakeAnalyzer:
        instances = []

        def __init__(self, *args, **kwargs):
            self.detector = FakeDetector()
            self.prepare_calls = 0
            self.engine_calls = 0
            self.quit_called = False
            self._specs = list(specs)
            type(self).instances.append(self)

        def warmup(self):
            return {'ok': True, 'seconds': 0.01}

        def prepare_analysis(self, image):
            self.prepare_calls += 1
            if forbid_prepare:
                raise AssertionError('界面保护拦截帧不应进入棋盘检测')
            spec = self._specs.pop(0) if self._specs else {}
            if spec is None:
                return None
            fen = spec.get('fen', FEN_A)
            if fen == 'not/a/fen':
                fen = 'not/a/fen'
            return {
                'fen': fen,
                'confidence': spec.get('confidence', 0.9),
                'occluded_count': spec.get('occluded', 0),
                'player_side': 'red',
                'player_side_mode': 'red',
                'keypoints': KEYPOINTS,
                'timings': {'detect': 0.01, 'recognize': 0.02},
            }

        def finish_analysis(self, prepared, think_time=2000):
            self.engine_calls += 1
            result = dict(prepared)
            result.update({
                'best_move': 'h2e2',
                'timings': {
                    'detect': 0.01, 'recognize': 0.02, 'engine': 0.005},
            })
            return result

        def quit(self):
            self.quit_called = True

    return FakeAnalyzer


def _run(tmp_path, monkeypatch, fake_class, video, *extra):
    config = _write_config(tmp_path)
    output = tmp_path / 'analysis'
    monkeypatch.setattr(run_rtmp_replay, 'XiangqiAnalyzer', fake_class)
    rc = run_rtmp_replay.main([
        '--video', str(video), '--config', str(config),
        '--output', str(output), '--every', '0.1',
        '--think-time', '10', '--no-warmup', *extra,
    ])
    return rc, output, fake_class


def test_redact_url_and_build_record_command():
    """manifest 中的 URL 不带凭据/query 值；ffmpeg 默认只录视频并复制编码。"""
    redacted = record_rtmp.redact_url(
        'rtmp://user:secret@example.com:1935/live/xiangqi?token=abc&mode=1')
    assert 'user' not in redacted and 'secret' not in redacted and 'abc' not in redacted
    assert 'example.com:1935' in redacted
    assert 'token=***' in redacted

    command = record_rtmp.build_record_command(
        'ffmpeg.exe', 'rtmp://host/live/x', 'out.flv', 30)
    assert command[command.index('-map') + 1] == '0:v:0'
    assert '0:a:0?' not in command
    assert command[command.index('-c') + 1] == 'copy'
    assert command[command.index('-t') + 1] == '30.000'
    assert command[-1] == 'out.flv'

    with_audio = record_rtmp.build_record_command(
        'ffmpeg.exe', 'rtmp://host/live/x', 'out.flv', 0, include_audio=True)
    assert '0:a:0?' in with_audio
    assert '-t' not in with_audio


def test_record_attempt_checks_real_duration_not_only_exit_code(
        tmp_path, monkeypatch):
    """退出码为 0 但只有 18.9s 时识别为 stream_error；达到目标才是 target_reached。"""
    def fake_run(command, stdout, stderr, timeout):
        output = Path(command[-1])
        output.write_bytes(b'not-a-real-flv-but-enough-for-test')
        stdout.write('Error during demuxing: Invalid data found\n')
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(record_rtmp.subprocess, 'run', fake_run)
    monkeypatch.setattr(
        record_rtmp, 'probe_media',
        lambda ffprobe, path: {
            'ok': True, 'duration_sec': 18.9, 'frame_count': 548,
            'fps': 30.3, 'width': 1280, 'height': 720,
        })
    short_output = tmp_path / 'segment_001.flv'
    short = record_rtmp.record_attempt(
        'ffmpeg.exe', 'ffprobe.exe', 'rtmp://host/live/x', short_output,
        duration=120, wall_timeout=150)
    assert short['exit_code'] == 0
    assert short['status'] == 'stream_error'
    assert short['probe']['duration_sec'] == 18.9
    assert short['stream_error']
    assert short_output.exists() and short_output.stat().st_size > 0

    monkeypatch.setattr(
        record_rtmp, 'probe_media',
        lambda ffprobe, path: {
            'ok': True, 'duration_sec': 120.0, 'frame_count': 3600,
            'fps': 30.0, 'width': 1280, 'height': 720,
        })
    complete = record_rtmp.record_attempt(
        'ffmpeg.exe', 'ffprobe.exe', 'rtmp://host/live/x',
        tmp_path / 'segment_002.flv', duration=120, wall_timeout=150)
    assert complete['status'] == 'target_reached'
    assert complete['stream_error'] is None


def test_record_with_retries_keeps_partial_segments_and_stops_at_target(
        tmp_path, monkeypatch):
    """每次提前断流保留有效分段，累计到目标媒体时长后停止并写 manifest。"""
    durations = [18.9, 30.0, 41.1]
    calls = []

    def fake_attempt(ffmpeg, ffprobe, url, output, duration, **kwargs):
        index = len(calls)
        calls.append({
            'output': Path(output), 'duration': duration,
            'wall_timeout': kwargs.get('wall_timeout'),
        })
        return {
            'file': Path(output).name,
            'path': str(output),
            'status': 'target_reached' if index == 2 else 'stream_error',
            'exit_code': 0,
            'probe': {'ok': True, 'duration_sec': durations[index]},
            'error': None,
        }

    monkeypatch.setattr(record_rtmp, 'record_attempt', fake_attempt)
    manifest = record_rtmp.record_with_retries(
        'ffmpeg.exe', 'ffprobe.exe', 'rtmp://host/live/x',
        tmp_path / 'capture', duration=90, attempts=5, retry_delay=0)

    assert len(calls) == 3
    assert [call['output'].name for call in calls] == [
        'segment_001.flv', 'segment_002.flv', 'segment_003.flv']
    assert [call['duration'] for call in calls] == [90.0, 71.1, 41.1]
    assert manifest['status'] == 'complete'
    assert manifest['target_reached'] is True
    assert manifest['segment_count'] == 3
    assert manifest['files'] == [
        'segment_001.flv', 'segment_002.flv', 'segment_003.flv']
    assert manifest['total_duration_sec'] == 90.0
    assert manifest['stream_error_count'] == 2
    assert (tmp_path / 'capture' / 'recording.json').exists()


def test_rtmp_replay_saves_failure_frames_and_indices(
        tmp_path, monkeypatch):
    """回放真实判定链路：四类失败各存一帧、去重/引擎计数正确、索引可读。"""
    video = tmp_path / 'rtmp.avi'
    _write_video(video, frame_count=6, fps=10)
    specs = [None, {'occluded': 2}, {'confidence': 0.2},
             {'fen': 'not/a/fen'}, {}, {}]
    fake_class = _fake_analyzer_class(specs)
    config = _write_config(tmp_path)
    monkeypatch.setattr(run_rtmp_replay, 'XiangqiAnalyzer', fake_class)
    output = tmp_path / 'analysis'
    rc = run_rtmp_replay.main([
        '--video', str(video), '--config', str(config),
        '--output', str(output), '--every', '0.1', '--max-frames', '6',
        '--think-time', '10', '--no-ui-guard', '--no-frame-diff',
        '--no-warmup', '--max-failure-images', '0',
        '--recording-start', '2027-01-02T12:00:00+08:00',
    ])

    assert rc == 0
    summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    counts = summary['counts']
    assert counts['detections'] == 6
    assert counts['detect_successes'] == 5
    assert counts['detect_failures'] == 1
    assert counts['gate_rejected_occluded'] == 1
    assert counts['gate_rejected_confidence'] == 1
    assert counts['gate_rejected_invalid'] == 1
    assert counts['gate_passed'] == 2
    assert counts['fen_dedup_skipped'] == 1
    assert counts['engine_submitted'] == 1
    assert summary['failure_total'] == 4
    assert summary['failure_breakdown']['detector_failed']['count'] == 1
    assert summary['failure_breakdown']['occluded']['share_of_failures'] == 0.25
    assert summary['failures']['saved_frames'] == 4
    assert summary['meta']['sampling']['engine_enabled'] is True
    assert summary['onnx']['effective'] == ['CPUExecutionProvider']
    assert summary['config']['think_time_ms'] == 10

    failure_frames = sorted((output / 'failures').glob('*.jpg'))
    assert len(failure_frames) == 4
    with (output / 'frames.jsonl').open(encoding='utf-8') as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    assert [row['action'] for row in rows] == [
        'detection_failed', 'rejected_occluded',
        'rejected_confidence', 'rejected_invalid', 'submit', 'dedup']
    assert rows[0]['recorded_at'] == '2027-01-02T12:00:00.000+08:00'
    assert all(row['image_path'] for row in rows[:4])
    # 质量拒识也要保留检测到的 FEN，便于追查误识别而不是只看到“低置信度”。
    assert rows[1]['fen'] == FEN_A and rows[2]['fen'] == FEN_A
    assert rows[3]['fen'] == 'not/a/fen'
    assert rows[4]['image_path'] is None and rows[4]['engine_ok'] is True
    assert summary['failure_detail_counts']
    assert summary['models']['pose']['exists'] is False

    with (output / 'failure_index.csv').open(
            encoding='utf-8-sig', newline='') as handle:
        index_rows = list(csv.DictReader(handle))
    assert len(index_rows) == 4
    assert {row['failure_type'] for row in index_rows} == {
        'detector_failed', 'occluded', 'low_confidence', 'invalid_fen'}
    assert '典型失败帧' in (output / 'report.md').read_text(encoding='utf-8')
    assert '低置信度' in (output / 'report.md').read_text(encoding='utf-8')


def test_rtmp_replay_frame_diff_skips_unchanged_frames(
        tmp_path, monkeypatch):
    """动态 ROI 帧差生效：第一帧检测并提交引擎，后续相同的帧跳过检测。"""
    video = tmp_path / 'static.avi'
    _write_video(video, frame_count=5, fps=10)
    fake_class = _fake_analyzer_class([{} for _ in range(5)])
    rc, output, fake_class = _run(
        tmp_path, monkeypatch, fake_class, video,
        '--max-frames', '5', '--no-ui-guard', '--frame-diff-threshold', '12')

    assert rc == 0
    summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    assert summary['counts']['detections'] == 1
    assert summary['counts']['frame_diff_skipped'] == 4
    assert summary['counts']['engine_submitted'] == 1
    assert summary['meta']['sampling']['frame_diff_threshold'] == 12.0
    assert fake_class.instances[-1].prepare_calls == 1


def test_rtmp_replay_ui_guard_blocks_before_detection(
        tmp_path, monkeypatch):
    """界面保护命中时保存拦截帧但不调用检测器，也不算棋盘识别失败。"""
    class FakeUiDetector:
        seen_kwargs = []

        def __init__(self, *args, **kwargs):
            type(self).seen_kwargs.append(kwargs)

        def detect(self, frame):
            return UiState(
                state='result', label='结算/结果页', confidence=0.99,
                matched='fake_result.png')

    monkeypatch.setattr(run_rtmp_replay, 'UiStateDetector', FakeUiDetector)
    video = tmp_path / 'result.avi'
    _write_video(video, frame_count=3, fps=10)
    fake_class = _fake_analyzer_class([], forbid_prepare=True)
    rc, output, fake_class = _run(
        tmp_path, monkeypatch, fake_class, video,
        '--max-frames', '3')

    assert rc == 0
    summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    assert summary['counts']['ui_guard_blocked'] == 3
    assert summary['counts']['detections'] == 0
    assert summary['failure_total'] == 0
    assert len(list((output / 'blocked').glob('*.jpg'))) == 3
    assert not list((output / 'failures').glob('*.jpg'))
    assert fake_class.instances[-1].prepare_calls == 0
    assert fake_class.instances[-1].engine_calls == 0
    assert FakeUiDetector.seen_kwargs[-1]['enabled'] is True
    # RTMP 回放与实时 stream 输入一致：模板仍启用，通用矩形遮罩关闭。
    assert FakeUiDetector.seen_kwargs[-1]['overlay_check'] is False


def test_rtmp_replay_reads_segments_from_recording_manifest(
        tmp_path, monkeypatch):
    """只传 recording.json 时按 manifest 分段顺序读取，并使用每段录制时间。"""
    capture_dir = tmp_path / 'capture'
    capture_dir.mkdir()
    first = capture_dir / 'segment_001.avi'
    second = capture_dir / 'segment_002.avi'
    _write_video(first, frame_count=1, fps=10)
    _write_video(second, frame_count=1, fps=10)
    manifest = capture_dir / 'recording.json'
    manifest.write_text(json.dumps({
        'status': 'partial',
        'segments': [
            {'file': first.name, 'path': str(first),
             'started_at': '2027-01-02T12:30:00+08:00'},
            {'file': second.name, 'path': str(second),
             'started_at': '2027-01-02T12:31:00+08:00'},
        ],
    }), encoding='utf-8')
    fake_class = _fake_analyzer_class([{}, {}])
    config = _write_config(tmp_path)
    output = tmp_path / 'analysis'
    monkeypatch.setattr(run_rtmp_replay, 'XiangqiAnalyzer', fake_class)
    rc = run_rtmp_replay.main([
        '--recording', str(manifest), '--config', str(config),
        '--output', str(output), '--every', '0.1', '--max-frames', '2',
        '--think-time', '10', '--no-ui-guard', '--no-frame-diff',
        '--no-warmup',
    ])

    assert rc == 0
    with (output / 'frames.jsonl').open(encoding='utf-8') as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    assert len(rows) == 2
    assert [row['segment'] for row in rows] == [
        'segment_001.avi', 'segment_002.avi']
    assert rows[0]['recorded_at'] == '2027-01-02T12:30:00.000+08:00'
    assert rows[1]['recorded_at'] == '2027-01-02T12:31:00.000+08:00'
    summary = json.loads((output / 'summary.json').read_text(encoding='utf-8'))
    assert len(summary['meta']['videos']) == 2
    assert summary['meta']['recording']['status'] == 'partial'
