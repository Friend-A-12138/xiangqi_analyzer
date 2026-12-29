"""回放集生成（1）：从模拟器窗口抓取连续帧序列

回放集体积较大，不入 git；默认写到仓库根目录的 replay_sets/<name>/。

用法（在仓库根目录执行）:
    python scripts/replay/capture_emulator_frames.py --name emulator_20261229 --count 30 --interval 1.0 --window MuMu

输出:
    replay_sets/<name>/frame_0000.png ...
    replay_sets/<name>/meta.json
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

from src.stream_processor import EmulatorCapture  # noqa: E402


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='从模拟器窗口抓取回放帧序列')
    parser.add_argument('--name', required=True, help='回放集名称（目录名）')
    parser.add_argument('--window', default='MuMu', help='模拟器名称或窗口标题（默认 MuMu）')
    parser.add_argument('--count', type=int, default=30, help='目标帧数（默认 30）')
    parser.add_argument('--interval', type=float, default=1.0, help='抓帧间隔秒（默认 1.0）')
    parser.add_argument('--out', default='replay_sets', help='输出根目录（默认 replay_sets）')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    out_dir = ROOT / args.out / args.name
    out_dir.mkdir(parents=True, exist_ok=True)

    capture = EmulatorCapture(args.window)
    frames = []
    index = 0
    attempts = 0
    max_attempts = max(args.count * 3, 5)

    while index < args.count and attempts < max_attempts:
        attempts += 1
        frame = capture.capture()
        if frame is None:
            print(f'抓帧失败（{attempts}/{max_attempts}），稍后重试...')
            time.sleep(args.interval)
            continue

        filename = f'frame_{index:04d}.png'
        if not cv2.imwrite(str(out_dir / filename), frame):
            print(f'写入失败: {out_dir / filename}')
            break
        frames.append({
            'file': filename,
            'shape': list(frame.shape),
            'captured_at': datetime.now().isoformat(timespec='seconds'),
        })
        index += 1
        if index < args.count:
            time.sleep(args.interval)

    meta = {
        'name': args.name,
        'type': 'emulator',
        'window': args.window,
        'interval_sec': args.interval,
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'count': len(frames),
        'frames': frames,
    }
    (out_dir / 'meta.json').write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'已保存 {len(frames)} 帧到 {out_dir}')
    return 0 if frames else 1


if __name__ == '__main__':
    sys.exit(main())
