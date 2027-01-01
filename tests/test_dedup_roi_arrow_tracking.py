"""R13 回归：棋盘平移但局面未变时，ROI/签名与已有箭头跟随新位置更新"""
import numpy as np

import web.app as webapp
from src.chess_analyzer import XiangqiAnalyzer
from src.frame_diff import frame_region_signature

FEN = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'
CORNERS = [[0, 0], [449, 0], [0, 499], [449, 499]]
KEYPOINTS_A = [[0, 0], [159, 0], [0, 119], [159, 119]]
KEYPOINTS_B = [[160, 0], [319, 0], [160, 119], [319, 119]]
ROI_A = (0, 0, 160, 120)
ROI_B = (160, 0, 320, 120)


def _expand(fen):
    rows = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        rows.append(cells)
    return rows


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


class _MovedBoardAnalyzer(XiangqiAnalyzer):
    """真实几何投影 + 假检测序列；第一帧在左，后续帧在右，FEN 相同"""

    def __init__(self):
        self.index = 0
        self.detections = []
        self.engine_calls = 0

    def prepare_analysis(self, image):
        index = self.index
        self.index += 1
        self.detections.append(image)
        keypoints = KEYPOINTS_A if index == 0 else KEYPOINTS_B
        return {
            'fen': FEN,
            'board': _expand(FEN),
            'player_side': 'red',
            'player_side_mode': 'red',
            'confidence': 0.9,
            'occluded_count': 0,
            'detect_time': 0.01,
            'keypoints': keypoints,
            'board_corners': CORNERS,
            'transformed_board': np.zeros((500, 450, 3), dtype=np.uint8),
            'original_with_keypoints': image,
            'scores': [0.9],
            'timings': {'detect': 0.01, 'recognize': 0.01},
        }

    def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
        self.engine_calls += 1
        arrow = self._build_arrow('h2e2', prepared, prepared['board'])
        result = dict(prepared)
        result.update({
            'best_move': 'h2e2',
            'best_move_cn': '炮二平五',
            'score': 0.42,
            'arrow': arrow,
            'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
        })
        return result


def test_dedup_tracks_moved_board_reprojects_arrow_and_skips_static(tmp_path, monkeypatch):
    frame_left = np.zeros((240, 320, 3), dtype=np.uint8)
    frame_left[50:56, 50:56] = 255
    frame_right = np.zeros((240, 320, 3), dtype=np.uint8)
    frame_right[50:56, 210:216] = 255
    sequence = [frame_left, frame_right, frame_right.copy(), frame_right.copy()]

    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 1,
    }, config_file_path=str(tmp_path / 'config.json'))
    monkeypatch.setattr(webapp, 'screen_capture', _Frames(sequence))

    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    analyzer = _MovedBoardAnalyzer()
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
        if state['sleeps'] >= len(sequence):
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    # 左棋盘首帧提交一次引擎；右棋盘相同 FEN 去重；后两帧静止被帧差跳过
    assert analyzer.engine_calls == 1
    assert len(analyzer.detections) == 2
    assert len([name for name, _ in events if name == 'analysis_result']) == 1

    # ROI 与签名在去重时也必须更新到右侧新位置
    assert webapp.last_board_roi == ROI_B
    assert webapp.last_analyzed_signature is not None
    assert webapp.last_analyzed_signature.shape == frame_region_signature(
        frame_right, ROI_B).shape
    assert np.array_equal(
        webapp.last_analyzed_signature,
        frame_region_signature(frame_right, ROI_B))
    assert not np.array_equal(
        frame_region_signature(frame_right, ROI_A),
        frame_region_signature(frame_right, ROI_B))

    # 已有箭头重新投影到右侧；/api/result 与预览使用的箭头一致
    assert webapp.latest_arrow is not None
    assert webapp.latest_result is not None
    assert webapp.latest_result['arrow'] == webapp.latest_arrow
    assert webapp.latest_arrow['from_square'] == 'h2'
    assert webapp.latest_arrow['to_square'] == 'e2'
    original = webapp.latest_arrow['original']
    assert isinstance(original['from'], list) and len(original['from']) == 2
    assert original['from'][0] > 160
    assert original['to'][0] > 160

    counters = webapp.metrics.snapshot()['counters']
    assert counters['frame_diff_checked'] == 4
    assert counters['frame_diff_changed'] == 2
    assert counters['frame_diff_skipped'] == 2
    assert counters['gate_checked'] == 2
    assert counters['gate_passed'] == 2
    assert counters['fen_dedup_skipped'] == 1
