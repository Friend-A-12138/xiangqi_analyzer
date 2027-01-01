"""动态 ROI 局部帧差分 + 场景化阈值测试"""
import logging

import numpy as np
import pytest

import web.app as webapp
from src.config import (default_config, frame_diff_threshold_for,
                        normalize_config)
from src.frame_diff import (frame_difference, frame_region_signature,
                            frame_signature, is_frame_changed,
                            roi_from_keypoints)


def _blank(height=240, width=320):
    return np.zeros((height, width, 3), dtype=np.uint8)


def test_roi_from_keypoints_bounding_box():
    """ROI 来自检测到的棋盘四角（外接矩形）"""
    keypoints = [[10, 20], [200, 15], [12, 180], [198, 175]]
    assert roi_from_keypoints(keypoints, 320, 240) == (10, 15, 201, 181)


def test_roi_from_keypoints_padding_and_clamp():
    """padding 向外扩展并裁剪到画面范围"""
    keypoints = [[2, 3], [318, 4], [3, 238], [317, 237]]
    roi = roi_from_keypoints(keypoints, 320, 240, padding=5)
    assert roi == (0, 0, 320, 240)


def test_roi_from_keypoints_invalid_returns_none():
    """无关键点/NaN/尺寸非法 → None（不生成静态兜底 ROI）"""
    assert roi_from_keypoints(None, 320, 240) is None
    assert roi_from_keypoints([[1, 2]], 320, 240) is None
    assert roi_from_keypoints([[float('nan'), 0], [0, 0], [1, 1], [2, 2]],
                              320, 240) is None
    assert roi_from_keypoints([[10, 10], [20, 10], [10, 20], [20, 20]],
                              0, 240) is None


def test_region_signature_equals_crop_signature():
    """ROI 签名等于对裁剪区域直接生成签名"""
    frame = np.random.RandomState(0).randint(0, 255, (240, 320, 3), dtype=np.uint8)
    roi = (20, 30, 180, 200)

    assert np.allclose(frame_region_signature(frame, roi),
                       frame_signature(frame[30:200, 20:180]))


def test_region_signature_invalid_returns_none():
    frame = _blank()
    assert frame_region_signature(frame, None) is None
    assert frame_region_signature(None, (0, 0, 10, 10)) is None
    assert frame_region_signature(frame, (10, 10, 10, 10)) is None
    assert frame_region_signature(frame, (0, 0, 10, 10)) is not None


def test_roi_catches_small_change_full_frame_would_skip():
    """棋盘 ROI 内的小变化：全屏 MSE 低于阈值被忽略，ROI 内 MSE 能检出"""
    before = _blank()
    after = before.copy()
    after[50:52, 50:52] = 255          # 棋盘 ROI 内 2x2 的小变化（如一个棋子移动）

    roi = (10, 10, 110, 110)
    threshold = 5.0

    full_changed, full_score = is_frame_changed(
        frame_signature(after), frame_signature(before), threshold)
    roi_changed, roi_score = is_frame_changed(
        frame_region_signature(after, roi), frame_region_signature(before, roi),
        threshold)

    assert full_changed is False and full_score < threshold
    assert roi_changed is True and roi_score >= threshold
    assert frame_difference(frame_region_signature(after, roi),
                           frame_region_signature(before, roi)) > \
        frame_difference(frame_signature(after), frame_signature(before))


def test_roi_static_background_ignored():
    """ROI 外部的计时器/水花变化不影响 ROI 差分"""
    before = _blank()
    after = before.copy()
    after[200:230, 250:310] = 255      # ROI 外的大块变化

    roi = (10, 10, 110, 110)
    changed, _ = is_frame_changed(
        frame_region_signature(after, roi), frame_region_signature(before, roi), 3.0)
    assert changed is False


def test_scene_thresholds_defaults():
    """默认：模拟器静止画面阈值低，实拍视频流阈值高"""
    config = default_config()
    thresholds = config['frame_diff_thresholds']
    assert thresholds['emulator'] == 5.0
    assert thresholds['stream'] == 12.0
    assert thresholds['stream'] > thresholds['emulator']


def test_scene_thresholds_normalize():
    """场景阈值可覆盖、钳制并忽略未知场景"""
    result = normalize_config({'frame_diff_thresholds': {
        'stream': 20, 'emulator': 0, 'unknown': 5}})
    thresholds = result['frame_diff_thresholds']

    assert thresholds['stream'] == 20.0
    assert thresholds['emulator'] == 0.0
    assert thresholds['screen'] == default_config()['frame_diff_thresholds']['screen']
    assert 'unknown' not in thresholds


def test_scene_thresholds_bad_shape_falls_back():
    result = normalize_config({'frame_diff_thresholds': 'fast'})
    assert result['frame_diff_thresholds'] == default_config()['frame_diff_thresholds']


def test_config_example_thresholds_match_defaults():
    """config.example.json 的场景阈值与默认配置保持一致"""
    import json
    from pathlib import Path

    example = json.loads(
        (Path(__file__).resolve().parent.parent / 'config' / 'config.example.json')
        .read_text(encoding='utf-8'))
    assert example['frame_diff_thresholds'] == default_config()['frame_diff_thresholds']
    assert example['frame_diff_thresholds']['emulator'] == 5.0


def test_threshold_for_source():
    """frame_diff_threshold_for 按当前 source_type 取阈值"""
    config = default_config()
    config['source_type'] = 'stream'
    assert frame_diff_threshold_for(config) == 12.0
    config['source_type'] = 'emulator'
    assert frame_diff_threshold_for(config) == 5.0

    legacy = default_config()
    legacy.pop('frame_diff_thresholds')
    legacy['frame_diff_threshold'] = 4.5
    legacy['source_type'] = 'stream'
    assert frame_diff_threshold_for(legacy) == 4.5


class _Frames:
    """按顺序返回预设帧序列；用完后重复最后一帧"""

    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture_window(self, region=None):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame


class _StopLoop(Exception):
    pass


def test_analysis_loop_dynamic_roi_follows_detection(tmp_path, monkeypatch, caplog):
    """ROI 由每帧检测结果动态生成：检测更新 keypoints → ROI 跟随移动"""
    caplog.set_level(logging.INFO)
    frame1 = _blank()
    frame3 = frame1.copy()
    frame3[50:56, 50:56] = 255          # ROI A 内的小变化
    frame5 = frame3.copy()
    frame5[50:56, 200:206] = 255        # ROI B 内的小变化
    sequence = [frame1, frame1.copy(), frame3, frame3.copy(), frame5]

    keypoints_a = [[10, 10], [110, 10], [10, 110], [110, 110]]
    keypoints_b = [[150, 10], [250, 10], [150, 110], [250, 110]]

    class RoiAnalyzer:
        def __init__(self):
            self.calls = []
            self.keypoints_seq = [keypoints_a, keypoints_b, keypoints_b]
            self.fen_seq = [
                '4k4/9/9/9/9/9/9/9/9/3K5',
                '3k5/9/9/9/9/9/9/9/9/4K4',
                '4k4/9/9/9/9/9/9/9/9/5K3',
            ]

        def prepare_analysis(self, image):
            index = min(len(self.calls), len(self.keypoints_seq) - 1)
            return {
                'fen': self.fen_seq[index],
                'detect_time': 0.01,
                'confidence': 0.9,
                'occluded_count': 0,
                'arrow': None,
                'keypoints': self.keypoints_seq[index],
                'timings': {'detect': 0.01, 'recognize': 0.01},
                '_frame': image,
            }

        def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
            self.calls.append(prepared['_frame'])
            result = dict(prepared)
            result.pop('_frame', None)
            result.update({
                'arrow': None,
                'best_move': 'h2e2',
                'timings': dict(prepared.get('timings') or {}, engine=0.01),
            })
            return result

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
                     'analysis_interval': 1, 'think_time': 100,
                     'stable_frame_count': 1},
                    config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Frames(sequence))
    monkeypatch.setattr(webapp.socketio, 'emit', lambda name, payload=None: None)

    analyzer = RoiAnalyzer()
    webapp.analyzer = analyzer
    webapp.metrics.reset()
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.running = True

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= 5:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)

    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    # 第 1 帧（无 ROI）分析；第 2 帧同画面跳过；
    # 第 3 帧 ROI A 内变化 → 分析，检测返回新 keypoints（ROI B）；
    # 第 4 帧同画面跳过；第 5 帧 ROI B 内变化 → 分析
    assert len(analyzer.calls) == 3
    assert analyzer.calls[0] is frame1
    assert analyzer.calls[1] is frame3
    assert analyzer.calls[2] is frame5
    assert webapp.last_board_roi == (150, 10, 251, 111)
    metrics_snapshot = webapp.metrics.snapshot()['counters']
    assert metrics_snapshot['frame_diff_checked'] == 5
    assert metrics_snapshot['frame_diff_skipped'] == 2
    assert metrics_snapshot['frame_diff_changed'] == 3
    assert '画面无变化' in caplog.text
