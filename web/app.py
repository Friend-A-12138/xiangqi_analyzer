"""
Web界面主程序
提供实时棋盘分析和推荐走法展示
"""

from flask import Flask, render_template, jsonify, request, session, redirect, url_for
from flask_socketio import SocketIO, emit
import threading
import time
import json
import os
import sys
import re
import hashlib
import hmac
from pathlib import Path
from datetime import datetime, timedelta
import logging
import cv2
import numpy as np
import base64
from io import BytesIO

# 添加父目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.chess_analyzer import XiangqiAnalyzer, analyze_image_file
from src.board_render import draw_on_original
from src.frame_diff import (frame_region_signature, frame_signature,
is_frame_changed)
from src.metrics import metrics
from src.config import frame_diff_threshold_for
from src.image_io import ImageDecodeError, decode_image_bytes
from src.realtime_pipeline import (board_tracking_from_prepared,
                                   check_frame_change, consensus_prepared,
                                   evaluate_prepared,
                                   evaluate_stream_consensus)
from src.log_redaction import install_log_redaction, mask_sensitive
from src.voice_output import build_voice_text
from src.auto_player import (EmulatorAutoPlayer, board_after_move,
                             board_to_fen, is_initial_position,
                             is_opponent_reply)
from src.ui_state import (UiState, UiStateDetector,
                          should_check_generic_overlay)
from src.variation import VariationTracker, DEFAULT_VARIATION_MULTIPV
from src.game_history import GameHistoryTracker, replay_history
from src.xiangqi_rules import opponent_side
from src.mumu_ipc import (CONTROL_MODE_MUMU_IPC, MuMuIpcController,
                          check_mumu_ipc)
from src.stable_gate import StableFrameGate
from src.config import (check_config, default_config, load_config,
                        normalize_config, save_config,
                        REPETITION_RULE_OPTIONS)
from src.config import analysis_interval_for_config
from src.stream_processor import (RTMPStreamProcessor, EmulatorCapture,
                                  create_screen_capture, parse_region)
from src.tunnel_service import create_frp_tunnel, create_ngrok_tunnel
from src.stability import (build_stability_gate, gate_mode,
                           scene_stability_enabled,
                           uses_temporal_consensus)

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
# 给日志 handler 安装脱敏过滤器：auth_token/secret/password 等值一律打码
install_log_redaction()

# 创建Flask应用
app = Flask(__name__)
app.config['SECRET_KEY'] = 'xiangqi_analyzer_secret_key_2024'
app.config['SESSION_TYPE'] = 'filesystem'

# 创建SocketIO
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='threading')

# 密码哈希迭代次数
PASSWORD_ITERATIONS = 100000

# 全局变量
analyzer = None
stream_processor = None
emulator_capture = None
screen_capture = None
capture_thread = None
analysis_thread = None
running = False
analysis_run_id = 0   # 分析轮次编号：start/stop/配置更新时递增；旧任务返回后按它丢弃
analysis_thread_gen = 0   # 分析线程代数：仅 start 时递增，用于旧线程在重启后退出
latest_result = None
latest_arrow = None
last_analyzed_signature = None   # 上次真正做分析的帧（ROI）签名
last_preview_signature = None    # 上次推送预览的帧签名
last_preview_arrow = None        # 上次推送预览时叠加的箭头对象
last_board_roi = None            # 最近一次检测得到的棋盘 ROI（原图坐标，动态更新）
last_analyzed_fen = None         # 最近一次成功 finish_analysis 的 FEN（与 side 一起去重）
last_analyzed_side = None        # 该次成功结果的 player_side（红/黑/auto 解析后的实际值）
_analyzer_rebuild_error = None   # 运行中重建分析器失败的信息（用于去重日志）
analysis_config = default_config()
frame_gate = build_stability_gate(analysis_config)  # 稳定确认：按策略选择连续帧/短窗融合
auto_player = EmulatorAutoPlayer()
auto_play_expected_fen = None   # 自动下棋点击后预期到达的局面（识别己方走子是否生效）
auto_play_expected_board = None  # 上述预期局面的棋盘数组（校验对手单步回应）
auto_play_expected_side = None   # 上述预期局面下我方的实际执子
ui_state_detector = None         # 结算/结果页、3D 结算、断线与阻塞界面识别器
ui_state = 'playing'             # 当前界面状态（playing/result/settlement/disconnect/blocking）
ui_state_label = '对局中'        # 当前界面状态的中文说明
ui_state_matched = None          # 命中的模板文件名或 overlay
variation_tracker = VariationTracker()
game_history_tracker = GameHistoryTracker()
variation_pause_reason = ''      # 变招没有替代走法时的自动点击暂停说明

# 内网穿透管理器与实际监听端口（用于 ngrok/frp 转发）
tunnel_manager = None
web_port = 5000

# 当前使用的配置文件路径（由 main.py 传入，Web 保存设置时写回同一个文件）
config_file = None

def safe_float(value, default=0.0):
    """确保值是浮点数"""
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r'(\d+\.?\d*)', value)
        return float(match.group(1)) if match else default
    if isinstance(value, (list, tuple)) and len(value) == 1:  # 可能是单元素数组
        return safe_float(value[0], default)
    return default

def make_json_serializable(obj):
    """转换所有 numpy 类型为 JSON 可序列化"""
    if isinstance(obj, np.ndarray):
        return obj.tolist()  # 转换为嵌套列表
    elif isinstance(obj, np.integer):
        return int(obj)
    elif isinstance(obj, np.floating):
        return float(obj)
    elif isinstance(obj, dict):
        return {k: make_json_serializable(v) for k, v in obj.items()}
    elif isinstance(obj, (list, tuple)):
        return [make_json_serializable(item) for item in obj]
    return obj

def encode_image(image, quality: int = 85):
    """把 OpenCV 图像编码为 base64 data URI

    Args:
        image: BGR 图像（numpy数组）
        quality: JPEG 质量

    Returns:
        str: data URI，图像无效时返回 None
    """
    if image is None or not isinstance(image, np.ndarray) or image.size == 0:
        return None

    try:
        ok, buffer = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return None
        return f"data:image/jpeg;base64,{base64.b64encode(buffer).decode()}"
    except Exception as e:
        logger.error(f"图像编码失败: {e}")
        return None

def serialize_result(result: dict, include_images: bool = False) -> dict:
    """把分析结果转换为可 JSON 序列化的字典

    Args:
        result: 分析器返回的原始结果
        include_images: 是否附带调试图（WebSocket 推送时不附带）

    Returns:
        dict: 可直接 jsonify 的结果
    """
    if not result:
        return {}

    image_keys = ('original_with_keypoints', 'transformed_board')

    # 图像单独处理，其余字段递归转换为原生类型
    data = make_json_serializable(
        {key: value for key, value in result.items() if key not in image_keys})

    # 关键数值字段做容错，前端会直接调用 toFixed
    data['detect_time'] = safe_float(data.get('detect_time'), 0.0)
    data['confidence'] = safe_float(data.get('confidence'), 0.0)

    # 手机语音播报文本（如 “红方，炮二平五”），/voice 页面直接朗读
    # 模拟检测器的演示结果（mock=True）不允许产生语音播报
    is_mock = bool(data.get('mock'))
    data['mock'] = is_mock
    data['voice_text'] = None if is_mock else build_voice_text(data)

    if include_images:
        for key in image_keys:
            data[key] = encode_image(result.get(key))

    return data

class ConfigSaveError(RuntimeError):
    """配置文件写入失败（内存配置尚未替换）"""


def apply_config_update(data: dict) -> dict:
    """把接口提交的配置合并进当前配置并写回文件
    
    Args:
        data: 需要覆盖的配置项（可只提交部分字段）
        
    Returns:
        dict: 规范化后的完整配置
    """
    merged = {**analysis_config, **data}
    
    # tunnel_config 需要深合并，避免只提交部分字段时丢失其他配置
    if isinstance(data.get('tunnel_config'), dict):
        merged['tunnel_config'] = {**analysis_config.get('tunnel_config', {}),
                                   **data['tunnel_config']}

    # 信号源值按输入源分别记住设置页的最后一次保存。
    # 旧接口只提交 source_value 时更新当前输入源；切换 source_type 但未给值时，
    # 自动取该输入源记住的值，让运行时 source_value 与设置页显示保持一致。
    existing_source_values = analysis_config.get('source_values')
    existing_source_values = (dict(existing_source_values)
                              if isinstance(existing_source_values, dict) else {})
    source_values_supplied = isinstance(data.get('source_values'), dict)
    if source_values_supplied:
        merged['source_values'] = {
            **existing_source_values, **data['source_values']}
    else:
        merged['source_values'] = existing_source_values

    source_type = merged.get('source_type', 'file')
    if 'source_value' in data:
        merged['source_values'][source_type] = data['source_value']
    elif source_values_supplied or 'source_type' in data:
        if source_type in merged['source_values']:
            merged['source_value'] = merged['source_values'][source_type]

    # 帧差阈值按输入源分别保存，接口只提交一个场景时保留其他场景（R12）。
    # 旧版设置页只提交 frame_diff_threshold：视为当前输入源的阈值。
    existing_thresholds = analysis_config.get('frame_diff_thresholds')
    existing_thresholds = (dict(existing_thresholds)
                           if isinstance(existing_thresholds, dict) else {})
    if isinstance(data.get('frame_diff_thresholds'), dict):
        merged['frame_diff_thresholds'] = {
            **existing_thresholds, **data['frame_diff_thresholds']}
    elif 'frame_diff_threshold' in data:
        source_type = merged.get('source_type', 'file')
        existing_thresholds[source_type] = data['frame_diff_threshold']
        merged['frame_diff_thresholds'] = existing_thresholds
    
    updated = normalize_config(merged)
    # 先持久化候选配置，确认落盘成功后才替换运行配置（R16）。
    if not save_config(updated, config_file):
        raise ConfigSaveError("配置文件保存失败，请检查保存路径和写入权限")
    analysis_config.update(updated)
    return analysis_config


def _mumu_ipc_validation_needed(data: dict) -> bool:
    """判断本次配置提交是否属于启用/切换 MuMu IPC 控制方式。

    已启用的模式允许在不重新检测的情况下修改思考时间等无关参数；只有从
    窗口方式切换、切换到模拟器源，或改变 MuMu 安装路径/实例号时才必须
    前置检测。检测失败不会保存配置。
    """
    old_mode = analysis_config.get('emulator_control_mode', 'window')
    old_source = analysis_config.get('source_type')
    new_source = data.get('source_type', old_source)
    new_mode = data.get('emulator_control_mode', old_mode)
    if new_source != 'emulator' or new_mode != CONTROL_MODE_MUMU_IPC:
        return False

    old_path = str(analysis_config.get('mumu_install_path', '') or '')
    new_path = str(data.get('mumu_install_path', old_path) or '').strip()
    old_index = analysis_config.get('mumu_instance_index', 0)
    new_index = data.get('mumu_instance_index', old_index)
    try:
        old_index = int(old_index)
        new_index = int(new_index)
    except (TypeError, ValueError):
        new_index = old_index
    return (old_mode != CONTROL_MODE_MUMU_IPC
            or old_source != 'emulator'
            or old_path != new_path
            or old_index != new_index)

def _configured_uci_options() -> dict:
    """合并 Threads/Hash 与新版 Pikafish 的规则模式选项。"""
    options = dict(analysis_config.get('uci_options') or {})
    mode = analysis_config.get('repetition_rule') or 'AsianRule'
    if mode in REPETITION_RULE_OPTIONS:
        options['Repetition Rule'] = mode
    return options


def get_analyzer():
    """获取分析器实例，未初始化时按当前配置创建

    Returns:
        tuple: (分析器, 错误信息)，失败时分析器为 None
    """
    global analyzer

    if analyzer is not None:
        return analyzer, None

    engine_path = analysis_config.get('engine_path')
    if not engine_path:
        return None, '请先在设置页配置Pikafish引擎路径'

    if not Path(engine_path).exists():
        return None, f'Pikafish引擎不存在: {engine_path}'

    try:
        analyzer = XiangqiAnalyzer(
            engine_path=engine_path,
            pose_model_path=analysis_config.get('pose_model_path', ''),
            classifier_model_path=analysis_config.get('classifier_model_path', ''),
            player_side=analysis_config.get('player_side', 'red'),
            uci_options=_configured_uci_options(),
            onnx_providers=analysis_config.get('onnx_providers'),
            allow_mock_detector=analysis_config.get('allow_mock_detector', False)
        )
        logger.info(f"✅ 分析器已按需初始化 (player_side={analysis_config.get('player_side')})")
        return analyzer, None

    except Exception as e:
        logger.error(f"初始化分析器失败: {e}")
        return None, f'初始化分析器失败: {e}'


# ---------------------------------------------------------------------------
# 启动预热（GPU 初始化）：后台执行一次 dummy 推理；失败只告警，不阻断启动
# ---------------------------------------------------------------------------
_warmup_lock = threading.Lock()
_warmup_thread = None
_warmup_state = {
    'running': False,
    'done': False,
    'ok': None,
    'message': '',
    'started_at': None,
    'finished_at': None,
    'seconds': None,
}


def get_warmup_state() -> dict:
    """返回预热状态快照（诊断页/测试使用）"""
    with _warmup_lock:
        return dict(_warmup_state)


def reset_warmup_state() -> None:
    """重置预热状态（测试使用）"""
    with _warmup_lock:
        _warmup_state.update(running=False, done=False, ok=None, message='',
                             started_at=None, finished_at=None, seconds=None)


def _warmup_worker():
    """后台线程：按需创建分析器并执行一次 dummy 推理"""
    started = time.time()
    with _warmup_lock:
        _warmup_state.update(running=True, done=False, ok=None, message='',
                             started_at=started, finished_at=None, seconds=None)

    ok = False
    message = ''
    seconds = None
    try:
        analyzer_instance, error = get_analyzer()
        if error or analyzer_instance is None:
            message = f'跳过预热: {error}'
            logger.info(f"模型预热跳过: {error}")
        elif not hasattr(analyzer_instance, 'warmup'):
            message = '分析器不支持 warmup'
            logger.info("模型预热跳过: 分析器不支持 warmup")
        else:
            info = analyzer_instance.warmup()
            if isinstance(info, dict):
                ok = bool(info.get('ok'))
                seconds = info.get('seconds')
                if info.get('failed'):
                    message = f"失败模型: {info['failed']}"
            else:
                ok = bool(info)
            if ok:
                logger.info(f"模型预热成功（dummy 推理 {seconds if seconds is not None else 0} 秒）")
            else:
                logger.warning(f"模型预热未完全成功，不影响正常运行 {message}".strip())
    except Exception as e:
        ok = False
        message = str(e)
        logger.warning(f"模型预热失败（不影响正常运行）: {e}")
    finally:
        with _warmup_lock:
            _warmup_state.update(running=False, done=True, ok=ok, message=message,
                                 seconds=seconds, finished_at=time.time())


def start_warmup_in_background() -> bool:
    """服务启动时调用：后台执行一次 dummy 推理完成 CUDA 初始化

    预热失败不会阻断服务启动（异常只记录 WARNING 日志）。
    返回是否启动了预热线程。
    """
    global _warmup_thread

    with _warmup_lock:
        if _warmup_state['running'] or _warmup_state['done']:
            return False

    try:
        thread = threading.Thread(target=_warmup_worker, daemon=True,
                                  name='model-warmup')
        _warmup_thread = thread
        thread.start()
        logger.info("已启动模型预热（后台 dummy 推理）")
        return True
    except Exception as e:
        logger.warning(f"启动模型预热失败（不影响正常运行）: {e}")
        return False

# 用户管理
class UserManager:
    """用户管理器

    密码使用 PBKDF2-SHA256 加盐存储，用户信息可持久化到 JSON 文件。
    """
    
    def __init__(self, users_file=None):
        self.users = {}
        self.active_sessions = {}
        self.max_users = 5  # 最大用户数
        self.users_file = Path(users_file) if users_file else None
    
    @staticmethod
    def _hash_password(password: str, salt: str = None) -> str:
        """生成密码哈希
        
        Args:
            password: 明文密码
            salt: 盐值（十六进制），为空时随机生成
            
        Returns:
            str: pbkdf2_sha256$迭代次数$盐$哈希
        """
        salt = salt or os.urandom(16).hex()
        digest = hashlib.pbkdf2_hmac(
            'sha256', password.encode('utf-8'), bytes.fromhex(salt), PASSWORD_ITERATIONS)
        return f"pbkdf2_sha256${PASSWORD_ITERATIONS}${salt}${digest.hex()}"
    
    @staticmethod
    def _verify_password(password: str, stored: str) -> bool:
        """校验密码哈希"""
        try:
            algorithm, iterations, salt, digest = stored.split('$')
            if algorithm != 'pbkdf2_sha256':
                return False
            computed = hashlib.pbkdf2_hmac(
                'sha256', password.encode('utf-8'), bytes.fromhex(salt), int(iterations))
            return hmac.compare_digest(computed.hex(), digest)
        except (ValueError, AttributeError):
            return False
    
    def add_user(self, username: str, password: str) -> bool:
        """添加用户
        
        Args:
            username: 用户名
            password: 明文密码（内部会哈希保存）
            
        Returns:
            bool: 是否添加成功
        """
        if len(self.users) >= self.max_users:
            logger.warning(f"用户数量已达上限: {self.max_users}")
            return False
        
        if username in self.users:
            return False
        
        self.users[username] = {
            'password': self._hash_password(password),
            'created_at': datetime.now(),
            'last_login': None
        }
        self.save()
        return True
    
    def remove_user(self, username: str) -> bool:
        """删除用户，并清理其会话
        
        Args:
            username: 用户名
            
        Returns:
            bool: 是否删除成功
        """
        if username not in self.users:
            return False
        
        del self.users[username]
        
        for session_id in [sid for sid, info in self.active_sessions.items()
                           if info['username'] == username]:
            del self.active_sessions[session_id]
        
        self.save()
        return True
    
    def list_users(self) -> list:
        """列出所有用户（不含密码）"""
        online_names = {info['username'] for info in self.active_sessions.values()}
        
        return [{
            'username': name,
            'created_at': info['created_at'].isoformat(timespec='seconds'),
            'last_login': info['last_login'].isoformat(timespec='seconds')
                          if info['last_login'] else None,
            'online': name in online_names
        } for name, info in sorted(self.users.items())]
    
    def set_max_users(self, count: int):
        """设置用户数量上限"""
        try:
            self.max_users = max(1, int(count))
        except (TypeError, ValueError):
            self.max_users = 5
    
    def authenticate(self, username: str, password: str) -> bool:
        """验证用户
        
        兼容旧版本保存的明文密码，校验通过后自动升级为哈希存储。
        """
        user = self.users.get(username)
        if not user:
            return False
        
        stored = str(user.get('password', ''))
        if stored.startswith('pbkdf2_sha256$'):
            return self._verify_password(password, stored)
        
        if hmac.compare_digest(stored, str(password)):
            user['password'] = self._hash_password(password)
            self.save()
            return True
        
        return False
    
    def login(self, username: str, session_id: str):
        """用户登录
        
        Args:
            username: 用户名
            session_id: 会话ID
        """
        # 登录时顺便清理过期会话，避免长期占用在线名额
        self.cleanup_expired_sessions()
        
        self.active_sessions[session_id] = {
            'username': username,
            'login_time': datetime.now()
        }
        if username in self.users:
            self.users[username]['last_login'] = datetime.now()
    
    def logout(self, session_id: str):
        """用户登出"""
        if session_id in self.active_sessions:
            del self.active_sessions[session_id]
    
    def is_logged_in(self, session_id: str) -> bool:
        """检查用户是否已登录"""
        return session_id in self.active_sessions
    
    def get_active_user_count(self) -> int:
        """获取在线用户数"""
        return len(self.active_sessions)
    
    def save(self) -> bool:
        """把用户信息写入文件
        
        Returns:
            bool: 是否保存成功（未配置文件路径时返回 False）
        """
        if not self.users_file:
            return False
        
        try:
            self.users_file.parent.mkdir(parents=True, exist_ok=True)
            
            data = {
                name: {
                    'password': info['password'],
                    'created_at': info['created_at'].isoformat(),
                    'last_login': info['last_login'].isoformat()
                                  if info['last_login'] else None
                }
                for name, info in self.users.items()
            }
            
            with open(self.users_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            
            return True
            
        except Exception as e:
            logger.error(f"保存用户信息失败: {e}")
            return False
    
    def load(self) -> bool:
        """从文件读取用户信息
        
        Returns:
            bool: 是否读取成功
        """
        if not self.users_file or not self.users_file.exists():
            return False
        
        try:
            with open(self.users_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
            
            if not isinstance(data, dict):
                logger.error(f"用户文件格式错误: {self.users_file}")
                return False
            
            for name, info in data.items():
                self.users[name] = {
                    'password': str(info.get('password', '')),
                    'created_at': datetime.fromisoformat(info['created_at'])
                                  if info.get('created_at') else datetime.now(),
                    'last_login': datetime.fromisoformat(info['last_login'])
                                  if info.get('last_login') else None
                }
            
            logger.info(f"已加载 {len(self.users)} 个用户: {self.users_file}")
            return True
            
        except Exception as e:
            logger.error(f"加载用户信息失败: {e}")
            return False
    
    def cleanup_expired_sessions(self, timeout_hours: int = 24):
        """清理过期会话"""
        cutoff_time = datetime.now() - timedelta(hours=timeout_hours)
        expired_sessions = []
        
        for session_id, session_info in self.active_sessions.items():
            if session_info['login_time'] < cutoff_time:
                expired_sessions.append(session_id)
        
        for session_id in expired_sessions:
            del self.active_sessions[session_id]

user_manager = UserManager()

# 路由定义
@app.route('/')
def index():
    """主页"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return redirect(url_for('login'))
    
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    """登录页面"""
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        if user_manager.authenticate(username, password):
            session['session_id'] = os.urandom(16).hex()
            session['username'] = username
            user_manager.login(username, session['session_id'])
            logger.info(f"用户登录成功: {username}")
            return redirect(url_for('index'))
        else:
            return render_template('login.html', error='用户名或密码错误')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    """登出"""
    session_id = session.get('session_id')
    if session_id:
        user_manager.logout(session_id)
    
    session.clear()
    return redirect(url_for('login'))

def _diagnostics_snapshot() -> dict:
    """汇总诊断数据（/diagnostics 页面与 /api/diagnostics 共用）"""
    snapshot = metrics.snapshot()
    counters = snapshot.get('counters', {})

    diff_checked = counters.get('frame_diff_checked', 0)
    diff_changed = counters.get('frame_diff_changed', 0)
    diff_skipped = counters.get('frame_diff_skipped', 0)
    gate_checked = counters.get('gate_checked', 0)
    gate_passed = counters.get('gate_passed', 0)

    frame_diff = {
        'checked': diff_checked,
        'changed': diff_changed,
        'skipped': diff_skipped,
        'hit_rate': (diff_changed / diff_checked) if diff_checked else 0.0,
        'skip_rate': (diff_skipped / diff_checked) if diff_checked else 0.0,
        'threshold': frame_diff_threshold_for(analysis_config),
        'source_type': analysis_config.get('source_type'),
    }
    gate = {
        'checked': gate_checked,
        'passed': gate_passed,
        'waiting': counters.get('gate_waiting', 0),
        'rejected_occluded': counters.get('gate_rejected_occluded', 0),
        'rejected_confidence': counters.get('gate_rejected_confidence', 0),
        'rejected_invalid': counters.get('gate_rejected_invalid', 0),
        'fen_dedup_skipped': counters.get('fen_dedup_skipped', 0),
        # 稳定通过（含去重）之外单独统计真正提交引擎的次数（R18）
        'engine_submitted': counters.get('engine_submitted', 0),
        # 自动下棋：己方走子后的预期局面已由闸门确认，提前跳过引擎的次数
        'auto_own_move_skipped': counters.get('auto_own_move_skipped', 0),
        # 自动下棋：等待对手期间被忽略的过渡/误识别局面数
        'auto_transient_rejected': counters.get('auto_transient_rejected', 0),
        # 自动下棋：引擎搜索完成时局面已变化，丢弃过期推荐且不点击的次数
        'auto_stale_result_discarded': counters.get(
            'auto_stale_result_discarded', 0),
        'pass_rate': (gate_passed / gate_checked) if gate_checked else 0.0,
        'stable_frame_count': frame_gate.snapshot().get(
            'stable_frames', analysis_config.get('stable_frame_count', 3)),
        'min_confidence': analysis_config.get('min_confidence', 0.5),
        'consensus_samples_used': counters.get(
            'stream_consensus_samples_used', 0),
        'consensus_candidates': counters.get(
            'stream_consensus_candidates', 0),
        'consensus_support_rejected': counters.get(
            'stream_consensus_support_rejected', 0),
        'consensus_confirmed': counters.get(
            'stream_consensus_confirmed', 0),
    }
    stability = {
        'policy': analysis_config.get('stability_policy', 'legacy'),
        'mode': gate_mode(analysis_config),
        'scene_enabled': scene_stability_enabled(analysis_config),
        'source_type': analysis_config.get('source_type'),
        'analysis_interval': analysis_interval_for_config(analysis_config),
        'gate': frame_gate.snapshot() if hasattr(frame_gate, 'snapshot') else {},
    }

    provider = {
        'configured': list(analysis_config.get('onnx_providers') or []),
        'effective': None,
        'available': [],
        'sessions': None,
        'version': None,
    }
    try:
        import onnxruntime as ort
        provider['version'] = ort.__version__
        provider['available'] = list(ort.get_available_providers())
    except Exception as e:  # onnxruntime 未安装等
        provider['error'] = str(e)

    try:
        from src import onnx_runtime
        provider['effective'] = onnx_runtime.current_providers()
    except Exception:
        pass

    analyzer_instance = globals().get('analyzer')
    if analyzer_instance is not None:
        detector = getattr(analyzer_instance, 'detector', None)
        pinfo = getattr(detector, 'provider_info', None) if detector is not None else None
        if isinstance(pinfo, dict):
            provider['effective'] = pinfo.get('effective') or provider['effective']
            provider['sessions'] = pinfo.get('sessions')

    return {
        'metrics': snapshot,
        'frame_diff': frame_diff,
        'gate': gate,
        'stability': stability,
        'ui': _ui_state_payload(),
        'variation': _variation_payload(),
        'history': _game_history_payload(),
        'ponder': _ponder_payload(),
        'provider': provider,
        'warmup': get_warmup_state(),
        'player_side': analysis_config.get('player_side', 'red'),
    }


@app.route('/voice')
def voice_page():
    """手机语音播报页：点“开启语音播报”后，新定稿结果会念出来（蓝牙输出到眼镜）"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return redirect(url_for('login'))

    return render_template('voice.html')


@app.route('/diagnostics')
def diagnostics():
    """服务诊断页：分段计时、ONNX provider、帧差分命中率、闸门放行率"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return redirect(url_for('login'))

    return render_template('diagnostics.html', diag=_diagnostics_snapshot())


@app.route('/api/diagnostics')
def api_diagnostics():
    """诊断数据 JSON（需登录）"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401

    return jsonify(make_json_serializable(_diagnostics_snapshot()))


@app.route('/settings')
def settings():
    """设置页面"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return redirect(url_for('login'))
    
    return render_template('settings.html', config=analysis_config)

@app.route('/api/status')
def get_status():
    """获取系统状态"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    return jsonify({
        'running': running,
        'source_type': analysis_config['source_type'],
        'source_value': analysis_config['source_value'],
        'active_users': user_manager.get_active_user_count(),
        'max_users': user_manager.max_users,
        'tunnel': {
            'enabled': analysis_config['enable_tunnel'],
            'type': analysis_config['tunnel_type'],
            'status': tunnel_manager.get_status() if tunnel_manager else {'running': False}
        },
        'ui_state': _ui_state_payload(),
        'auto_play_paused_reason': variation_pause_reason,
    })

@app.route('/api/windows')
def list_windows():
    """列出当前可截图的窗口标题，供模拟器选择"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    try:
        capture = create_screen_capture()
        return jsonify({'windows': capture.list_windows()})
        
    except Exception as e:
        logger.error(f"获取窗口列表失败: {e}")
        return jsonify({'windows': [], 'error': str(e)})

@app.route('/api/emulator/mumu_ipc/check', methods=['POST'])
def api_check_mumu_ipc():
    """检测 MuMu IPC 前置条件，并基准比较截图采集耗时（不点击游戏）。"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'success': False, 'error': '未登录'}), 401
    if running:
        return jsonify({
            'success': False,
            'error': '请先停止分析后再检测 MuMu IPC'
        }), 409

    data = request.get_json(silent=True) or {}
    install_path = str(data.get('mumu_install_path', '') or '').strip()
    try:
        instance_index = int(data.get('mumu_instance_index', 0))
    except (TypeError, ValueError):
        instance_index = 0
    instance_index = max(0, min(99, instance_index))
    source_value = str(data.get('source_value', '') or '').strip()

    baseline_capture = None
    baseline_setup_error = None
    if source_value:
        try:
            window_capture = EmulatorCapture(source_value)
            if not getattr(window_capture, 'window_title', None):
                raise RuntimeError(
                    f'未找到匹配“{source_value}”的模拟器窗口，'
                    '无法比较窗口截图基准')

            def baseline_capture():
                frame = window_capture.capture()
                if frame is None:
                    raise RuntimeError('窗口截图返回空帧')
                return frame
        except Exception as exc:
            baseline_setup_error = str(exc)

    result = check_mumu_ipc(
        install_path, instance_index,
        baseline_capture=baseline_capture,
        ipc_samples=5, baseline_samples=3)
    if baseline_setup_error and not result.get('baseline_error'):
        result['baseline_error'] = baseline_setup_error
    if result.get('success'):
        logger.info(
            f"MuMu IPC 检测通过: {result.get('width')}x{result.get('height')}, "
            f"截图 {result.get('ipc_capture_ms')}ms, "
            f"窗口基准 {result.get('window_capture_ms')}ms, "
            f"采集降低 {result.get('capture_reduction_pct')}%")
    else:
        logger.warning(f"MuMu IPC 检测未通过: {result.get('error')}")
    return jsonify(make_json_serializable(result))


@app.route('/api/users', methods=['GET', 'POST'])
def manage_users():
    """用户管理：查询用户列表或添加用户"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    if request.method == 'GET':
        return jsonify({
            'users': user_manager.list_users(),
            'active_users': user_manager.get_active_user_count(),
            'max_users': user_manager.max_users
        })
    
    try:
        data = request.get_json(silent=True) or {}
        username = str(data.get('username', '')).strip()
        password = str(data.get('password', ''))
        
        if not username or not password:
            return jsonify({'error': '用户名和密码不能为空'}), 400
        
        if len(password) < 6:
            return jsonify({'error': '密码长度不能少于6位'}), 400
        
        if username in user_manager.users:
            return jsonify({'error': f'用户已存在: {username}'}), 400
        
        if not user_manager.add_user(username, password):
            return jsonify({'error': f'用户数量已达上限（{user_manager.max_users}人）'}), 400
        
        logger.info(f"已添加用户: {username}")
        return jsonify({'success': True, 'users': user_manager.list_users()})
        
    except Exception as e:
        logger.error(f"添加用户失败: {e}")
        return jsonify({'error': str(e)}), 500

@app.route('/api/users/<username>', methods=['DELETE'])
def delete_user(username):
    """删除用户"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    if username == session.get('username'):
        return jsonify({'error': '不能删除当前登录的用户'}), 400
    
    if len(user_manager.users) <= 1:
        return jsonify({'error': '至少需要保留一个用户'}), 400
    
    if not user_manager.remove_user(username):
        return jsonify({'error': f'用户不存在: {username}'}), 404
    
    logger.info(f"已删除用户: {username}")
    return jsonify({'success': True, 'users': user_manager.list_users()})

@app.route('/api/tunnel', methods=['GET', 'POST', 'DELETE'])
def manage_tunnel():
    """内网穿透：查询状态 / 启动 / 停止"""
    global tunnel_manager
    
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    if request.method == 'GET':
        return jsonify({
            'enabled': analysis_config['enable_tunnel'],
            'type': analysis_config['tunnel_type'],
            'port': web_port,
            'status': tunnel_manager.get_status() if tunnel_manager else {'running': False}
        })
    
    if request.method == 'DELETE':
        if tunnel_manager:
            tunnel_manager.stop()
            tunnel_manager = None
        
        analysis_config['enable_tunnel'] = False
        save_config(analysis_config, config_file)
        return jsonify({'success': True, 'status': {'running': False}})
    
    # POST：启动内网穿透（可同时提交最新配置）
    if tunnel_manager and tunnel_manager.is_running():
        return jsonify({'error': '内网穿透已在运行'}), 400
    
    data = request.get_json(silent=True) or {}
    if data:
        try:
            apply_config_update(data)
        except ConfigSaveError as e:
            return jsonify({'error': str(e)}), 500
    
    tunnel_config = analysis_config.get('tunnel_config', {})
    
    if analysis_config['tunnel_type'] == 'ngrok':
        manager = create_ngrok_tunnel(
            auth_token=tunnel_config.get('auth_token'),
            region=tunnel_config.get('region', 'ap'))
    else:
        if not tunnel_config.get('server_addr'):
            return jsonify({'error': 'frp 模式需要先填写服务器地址'}), 400
        manager = create_frp_tunnel(
            server_addr=tunnel_config['server_addr'],
            server_port=int(tunnel_config.get('server_port', 7000)),
            token=tunnel_config.get('token'),
            subdomain=tunnel_config.get('subdomain'))
    
    logger.info(f"正在启动内网穿透: {analysis_config['tunnel_type']} -> 端口 {web_port}")
    
    if not manager.start(web_port):
        return jsonify({
            'error': '内网穿透启动失败，请确认已安装 ngrok/frpc，并检查令牌或服务器配置'
        }), 500
    
    tunnel_manager = manager
    analysis_config['enable_tunnel'] = True
    save_config(analysis_config, config_file)
    
    logger.info(f"✅ 内网穿透已启动: {manager.get_public_url()}")
    return jsonify({'success': True, 'public_url': manager.get_public_url(),
                    'status': manager.get_status()})

@app.route('/api/config', methods=['POST'])
def update_config():
    """更新配置"""
    global analyzer, last_analyzed_signature, last_board_roi, frame_gate, last_analyzed_fen, last_analyzed_side
    global _analyzer_rebuild_error, analysis_run_id
    global latest_arrow, last_preview_signature, last_preview_arrow
    global auto_play_expected_fen, auto_play_expected_board, auto_play_expected_side
    
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    try:
        data = request.get_json(silent=True) or {}

        # 只有显式启用/切换 MuMu IPC 时才要求检测通过；失败时不落盘。
        # 已启用的模式仍可直接保存引擎等其他设置。
        if _mumu_ipc_validation_needed(data):
            if running:
                return jsonify({
                    'success': False,
                    'error': '请先停止分析后再启用或切换 MuMu IPC'
                }), 400
            candidate_path = str(
                data.get('mumu_install_path',
                         analysis_config.get('mumu_install_path', '')) or '').strip()
            try:
                candidate_index = int(
                    data.get('mumu_instance_index',
                             analysis_config.get('mumu_instance_index', 0)))
            except (TypeError, ValueError):
                candidate_index = 0
            candidate_index = max(0, min(99, candidate_index))
            preflight = check_mumu_ipc(
                candidate_path, candidate_index, baseline_capture=None)
            if not preflight.get('success'):
                reason = preflight.get('error') or '未知原因'
                return jsonify({
                    'success': False,
                    'error': f'MuMu IPC 检测未通过: {reason}',
                    'mumu_ipc_check': preflight,
                }), 400
        
        # 校验、合并并写回配置文件
        updated = apply_config_update(data)
        warnings = check_config(updated)
        for problem in warnings:
            logger.warning(f"配置检查: {problem}")
        
        # 配置变化后丢弃旧分析器（释放引擎进程）；若分析仍在运行，
        # analysis_loop 会在下一轮按新配置自动重建（R06）
        old_analyzer = analyzer
        analyzer = None
        if old_analyzer is not None:
            try:
                old_analyzer.quit()
            except Exception as e:
                logger.debug(f"关闭旧分析器失败: {e}")
        # 场景阈值/输入源可能已变：清空动态 ROI 与签名，下一帧重新检测生成
        last_board_roi = None
        last_analyzed_signature = None
        last_analyzed_fen = None
        last_analyzed_side = None
        latest_arrow = None
        last_preview_signature = None
        last_preview_arrow = None
        auto_play_expected_fen = None
        auto_play_expected_board = None
        auto_play_expected_side = None
        _reset_ui_state()
        _reset_variation_state()
        frame_gate = build_stability_gate(analysis_config)
        _analyzer_rebuild_error = None
        analysis_run_id += 1
        # 输入源可能已改（RTMP 地址/模拟器窗口），释放旧的采集对象
        _release_capture_sources()
        
        logger.info(f"配置已更新: {mask_sensitive(analysis_config)}")
        return jsonify({'success': True, 'config': analysis_config, 'warnings': warnings})
        
    except Exception as e:
        logger.error(f"更新配置失败: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/start', methods=['POST'])
def start_analysis():
    """开始分析"""
    global running, analyzer, capture_thread, analysis_thread, latest_arrow
    global emulator_capture
    global last_analyzed_signature, last_preview_signature, last_preview_arrow, last_board_roi, last_analyzed_fen, last_analyzed_side
    global analysis_run_id, analysis_thread_gen, auto_play_expected_fen
    global auto_play_expected_board, auto_play_expected_side
    
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    if running:
        return jsonify({'error': '分析已在运行中'})
    
    try:
        # 按需创建分析器，无需先点击"开始分析"
        engine, error = get_analyzer()
        if error:
            return jsonify({'error': error}), 400

        # 新一轮连续视频从零开始累计 auto 执子防抖；独立上传不会改这段状态
        if hasattr(engine, 'reset_side_tracking'):
            engine.reset_side_tracking()

        _release_capture_sources()
        if (analysis_config.get('source_type') == 'emulator'
                and analysis_config.get('emulator_control_mode') == CONTROL_MODE_MUMU_IPC):
            try:
                emulator_capture = _create_emulator_capture(
                    analysis_config.get('source_value') or 'MuMu')
            except Exception as exc:
                logger.error(f"MuMu IPC 连接失败，未启动分析: {exc}")
                return jsonify({
                    'error': f'MuMu IPC 连接失败: {exc}'
                }), 400

        running = True
        analysis_run_id += 1
        analysis_thread_gen += 1
        latest_arrow = None  # 新一轮分析前清掉旧箭头，避免叠加到新画面上
        last_analyzed_signature = None
        last_preview_signature = None
        last_preview_arrow = None
        last_board_roi = None
        last_analyzed_fen = None
        last_analyzed_side = None
        auto_play_expected_fen = None
        auto_play_expected_board = None
        auto_play_expected_side = None
        _reset_ui_state()
        _reset_variation_state()
        frame_gate.reset()
        
        # 启动捕获线程
        capture_thread = threading.Thread(target=capture_loop, daemon=True)
        capture_thread.start()
        
        # 启动分析线程
        analysis_thread = threading.Thread(target=analysis_loop, daemon=True)
        analysis_thread.start()
        
        logger.info(f"分析已启动 (player_side={analysis_config.get('player_side')})")
        return jsonify({'success': True})
        
    except Exception as e:
        logger.error(f"启动分析失败: {e}")
        running = False
        _release_capture_sources()
        return jsonify({'error': str(e)}), 500

@app.route('/api/stop', methods=['POST'])
def stop_analysis():
    """停止分析"""
    global running, latest_arrow, last_analyzed_signature, last_preview_signature, last_preview_arrow, last_board_roi, last_analyzed_fen, last_analyzed_side
    global analysis_run_id, auto_play_expected_fen
    global auto_play_expected_board, auto_play_expected_side
    
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    running = False
    analysis_run_id += 1
    latest_arrow = None
    last_analyzed_signature = None
    last_preview_signature = None
    last_preview_arrow = None
    last_board_roi = None
    last_analyzed_fen = None
    last_analyzed_side = None
    auto_play_expected_fen = None
    auto_play_expected_board = None
    auto_play_expected_side = None
    _reset_ui_state()
    _reset_variation_state()
    frame_gate.reset()
    _release_capture_sources()
    logger.info("分析已停止")
    return jsonify({'success': True})

@app.route('/api/result')
def get_latest_result():
    """获取最新分析结果"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    if latest_result:
        return jsonify(serialize_result(latest_result, include_images=True))
    else:
        return jsonify({'error': '暂无分析结果'}), 404

@app.route('/api/upload', methods=['POST'])
def upload_image():
    """上传图片进行分析"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    try:
        if 'image' not in request.files:
            return jsonify({'error': '未上传图片'}), 400
        
        file = request.files['image']
        if file.filename == '':
            return jsonify({'error': '未选择图片'}), 400
        
        # 读取图片
        image_data = file.read()
        if not image_data:
            return jsonify({'error': '图片内容为空'}), 400
        
        # 读取图片：PIL 解码（EXIF 方向校正 + 可选 HEIC）
        try:
            image = decode_image_bytes(image_data)
        except ImageDecodeError as e:
            return jsonify({'error': str(e)}), 400
        
        # 按需创建分析器，无需先点击"开始分析"
        current_analyzer, error = get_analyzer()
        if error:
            return jsonify({'error': error}), 400
        
        result = current_analyzer.analyze_image(image, analysis_config['think_time'])
        
        if result:
            return jsonify(serialize_result(result, include_images=True))
        else:
            return jsonify({'error': '分析失败，请查看日志'}), 500
            
    except Exception as e:
        logger.error(f"上传图片分析失败: {e}")
        return jsonify({'error': str(e)}), 500

# 批量分析一次最多处理的图片数量
BATCH_MAX_FILES = 10

@app.route('/api/upload_batch', methods=['POST'])
def upload_images_batch():
    """批量上传图片并逐张分析
    
    单张失败不会中断整批，结果按文件逐条返回。
    """
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return jsonify({'error': '未登录'}), 401
    
    try:
        files = request.files.getlist('images') or request.files.getlist('image')
        files = [file for file in files if file and file.filename]
        
        if not files:
            return jsonify({'error': '未选择图片'}), 400
        
        if len(files) > BATCH_MAX_FILES:
            return jsonify({'error': f'一次最多分析{BATCH_MAX_FILES}张图片'}), 400
        
        current_analyzer, error = get_analyzer()
        if error:
            return jsonify({'error': error}), 400
        
        results = []
        for file in files:
            item = {'filename': file.filename, 'success': False}
            
            try:
                image_data = file.read()
                try:
                    image = decode_image_bytes(image_data)
                except ImageDecodeError as e:
                    item['error'] = str(e)
                    image = None
                
                if image is None:
                    if 'error' not in item:
                        item['error'] = '无法读取图片'
                else:
                    result = current_analyzer.analyze_image(
                        image, analysis_config['think_time'])
                    
                    if result:
                        item.update({
                            'success': True,
                            'fen': result['fen'],
                            'best_move': result['best_move'],
                            'best_move_cn': result.get('best_move_cn'),
                            'score': make_json_serializable(result['score']),
                            'confidence': safe_float(result['confidence'], 0.0),
                            'detect_time': safe_float(result['detect_time'], 0.0),
                            'occluded_count': result.get('occluded_count', 0)
                        })
                    else:
                        item['error'] = '分析失败（可能未识别到完整棋盘）'
                
            except Exception as e:
                logger.error(f"批量分析 {file.filename} 失败: {e}")
                item['error'] = str(e)
            
            results.append(item)
        
        success_count = sum(1 for item in results if item['success'])
        logger.info(f"批量分析完成: {success_count}/{len(results)} 成功")
        
        return jsonify({
            'total': len(results),
            'success': success_count,
            'failed': len(results) - success_count,
            'results': results
        })
        
    except Exception as e:
        logger.error(f"批量上传分析失败: {e}")
        return jsonify({'error': str(e)}), 500

# SocketIO事件
@socketio.on('connect')
def handle_connect():
    """处理客户端连接"""
    session_id = session.get('session_id')
    if not session_id or not user_manager.is_logged_in(session_id):
        return False  # 拒绝连接
    
    logger.info(f"客户端已连接: {request.sid}")
    emit('status', {'running': running, 'config': analysis_config,
                    'ui_state': _ui_state_payload(),
                    'auto_play_paused_reason': variation_pause_reason})

@socketio.on('disconnect')
def handle_disconnect():
    """处理客户端断开"""
    logger.info(f"客户端已断开: {request.sid}")

# 后台线程
# 分析循环里由 Web 层计时的阶段；detect/recognize/engine 由分析器内部计时并写入 metrics
_WEB_TIMING_STAGES = ('capture', 'ui_guard', 'diff', 'render', 'auto_verify',
                      'auto_play', 'total')


def _emit_engine_progress(info: dict) -> None:
    """把引擎渐进输出（depth/score/pv）通过 WebSocket 推给前端"""
    payload = {
        'depth': info.get('depth'),
        'seldepth': info.get('seldepth'),
        'score': info.get('score'),
        'score_cp': info.get('score_cp'),
        'mate': info.get('mate'),
        'move': info.get('move'),
        'nodes': info.get('nodes'),
        'nps': info.get('nps'),
        'time': info.get('time'),
        'timestamp': datetime.now().isoformat(),
    }
    socketio.emit('engine_progress', payload)


def _record_round_timings(timings: dict) -> None:
    """记录本轮阶段耗时（Web 层负责的部分）并输出一行分段日志"""
    for stage in _WEB_TIMING_STAGES:
        if stage in timings:
            metrics.record(stage, timings[stage])

    parts = ' '.join(f"{name}={value * 1000:.1f}ms" for name, value in timings.items())
    if parts:
        logger.info(f"⏱ 分段耗时: {parts}")


def _ui_state_payload() -> dict:
    """供诊断接口、状态接口和前端显示的界面保护状态。"""
    return {
        'state': ui_state,
        'label': ui_state_label,
        'blocked': ui_state != 'playing',
        'matched': ui_state_matched,
        'blocked_frames': metrics.get('ui_guard_blocked'),
    }


def _reset_ui_state() -> None:
    """停止/重新开始/重建时回到对局中状态。"""
    global ui_state, ui_state_label, ui_state_matched
    previous = ui_state
    ui_state = 'playing'
    ui_state_label = '对局中'
    ui_state_matched = None
    if previous != 'playing':
        try:
            socketio.emit('ui_state', _ui_state_payload())
        except Exception:
            pass


def _get_ui_state_detector() -> UiStateDetector:
    global ui_state_detector
    if ui_state_detector is None:
        ui_state_detector = UiStateDetector()
    return ui_state_detector


def _update_ui_state(frame) -> UiState:
    """识别当前帧界面状态，并在状态变化时日志/SocketIO 通知。

    RTMP/眼镜等 stream 输入只使用固定/扩展模板，不运行通用居中面板遮罩：
    实物棋盘本身就是中央矩形，通用遮罩会把对局画面误判成阻塞弹窗。
    """
    global ui_state, ui_state_label, ui_state_matched
    try:
        result = _get_ui_state_detector().detect(
            frame,
            overlay_check=should_check_generic_overlay(
                analysis_config.get('source_type')))
    except Exception as exc:
        logger.debug(f"界面状态识别失败: {exc}")
        result = UiState()
    previous = ui_state
    ui_state = result.state
    ui_state_label = result.label
    ui_state_matched = result.matched
    if result.state != previous:
        if result.blocked:
            logger.info(
                f"界面保护：识别到{result.label}（置信度 {result.confidence:.2f}，"
                f"来源 {result.matched or '-'}），暂停引擎提交和自动下棋")
        else:
            logger.info("界面保护：已恢复对局画面，继续分析")
        try:
            socketio.emit('ui_state', _ui_state_payload())
        except Exception:
            pass
    return result


def _set_variation_pause_reason(reason: str) -> None:
    """更新变招暂停自动点击的说明，并在变化时通知前端。"""
    global variation_pause_reason
    reason = reason or ''
    if variation_pause_reason == reason:
        return
    variation_pause_reason = reason
    try:
        socketio.emit('auto_play_state', {
            'paused_reason': variation_pause_reason,
        })
    except Exception:
        pass


def _variation_pause_message(variation: dict) -> str:
    """规则变招无法自动点击时的说明，区分没有候选和候选评分太低。"""
    if variation.get('reason') == 'no_alternative_within_score_limit':
        return '规则变招：不继续将军的候选评分下降均超过上限，已暂停自动点击'
    return '规则变招（长将）没有不继续将军的候选，已暂停自动点击'


def _cancel_engine_ponder() -> bool:
    """停止后台 ponder；停止/新局/结果页/改配置时必须调用，避免占用 CPU。"""
    if analyzer is None:
        return False
    cancel = getattr(analyzer, 'cancel_ponder', None)
    if not callable(cancel):
        return False
    try:
        return bool(cancel())
    except Exception as exc:
        logger.debug(f"取消引擎后台思考失败: {exc}")
        return False


def _reset_variation_state() -> None:
    """新一轮分析/停止/重建时清空变招历史与暂停说明。"""
    _cancel_engine_ponder()
    variation_tracker.reset()
    game_history_tracker.reset()
    _set_variation_pause_reason('')


def _mark_variation_new_game() -> None:
    """新局初始局面第一次出现时清空上一盘局面历史。"""
    if variation_tracker.mark_initial_arrival():
        _cancel_engine_ponder()
        game_history_tracker.reset_to_initial()
        _set_variation_pause_reason('')
        if analysis_config.get('variation_enabled', False):
            logger.info("变招：检测到新局初始局面，已清空局面历史")


def _variation_payload() -> dict:
    """供诊断接口和前端展示的变招状态。"""
    counters = metrics.snapshot().get('counters', {})
    payload = variation_tracker.snapshot()
    payload.update({
        'enabled': bool(analysis_config.get('variation_enabled', False)),
        'threshold': analysis_config.get('variation_threshold', 4),
        'pause_reason': variation_pause_reason,
        'triggered': counters.get('variation_triggered', 0),
        'alternative_chosen': counters.get(
            'variation_alternative_chosen', 0),
        'alternative_clicked': counters.get('variation_clicked', 0),
        'no_alternative': counters.get('variation_no_alternative', 0),
        'history_resets': counters.get('variation_history_reset', 0),
    })
    return payload


def _game_history_payload() -> dict:
    """供诊断和现场验证读取的完整走子历史。"""
    return game_history_tracker.snapshot()


def _ponder_payload() -> dict:
    active = False
    if analyzer is not None:
        checker = getattr(analyzer, 'has_ponder', None)
        if callable(checker):
            try:
                active = bool(checker())
            except Exception:
                active = False
    return {
        'enabled': bool(analysis_config.get('ponder_enabled', False)),
        'max_seconds': analysis_config.get('ponder_max_seconds', 10),
        'active': active,
    }


def _sync_game_history(fen, side_to_move, board) -> dict:
    """同步完整走子历史并记录不连续重置（绝不阻止当前局面分析）。"""
    status = game_history_tracker.sync_position(fen, side_to_move, board)
    if status.reset:
        metrics.count('game_history_reset')
        logger.info(
            f"对局历史：与当前局面不连续（{status.reason}），"
            "已重置为当前 FEN 作为新基准")
    if status.added:
        metrics.count('game_history_move_appended', len(status.added))
    return status


def _maybe_start_ponder(result: dict, expected_board) -> bool:
    """己方点击后，用引擎预测的对手着法启动后台思考。

    只有预测着法确实是对方一步、历史和上一手都吻合时才启动。真正复用
    时还会再次核对 FEN、轮次、历史指纹和 think_time，任何不一致都会被
    取消并丢弃，预测结果不会点击到实际局面。
    """
    if not analysis_config.get('ponder_enabled', False):
        return False
    if not (analysis_config.get('auto_play', False)
            and analysis_config.get('source_type') == 'emulator'):
        return False
    if analyzer is None or not isinstance(result, dict) or result.get('mock'):
        return False
    if expected_board is None:
        return False
    predicted = result.get('ponder_move')
    if not isinstance(predicted, str) or not re.fullmatch(
            r'[a-i][0-9][a-i][0-9]', predicted):
        return False
    variation = result.get('variation')
    if (isinstance(variation, dict) and variation.get('triggered')
            and variation.get('original_best_move')
            and result.get('best_move') != variation.get('original_best_move')):
        return False
    player_side = result.get('player_side')
    if player_side not in ('red', 'black'):
        return False
    predicted_board = board_after_move(expected_board, predicted)
    if predicted_board is None:
        return False
    if not is_opponent_reply(expected_board, predicted_board, player_side):
        return False
    predicted_fen = board_to_fen(predicted_board)
    expected_own_fen = board_to_fen(expected_board)

    base_history = game_history_tracker.engine_history()
    if (not base_history
            or base_history.get('current_fen') != expected_own_fen
            or base_history.get('side_to_move') != (
                'b' if player_side == 'red' else 'w')):
        return False
    base_moves = list(base_history.get('moves') or [])
    if not base_moves or base_moves[-1] != result.get('best_move'):
        return False
    predicted_moves = base_moves + [predicted]
    replayed = replay_history(
        base_history.get('base_fen'), base_history.get('base_side'),
        predicted_moves)
    if replayed is None:
        return False
    replay_fen, replay_side, replay_board = replayed
    if replay_fen != predicted_fen or replay_side != player_side:
        return False
    if board_to_fen(replay_board) != predicted_fen:
        return False
    predicted_history = {
        'base_fen': base_history.get('base_fen'),
        'base_side': base_history.get('base_side'),
        'moves': predicted_moves,
        'current_fen': replay_fen,
        'side_to_move': 'w' if player_side == 'red' else 'b',
    }
    starter = getattr(analyzer, 'start_ponder', None)
    if not callable(starter):
        return False
    try:
        started = bool(starter(
            replay_fen, analysis_config.get('think_time', 2000),
            side_to_move='w' if player_side == 'red' else 'b',
            move_history=predicted_history,
            max_seconds=analysis_config.get('ponder_max_seconds', 10)))
    except Exception as exc:
        logger.debug(f"启动后台思考失败: {exc}")
        return False
    if started:
        metrics.count('ponder_started')
        logger.info(
            f"后台思考：按下预测着法 {predicted} 提前搜索，"
            "等待真实对手着法匹配")
    return started


def _close_capture_object(obj) -> None:
    close = getattr(obj, 'close', None)
    if callable(close):
        try:
            close()
        except Exception as e:
            logger.warning(f"关闭采集对象失败: {e}")


def _create_emulator_capture(wanted_name: str):
    """按当前控制方式创建模拟器采集对象（窗口截图或 MuMu IPC）。"""
    if analysis_config.get('emulator_control_mode') == CONTROL_MODE_MUMU_IPC:
        controller = MuMuIpcController(
            emulator_name=wanted_name,
            install_path=analysis_config.get('mumu_install_path', ''),
            instance_index=analysis_config.get('mumu_instance_index', 0))
        controller.connect()
        logger.info(
            f"MuMu IPC 增强控制已连接（{wanted_name}，{controller.width}x{controller.height}）")
        return controller
    return EmulatorCapture(wanted_name)


def _emulator_capture_matches_config(obj, wanted_name: str) -> bool:
    if obj is None or getattr(obj, 'emulator_name', None) != wanted_name:
        return False
    wanted_mode = (
        analysis_config.get('emulator_control_mode', 'window')
        if analysis_config.get('source_type') == 'emulator' else 'window')
    return getattr(obj, 'control_mode', 'window') == wanted_mode


def _release_capture_sources():
    """停止并释放当前输入源对象（切换 RTMP 地址/模拟器窗口/停止分析时用）"""
    global stream_processor, emulator_capture, screen_capture

    old_stream = stream_processor
    old_emulator = emulator_capture
    stream_processor = None
    emulator_capture = None
    screen_capture = None
    if old_stream is not None:
        try:
            old_stream.stop()
        except Exception as e:
            logger.warning(f"停止视频流处理器失败: {e}")
    _close_capture_object(old_emulator)


def _auto_result_needs_fresh_check(result: dict) -> bool:
    """自动下棋的可执行结果在点击前需要复核当前画面是否仍是分析局面。"""
    if not analysis_config.get('auto_play', False):
        return False
    if analysis_config.get('source_type') != 'emulator':
        return False
    if not isinstance(result, dict) or result.get('mock'):
        return False
    return bool(result.get('arrow') and result.get('best_move'))


def _sync_auto_play_for_new_game(prepared: dict) -> None:
    """检测到标准开局局面时重置上一盘自动下棋状态。

    象棋红方先行：我方执红时初始局面就是己方回合，直接清空等待状态并
    允许引擎搜索；我方执黑时先记录“初始局面 + 等待红方第一步”，红方
    走子前不允许引擎/点击，红方走完后由单步回应校验放行。
    """
    global auto_play_expected_fen, auto_play_expected_board
    global auto_play_expected_side, last_analyzed_fen, last_analyzed_side
    global latest_arrow

    if not (analysis_config.get('auto_play', False)
            and analysis_config.get('source_type') == 'emulator'):
        return
    if not isinstance(prepared, dict) or not is_initial_position(
            prepared.get('board')):
        return
    side = prepared.get('player_side')
    fen = prepared.get('fen')
    if not fen or side not in ('red', 'black'):
        return

    # 开局循环（例如红方炮二平五、炮二平回，黑方马8进7、马7退9）也会
    # 回到标准初始局面；若它恰好是当前等待状态下对手的一步回应，就不是
    # 新开一局，必须保留等待状态和变招历史。
    if (auto_play_expected_board is not None
            and auto_play_expected_side in ('red', 'black')
            and is_opponent_reply(auto_play_expected_board,
                                  prepared.get('board'),
                                  auto_play_expected_side)):
        return

    if side == 'red':
        # 当前局刚在初始局面点击后，下一帧可能仍识别到初始局面（点击尚未
        # 在画面上生效）。此时预期局面是“初始局面经红方一步”可达的，并且
        # 初始局面刚被本局分析过：保留等待状态，否则之后对手回合会被当成
        # 己方回合提交引擎。只有并非本局刚产生的残留状态才清除。
        own_move_in_flight = (
            auto_play_expected_side == 'red'
            and auto_play_expected_board is not None
            and last_analyzed_fen == fen
            and last_analyzed_side == 'red'
            and is_opponent_reply(prepared.get('board'),
                                  auto_play_expected_board, 'black'))
        if own_move_in_flight:
            return
        _mark_variation_new_game()
        changed = (auto_play_expected_fen is not None
                   or last_analyzed_fen != fen)
        auto_play_expected_fen = None
        auto_play_expected_board = None
        auto_play_expected_side = None
        latest_arrow = None
        if changed:
            logger.info("自动下棋：检测到新局初始局面（红方先行，我方执红）")
        return

    _mark_variation_new_game()
    changed = (
        auto_play_expected_fen != fen
        or auto_play_expected_board != prepared.get('board')
        or last_analyzed_fen != fen
        or last_analyzed_side != 'black')
    auto_play_expected_fen = fen
    auto_play_expected_board = [
        row[:] for row in prepared.get('board')]
    auto_play_expected_side = 'black'
    # 初始局面在红方先行时不是我方搜索输入；标记为“已分析”让稳定通过后
    # 进入去重分支，不触发引擎，也不产生虚假的己方确认计数。
    last_analyzed_fen = fen
    last_analyzed_side = 'black'
    latest_arrow = None
    if changed:
        logger.info("自动下棋：检测到新局初始局面（红方先行，等待对手）")


def _auto_play_result_still_current(result: dict):
    """在引擎搜索完成后重新抓帧识别，确认当前棋盘未在搜索期间变化。

    Returns:
        (ok, reason)：ok=False 时调用方必须丢弃本次结果、不得点击，
        并把该帧当作新一轮稳定确认的起点。
    """
    if analyzer is None or emulator_capture is None:
        return False, '分析器或模拟器采集器不可用'
    try:
        fresh_frame = emulator_capture.capture()
    except Exception as exc:
        return False, f'重新截图失败: {exc}'
    if fresh_frame is None:
        return False, '重新截图失败'
    ui_check = _update_ui_state(fresh_frame)
    if ui_check.blocked:
        return False, f'当前界面为{ui_check.label}'
    try:
        fresh = analyzer.prepare_analysis(fresh_frame)
    except Exception as exc:
        return False, f'重新检测失败: {exc}'
    if not fresh:
        return False, '当前画面未检测到棋盘'
    try:
        occluded = int(fresh.get('occluded_count') or 0)
    except (TypeError, ValueError):
        occluded = 1
    if occluded > 0:
        return False, f'当前画面有遮挡（{occluded} 处）'
    try:
        confidence = float(fresh.get('confidence'))
    except (TypeError, ValueError):
        return False, '当前画面置信度无法确认'
    min_confidence = float(analysis_config.get('min_confidence', 0.5))
    if confidence < min_confidence:
        return False, f'当前画面置信度不足（{confidence:.2f} < {min_confidence:.2f}）'
    fresh_fen = fresh.get('fen')
    if fresh_fen != result.get('fen'):
        return False, '棋盘局面已变化'
    if fresh.get('player_side') != result.get('player_side'):
        return False, '当前执子判断已变化'
    if (auto_play_expected_fen is not None
            and fresh_fen == auto_play_expected_fen):
        return False, '当前是己方走子后的确认局面，尚未轮到己方'
    return True, ''


def _maybe_auto_play(result: dict, frame_origin) -> bool:
    """模拟器模式自动下棋：点击推荐走法起点/终点，并在对手回合不重复点击"""
    global auto_play_expected_fen, auto_play_expected_board
    global auto_play_expected_side

    if not analysis_config.get('auto_play', False):
        return False
    if analysis_config.get('source_type') != 'emulator':
        return False
    if not result or result.get('mock') or emulator_capture is None:
        return False
    if frame_origin is None:
        logger.warning("自动下棋：当前帧缺少模拟器窗口坐标，跳过点击")
        return False

    configured_mode = analysis_config.get('emulator_control_mode', 'window')
    capture_mode = getattr(emulator_capture, 'control_mode', 'window')
    if capture_mode != configured_mode:
        logger.warning("自动下棋：采集后端与配置的控制方式不一致，跳过点击")
        return False

    arrow = result.get('arrow')
    if not arrow:
        logger.info("自动下棋：本局没有可点击的目标走法")
        return False

    variation = result.get('variation')
    if (isinstance(variation, dict) and variation.get('triggered')
            and not variation.get('alternative_found')):
        _set_variation_pause_reason(_variation_pause_message(variation))
        logger.info("自动下棋：规则变招没有可安全点击的候选，本轮不点击")
        return False

    fen = result.get('fen')
    if auto_play_expected_fen is not None and fen == auto_play_expected_fen:
        # 己方刚点击后检测到的新局面：现在轮到对手走子，等待下一次局面变化
        logger.info("自动下棋：己方走子已生效，等待对手走子")
        return False

    # 窗口在分析期间移动/最小化时，旧帧坐标已不能代表当前屏幕位置
    get_origin = getattr(emulator_capture, 'get_capture_origin', None)
    if callable(get_origin):
        try:
            current_origin = get_origin()
        except Exception as e:
            logger.debug(f"自动下棋：读取模拟器窗口位置失败: {e}")
            current_origin = None
        if current_origin is None or tuple(current_origin) != tuple(frame_origin):
            logger.warning("自动下棋：模拟器窗口位置已变化或不可用，跳过本次点击")
            return False

    expected_board = board_after_move(
        result.get('board'), result.get('best_move'))
    expected_fen = board_to_fen(expected_board)
    if not expected_fen or expected_board is None:
        logger.warning("自动下棋：无法计算点击后的局面，跳过本次点击")
        return False

    player = auto_player
    if configured_mode == CONTROL_MODE_MUMU_IPC:
        tap = getattr(emulator_capture, 'tap', None)
        if not callable(tap):
            logger.warning("自动下棋：MuMu IPC 尚未连接，跳过本次点击")
            return False
        player = auto_player.with_clicker(tap)

    if not player.play(arrow, frame_origin):
        return False

    auto_play_expected_fen = expected_fen
    auto_play_expected_board = [row[:] for row in expected_board]
    auto_play_expected_side = result.get('player_side')
    _set_variation_pause_reason('')
    history_status = game_history_tracker.record_clicked_move(
        result.get('fen'), result.get('player_side'),
        result.get('best_move'), result.get('board'))
    if history_status.added:
        metrics.count(
            'game_history_move_appended', len(history_status.added))
    elif history_status.reason not in ('duplicate_click', ''):
        logger.warning(
            f"对局历史：未能记录己方点击走法（{history_status.reason}）")
    if history_status.reset:
        metrics.count('game_history_reset')
    if analysis_config.get('variation_enabled', False):
        variation_tracker.record_move(
            result.get('fen'), result.get('player_side'),
            result.get('best_move'), result.get('board'))
        if isinstance(variation, dict) and variation.get('triggered'):
            metrics.count('variation_clicked')
    _maybe_start_ponder(result, expected_board)
    logger.info(
        f"自动下棋：已点击 {result.get('best_move')}，等待对手走子")
    return True


def capture_loop():
    """捕获循环"""
    global stream_processor, emulator_capture, screen_capture, last_preview_signature
    global last_preview_arrow
    global last_board_roi
    
    while running:
        try:
            frame = None
            t_capture = time.perf_counter()
            
            if analysis_config['source_type'] == 'stream':
                wanted_url = analysis_config['source_value']
                # 地址变了就释放旧处理器并新建（R08）
                if (stream_processor is not None
                        and getattr(stream_processor, 'stream_url', None) != wanted_url):
                    try:
                        stream_processor.stop()
                    except Exception as e:
                        logger.warning(f"停止旧视频流处理器失败: {e}")
                    stream_processor = None
                if not stream_processor or not stream_processor.is_running():
                    if wanted_url:
                        stream_processor = RTMPStreamProcessor(wanted_url)
                        stream_processor.start()
                
                if stream_processor and stream_processor.is_running():
                    frame = stream_processor.get_latest_frame()
            
            elif analysis_config['source_type'] == 'emulator':
                wanted_name = analysis_config['source_value'] or 'MuMu'
                # 模拟器名称/窗口标题或控制方式变了就重建采集对象（R08）
                if (emulator_capture is not None
                        and not _emulator_capture_matches_config(
                            emulator_capture, wanted_name)):
                    _close_capture_object(emulator_capture)
                    emulator_capture = None
                if not emulator_capture:
                    # source_value 既可以是模拟器名称，也可以是完整窗口标题
                    emulator_capture = _create_emulator_capture(wanted_name)
                
                frame = emulator_capture.capture()
            
            elif analysis_config['source_type'] == 'screen':
                if not screen_capture:
                    screen_capture = create_screen_capture()
                
                region = parse_region(analysis_config['source_value'])
                if analysis_config['source_value'] and region is None:
                    logger.warning(f"截图区域格式错误: {analysis_config['source_value']}，"
                                   "应为 x,y,width,height，本次改为全屏截图")
                
                frame = screen_capture.capture_window(region=region)
            
            metrics.record('preview_capture', time.perf_counter() - t_capture)

            # 如果有新帧，可以通过socket发送给前端预览
            if frame is not None:
                t_preview_render = time.perf_counter()
                # 帧差分：画面和上一帧几乎一样时不重复编码、推送
                # 已有动态棋盘 ROI 时只比较 ROI 区域（全屏比较时棋盘区域太小的变化会被稀释）
                if last_board_roi is not None:
                    signature = frame_region_signature(frame, last_board_roi)
                else:
                    signature = frame_signature(frame)
                changed, score = is_frame_changed(
                    signature, last_preview_signature,
                    frame_diff_threshold_for(analysis_config))
                # 底图不变但走法箭头更新（或新局清除旧箭头）也必须重画一次
                arrow = latest_arrow
                arrow_changed = arrow is not last_preview_arrow

                if changed or arrow_changed:
                    last_preview_signature = signature
                    last_preview_arrow = arrow

                    # 有推荐走法时，在预览帧上叠加箭头（坐标来自最近一次分析）
                    preview_frame = frame
                    if arrow:
                        annotated = draw_on_original(frame, arrow)
                        if annotated is not None:
                            preview_frame = annotated

                    # 压缩并发送预览
                    small_frame = cv2.resize(preview_frame, (320, 240))
                    _, buffer = cv2.imencode('.jpg', small_frame,
                                             [cv2.IMWRITE_JPEG_QUALITY, 70])
                    img_base64 = base64.b64encode(buffer).decode()

                    socketio.emit('preview', {
                        'image': f"data:image/jpeg;base64,{img_base64}",
                        'timestamp': datetime.now().isoformat()
                    })
                else:
                    logger.debug(f"预览画面无变化，跳过推送（差异 {score:.2f}）")
                metrics.record('preview_render', time.perf_counter() - t_preview_render)
            
            time.sleep(0.5)  # 控制捕获频率
            
        except Exception as e:
            logger.error(f"捕获循环出错: {e}")
            time.sleep(1)

def analysis_loop():
    """分析循环"""
    global latest_result, latest_arrow, last_analyzed_signature, last_board_roi
    global last_analyzed_fen, last_analyzed_side
    global analyzer, _analyzer_rebuild_error, analysis_run_id, analysis_thread_gen
    
    my_thread_gen = analysis_thread_gen
    while running and my_thread_gen == analysis_thread_gen:
        try:
            round_start = time.perf_counter()
            run_id = analysis_run_id
            timings = {}
            use_consensus = uses_temporal_consensus(analysis_config)
            scene_mode = scene_stability_enabled(analysis_config)
            source_type = analysis_config.get('source_type')

            # 获取最新帧
            frame = None
            frame_origin = None
            t_capture = time.perf_counter()
            
            if analysis_config['source_type'] == 'stream' and stream_processor:
                frame = stream_processor.get_latest_frame()
            elif analysis_config['source_type'] == 'emulator' and emulator_capture:
                frame = emulator_capture.capture()
                if frame is not None and analysis_config.get('auto_play', False):
                    get_origin = getattr(emulator_capture, 'get_capture_origin', None)
                    if callable(get_origin):
                        try:
                            frame_origin = get_origin()
                        except Exception as e:
                            logger.debug(f"读取模拟器窗口原点失败: {e}")
            elif analysis_config['source_type'] == 'screen' and screen_capture:
                # 区域格式非法时返回 None，按全屏截图
                frame = screen_capture.capture_window(
                    region=parse_region(analysis_config['source_value']))
            timings['capture'] = time.perf_counter() - t_capture
            
            # 配置更新后 analyzer 会被清空；仍在运行时按新配置自动重建，
            # 避免“仍显示运行中但后续帧不再分析、再次开始又提示已在运行”(R06)
            if analyzer is None and running:
                analyzer, rebuild_error = get_analyzer()
                if rebuild_error:
                    if rebuild_error != _analyzer_rebuild_error:
                        logger.warning(f"分析器重建失败，等待配置修正: {rebuild_error}")
                    _analyzer_rebuild_error = rebuild_error
                else:
                    _analyzer_rebuild_error = None
                    last_board_roi = None
                    last_analyzed_signature = None
                    last_analyzed_fen = None
                    last_analyzed_side = None
                    frame_gate.reset()
                    logger.info("分析器已按新配置重建，继续分析")
            
            # 分析帧
            if frame is not None and analyzer:
                t_ui = time.perf_counter()
                ui_decision = _update_ui_state(frame)
                timings['ui_guard'] = time.perf_counter() - t_ui
                if ui_decision.blocked:
                    # 结算/阻塞界面不能送引擎或自动点击；清空跟踪/箭头，
                    # 等画面恢复对局后再重新累计稳定帧。
                    metrics.count('ui_guard_blocked')
                    _cancel_engine_ponder()
                    frame_gate.reset()
                    last_board_roi = None
                    last_analyzed_signature = None
                    latest_arrow = None
                    frame = None

            if frame is not None and analyzer:
                threshold = frame_diff_threshold_for(analysis_config)
                if use_consensus:
                    # RTMP/眼镜短窗融合需要连续采样：静态棋盘也必须进入窗口，
                    # 因此不按帧差跳过，避免 10Hz 样本被整段跳过。
                    change = None
                else:
                    t_diff = time.perf_counter()
                    change = check_frame_change(
                        frame, last_board_roi, last_analyzed_signature,
                        threshold, metrics)
                    timings['diff'] = time.perf_counter() - t_diff

                freeze_on_unchanged = (scene_mode and source_type == 'emulator')
                if change is not None and not change.changed:
                    if not freeze_on_unchanged:
                        frame_gate.reset()
                    logger.info(
                        f"画面无变化，跳过（ROI 差异 {change.score:.2f} < 阈值 {threshold:g}）")
                else:
                    metrics.count('detect_calls')
                    prepared = analyzer.prepare_analysis(frame)

                    if prepared:
                        inner = prepared.get('timings') or {}
                        timings['detect'] = float(inner.get('detect', 0.0))
                        timings['recognize'] = float(inner.get('recognize', 0.0))

                        # 上一盘结算页可能留下预期局面；检测到标准开局局面时
                        # 必须立即复位，否则新一局会被“等待对手”状态整盘锁死。
                        _sync_auto_play_for_new_game(prepared)

                        auto_expected_fen = None
                        auto_expected_board = None
                        auto_expected_side = None
                        if (analysis_config.get('auto_play', False)
                                and analysis_config.get('source_type') == 'emulator'):
                            auto_expected_fen = auto_play_expected_fen
                            auto_expected_board = auto_play_expected_board
                            auto_expected_side = auto_play_expected_side
                        if use_consensus:
                            decision = evaluate_stream_consensus(
                                prepared, gate=frame_gate,
                                last_fen=last_analyzed_fen,
                                last_side=last_analyzed_side,
                                metrics=metrics,
                                sample_time=time.monotonic(),
                                can_submit=lambda: (
                                    run_id == analysis_run_id and running))
                        else:
                            decision = evaluate_prepared(
                                prepared, gate=frame_gate,
                                last_fen=last_analyzed_fen,
                                last_side=last_analyzed_side,
                                min_confidence=analysis_config.get(
                                    'min_confidence', 0.5),
                                metrics=metrics,
                                can_submit=lambda: (
                                    run_id == analysis_run_id and running),
                                auto_expected_fen=auto_expected_fen,
                                auto_expected_board=auto_expected_board,
                                auto_expected_side=auto_expected_side)
                        action = decision.action
                        if (use_consensus and action == 'submit'
                                and decision.board is not None):
                            # 引擎必须分析短窗确认后的融合棋盘，而不是可能
                            # 仍有单个错误棋子的当前帧。
                            prepared = consensus_prepared(prepared, decision)

                        if action in ('rejected_occluded', 'rejected_confidence'):
                            logger.info(f"稳定帧闸门: 拒识（{decision.reason}）")
                        elif action == 'rejected_invalid':
                            logger.info(
                                f"稳定帧闸门: 拒识（FEN 非法: {decision.reason}）")
                        elif action == 'stale':
                            # 已停止 / 重启 / 改配置：本帧作废，不更新闸门、不提交引擎
                            logger.debug("分析轮次已变化，丢弃过期帧")
                        else:
                            # 新局面/新执子：旧结果的箭头坐标已失效，先摘掉旧箭头，
                            # 避免新棋盘画面继续叠加上一局走法；新结果返回后再显示（R14）。
                            if (decision.fen is not None
                                    and (decision.fen != last_analyzed_fen
                                         or decision.side != last_analyzed_side)):
                                latest_arrow = None

                            if action == 'waiting':
                                if use_consensus:
                                    # 头动/平移时继续跟踪棋盘，预览与后续采样
                                    # 不依赖旧位置；等待期间保持已有箭头。
                                    last_board_roi, last_analyzed_signature = (
                                        board_tracking_from_prepared(
                                            frame, prepared))
                                    logger.info(
                                        f"稳定确认: {decision.reason}")
                                else:
                                    logger.info(
                                        "稳定帧闸门: 等待 FEN 连续一致 "
                                        f"({decision.streak}/"
                                        f"{frame_gate.stable_frames})")
                            elif action == 'dedup':
                                # 棋盘可能已平移但局面未变：位置与签名必须独立于
                                # 引擎结果更新，否则 ROI 会停留在旧位置（R13）。
                                last_board_roi, last_analyzed_signature = (
                                    board_tracking_from_prepared(frame, prepared))
                                reproject = getattr(analyzer, 'reproject_arrow', None)
                                if latest_arrow is not None and callable(reproject):
                                    new_arrow = reproject(latest_arrow, prepared)
                                    latest_arrow = new_arrow
                                    if latest_result is not None:
                                        latest_result['arrow'] = new_arrow
                                logger.info(
                                    f"FEN 未变化，跳过重复引擎提交（{decision.fen}）")
                            elif action == 'auto_own_move':
                                # 己方点击后的预期局面已经过稳定帧闸门确认，
                                # 此时轮到对手走子：更新去重键但不提交引擎。
                                last_board_roi, last_analyzed_signature = (
                                    board_tracking_from_prepared(frame, prepared))
                                last_analyzed_fen = decision.fen
                                last_analyzed_side = decision.side
                                latest_arrow = None
                                if (analysis_config.get('auto_play', False)
                                        and analysis_config.get('source_type')
                                        == 'emulator'):
                                    history_side = opponent_side(decision.side)
                                    if history_side is not None:
                                        _sync_game_history(
                                            decision.fen, history_side,
                                            prepared.get('board'))
                                logger.info(
                                    "自动下棋：己方走子已生效，跳过引擎搜索，等待对手走子")
                            elif action == 'auto_transient':
                                # 等待对手期间既不是己方确认局面，也不是对手
                                # 走一步后的新局：属于动画中间帧/误识别，不能搜索。
                                last_board_roi, last_analyzed_signature = (
                                    board_tracking_from_prepared(frame, prepared))
                                logger.info(
                                    "自动下棋：等待对手走子，忽略未确认的过渡局面")
                            elif action == 'submit':
                                # 有效稳定棋盘先更新 ROI/签名，不等待引擎结果
                                last_board_roi, last_analyzed_signature = (
                                    board_tracking_from_prepared(frame, prepared))

                                history_kwargs = {}
                                if (analysis_config.get('auto_play', False)
                                        and analysis_config.get('source_type')
                                        == 'emulator'):
                                    _sync_game_history(
                                        decision.fen, decision.side,
                                        prepared.get('board'))
                                    history_snapshot = (
                                        game_history_tracker.engine_history(
                                            decision.fen, decision.side))
                                    if history_snapshot:
                                        history_kwargs['move_history'] = (
                                            history_snapshot)
                                        metrics.count('game_history_used')
                                        logger.info(
                                            "对局历史：引擎将携带 "
                                            f"{len(history_snapshot['moves'])} 步"
                                            "完整走子历史")

                                def _progress(info, _run_id=run_id):
                                    # 搜索中途被停止/重启/改配置：不再推送过期进度
                                    if _run_id == analysis_run_id and running:
                                        _emit_engine_progress(info)

                                variation_kwargs = {}
                                variation_kwargs.update(history_kwargs)
                                if (analysis_config.get('ponder_enabled', False)
                                        and analysis_config.get('auto_play', False)
                                        and analysis_config.get('source_type')
                                        == 'emulator'):
                                    variation_kwargs['allow_ponder_claim'] = True
                                if (analysis_config.get('variation_enabled', False)
                                        and analysis_config.get('auto_play', False)
                                        and analysis_config.get('source_type') == 'emulator'):
                                    variation_plan = variation_tracker.begin_position(
                                        decision.fen, decision.side,
                                        analysis_config.get('variation_threshold', 4),
                                        prepared.get('board'))
                                    if variation_plan.history_reset:
                                        metrics.count('variation_history_reset')
                                        logger.info(
                                            "变招：局面回到上一次决策位置（疑为悔棋），"
                                            "已清空局面历史")
                                    if variation_plan.should_vary:
                                        metrics.count('variation_triggered')
                                        logger.info(
                                            f"规则变招：同一局面第 "
                                            f"{variation_plan.occurrence} 次出现，"
                                            f"检测到己方单方长将循环"
                                            f"（周期 {variation_plan.cycle_length} 步），"
                                            "请求不继续将军的候选")
                                        variation_kwargs.update({
                                            'multipv': DEFAULT_VARIATION_MULTIPV,
                                            'rule_variation': 'long_check',
                                            'max_score_loss_cp': (
                                                analysis_config.get(
                                                    'variation_max_score_loss',
                                                    100)),
                                        })
                                    elif (variation_plan.new_arrival
                                          and variation_plan.reason
                                          == 'not_long_check'):
                                        logger.info(
                                            "规则变招：检测到重复局面，但未构成"
                                            "己方单方长将，保持引擎最佳着")

                                result = analyzer.finish_analysis(
                                    prepared, analysis_config['think_time'],
                                    progress_callback=_progress,
                                    **variation_kwargs)

                                if result and run_id == analysis_run_id and running:
                                    inner = result.get('timings') or {}
                                    timings['engine'] = float(inner.get('engine', 0.0))
                                    if result.get('ponder_hit'):
                                        metrics.count('ponder_hits')

                                    variation_result = (
                                        result.get('variation')
                                        if isinstance(result, dict) else None)
                                    if (isinstance(variation_result, dict)
                                            and variation_result.get('triggered')):
                                        if variation_result.get('alternative_found'):
                                            metrics.count('variation_alternative_chosen')
                                            _set_variation_pause_reason('')
                                        else:
                                            metrics.count('variation_no_alternative')
                                            _set_variation_pause_reason(
                                                _variation_pause_message(
                                                    variation_result))

                                    auto_result_stale = False
                                    if _auto_result_needs_fresh_check(result):
                                        t_verify = time.perf_counter()
                                        fresh_ok, fresh_reason = (
                                            _auto_play_result_still_current(result))
                                        timings['auto_verify'] = (
                                            time.perf_counter() - t_verify)
                                        if not fresh_ok:
                                            auto_result_stale = True
                                            metrics.count(
                                                'auto_stale_result_discarded')
                                            frame_gate.reset()
                                            logger.info(
                                                "自动下棋：搜索完成时棋盘已变化或"
                                                f"无法确认（{fresh_reason}），"
                                                "丢弃本次过期推荐且不点击")

                                    if not auto_result_stale:
                                        t_render = time.perf_counter()
                                        last_analyzed_fen = result.get(
                                            'fen', decision.fen)
                                        last_analyzed_side = result.get(
                                            'player_side',
                                            prepared.get('player_side'))
                                        latest_result = result
                                        latest_arrow = result.get('arrow')

                                        # 只推送文本信息，图像单独走 /api/result
                                        socketio.emit(
                                            'analysis_result',
                                            serialize_result(result))
                                        timings['render'] = (
                                            time.perf_counter() - t_render)
                                        if (analysis_config.get('auto_play', False)
                                                and analysis_config.get('source_type') == 'emulator'):
                                            t_auto = time.perf_counter()
                                            try:
                                                _maybe_auto_play(
                                                    result, frame_origin)
                                            except Exception as e:
                                                logger.warning(
                                                    f"自动下棋执行失败: {e}")
                                            timings['auto_play'] = (
                                                time.perf_counter() - t_auto)
                                elif run_id == analysis_run_id and running:
                                    metrics.count('engine_failures')
                    else:
                        if use_consensus:
                            # 短时遮挡/检测失败不清空短窗历史，样本会按窗口
                            # 自然过期；恢复后可直接复用窗口内剩余证据。
                            logger.info(
                                "检测失败，保留短窗样本直至窗口过期")
                        else:
                            # 检测明确失败（prepare_analysis 返回 None）：本帧
                            # 不属于连续稳定序列，清空此前累计计数（R11）。
                            frame_gate.reset()
                            logger.info("检测失败，稳定帧计数已重置")

            timings['total'] = time.perf_counter() - round_start
            _record_round_timings(timings)
            
            # 按固定开始节拍等待，扣除本轮处理耗时，避免实际周期被处理时间拉长
            elapsed = time.perf_counter() - round_start
            time.sleep(max(
                0.0, analysis_interval_for_config(analysis_config) - elapsed))
            
        except Exception as e:
            logger.error(f"分析循环出错: {e}")
            time.sleep(1)

# 初始化
def init_app(config=None, config_file_path=None, port: int = 5000, tunnel=None):
    """初始化应用
    
    Args:
        config: 由 main.py 传入的配置（已合并命令行参数），为空时读配置文件
        config_file_path: 配置文件路径，Web 保存设置时写回该文件
        port: Web 服务监听端口，内网穿透转发到该端口
        tunnel: main.py 启动的内网穿透管理器，用于与 Web 端共享状态
        
    Returns:
        dict: 初始化后的配置
    """
    global analysis_config, config_file, tunnel_manager, web_port, frame_gate
    global ui_state_detector
    
    config_file = config_file_path
    analysis_config = normalize_config(config) if config else load_config(config_file_path)
    frame_gate = build_stability_gate(analysis_config)
    ui_state_detector = UiStateDetector()
    _reset_ui_state()
    _reset_variation_state()
    
    web_port = int(port or 5000)
    if tunnel is not None:
        tunnel_manager = tunnel
    
    project_root = Path(__file__).parent.parent
    
    # 用户信息保存在配置文件同目录的 users.json 中
    user_manager.set_max_users(analysis_config.get('max_users', 5))
    if config_file_path:
        user_manager.users_file = Path(config_file_path).with_name('users.json')
    else:
        user_manager.users_file = project_root / 'config' / 'users.json'
    
    user_manager.load()
    
    # 首次运行（没有用户文件）时创建默认用户
    if not user_manager.users:
        user_manager.add_user('admin', 'admin123')
        user_manager.add_user('guest', 'guest123')
        logger.info("已创建默认用户: admin / admin123, guest / guest123")
    
    # 未配置引擎时，尝试使用 Pikafish 子模块中的默认位置
    if not analysis_config['engine_path']:
        candidate = project_root / 'Pikafish' / 'src' / 'pikafish.exe'
        if candidate.exists():
            analysis_config['engine_path'] = str(candidate)
            logger.info(f"使用默认引擎路径: {candidate}")
        else:
            logger.warning("未找到默认Pikafish引擎，请在设置页配置引擎路径")
    
    # 相对路径的模型文件按项目根目录解析
    for key in ('pose_model_path', 'classifier_model_path'):
        path = Path(analysis_config[key])
        if str(path) and not path.is_absolute() and not path.exists():
            candidate = project_root / path
            if candidate.exists():
                analysis_config[key] = str(candidate)
    
    for problem in check_config(analysis_config):
        logger.warning(f"配置检查: {problem}")
    
    # 子模块未初始化时给出明确提示，而不是偷偷创建空文件
    submodule_root = project_root / 'Chinese_Chess_Recognition'
    if not (submodule_root / 'core' / 'chessboard_detector.py').exists():
        logger.warning("检测器子模块未初始化，棋盘识别将退化为模拟数据，"
                       "请执行: git submodule update --init --recursive")
    
    logger.info("应用初始化完成")
    logger.info(f"用户数量: {len(user_manager.users)}/{user_manager.max_users}"
                f"（用户文件: {user_manager.users_file}）")
    
    return analysis_config

# 启动应用
if __name__ == '__main__':
    init_app()
    start_warmup_in_background()
    
    # 启动Web服务器
    socketio.run(app, host='0.0.0.0', port=5000, debug=True)
