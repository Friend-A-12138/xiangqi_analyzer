"""
中国象棋AI分析核心模块
整合棋盘检测和Pikafish引擎分析
"""

import cv2
import numpy as np
import queue
import subprocess
import os
import re
import threading
import sys
from pathlib import Path
from typing import Tuple, List, Optional, Dict
import time
import logging
from datetime import datetime
from .chess_validator import ChessboardValidator, CATEGORY_MAP, CATEGORY_MAP_REVERSE
from .board_view import build_board_view
from .board_render import (board_cell_size, board_point, original_cell_size,
                           to_original)
from .onnx_runtime import CPU_PROVIDER, configure_onnx_runtime
from .metrics import metrics
from .side_inference import (AUTO_WINDOW, SideStabilizer,
                             infer_user_side_from_geometry)
from .xiangqi_notation import move_to_chinese, square_to_rowcol
from .variation import (DEFAULT_VARIATION_MAX_SCORE_LOSS_CP,
                        filter_long_check_candidates)
from .game_history import replay_history

# 配置日志
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

project_root = Path(__file__).parent.parent
core_package_path = project_root / "Chinese_Chess_Recognition"

_UCI_MOVE_RE = re.compile(r'^[a-i][0-9][a-i][0-9]$')


def build_position_command(fen: str, engine_turn: str,
                           move_history: Optional[dict] = None):
    """构造 Pikafish 的 UCI position 命令并验证完整历史。

    Returns:
        tuple: (命令字符串, 是否使用历史, 历史步数, 回退原因或 None)
    """
    plain = (f"position fen {fen} {engine_turn} - - 0 1", False, 0, None)
    if not isinstance(move_history, dict):
        return plain
    base_fen = move_history.get('base_fen')
    base_side = move_history.get('base_side')
    moves = move_history.get('moves')
    if (not isinstance(base_fen, str) or not base_fen.strip()
            or not isinstance(base_side, str)
            or not isinstance(moves, (list, tuple)) or not moves
            or not all(isinstance(move, str) and _UCI_MOVE_RE.match(move)
                       for move in moves)):
        return plain[0], False, 0, 'invalid_history_format'
    replayed = replay_history(base_fen, base_side, moves)
    if replayed is None:
        return plain[0], False, 0, 'history_replay_failed'
    replayed_fen, replayed_side, _ = replayed
    replayed_turn = {'red': 'w', 'black': 'b'}.get(replayed_side)
    if replayed_turn != engine_turn:
        return plain[0], False, 0, 'history_side_mismatch'
    if replayed_fen != fen:
        return plain[0], False, 0, 'history_position_mismatch'
    side_token = {'w': 'w', 'b': 'b', 'red': 'w', 'black': 'b'}.get(
        base_side.strip().lower())
    if side_token is None:
        return plain[0], False, 0, 'history_base_side_invalid'
    command = (
        f"position fen {base_fen.strip().split()[0]} {side_token} - - 0 1 "
        f"moves {' '.join(moves)}"
    )
    return command, True, len(moves), None

# 将 Chinese_Chess_Recognition 添加到 sys.path，使其内部的绝对导入能工作
if str(core_package_path) not in sys.path:
    sys.path.insert(0, str(core_package_path))


def parse_time_info(time_info) -> float:
    """把检测器返回的耗时描述解析为秒数

    Args:
        time_info: 检测器返回的耗时，可能是数字或"推理用时: 0.45s"这类字符串

    Returns:
        float: 耗时秒数，无法解析时返回 0.0
    """
    if isinstance(time_info, (int, float)):
        return float(time_info)

    match = re.search(r'(\d+(?:\.\d+)?)', str(time_info or ''))
    return float(match.group(1)) if match else 0.0


def parse_uci_info(line: str) -> Optional[Dict]:
    """解析一行 UCI info 输出，提取 depth/score/pv/nodes 等字段

    Args:
        line: 引擎输出的一行（如 "info depth 12 score cp 35 pv h2e2 ..."）

    Returns:
        dict: 解析出的字段；非 info 行或无有效字段时返回 None
    """
    if not isinstance(line, str) or not line.startswith('info'):
        return None
    if line.startswith('info string'):
        return None

    parts = line.split()
    info: Dict = {}
    try:
        if 'depth' in parts:
            info['depth'] = int(parts[parts.index('depth') + 1])
        if 'seldepth' in parts:
            info['seldepth'] = int(parts[parts.index('seldepth') + 1])
        if 'multipv' in parts:
            info['multipv'] = int(parts[parts.index('multipv') + 1])

        if 'score' in parts:
            idx = parts.index('score')
            kind = parts[idx + 1] if idx + 1 < len(parts) else ''
            if kind == 'cp' and idx + 2 < len(parts):
                cp = int(parts[idx + 2])
                info['score_cp'] = cp
                info['score'] = cp / 100.0
            elif kind == 'mate' and idx + 2 < len(parts):
                mate = int(parts[idx + 2])
                info['mate'] = mate
                info['score'] = f'MateIn{mate}'

        if 'pv' in parts:
            pv = parts[parts.index('pv') + 1:]
            if pv:
                info['pv'] = pv
                info['move'] = pv[0]

        for key in ('nodes', 'nps', 'time', 'hashfull'):
            if key in parts and key not in info:
                info[key] = int(parts[parts.index(key) + 1])
    except (ValueError, IndexError):
        return info or None

    return info or None

# 现在可以安全导入
try:
    from core.chessboard_detector import ChessboardDetector as OriginalDetector
    from core.helper_4_kpt import extract_chessboard
    CORE_AVAILABLE = True
except Exception as e:
    CORE_AVAILABLE = False
    logger.error(f"导入失败: {e}")
    logger.exception("详细堆栈信息:")


def _history_fingerprint(move_history) -> Optional[tuple]:
    """历史比较用的稳定指纹；与 UCI 命令使用同一组关键字段。"""
    if not isinstance(move_history, dict):
        return None
    moves = move_history.get('moves')
    if not isinstance(moves, (list, tuple)):
        return None
    return (
        move_history.get('base_fen'),
        move_history.get('base_side'),
        tuple(moves),
    )


class _PonderSession:
    """一次后台 ponder；worker 在独立线程中持有引擎请求锁。"""

    def __init__(self, key, fen, think_time, side, move_history, max_seconds):
        self.key = key
        self.fen = fen
        self.think_time = int(think_time)
        self.side = side
        self.move_history = move_history
        self.max_seconds = float(max_seconds)
        self.started = threading.Event()
        self.done = threading.Event()
        self.cancel_requested = False
        self.expired = False
        self.result = None
        self.thread = None
        self.timer = None


class PikafishEngine:
    """Pikafish引擎封装类，支持UCI协议交互"""

    def __init__(self, engine_path: str, timeout: int = 10,
                 uci_options: Optional[Dict[str, object]] = None):
        """
        初始化引擎

        Args:
            engine_path: pikafish.exe的完整路径
            timeout: 引擎响应超时时间（秒）
            uci_options: 启动后要下发的 UCI 选项，如 {"Threads": 14, "Hash": 512}
        """
        self.engine_path = Path(engine_path)
        if not self.engine_path.exists():
            raise FileNotFoundError(f"找不到Pikafish引擎: {engine_path}")

        self.timeout = timeout
        self.uci_options = dict(uci_options or {})
        # 同一引擎进程的 UCI 交互必须串行：实时搜索、上传搜索和 quit
        # 不能交叉写 position/go 或争抢同一份 stdout。
        self._request_lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._ponder_mutex = threading.RLock()
        self._ponder_session = None
        self.process = None
        self._output_queue = None
        self._reader_thread = None
        self.crash_count = 0  # 新增：追踪连续崩溃次数
        self._start_engine()

    def _start_engine(self, retry_count: int = 0):
        """
        启动引擎进程，带重试机制

        Args:
            retry_count: 当前重试次数
        """
        # 如果进程已存在，先清理
        if self.process and self.process.poll() is None:
            self.process.terminate()
            time.sleep(0.5)

        try:
            # Windows下需要设置creationflags
            creation_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            self._active_multipv = 1

            self.process = subprocess.Popen(
                [str(self.engine_path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                creationflags=creation_flags
            )

            # UCI 的 readline 不可中断：用独立读取线程把 stdout 行放入队列，
            # 请求线程只做带超时的队列读取，才能在引擎沉默时按期返回。
            self._start_reader()

            # 初始化UCI
            self._send_command("uci")
            self._wait_for_response("uciok")

            # 下发引擎选项（线程数/哈希等），提升搜索速度
            for name, value in self.uci_options.items():
                self._send_command(f"setoption name {name} value {value}")
            if self.uci_options:
                logger.info(f"引擎选项已设置: {self.uci_options}")

            # 设置中国象棋变体
            self._send_command("setoption name UCI_Variant value xiangqi")

            # 重置崩溃计数
            self.crash_count = 0
            logger.info("✅ Pikafish引擎启动成功")

        except Exception as e:
            if retry_count < 3:
                logger.error(f"引擎启动失败 (重试 {retry_count + 1}/3): {e}")
                time.sleep(1)
                self._start_engine(retry_count + 1)
            else:
                raise RuntimeError(f"引擎启动失败: {e}")

    def _start_reader(self):
        """为当前进程启动独立 stdout 读取线程，行放入有界内存的队列"""
        process = self.process
        output = queue.Queue()
        self._output_queue = output

        def _reader():
            try:
                while True:
                    line = process.stdout.readline()
                    if line == '':
                        # readline 返回空串表示管道 EOF（真实进程退出/关闭）。
                        break
                    output.put(line)
            except Exception as e:
                logger.debug(f"引擎读取线程异常: {e}")
            finally:
                output.put(None)

        thread = threading.Thread(
            target=_reader, name='pikafish-stdout-reader', daemon=True)
        self._reader_thread = thread
        thread.start()

    def _next_output_line(self, timeout: float) -> Optional[str]:
        """带超时读取下一行；超时抛 TimeoutError，EOF 返回 None"""
        output = self._output_queue
        if output is None:
            raise RuntimeError("引擎读取队列不可用")
        try:
            return output.get(timeout=max(0.0, timeout))
        except queue.Empty as e:
            raise TimeoutError("引擎响应超时") from e

    def _discard_engine(self):
        """强制丢弃当前进程及其输出队列，后续请求会启动全新进程"""
        process = self.process
        if process is not None:
            try:
                if process.poll() is None:
                    process.terminate()
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
        self.process = None
        self._output_queue = None
        self._reader_thread = None

    def _stop_search_after_timeout(self):
        """搜索超时后发送 stop；迟到输出由下一次 isready 握手丢弃/隔离"""
        process = self.process
        if process is None or process.poll() is not None:
            self._discard_engine()
            return
        try:
            process.stdin.write("stop\n")
            process.stdin.flush()
            logger.info("引擎搜索超时，已发送 stop；迟到响应将在下次握手时丢弃")
        except Exception as e:
            logger.debug(f"超时后发送 stop 失败: {e}")
            self._discard_engine()

    def _ensure_engine_alive(self):
        """确保引擎存活，否则自动重启"""
        if self.process is None or self.process.poll() is not None:
            logger.warning("检测到引擎进程异常，尝试自动重启...")
            try:
                self._start_engine()
            except Exception as e:
                logger.error(f"自动重启失败: {e}")
                raise RuntimeError("引擎无法恢复")

    def _send_command(self, command: str):
        """发送命令到引擎，增加崩溃检测"""
        # 先确保引擎存活
        self._ensure_engine_alive()

        if self.process and self.process.poll() is None:
            with self._stdin_lock:
                self.process.stdin.write(command + "\n")
                self.process.stdin.flush()
        else:
            # 引擎已死，标记崩溃
            self.crash_count += 1
            raise RuntimeError("引擎进程已终止")

    def _send_uci_control(self, command: str) -> bool:
        """搜索线程在读取输出时，从其他线程发送 stop/ponderhit 等控制命令。"""
        process = self.process
        if process is None or process.poll() is not None:
            return False
        try:
            with self._stdin_lock:
                process.stdin.write(command + "\n")
                process.stdin.flush()
            return True
        except Exception as exc:
            logger.debug(f"发送 UCI 控制命令失败 {command!r}: {exc}")
            return False

    def _wait_for_response(self, target: str = None, max_time: float = None) -> List[str]:
        """
        等待引擎响应，增加崩溃检测和计数

        Args:
            target: 等待特定响应字符串
            max_time: 最大等待时间

        Returns:
            响应行列表
        """
        if max_time is None:
            max_time = self.timeout

        deadline = time.monotonic() + max_time
        responses = []

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"引擎响应超时（{max_time}秒）")
            # 检查进程是否存活
            if self.process is None or self.process.poll() is not None:
                self.crash_count += 1  # 检测到崩溃，计数+1
                raise RuntimeError("引擎进程意外终止")

            try:
                raw = self._next_output_line(remaining)
            except TimeoutError:
                raise TimeoutError(f"引擎响应超时（{max_time}秒）")
            if raw is None:
                self.crash_count += 1
                raise RuntimeError("引擎进程意外终止")
            line = raw.strip()
            if line:
                responses.append(line)
                if target and target in line:
                    # 成功返回，重置崩溃计数
                    self.crash_count = 0
                    return responses

    def get_best_move(self, fen: str, think_time: int = 8000, depth: int = None,
                      side_to_move: str = None, progress_callback=None,
                      multipv: int = 1, move_history: Optional[dict] = None,
                      allow_ponder_claim: bool = False) -> dict:
        """
        获取最佳走法，增加健壮性处理

        从 isready、position、go 到读完 bestmove 的整次 UCI 交互在
        同一进程锁内完成。实时分析与上传并发时，后一请求必须等待
        前一请求结束，避免指令和响应交错导致结果互换。

        Args:
            fen: FEN格式棋盘字符串（不含轮到哪方，需要手动添加）
            think_time: 思考时间（毫秒）
            depth: 搜索深度（可选，如果设置则覆盖think_time）
            side_to_move: 走子方 ('w'红 / 'b'黑)，为 None 时自动推断
            progress_callback: 可选回调，引擎搜索中每收到有效的 info
                （depth/score/pv）就调用一次，参数为解析后的字典
            multipv: 需要引擎返回的候选数量（默认 1，仅自动下棋变招时 >1）
            move_history: 可选的完整对局历史（base_fen/base_side/moves），
                经回放校验确实等于当前棋盘后才发送给引擎。
            allow_ponder_claim: 若当前后台 ponder 与本次请求完全匹配，则发送
                ponderhit 并复用该搜索；不匹配或未开启时取消 ponder 后正常搜索。

        Returns:
            dict: 包含best_move, score, pv等信息
        """
        if allow_ponder_claim:
            claimed = self._claim_ponder(
                fen, think_time=think_time, depth=depth,
                side_to_move=side_to_move, multipv=multipv,
                move_history=move_history)
            if claimed is not None:
                return claimed
        else:
            self.cancel_ponder()

        with self._request_lock:
            return self._get_best_move_locked(
                fen, think_time=think_time, depth=depth,
                side_to_move=side_to_move,
                progress_callback=progress_callback, multipv=multipv,
                move_history=move_history)

    def _get_best_move_locked(self, fen: str, think_time: int = 8000,
                              depth: int = None, side_to_move: str = None,
                              progress_callback=None, multipv: int = 1,
                              move_history: Optional[dict] = None,
                              ponder: bool = False,
                              on_search_started=None,
                              wait_time_override: Optional[float] = None) -> dict:
        search_started = False
        try:
            try:
                multi = max(1, min(10, int(multipv or 1)))
            except (TypeError, ValueError):
                multi = 1
            # 调用前确保引擎存活
            self._ensure_engine_alive()

            # 降级策略：如果连续崩溃超过2次，限制搜索强度
            if self.crash_count > 2:
                logger.warning(f"引擎不稳定（崩溃{self.crash_count}次），启用降级模式")
                if depth is None:
                    depth = 12  # 限制搜索深度
                think_time = min(think_time, 10000)  # 限制最大思考时间

            if ponder:
                # Ponder 选项由引擎用来进入后台思考模式；正常搜索不会发送
                # go ponder，因此不会因为此选项自动改变正常搜索行为。
                self._send_command("setoption name Ponder value true")

            # 清除之前的搜索状态
            if getattr(self, '_active_multipv', 1) != multi:
                self._send_command(f"setoption name MultiPV value {multi}")
                self._active_multipv = multi
            self._send_command("isready")
            self._wait_for_response("readyok")

            engine_turn = side_to_move if side_to_move in ('w', 'b') \
                else self._infer_side_to_move(fen)
            logger.info(f"引擎按{'红' if engine_turn == 'w' else '黑'}方走子分析")

            position_command, history_used, history_plies, history_fallback = (
                build_position_command(fen, engine_turn, move_history))
            if move_history is not None and not history_used:
                logger.warning(
                    f"引擎完整历史未通过校验，回退到当前 FEN: "
                    f"{history_fallback}")
            self._send_command(position_command)

            # 开始搜索
            if ponder:
                go_command = f"go ponder movetime {think_time}"
            elif depth:
                go_command = f"go depth {depth}"
            else:
                go_command = f"go movetime {think_time}"

            self._send_command(go_command)
            search_started = True
            if on_search_started is not None:
                try:
                    on_search_started()
                except Exception as cb_error:
                    logger.debug(f"on_search_started 回调异常: {cb_error}")

            # 接收输出，增加超时缓冲；边读边解析 UCI info 做渐进输出
            wait_time = (
                float(wait_time_override)
                if wait_time_override is not None
                else (max(0, think_time) / 1000) + self.timeout)
            responses = []
            pv_line = []
            candidate_info: Dict[int, dict] = {}
            deadline = time.monotonic() + wait_time
            got_bestmove = False

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"引擎响应超时（{wait_time}秒）")
                if self.process is None or self.process.poll() is not None:
                    self.crash_count += 1
                    raise RuntimeError("引擎进程意外终止")

                try:
                    raw = self._next_output_line(remaining)
                except TimeoutError:
                    raise TimeoutError(f"引擎响应超时（{wait_time}秒）")
                if raw is None:
                    self.crash_count += 1
                    raise RuntimeError("引擎进程意外终止")
                line = raw.strip()
                if not line:
                    continue
                responses.append(line)

                if line.startswith("info"):
                    parsed = parse_uci_info(line)
                    if parsed:
                        if parsed.get("pv"):
                            pv_line = parsed["pv"]
                        if parsed.get("move"):
                            candidate_index = (
                                parsed.get("multipv", 1) if multi > 1 else 1)
                            candidate_info[int(candidate_index)] = dict(parsed)
                        if progress_callback is not None and (
                                "depth" in parsed or "score" in parsed):
                            try:
                                progress_callback(parsed)
                            except Exception as cb_error:
                                logger.debug(f"progress_callback 异常: {cb_error}")

                if "bestmove" in line:
                    got_bestmove = True
                    break

            if not got_bestmove:
                raise TimeoutError(f"引擎响应超时（{wait_time}秒）")

            self.crash_count = 0

            # 解析最佳走法
            best_move = None
            score = None
            ponder_move = None

            for line in responses:
                if line.startswith("info") and "score" in line:
                    parts = line.split()
                    if "cp" in parts:
                        score_idx = parts.index("cp") + 1
                        score = int(parts[score_idx]) / 100
                    elif "mate" in parts:
                        score_idx = parts.index("mate") + 1
                        score = f"MateIn{parts[score_idx]}"

                if line.startswith("bestmove"):
                    parts = line.split()
                    if len(parts) >= 2:
                        best_move = parts[1]
                        if best_move in ["(none)", "NULL"]:
                            best_move = None
                        if "ponder" in parts:
                            index = parts.index("ponder")
                            if index + 1 < len(parts):
                                predicted = parts[index + 1]
                                if _UCI_MOVE_RE.match(predicted):
                                    ponder_move = predicted

            candidates = []
            if multi > 1:
                for index in sorted(candidate_info):
                    parsed = candidate_info[index]
                    move = parsed.get('move')
                    if not move:
                        continue
                    candidates.append({
                        'move': move,
                        'score': parsed.get('score'),
                        'pv': list(parsed.get('pv') or []),
                        'multipv': index,
                        'depth': parsed.get('depth'),
                    })
                if best_move:
                    existing = next(
                        (item for item in candidates
                         if item.get('move') == best_move), None)
                    if existing is None:
                        existing = {
                            'move': best_move,
                            'score': score,
                            'pv': list(pv_line or []),
                            'multipv': 1,
                            'depth': None,
                        }
                        candidates.insert(0, existing)
                    elif candidates[0].get('move') != best_move:
                        candidates.remove(existing)
                        candidates.insert(0, existing)
                if candidates and candidates[0].get('score') is not None:
                    score = candidates[0]['score']
            elif best_move:
                candidates.append({
                    'move': best_move,
                    'score': score,
                    'pv': list(pv_line or []),
                    'multipv': 1,
                    'depth': None,
                })

            return {
                "best_move": best_move,
                "score": score,
                "ponder_move": ponder_move,
                "pv": pv_line,
                "candidates": candidates,
                "multipv": multi,
                "fen": fen,
                "history_used": history_used,
                "history_plies": history_plies,
                "history_fallback": history_fallback,
                "responses": responses
            }

        except RuntimeError as e:
            if "引擎进程意外终止" in str(e):
                # 标记进程已死，下次调用时会自动重启
                self.process = None
                self._output_queue = None
                logger.error(f"引擎分析中崩溃，累计{self.crash_count}次")
                return {
                    "best_move": None,
                    "score": None,
                    "pv": [],
                    "fen": fen,
                    "error": "engine_crashed"
                }
            raise

        except TimeoutError as e:
            logger.warning(f"引擎分析超时: {e}")
            if search_started:
                self._stop_search_after_timeout()
            else:
                # 握手超时可能有迟到的 readyok；直接丢弃进程，避免被下一次
                # 请求误当成自己的握手响应。
                self._discard_engine()
            return {
                "best_move": None,
                "score": None,
                "pv": [],
                "fen": fen,
                "error": "timeout"
            }
        except Exception as e:
            logger.error(f"引擎分析出错: {e}")
            return {
                "best_move": None,
                "score": None,
                "pv": [],
                "fen": fen,
                "error": str(e)
            }

    def start_ponder(self, fen: str, think_time: int, *,
                     side_to_move: str, move_history: Optional[dict] = None,
                     max_seconds: float = 10.0) -> bool:
        """在等待对手时启动 UCI 后台思考。

        预测局面、轮次和完整历史都会写入 session key；只有之后真正出现的
        请求与全部字段一致，才会发送 ponderhit 并使用该结果。不匹配的
        请求会先取消 ponder，绝不把预测局面的推荐应用到实际局面上。
        """
        if not isinstance(fen, str) or not fen.strip():
            return False
        try:
            think_time = int(think_time)
        except (TypeError, ValueError):
            return False
        if think_time <= 0:
            return False
        engine_turn = (
            side_to_move if side_to_move in ('w', 'b')
            else self._infer_side_to_move(fen))
        _, used, _, _ = build_position_command(
            fen, engine_turn, move_history)
        if move_history is not None and not used:
            return False

        # 只有引擎当前空闲时才启动；不要抢正在搜索/上传的引擎。
        if not self._request_lock.acquire(blocking=False):
            return False
        self._request_lock.release()

        self.cancel_ponder()
        try:
            max_seconds = max(
                float(max_seconds), think_time / 1000.0 + 2.0)
        except (TypeError, ValueError):
            max_seconds = think_time / 1000.0 + 10.0
        key = (
            fen.strip().split()[0],
            engine_turn,
            think_time,
            1,
            _history_fingerprint(move_history),
        )
        session = _PonderSession(
            key, fen.strip().split()[0], think_time, engine_turn,
            move_history, max_seconds)
        with self._ponder_mutex:
            self._ponder_session = session
        thread = threading.Thread(
            target=self._ponder_worker, args=(session,),
            name='pikafish-ponder', daemon=True)
        session.thread = thread
        thread.start()
        timer = threading.Timer(
            max_seconds, self._expire_ponder, args=(session,))
        timer.daemon = True
        session.timer = timer
        timer.start()
        logger.info(
            f"引擎开始后台思考（预测局面，{think_time}ms，"
            f"最多 {max_seconds:.1f}s）")
        return True

    def _ponder_worker(self, session: _PonderSession) -> None:
        try:
            with self._request_lock:
                if session.cancel_requested or session.expired:
                    session.result = {
                        'best_move': None, 'error': 'ponder_cancelled',
                        'ponder_search': True, 'fen': session.fen,
                    }
                    return
                session.result = self._get_best_move_locked(
                    session.fen, think_time=session.think_time,
                    side_to_move=session.side,
                    move_history=session.move_history,
                    ponder=True,
                    on_search_started=session.started.set,
                    wait_time_override=session.max_seconds + self.timeout + 2.0)
                session.result['ponder_search'] = True
        except Exception as exc:
            session.result = {
                'best_move': None, 'error': str(exc),
                'ponder_search': True, 'fen': session.fen,
            }
            logger.warning(f"后台思考异常: {exc}")
        finally:
            if session.timer is not None:
                session.timer.cancel()
            session.done.set()

    def _expire_ponder(self, session: _PonderSession) -> None:
        with self._ponder_mutex:
            if self._ponder_session is not session or session.done.is_set():
                return
            session.expired = True
        # worker 可能刚拿到锁、正在写 go ponder；稍等它开始后再 stop。
        session.started.wait(1.0)
        if session.started.is_set() and not session.done.is_set():
            self._send_uci_control('stop')
            logger.info("后台思考达到上限，已取消并等待下一次正式搜索")

    def has_ponder(self) -> bool:
        with self._ponder_mutex:
            session = self._ponder_session
            return bool(session is not None and not session.done.is_set())

    def cancel_ponder(self, wait: bool = True) -> bool:
        """取消后台思考；默认等待 worker 结束，避免迟到 bestmove 混入下一次搜索。"""
        with self._ponder_mutex:
            session = self._ponder_session
        if session is None:
            return False
        session.cancel_requested = True
        if session.timer is not None:
            session.timer.cancel()
        # 给刚启动的 worker 一个短暂窗口确认 go ponder 已发送；若它还在
        # 等另一个请求的锁，稍后拿到锁时会看到取消标记并直接退出。
        if not session.started.is_set():
            session.started.wait(1.0)
        if session.started.is_set() and not session.done.is_set():
            self._send_uci_control('stop')
        if wait and not session.done.wait(max(1.0, self.timeout + 2.0)):
            logger.warning("等待后台思考取消超时，丢弃引擎进程以清理迟到的输出")
            self._discard_engine()
            session.done.wait(2.0)
        with self._ponder_mutex:
            if self._ponder_session is session:
                self._ponder_session = None
        return True

    def _claim_ponder(self, fen: str, think_time: int = 8000,
                      depth: Optional[int] = None,
                      side_to_move: Optional[str] = None,
                      multipv: int = 1,
                      move_history: Optional[dict] = None):
        """匹配并认领后台 ponder；不匹配时取消并返回 None。"""
        with self._ponder_mutex:
            session = self._ponder_session
        if session is None:
            return None
        engine_turn = (
            side_to_move if side_to_move in ('w', 'b')
            else self._infer_side_to_move(fen))
        key = (
            fen.strip().split()[0],
            engine_turn,
            int(think_time),
            max(1, min(10, int(multipv or 1))),
            _history_fingerprint(move_history),
        )
        if depth is not None or key != session.key:
            self.cancel_ponder()
            return None
        if not session.started.wait(max(1.0, self.timeout)):
            logger.warning("后台思考尚未真正开始，放弃复用并清理")
            self.cancel_ponder()
            return None
        if session.expired or session.cancel_requested:
            self.cancel_ponder()
            return None
        if not session.done.is_set():
            if not self._send_uci_control('ponderhit'):
                logger.warning("发送 ponderhit 失败，放弃后台结果")
                self.cancel_ponder()
                return None
        if not session.done.wait(
                max(1.0, think_time / 1000.0) + self.timeout + 3.0):
            logger.warning("等待 ponderhit 结果超时，转为正式搜索")
            self.cancel_ponder()
            return None
        with self._ponder_mutex:
            if self._ponder_session is session:
                self._ponder_session = None
        if session.timer is not None:
            session.timer.cancel()
        result = session.result
        if (session.expired or session.cancel_requested or not result
                or result.get('error')):
            return None
        result = dict(result)
        result['ponder_hit'] = True
        return result

    def _infer_side_to_move(self, fen: str) -> str:
        """在调用方未指定走子方时，按红帅位置推断

        Args:
            fen: FEN 棋盘字符串

        Returns:
            str: 'w' 或 'b'
        """
        rows = fen.split('/')
        red_at_top = any('K' in row for row in rows[:5])
        logger.warning("未指定走子方，按红帅位置推断为"
                       f"{'黑' if red_at_top else '红'}方走子")
        return 'b' if red_at_top else 'w'

    def quit(self):
        """安全关闭引擎（等待进行中的 UCI 请求结束）"""
        self.cancel_ponder()
        with self._request_lock:
            if self.process and self.process.poll() is None:
                try:
                    self._send_command("quit")
                    self.process.wait(timeout=2)
                except:
                    self.process.kill()
                finally:
                    self.process = None
                    self._output_queue = None
                    self._reader_thread = None


class ChessboardDetector:
    """棋盘检测器包装类"""
    
    def __init__(self, pose_model_path: str, full_classifier_model_path: str,
                 onnx_providers=None):
        """
        初始化检测器
        
        Args:
            pose_model_path: 姿态检测模型路径
            full_classifier_model_path: 棋子分类模型路径
            onnx_providers: ONNX Runtime provider 列表，默认 CUDA -> CPU
        """
        self.provider_info = None

        try:
            if not CORE_AVAILABLE:
                raise RuntimeError("无法初始化：Chinese_Chess_Recognition 模块不可用")

            # 子模块内部直接调用 onnxruntime.InferenceSession，这里统一注入 provider
            self.provider_info = configure_onnx_runtime(onnx_providers)

            try:
                self.detector = OriginalDetector(
                    pose_model_path=pose_model_path,
                    full_classifier_model_path=full_classifier_model_path
                )
            except Exception as e:
                effective = self.provider_info.get('effective') or []
                if any(name != CPU_PROVIDER for name in effective):
                    logger.warning(f"GPU 会话创建失败，回退到 CPU: {e}")
                    self.provider_info = configure_onnx_runtime([CPU_PROVIDER])
                    self.detector = OriginalDetector(
                        pose_model_path=pose_model_path,
                        full_classifier_model_path=full_classifier_model_path
                    )
                else:
                    raise

            # 初始化校验器
            self.validator = ChessboardValidator()
            # 颜色启发式修正误判较多，默认关闭，仅保留开关供调试
            self.enable_red_flip = False

            self._log_session_providers()
            logger.info("✅ 棋盘检测器初始化完成")
            
        except (ImportError, RuntimeError) as e:
            logger.warning(f"无法导入原始检测器: {e}")
            logger.warning("使用模拟检测器（仅用于链路验证，识别结果不可信）")
            self.detector = None
            self.validator = None
            self.enable_red_flip = False

    def _log_session_providers(self):
        """打印两个模型实际生效的 provider"""
        sessions = {}

        for name, module in (('pose', getattr(self.detector, 'pose', None)),
                             ('classifier', getattr(self.detector, 'full_classifier', None))):
            session = getattr(module, 'session', None)
            if session is not None:
                providers = session.get_providers()
                sessions[name] = providers
                logger.info(f"{name} 模型实际 provider: {providers}")

        if sessions and self.provider_info is not None:
            self.provider_info['sessions'] = sessions

    def warmup(self) -> Dict:
        """用零输入对检测模型做一次 dummy 推理，提前完成 CUDA 初始化

        首次 CUDA 推理需要编译 kernel / 分配显存（实测约 12s），之后约 30ms。
        这里吞掉所有异常，只返回状态：预热失败不能影响正常运行路径。

        Returns:
            dict: {'ok': bool, 'failed': [...], 'seconds': float}
        """
        started = time.perf_counter()
        info = {'ok': False, 'failed': [], 'seconds': 0.0}

        if self.detector is None:
            info['skipped'] = True
            return info

        for name, attr in (('pose', 'pose'), ('classifier', 'full_classifier')):
            module = getattr(self.detector, attr, None)
            session = getattr(module, 'session', None)
            if session is None:
                info['failed'].append(name)
                continue

            try:
                input_size = getattr(module, 'input_size', None) or (256, 256)
                width, height = int(input_size[0]), int(input_size[1])
                dummy = np.zeros((1, 3, height, width), dtype=np.float32)
                input_name = getattr(module, 'input_name', None) or session.get_inputs()[0].name
                session.run(None, {input_name: dummy})
                logger.info(f"预热完成: {name} 模型 dummy 推理 ({width}x{height})")
            except Exception as e:
                info['failed'].append(name)
                logger.warning(f"预热失败: {name} 模型 dummy 推理失败（不影响正常运行）: {e}")

        info['ok'] = not info['failed']
        info['seconds'] = time.perf_counter() - started
        metrics.record('warmup', info['seconds'])

        providers = (self.provider_info or {}).get('effective') or []
        logger.info(f"模型预热{'完成' if info['ok'] else '部分失败'}: "
                    f"{info['seconds']:.2f}s, providers={providers}")
        return info

    def detect(self, image: np.ndarray) -> Optional[Dict]:
        """
        检测棋盘

        Args:
            image: 输入图像，BGR 格式（与 OpenCV 读取、截图保持一致）

        Returns:
            检测结果字典，其中的图像字段同样是 BGR 格式
        """
        if self.detector is None:
            # 返回模拟数据用于测试
            return self._generate_mock_result(image)
        
        try:
            # 原始检测器按 RGB 训练，这里统一转换，否则红黑棋子颜色会颠倒
            image_rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
            start_time = time.time()

            keypoints = None
            board_corners = None
            keypoint_time = 0.0
            classify_time = 0.0

            try:
                # 拆开调用以便保留棋盘四角，箭头才能映射回原图
                t_keypoint = time.perf_counter()
                keypoints, keypoint_scores = self.detector.pred_keypoints(
                    cv2.cvtColor(image_rgb, cv2.COLOR_RGB2BGR))
                original_rgb = self.detector.pose.draw_pred(
                    img=image_rgb.copy(), keypoints=keypoints, scores=keypoint_scores)
                keypoint_time = time.perf_counter() - t_keypoint

                t_classify = time.perf_counter()
                transformed_board, cell_labels_str, scores, board_corners = \
                    self._warp_and_classify(image_rgb, keypoints)
                classify_time = time.perf_counter() - t_classify
                time_info = f"推理用时: {time.time() - start_time:.2f}s"

            except Exception as exc:
                logger.warning(f"关键点提取失败，回退到默认检测流程: {exc}")
                result = self.detector.pred_detect_board_and_classifier(image_rgb)
                if not result or result[0] is None:
                    logger.warning("检测器未返回有效结果，可能图片中没有完整棋盘")
                    return None
                original_rgb, transformed_board, cell_labels_str, scores, time_info = result

            # 检测器输出为 RGB，转回 BGR 供颜色校验和前端显示
            original_bgr = cv2.cvtColor(original_rgb, cv2.COLOR_RGB2BGR)
            transformed_bgr = cv2.cvtColor(transformed_board, cv2.COLOR_RGB2BGR)

            # 1. 解析为二维完整名称
            layout_2d_short = [list(row) for row in cell_labels_str.strip().split('\n')]
            layout_2d_full = [[CATEGORY_MAP_REVERSE.get(p, '点') for p in row]
                              for row in layout_2d_short]

            # 2. 调用校验器（只检测，不修改）
            validation_report = self.validator.validate_per_cell_red(
                transformed_bgr, layout_2d_full, scores
            )

            # 3. 如果开关打开，执行硬翻转
            # import pdb; pdb.set_trace()
            corrected_layout = layout_2d_full
            corrected_scores = scores
            flip_records = validation_report['recommend_flip']

            if self.enable_red_flip and flip_records:
                # 执行翻转
                corrected_layout = [row[:] for row in layout_2d_full]  # 深拷贝
                corrected_scores = [row.copy() for row in scores]

                for flip in flip_records:
                    i, j = flip['pos']
                    corrected_layout[i][j] = flip['to']
                    corrected_scores[i][j] = scores[i][j] * 0.6  # 降低置信度

                logger.info(f"🔄 已硬翻转{len(flip_records)}个棋子")

                # 转回 short 格式
                layout_2d_short = [[CATEGORY_MAP.get(p, '.') for p in row]
                                   for row in corrected_layout]
                cell_labels_str = '\n'.join([''.join(row) for row in layout_2d_short])
                scores = corrected_scores

            return {
                'mock': False,
                'original_with_keypoints': original_bgr,
                'transformed_board': transformed_bgr,
                'cell_labels_str': cell_labels_str,
                'scores': scores,
                'detect_time': parse_time_info(time_info),
                'time_info': str(time_info),
                'occluded_count': cell_labels_str.count('x'),
                'validation_report': validation_report if self.validator else None,
                'keypoints': None if keypoints is None else np.asarray(keypoints, dtype=float).tolist(),
                'board_corners': None if board_corners is None else np.asarray(board_corners, dtype=float).tolist(),
                'stage_times': {
                    'keypoint': keypoint_time,
                    'classify': classify_time,
                }
            }
            
        except Exception as e:
            logger.error(f"检测失败: {e}")
            return None

    def _warp_and_classify(self, image_rgb: np.ndarray, keypoints: np.ndarray):
        """棋盘透视变换并做棋子分类

        Args:
            image_rgb: RGB 原图
            keypoints: 棋盘四角的关键点（A0, A8, J0, J8）

        Returns:
            tuple: (棋盘图, 布局字符串, 置信度, 棋盘图四角坐标)
        """
        transformed_image, _transformed_keypoints, board_corners = \
            extract_chessboard(img=image_rgb, keypoints=keypoints)

        _, _, scores, layout_str = self.detector.full_classifier.pred(
            transformed_image, is_rgb=True)

        return transformed_image, layout_str, scores, board_corners
    
    def _generate_mock_result(self, image: np.ndarray) -> Dict:
        """生成模拟检测结果用于测试"""
        logger.info("使用模拟检测器")
        
        # 生成模拟的棋盘布局
        mock_layout = [
            list("rnbakabnr"),
            list("........."),
            list(".c.....c."),
            list("p.p.p.p.p"),
            list("........."),
            list("........."),
            list("P.P.P.P.P"),
            list(".C.....C."),
            list("........."),
            list("RNBAKABNR")
        ]
        
        cell_labels_str = "\n".join(["".join(row) for row in mock_layout])
        scores = [0.95] * 90  # 模拟置信度
        time_info = 0.1  # 模拟检测时间
        
        # 返回原始图像作为占位符
        return {
            'mock': True,
            'original_with_keypoints': image,
            'transformed_board': image,
            'cell_labels_str': cell_labels_str,
            'scores': scores,
            'detect_time': time_info,
            'time_info': str(time_info),
            'occluded_count': 0,
            'validation_report': None,
            'keypoints': None,
            'board_corners': None,
            'stage_times': {'keypoint': 0.0, 'classify': 0.0}
        }


class XiangqiAnalyzer:
    """中国象棋分析器主类"""
    
    def __init__(self, engine_path: str, pose_model_path: str, classifier_model_path: str, 
                 detector_inverted: bool = None, player_side: str = None,
                 uci_options: Optional[Dict[str, object]] = None,
                 onnx_providers: Optional[list] = None,
                 allow_mock_detector: bool = False):
        """
        初始化分析器
        
        Args:
            engine_path: Pikafish引擎路径
            pose_model_path: 姿态检测模型路径
            classifier_model_path: 棋子分类模型路径
            detector_inverted: 已废弃，仅保留兼容；棋盘朝向改为按红帅位置自动判断
            player_side: 我方执子 (red/black/auto)，为 None 时按红方处理
            uci_options: 引擎启动时下发的 UCI 选项（Threads/Hash 等）
            onnx_providers: ONNX Runtime provider 列表，默认 CUDA -> CPU
            allow_mock_detector: 是否允许检测器不可用时使用模拟棋盘做演示
                （默认 False：正常模式直接拒绝，不会提交引擎或产生语音）
        """
        self.engine_path = engine_path
        self.detector_inverted = detector_inverted
        self.player_side = player_side if player_side in ('red', 'black', 'auto') else 'red'
        self.uci_options = dict(uci_options or {})
        self.allow_mock_detector = bool(allow_mock_detector)

        # auto 模式：本帧实际生效的执子（red/black），首帧立即生效，切换需连续 3 帧
        self._effective_side = self.player_side if self.player_side in ('red', 'black') else None
        self._side_stabilizer = (SideStabilizer(AUTO_WINDOW)
                                 if self.player_side == 'auto' else None)
        logger.info(f"分析器初始化: player_side={self.player_side}")
        
        # 初始化检测器（内部完成 provider 选择与回退）
        self.detector = ChessboardDetector(pose_model_path, classifier_model_path,
                                           onnx_providers=onnx_providers)
        
        # 初始化引擎（延迟初始化，需要时再启动）
        self.engine = None
        # 两个请求同时首次触发分析时，只允许创建一个引擎进程
        self._engine_start_lock = threading.Lock()
        
        logger.info("✅ 象棋分析器初始化完成")
    
    def _ensure_engine_started(self):
        """确保引擎已启动（并发首次请求只启动一个进程）"""
        if self.engine is None:
            with self._engine_start_lock:
                if self.engine is None:
                    self.engine = PikafishEngine(
                        self.engine_path, uci_options=self.uci_options)

    def warmup(self) -> Dict:
        """启动预热：对检测模型做一次 dummy 推理（失败只记录日志，不抛出）"""
        try:
            return self.detector.warmup()
        except Exception as e:
            logger.warning(f"模型预热失败（不影响正常运行）: {e}")
            return {'ok': False, 'error': str(e)}
    
    def prepare_analysis(self, image: np.ndarray,
                         use_side_history: bool = True) -> Optional[Dict]:
        """检测棋盘并准备好 FEN/朝向/置信度等（不调用引擎）

        供实时循环在“稳定帧闸门”之前使用；单图/批量路径用 analyze_image。

        Args:
            image: 输入图像
            use_side_history: 是否使用连续帧的 auto 执子防抖状态。
                实时循环为 True；独立上传/批量/回放为 False，按本图判断且
                不污染正在运行的实时视频状态。

        Returns:
            dict: 检测结果（含 fen/board/view/confidence/keypoints 等）；失败返回 None
        """
        try:
            # 检测棋盘
            logger.info("🔍 正在检测棋盘...")
            t_detect = time.perf_counter()
            detect_result = self.detector.detect(image)
            detect_elapsed = time.perf_counter() - t_detect

            if detect_result is None:
                logger.error("棋盘检测失败")
                return None

            is_mock = bool(detect_result.get('mock'))
            if is_mock and not getattr(self, 'allow_mock_detector', False):
                logger.error("检测器不可用（仅能生成模拟棋盘）；正常模式拒绝生成推荐。"
                             "请初始化 Chinese_Chess_Recognition 子模块后重启；"
                             "演示用途请在配置中显式开启 allow_mock_detector。")
                return None

            metrics.record('detect', detect_elapsed)
            stage_times = detect_result.get('stage_times') or {}
            classify_elapsed = float(stage_times.get('classify') or 0.0)
            if classify_elapsed:
                metrics.record('recognize', classify_elapsed)

            # 解析布局
            pgn_rows = detect_result['cell_labels_str'].strip().split('\n')
            layout_pgn = [list(row.strip()) for row in pgn_rows]

            # 统一成 FEN 顺序（第0行黑方底线），再按我方执子生成显示方向
            board = self._layout_to_board(layout_pgn)
            fen = self._board_to_fen(board)
            orientation_known = any('K' in row for row in layout_pgn)
            # 逐格短窗融合需要与 board 相同朝向的逐格分数；检测器返回的
            # scores 是原始提交方向，红帅在上方时随 board 一起旋转 180°。
            cell_scores = None
            try:
                raw_scores = detect_result.get('scores') or []
                if (len(raw_scores) == 10
                        and all(len(row) == 9 for row in raw_scores)):
                    cell_scores = [
                        [float(value) for value in row] for row in raw_scores]
                    if board != layout_pgn:
                        cell_scores = [
                            list(reversed(row)) for row in cell_scores[::-1]]
            except (TypeError, ValueError):
                cell_scores = None

            # 显式 red/black 直接使用；auto 按原图几何推断（带连续帧迟滞）
            effective_side = self._resolve_player_side(
                detect_result, board, use_side_history=use_side_history)
            board_view = build_board_view(board, effective_side)

            return {
                'mock': is_mock,
                'fen': fen,
                'layout_pgn': layout_pgn,
                'board': board,
                'layout_2d': [[CATEGORY_MAP_REVERSE.get(cell, cell) for cell in row]
                              for row in board],
                'view': [[CATEGORY_MAP_REVERSE.get(cell, cell) for cell in row]
                         for row in board_view['view']],
                'squares_view': board_view['squares'],
                'orientation': board_view['orientation'],
                'scores': detect_result['scores'],
                'detect_time': detect_result.get('detect_time', 0.0),
                'time_info': detect_result.get('time_info', ''),
                'occluded_count': detect_result.get('occluded_count', 0),
                'cell_scores': cell_scores,
                'orientation_known': orientation_known,
                'player_side': effective_side,
                'player_side_mode': self.player_side,
                'keypoints': detect_result.get('keypoints'),
                'board_corners': detect_result.get('board_corners'),
                'original_with_keypoints': detect_result['original_with_keypoints'],
                'transformed_board': detect_result['transformed_board'],
                'confidence': np.mean(detect_result['scores']),
                'timings': {
                    'detect': detect_elapsed,
                    'recognize': classify_elapsed,
                },
            }

        except Exception as e:
            logger.error(f"分析失败: {e}")
            return None

    def start_ponder(self, fen: str, think_time: int, *,
                     side_to_move: str, move_history: Optional[dict] = None,
                     max_seconds: float = 10.0) -> bool:
        """按预测的下一局面启动后台思考（需引擎支持 UCI ponder）。"""
        self._ensure_engine_started()
        starter = getattr(self.engine, 'start_ponder', None)
        if not callable(starter):
            return False
        try:
            return bool(starter(
                fen, think_time, side_to_move=side_to_move,
                move_history=move_history, max_seconds=max_seconds))
        except Exception as exc:
            logger.debug(f"启动后台思考失败: {exc}")
            return False

    def cancel_ponder(self) -> bool:
        engine = getattr(self, 'engine', None)
        cancel = getattr(engine, 'cancel_ponder', None)
        if not callable(cancel):
            return False
        try:
            return bool(cancel())
        except Exception as exc:
            logger.debug(f"取消后台思考失败: {exc}")
            return False

    def has_ponder(self) -> bool:
        engine = getattr(self, 'engine', None)
        checker = getattr(engine, 'has_ponder', None)
        try:
            return bool(checker()) if callable(checker) else False
        except Exception:
            return False

    def finish_analysis(self, prepared: Dict, think_time: int = 2000,
                         progress_callback=None, multipv: int = 1,
                         rule_variation=None, move_history=None,
                         max_score_loss_cp=DEFAULT_VARIATION_MAX_SCORE_LOSS_CP,
                         allow_ponder_claim: bool = False) -> Optional[Dict]:
        """在已检测结果上提交引擎并组装最终结果

        Args:
            prepared: prepare_analysis() 的返回值
            think_time: 引擎思考时间（毫秒）
            progress_callback: 引擎渐进输出回调（透传 get_best_move）
            multipv: 自动下棋变招时请求的候选数量；手动分析保持默认 1
            rule_variation: 规则变招类型；当前只支持 'long_check'
                （我方单方长将，需要改走不继续将军的候选）
            move_history: 可选的完整对局历史；回放确认为当前局面后传给引擎，
                用于重复局面/长将/长捉判断。
            max_score_loss_cp: 规则变招时，相对原最佳着允许的最大评分下降
                （centipawn，100 = 1.00 分）；超过则暂停自动点击。
            allow_ponder_claim: 允许认领与当前局面/历史完全匹配的后台 ponder。

        Returns:
            分析结果字典
        """
        try:
            if not prepared:
                return None

            fen = prepared['fen']
            board = prepared['board']

            # 启动引擎并分析
            self._ensure_engine_started()
            logger.info(f"🤖 引擎分析中（{think_time}ms）...")

            t_engine = time.perf_counter()
            # 搜索必须使用本请求 prepared 时的执子，而不是稍后可能被
            # 其他请求改写的共享 _effective_side（R09）。
            request_side = prepared.get('player_side')
            if request_side not in ('red', 'black'):
                request_side = None
            if request_side is not None:
                engine_side = 'w' if request_side == 'red' else 'b'
            else:
                engine_side = self._side_to_move()

            engine_kwargs = {'think_time': think_time,
                             'side_to_move': engine_side}
            if progress_callback is not None:
                engine_kwargs['progress_callback'] = progress_callback
            try:
                requested_candidates = max(1, min(10, int(multipv or 1)))
            except (TypeError, ValueError):
                requested_candidates = 1
            if requested_candidates > 1:
                engine_kwargs['multipv'] = requested_candidates
            if move_history is not None:
                engine_kwargs['move_history'] = move_history
            if allow_ponder_claim:
                engine_kwargs['allow_ponder_claim'] = True
            analysis = self.engine.get_best_move(fen, **engine_kwargs)
            engine_elapsed = time.perf_counter() - t_engine
            metrics.record('engine', engine_elapsed)

            if analysis.get("error"):
                logger.error(f"引擎分析失败: {analysis['error']}")
                return None

            # 坐标走法翻译为中文记谱（拿不准的情况返回原因，不猜测）
            best_move = analysis['best_move']
            original_best = best_move
            selected_score = analysis.get('score')
            ponder_move = analysis.get('ponder_move')
            variation_info = None
            variation_requested = rule_variation == 'long_check'
            if variation_requested:
                candidates = analysis.get('candidates') or []
                if not candidates and original_best:
                    candidates = [{
                        'move': original_best,
                        'score': analysis.get('score'),
                        'pv': list(analysis.get('pv') or []),
                    }]
                original_score = analysis.get('score')
                if original_score is None:
                    original_score = next((
                        item.get('score') for item in candidates
                        if item.get('move') == original_best), None)
                allowed, rejected = filter_long_check_candidates(
                    candidates, board, prepared.get('player_side'),
                    max_score_loss_cp=max_score_loss_cp,
                    original_best_move=original_best,
                    original_score=original_score)
                chosen = next((
                    item for item in allowed
                    if item.get('move') == original_best), None)
                if chosen is None and allowed:
                    chosen = allowed[0]
                variation_info = {
                    'triggered': True,
                    'rule': 'long_check',
                    'alternative_found': bool(allowed),
                    'original_best_move': original_best,
                    'original_score': original_score,
                    'selected_move': chosen['move'] if chosen else None,
                    'selected_score': chosen.get('score') if chosen else None,
                    'selected_score_loss_cp': (
                        chosen.get('score_loss_cp') if chosen else None),
                    'max_score_loss_cp': max_score_loss_cp,
                    'candidate_count': len(candidates),
                    'rejected_candidates': [
                        {key: item.get(key) for key in (
                            'move', 'reason', 'score', 'score_loss_cp')}
                        for item in rejected
                    ],
                }
                if allowed:
                    best_move = chosen['move']
                    if chosen.get('score') is not None:
                        selected_score = chosen['score']
                    logger.info(
                        f"🔁 规则变招：改走不继续将军的候选 {best_move}"
                        f"（原最佳 {original_best}，评分下降 "
                        f"{chosen.get('score_loss_cp', 0)}cp，"
                        f"上限 {max_score_loss_cp}cp）")
                else:
                    best_move = original_best
                    quality_rejected = any(
                        item.get('reason') in (
                            'score_limit_exceeded', 'missing_score',
                            'missing_original_score')
                        for item in rejected)
                    variation_info['reason'] = (
                        'no_alternative_within_score_limit'
                        if quality_rejected else 'no_alternative')
                    logger.warning(
                        "规则变招：没有满足条件的替代候选"
                        f"（{variation_info['reason']}），本轮暂停自动点击")
            if best_move != original_best:
                # bestmove 行的 ponder 是对原最佳着之后的预测；变招后失效。
                ponder_move = None
            notation = None
            if best_move:
                side = request_side or {'w': 'red', 'b': 'black'}.get(engine_side)
                notation = move_to_chinese(board, best_move, side=side)
                if notation['ok']:
                    logger.info(f"📖 中文记谱: {notation['text']}")
                else:
                    logger.warning(f"中文记谱失败: {notation['error']}")

            # 箭头坐标：棋盘图坐标 + 原图坐标（实时预览叠加用）
            arrow = self._build_arrow(best_move, prepared, board)

            final_result = dict(prepared)
            if request_side is not None:
                final_result['player_side'] = request_side
            timings = dict(prepared.get('timings') or {})
            timings['engine'] = engine_elapsed
            final_result.update({
                'timestamp': datetime.now().isoformat(),
                'best_move': best_move,
                'best_move_cn': notation['text'] if notation and notation['ok'] else None,
                'move_note': notation,
                'arrow': arrow,
                'score': selected_score,
                'ponder_move': ponder_move,
                'ponder_hit': bool(analysis.get('ponder_hit')),
                'timings': timings,
            })
            if variation_info is not None:
                final_result['variation'] = variation_info
            if move_history is not None:
                final_result['history'] = {
                    'used': bool(analysis.get('history_used')),
                    'plies': int(analysis.get('history_plies') or 0),
                    'fallback': analysis.get('history_fallback'),
                }

            logger.info(f"✅ 分析完成 - 最佳走法: {final_result['best_move']}")
            return final_result

        except Exception as e:
            logger.error(f"分析失败: {e}")
            return None

    def analyze_image(self, image: np.ndarray, think_time: int = 2000,
                      progress_callback=None) -> Optional[Dict]:
        """
        分析单张图片（检测 + 引擎一步完成，用于上传/批量）
        
        Args:
            image: 输入图像
            think_time: 引擎思考时间（毫秒）
            progress_callback: 引擎渐进输出回调
            
        Returns:
            分析结果字典
        """
        prepared = self.prepare_analysis(image, use_side_history=False)
        if prepared is None:
            return None
        return self.finish_analysis(prepared, think_time=think_time,
                                    progress_callback=progress_callback)
    
    def _build_arrow(self, move: Optional[str], detect_result: Dict,
                     board: List[List[str]]) -> Optional[Dict]:
        """计算走法箭头在棋盘图与原图中的坐标

        Args:
            move: UCI 走法
            detect_result: 检测结果（含 keypoints / board_corners）
            board: FEN 顺序的棋盘，用于判断走子方

        Returns:
            dict: 箭头坐标；缺少关键点或坐标越界时返回 None
        """
        if not move or len(move) < 4:
            return None

        keypoints = detect_result.get('keypoints')
        corners = detect_result.get('board_corners')
        if not keypoints or corners is None:
            return None

        try:
            from_row, from_col = square_to_rowcol(move[:2])
            to_row, to_col = square_to_rowcol(move[2:4])

            start = board_point(from_row, from_col, corners)
            end = board_point(to_row, to_col, corners)

            piece = board[from_row][from_col]
            side = 'red' if piece.isupper() else ('black' if piece.islower() else 'red')

            board_image = detect_result.get('transformed_board')
            board_size = list(board_image.shape[1::-1]) if board_image is not None else [0, 0]

            arrow = {
                'from_square': move[:2],
                'to_square': move[2:4],
                'side': side,
                'board': {
                    'from': start,
                    'to': end,
                    'size': board_size,
                    'cell': board_cell_size(corners)
                },
                'original': None
            }

            original = to_original([start, end], keypoints, corners)
            original_image = detect_result.get('original_with_keypoints')
            if original and original_image is not None:
                height, width = original_image.shape[:2]
                arrow['original'] = {
                    'from': original[0],
                    'to': original[1],
                    'size': [width, height],
                    # 透视下原图格子大小随位置变化，这里取起点附近的一格
                    'cell': original_cell_size(keypoints, corners, from_row, from_col) or 40.0
                }

            return arrow

        except Exception as e:
            logger.warning(f"箭头坐标计算失败: {e}")
            return None

    def reproject_arrow(self, arrow: Optional[Dict],
                        prepared: Dict) -> Optional[Dict]:
        """按新检测到的棋盘位置重新投影已有走法箭头

        用于棋盘平移但局面/FEN 未变、引擎去重跳过时，让预览箭头跟随棋盘。

        Args:
            arrow: 之前的 arrow 字段（含 from_square/to_square）
            prepared: 本帧 prepare_analysis() 的检测结果

        Returns:
            dict | None: 重新投影后的 arrow；无法投影时返回 None
        """
        if not isinstance(arrow, dict) or not prepared:
            return None
        move = f"{arrow.get('from_square') or ''}{arrow.get('to_square') or ''}"
        if len(move) != 4:
            return None
        board = prepared.get('board')
        if not board:
            return None
        return self._build_arrow(move, prepared, board)

    def _resolve_player_side(self, detect_result: Dict, board: List[List[str]],
                             use_side_history: bool = True) -> str:
        """解析本帧实际生效的执子

        - 显式 red/black：直接返回，不做推断
        - auto：用原图几何（红帅/黑将投影回原图后的 y）判断用户方；
          首帧有效推断立即生效，之后需连续 AUTO_WINDOW 帧一致才切换
        - use_side_history=False（独立上传/回放）：每张图按本图推断，
          不读取也不写入连续视频的防抖状态

        Args:
            detect_result: 检测结果（含 keypoints / board_corners）
            board: FEN 顺序的棋盘（红方在下）
            use_side_history: 是否使用连续视频的执子防抖状态

        Returns:
            str: 'red' 或 'black'
        """
        if self.player_side in ('red', 'black'):
            self._effective_side = self.player_side
            return self.player_side

        inferred = infer_user_side_from_geometry(
            board, detect_result.get('keypoints'), detect_result.get('board_corners'))

        if not use_side_history:
            if inferred is None:
                logger.warning("独立图片自动判断失败：无法定位红帅/黑将，暂按执红处理")
                return 'red'
            side_cn = '红' if inferred == 'red' else '黑'
            where = '上方' if inferred == 'black' else '下方'
            logger.info(f"独立图片自动判断为执{side_cn}（原始红帅在{where}）")
            return inferred

        if self._side_stabilizer is None:
            self._side_stabilizer = SideStabilizer(AUTO_WINDOW)

        previous = self._effective_side
        effective = self._side_stabilizer.update(inferred)

        if inferred is not None:
            side_cn = '红' if inferred == 'red' else '黑'
            where = '上方' if inferred == 'black' else '下方'
            if effective == inferred:
                logger.info(f"自动判断为执{side_cn}（原始红帅在{where}）")
            else:
                logger.info(f"自动判断候选为执{side_cn}（原始红帅在{where}，"
                            f"连续 {self._side_stabilizer.count}/"
                            f"{self._side_stabilizer.window} 帧）")

        if effective is None:
            logger.warning("自动判断失败：无法从原图定位红帅/黑将，暂按执红处理")
            effective = 'red'
        elif previous is not None and effective != previous:
            prev_cn = '红' if previous == 'red' else '黑'
            side_cn = '红' if effective == 'red' else '黑'
            logger.info(f"自动判断切换执子: {prev_cn} -> {side_cn}"
                        f"（连续{self._side_stabilizer.window}帧一致）")

        self._effective_side = effective
        return effective

    def reset_side_tracking(self) -> None:
        """开始新一轮连续视频前清空上一轮的执子防抖历史"""
        if self.player_side == 'auto':
            self._effective_side = None
            self._side_stabilizer = SideStabilizer(AUTO_WINDOW)
        else:
            self._effective_side = self.player_side

    def _side_to_move(self) -> Optional[str]:
        """根据实际生效的我方执子返回 FEN 中的走子方

        Returns:
            str: 'w' 表示红方走，'b' 表示黑方走；显式/auto 尚未解析时为 None
        """
        side = getattr(self, '_effective_side', None) or self.player_side
        if side == 'red':
            return 'w'
        if side == 'black':
            return 'b'
        return None
    
    def _layout_to_board(self, layout_pgn: List[List[str]]) -> List[List[str]]:
        """把检测器布局统一成 FEN 顺序（第0行黑方底线）

        红帅在九宫的三行（第 7/8/9 行）都算“红方在下”；翻转后的布局
        （红帅在上方九宫的第 0/1/2 行）才按 180° 旋转。都找不到时不乱转，
        交由 FEN 合法性校验去拒绝。

        Args:
            layout_pgn: 检测器输出的 10x9 布局

        Returns:
            List[List[str]]: FEN 顺序的棋盘（红帅在下方）
        """
        try:
            king_rows = [r for r, row in enumerate(layout_pgn) if 'K' in row]
        except TypeError:
            king_rows = []

        if any(r >= 7 for r in king_rows):
            return [list(row) for row in layout_pgn]

        if any(r <= 2 for r in king_rows):
            logger.info("检测到红帅在上方，按180度旋转后生成FEN")
            return [row[::-1] for row in layout_pgn[::-1]]

        logger.warning("无法从布局判断红帅方向（未在上/下九宫行找到红帅），保持原样")
        return [list(row) for row in layout_pgn]

    def _board_to_fen(self, board: List[List[str]]) -> str:
        """把 FEN 顺序的棋盘转换为 FEN 字符串

        被遮挡的 'x' 单元格无法识别，按空位处理（引擎不接受 'x'）。

        Args:
            board: FEN 顺序的 10x9 棋盘

        Returns:
            str: FEN 字符串
        """
        occluded = sum(row.count('x') for row in board)
        if occluded:
            logger.warning(f"有{occluded}个位置被遮挡（x），FEN中按空位处理")

        fen_rows = []
        for row in board:
            empty_count = 0
            fen_row = ""
            for cell in row:
                if cell in ('.', 'x'):
                    empty_count += 1
                else:
                    if empty_count > 0:
                        fen_row += str(empty_count)
                        empty_count = 0
                    fen_row += cell
            if empty_count > 0:
                fen_row += str(empty_count)
            fen_rows.append(fen_row)

        return "/".join(fen_rows)

    def _board_layout_to_fen(self, layout_pgn: List[List[str]]) -> str:
        """将10x9的PGN布局转换为FEN格式字符串

        朝向按红帅位置自动判断：检测器输出通常红方在下方；若红帅出现在前两行，
        说明视角相反，此时旋转180度（红黑身份不变）后生成 FEN。
        被遮挡的 'x' 单元格无法识别，按空位处理（引擎不接受 'x'）。

        Args:
            layout_pgn: 检测器输出的布局

        Returns:
            str: FEN 字符串
        """
        return self._board_to_fen(self._layout_to_board(layout_pgn))
    
    def format_analysis_result(self, result: Dict) -> str:
        """格式化分析结果为可读文本"""
        if not result:
            return "分析失败"
        
        output = []
        output.append("=" * 60)
        output.append("中国象棋AI分析结果")
        output.append("=" * 60)
        
        output.append(f"\n⏱️  检测用时: {result['detect_time']:.3f}s")
        output.append(f"📊 平均置信度: {result['confidence']:.3f}")
        output.append(f"🏁 FEN位置: {result['fen']}")
        
        view = result.get('view') or result['layout_2d']
        squares = result.get('squares_view') or []
        if result.get('orientation') == 'black_bottom':
            output.append("\n棋盘布局（我执黑，黑方在下）:")
        else:
            output.append("\n棋盘布局（我执红，红方在下）:")
        output.append("-" * 40)

        for i, row in enumerate(view):
            rank = squares[i][0][1:] if squares else ''
            row_str = " ".join([f"{cell:>3}" for cell in row])
            output.append(f"{rank:>2}: {row_str}")
            if i == 4:
                output.append("    " + "-" * 27)
        
        output.append("\n" + "=" * 60)
        output.append("推荐走法")
        output.append("=" * 60)
        
        if result['best_move']:
            move = result['best_move']
            from_pos = move[0:2]
            to_pos = move[2:4]
            
            output.append(f"🎯 最佳走法: {move}  ({from_pos} -> {to_pos})")

            if result.get('best_move_cn'):
                output.append(f"📖 中文记谱: {result['best_move_cn']}")
            elif result.get('move_note') and result['move_note'].get('error'):
                output.append(f"📖 中文记谱: 暂无法生成（{result['move_note']['error']}）")
            
            if result['score']:
                if isinstance(result['score'], str) and result['score'].startswith('MateIn'):
                    output.append(f"🏆 评估: 能在{result['score'][6:]}步内将死")
                else:
                    score = result['score']
                    if score > 0:
                        output.append(f"📈 评估: 红方优势 +{score:.2f}")
                    elif score < 0:
                        output.append(f"📉 评估: 黑方优势 {score:.2f}")
                    else:
                        output.append("⚖️  评估: 双方均势")
        else:
            output.append("❌ 无法计算推荐走法")
        
        output.append("=" * 60)
        
        return "\n".join(output)
    
    def quit(self):
        """释放资源"""
        if self.engine:
            self.engine.quit()
            self.engine = None
        logger.info("分析器已关闭")


# 便捷函数
def create_analyzer(engine_path: str, pose_model_path: str, classifier_model_path: str) -> XiangqiAnalyzer:
    """创建分析器实例的便捷函数"""
    return XiangqiAnalyzer(engine_path, pose_model_path, classifier_model_path)


def analyze_image_file(image_path: str, analyzer: XiangqiAnalyzer, think_time: int = 2000) -> Optional[Dict]:
    """分析图片文件的便捷函数（EXIF 方向校正 + HEIC 兼容）"""
    from .image_io import ImageDecodeError, decode_image_file

    try:
        image = decode_image_file(image_path)
    except ImageDecodeError as e:
        logger.error(f"无法读取图片: {image_path}: {e}")
        return None
    
    return analyzer.analyze_image(image, think_time)
