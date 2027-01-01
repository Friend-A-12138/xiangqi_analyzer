"""MuMu IPC 增强控制：配置、前置检测、截图/触控与安全回退"""
import ctypes

import numpy as np
import pytest

import web.app as webapp
from src import mumu_ipc
from src.auto_player import (EmulatorAutoPlayer, board_to_fen,
                             expected_fen_after_move)
from src.config import default_config, normalize_config
from src.mumu_ipc import (DLL_NAME, MuMuIpcController, MuMuIpcError,
                          benchmark_capture_reduction, check_mumu_ipc,
                          find_mumu_ipc_dll, resolve_mumu_install_root)

FEN_START = 'rnbakabnr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RNBAKABNR'


def _expand(fen):
    board = []
    for row in fen.split('/'):
        cells = []
        for ch in row:
            cells.extend(['.'] * int(ch) if ch.isdigit() else [ch])
        board.append(cells)
    return board


class _FakeIpcLibrary:
    """模拟 external_renderer_ipc.dll 的导出函数。"""

    def __init__(self, width=3, height=2, raw=None):
        self.width = width
        self.height = height
        self.handle = 17
        self.display_id = 0
        self.raw = raw
        self.connect_calls = []
        self.disconnect_calls = []
        self.down_calls = []
        self.up_calls = []
        self.capture_calls = 0
        self.capture_rc = 0
        self.down_rc = 0
        self.up_rc = 0

    @staticmethod
    def _set_int(pointer, value):
        pointer._obj.value = value

    def nemu_connect(self, path, index):
        self.connect_calls.append((path, index))
        return self.handle

    def nemu_disconnect(self, handle):
        self.disconnect_calls.append(handle)

    def nemu_get_display_id(self, handle, package, flag):
        return self.display_id

    def nemu_capture_display(self, handle, display, size, width_ptr,
                             height_ptr, pixels):
        self.capture_calls += 1
        self._set_int(width_ptr, self.width)
        self._set_int(height_ptr, self.height)
        if pixels is not None and size:
            data = np.asarray(self.raw, dtype=np.uint8).tobytes()
            ctypes.memmove(pixels, data, min(len(data), size))
        return self.capture_rc

    def nemu_input_event_finger_touch_down(self, handle, display, finger,
                                          x, y):
        self.down_calls.append((handle, display, finger, x, y))
        return self.down_rc

    def nemu_input_event_finger_touch_up(self, handle, display, finger):
        self.up_calls.append((handle, display, finger))
        return self.up_rc


def _make_install_root(tmp_path, name='mumu'):
    root = tmp_path / name
    dll = root / 'shell' / 'sdk' / DLL_NAME
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b'fake')
    return root


def _controller_with_fake(monkeypatch, tmp_path, fake, **kwargs):
    root = _make_install_root(tmp_path)
    monkeypatch.setattr(mumu_ipc, '_bind_library',
                        lambda dll_path, install_root: fake)
    controller = MuMuIpcController(install_path=str(root), **kwargs)
    controller.connect()
    return controller, root


def _web_setup(tmp_path, **overrides):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    config = {
        'engine_path': 'x',
        'source_type': 'emulator',
        'source_value': 'MuMu',
        'analysis_interval': 1,
        'think_time': 100,
        'stable_frame_count': 1,
        'frame_diff_thresholds': {'emulator': 0.0},
    }
    config.update(overrides)
    webapp.init_app(config, config_file_path=str(tmp_path / 'config.json'))
    webapp.running = False
    webapp.emulator_capture = None
    webapp.screen_capture = None
    webapp.stream_processor = None
    webapp.auto_play_expected_fen = None
    webapp.auto_play_expected_board = None
    webapp.auto_play_expected_side = None
    webapp.metrics.reset()
    client = webapp.app.test_client()
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    return client


def test_emulator_control_config_defaults_and_normalization():
    config = default_config()
    assert config['emulator_control_mode'] == 'window'
    assert config['mumu_install_path'] == ''
    assert config['mumu_instance_index'] == 0

    normalized = normalize_config({
        'emulator_control_mode': 'invalid',
        'mumu_install_path': '  D:\\MuMu  ',
        'mumu_instance_index': 150,
    })
    assert normalized['emulator_control_mode'] == 'window'
    assert normalized['mumu_install_path'] == 'D:\\MuMu'
    assert normalized['mumu_instance_index'] == 99
    assert normalize_config({'emulator_control_mode': 'mumu_ipc'})[
        'emulator_control_mode'] == 'mumu_ipc'


def test_find_mumu_ipc_dll_in_supported_layouts(tmp_path):
    shell_root = tmp_path / 'shell_layout'
    dll = shell_root / 'shell' / 'sdk' / DLL_NAME
    dll.parent.mkdir(parents=True)
    dll.write_bytes(b'x')
    assert find_mumu_ipc_dll(shell_root) == dll

    nx_root = tmp_path / 'nx_layout'
    nx_dll = nx_root / 'nx_device' / '12.0' / 'shell' / 'sdk' / DLL_NAME
    nx_dll.parent.mkdir(parents=True)
    nx_dll.write_bytes(b'x')
    assert find_mumu_ipc_dll(nx_root) == nx_dll
    assert find_mumu_ipc_dll(tmp_path / 'missing') is None


def test_resolve_mumu_install_root_explicit_and_auto(tmp_path, monkeypatch):
    root = _make_install_root(tmp_path)
    exe = root / 'shell' / 'MuMuPlayer.exe'
    exe.write_bytes(b'x')

    assert resolve_mumu_install_root(str(root)) == root.resolve()
    assert resolve_mumu_install_root(str(root / 'shell')) == root.resolve()
    assert resolve_mumu_install_root(str(exe)) == root.resolve()

    monkeypatch.setattr(mumu_ipc, '_iter_mumu_process_paths', lambda: iter(()))
    monkeypatch.setattr(mumu_ipc, '_registry_install_roots',
                        lambda: iter([exe]))
    monkeypatch.setattr(mumu_ipc, '_known_install_roots', lambda: iter(()))
    assert resolve_mumu_install_root('') == root.resolve()


def test_resolve_mumu_install_root_missing_path_reports_reason(
        tmp_path, monkeypatch):
    with pytest.raises(MuMuIpcError, match='安装路径不存在'):
        resolve_mumu_install_root(str(tmp_path / 'not_there'))

    monkeypatch.setattr(mumu_ipc, '_iter_mumu_process_paths', lambda: iter(()))
    monkeypatch.setattr(mumu_ipc, '_registry_install_roots',
                        lambda: iter(()))
    monkeypatch.setattr(mumu_ipc, '_known_install_roots', lambda: iter(()))
    with pytest.raises(MuMuIpcError, match='未找到正在运行的 MuMu'):
        resolve_mumu_install_root('')


def test_mumu_ipc_capture_decodes_rgba_shape_flip_and_origin(
        tmp_path, monkeypatch):
    # 接口返回 (height, width, RGBA) 且上下颠倒；BGR 顺序需正确转换。
    raw = np.array([
        [[1, 2, 3, 255], [4, 5, 6, 255]],
        [[7, 8, 9, 255], [10, 11, 12, 255]],
        [[13, 14, 15, 255], [16, 17, 18, 255]],
    ], dtype=np.uint8)
    fake = _FakeIpcLibrary(width=2, height=3, raw=raw)
    controller, root = _controller_with_fake(monkeypatch, tmp_path, fake)

    frame = controller.capture()
    assert frame.shape == (3, 2, 3)
    assert frame[0, 0].tolist() == [15, 14, 13]
    assert frame[0, 1].tolist() == [18, 17, 16]
    assert frame[2, 0].tolist() == [3, 2, 1]
    assert controller.get_capture_origin() == (0, 0)
    assert controller.width == 2 and controller.height == 3
    assert fake.connect_calls == [(str(root), 0)]

    controller.close()
    assert fake.disconnect_calls == [17]
    assert controller.connected is False
    assert controller.get_capture_origin() is None


def test_mumu_ipc_tap_uses_one_finger_and_releases(tmp_path, monkeypatch):
    fake = _FakeIpcLibrary(width=1080, height=1920)
    sleeps = []
    controller, _ = _controller_with_fake(
        monkeypatch, tmp_path, fake, tap_hold=0.03, sleeper=sleeps.append)

    controller.tap(100, 200)

    assert fake.down_calls == [(17, 0, 1, 100, 200)]
    assert fake.up_calls == [(17, 0, 1)]
    assert sleeps == [0.03]


def test_mumu_ipc_tap_rejects_invalid_coordinate_and_failed_press(
        tmp_path, monkeypatch):
    fake = _FakeIpcLibrary(width=1080, height=1920)
    controller, _ = _controller_with_fake(
        monkeypatch, tmp_path, fake, tap_hold=0)

    with pytest.raises(MuMuIpcError, match='超出屏幕范围'):
        controller.tap(-1, 0)
    assert fake.down_calls == []

    fake.down_rc = 5
    with pytest.raises(MuMuIpcError, match='按下失败'):
        controller.tap(100, 200)
    assert fake.up_calls == []

    fake.down_rc = 0
    fake.up_rc = 9
    with pytest.raises(MuMuIpcError, match='抬起失败'):
        controller.tap(100, 200)
    assert len(fake.up_calls) == 1


def test_check_mumu_ipc_success_and_failure(tmp_path, monkeypatch):
    raw = np.zeros((2, 4, 4), dtype=np.uint8)
    raw[..., 3] = 255
    fake = _FakeIpcLibrary(width=4, height=2, raw=raw)
    root = _make_install_root(tmp_path)
    monkeypatch.setattr(mumu_ipc, '_bind_library',
                        lambda dll_path, install_root: fake)

    result = check_mumu_ipc(
        str(root), 0,
        baseline_capture=lambda: np.zeros((2, 4, 3), dtype=np.uint8),
        ipc_samples=2, baseline_samples=2)
    assert result['success'] is True
    assert result['width'] == 4 and result['height'] == 2
    assert result['install_path'] == str(root)
    assert result['touch_api_available'] is True
    assert result['ipc_capture_ms'] is not None
    assert result['window_capture_ms'] is not None
    assert result['baseline_error'] is None
    assert fake.disconnect_calls == [17]

    failed = check_mumu_ipc(str(tmp_path / 'missing'))
    assert failed['success'] is False
    assert failed['stage'] == 'discovery'
    assert '安装路径不存在' in failed['error']


def test_benchmark_capture_reduction_percentage():
    result = benchmark_capture_reduction(4.0, 40.0)
    assert result['capture_reduction_pct'] == 90.0
    assert result['capture_speedup'] == 10.0
    assert benchmark_capture_reduction(None, 40.0) == {
        'capture_reduction_pct': None, 'capture_speedup': None}
    assert benchmark_capture_reduction(40.0, 4.0)[
        'capture_reduction_pct'] < 0
    assert benchmark_capture_reduction(0, 40.0)[
        'capture_reduction_pct'] is None


def test_create_emulator_backend_uses_configured_mode_and_closes(
        tmp_path, monkeypatch):
    _web_setup(tmp_path)

    class _WindowCapture:
        def __init__(self, name):
            self.emulator_name = name

    class _FakeController:
        def __init__(self, emulator_name, install_path, instance_index):
            self.emulator_name = emulator_name
            self.install_path = install_path
            self.instance_index = instance_index
            self.width = 1080
            self.height = 1920
            self.connected = 0
            self.closed = 0

        def connect(self):
            self.connected += 1

        def close(self):
            self.closed += 1

    monkeypatch.setattr(webapp, 'EmulatorCapture', _WindowCapture)
    window = webapp._create_emulator_capture('MuMu')
    assert isinstance(window, _WindowCapture)

    monkeypatch.setattr(webapp, 'MuMuIpcController', _FakeController)
    webapp.analysis_config['emulator_control_mode'] = 'mumu_ipc'
    webapp.analysis_config['mumu_install_path'] = 'D:/fake'
    webapp.analysis_config['mumu_instance_index'] = 5
    ipc = webapp._create_emulator_capture('MuMu')
    assert isinstance(ipc, _FakeController)
    assert (ipc.install_path, ipc.instance_index, ipc.connected) == (
        'D:/fake', 5, 1)
    webapp.emulator_capture = ipc
    webapp._release_capture_sources()
    assert webapp.emulator_capture is None
    assert ipc.closed == 1


def test_auto_play_uses_mumu_ipc_tap_without_window_origin(tmp_path, monkeypatch):
    _web_setup(tmp_path, auto_play=True, emulator_control_mode='mumu_ipc')

    class _IpcCapture:
        control_mode = 'mumu_ipc'
        emulator_name = 'MuMu'

        def __init__(self):
            self.taps = []

        def get_capture_origin(self):
            return (0, 0)

        def tap(self, x, y):
            self.taps.append((x, y))

    capture = _IpcCapture()
    monkeypatch.setattr(webapp, 'emulator_capture', capture)
    monkeypatch.setattr(webapp, 'auto_play_expected_fen', None)
    called = []
    sleeps = []
    player = EmulatorAutoPlayer(
        click_delay=0.05,
        clicker=lambda x, y: called.append((x, y)),
        sleeper=sleeps.append)
    monkeypatch.setattr(webapp, 'auto_player', player)
    board = _expand(FEN_START)
    result = {
        'fen': board_to_fen(board),
        'board': board,
        'best_move': 'h2e2',
        'arrow': {
            'from_square': 'h2', 'to_square': 'e2', 'side': 'red',
            'original': {'from': [10, 20], 'to': [30, 40], 'cell': 40},
        },
        'player_side': 'red',
        'confidence': 0.9,
        'occluded_count': 0,
    }

    assert webapp._maybe_auto_play(result, (0, 0)) is True
    assert capture.taps == [(10, 20), (30, 40)]
    assert called == []                 # 不再走窗口图的 pyautogui 路径
    assert sleeps == [0.05]
    assert webapp.auto_play_expected_fen == expected_fen_after_move(
        board, 'h2e2')


def test_mumu_ipc_check_endpoint_success_and_failure(tmp_path, monkeypatch):
    client = _web_setup(tmp_path, emulator_control_mode='mumu_ipc')
    captured = []

    def fake_check(install_path, index, **kwargs):
        captured.append((install_path, index, kwargs))
        return {
            'success': True, 'error': None, 'stage': None,
            'install_path': 'D:/MuMu', 'instance_index': index,
            'ipc_capture_ms': 4.0, 'window_capture_ms': 40.0,
            'capture_reduction_pct': 90.0, 'capture_speedup': 10.0,
            'width': 1080, 'height': 1920, 'touch_api_available': True,
            'baseline_error': None,
        }

    monkeypatch.setattr(webapp, 'check_mumu_ipc', fake_check)
    response = client.post('/api/emulator/mumu_ipc/check', json={
        'mumu_install_path': '', 'mumu_instance_index': 2,
    })
    assert response.status_code == 200
    data = response.get_json()
    assert data['success'] is True
    assert data['capture_reduction_pct'] == 90.0
    assert captured[0][0:2] == ('', 2)

    monkeypatch.setattr(webapp, 'check_mumu_ipc', lambda *args, **kwargs: {
        'success': False, 'error': '当前 MuMu 版本缺少 IPC 接口',
        'stage': 'exports',
    })
    failed = client.post('/api/emulator/mumu_ipc/check', json={})
    assert failed.status_code == 200
    assert failed.get_json()['success'] is False
    assert '缺少 IPC 接口' in failed.get_json()['error']


def test_mumu_ipc_check_endpoint_requires_login_and_stopped(tmp_path):
    webapp.user_manager.users.clear()
    webapp.user_manager.active_sessions.clear()
    webapp.init_app({
        'engine_path': 'x', 'source_type': 'emulator', 'source_value': 'MuMu',
    }, config_file_path=str(tmp_path / 'config.json'))
    webapp.running = False
    client = webapp.app.test_client()
    assert client.post('/api/emulator/mumu_ipc/check', json={}).status_code == 401
    client.post('/login', data={'username': 'admin', 'password': 'admin123'})
    webapp.running = True
    try:
        response = client.post('/api/emulator/mumu_ipc/check', json={})
        assert response.status_code == 409
        assert response.get_json()['success'] is False
    finally:
        webapp.running = False


def test_mumu_ipc_config_enable_requires_preflight_and_saves(
        tmp_path, monkeypatch):
    client = _web_setup(tmp_path)
    calls = []

    def failing_check(path, index, **kwargs):
        calls.append((path, index, kwargs))
        return {'success': False, 'error': '模拟 DLL 缺失'}

    monkeypatch.setattr(webapp, 'check_mumu_ipc', failing_check)
    response = client.post('/api/config', json={
        'emulator_control_mode': 'mumu_ipc',
    })
    assert response.status_code == 400
    assert response.get_json()['success'] is False
    assert webapp.analysis_config['emulator_control_mode'] == 'window'
    assert calls[0][0:2] == ('', 0)

    monkeypatch.setattr(webapp, 'check_mumu_ipc', lambda *args, **kwargs: {
        'success': True, 'error': None,
    })
    response = client.post('/api/config', json={
        'emulator_control_mode': 'mumu_ipc',
        'mumu_install_path': 'D:/MuMu',
        'mumu_instance_index': 1,
    })
    assert response.status_code == 200
    assert webapp.analysis_config['emulator_control_mode'] == 'mumu_ipc'
    assert webapp.analysis_config['mumu_instance_index'] == 1


def test_mumu_ipc_unrelated_config_change_skips_recheck(
        tmp_path, monkeypatch):
    client = _web_setup(tmp_path, emulator_control_mode='mumu_ipc')

    def unexpected_check(*args, **kwargs):
        raise AssertionError('保存无关参数不应重新探测 MuMu')

    monkeypatch.setattr(webapp, 'check_mumu_ipc', unexpected_check)
    response = client.post('/api/config', json={'think_time': 600})
    assert response.status_code == 200
    assert webapp.analysis_config['think_time'] == 600


def test_start_analysis_mumu_ipc_failure_does_not_fall_back(
        tmp_path, monkeypatch):
    client = _web_setup(tmp_path, emulator_control_mode='mumu_ipc')

    class _FailingController:
        def __init__(self, **kwargs):
            pass

        def connect(self):
            raise MuMuIpcError('模拟连接失败', stage='connect')

    monkeypatch.setattr(webapp, 'MuMuIpcController', _FailingController)
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (object(), None))
    monkeypatch.setattr(webapp, 'capture_loop', lambda: None)
    monkeypatch.setattr(webapp, 'analysis_loop', lambda: None)

    response = client.post('/api/start')
    assert response.status_code == 400
    assert 'MuMu IPC 连接失败' in response.get_json()['error']
    assert webapp.running is False
    assert webapp.emulator_capture is None


def test_start_analysis_mumu_ipc_prepares_backend_and_stop_closes(
        tmp_path, monkeypatch):
    client = _web_setup(tmp_path, emulator_control_mode='mumu_ipc')

    class _FakeController:
        control_mode = 'mumu_ipc'
        emulator_name = 'MuMu'

        def __init__(self, **kwargs):
            self.width = 1080
            self.height = 1920
            self.connect_calls = 0
            self.close_calls = 0

        def connect(self):
            self.connect_calls += 1

        def close(self):
            self.close_calls += 1

    monkeypatch.setattr(webapp, 'MuMuIpcController', _FakeController)
    monkeypatch.setattr(webapp, 'get_analyzer', lambda: (object(), None))
    monkeypatch.setattr(webapp, 'capture_loop', lambda: None)
    monkeypatch.setattr(webapp, 'analysis_loop', lambda: None)

    try:
        response = client.post('/api/start')
        assert response.status_code == 200
        controller = webapp.emulator_capture
        assert isinstance(controller, _FakeController)
        assert controller.connect_calls == 1
        assert webapp.running is True

        stop = client.post('/api/stop')
        assert stop.status_code == 200
        assert controller.close_calls == 1
        assert webapp.emulator_capture is None
        assert webapp.running is False
    finally:
        webapp.running = False
        webapp._release_capture_sources()


def test_settings_page_exposes_mumu_ipc_controls_and_tooltip(tmp_path):
    client = _web_setup(tmp_path, emulator_control_mode='mumu_ipc')
    page = client.get('/settings')
    assert page.status_code == 200
    html = page.get_data(as_text=True)

    assert 'id="emulator-control-mode"' in html
    assert 'value="window"' in html
    assert 'value="mumu_ipc"' in html
    assert 'id="mumu-install-path"' in html
    assert 'id="mumu-instance-index"' in html
    assert 'id="mumu-ipc-check-btn"' in html
    assert 'id="mumu-ipc-check-result"' in html
    assert 'bi-exclamation-circle' in html
    assert 'data-bs-toggle="tooltip"' in html
    assert '百分比只代表截图采集阶段' in html
    assert 'function checkMumuIpc()' in html
    assert 'const INITIAL_MUMU_IPC_MODE = true;' in html
