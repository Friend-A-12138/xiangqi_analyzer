"""回放 RTMP 录像，复现实时判定链路并保存失败帧与识别率报告。

流程与 Web 实时循环的 RTMP 分支一致：

    界面保护 -> 动态 ROI 帧差 -> 棋盘检测 -> 质量/FEN 校验
    -> 连续稳定帧闸门 -> FEN 去重 -> 引擎提交

会对每个采样帧保存判定结果（``frames.jsonl``）；对检测器失败、遮挡、
低置信度和非法 FEN 帧保存**未叠加标注的原始帧**到 ``failures/``，并生成
``failure_index.csv``、``summary.json`` 与 ``report.md``。界面保护拦截帧
另行保存到 ``blocked/``，但不算作棋盘识别失败。

用法（仓库根目录）::

    python scripts/rtmp/run_rtmp_replay.py \
        --recording replay_sets/rtmp_20270102_1225/recording.json \
        --config config/config.json --output replay_sets/rtmp_20270102_1225/analysis \
        --every 1.0

回放数据与相机原帧含用户画面，默认放在已忽略的 ``replay_sets/``；不要
未经同意上传到 git 或 issue。
"""

import argparse
import csv
import hashlib
import json
import logging
import shutil
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from src.chess_analyzer import XiangqiAnalyzer  # noqa: E402
from src.config import (analysis_interval_for_config, load_config,  # noqa: E402
                        normalize_config)
from src.metrics import metrics  # noqa: E402
from src.monitoring import build_monitor_counts, summarize_stages  # noqa: E402
from src.realtime_pipeline import (board_tracking_from_prepared,  # noqa: E402
                                   check_frame_change, consensus_prepared,
                                   evaluate_prepared,
                                   evaluate_stream_consensus)
from src.stability import (build_stability_gate, gate_mode,  # noqa: E402
                           uses_temporal_consensus)
from src.ui_state import UiStateDetector  # noqa: E402

logger = logging.getLogger(__name__)

ACTION_FAILURE_TYPES = {
    'detection_failed': 'detector_failed',
    'rejected_occluded': 'occluded',
    'rejected_confidence': 'low_confidence',
    'rejected_invalid': 'invalid_fen',
}
FAILURE_TYPE_LABELS = {
    'detector_failed': '检测器失败/未检测到棋盘',
    'occluded': '棋盘被遮挡',
    'low_confidence': '平均置信度低于阈值',
    'invalid_fen': 'FEN 不合法',
}
FAILURE_ORDER = (
    'detector_failed', 'occluded', 'low_confidence', 'invalid_fen')


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def resolve_path(path_value) -> str:
    """相对路径优先按仓库根目录解析；不存在时保留调用方给出的形式。"""
    if not str(path_value or '').strip():
        return ''
    path = Path(str(path_value or ''))
    if path.is_absolute():
        return str(path)
    candidate = ROOT / path
    return str(candidate if candidate.exists() else path)


def file_sha256(path) -> str:
    try:
        digest = hashlib.sha256()
        with Path(path).open('rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ''


def summarize_values(values) -> dict:
    values = sorted(float(value) for value in values
                    if value is not None and value == value)
    if not values:
        return {'count': 0, 'mean_ms': None, 'median_ms': None,
                'p95_ms': None, 'min_ms': None, 'max_ms': None}
    index = int(round(0.95 * (len(values) - 1)))
    return {
        'count': len(values),
        'mean_ms': round(statistics.mean(values), 2),
        'median_ms': round(statistics.median(values), 2),
        'p95_ms': round(values[index], 2),
        'min_ms': round(values[0], 2),
        'max_ms': round(values[-1], 2),
    }


def absolute_time(anchor_iso, offset_sec):
    """把相对录像时间换算为绝对时间；没有录制起始时间时返回 None。"""
    if not anchor_iso:
        return None
    try:
        anchor = datetime.fromisoformat(str(anchor_iso))
    except ValueError:
        return None
    return (anchor + timedelta(seconds=float(offset_sec))).isoformat(
        timespec='milliseconds')


def load_recording(manifest_path):
    """读取 recording.json 的分段及开始时间索引。"""
    if not manifest_path:
        return {}, None
    path = Path(manifest_path)
    if not path.exists():
        raise FileNotFoundError(f'录制 manifest 不存在: {path}')
    data = json.loads(path.read_text(encoding='utf-8'))
    segments = {}
    for item in data.get('segments') or []:
        if not isinstance(item, dict):
            continue
        name = Path(str(item.get('file') or item.get('path') or '')).name
        if name:
            segments[name] = item
    return segments, data


def resolve_recording_videos(manifest, manifest_path):
    """按 manifest 里的分段顺序解析实际存在的视频路径。"""
    result = []
    manifest_dir = Path(manifest_path).resolve().parent if manifest_path else None
    for item in (manifest or {}).get('segments') or []:
        if not isinstance(item, dict):
            continue
        recorded = item.get('path')
        candidates = []
        if recorded:
            candidates.append(Path(recorded))
        if manifest_dir and item.get('file'):
            candidates.append(manifest_dir / item['file'])
        for candidate in candidates:
            if candidate.exists():
                result.append(candidate)
                break
    return result


def _prepare_output(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for dirname in ('failures', 'blocked'):
        path = out_dir / dirname
        if path.exists():
            shutil.rmtree(path)
    for name in ('summary.json', 'frames.jsonl', 'failure_index.csv',
                 'report.md'):
        path = out_dir / name
        if path.exists():
            path.unlink()


def _save_image(frame, path: Path, quality: int) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return bool(cv2.imwrite(
            str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)]))
    except Exception as exc:
        logger.warning(f'保存原帧失败: {path}: {exc}')
        return False


def _prepared_details(prepared):
    if not prepared:
        return {}
    timings = prepared.get('timings') or {}
    confidence = prepared.get('confidence')
    occluded = prepared.get('occluded_count')
    return {
        'fen': prepared.get('fen'),
        'confidence': float(confidence) if confidence is not None else None,
        'occluded_count': int(occluded) if occluded is not None else None,
        'player_side': prepared.get('player_side'),
        'player_side_mode': prepared.get('player_side_mode'),
        'detect_ms': round(float(timings.get('detect', 0.0)) * 1000, 2),
        'recognize_ms': round(
            float(timings.get('recognize', 0.0)) * 1000, 2),
    }


def _json_default(value):
    """兼容 ONNX/NumPy 标量；其余对象退化为字符串，保证报告可落盘。"""
    item = getattr(value, 'item', None)
    if callable(item):
        try:
            return item()
        except Exception:
            pass
    return str(value)


def _provider_info(analyzer, config):
    info = {
        'requested': list(config.get('onnx_providers') or []),
        'available': [],
        'effective': [],
        'sessions': None,
        'runtime_version': None,
    }
    try:
        import onnxruntime as ort
        info['runtime_version'] = ort.__version__
        info['available'] = list(ort.get_available_providers())
    except Exception as exc:
        info['error'] = str(exc)
    try:
        from src import onnx_runtime
        info['effective'] = list(onnx_runtime.current_providers() or [])
    except Exception:
        pass
    detector = getattr(analyzer, 'detector', None)
    detector_info = getattr(detector, 'provider_info', None)
    if isinstance(detector_info, dict):
        info['effective'] = list(
            detector_info.get('effective') or info['effective'])
        info['sessions'] = detector_info.get('sessions')
        if detector_info.get('requested'):
            info['requested'] = list(detector_info['requested'])
        if detector_info.get('available'):
            info['available'] = list(detector_info['available'])
    return info


def _model_info(config):
    pose_path = resolve_path(config.get('pose_model_path', ''))
    classifier_path = resolve_path(config.get('classifier_model_path', ''))
    return {
        'pose': {
            'path': pose_path,
            'exists': Path(pose_path).is_file(),
            'sha256': file_sha256(pose_path),
        },
        'classifier': {
            'path': classifier_path,
            'exists': Path(classifier_path).is_file(),
            'sha256': file_sha256(classifier_path),
        },
    }


def _failure_breakdown(counts):
    counts_by_type = {
        'detector_failed': counts.get('detect_failures', 0),
        'occluded': counts.get('gate_rejected_occluded', 0),
        'low_confidence': counts.get('gate_rejected_confidence', 0),
        'invalid_fen': counts.get('gate_rejected_invalid', 0),
    }
    total = sum(counts_by_type.values())
    attempts = counts.get('detections', 0) or 0
    checked = counts.get('detect_successes', 0) or 0
    breakdown = {}
    for name in FAILURE_ORDER:
        count = counts_by_type[name]
        breakdown[name] = {
            'label': FAILURE_TYPE_LABELS[name],
            'count': count,
            'share_of_failures': (count / total) if total else 0.0,
            'rate_of_detection_attempts': (
                count / attempts if attempts else 0.0),
            'rate_of_gate_checked': (
                count / checked if checked and name != 'detector_failed'
                else 0.0),
        }
    return total, breakdown


def build_summary(rows, *, videos, config, counts, stages, args,
                  started_at, finished_at, provider, recording,
                  warmup_result, failure_examples, blocked_examples,
                  failure_saved_count, blocked_saved_count):
    """生成聚合摘要；明细保存在 frames.jsonl 与 failure_index.csv。"""
    replay_config = {**config, 'source_type': 'stream'}
    use_consensus = uses_temporal_consensus(replay_config)
    total_failures, failure_breakdown = _failure_breakdown(counts)
    failure_detail_counts = defaultdict(int)
    for row in rows:
        if row.get('failure_type'):
            failure_detail_counts[str(
                row.get('failure_detail') or '未提供原因')] += 1
    failure_detail_counts = [
        {'detail': detail, 'count': count}
        for detail, count in sorted(
            failure_detail_counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    ui_match_counts = defaultdict(int)
    for row in rows:
        if row.get('action') == 'ui_guard_blocked':
            ui_match_counts[str(row.get('ui_matched') or 'unknown')] += 1
    ui_match_counts = dict(sorted(
        ui_match_counts.items(), key=lambda item: (-item[1], item[0])))
    wall = summarize_values(row.get('wall_ms') for row in rows)
    latency = {
        'wall_per_sample': wall,
        'ui_guard': summarize_values(
            row.get('ui_guard_ms') for row in rows),
        'prepare': summarize_values(
            row.get('prepare_wall_ms') for row in rows),
        'detect': summarize_values(
            row.get('detect_ms') for row in rows),
        'recognize': summarize_values(
            row.get('recognize_ms') for row in rows),
        'finish': summarize_values(
            row.get('finish_wall_ms') for row in rows),
        'engine': summarize_values(
            row.get('engine_ms') for row in rows),
    }
    think_time = (args.think_time if args.think_time is not None
                  else config.get('think_time', 2000))
    engine_path = resolve_path(config.get('engine_path', ''))
    videos_info = []
    for item in videos:
        info = dict(item)
        info['path'] = str(info.get('path'))
        videos_info.append(info)
    recording_info = {
        'status': (recording or {}).get('status'),
        'target_duration_sec': (recording or {}).get('target_duration_sec'),
        'total_duration_sec': (recording or {}).get('total_duration_sec'),
        'segment_count': (recording or {}).get('segment_count'),
        'stream_error_count': (recording or {}).get('stream_error_count'),
        'attempt_count': len((recording or {}).get('attempts') or []),
        'source_url': (recording or {}).get('url'),
    }
    summary = {
        'meta': {
            'kind': 'rtmp_video_replay',
            'started_at': started_at,
            'finished_at': finished_at,
            'config_path': str(args.config),
            'recording_manifest': str(args.recording) if args.recording else None,
            'recording': recording_info,
            'videos': videos_info,
            'sampling': {
                'every_sec': float(args.every),
                'max_frames': int(args.max_frames),
                'sampled_frames': len(rows),
                'ui_guard_enabled': not bool(args.no_ui_guard),
                'ui_generic_overlay': False,
                'frame_diff_enabled': (
                    not bool(args.no_frame_diff) and not use_consensus),
                'stability_policy': replay_config.get('stability_policy'),
                'stability_mode': gate_mode(replay_config),
                'frame_diff_threshold': (
                    args.frame_diff_threshold if args.frame_diff_threshold
                    is not None else None),
                'engine_enabled': True,
                'warmup_enabled': not bool(args.no_warmup),
                'warmup': warmup_result,
                'failure_image_limit': int(args.max_failure_images),
                'examples_per_type': int(args.examples_per_type),
            },
        },
        'config': {
            'source_type': config.get('source_type'),
            'player_side': config.get('player_side'),
            'think_time_ms': int(think_time),
            'analysis_interval_sec': config.get('analysis_interval'),
            'stability_policy': replay_config.get('stability_policy'),
            'stability_mode': gate_mode(replay_config),
            'effective_sampling_interval_sec': float(args.every),
            'emulator_stable_frame_count': replay_config.get(
                'emulator_stable_frame_count'),
            'stream_analysis_interval': replay_config.get(
                'stream_analysis_interval'),
            'stream_consensus_window_sec': replay_config.get(
                'stream_consensus_window_sec'),
            'stream_consensus_min_samples': replay_config.get(
                'stream_consensus_min_samples'),
            'stream_consensus_min_cell_obs': replay_config.get(
                'stream_consensus_min_cell_obs'),
            'stream_consensus_max_occluded_cells': replay_config.get(
                'stream_consensus_max_occluded_cells'),
            'stream_consensus_confirmations': replay_config.get(
                'stream_consensus_confirmations'),
            'stream_consensus_min_support': replay_config.get(
                'stream_consensus_min_support'),
            'stable_frame_count': config.get('stable_frame_count'),
            'min_confidence': config.get('min_confidence'),
            'frame_diff_threshold_stream': config.get(
                'frame_diff_thresholds', {}).get('stream'),
            'uci_options': config.get('uci_options'),
            'allow_mock_detector': config.get('allow_mock_detector'),
        },
        'models': _model_info(config),
        'onnx': provider,
        'engine': {
            'path': engine_path,
            'exists': Path(engine_path).is_file(),
            'sha256': file_sha256(engine_path),
            'uci_options': config.get('uci_options'),
            'think_time_ms': int(think_time),
        },
        'counts': counts,
        'failure_total': total_failures,
        'failure_breakdown': failure_breakdown,
        'failure_detail_counts': failure_detail_counts,
        'rate_summary': {
            'detection_success_rate': counts.get('detect_success_rate', 0.0),
            'valid_fen_rate': counts.get('valid_fen_rate', 0.0),
            'quality_pass_rate': (
                (counts.get('detect_successes', 0)
                 - counts.get('gate_rejected_occluded', 0)
                 - counts.get('gate_rejected_confidence', 0)
                 - counts.get('gate_rejected_invalid', 0))
                / counts.get('detect_successes', 1)
                if counts.get('detect_successes') else 0.0),
            'gate_pass_rate': counts.get('gate_pass_rate', 0.0),
            'frame_diff_hit_rate': counts.get('frame_diff_hit_rate', 0.0),
            'ui_guard_blocked_rate': (
                counts.get('ui_guard_blocked', 0) / len(rows)
                if rows else 0.0),
        },
        'latency_ms': latency,
        'metrics_stages': stages,
        'failures': {
            'total_events': total_failures,
            'saved_frames': failure_saved_count,
            'examples_by_type': failure_examples,
            'failure_index_csv': 'failure_index.csv',
            'frames_jsonl': 'frames.jsonl',
        },
        'ui_guard': {
            'blocked_frames': counts.get('ui_guard_blocked', 0),
            'saved_frames': blocked_saved_count,
            'matched_counts': ui_match_counts,
            'examples': blocked_examples,
        },
        'artifacts': {
            'summary_json': 'summary.json',
            'frames_jsonl': 'frames.jsonl',
            'failure_index_csv': 'failure_index.csv',
            'report_markdown': 'report.md',
            'failures_dir': 'failures',
            'blocked_dir': 'blocked',
        },
    }
    return summary


def _write_csv(rows, path: Path) -> None:
    failures = [row for row in rows if row.get('failure_type')]
    fieldnames = [
        'sequence', 'segment', 'frame_index', 'source_time_sec', 'recorded_at',
        'failure_type', 'failure_detail', 'action', 'confidence',
        'occluded_count', 'player_side', 'fen', 'image_path',
        'detect_ms', 'recognize_ms', 'prepare_wall_ms', 'wall_ms',
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames,
                                extrasaction='ignore')
        writer.writeheader()
        for row in failures:
            writer.writerow(row)


def _fmt_pct(value) -> str:
    return f'{float(value or 0.0) * 100:.1f}%'


def _fmt_ms(value) -> str:
    return '-' if value is None else f'{float(value):.1f}'


def build_markdown(summary: dict) -> str:
    """把统计和典型失败帧写成便于审阅的 Markdown 报告。"""
    meta = summary['meta']
    counts = summary['counts']
    lines = [
        '# 眼镜 RTMP 回放识别率报告',
        '',
        f"- 回放时间：{meta['started_at']} 至 {meta['finished_at']}",
        f"- 采样帧数：**{meta['sampling']['sampled_frames']}**"
        f"（每 {meta['sampling']['every_sec']:g}s 取一帧；"
        f"引擎={'开启' if meta['sampling']['engine_enabled'] else '关闭'}）",
        f"- 模型：`{summary['models']['pose']['path']}`；"
        f"`{summary['models']['classifier']['path']}`",
        f"- ONNX Runtime：请求 {summary['onnx']['requested']}，"
        f"实际 {summary['onnx']['effective']}，"
        f"可用 {summary['onnx']['available']}",
        f"- 引擎：`{summary['engine']['path']}`，"
        f"think_time={summary['engine']['think_time_ms']}ms，"
        f"UCI={summary['engine']['uci_options']}",
        f"- 检查配置：player_side={summary['config']['player_side']}，"
        f"stability_policy={summary['config']['stability_policy']}（"
        f"{summary['config']['stability_mode']}），"
        f"stable_frame_count={summary['config']['stable_frame_count']}，"
        f"min_confidence={summary['config']['min_confidence']}，"
        f"界面保护={'开启' if meta['sampling']['ui_guard_enabled'] else '关闭'}，"
        f"通用遮罩={'关闭（RTMP 只用模板）' if not meta['sampling']['ui_generic_overlay'] else '开启'}，"
        f"帧差={'开启' if meta['sampling']['frame_diff_enabled'] else '关闭'}",
        '',
        '## 1. 样本概览',
        '',
        '| 录像文件 | 媒体时长(s) | fps | 采样帧 |',
        '|---|---:|---:|---:|',
    ]
    for video in meta['videos']:
        lines.append(
            f"| `{video.get('file')}` | {video.get('duration_sec', 0):.2f} | "
            f"{video.get('fps', 0):.2f} | {video.get('sampled_frames', 0)} |")
    lines += [
        '',
        f"录制状态：**{meta['recording'].get('status') or '未提供 manifest'}**；"
        f"目标 {meta['recording'].get('target_duration_sec')}s，"
        f"有效 {meta['recording'].get('total_duration_sec')}s，"
        f"分段 {meta['recording'].get('segment_count')} 个，"
        f"断流/输入错误 {meta['recording'].get('stream_error_count')} 次。"
        '断流属于采集链路事件，不计入视觉识别率；实时断线/重连另由 T03 '
        '监控采集。',
        '',
        '## 2. 检测与闸门',
        '',
        '| 指标 | 数值 | 定义 |',
        '|---|---:|---|',
        f"| 进入检测 {counts.get('detections', 0)} 次 | "
        f"{counts.get('detections', 0)} | 帧差变化后调用 prepare_analysis |",
        f"| 检测成功 {counts.get('detect_successes', 0)} 次 | "
        f"{counts.get('detect_successes', 0)} | 返回棋盘结果并进入质量/FEN 判定 |",
        f"| 检测成功率 | **{_fmt_pct(counts.get('detect_success_rate'))}** | "
        f"gate_checked / detect_calls |",
        f"| 检测器失败 | {counts.get('detect_failures', 0)} | "
        f"prepare_analysis 返回 None |",
        f"| 遮挡拒识 | {counts.get('gate_rejected_occluded', 0)} | "
        f"occluded_count > 0 |",
        f"| 低置信度拒识 | {counts.get('gate_rejected_confidence', 0)} | "
        f"confidence < min_confidence |",
        f"| 非法 FEN 拒识 | {counts.get('gate_rejected_invalid', 0)} | "
        f"棋盘布局未通过 FEN 校验 |",
        f"| 稳定等待 / 通过 | {counts.get('gate_waiting', 0)} / "
        f"{counts.get('gate_passed', 0)} | 连续一致计数 / 闸门放行 |",
        f"| FEN 去重 | {counts.get('fen_dedup_skipped', 0)} | "
        f"同 FEN+执子已分析，跳过引擎 |",
        f"| 实际提交引擎 | {counts.get('engine_submitted', 0)} | "
        f"包含去重后真正调用 finish_analysis 的次数 |",
        f"| 界面保护拦截 | {counts.get('ui_guard_blocked', 0)} | "
        f"结算/弹窗等非对局画面，不进入检测 |",
        f"| 帧差跳过 | {counts.get('frame_diff_skipped', 0)} | "
        f"画面无变化，不计入检测尝试 |",
        '',
        '> “检测成功率”只表示检测器返回了棋盘结果，不代表棋盘可用于分析；'
        '是否可信还要看质量/FEN 拒识、`gate_passed` 与实际引擎提交。',
        '',
        '## 3. 失败分类',
        '',
        '“占失败比例”分母为本次四类失败总数；“占检测尝试”分母为 detect_calls。',
        '',
        '| 失败类型 | 次数 | 占失败比例 | 占检测尝试 |',
        '|---|---:|---:|---:|',
    ]
    for name in FAILURE_ORDER:
        item = summary['failure_breakdown'][name]
        lines.append(
            f"| {item['label']} (`{name}`) | {item['count']} | "
            f"{_fmt_pct(item['share_of_failures'])} | "
            f"{_fmt_pct(item['rate_of_detection_attempts'])} |")
    lines += [
        f"| **合计** | **{summary['failure_total']}** | 100.0% | - |",
        '',
        '### 失败原因细分',
        '',
    ]
    detail_counts = summary.get('failure_detail_counts') or []
    if detail_counts:
        lines += ['| 失败原因/校验结果 | 次数 |', '|---|---:|']
        for item in detail_counts[:20]:
            lines.append(f"| {item['detail']} | {item['count']} |")
        if len(detail_counts) > 20:
            lines.append(f"| 其余 {len(detail_counts) - 20} 种原因 | - |")
        lines.append('')
    else:
        lines += ['本次没有失败原因明细。', '']
    ranked = sorted(
        ((name, item['count']) for name, item in
         summary['failure_breakdown'].items() if item['count']),
        key=lambda item: (-item[1], item[0]))
    if ranked:
        ranking_text = ' > '.join(
            f"{name}（{count}）" for name, count in ranked)
        lines += [
            f"**按失败事件数的初步排序（计数排序，不等同于因果）**："
            f"{ranking_text}。",
            '',
        ]
    lines += [
        '## 4. 时延',
        '',
        '| 阶段 | n | 均值(ms) | 中位数(ms) | P95(ms) | 最大(ms) |',
        '|---|---:|---:|---:|---:|---:|',
    ]
    labels = {
        'wall_per_sample': '每采样帧墙钟（含引擎）',
        'ui_guard': '界面保护',
        'prepare': 'prepare 检测准备（含失败调用）',
        'detect': '检测器整体',
        'recognize': '棋子分类/透视',
        'finish': 'finish 引擎调用',
        'engine': '引擎搜索',
    }
    for key, label in labels.items():
        item = summary['latency_ms'][key]
        lines.append(
            f"| {label} | {item.get('count', 0)} | "
            f"{_fmt_ms(item.get('mean_ms'))} | {_fmt_ms(item.get('median_ms'))} | "
            f"{_fmt_ms(item.get('p95_ms'))} | {_fmt_ms(item.get('max_ms'))} |")
    lines += [
        '',
        '> 这是离线逐帧处理的墙钟统计；P95 为样本排序后的最近秩值，'
        '不是服务进程的滑动窗口 P95。实时服务的分段数据见 T03 监控 JSON。',
        '',
        '## 5. 典型失败帧',
        '',
    ]
    if not summary['failure_total']:
        lines.append('本次没有识别失败事件。')
    for name in FAILURE_ORDER:
        item = summary['failure_breakdown'][name]
        examples = summary['failures']['examples_by_type'].get(name) or []
        if not examples:
            continue
        lines.append(f"### {item['label']}（{item['count']} 次）")
        lines.append('')
        for example in examples:
            time_text = example.get('recorded_at') or '未知绝对时间'
            detail = example.get('failure_detail') or ''
            lines.append(
                f"- 帧 #{example.get('sequence')}，录像时间 "
                f"{float(example.get('source_time_sec') or 0):.3f}s"
                f"（{time_text}）：{detail}；"
                f"confidence={example.get('confidence')}，"
                f"occluded={example.get('occluded_count')}")
            if example.get('image_path'):
                lines.append(f"  ![frame {example.get('sequence')}]"
                             f"({example['image_path']})")
        lines.append('')
    if summary['ui_guard']['examples']:
        lines += ['## 6. 界面保护拦截帧', '']
        matched = summary['ui_guard'].get('matched_counts') or {}
        if matched:
            matched_text = '、'.join(
                f"`{name}` {count} 帧" for name, count in matched.items())
            lines += [f"命中的界面来源：{matched_text}。", '']
        for example in summary['ui_guard']['examples']:
            lines.append(
                f"- 帧 #{example.get('sequence')}，"
                f"{example.get('ui_state')} / {example.get('ui_matched')}；"
                f"录像时间 {float(example.get('source_time_sec') or 0):.3f}s")
            if example.get('image_path'):
                lines.append(f"  ![blocked {example.get('sequence')}]"
                             f"({example['image_path']})")
        lines.append('')
    lines += [
        '## 7. 产物与解读边界',
        '',
        '- 逐帧判定：`frames.jsonl`；失败索引：`failure_index.csv`；'
        '原帧：`failures/`；界面保护帧：`blocked/`。',
        '- 绝对时间由录制 manifest 的分段开始时间加录像内时间近似得到；'
        '录像内时间是逐帧相对时间，精确到帧间隔级别。',
        '- 本报告是离线回放的检测/识别结果，不包含实时播放期间 RTMP '
        '读取失败与重连；后者请与 T03 实时监控 JSON/CSV 一起判断。',
        '- 失败原因只按当前实现的质量门和 FEN 校验归类，不表示已经确定'
        '模型、阈值、ROI 或采集参数的根因；需要结合失败帧再决定改动。',
        '',
    ]
    return '\n'.join(lines)


def _examples(rows, limit: int, path_key='image_path'):
    grouped = defaultdict(list)
    for row in rows:
        failure_type = row.get('failure_type')
        if failure_type and len(grouped[failure_type]) < limit:
            grouped[failure_type].append({
                'sequence': row.get('sequence'),
                'recorded_at': row.get('recorded_at'),
                'source_time_sec': row.get('source_time_sec'),
                'failure_detail': row.get('failure_detail'),
                'confidence': (
                    round(float(row['confidence']), 3)
                    if row.get('confidence') is not None else None),
                'occluded_count': row.get('occluded_count'),
                'fen': row.get('fen'),
                'action': row.get('action'),
                'image_path': row.get(path_key),
            })
    return dict(grouped)


def _blocked_examples(rows, limit: int):
    examples = []
    for row in rows:
        if row.get('action') != 'ui_guard_blocked':
            continue
        if len(examples) >= limit:
            break
        examples.append({
            'sequence': row.get('sequence'),
            'recorded_at': row.get('recorded_at'),
            'source_time_sec': row.get('source_time_sec'),
            'ui_state': row.get('ui_state'),
            'ui_matched': row.get('ui_matched'),
            'image_path': row.get('ui_image_path'),
        })
    return examples


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description='回放眼镜 RTMP 录像并保存失败帧/识别率报告')
    parser.add_argument(
        '--video', action='append', default=[],
        help='录像文件（可重复）；不传时从 --recording 的 segments 推导')
    parser.add_argument(
        '--recording', default='',
        help='record_rtmp.py 生成的 recording.json，用于分段顺序和绝对时间')
    parser.add_argument(
        '--recording-start', default='',
        help='没有 manifest 且只有一个视频时，手动指定录制开始时间 ISO8601')
    parser.add_argument(
        '--config', default='config/config.json',
        help='检测器/引擎配置（默认 config/config.json）')
    parser.add_argument(
        '--output', default='replay_sets/rtmp_analysis',
        help='输出目录（默认 replay_sets/rtmp_analysis）')
    parser.add_argument(
        '--every', type=float, default=None,
        help='抽样间隔秒（默认：分场景 RTMP 使用 stream_analysis_interval，'
             '其他/兼容模式为 1.0）')
    parser.add_argument(
        '--max-frames', type=int, default=0,
        help='最多采样帧数，0 表示处理全部')
    parser.add_argument(
        '--think-time', type=int, default=None,
        help='回放引擎思考时间 ms，默认使用配置文件')
    parser.add_argument(
        '--no-ui-guard', action='store_true', help='关闭界面保护（仅诊断用）')
    parser.add_argument(
        '--no-frame-diff', action='store_true', help='关闭帧差跳过')
    parser.add_argument(
        '--frame-diff-threshold', type=float, default=None,
        help='覆盖 stream 帧差阈值；默认取配置 frame_diff_thresholds.stream')
    parser.add_argument(
        '--no-warmup', action='store_true', help='跳过模型预热')
    parser.add_argument(
        '--image-quality', type=int, default=95,
        help='失败帧 JPEG 质量（默认 95）')
    parser.add_argument(
        '--max-failure-images', type=int, default=0,
        help='最多保存多少张失败帧，0 表示全部保存')
    parser.add_argument(
        '--max-blocked-images', type=int, default=100,
        help='最多保存多少张界面保护原帧（默认 100，0 表示不保存）')
    parser.add_argument(
        '--examples-per-type', type=int, default=5,
        help='报告中每种失败类型最多嵌入的典型帧数')
    parser.add_argument(
        '--overwrite', action='store_true',
        help='覆盖已有输出目录中由本脚本生成的文件')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.every is not None and args.every < 0.05:
        print('--every 至少为 0.05 秒')
        return 2
    if args.max_frames < 0 or args.max_failure_images < 0:
        print('--max-frames/--max-failure-images 不能为负数')
        return 2
    if not 1 <= args.image_quality <= 100:
        print('--image-quality 必须在 1–100')
        return 2
    if args.think_time is not None and args.think_time <= 0:
        print('--think-time 必须大于 0')
        return 2

    output_dir = Path(args.output)
    if not output_dir.is_absolute():
        output_dir = ROOT / output_dir
    if output_dir.exists() and any(
            (output_dir / name).exists()
            for name in ('summary.json', 'report.md', 'failures', 'blocked')):
        if not args.overwrite:
            print(f'输出目录已有回放产物: {output_dir}；加 --overwrite 覆盖')
            return 2

    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    try:
        config = normalize_config(load_config(str(config_path)))
    except Exception as exc:
        print(f'加载配置失败: {exc}')
        return 1
    # 本脚本回放的是 RTMP/眼镜录像；分场景策略下按 stream 口径选择闸门与
    # 默认采样间隔，避免回放与实时循环悄悄使用不同策略。
    replay_config = {**config, 'source_type': 'stream'}
    use_consensus = uses_temporal_consensus(replay_config)
    if args.every is None:
        args.every = (analysis_interval_for_config(replay_config)
                      if use_consensus else 1.0)

    recording_path = ''
    if args.recording:
        recording_path = str(
            Path(args.recording) if Path(args.recording).is_absolute()
            else ROOT / args.recording)
        args.recording = recording_path
    try:
        manifest_segments, recording = load_recording(recording_path)
    except (OSError, ValueError) as exc:
        print(f'读取录制 manifest 失败: {exc}')
        return 1

    raw_videos = [Path(item) for item in args.video]
    if not raw_videos and recording:
        raw_videos = resolve_recording_videos(recording, recording_path)
    if args.video:
        resolved_videos = []
        for item in raw_videos:
            candidate = item if item.is_absolute() else ROOT / item
            if not candidate.exists() and item.exists():
                candidate = item
            resolved_videos.append(candidate)
        raw_videos = resolved_videos
    if not raw_videos:
        print('没有可回放的视频；请传 --video，或传含 segments 的 --recording')
        return 1
    missing = [str(item) for item in raw_videos if not item.exists()]
    if missing:
        print('视频不存在: ' + ', '.join(missing))
        return 1

    output_dir.mkdir(parents=True, exist_ok=True)
    _prepare_output(output_dir)
    failure_dir = output_dir / 'failures'
    blocked_dir = output_dir / 'blocked'
    started_at = _now_iso()
    metrics.reset()
    logging.getLogger().setLevel(logging.WARNING)

    analyzer = None
    rows = []
    videos_info = []
    warmup_result = None
    failure_saved = 0
    blocked_saved = 0
    provider = {}
    try:
        analyzer = XiangqiAnalyzer(
            resolve_path(config.get('engine_path', '')),
            resolve_path(config.get('pose_model_path', '')),
            resolve_path(config.get('classifier_model_path', '')),
            player_side=config.get('player_side', 'red'),
            uci_options=config.get('uci_options'),
            onnx_providers=config.get('onnx_providers'),
            allow_mock_detector=bool(config.get('allow_mock_detector', False)),
        )
        if not args.no_warmup:
            warmup = getattr(analyzer, 'warmup', None)
            if callable(warmup):
                try:
                    warmup_result = warmup()
                except Exception as exc:
                    warmup_result = {'ok': False, 'error': str(exc)}
                metrics.reset()
        provider = _provider_info(analyzer, config)

        # 与实时 RTMP/眼镜输入一致：只使用固定/扩展模板；通用居中矩形启发式
        # 会把实物棋盘误判为阻塞弹窗，因此默认关闭（模板仍启用）。
        ui_detector = UiStateDetector(
            enabled=not args.no_ui_guard, overlay_check=False)
        min_confidence = config.get('min_confidence', 0.5)
        threshold = args.frame_diff_threshold
        if threshold is None:
            threshold = (config.get('frame_diff_thresholds') or {}).get(
                'stream', config.get('frame_diff_threshold', 3.0))
        threshold = float(threshold)
        think_time = (args.think_time if args.think_time is not None
                      else config.get('think_time', 2000))
        if not args.no_frame_diff and args.frame_diff_threshold is None:
            # 报告里记录实际使用的 stream 阈值，而不是源配置里其它场景的值。
            pass
        sequence = 0
        total_sampled = 0
        stop_all = False

        for video_index, video_path in enumerate(raw_videos):
            cap = cv2.VideoCapture(str(video_path))
            if not cap.isOpened():
                raise RuntimeError(f'无法打开视频: {video_path}')
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if fps <= 0:
                fps = 30.0
            reported_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            segment_manifest = manifest_segments.get(video_path.name) or {}
            anchor = segment_manifest.get('started_at')
            if not anchor and len(raw_videos) == 1:
                anchor = args.recording_start or None
            video_info = {
                'path': str(video_path),
                'file': video_path.name,
                'fps': round(fps, 3),
                'reported_frame_count': reported_frames,
                'duration_sec': round(reported_frames / fps, 3)
                if reported_frames else None,
                'recording_started_at': anchor,
                'sampled_frames': 0,
            }
            videos_info.append(video_info)

            frame_gate = build_stability_gate(replay_config)
            last_roi = None
            last_signature = None
            last_fen = None
            last_side = None
            frame_index = 0
            next_target = 0
            sampled_in_video = 0
            progress_started = time.perf_counter()
            try:
                while True:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    if frame_index != next_target:
                        frame_index += 1
                        continue

                    source_time = frame_index / fps
                    recorded_at = absolute_time(anchor, source_time)
                    row = {
                        'sequence': sequence,
                        'segment': video_path.name,
                        'segment_index': video_index,
                        'frame_index': frame_index,
                        'source_time_sec': round(source_time, 3),
                        'recorded_at': recorded_at,
                        'action': None,
                        'failure_type': None,
                        'failure_detail': None,
                        'image_path': None,
                        'ui_image_path': None,
                        'ui_state': None,
                        'ui_confidence': None,
                        'ui_matched': None,
                        'fen': None,
                        'confidence': None,
                        'occluded_count': None,
                        'player_side': None,
                        'player_side_mode': None,
                        'detect_ms': None,
                        'recognize_ms': None,
                        'engine_ms': None,
                        'engine_submitted': False,
                        'engine_ok': None,
                        'wall_ms': None,
                    }
                    row_started = time.perf_counter()

                    # 1) 界面保护：命中时与实时循环一致，清空闸门与动态 ROI。
                    if not args.no_ui_guard:
                        t_ui = time.perf_counter()
                        ui_result = ui_detector.detect(frame)
                        row['ui_guard_ms'] = round(
                            (time.perf_counter() - t_ui) * 1000, 2)
                        row['ui_state'] = ui_result.state
                        row['ui_confidence'] = round(
                            float(ui_result.confidence), 4)
                        row['ui_matched'] = ui_result.matched
                        if ui_result.blocked:
                            metrics.count('ui_guard_blocked')
                            frame_gate.reset()
                            last_roi = None
                            last_signature = None
                            row['action'] = 'ui_guard_blocked'
                            if (args.max_blocked_images == 0
                                    or blocked_saved < args.max_blocked_images):
                                image_name = (
                                    f"{sequence:05d}_"
                                    f"t{source_time:09.3f}_{ui_result.state}.jpg")
                                if _save_image(
                                        frame, blocked_dir / image_name,
                                        args.image_quality):
                                    row['ui_image_path'] = (
                                        f'blocked/{image_name}')
                                    blocked_saved += 1
                            row['wall_ms'] = round(
                                (time.perf_counter() - row_started) * 1000, 2)
                            rows.append(row)
                            sequence += 1
                            sampled_in_video += 1
                            total_sampled += 1
                            if (args.max_frames and
                                    total_sampled >= args.max_frames):
                                stop_all = True
                                break
                            next_target = int(round(
                                sampled_in_video * fps * args.every))
                            next_target = max(next_target, frame_index + 1)
                            frame_index += 1
                            continue

                    # 2) 动态棋盘 ROI 帧差；分场景 RTMP 短窗融合按实时循环
                    # 一样绕过帧差，保证静态棋盘的 10Hz 样本也能入窗。
                    if not args.no_frame_diff and not use_consensus:
                        t_diff = time.perf_counter()
                        change = check_frame_change(
                            frame, last_roi, last_signature,
                            threshold, metrics)
                        row['frame_diff_ms'] = round(
                            (time.perf_counter() - t_diff) * 1000, 2)
                        row['frame_diff_score'] = round(change.score, 3)
                        if not change.changed:
                            frame_gate.reset()
                            row['action'] = 'frame_diff_skipped'
                            row['wall_ms'] = round(
                                (time.perf_counter() - row_started) * 1000, 2)
                            rows.append(row)
                            sequence += 1
                            sampled_in_video += 1
                            total_sampled += 1
                            if (args.max_frames and
                                    total_sampled >= args.max_frames):
                                stop_all = True
                                break
                            next_target = int(round(
                                sampled_in_video * fps * args.every))
                            next_target = max(next_target, frame_index + 1)
                            frame_index += 1
                            continue

                    # 3) 检测与实时判定。
                    metrics.count('detect_calls')
                    t_prepare = time.perf_counter()
                    prepared = analyzer.prepare_analysis(frame)
                    row['prepare_wall_ms'] = round(
                        (time.perf_counter() - t_prepare) * 1000, 2)
                    action = 'detection_failed'
                    details = {}
                    if prepared is None:
                        if not use_consensus:
                            frame_gate.reset()
                        failure_detail = 'prepare_analysis 返回 None'
                    else:
                        details = _prepared_details(prepared)
                        row.update(details)
                        if use_consensus:
                            decision = evaluate_stream_consensus(
                                prepared, gate=frame_gate,
                                last_fen=last_fen, last_side=last_side,
                                metrics=metrics, sample_time=source_time)
                        else:
                            decision = evaluate_prepared(
                                prepared, gate=frame_gate, last_fen=last_fen,
                                last_side=last_side,
                                min_confidence=min_confidence, metrics=metrics)
                        action = decision.action
                        if (use_consensus and action == 'submit'
                                and decision.board is not None):
                            # 与实时循环一致：引擎使用融合确认后的棋盘，
                            # 不是可能仍含单个错误棋子的当前单帧。
                            prepared = consensus_prepared(prepared, decision)
                        # 质量拒识的 PreparedDecision 只带原因、不带 FEN；
                        # 分析报告仍需要该帧检测出的原始 FEN，便于追查误识别。
                        row['fen'] = (
                            decision.fen if decision.fen is not None
                            else prepared.get('fen'))
                        row['player_side'] = (
                            decision.side if decision.side is not None
                            else prepared.get('player_side'))
                        failure_detail = decision.reason
                        if action in ('rejected_occluded',
                                      'rejected_confidence',
                                      'rejected_invalid'):
                            row['failure_detail'] = decision.reason
                        elif action == 'dedup':
                            last_roi, last_signature = (
                                board_tracking_from_prepared(frame, prepared))
                        elif action == 'submit':
                            last_roi, last_signature = (
                                board_tracking_from_prepared(frame, prepared))
                            row['engine_submitted'] = True
                            t_finish = time.perf_counter()
                            result = analyzer.finish_analysis(
                                prepared, think_time=think_time)
                            row['finish_wall_ms'] = round(
                                (time.perf_counter() - t_finish) * 1000, 2)
                            if result:
                                engine_timings = result.get('timings') or {}
                                row['engine_ms'] = round(
                                    float(engine_timings.get('engine', 0.0))
                                    * 1000, 2)
                                row['engine_ok'] = True
                                last_fen = result.get('fen', decision.fen)
                                last_side = result.get(
                                    'player_side',
                                    prepared.get('player_side'))
                            else:
                                row['engine_ok'] = False
                                metrics.count('engine_failures')
                    row['action'] = action
                    failure_type = ACTION_FAILURE_TYPES.get(action)
                    if failure_type:
                        row['failure_type'] = failure_type
                        row['failure_detail'] = failure_detail
                        if (args.max_failure_images == 0
                                or failure_saved < args.max_failure_images):
                            image_name = (
                                f"{sequence:05d}_t{source_time:09.3f}_"
                                f"{failure_type}.jpg")
                            if _save_image(
                                    frame, failure_dir / image_name,
                                    args.image_quality):
                                row['image_path'] = (
                                    f'failures/{image_name}')
                                failure_saved += 1
                    row['wall_ms'] = round(
                        (time.perf_counter() - row_started) * 1000, 2)
                    rows.append(row)
                    sequence += 1
                    sampled_in_video += 1
                    total_sampled += 1
                    if sequence == 1 or sequence % 30 == 0:
                        print(
                            f"[{sequence}] {video_path.name} "
                            f"t={source_time:.2f}s action={action} "
                            f"detect={row.get('detect_ms')}ms "
                            f"elapsed={time.perf_counter() - progress_started:.1f}s")
                    if args.max_frames and total_sampled >= args.max_frames:
                        stop_all = True
                        break
                    next_target = int(round(
                        sampled_in_video * fps * args.every))
                    next_target = max(next_target, frame_index + 1)
                    frame_index += 1
            finally:
                cap.release()
            video_info['sampled_frames'] = sampled_in_video
            if stop_all:
                break
    except Exception as exc:
        print(f'回放失败: {type(exc).__name__}: {exc}')
        logging.getLogger().exception('回放失败')
        return 1
    finally:
        if analyzer is not None:
            try:
                analyzer.quit()
            except Exception:
                pass

    if not rows:
        print('没有采样到任何帧')
        return 1

    snapshot = metrics.snapshot()
    raw_counts = snapshot.get('counters') or {}
    counts = build_monitor_counts(raw_counts)
    stages = summarize_stages(snapshot.get('stages') or {})
    examples = _examples(rows, max(0, args.examples_per_type))
    blocked_examples = _blocked_examples(
        rows, max(0, args.examples_per_type))
    summary = build_summary(
        rows, videos=videos_info, config=config, counts=counts, stages=stages,
        args=args, started_at=started_at, finished_at=_now_iso(),
        provider=provider, recording=recording,
        warmup_result=warmup_result, failure_examples=examples,
        blocked_examples=blocked_examples,
        failure_saved_count=failure_saved, blocked_saved_count=blocked_saved)
    summary['meta']['sampling']['frame_diff_threshold'] = threshold

    (output_dir / 'summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2,
                   default=_json_default), encoding='utf-8')
    with (output_dir / 'frames.jsonl').open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(json.dumps(
                row, ensure_ascii=False, default=_json_default) + '\n')
    _write_csv(rows, output_dir / 'failure_index.csv')
    (output_dir / 'report.md').write_text(
        build_markdown(summary), encoding='utf-8')

    print('\n=== RTMP 回放汇总 ===')
    print(
        f"采样 {len(rows)} 帧，检测尝试 {counts.get('detections', 0)} 次，"
        f"检测成功率 {counts.get('detect_success_rate', 0.0) * 100:.1f}%，"
        f"失败事件 {summary['failure_total']} 个（保存原帧 {failure_saved} 张）")
    print(
        f"遮挡 {counts.get('gate_rejected_occluded', 0)} · "
        f"低置信度 {counts.get('gate_rejected_confidence', 0)} · "
        f"非法 FEN {counts.get('gate_rejected_invalid', 0)} · "
        f"检测器失败 {counts.get('detect_failures', 0)} · "
        f"界面保护 {counts.get('ui_guard_blocked', 0)}")
    print(
        f"稳定等待 {counts.get('gate_waiting', 0)} · "
        f"去重 {counts.get('fen_dedup_skipped', 0)} · "
        f"提交引擎 {counts.get('engine_submitted', 0)}")
    print(f'报告: {output_dir / "report.md"}')
    print(f'摘要: {output_dir / "summary.json"}')
    print(f'失败索引: {output_dir / "failure_index.csv"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
