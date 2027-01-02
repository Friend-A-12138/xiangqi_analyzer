"""监控指标汇总：监控脚本、诊断接口与离线回放共用同一套计数口径。

“检测成功率”定义：``gate_checked / detect_calls``。

- detect_calls：进入检测器并调用 prepare_analysis 的次数；
- gate_checked：检测器返回了棋盘结果、进入质量/FEN/稳定帧判定的次数；
- 检测器返回 None（明确检测失败）的差值计入 detect_failures。

质量拒识、稳定等待、去重和实际引擎提交分别计数，避免把它们混进检测成功率。
"""
from typing import Dict, Mapping, Optional

MONITOR_COUNTER_KEYS = (
    'frame_diff_checked', 'frame_diff_changed', 'frame_diff_skipped',
    'detect_calls', 'gate_checked', 'gate_waiting',
    'gate_rejected_occluded', 'gate_rejected_confidence',
    'gate_rejected_invalid', 'gate_passed', 'fen_dedup_skipped',
    'engine_submitted', 'engine_failures', 'auto_own_move_skipped',
    'auto_transient_rejected', 'auto_stale_result_discarded',
    'ui_guard_blocked', 'variation_triggered',
    'variation_alternative_chosen', 'variation_clicked',
    'variation_no_alternative', 'variation_history_reset',
    'game_history_used', 'game_history_move_appended',
    'game_history_reset',
    'ponder_started', 'ponder_hits',
    'rtmp_starts', 'rtmp_start_failures', 'rtmp_frames_read',
    'rtmp_read_failures', 'rtmp_reconnect_attempts',
    'rtmp_reconnect_success', 'rtmp_reconnect_failures',
    'stream_consensus_samples_used', 'stream_consensus_orientation_unknown',
    'stream_consensus_occluded_over_limit', 'stream_consensus_candidates',
    'stream_consensus_support_rejected', 'stream_consensus_confirmed',
)


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _raw_counters(counters: Optional[Mapping],
                  baseline: Optional[Mapping] = None) -> Dict[str, int]:
    counters = counters or {}
    baseline = baseline or {}
    raw = {}
    for key in MONITOR_COUNTER_KEYS:
        current = _int(counters.get(key, 0))
        if baseline:
            raw[key] = max(0, current - _int(baseline.get(key, 0)))
        else:
            raw[key] = current
    return raw


def build_monitor_counts(counters: Optional[Mapping],
                         baseline: Optional[Mapping] = None) -> dict:
    """把累计计数器转换为窗口计数与比率。

    baseline 为 None 时按累计值计算；传入基线字典时按差值计算（服务重启
    导致的负差值按 0 处理）。
    """
    raw = _raw_counters(counters, baseline)
    attempts = raw['detect_calls']
    prepared = raw['gate_checked']
    rejected_total = (
        raw['gate_rejected_occluded'] + raw['gate_rejected_confidence']
        + raw['gate_rejected_invalid'])
    counts = dict(raw)
    counts.update({
        'detections': attempts,
        'detect_successes': prepared,
        'detect_failures': max(attempts - prepared, 0),
        'detect_success_rate': (prepared / attempts) if attempts else 0.0,
        'valid_fen_rate': (
            (prepared - raw['gate_rejected_invalid']) / prepared
            if prepared else 0.0),
        'gate_rejected_total': rejected_total,
        'gate_pass_rate': (
            raw['gate_passed'] / prepared if prepared else 0.0),
        'frame_diff_hit_rate': (
            raw['frame_diff_changed'] / raw['frame_diff_checked']
            if raw['frame_diff_checked'] else 0.0),
        'frame_diff_skip_rate': (
            raw['frame_diff_skipped'] / raw['frame_diff_checked']
            if raw['frame_diff_checked'] else 0.0),
    })
    return counts


def summarize_stages(current_stages: Optional[Mapping],
                     baseline_stages: Optional[Mapping] = None) -> dict:
    """汇总阶段耗时；有基线时用 total_ms/count 差值计算窗口均值。"""
    current_stages = current_stages or {}
    baseline_stages = baseline_stages or {}
    result = {}
    for name, current in current_stages.items():
        if not isinstance(current, Mapping):
            continue
        base = baseline_stages.get(name) or {}
        current_count = _int(current.get('count', 0))
        base_count = _int(base.get('count', 0))
        count = max(0, current_count - base_count) if baseline_stages else current_count
        if baseline_stages and count > 0 and 'total_ms' in current and 'total_ms' in base:
            total_delta = float(current.get('total_ms', 0.0)) - float(
                base.get('total_ms', 0.0))
            mean_ms = (total_delta / count) if total_delta >= 0 else float(
                current.get('mean_ms', 0.0))
        else:
            mean_ms = float(current.get('mean_ms', 0.0))
        result[name] = {
            'count': count,
            'mean_ms': round(mean_ms, 2),
            'p95_ms': round(float(current.get('p95_ms', 0.0)), 2),
            'max_ms': round(float(current.get('max_ms', 0.0)), 2),
        }
    return result


def _extract(snapshot: Optional[Mapping]):
    snapshot = snapshot or {}
    metrics = snapshot.get('metrics') or {}
    if isinstance(metrics, Mapping):
        counters = metrics.get('counters') or {}
        stages = metrics.get('stages') or {}
    else:
        counters = snapshot.get('counters') or {}
        stages = snapshot.get('stages') or {}
    return counters, stages


def summarize_snapshot(snapshot: Optional[Mapping],
                       baseline: Optional[Mapping] = None) -> dict:
    """把诊断快照（可选基线）汇总成监控脚本使用的结构。"""
    counters, stages = _extract(snapshot)
    base_counters, base_stages = (
        _extract(baseline) if baseline is not None else ({}, {}))
    has_baseline = baseline is not None
    summary = {
        'counters': build_monitor_counts(
            counters, base_counters if has_baseline else None),
        'stages': summarize_stages(
            stages, base_stages if has_baseline else None),
        'ui': (snapshot or {}).get('ui'),
        'variation': (snapshot or {}).get('variation'),
    }
    if has_baseline:
        try:
            current_uptime = float((snapshot or {}).get('metrics', {}).get(
                'uptime_sec', 0.0))
            base_uptime = float((baseline or {}).get('metrics', {}).get(
                'uptime_sec', 0.0))
            summary['window_sec'] = round(max(0.0, current_uptime - base_uptime), 2)
        except (TypeError, ValueError, AttributeError):
            summary['window_sec'] = None
    return summary


def csv_row(snapshot: Optional[Mapping]) -> dict:
    """把一份诊断快照压平成 CSV 行（累计值）。"""
    counts, stages = _extract(snapshot)
    row = build_monitor_counts(counts)
    for stage in ('capture', 'diff', 'detect', 'recognize', 'engine',
                  'render', 'ui_guard', 'auto_verify', 'auto_play', 'total'):
        stage_stats = stages.get(stage) if isinstance(stages, Mapping) else None
        if isinstance(stage_stats, Mapping):
            row[f'{stage}_mean_ms'] = round(float(stage_stats.get('mean_ms', 0.0)), 2)
    ui = snapshot.get('ui') if isinstance(snapshot, Mapping) else None
    if isinstance(ui, Mapping):
        row['ui_state'] = ui.get('state')
        row['ui_blocked'] = ui.get('blocked')
    variation = snapshot.get('variation') if isinstance(snapshot, Mapping) else None
    if isinstance(variation, Mapping):
        row['variation_positions'] = variation.get('positions')
        row['variation_repeated_positions'] = variation.get('repeated_positions')
        row['variation_pause_reason'] = variation.get('pause_reason') or ''
    return row
