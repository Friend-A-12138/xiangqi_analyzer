"""稳定确认：精确 FEN 连续确认 + RTMP 短窗逐格融合

背景：
- 换局动画/棋子移动动画中间帧的识别结果会抖动，直接送去引擎会 thrashing；
- 低置信度或棋子被遮挡（x）的帧更是不可信，直接拒识。

闸门只做"该不该提交引擎"的判断，不改变检测结果本身。
"""

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional, Tuple

from .chess_validator import validate_fen


def _board_to_fen(board) -> str:
    """把 10×9 棋盘布局转成 FEN 棋盘部分；x 视作未知/空。"""
    rows = []
    for row in board:
        empty = 0
        text = ''
        for cell in row:
            if cell in ('.', 'x'):
                empty += 1
                continue
            if empty:
                text += str(empty)
                empty = 0
            text += cell
        if empty:
            text += str(empty)
        rows.append(text)
    return '/'.join(rows)


class StableFrameGate:
    """按 FEN 连续一致帧数放行的稳定器

    - 连续 stable_frames 次看到同一 FEN → 放行
    - FEN 变化时重新计数
    - reset() 清空状态（例如画面无变化被帧差跳过、或帧被拒识时）
    """

    def __init__(self, stable_frames: int = 3):
        self.stable_frames = max(1, int(stable_frames))
        self.last_fen: Optional[str] = None
        self.count = 0

    def reset(self) -> None:
        self.last_fen = None
        self.count = 0

    def snapshot(self) -> dict:
        return {
            'mode': 'consecutive',
            'stable_frames': self.stable_frames,
            'count': self.count,
            'last_fen': self.last_fen,
        }

    def update(self, fen: Optional[str]) -> Tuple[bool, int]:
        """记录本帧 FEN

        Args:
            fen: 本帧识别出的 FEN；None/空 视为无效并重置

        Returns:
            tuple: (是否放行, 当前连续一致帧数)
        """
        if not fen:
            self.reset()
            return False, 0

        if fen == self.last_fen:
            self.count += 1
        else:
            self.last_fen = fen
            self.count = 1

        return self.count >= self.stable_frames, self.count


@dataclass
class ConsensusResult:
    """一次短窗融合判定的结果。"""

    ready: bool = False
    fen: Optional[str] = None
    candidate_fen: Optional[str] = None
    board: Optional[list] = None
    side: Optional[str] = None
    support_avg: Optional[float] = None
    support_min: Optional[float] = None
    streak: int = 0
    window_samples: int = 0
    sample_used: bool = False
    orientation_unknown: bool = False
    occluded_over_limit: bool = False
    candidate_valid: bool = False
    support_rejected: bool = False
    reason: str = ''


class TemporalConsensusGate:
    """RTMP/眼镜场景的短窗逐格融合确认。

    与精确 FEN 连续门不同，本类把单帧中的 x 视为缺失格子而不是整帧失效，
    在时间窗口内对每个格子按置信度加权投票，只有融合出的合法 FEN 才放行；
    单个坏帧不会清空全部历史，历史按时间窗口自然过期。
    """

    def __init__(self, window_sec: float = 0.5, min_samples: int = 5,
                 min_cell_obs: int = 2, max_occluded_cells: int = 10,
                 confirmations: int = 2, min_support: float = 0.9,
                 clock=None):
        self.window_sec = max(0.05, float(window_sec))
        self.min_samples = max(1, int(min_samples))
        self.min_cell_obs = max(1, int(min_cell_obs))
        self.max_occluded_cells = max(0, int(max_occluded_cells))
        self.confirmations = max(1, int(confirmations))
        self.min_support = max(0.0, min(1.0, float(min_support)))
        self._clock = clock or time.monotonic
        self._samples = []
        self._last_candidate = None
        self._streak = 0
        self._last_result = ConsensusResult()

    def reset(self) -> None:
        self._samples.clear()
        self._last_candidate = None
        self._streak = 0
        self._last_result = ConsensusResult()

    def _prune(self, now: float) -> None:
        cutoff = float(now) - self.window_sec
        self._samples = [
            sample for sample in self._samples if sample[0] >= cutoff]

    @staticmethod
    def _valid_grid(value, rows=10, cols=9):
        if not isinstance(value, (list, tuple)) or len(value) != rows:
            return False
        for row in value:
            if not isinstance(row, (list, tuple)) or len(row) != cols:
                return False
        return True

    @staticmethod
    def _copy_scores(scores):
        return [[float(value) for value in row] for row in scores]

    def update(self, prepared, timestamp=None) -> ConsensusResult:
        """加入一个检测结果并返回当前窗口的融合判定。"""
        now = float(self._clock() if timestamp is None else timestamp)
        self._prune(now)
        result = ConsensusResult()

        orientation_known = prepared.get('orientation_known', True)
        if orientation_known is False:
            result.orientation_unknown = True
        occluded_count = int(prepared.get('occluded_count') or 0)
        if occluded_count > self.max_occluded_cells:
            result.occluded_over_limit = True

        board = prepared.get('board')
        scores = prepared.get('cell_scores')
        if (orientation_known is not False
                and occluded_count <= self.max_occluded_cells
                and self._valid_grid(board)
                and self._valid_grid(scores)):
            self._samples.append((
                now,
                [list(row) for row in board],
                self._copy_scores(scores),
            ))
            result.sample_used = True

        result.window_samples = len(self._samples)
        candidate = None
        support_avg = None
        support_min = None
        reason = ''

        if len(self._samples) < self.min_samples:
            reason = (f"等待短窗样本 {len(self._samples)}/{self.min_samples}")
        else:
            votes = [defaultdict(float) for _ in range(90)]
            observations = [0] * 90
            for _time, sample_board, sample_scores in self._samples:
                for row_index, row in enumerate(sample_board):
                    for col_index, label in enumerate(row):
                        if label == 'x':
                            continue
                        cell = row_index * 9 + col_index
                        weight = float(sample_scores[row_index][col_index])
                        if weight <= 0:
                            weight = 1e-6
                        votes[cell][label] += weight
                        observations[cell] += 1

            if any(count < self.min_cell_obs for count in observations):
                reason = '等待短窗逐格观测'
            else:
                fused = [['.' for _ in range(9)] for _ in range(10)]
                shares = []
                for cell, cell_votes in enumerate(votes):
                    label, weight = max(
                        cell_votes.items(),
                        key=lambda item: (item[1], item[0]))
                    fused[cell // 9][cell % 9] = label
                    total = sum(cell_votes.values())
                    shares.append(weight / total if total else 0.0)
                support_avg = sum(shares) / len(shares) if shares else 0.0
                support_min = min(shares) if shares else 0.0
                candidate = _board_to_fen(fused)
                if len(_board_to_fen(fused).split('/')) != 10:
                    candidate = None
                if candidate is not None:
                    valid, fen_reason = validate_fen(candidate)
                    if not valid:
                        result.reason = f"融合 FEN 非法: {fen_reason}"
                        candidate = None
                    elif support_avg < self.min_support:
                        result.support_rejected = True
                        reason = (
                            f"融合支持度不足 {support_avg:.2f} < "
                            f"{self.min_support:.2f}")
                        candidate = None
                    else:
                        result.candidate_valid = True
                        # 放行时必须让引擎分析融合后的棋盘，而不是当前单帧
                        # prepared（单帧可能仍有错误棋子）。
                        result.board = [list(row) for row in fused]
                if candidate is None and not reason:
                    reason = '等待合法融合 FEN'
                if candidate is None and result.reason:
                    reason = result.reason

        result.candidate_fen = candidate
        result.support_avg = (
            round(support_avg, 4) if support_avg is not None else None)
        result.support_min = (
            round(support_min, 4) if support_min is not None else None)
        result.side = prepared.get('player_side')

        if candidate is not None:
            if candidate == self._last_candidate:
                self._streak += 1
            else:
                self._last_candidate = candidate
                self._streak = 1
        else:
            self._last_candidate = None
            self._streak = 0
        result.streak = self._streak
        result.ready = (
            candidate is not None and self._streak >= self.confirmations)
        result.fen = candidate if result.ready else None
        if result.ready:
            reason = (
                f"短窗融合确认（{result.streak}/{self.confirmations}，"
                f"平均支持度 {result.support_avg:.2f}）")
        result.reason = reason
        self._last_result = result
        return result

    def snapshot(self) -> dict:
        result = self._last_result
        times = sorted(sample[0] for sample in self._samples)
        return {
            'mode': 'consensus',
            'window_sec': self.window_sec,
            'min_samples': self.min_samples,
            'min_cell_obs': self.min_cell_obs,
            'max_occluded_cells': self.max_occluded_cells,
            'confirmations': self.confirmations,
            'min_support': self.min_support,
            'samples_in_window': len(self._samples),
            'covered_sec': (
                round(times[-1] - times[0], 3) if len(times) > 1 else 0.0),
            'candidate_fen': result.candidate_fen,
            'candidate_fen_ready': result.fen,
            'support_avg': result.support_avg,
            'support_min': result.support_min,
            'streak': self._streak,
            'reason': result.reason,
        }


def evaluate_frame_quality(confidence, occluded_count,
                           min_confidence: float = 0.5) -> Tuple[bool, Optional[str]]:
    """整帧质量检查：置信度过低或存在遮挡 → 拒识

    Args:
        confidence: 平均置信度（0-1）
        occluded_count: 被遮挡（x）的格子数
        min_confidence: 置信度下限

    Returns:
        tuple: (是否通过, 拒识原因或 None)
    """
    try:
        occluded = int(occluded_count or 0)
    except (TypeError, ValueError):
        occluded = 0

    if occluded > 0:
        return False, f"遮挡 {occluded} 处"

    try:
        conf = float(confidence)
    except (TypeError, ValueError):
        conf = 0.0

    if conf < float(min_confidence):
        return False, f"置信度 {conf:.2f} < {float(min_confidence):.2f}"

    return True, None
