"""T01：对局界面/弹窗识别，非对局画面禁止引擎提交与自动点击。"""
import logging
from pathlib import Path

import cv2
import numpy as np

import web.app as webapp
from src.ui_state import (UiState, UiStateDetector,
                          should_check_generic_overlay)

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = ROOT / 'assets' / 'ui_templates'
TEMPLATE_SPECS = {
    'result_play_again.png': ('result', '结算/结果页'),
    'settlement_3d.png': ('settlement', '3D 结算动画'),
    'disconnect.png': ('disconnect', '断线/对局结束提示'),
}


class _StopLoop(Exception):
    pass


def _template_color(name):
    image = cv2.imread(str(TEMPLATE_DIR / name), cv2.IMREAD_COLOR)
    assert image is not None, name
    return image


def _frame_with_template(name, size=(1393, 765), scale=1.0):
    """把模板贴到空白画面的对应位置，构造可识别的界面帧。"""
    frame = np.zeros((size[0], size[1], 3), dtype=np.uint8)
    image = _template_color(name)
    if scale != 1.0:
        image = cv2.resize(image, None, fx=scale, fy=scale,
                           interpolation=cv2.INTER_LINEAR)
    if name == 'result_play_again.png':
        x, y = int(270 * scale), int(1224 * scale)
    elif name == 'settlement_3d.png':
        x, y = int(100 * scale), int(960 * scale)
    else:
        x, y = int(340 * scale), int(80 * scale)
    h, w = image.shape[:2]
    frame[y:y + h, x:x + w] = image
    return frame


def _modal_frame():
    """中央大面板（模拟长将/裁决/认输等弹窗），背景带纹理避免纯色短路。"""
    rng = np.random.RandomState(1)
    frame = rng.randint(10, 80, (1393, 765, 3), dtype=np.uint8)
    # 中央大面板 + 边框 + 按钮
    cv2.rectangle(frame, (150, 570), (615, 830), (40, 40, 40), -1)
    cv2.rectangle(frame, (155, 575), (610, 825), (238, 232, 214), -1)
    cv2.rectangle(frame, (285, 760), (475, 805), (200, 150, 40), -1)
    cv2.putText(frame, 'CONFIRM', (235, 680),
                cv2.FONT_HERSHEY_SIMPLEX, 1.1, (30, 30, 30), 2, cv2.LINE_AA)
    return frame


def test_ui_state_detector_matches_templates_and_keeps_playing_for_normal_frame():
    """专用模板可识别结果页/3D 结算/断线；空白对局帧仍为 playing。"""
    detector = UiStateDetector()
    assert set(TEMPLATE_SPECS).issubset(set(detector.template_names))

    for name, (state, label) in TEMPLATE_SPECS.items():
        result = detector.detect(_frame_with_template(name))
        assert result.blocked is True
        assert result.state == state
        assert result.label == label
        assert result.confidence >= 0.82

    assert detector.detect(np.zeros((1393, 765, 3), dtype=np.uint8)).blocked is False
    assert detector.detect(np.full((240, 320, 3), 127, dtype=np.uint8)).state == 'playing'
    assert UiStateDetector(enabled=False).detect(
        _frame_with_template('result_play_again.png')).state == 'playing'

    # 模板来自 765 宽窗口；1080×1920 的模拟器内容帧缩放到参考宽度后仍应命中
    scaled_frame = _frame_with_template(
        'result_play_again.png', size=(1920, 1080), scale=1080 / 765)
    result = detector.detect(scaled_frame)
    assert result.state == 'result' and result.blocked is True


def test_ui_state_detector_generic_modal_and_extension_template(tmp_path):
    """通用居中面板检测阻塞弹窗；blocking_*.png 扩展模板自动加载。"""
    detector = UiStateDetector()
    modal = detector.detect(_modal_frame())
    assert modal.blocked is True
    assert modal.state == 'blocking'
    assert modal.matched == 'overlay'

    # 把任一裁剪区域命名成 blocking_*.png 即可扩展
    custom = tmp_path / 'blocking_custom.png'
    cv2.imwrite(str(custom), _template_color('settlement_3d.png'))
    custom_detector = UiStateDetector(template_dir=tmp_path, overlay_check=False)
    result = custom_detector.detect(_frame_with_template('settlement_3d.png'))
    assert result.state == 'blocking'
    assert result.matched == 'blocking_custom.png'


def test_generic_overlay_can_be_disabled_per_call_for_stream_frames():
    """通用遮罩只适合 UI 输入；stream 源可跳过它而保留模板匹配。"""
    assert should_check_generic_overlay('stream') is False
    assert should_check_generic_overlay('emulator') is True
    assert should_check_generic_overlay('screen') is True

    detector = UiStateDetector()
    assert detector.detect(_modal_frame()).matched == 'overlay'
    assert detector.detect(_modal_frame(), overlay_check=False).state == 'playing'

    # 跳过通用遮罩不等于关闭界面保护：结算页模板仍然必须命中。
    result_frame = _frame_with_template('result_play_again.png')
    blocked = detector.detect(result_frame, overlay_check=False)
    assert blocked.state == 'result' and blocked.matched == 'result_play_again.png'


def _setup_web(tmp_path, **overrides):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    config = {
        'engine_path': 'x',
        'source_type': 'screen',
        'source_value': '',
        'analysis_interval': 1,
        'think_time': 100,
        'stable_frame_count': 1,
        'frame_diff_thresholds': {'screen': 0.0},
    }
    config.update(overrides)
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))
    webapp.running = False
    webapp.latest_result = None
    webapp.latest_arrow = None
    webapp.last_board_roi = None
    webapp.last_analyzed_signature = None
    webapp.last_analyzed_fen = None
    webapp.last_analyzed_side = None
    webapp.metrics.reset()


class _FakeCapture:
    def __init__(self, frames):
        self.frames = frames
        self.index = 0

    def capture_window(self, region=None):
        frame = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return frame

    def capture(self, region=None):
        return self.frames[min(self.index, len(self.frames) - 1)]


def test_analysis_loop_blocks_ui_state_and_resumes_after_playing(
        tmp_path, monkeypatch, caplog):
    """真实 analysis_loop：结果页帧跳过检测/引擎并计数，恢复对局后继续分析。"""
    caplog.set_level(logging.INFO)
    _setup_web(tmp_path)
    result_frame = _frame_with_template('result_play_again.png')
    normal_frame = np.zeros((1393, 765, 3), dtype=np.uint8)
    monkeypatch.setattr(webapp, 'screen_capture',
                        _FakeCapture([result_frame, result_frame, normal_frame]))

    class _Analyzer:
        def __init__(self):
            self.prepare_calls = 0
            self.search_calls = 0

        def prepare_analysis(self, image):
            self.prepare_calls += 1
            return {
                'fen': 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR',
                'board': [[None] * 9 for _ in range(10)],
                'player_side': 'red',
                'confidence': 0.9,
                'occluded_count': 0,
                'keypoints': None,
                'timings': {'detect': 0.01, 'recognize': 0.01},
            }

        def finish_analysis(self, prepared, think_time=2000,
                            progress_callback=None):
            self.search_calls += 1
            result = dict(prepared)
            result.update({
                'best_move': 'h2e2',
                'score': 0.1,
                'arrow': None,
                'timings': {'detect': 0.01, 'recognize': 0.01, 'engine': 0.01},
            })
            return result

    analyzer = _Analyzer()
    monkeypatch.setattr(webapp, 'analyzer', analyzer)
    monkeypatch.setattr(webapp.socketio, 'emit', lambda name, payload=None: None)
    webapp.running = True
    sleeps = []

    def stop_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise _StopLoop()

    monkeypatch.setattr(webapp.time, 'sleep', stop_sleep)
    try:
        webapp.analysis_loop()
    except _StopLoop:
        pass
    finally:
        webapp.running = False
        webapp.analyzer = None

    assert analyzer.prepare_calls == 1
    assert analyzer.search_calls == 1
    counters = webapp.metrics.snapshot()['counters']
    assert counters['ui_guard_blocked'] == 2
    assert counters['engine_submitted'] == 1
    assert webapp.ui_state == 'playing'
    assert '界面保护：识别到结算/结果页' in caplog.text
    assert '界面保护：已恢复对局画面' in caplog.text


def test_auto_play_fresh_check_rejects_ui_blocked_frame(
        tmp_path, monkeypatch):
    """点击前重新抓帧发现结果页/弹窗时，自动点击拒绝。"""
    _setup_web(tmp_path, source_type='emulator', auto_play=True)
    frame = _frame_with_template('result_play_again.png')
    capture = _FakeCapture([frame])
    monkeypatch.setattr(webapp, 'emulator_capture', capture)
    capture.get_capture_origin = lambda: (100, 200)

    class _Analyzer:
        def prepare_analysis(self, image):
            raise AssertionError('界面阻塞帧不应再检测棋盘')

    monkeypatch.setattr(webapp, 'analyzer', _Analyzer())
    result = {'fen': 'fen', 'player_side': 'red', 'best_move': 'h2e2',
              'arrow': {'original': {'from': [10, 20], 'to': [30, 40]}}}
    ok, reason = webapp._auto_play_result_still_current(result)
    assert ok is False
    assert '结算/结果页' in reason
    assert webapp.ui_state == 'result'


def test_ui_state_diagnostics_and_status_show_blocked_page(
        tmp_path, monkeypatch):
    """诊断接口/状态接口/页面可看到界面保护暂停原因与累计拦截帧。"""
    _setup_web(tmp_path)
    webapp.ui_state_detector = UiStateDetector()
    webapp.metrics.count('ui_guard_blocked', 3)
    result = webapp._update_ui_state(
        _frame_with_template('result_play_again.png'))
    assert result.state == 'result'

    snapshot = webapp._diagnostics_snapshot()
    assert snapshot['ui']['blocked'] is True
    assert snapshot['ui']['label'] == '结算/结果页'
    assert snapshot['ui']['blocked_frames'] == 3

    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    status = client.get('/api/status').get_json()
    assert status['ui_state']['blocked'] is True
    assert status['ui_state']['label'] == '结算/结果页'
    diag_json = client.get('/api/diagnostics').get_json()
    assert diag_json['ui']['blocked'] is True
    page = client.get('/diagnostics').get_data(as_text=True)
    assert '界面保护' in page and '结算/结果页' in page
    index = client.get('/').get_data(as_text=True)
    assert 'ui-guard-alert' in index and "socket.on('ui_state'" in index


def test_web_ui_guard_skips_generic_overlay_for_stream_but_keeps_templates(
        tmp_path, monkeypatch):
    """实时循环按输入源选择通用遮罩：RTMP 不误拦实物棋盘，结算模板仍生效。"""
    _setup_web(tmp_path, source_type='emulator')
    emulator_modal = webapp._update_ui_state(_modal_frame())
    assert emulator_modal.blocked is True
    assert emulator_modal.matched == 'overlay'

    monkeypatch.setitem(webapp.analysis_config, 'source_type', 'stream')
    stream_modal = webapp._update_ui_state(_modal_frame())
    assert stream_modal.state == 'playing'
    assert stream_modal.blocked is False

    result_frame = _frame_with_template('result_play_again.png')
    stream_result = webapp._update_ui_state(result_frame)
    assert stream_result.state == 'result'
    assert stream_result.blocked is True
    assert stream_result.matched == 'result_play_again.png'
