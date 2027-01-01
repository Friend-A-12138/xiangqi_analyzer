"""在回放集上跑离线基准：输出每帧的各阶段耗时与汇总

用法（在仓库根目录执行）:
    # 先看检测阶段（不启动引擎）
    python scripts/replay/run_replay.py --set replay_sets/emulator_20261229 --detect-only

    # 完整分析（检测 + 引擎，think-time 可按需给出）
    python scripts/replay/run_replay.py --set replay_sets/phone_20261229 --think-time 500 --json out/phone.json

输出 JSON 的 summary 包含 detect/recognize/engine 的均值（来自进程内 metrics）
以及每帧墙钟耗时的 mean/median/min/max。回放集与输出文件不要提交到 git。
"""

import argparse
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from src.chess_analyzer import XiangqiAnalyzer  # noqa: E402
from src.config import (frame_diff_threshold_for, load_config,
                        normalize_config)  # noqa: E402
from src.metrics import metrics  # noqa: E402
from src.realtime_pipeline import (board_tracking_from_prepared,
                                   check_frame_change, evaluate_prepared)  # noqa: E402
from src.stable_gate import StableFrameGate  # noqa: E402

IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.bmp')


def _resolve(path_str):
    """相对路径优先按仓库根目录解析"""
    path = Path(path_str)
    if path.is_absolute():
        return str(path)
    candidate = ROOT / path
    return str(candidate if candidate.exists() else path)


def load_frames(set_dir):
    """读取回放集图片列表（按 meta.json 顺序，或按文件名排序）"""
    set_dir = Path(set_dir)
    meta_file = set_dir / 'meta.json'
    frames = []
    if meta_file.exists():
        try:
            meta = json.loads(meta_file.read_text(encoding='utf-8'))
            for item in meta.get('frames', []):
                name = item.get('file') if isinstance(item, dict) else item
                if name and (set_dir / name).exists():
                    frames.append(set_dir / name)
        except Exception:
            frames = []
    if not frames:
        frames = sorted(p for p in set_dir.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    return frames


def summarize_wall(rows):
    values = [r['wall_ms'] for r in rows if r.get('wall_ms') is not None]
    if not values:
        return {}
    return {
        'count': len(values),
        'mean_ms': round(statistics.mean(values), 2),
        'median_ms': round(statistics.median(values), 2),
        'min_ms': round(min(values), 2),
        'max_ms': round(max(values), 2),
    }


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='回放集离线基准')
    parser.add_argument('--set', required=True, help='回放集目录（如 replay_sets/emulator_20261229）')
    parser.add_argument('--config', default='config/config.json', help='配置文件（默认 config/config.json）')
    parser.add_argument('--limit', type=int, default=0, help='只跑前 N 帧（0 = 全部）')
    parser.add_argument('--think-time', type=int, default=500, help='引擎思考时间 ms（默认 500）')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--detect-only', action='store_true', help='只测检测，不启动引擎')
    mode.add_argument('--realtime', action='store_true',
                      help='按实时判断链路回放：帧差/稳定闸门/去重后再决定是否提交引擎')
    parser.add_argument('--json', dest='out_json', default='', help='把结果写入该 JSON 文件')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    set_dir = Path(args.set)
    if not set_dir.is_absolute():
        set_dir = ROOT / set_dir
    frames = load_frames(set_dir)
    if args.limit > 0:
        frames = frames[:args.limit]
    if not frames:
        print(f'回放集为空或不存在: {set_dir}')
        return 1

    config_path = args.config if Path(args.config).is_absolute() else ROOT / args.config
    config = normalize_config(load_config(str(config_path)))

    metrics.reset()
    analyzer = XiangqiAnalyzer(
        _resolve(config.get('engine_path', '')),
        _resolve(config.get('pose_model_path', '')),
        _resolve(config.get('classifier_model_path', '')),
        player_side=config.get('player_side', 'red'),
        uci_options=config.get('uci_options'),
        onnx_providers=config.get('onnx_providers'),
    )

    rows = []
    # 实时回放模式复用 web 实时循环的判定状态
    realtime_gate = StableFrameGate(config.get('stable_frame_count', 3))
    realtime_roi = None
    realtime_signature = None
    realtime_last_fen = None
    realtime_last_side = None
    realtime_threshold = frame_diff_threshold_for(config)
    realtime_min_confidence = config.get('min_confidence', 0.5)
    try:
        for index, frame_path in enumerate(frames):
            image = cv2.imread(str(frame_path))
            if image is None:
                print(f'[{index}] 无法读取: {frame_path.name}')
                continue

            start = time.perf_counter()
            if args.detect_only:
                result = analyzer.detector.detect(image)
                wall = time.perf_counter() - start
                metrics.record('detect', wall)
                stage_times = (result or {}).get('stage_times') or {}
                if stage_times.get('classify'):
                    metrics.record('recognize', stage_times['classify'])
                row = {
                    'frame': frame_path.name,
                    'wall_ms': round(wall * 1000, 2),
                    'detect_time_ms': round(
                        float((result or {}).get('detect_time') or 0.0) * 1000, 2),
                    'occluded_count': (result or {}).get('occluded_count'),
                }
            elif args.realtime:
                change = check_frame_change(
                    image, realtime_roi, realtime_signature,
                    realtime_threshold, metrics)
                action = 'frame_diff_skipped'
                prepared = None
                result = None
                if change.changed:
                    metrics.count('detect_calls')
                    prepared = analyzer.prepare_analysis(image)
                    if prepared is None:
                        realtime_gate.reset()
                        action = 'detection_failed'
                    else:
                        decision = evaluate_prepared(
                            prepared, gate=realtime_gate,
                            last_fen=realtime_last_fen,
                            last_side=realtime_last_side,
                            min_confidence=realtime_min_confidence,
                            metrics=metrics)
                        action = decision.action
                        if action == 'dedup':
                            realtime_roi, realtime_signature = (
                                board_tracking_from_prepared(image, prepared))
                        elif action == 'submit':
                            realtime_roi, realtime_signature = (
                                board_tracking_from_prepared(image, prepared))
                            result = analyzer.finish_analysis(
                                prepared, think_time=args.think_time)
                            if result:
                                realtime_last_fen = result.get(
                                    'fen', decision.fen)
                                realtime_last_side = result.get(
                                    'player_side', prepared.get('player_side'))
                wall = time.perf_counter() - start
                inner = (result or prepared or {}).get('timings') or {}
                row = {
                    'frame': frame_path.name,
                    'wall_ms': round(wall * 1000, 2),
                    'ok': bool(result) if action == 'submit'
                    else action in ('dedup', 'waiting'),
                    'action': action,
                    'engine_submitted': action == 'submit',
                    'detect_ms': round(float(inner.get('detect', 0.0)) * 1000, 2),
                    'recognize_ms': round(
                        float(inner.get('recognize', 0.0)) * 1000, 2),
                    'engine_ms': round(float(inner.get('engine', 0.0)) * 1000, 2),
                }
            else:
                result = analyzer.analyze_image(image, think_time=args.think_time)
                wall = time.perf_counter() - start
                inner = (result or {}).get('timings') or {}
                row = {
                    'frame': frame_path.name,
                    'wall_ms': round(wall * 1000, 2),
                    'ok': bool(result),
                    'detect_ms': round(float(inner.get('detect', 0.0)) * 1000, 2),
                    'recognize_ms': round(float(inner.get('recognize', 0.0)) * 1000, 2),
                    'engine_ms': round(float(inner.get('engine', 0.0)) * 1000, 2),
                }
            rows.append(row)
            print(f'[{index}] {row["frame"]} wall={row["wall_ms"]}ms '
                  f'detect={row.get("detect_ms", row.get("detect_time_ms"))}ms '
                  f'engine={row.get("engine_ms", "-")}ms')
    finally:
        try:
            analyzer.quit()
        except Exception:
            pass

    stats = metrics.stage_stats()
    counters = metrics.snapshot()['counters']
    summary = {
        'set': str(set_dir),
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'frames': len(rows),
        'detect_only': bool(args.detect_only),
        'think_time_ms': args.think_time,
        'realtime': bool(args.realtime),
        'stage_ms': {
            name: {k: round(v, 2) for k, v in stats[name].items() if k != 'count'}
            | {'count': stats[name]['count']}
            for name in ('detect', 'recognize', 'engine') if name in stats
        },
        'wall': summarize_wall(rows),
    }
    if args.realtime:
        rejected_total = sum(counters.get(name, 0) for name in (
            'gate_rejected_occluded', 'gate_rejected_confidence',
            'gate_rejected_invalid'))
        summary['realtime_counts'] = {
            'frames': len(rows),
            'detections': counters.get('detect_calls', 0),
            'frame_diff_checked': counters.get('frame_diff_checked', 0),
            'frame_diff_skipped': counters.get('frame_diff_skipped', 0),
            'frame_diff_changed': counters.get('frame_diff_changed', 0),
            'gate_checked': counters.get('gate_checked', 0),
            'gate_waiting': counters.get('gate_waiting', 0),
            'gate_rejected_occluded': counters.get(
                'gate_rejected_occluded', 0),
            'gate_rejected_confidence': counters.get(
                'gate_rejected_confidence', 0),
            'gate_rejected_invalid': counters.get(
                'gate_rejected_invalid', 0),
            'gate_rejected_total': rejected_total,
            'gate_passed': counters.get('gate_passed', 0),
            'fen_dedup_skipped': counters.get('fen_dedup_skipped', 0),
            'engine_submitted': counters.get('engine_submitted', 0),
        }

    print('\n=== 汇总 ===')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out_json:
        out_path = Path(args.out_json)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({'summary': summary, 'rows': rows},
                                       ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'已写入: {out_path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
