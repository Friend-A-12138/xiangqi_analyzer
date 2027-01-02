"""实时分析判定核心：帧差、质量/FEN 校验、稳定帧闸门与去重

Web 实时分析循环和离线回放基准共用这里的判定逻辑与计数，保证同一序列
在两处的检测、拒识、去重和引擎提交次数口径一致。
"""
from dataclasses import dataclass
from typing import Callable, Optional

from .auto_player import is_opponent_reply
from .board_view import build_board_view
from .chess_validator import CATEGORY_MAP_REVERSE, validate_fen
from .frame_diff import (frame_region_signature, is_frame_changed,
                         roi_from_keypoints)
from .stable_gate import evaluate_frame_quality


@dataclass
class FrameChange:
    """帧差判定结果"""

    changed: bool
    score: float
    signature: object


@dataclass
class PreparedDecision:
    """稳定帧闸门的判定结果

    action:
        rejected_occluded / rejected_confidence / rejected_invalid：
        本帧拒识并清空闸门；
        waiting：已计入本轮连续帧，等待更多一致帧；
        dedup：通过闸门但同 FEN 同执子已分析，跳过引擎；
        auto_own_move：自动下棋己方点击后预期出现的局面，通过闸门但不提交引擎；
        auto_transient：自动下棋等待对手时，既不是己方确认局面也不是对手单步
        回应后的局面，按过渡帧拒绝并重置闸门；
        submit：通过闸门且需要提交引擎；
        stale：实时轮次已变化，不更新闸门也不提交。
    """

    action: str
    fen: Optional[str] = None
    side: Optional[str] = None
    reason: Optional[str] = None
    streak: int = 0
    board: object = None


def check_frame_change(frame, last_roi, last_signature, threshold, metrics) -> FrameChange:
    """按动态 ROI 计算帧差并记录 frame_diff_* 计数"""
    if last_roi is not None:
        signature = frame_region_signature(frame, last_roi)
        changed, score = is_frame_changed(signature, last_signature, threshold)
    else:
        # 还没有由检测结果生成的动态 ROI：先检测一次拿到棋盘位置
        signature = None
        changed, score = True, 0.0

    metrics.count('frame_diff_checked')
    if not changed:
        metrics.count('frame_diff_skipped')
    else:
        metrics.count('frame_diff_changed')
    return FrameChange(changed=changed, score=float(score), signature=signature)


def board_tracking_from_prepared(frame, prepared):
    """用本帧检测到的 keypoints 计算动态 ROI 与帧差签名"""
    roi = roi_from_keypoints(prepared.get('keypoints'),
                             frame.shape[1], frame.shape[0])
    signature = frame_region_signature(frame, roi) if roi else None
    return roi, signature


def consensus_prepared(prepared, decision):
    """用短窗确认的 FEN/棋盘替换单帧 prepared，供引擎分析与结果显示。

    融合结果可能纠正了当前帧的个别错误棋子；引擎必须分析融合后的棋盘，
    否则会出现“显示的是融合 FEN、引擎实际分析单帧错误 FEN”的不一致。
    关键点、原图、耗时等采集信息继续沿用当前帧。
    """
    board = getattr(decision, 'board', None)
    fen = getattr(decision, 'fen', None)
    if not board or not fen:
        return prepared
    board = [list(row) for row in board]
    side = getattr(decision, 'side', None) or prepared.get('player_side')
    board_view = build_board_view(board, side)
    merged = dict(prepared)
    merged.update({
        'fen': fen,
        'board': board,
        'layout_2d': [
            [CATEGORY_MAP_REVERSE.get(cell, cell) for cell in row]
            for row in board],
        'view': [
            [CATEGORY_MAP_REVERSE.get(cell, cell) for cell in row]
            for row in board_view['view']],
        'squares_view': board_view['squares'],
        'orientation': board_view['orientation'],
    })
    return merged


def evaluate_prepared(prepared, *, gate, last_fen, last_side,
                      min_confidence: float, metrics,
                      can_submit: Optional[Callable[[], bool]] = None,
                      auto_expected_fen: Optional[str] = None,
                      auto_expected_board=None,
                      auto_expected_side: Optional[str] = None) -> PreparedDecision:
    """对已检测结果执行质量、FEN、稳定帧闸门与去重判定

    与原有实时循环保持相同的计数顺序与语义：
    gate_checked 在质量校验前计数；拒识会 reset 闸门；通过闸门后先判断
    FEN + 实际执子是否已成功分析过，再决定 dedup / submit。

    auto_expected_fen 用于自动下棋：己方点击后出现的预期局面已由闸门确认，
    但当前轮到对手走子，直接返回 auto_own_move，不占用引擎搜索时间。
    等待对手期间，只有己方确认局面、上一个已分析局面，或由确认局面经过
    对手恰好一步走子得到的新局面可以继续；其它稳定画面按过渡帧拒绝，
    避免引擎在对手回合误搜索。
    """
    metrics.count('gate_checked')
    quality_ok, reason = evaluate_frame_quality(
        prepared.get('confidence'), prepared.get('occluded_count'),
        min_confidence)
    if not quality_ok:
        gate.reset()
        if '遮挡' in str(reason):
            metrics.count('gate_rejected_occluded')
            action = 'rejected_occluded'
        else:
            metrics.count('gate_rejected_confidence')
            action = 'rejected_confidence'
        return PreparedDecision(action=action, reason=reason)

    fen = prepared.get('fen')
    fen_ok, fen_reason = validate_fen(fen)
    if not fen_ok:
        gate.reset()
        metrics.count('gate_rejected_invalid')
        return PreparedDecision(action='rejected_invalid', fen=fen,
                                side=prepared.get('player_side'),
                                reason=fen_reason)

    side = prepared.get('player_side')
    if can_submit is not None and not can_submit():
        return PreparedDecision(action='stale', fen=fen, side=side)

    if auto_expected_fen is not None:
        same_as_last = (fen == last_fen and side == last_side)
        own_move_confirmed = (
            fen == auto_expected_fen
            and (auto_expected_side is None or side == auto_expected_side))
        if not same_as_last and not own_move_confirmed:
            side_ok = auto_expected_side is None or side == auto_expected_side
            is_reply = (
                side_ok and auto_expected_board is not None
                and is_opponent_reply(
                    auto_expected_board, prepared.get('board'),
                    auto_expected_side or side))
            if not is_reply:
                gate.reset()
                metrics.count('auto_transient_rejected')
                return PreparedDecision(
                    action='auto_transient', fen=fen, side=side,
                    reason='等待对手走子，忽略未确认的过渡局面')

    passed, streak = gate.update(fen)
    if not passed:
        metrics.count('gate_waiting')
        return PreparedDecision(action='waiting', fen=fen, side=side, streak=streak)

    if fen == last_fen and side == last_side:
        metrics.count('gate_passed')
        metrics.count('fen_dedup_skipped')
        return PreparedDecision(action='dedup', fen=fen, side=side, streak=streak)

    if (auto_expected_fen is not None and fen == auto_expected_fen
            and (auto_expected_side is None or side == auto_expected_side)):
        metrics.count('gate_passed')
        metrics.count('auto_own_move_skipped')
        return PreparedDecision(action='auto_own_move', fen=fen, side=side,
                                streak=streak)

    metrics.count('gate_passed')
    metrics.count('engine_submitted')
    return PreparedDecision(action='submit', fen=fen, side=side, streak=streak)


def evaluate_stream_consensus(prepared, *, gate, last_fen, last_side,
                              metrics, sample_time=None, can_submit=None):
    """对 RTMP/眼镜帧执行短窗逐格融合确认。

    与 evaluate_prepared 的区别：单帧质量/FEN 问题不再整帧拒识，而是作为
    逐格证据进入时间窗口；只有融合后的合法 FEN 且连续确认才放行。引擎提交
    与 FEN+执子去重语义保持一致。
    """
    metrics.count('gate_checked')
    if can_submit is not None and not can_submit():
        return PreparedDecision(action='stale')
    result = gate.update(prepared, timestamp=sample_time)
    if result.sample_used:
        metrics.count('stream_consensus_samples_used')
    if result.orientation_unknown:
        metrics.count('stream_consensus_orientation_unknown')
    if result.occluded_over_limit:
        metrics.count('stream_consensus_occluded_over_limit')
    if result.candidate_valid:
        metrics.count('stream_consensus_candidates')
    if result.support_rejected:
        metrics.count('stream_consensus_support_rejected')
    side = prepared.get('player_side') or result.side
    if not result.ready:
        metrics.count('gate_waiting')
        return PreparedDecision(
            action='waiting', fen=result.candidate_fen, side=side,
            reason=result.reason, streak=result.streak)

    metrics.count('gate_passed')
    metrics.count('stream_consensus_confirmed')
    fen = result.fen
    approved_board = [list(row) for row in result.board] if result.board else None
    if fen == last_fen and side == last_side:
        metrics.count('fen_dedup_skipped')
        return PreparedDecision(
            action='dedup', fen=fen, side=side, streak=result.streak,
            board=approved_board)

    metrics.count('engine_submitted')
    return PreparedDecision(
        action='submit', fen=fen, side=side, streak=result.streak,
        board=approved_board)
