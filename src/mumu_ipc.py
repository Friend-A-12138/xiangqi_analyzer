"""MuMu 模拟器外部渲染器 IPC 控制（可选增强后端）

默认控制方式仍是窗口截图 + pyautogui；只有用户显式选择 MuMu IPC 并通过
前置条件检测后才会使用本模块。该后端：

- 直接读取 MuMu 渲染器的 RGBA 画面，不依赖 ADB 截图；
- 直接向 MuMu 注入触摸事件，不移动宿主机鼠标；
- 不改变稳定帧、识别、引擎和自动下棋的决策逻辑。

本模块对 MuMu 版本和 DLL 导出的接口有依赖。公开接口保持为普通 Python
对象，便于无 MuMu/无 GUI 环境注入替身做单元测试。
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import statistics
import threading
import time
from ctypes import POINTER, byref, c_int, c_ubyte, c_uint
from pathlib import Path
from typing import Callable, Iterable, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)

CONTROL_MODE_WINDOW = 'window'
CONTROL_MODE_MUMU_IPC = 'mumu_ipc'
EMULATOR_CONTROL_MODES = (CONTROL_MODE_WINDOW, CONTROL_MODE_MUMU_IPC)

DLL_NAME = 'external_renderer_ipc.dll'
DEFAULT_TAP_HOLD_SECONDS = 0.03
DEFAULT_IPC_CHECK_SAMPLES = 5
DEFAULT_BASELINE_CHECK_SAMPLES = 3

_DLL_DIRECTORY_HANDLES = []


class MuMuIpcError(RuntimeError):
    """MuMu IPC 调用失败；stage 用于定位失败环节和给用户展示原因。"""

    def __init__(self, message: str, stage: str = 'unknown'):
        super().__init__(message)
        self.stage = stage


def find_mumu_ipc_dll(install_root) -> Optional[Path]:
    """在 MuMu 安装目录中定位 64 位 external_renderer_ipc.dll。"""
    root = Path(install_root)
    if not root.is_dir():
        return None

    direct = (
        root / 'shell' / 'sdk' / DLL_NAME,
    )
    for candidate in direct:
        if candidate.is_file():
            return candidate

    matches = sorted(root.glob(f'nx_device/*/shell/sdk/{DLL_NAME}'))
    return matches[-1] if matches else None


def _find_root_from_path(path) -> Optional[Path]:
    candidate = Path(path)
    if candidate.is_file():
        starts = [candidate.parent, *candidate.parents]
    else:
        starts = [candidate, *candidate.parents]
    # 新版目录结构为 <root>\nx_device\<ver>\shell；优先返回包含 nx_device
    # 的安装根，其次才是直接包含 shell 的目录。
    for start in starts:
        if any(start.glob(f'nx_device/*/shell/sdk/{DLL_NAME}')):
            return start.resolve()
    for start in starts:
        if (start / 'shell' / 'sdk' / DLL_NAME).is_file():
            return start.resolve()
    return None


def _known_install_roots() -> Iterable[Path]:
    for env_name in ('PROGRAMFILES', 'PROGRAMFILES(X86)'):
        base = os.environ.get(env_name)
        if base:
            yield Path(base) / 'Netease' / 'MuMuPlayer'
            yield Path(base) / 'Netease' / 'MuMuPlayer-12.0'


def _registry_install_roots() -> Iterable[Path]:
    """从 Windows 卸载信息中查找 MuMu 安装目录（无进程权限时也有帮助）。"""
    if os.name != 'nt':
        return []
    try:
        import winreg
    except ImportError:
        return []

    result = []
    locations = (
        (winreg.HKEY_LOCAL_MACHINE,
         r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE,
         r'SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_CURRENT_USER,
         r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'),
    )
    for hive, subkey in locations:
        try:
            root = winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    child_name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(root, child_name) as child:
                        display_name = str(
                            winreg.QueryValueEx(child, 'DisplayName')[0])
                        if 'mumu' not in display_name.lower() and '模拟器' not in display_name:
                            continue
                        for value_name in ('InstallLocation', 'UninstallString', 'DisplayIcon'):
                            try:
                                raw_value = str(
                                    winreg.QueryValueEx(child, value_name)[0]).strip()
                            except OSError:
                                continue
                            if not raw_value:
                                continue
                            if raw_value.startswith('"'):
                                end = raw_value.find('"', 1)
                                raw_path = raw_value[1:end] if end > 0 else raw_value.strip('"')
                            else:
                                match = re.search(
                                    r'(.+?\.exe)(?:[\s,].*)?$', raw_value, re.I)
                                raw_path = match.group(1) if match else raw_value
                            if raw_path:
                                result.append(Path(raw_path))
                except OSError:
                    continue
    return result


def _iter_mumu_process_paths() -> Iterable[Path]:
    """枚举当前用户可见的 MuMu 进程可执行文件路径（Windows）。"""
    if os.name != 'nt':
        return []
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ('dwSize', wintypes.DWORD),
            ('cntUsage', wintypes.DWORD),
            ('th32ProcessID', wintypes.DWORD),
            ('th32DefaultHeapID', ctypes.c_void_p),
            ('th32ModuleID', wintypes.DWORD),
            ('cntThreads', wintypes.DWORD),
            ('th32ParentProcessID', wintypes.DWORD),
            ('pcPriClassBase', wintypes.LONG),
            ('dwFlags', wintypes.DWORD),
            ('szExeFile', wintypes.WCHAR * 260),
        ]

    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [
            wintypes.HANDLE, POINTER(PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [
            wintypes.HANDLE, POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
    except Exception as exc:
        logger.debug(f"加载 Windows 进程枚举接口失败: {exc}")
        return []

    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    invalid_handle = ctypes.c_void_p(-1).value
    if not snapshot or snapshot == invalid_handle:
        return []

    result = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        more = kernel32.Process32FirstW(snapshot, byref(entry))
        while more:
            exe_name = entry.szExeFile.lower()
            if 'mumu' in exe_name and exe_name.endswith('.exe'):
                process = kernel32.OpenProcess(
                    0x1000, False, entry.th32ProcessID)  # QUERY_LIMITED_INFORMATION
                if process:
                    try:
                        buffer = ctypes.create_unicode_buffer(32768)
                        size = wintypes.DWORD(len(buffer))
                        if kernel32.QueryFullProcessImageNameW(
                                process, 0, buffer, byref(size)):
                            path = buffer.value
                            if path:
                                result.append(Path(path))
                    finally:
                        kernel32.CloseHandle(process)
            more = kernel32.Process32NextW(snapshot, byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return result


def resolve_mumu_install_root(explicit_path: str = '') -> Path:
    """解析 MuMu 安装根目录；留空时从正在运行的 MuMu 进程自动探测。"""
    raw = str(explicit_path or '').strip()
    if raw:
        supplied = Path(raw).expanduser()
        if not supplied.exists():
            raise MuMuIpcError(
                f"MuMu 安装路径不存在: {raw}", stage='discovery')
        root = _find_root_from_path(supplied)
        if root is None:
            raise MuMuIpcError(
                '在指定路径中未找到 external_renderer_ipc.dll；'
                '请填写包含 shell 或 nx_device 的 MuMu 安装目录',
                stage='discovery')
        return root

    for exe_path in _iter_mumu_process_paths():
        root = _find_root_from_path(exe_path)
        if root is not None:
            return root
    for registered_path in _registry_install_roots():
        root = _find_root_from_path(registered_path)
        if root is not None:
            return root
    for candidate in _known_install_roots():
        root = _find_root_from_path(candidate)
        if root is not None:
            return root
    raise MuMuIpcError(
        '未找到正在运行的 MuMu 模拟器或可用的 IPC 组件；'
        '请先启动 MuMu，或填写 MuMu 安装目录后重试',
        stage='discovery')


def _add_dll_directories(dll_path: Path, root: Path) -> None:
    if not hasattr(os, 'add_dll_directory'):
        return
    for directory in (dll_path.parent, root / 'shell', root):
        if directory.is_dir():
            try:
                _DLL_DIRECTORY_HANDLES.append(
                    os.add_dll_directory(str(directory)))
            except OSError:
                pass


def _bind_library(dll_path: Path, root: Path):
    _add_dll_directories(dll_path, root)
    try:
        lib = ctypes.CDLL(str(dll_path))
    except OSError as exc:
        raise MuMuIpcError(
            f'无法加载 MuMu IPC 动态库: {exc}；'
            '请确认 MuMu 安装完整、使用 64 位 Python 且版本兼容',
            stage='load') from exc

    signatures = {
        'nemu_connect': ([ctypes.c_wchar_p, c_int], c_int),
        'nemu_disconnect': ([c_int], None),
        'nemu_get_display_id': ([c_int, ctypes.c_char_p, c_int], c_int),
        'nemu_capture_display': (
            [c_int, c_uint, c_int, POINTER(c_int), POINTER(c_int),
             POINTER(c_ubyte)], c_int),
        'nemu_input_event_finger_touch_down': (
            [c_int, c_int, c_int, c_int, c_int], c_int),
        'nemu_input_event_finger_touch_up': (
            [c_int, c_int, c_int], c_int),
    }
    missing = [name for name in signatures if not hasattr(lib, name)]
    if missing:
        raise MuMuIpcError(
            '当前 MuMu 版本的 IPC 接口不完整，缺少: '
            + ', '.join(missing), stage='exports')
    for name, (argtypes, restype) in signatures.items():
        function = getattr(lib, name)
        function.argtypes = argtypes
        function.restype = restype
    return lib


class MuMuIpcController:
    """MuMu IPC 采集/触控对象的统一接口。

    接口与现有 EmulatorCapture 的 capture()/get_capture_origin() 兼容，
    额外提供 tap() 供自动下棋使用。一个控制器内部用锁串行化所有原生调用。
    """

    control_mode = CONTROL_MODE_MUMU_IPC

    def __init__(self, emulator_name: str = 'MuMu', install_path: str = '',
                 instance_index: int = 0, tap_hold: float = DEFAULT_TAP_HOLD_SECONDS,
                 sleeper: Optional[Callable[[float], None]] = None):
        self.emulator_name = emulator_name
        self.install_path = str(install_path or '')
        self.instance_index = int(instance_index)
        self.tap_hold = max(0.0, float(tap_hold))
        self._sleep = sleeper or time.sleep
        self._lock = threading.RLock()
        self._lib = None
        self._handle = 0
        self._display_id = -1
        self._install_root: Optional[Path] = None
        self._dll_path: Optional[Path] = None
        self._width = 0
        self._height = 0
        self._buffer = None
        self.touch_api_available = False

    @property
    def connected(self) -> bool:
        return bool(self._handle)

    @property
    def width(self) -> int:
        return self._width

    @property
    def height(self) -> int:
        return self._height

    def _query_size_locked(self):
        width = c_int(0)
        height = c_int(0)
        rc = self._lib.nemu_capture_display(
            self._handle, self._display_id, 0, byref(width), byref(height), None)
        if rc != 0:
            raise MuMuIpcError(
                f'MuMu IPC 获取画面分辨率失败（返回 {rc}）', stage='size')
        if width.value <= 0 or height.value <= 0:
            raise MuMuIpcError(
                f'MuMu IPC 返回了无效分辨率: {width.value}x{height.value}',
                stage='size')
        return int(width.value), int(height.value)

    def _ensure_size_locked(self):
        width, height = self._query_size_locked()
        if (width != self._width or height != self._height
                or self._buffer is None):
            size = width * height * 4
            if size <= 0:
                raise MuMuIpcError('MuMu IPC 画面缓冲区大小无效', stage='size')
            self._buffer = (c_ubyte * size)()
            self._width, self._height = width, height
        return width, height

    def connect(self):
        with self._lock:
            self._connect_locked()

    def _connect_locked(self):
        if self._handle:
            return
        root = resolve_mumu_install_root(self.install_path)
        dll_path = find_mumu_ipc_dll(root)
        if dll_path is None:
            raise MuMuIpcError(
                f'MuMu 安装目录缺少 {DLL_NAME}: {root}', stage='discovery')
        lib = _bind_library(dll_path, root)
        handle = lib.nemu_connect(str(root), self.instance_index)
        if not handle:
            raise MuMuIpcError(
                f'无法连接到 MuMu 实例 {self.instance_index}；'
                '请确认模拟器已启动且实例编号正确',
                stage='connect')
        try:
            display_id = lib.nemu_get_display_id(handle, b'default', 0)
            if display_id < 0:
                raise MuMuIpcError(
                    f'MuMu IPC 获取显示 ID 失败（返回 {display_id}）',
                    stage='display')
            self._lib = lib
            self._handle = int(handle)
            self._display_id = int(display_id)
            self._install_root = root
            self._dll_path = dll_path
            self._width = self._height = 0
            self._buffer = None
            self._ensure_size_locked()
            self.touch_api_available = True
        except Exception:
            try:
                lib.nemu_disconnect(handle)
            except Exception:
                pass
            self._lib = None
            self._handle = 0
            self._display_id = -1
            self._buffer = None
            raise

    def capture(self) -> np.ndarray:
        with self._lock:
            if not self._handle:
                self._connect_locked()
            for _ in range(2):
                width, height = self._ensure_size_locked()
                out_width = c_int(width)
                out_height = c_int(height)
                size = width * height * 4
                rc = self._lib.nemu_capture_display(
                    self._handle, self._display_id, size,
                    byref(out_width), byref(out_height), self._buffer)
                if rc != 0:
                    raise MuMuIpcError(
                        f'MuMu IPC 截图失败（返回 {rc}）', stage='capture')
                if out_width.value != width or out_height.value != height:
                    # 画面在截取期间旋转或改了分辨率：释放并重取一次。
                    self._buffer = None
                    self._width = self._height = 0
                    continue
                raw = np.frombuffer(self._buffer, dtype=np.uint8).reshape(
                    height, width, 4)
                # 该接口返回 RGBA 且上下颠倒；flipud 后转 BGR 供 OpenCV 使用。
                return cv2.cvtColor(np.flipud(raw), cv2.COLOR_RGBA2BGR)
            raise MuMuIpcError('MuMu IPC 画面尺寸持续变化，截图失败', stage='capture')

    def tap(self, x, y) -> None:
        """向当前显示注入一次单指触摸（按下、短暂停留、抬起）。"""
        with self._lock:
            if not self._handle:
                self._connect_locked()
            try:
                xi, yi = int(round(float(x))), int(round(float(y)))
            except (TypeError, ValueError) as exc:
                raise MuMuIpcError(f'MuMu IPC 点击坐标无效: {x}, {y}',
                                   stage='tap') from exc
            width, height = self._ensure_size_locked()
            if not (0 <= xi < width and 0 <= yi < height):
                raise MuMuIpcError(
                    f'MuMu IPC 点击坐标超出屏幕范围: ({xi}, {yi})，'
                    f'当前画面 {width}x{height}', stage='tap')

            rc = self._lib.nemu_input_event_finger_touch_down(
                self._handle, self._display_id, 1, xi, yi)
            if rc != 0:
                raise MuMuIpcError(
                    f'MuMu IPC 触控按下失败（返回 {rc}）', stage='tap')
            up_rc = None
            try:
                if self.tap_hold:
                    self._sleep(self.tap_hold)
            finally:
                try:
                    up_rc = self._lib.nemu_input_event_finger_touch_up(
                        self._handle, self._display_id, 1)
                except Exception:
                    up_rc = -1
            if up_rc != 0:
                raise MuMuIpcError(
                    f'MuMu IPC 触控抬起失败（返回 {up_rc}）', stage='tap')

    def get_capture_origin(self):
        """IPC 帧坐标就是设备屏幕坐标，无需窗口原点；返回 (0, 0)。"""
        return (0, 0) if self._handle else None

    def close(self) -> None:
        with self._lock:
            handle = self._handle
            lib = self._lib
            self._handle = 0
            self._lib = None
            self._display_id = -1
            self._buffer = None
            self._width = self._height = 0
            self.touch_api_available = False
            if handle and lib is not None:
                try:
                    lib.nemu_disconnect(handle)
                except Exception as exc:
                    logger.debug(f"断开 MuMu IPC 失败: {exc}")

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def _timed_capture(capture_fn, samples: int):
    """测量多次完整 capture 调用的中位耗时（毫秒）；首次调用做预热。"""
    capture_fn()
    timings = []
    for _ in range(max(1, int(samples))):
        started = time.perf_counter()
        frame = capture_fn()
        timings.append((time.perf_counter() - started) * 1000.0)
        if frame is None:
            raise RuntimeError('截图返回空帧')
    return statistics.median(timings)


def benchmark_capture_reduction(ipc_ms: Optional[float],
                                window_ms: Optional[float]) -> dict:
    """汇总采集阶段相对窗口截图的耗时变化。

    百分比只描述截图采集阶段，不代表引擎搜索、稳定帧等待或整局速度。
    """
    result = {
        'capture_reduction_pct': None,
        'capture_speedup': None,
    }
    if not ipc_ms or not window_ms or ipc_ms <= 0 or window_ms <= 0:
        return result
    result['capture_reduction_pct'] = round(
        (window_ms - ipc_ms) / window_ms * 100.0, 1)
    result['capture_speedup'] = round(window_ms / ipc_ms, 1)
    return result


def check_mumu_ipc(install_path: str = '', instance_index: int = 0,
                   baseline_capture: Optional[Callable[[], object]] = None,
                   ipc_samples: int = DEFAULT_IPC_CHECK_SAMPLES,
                   baseline_samples: int = DEFAULT_BASELINE_CHECK_SAMPLES) -> dict:
    """检测 MuMu IPC 前置条件并给出采集阶段的实测对比。"""
    result = {
        'success': False,
        'error': None,
        'stage': None,
        'install_path': '',
        'instance_index': int(instance_index),
        'ipc_capture_ms': None,
        'window_capture_ms': None,
        'capture_reduction_pct': None,
        'capture_speedup': None,
        'width': None,
        'height': None,
        'touch_api_available': False,
        'baseline_error': None,
    }
    controller = MuMuIpcController(
        emulator_name='MuMu', install_path=install_path,
        instance_index=instance_index)
    try:
        controller.connect()
        result['install_path'] = str(controller._install_root)
        result['width'] = controller.width
        result['height'] = controller.height
        result['touch_api_available'] = controller.touch_api_available
        result['ipc_capture_ms'] = round(
            _timed_capture(controller.capture, ipc_samples), 2)
    except MuMuIpcError as exc:
        result['error'] = str(exc)
        result['stage'] = exc.stage
        if controller._install_root is not None:
            result['install_path'] = str(controller._install_root)
        return result
    except Exception as exc:
        result['error'] = f'MuMu IPC 检测异常: {exc}'
        result['stage'] = 'unexpected'
        return result
    finally:
        controller.close()

    if baseline_capture is not None:
        try:
            window_ms = _timed_capture(baseline_capture, baseline_samples)
            result['window_capture_ms'] = round(window_ms, 2)
        except Exception as exc:
            result['baseline_error'] = str(exc)

    result.update(benchmark_capture_reduction(
        result['ipc_capture_ms'], result['window_capture_ms']))
    result['success'] = True
    return result
