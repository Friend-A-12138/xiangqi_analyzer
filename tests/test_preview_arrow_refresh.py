"""R14 回归：预览在棋盘静止但箭头变化时刷新，并在新局面出现时摘掉旧箭头"""
import numpy as np

import web.app as webapp

FEN_OLD = '4k4/9/9/9/9/9/9/9/9/3K5'
FEN_NEW = '3k5/9/9/9/9/9/9/9/9/4K4'


class _SameFrameCapture:
    def __init__(self, frame):
        self.frame = frame

    def capture_window(self, region=None):
        return self.frame


class _StopLoop(Exception):
    pass


def test_static_frame_refreshes_preview_once_when_arrow_arrives(tmp_path, monkeypatch):
    """固定画面：首帧无箭头预览 → 收到走法后补一次带箭头预览 → 后续静止不再推"""
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'frame_diff_thresholds': {'screen': 8.0},
    }, config_file_path=str(tmp_path / 'config.json'))

    frame = np.zeros((240, 320, 3), dtype=np.uint8)
    monkeypatch.setattr(webapp, 'screen_capture', _SameFrameCapture(frame))
    events = []
    monkeypatch.setattr(webapp.socketio, 'emit',
                        lambda name, payload=None: events.append((name, payload)))

    draws = []

    def fake_draw(image, arrow):
        draws.append(arrow)
        return image.copy()

    monkeypatch.setattr(webapp, 'draw_on_original', fake_draw)

    arrow = {
        'from_square': 'h2', 'to_square': 'e2', 'side': 'red',
        'board': {'from': [10, 10], 'to': [50, 10], 'cell': 20},
        'original': {'from': [10, 10], 'to': [60, 10], 'cell': 20},
    }
    webapp.latest_arrow = None
    webapp.latest_result = None
    webapp.last_preview_signature = None
    webapp.last_preview_arrow = None
    webapp.last_board_roi = None
    webapp.running = True

    state = {'sleeps': 0}

    def fake_sleep(seconds):
        state['sleeps'] += 1
        # 第一帧预览后模拟引擎结果到达：给静止画面换上新的走法箭头
        if state['sleeps'] == 1:
            webapp.latest_arrow = arrow
        if state['sleeps'] >= 3:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', fake_sleep)
    try:
        webapp.capture_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False

    previews = [payload for name, payload in events if name == 'preview']
    assert len(previews) == 2
    assert draws == [arrow]
    assert webapp.last_preview_arrow is arrow


def test_new_position_clears_stale_arrow_before_engine_search(tmp_path, monkeypatch):
    """新局面通过校验后、提交引擎前，旧走法箭头必须已从预览状态摘掉"""
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'screen', 'source_value': '',
        'analysis_interval': 1, 'think_time': 100,
        'stable_frame_count': 1, 'min_confidence': 0.5,
        'frame_diff_thresholds': {'screen': 0.0},
    }, config_file_path=str(tmp_path / 'config.json'))
    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    monkeypatch.setattr(webapp, 'screen_capture', _SameFrameCapture(frame))

    old_arrow = {
        'from_square': 'h2', 'to_square': 'e2', 'side': 'red',
        'original': {'from': [1, 1], 'to': [9, 1], 'cell': 10},
    }
    new_arrow = {
        'from_square': 'b2', 'to_square': 'e2', 'side': 'red',
        'original': {'from': [50, 1], 'to': [80, 1], 'cell': 10},
    }

    class NewPositionAnalyzer:
        def __init__(self):
            self.arrow_seen_before_search = []

        def prepare_analysis(self, image):
            return {
                'fen': FEN_NEW,
                'confidence': 0.9,
                'occluded_count': 0,
                'player_side': 'red',
                'player_side_mode': 'red',
                'detect_time': 0.01,
                'keypoints': None,
                'timings': {'detect': 0.01, 'recognize': 0.01},
            }

        def finish_analysis(self, prepared, think_time=2000, progress_callback=None):
            self.arrow_seen_before_search.append(webapp.latest_arrow)
            result = dict(prepared)
            result.update({
                'arrow': new_arrow,
                'best_move': 'b2e2',
                'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.05},
            })
            return result

    analyzer = NewPositionAnalyzer()
    webapp.analyzer = analyzer
    webapp.latest_arrow = old_arrow
    webapp.latest_result = {'fen': FEN_OLD, 'arrow': old_arrow}
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = FEN_OLD
    webapp.last_analyzed_side = 'red'
    webapp.running = True
    webapp.metrics.reset()

    state = {'sleeps': 0}

    def stop_sleep(seconds):
        state['sleeps'] += 1
        if state['sleeps'] >= 1:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    # finish_analysis 开始搜索时旧箭头已经为空；新结果返回后才恢复为新箭头
    assert analyzer.arrow_seen_before_search == [None]
    assert webapp.latest_arrow == new_arrow
    assert webapp.latest_result['arrow'] == new_arrow
