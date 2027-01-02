"""
配置管理模块
统一管理 config/config.json、命令行参数和 Web 界面的配置项
"""

import copy
import ctypes
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 项目根目录（src 的上一级）
project_root = Path(__file__).parent.parent


def physical_cpu_count() -> int:
    """返回 CPU 物理核数

    Windows 下通过 GetLogicalProcessorInformationEx 统计物理核，
    其他平台或调用失败时退回逻辑核数。

    Returns:
        int: 物理核数，至少为 1
    """
    if os.name == 'nt':
        try:
            kernel32 = ctypes.windll.kernel32
            length = ctypes.c_uint32(0)

            # RelationProcessorCore = 0
            if kernel32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(length)) == 0 \
                    and length.value > 0:
                buffer = ctypes.create_string_buffer(length.value)
                if kernel32.GetLogicalProcessorInformationEx(
                        0, buffer, ctypes.byref(length)) != 0:
                    count = 0
                    offset = 0
                    while offset + 8 <= length.value:
                        relationship = ctypes.c_uint.from_buffer(buffer, offset).value
                        size = ctypes.c_uint.from_buffer(buffer, offset + 4).value
                        if size <= 0:
                            break
                        if relationship == 0:
                            count += 1
                        offset += size

                    if count > 0:
                        return count
        except Exception as e:
            logger.debug(f"获取物理核数失败，改用逻辑核数: {e}")

    return max(1, os.cpu_count() or 1)


# UCI 选项默认值：线程数取物理核数，哈希表 512MB
DEFAULT_UCI_OPTIONS = {
    'Threads': physical_cpu_count(),
    'Hash': 512,
}

# UCI 选项取值范围（与 Pikafish 的 UCI 声明一致）
UCI_OPTION_LIMITS = {
    'Threads': (1, 1024),
    'Hash': (1, 33554432),
}

# 默认配置
DEFAULT_CONFIG = {
    'engine_path': '',
    'pose_model_path': 'onnx/pose/4_v6-0301.onnx',
    'classifier_model_path': 'onnx/layout_recognition/nano_v3-0319.onnx',
    'source_type': 'file',
    'source_value': '',
    # 按输入源分别记住设置页最后保存的值；切换输入源时自动填入对应项。
    # 第一次使用某输入源且没有历史值时使用这里的默认值。
    'source_values': {
        'file': '',
        'stream': 'rtmp://127.0.0.1:1935/live/xiangqi',
        'emulator': 'MuMu',
        'screen': '',
    },
    'player_side': 'red',
    # 仅演示用途：检测器不可用时是否允许用模拟棋盘生成推荐（默认 False）
    'allow_mock_detector': False,
    # 仅模拟器输入：引擎分析完成后自动点击走法起点/终点（默认关闭）
    'auto_play': False,
    # 规则变招：仅单方长将时自动改走不继续将军的候选（默认关闭）
    'variation_enabled': False,
    'variation_threshold': 4,
    # 规则变招的原最佳评分差上限（centipawn；100 = 1.00 分）
    'variation_max_score_loss': 100,
    # 仅模拟器输入的控制方式：window=窗口截图+pyautogui（默认、通用）；
    # mumu_ipc=MuMu 外部渲染器增强（仅 MuMu，需先检测通过）
    'emulator_control_mode': 'window',
    # MuMu 安装根目录（留空自动探测正在运行的 MuMu）；实例编号默认主实例 0
    'mumu_install_path': '',
    'mumu_instance_index': 0,
    'think_time': 2000,
    # 等待对手走子时用预测着法提前搜索；默认关闭，先在真实对局评估收益/CPU。
    'ponder_enabled': False,
    'ponder_max_seconds': 10,
    'analysis_interval': 3,
    'stability_policy': 'legacy',
    'emulator_stable_frame_count': 2,
    'stream_analysis_interval': 0.1,
    'stream_consensus_window_sec': 0.5,
    'stream_consensus_min_samples': 5,
    'stream_consensus_min_cell_obs': 2,
    'stream_consensus_max_occluded_cells': 10,
    'stream_consensus_confirmations': 2,
    'stream_consensus_min_support': 0.9,
    'frame_diff_threshold': 3.0,
    # 按输入源场景化的帧差阈值（模拟器静止画面 vs 实拍/视频抖动画面）
    # 键为 source_type；未配置的场景回退到上面的 frame_diff_threshold
    'frame_diff_thresholds': {
        'file': 3.0,
        'emulator': 5.0,
        'screen': 8.0,
        'stream': 12.0,
    },
    'onnx_providers': ['CUDAExecutionProvider', 'CPUExecutionProvider'],
    # 稳定帧闸门：FEN 连续 N 帧一致才提交引擎；低置信度/遮挡帧直接拒识
    'stable_frame_count': 3,
    'min_confidence': 0.5,
    'max_users': 5,
    'uci_options': DEFAULT_UCI_OPTIONS,
    # Pikafish 2027 新版的重复局面/长将长捉规则模式；旧引擎会忽略该选项。
    # 默认沿用 Pikafish 的 AsianRule；不能假定 ChineseRule 等于 JJ。
    'repetition_rule': 'AsianRule',
    'enable_tunnel': False,
    'tunnel_type': 'ngrok',
    'tunnel_config': {
        'auth_token': '',
        'region': 'ap'
    }
}

# 支持的信号源类型与内网穿透类型
SOURCE_TYPES = ('file', 'stream', 'emulator', 'screen')
TUNNEL_TYPES = ('ngrok', 'frp')

# 模拟器控制方式：窗口鼠标为默认通用方式，MuMu IPC 为可选增强方式
EMULATOR_CONTROL_MODES = ('window', 'mumu_ipc')
MUMU_INSTANCE_RANGE = (0, 99)

# 我方执子：red 红方走子 / black 黑方走子 / auto 自动判断
PLAYER_SIDES = ('red', 'black', 'auto')

# 参数取值范围（与 Web 设置页滑块保持一致）
THINK_TIME_RANGE = (500, 10000)
PONDER_MAX_SECONDS_RANGE = (2, 60)
ANALYSIS_INTERVAL_RANGE = (1, 60)
STABILITY_POLICIES = ('legacy', 'scene')
STREAM_ANALYSIS_INTERVAL_RANGE = (0.05, 1.0)
STREAM_CONSENSUS_WINDOW_RANGE = (0.1, 2.0)
REPETITION_RULE_OPTIONS = (
    'AsianRule', 'ChineseRule', 'SkyRule', 'ComputerRule',
    'YitianRule', 'AllowChase', 'NoJudgement',
)
STREAM_CONSENSUS_MIN_SAMPLES_RANGE = (2, 30)
STREAM_CONSENSUS_MIN_CELL_OBS_RANGE = (1, 30)
STREAM_CONSENSUS_MAX_OCCLUDED_RANGE = (0, 90)
STREAM_CONSENSUS_CONFIRMATION_RANGE = (1, 10)
STREAM_CONSENSUS_SUPPORT_RANGE = (0.0, 1.0)
MAX_USERS_RANGE = (1, 20)

# 画面变化阈值（灰度均方差），0 表示不做跳过
FRAME_DIFF_RANGE = (0.0, 10000.0)

# 稳定帧闸门参数范围
STABLE_FRAME_RANGE = (1, 30)
MIN_CONFIDENCE_RANGE = (0.0, 1.0)

# 单方长将判定：同一局面出现次数（含首次，至少 4 次 = 3 个完整循环）
VARIATION_THRESHOLD_RANGE = (4, 10)
VARIATION_MAX_SCORE_LOSS_RANGE = (0, 500)


def config_path() -> Path:
    """返回默认配置文件路径"""
    return project_root / 'config' / 'config.json'


def default_config() -> Dict[str, Any]:
    """返回默认配置的深拷贝"""
    return copy.deepcopy(DEFAULT_CONFIG)


def _merge(base: Dict[str, Any], loaded: Dict[str, Any]) -> Dict[str, Any]:
    """把已加载的配置合并到基础配置中，未知键会被忽略

    Args:
        base: 基础配置（会被就地修改）
        loaded: 从文件或命令行得到的配置

    Returns:
        Dict: 合并后的配置
    """
    for key, value in loaded.items():
        if key not in base:
            logger.warning(f"忽略未知配置项: {key}")
            continue

        if isinstance(base[key], dict) and isinstance(value, dict):
            _merge(base[key], value)
        else:
            base[key] = value

    return base


def _migrate_legacy_frame_diff_threshold(loaded: Dict[str, Any]) -> Dict[str, Any]:
    """把只有旧单值 frame_diff_threshold 的配置迁移到当前输入源的场景阈值

    旧配置没有 frame_diff_thresholds 时，旧单值原本作用于所有输入源；迁移时
    只写入当前 source_type 的场景，其他场景保留默认值。已经带有
    frame_diff_thresholds 的新配置不做迁移。
    """
    if not isinstance(loaded, dict):
        return loaded
    if 'frame_diff_threshold' not in loaded or 'frame_diff_thresholds' in loaded:
        return loaded

    migrated = dict(loaded)
    source_type = migrated.get('source_type', 'file')
    if source_type not in SOURCE_TYPES:
        source_type = 'file'
    thresholds = dict(DEFAULT_CONFIG['frame_diff_thresholds'])
    thresholds[source_type] = migrated['frame_diff_threshold']
    migrated['frame_diff_thresholds'] = thresholds
    return migrated


def load_config(config_file: Optional[str] = None) -> Dict[str, Any]:
    """加载配置文件，缺失的配置项使用默认值

    Args:
        config_file: 配置文件路径，默认使用 config/config.json

    Returns:
        Dict: 完整配置
    """
    config = default_config()
    path = Path(config_file) if config_file else config_path()

    if not path.exists():
        logger.warning(f"配置文件不存在，使用默认配置: {path}")
        return config

    try:
        with open(path, 'r', encoding='utf-8') as f:
            loaded = json.load(f)

        if not isinstance(loaded, dict):
            logger.error(f"配置文件格式错误（应为JSON对象）: {path}")
            return config

        loaded = _migrate_legacy_frame_diff_threshold(loaded)
        _merge(config, loaded)
        logger.info(f"配置文件已加载: {path}")

    except Exception as e:
        logger.error(f"加载配置文件失败: {e}")

    return normalize_config(config)


def save_config(config: Dict[str, Any], config_file: Optional[str] = None) -> bool:
    """保存配置到文件

    Args:
        config: 配置字典
        config_file: 配置文件路径，默认使用 config/config.json

    Returns:
        bool: 是否保存成功
    """
    path = Path(config_file) if config_file else config_path()

    try:
        path.parent.mkdir(parents=True, exist_ok=True)

        with open(path, 'w', encoding='utf-8') as f:
            json.dump(normalize_config(config), f, indent=2, ensure_ascii=False)

        logger.info(f"配置文件已保存: {path}")
        return True

    except Exception as e:
        logger.error(f"保存配置文件失败: {e}")
        return False


def normalize_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """校验并规范化配置，非法值回退到默认值或取值范围

    Args:
        config: 原始配置

    Returns:
        Dict: 规范化后的配置（新字典）
    """
    result = default_config()
    _merge(result, config if isinstance(config, dict) else {})

    # 路径统一为字符串
    for key in ('engine_path', 'pose_model_path', 'classifier_model_path',
                'source_value', 'mumu_install_path'):
        value = result.get(key)
        result[key] = '' if value is None else str(value).strip()

    # 信号源与穿透类型
    if result['source_type'] not in SOURCE_TYPES:
        logger.warning(f"不支持的信号源类型: {result['source_type']}，回退为 file")
        result['source_type'] = 'file'

    # source_values 按输入源记住设置页的历史值；source_value 是当前生效值。
    # 旧配置没有 source_values 时，把非空 source_value 迁移到当前输入源；
    # 其他输入源保留默认值（如模拟器 MuMu、流地址默认值）。
    result['source_values'] = _normalize_source_values(result.get('source_values'))
    current_source = result['source_type']
    if result['source_value']:
        result['source_values'][current_source] = result['source_value']
    else:
        result['source_value'] = result['source_values'][current_source]

    if result['tunnel_type'] not in TUNNEL_TYPES:
        logger.warning(f"不支持的内网穿透类型: {result['tunnel_type']}，回退为 ngrok")
        result['tunnel_type'] = 'ngrok'

    # 模拟器控制方式；未知值或大小写不匹配时回退到默认窗口方式
    if result.get('emulator_control_mode') not in EMULATOR_CONTROL_MODES:
        logger.warning(
            f"不支持的模拟器控制方式: {result.get('emulator_control_mode')}，"
            "回退为 window")
        result['emulator_control_mode'] = 'window'
    result['mumu_instance_index'] = _clamp_int(
        result.get('mumu_instance_index'), MUMU_INSTANCE_RANGE, 0)

    # 我方执子
    if result['player_side'] not in PLAYER_SIDES:
        logger.warning(f"不支持的我方执子: {result['player_side']}，回退为 red")
        result['player_side'] = 'red'

    # 数值参数
    result['think_time'] = _clamp_int(
        result['think_time'], THINK_TIME_RANGE, DEFAULT_CONFIG['think_time'])
    result['ponder_max_seconds'] = _clamp_int(
        result.get('ponder_max_seconds'), PONDER_MAX_SECONDS_RANGE,
        DEFAULT_CONFIG['ponder_max_seconds'])
    result['analysis_interval'] = _clamp_int(
        result['analysis_interval'], ANALYSIS_INTERVAL_RANGE,
        DEFAULT_CONFIG['analysis_interval'])
    if result.get('stability_policy') not in STABILITY_POLICIES:
        logger.warning(
            f"不支持的稳定确认策略: {result.get('stability_policy')}，回退为 legacy")
        result['stability_policy'] = 'legacy'
    result['emulator_stable_frame_count'] = _clamp_int(
        result.get('emulator_stable_frame_count'),
        STABLE_FRAME_RANGE, DEFAULT_CONFIG['emulator_stable_frame_count'])
    result['stream_analysis_interval'] = _clamp_float(
        result.get('stream_analysis_interval'),
        STREAM_ANALYSIS_INTERVAL_RANGE,
        DEFAULT_CONFIG['stream_analysis_interval'])
    result['stream_consensus_window_sec'] = _clamp_float(
        result.get('stream_consensus_window_sec'),
        STREAM_CONSENSUS_WINDOW_RANGE,
        DEFAULT_CONFIG['stream_consensus_window_sec'])
    result['stream_consensus_min_samples'] = _clamp_int(
        result.get('stream_consensus_min_samples'),
        STREAM_CONSENSUS_MIN_SAMPLES_RANGE,
        DEFAULT_CONFIG['stream_consensus_min_samples'])
    result['stream_consensus_min_cell_obs'] = _clamp_int(
        result.get('stream_consensus_min_cell_obs'),
        STREAM_CONSENSUS_MIN_CELL_OBS_RANGE,
        DEFAULT_CONFIG['stream_consensus_min_cell_obs'])
    result['stream_consensus_max_occluded_cells'] = _clamp_int(
        result.get('stream_consensus_max_occluded_cells'),
        STREAM_CONSENSUS_MAX_OCCLUDED_RANGE,
        DEFAULT_CONFIG['stream_consensus_max_occluded_cells'])
    result['stream_consensus_confirmations'] = _clamp_int(
        result.get('stream_consensus_confirmations'),
        STREAM_CONSENSUS_CONFIRMATION_RANGE,
        DEFAULT_CONFIG['stream_consensus_confirmations'])
    result['stream_consensus_min_support'] = _clamp_float(
        result.get('stream_consensus_min_support'),
        STREAM_CONSENSUS_SUPPORT_RANGE,
        DEFAULT_CONFIG['stream_consensus_min_support'])
    result['max_users'] = _clamp_int(
        result['max_users'], MAX_USERS_RANGE, DEFAULT_CONFIG['max_users'])
    result['frame_diff_threshold'] = _clamp_float(
        result['frame_diff_threshold'], FRAME_DIFF_RANGE,
        DEFAULT_CONFIG['frame_diff_threshold'])
    result['frame_diff_thresholds'] = _normalize_frame_diff_thresholds(
        result.get('frame_diff_thresholds'))

    # 稳定帧闸门
    result['stable_frame_count'] = _clamp_int(
        result.get('stable_frame_count'), STABLE_FRAME_RANGE,
        DEFAULT_CONFIG['stable_frame_count'])
    result['min_confidence'] = _clamp_float(
        result.get('min_confidence'), MIN_CONFIDENCE_RANGE,
        DEFAULT_CONFIG['min_confidence'])
    result['variation_threshold'] = _clamp_int(
        result.get('variation_threshold'),
        VARIATION_THRESHOLD_RANGE, DEFAULT_CONFIG['variation_threshold'])
    result['variation_max_score_loss'] = _clamp_int(
        result.get('variation_max_score_loss'),
        VARIATION_MAX_SCORE_LOSS_RANGE,
        DEFAULT_CONFIG['variation_max_score_loss'])

    # 引擎 UCI 选项（Threads/Hash），未知选项忽略
    result['uci_options'] = _normalize_uci_options(result.get('uci_options'))
    rule_mode = result.get('repetition_rule', DEFAULT_CONFIG['repetition_rule'])
    if rule_mode not in REPETITION_RULE_OPTIONS:
        rule_mode = DEFAULT_CONFIG['repetition_rule']
    result['repetition_rule'] = rule_mode

    # ONNX Runtime provider（默认 CUDA -> CPU，运行时按可用性回退）
    result['onnx_providers'] = _normalize_providers(result.get('onnx_providers'))

    # 布尔参数（兼容 "true"/1 这类来自JSON或表单的值）
    result['enable_tunnel'] = _to_bool(result['enable_tunnel'])
    result['allow_mock_detector'] = _to_bool(result.get('allow_mock_detector', False))
    result['auto_play'] = _to_bool(result.get('auto_play', False))
    result['variation_enabled'] = _to_bool(
        result.get('variation_enabled', False))
    result['ponder_enabled'] = _to_bool(
        result.get('ponder_enabled', False))

    return result


def _normalize_source_values(value: Any) -> Dict[str, str]:
    """校验按输入源分别保存的信号源值

    Args:
        value: 形如 {"stream": "rtmp://...", "emulator": "MuMu"} 的字典

    Returns:
        Dict[str, str]: 覆盖全部 source_type 的信号源值；非法输入回退默认
    """
    defaults = dict(DEFAULT_CONFIG['source_values'])

    if value is None:
        return defaults

    if not isinstance(value, dict):
        logger.warning(f"source_values 应为对象，已回退默认值: {value}")
        return defaults

    result = dict(defaults)
    for source, raw in value.items():
        if source not in SOURCE_TYPES:
            logger.warning(f"忽略未知的信号源值场景: {source}")
            continue
        result[source] = '' if raw is None else str(raw).strip()

    return result


def _normalize_uci_options(value: Any) -> Dict[str, int]:
    """校验引擎 UCI 选项，缺失项用默认值补齐

    Args:
        value: 形如 {"Threads": 8, "Hash": 512} 的字典

    Returns:
        Dict[str, int]: 只包含 Threads/Hash 的合法取值
    """
    options = dict(DEFAULT_UCI_OPTIONS)

    if value is None:
        return options

    if not isinstance(value, dict):
        logger.warning(f"uci_options 应为对象，已回退默认值: {value}")
        return options

    for key, raw in value.items():
        if key not in UCI_OPTION_LIMITS:
            logger.warning(f"忽略未知的引擎选项: {key}")
            continue

        low, high = UCI_OPTION_LIMITS[key]
        options[key] = _clamp_int(raw, (low, high), options[key])

    return options


def _normalize_frame_diff_thresholds(value: Any) -> Dict[str, float]:
    """校验按输入源场景化的帧差阈值

    Args:
        value: 形如 {"emulator": 5.0, "stream": 12.0} 的字典

    Returns:
        Dict[str, float]: 覆盖全部 source_type 的阈值；非法输入回退默认
    """
    defaults = dict(DEFAULT_CONFIG['frame_diff_thresholds'])

    if value is None:
        return defaults

    if not isinstance(value, dict):
        logger.warning(f"frame_diff_thresholds 应为对象，已回退默认值: {value}")
        return defaults

    result = dict(defaults)
    for source, raw in value.items():
        if source not in SOURCE_TYPES:
            logger.warning(f"忽略未知的帧差阈值场景: {source}")
            continue
        result[source] = _clamp_float(raw, FRAME_DIFF_RANGE, defaults.get(source, 3.0))

    return result


def frame_diff_threshold_for(config: Dict[str, Any]) -> float:
    """返回当前输入源对应的帧差阈值（场景化）

    优先取 frame_diff_thresholds[source_type]，缺失时回退到旧的
    frame_diff_threshold，再回退到 3.0。
    """
    source_type = config.get('source_type', 'file')
    thresholds = config.get('frame_diff_thresholds')
    if isinstance(thresholds, dict) and source_type in thresholds:
        try:
            return float(thresholds[source_type])
        except (TypeError, ValueError):
            pass

    try:
        return float(config.get('frame_diff_threshold', 3.0))
    except (TypeError, ValueError):
        return 3.0


def analysis_interval_for_config(config: Dict[str, Any]) -> float:
    """返回当前输入源实际使用的分析节拍（秒）。

    分场景稳定性模式只把 RTMP/stream 改为短间隔；模拟器、屏幕和兼容
    模式仍使用旧的 analysis_interval。配置通常已由 normalize_config 处理，
    对测试/旧配置仍做安全回退。
    """
    source_type = str(config.get('source_type', 'file') or 'file')
    if (str(config.get('stability_policy', 'legacy')) == 'scene'
            and source_type == 'stream'):
        try:
            value = float(config.get('stream_analysis_interval', 0.1))
        except (TypeError, ValueError):
            value = 0.1
        return max(0.05, min(1.0, value))
    try:
        return float(config.get('analysis_interval', 3))
    except (TypeError, ValueError):
        return 3.0


def _normalize_providers(value: Any) -> List[str]:
    """校验 ONNX Runtime provider 列表

    Args:
        value: 字符串或字符串列表

    Returns:
        List[str]: 去重后的 provider 名称，空值回退默认
    """
    defaults = list(DEFAULT_CONFIG['onnx_providers'])

    if isinstance(value, str):
        value = [value]

    if not isinstance(value, (list, tuple)):
        logger.warning(f"onnx_providers 应为数组，已回退默认值: {value}")
        return defaults

    providers = []
    for item in value:
        name = str(item).strip()
        if name and name not in providers:
            providers.append(name)

    return providers or defaults


def _clamp_int(value: Any, value_range: tuple, default: int) -> int:
    """把值转换为整数并限制在范围内"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default

    low, high = value_range
    return max(low, min(high, number))


def _clamp_float(value: Any, value_range: tuple, default: float) -> float:
    """把值转换为浮点数并限制在范围内"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default

    low, high = value_range
    return max(low, min(high, number))


def _to_bool(value: Any) -> bool:
    """把各种形式的值转换为布尔值"""
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


def merge_cli_args(config: Dict[str, Any], args) -> Dict[str, Any]:
    """把命令行参数合并进配置，未指定的参数保持原值

    Args:
        config: 配置文件得到的配置
        args: argparse 解析结果

    Returns:
        Dict: 合并后的配置（新字典）
    """
    result = normalize_config(config)

    if getattr(args, 'engine_path', None):
        result['engine_path'] = args.engine_path

    source_type_changed = False
    if getattr(args, 'source_type', None):
        result['source_type'] = args.source_type
        source_type_changed = True

    if getattr(args, 'source_value', None):
        result['source_value'] = args.source_value
    elif source_type_changed:
        # 命令行只切换输入源类型时，使用该输入源记住的值（无则默认值）
        result['source_value'] = result['source_values'].get(
            result['source_type'], '')

    if getattr(args, 'enable_tunnel', False):
        result['enable_tunnel'] = True

    if getattr(args, 'tunnel_type', None):
        result['tunnel_type'] = args.tunnel_type

    if getattr(args, 'tunnel_token', None):
        result['tunnel_config']['auth_token'] = args.tunnel_token

    return normalize_config(result)


def check_config(config: Dict[str, Any]) -> List[str]:
    """检查配置是否完整，返回问题列表（只提示，不阻止启动）

    Args:
        config: 配置字典

    Returns:
        List[str]: 问题描述列表
    """
    problems = []

    engine_path = config.get('engine_path')
    if not engine_path:
        problems.append("未配置Pikafish引擎路径，AI分析不可用")
    elif not Path(engine_path).exists():
        problems.append(f"Pikafish引擎不存在: {engine_path}")

    for key, name in (('pose_model_path', '姿态检测模型'),
                      ('classifier_model_path', '棋子分类模型')):
        path = config.get(key)
        if path and not Path(path).exists():
            problems.append(f"{name}不存在: {path}")

    if config.get('source_type') in ('stream', 'emulator', 'screen') \
            and not config.get('source_value'):
        problems.append("已选择实时信号源，但未填写信号源值")

    return problems


# 便捷函数
def create_default_config_file(config_file: Optional[str] = None) -> str:
    """创建默认配置文件

    Args:
        config_file: 配置文件路径，默认使用 config/config.json

    Returns:
        str: 创建的文件路径
    """
    path = Path(config_file) if config_file else config_path()
    save_config(default_config(), str(path))
    return str(path)
