"""稳定帧闸门：FEN 连续 N 帧一致才允许提交引擎

背景：
- 换局动画/棋子移动动画中间帧的识别结果会抖动，直接送去引擎会 thrashing；
- 低置信度或棋子被遮挡（x）的帧更是不可信，直接拒识。

闸门只做"该不该提交引擎"的判断，不改变检测结果本身。
"""

from typing import Optional, Tuple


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
