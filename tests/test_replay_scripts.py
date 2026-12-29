"""回放集脚本测试：抽帧、meta、读取与基准汇总（数据写到 tmp_path，不入库）"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from scripts.replay import extract_video_frames, run_replay


def _write_video(path, frame_count=10, fps=10, size=(64, 48)):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps,
                             (size[0], size[1]))
    if not writer.isOpened():
        pytest.skip('当前环境无法创建测试视频（VideoWriter 不可用）')
    for _ in range(frame_count):
        frame = np.zeros((size[1], size[0], 3), dtype=np.uint8)
        frame[:] = 120
        writer.write(frame)
    writer.release()


def test_extract_video_frames(tmp_path):
    """按间隔抽帧并写出 meta.json"""
    video = tmp_path / 'clip.avi'
    _write_video(video, frame_count=12, fps=10)

    out = tmp_path / 'replay_sets'
    rc = extract_video_frames.main([
        '--video', str(video), '--name', 'clip', '--every', '0.2',
        '--max-frames', '3', '--out', str(out)])

    assert rc == 0
    set_dir = out / 'clip'
    frames = sorted(set_dir.glob('frame_*.jpg'))
    assert len(frames) == 3

    meta = json.loads((set_dir / 'meta.json').read_text(encoding='utf-8'))
    assert meta['type'] == 'video'
    assert meta['count'] == 3
    assert meta['every_sec'] == 0.2
    assert [item['file'] for item in meta['frames']] == [p.name for p in frames]


def test_load_frames_prefers_meta_order(tmp_path):
    """load_frames 优先按 meta.json 中顺序读取"""
    set_dir = tmp_path / 'set1'
    set_dir.mkdir()
    for name in ('frame_0001.png', 'frame_0000.png'):
        cv2.imwrite(str(set_dir / name), np.zeros((8, 8, 3), np.uint8))
    meta = {'frames': [{'file': 'frame_0001.png'}, {'file': 'frame_0000.png'}]}
    (set_dir / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')

    frames = run_replay.load_frames(set_dir)
    assert [p.name for p in frames] == ['frame_0001.png', 'frame_0000.png']


def test_load_frames_falls_back_to_sorted_files(tmp_path):
    """没有 meta.json 时按文件名排序"""
    set_dir = tmp_path / 'set2'
    set_dir.mkdir()
    for name in ('b.png', 'a.jpg', 'notes.txt'):
        (set_dir / name).write_bytes(b'x')

    frames = run_replay.load_frames(set_dir)
    assert [p.name for p in frames] == ['a.jpg', 'b.png']


def test_summarize_wall():
    """墙钟耗时汇总"""
    summary = run_replay.summarize_wall([
        {'wall_ms': 100}, {'wall_ms': 200}, {'wall_ms': 300}])

    assert summary['count'] == 3
    assert summary['mean_ms'] == 200.0
    assert summary['median_ms'] == 200.0
    assert summary['min_ms'] == 100.0
    assert summary['max_ms'] == 300.0


def test_run_replay_end_to_end_with_fake_analyzer(tmp_path, monkeypatch):
    """run_replay 使用假分析器跑通：输出汇总 JSON、逐帧行"""
    set_dir = tmp_path / 'set'
    set_dir.mkdir()
    for index in range(2):
        cv2.imwrite(str(set_dir / f'frame_{index:04d}.png'),
                    np.zeros((24, 24, 3), np.uint8))

    config = tmp_path / 'config.json'
    config.write_text(json.dumps({
        'engine_path': 'engine.exe', 'pose_model_path': 'p.onnx',
        'classifier_model_path': 'c.onnx', 'player_side': 'red',
    }), encoding='utf-8')

    class FakeAnalyzer:
        def __init__(self, *args, **kwargs):
            self.quit_called = False

        def analyze_image(self, image, think_time=2000):
            return {'timings': {'detect': 0.01, 'recognize': 0.02, 'engine': 0.05}}

        def quit(self):
            self.quit_called = True

    monkeypatch.setattr(run_replay, 'XiangqiAnalyzer', FakeAnalyzer)
    out_json = tmp_path / 'out.json'

    rc = run_replay.main(['--set', str(set_dir), '--config', str(config),
                          '--think-time', '10', '--json', str(out_json)])

    assert rc == 0
    payload = json.loads(out_json.read_text(encoding='utf-8'))
    assert len(payload['rows']) == 2
    assert payload['summary']['frames'] == 2
    assert payload['rows'][0]['detect_ms'] == 10.0
    assert payload['rows'][0]['engine_ms'] == 50.0
