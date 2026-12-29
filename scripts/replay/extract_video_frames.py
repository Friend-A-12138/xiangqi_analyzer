"""回放集生成（2）：从手机实拍视频按固定间隔抽帧

回放集体积较大，不入 git；默认写到仓库根目录的 replay_sets/<name>/。

用法（在仓库根目录执行）:
    python scripts/replay/extract_video_frames.py --video D:/clips/phone_game.mp4 --name phone_20261229 --every 0.5 --max-frames 60

输出:
    replay_sets/<name>/frame_0000.jpg ...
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


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='从视频文件按间隔抽帧生成回放集')
    parser.add_argument('--video', required=True, help='视频文件路径')
    parser.add_argument('--name', required=True, help='回放集名称（目录名）')
    parser.add_argument('--every', type=float, default=0.5, help='抽帧间隔秒（默认 0.5）')
    parser.add_argument('--max-frames', type=int, default=60, help='最多保存帧数（默认 60）')
    parser.add_argument('--out', default='replay_sets', help='输出根目录（默认 replay_sets）')
    parser.add_argument('--quality', type=int, default=95, help='JPEG 质量（默认 95）')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    video_path = Path(args.video)
    if not video_path.exists():
        print(f'视频文件不存在: {video_path}')
        return 1

    out_dir = ROOT / args.out / args.name
    out_dir.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        print(f'无法打开视频: {video_path}')
        return 1

    fps = cap.get(cv2.CAP_PROP_FPS) or 0
    if fps <= 0:
        fps = 30.0
    step = max(1, int(round(fps * args.every)))

    frames = []
    frame_index = 0
    saved = 0
    started = time.time()

    try:
        while saved < args.max_frames:
            ok, frame = cap.read()
            if not ok:
                break
            if frame_index % step == 0:
                filename = f'frame_{saved:04d}.jpg'
                if not cv2.imwrite(str(out_dir / filename), frame,
                                   [cv2.IMWRITE_JPEG_QUALITY, args.quality]):
                    print(f'写入失败: {out_dir / filename}')
                    break
                frames.append({
                    'file': filename,
                    'shape': list(frame.shape),
                    'source_time_sec': round(frame_index / fps, 3),
                })
                saved += 1
            frame_index += 1
    finally:
        cap.release()

    meta = {
        'name': args.name,
        'type': 'video',
        'source_video': str(video_path),
        'fps': fps,
        'every_sec': args.every,
        'max_frames': args.max_frames,
        'created_at': datetime.now().isoformat(timespec='seconds'),
        'count': len(frames),
        'elapsed_sec': round(time.time() - started, 2),
        'frames': frames,
    }
    (out_dir / 'meta.json').write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'已抽取 {len(frames)} 帧到 {out_dir}（fps={fps:.2f}，每 {step} 帧取一帧）')
    return 0 if frames else 1


if __name__ == '__main__':
    sys.exit(main())
