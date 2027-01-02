"""按输入源选择稳定确认策略。

- 兼容模式 legacy：所有实时源使用旧的 stable_frame_count 精确 FEN 连续确认；
- 分场景模式 scene：
  * emulator 使用连续确认，帧数取 emulator_stable_frame_count（默认 2）；
  * stream 使用 TemporalConsensusGate（RTMP/眼镜短窗逐格融合）；
  * screen 保留 stable_frame_count。
"""
from typing import Optional

from .stable_gate import StableFrameGate, TemporalConsensusGate


def scene_stability_enabled(config) -> bool:
    return str((config or {}).get('stability_policy', 'legacy')) == 'scene'


def uses_temporal_consensus(config) -> bool:
    return (scene_stability_enabled(config)
            and str((config or {}).get('source_type', 'file')) == 'stream')


def gate_mode(config) -> str:
    return 'consensus' if uses_temporal_consensus(config) else 'consecutive'


def frame_gate_frames(config) -> int:
    config = config or {}
    if (scene_stability_enabled(config)
            and config.get('source_type') == 'emulator'):
        return max(1, int(config.get('emulator_stable_frame_count', 2)))
    return max(1, int(config.get('stable_frame_count', 3)))


def build_stability_gate(config) -> Optional[object]:
    """按配置创建稳定确认对象；兼容旧测试/旧配置。"""
    config = config or {}
    if uses_temporal_consensus(config):
        return TemporalConsensusGate(
            window_sec=float(config.get('stream_consensus_window_sec', 0.5)),
            min_samples=int(config.get('stream_consensus_min_samples', 5)),
            min_cell_obs=int(config.get('stream_consensus_min_cell_obs', 2)),
            max_occluded_cells=int(
                config.get('stream_consensus_max_occluded_cells', 10)),
            confirmations=int(
                config.get('stream_consensus_confirmations', 2)),
            min_support=float(
                config.get('stream_consensus_min_support', 0.9)),
        )
    return StableFrameGate(frame_gate_frames(config))
