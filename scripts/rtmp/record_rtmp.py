"""录制眼镜 RTMP 流，流中断时自动分段重试。

RTMP 眼镜推流可能随时断开。ffmpeg 在 RTMP 输入 I/O 错误时通常仍以 0 退出，
所以这里不能只看退出码，还要用 ffprobe 校验真实媒体时长：

- 达到目标时长：``target_reached``；
- 提前结束且日志含输入错误：``stream_error``，并保存已录到的有效分段；
- 其它提前结束：``short``；
- 没有可用媒体：``failed`` / ``probe_failed``。

每次重试写到独立的 ``segment_001.flv`` 等文件，``recording.json`` 记录分段、
开始/结束时间、实际时长、帧数、分辨率与脱敏后的推流地址。视频默认只保存
视频轨（检测只需要画面，也能避免音频时间戳错误干扰录像）。

用法（仓库根目录）::

    python scripts/rtmp/record_rtmp.py \
        --url rtmp://127.0.0.1:1935/live/xiangqi \
        --out replay_sets/rtmp_20270102_1225 --duration 120 --attempts 8
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, quote_plus, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def find_binary(name: str, explicit: str = '') -> str:
    """查找 ffmpeg/ffprobe；显式路径优先，其次 PATH。找不到抛出 FileNotFoundError。"""
    candidate = explicit or shutil.which(name)
    if not candidate:
        raise FileNotFoundError(f'未找到 {name}，请安装或通过参数指定路径')
    path = Path(candidate)
    if not path.exists():
        raise FileNotFoundError(f'{name} 不存在: {path}')
    return str(path)


def find_ffprobe(ffmpeg_path: str, explicit: str = '') -> str:
    """优先使用 ffmpeg 同目录的 ffprobe，再回退 PATH。"""
    if explicit:
        return find_binary('ffprobe', explicit)
    ffmpeg = Path(ffmpeg_path)
    suffix = '.exe' if ffmpeg.suffix.lower() == '.exe' else ''
    sibling = ffmpeg.with_name('ffprobe' + suffix)
    if sibling.exists():
        return str(sibling)
    return find_binary('ffprobe')


def redact_url(url: str) -> str:
    """去掉 RTMP URL 中的用户名、密码和 query 值，避免写进报告或 manifest。"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return '<invalid-url>'
    host = parts.hostname or ''
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = host + (f':{port}' if port else '')
    query = ''
    if parts.query:
        query = '&'.join(
            f'{quote_plus(key)}=***'
            for key, _ in parse_qsl(parts.query, keep_blank_values=True))
    return urlunsplit((parts.scheme, netloc, parts.path, query, ''))


def _parse_fraction(value) -> float:
    text = str(value or '').strip()
    if not text:
        return 0.0
    try:
        if '/' in text:
            numerator, denominator = text.split('/', 1)
            denominator_value = float(denominator)
            return float(numerator) / denominator_value if denominator_value else 0.0
        return float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def probe_media(ffprobe: str, video_path, timeout: float = 30.0) -> dict:
    """用 ffprobe 读取真实媒体时长、帧数、fps 与分辨率。"""
    command = [
        ffprobe, '-v', 'error', '-print_format', 'json',
        '-show_format', '-show_streams', '-count_frames', str(video_path),
    ]
    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {'ok': False, 'error': f'ffprobe 执行失败: {exc}'}
    if completed.returncode != 0:
        return {
            'ok': False,
            'error': (completed.stderr or '').strip()[-500:] or 'ffprobe 返回非零',
        }
    try:
        raw = json.loads(completed.stdout or '{}')
    except ValueError as exc:
        return {'ok': False, 'error': f'ffprobe 输出不是 JSON: {exc}'}

    streams = raw.get('streams') or []
    video = next((item for item in streams
                  if item.get('codec_type') == 'video'), {})
    audio = next((item for item in streams
                  if item.get('codec_type') == 'audio'), {})
    raw_format = raw.get('format') or {}
    fps = _parse_fraction(video.get('avg_frame_rate'))
    if fps <= 0:
        fps = _parse_fraction(video.get('r_frame_rate'))
    frame_count = 0
    try:
        frame_count = int(video.get('nb_read_frames') or 0)
    except (TypeError, ValueError):
        frame_count = 0
    try:
        duration = float(raw_format.get('duration') or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0 and fps > 0 and frame_count:
        duration = frame_count / fps
    try:
        size_bytes = int(raw_format.get('size') or 0)
    except (TypeError, ValueError):
        size_bytes = 0
    try:
        bit_rate = int(raw_format.get('bit_rate') or 0)
    except (TypeError, ValueError):
        bit_rate = 0
    return {
        'ok': bool(video),
        'duration_sec': round(duration, 3),
        'frame_count': frame_count,
        'fps': round(fps, 3),
        'width': int(video.get('width') or 0),
        'height': int(video.get('height') or 0),
        'video_codec': video.get('codec_name'),
        'audio_codec': audio.get('codec_name') or None,
        'size_bytes': size_bytes,
        'bit_rate': bit_rate,
        'format_name': raw_format.get('format_name'),
        'error': None if video else '没有视频轨',
    }


def build_record_command(ffmpeg: str, url: str, output, duration: float,
                         *, include_audio: bool = False,
                         rw_timeout_us: int = 10_000_000,
                         loglevel: str = 'info') -> list:
    """构造 ffmpeg 拉流命令（音频默认关闭）。"""
    command = [
        ffmpeg, '-hide_banner', '-loglevel', loglevel, '-nostdin',
        '-rw_timeout', str(int(rw_timeout_us)), '-i', url,
        '-map', '0:v:0',
    ]
    if include_audio:
        command += ['-map', '0:a:0?']
    command += ['-c', 'copy']
    if duration and duration > 0:
        command += ['-t', f'{float(duration):.3f}']
    command += ['-y', str(output)]
    return command


_STREAM_ERROR_PATTERNS = (
    'error during demuxing',
    'i/o error',
    'input/output error',
    'connection refused',
    'connection reset',
    'broken pipe',
)


def _tail_error_line(log_path: Path) -> str:
    """从 ffmpeg 日志尾部提取错误行，作为 manifest 中的简短原因。"""
    try:
        lines = log_path.read_text(
            encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return ''
    for line in reversed(lines):
        lowered = line.lower()
        if any(pattern in lowered for pattern in _STREAM_ERROR_PATTERNS):
            return line.strip()[:300]
    return ''


def _classify_attempt(probe: dict, requested: float, log_path: Path,
                      timed_out: bool) -> str:
    if not probe.get('ok') or float(probe.get('duration_sec') or 0) <= 0:
        return 'probe_failed' if probe.get('error') else 'failed'
    actual = float(probe.get('duration_sec') or 0)
    tolerance = max(1.0, requested * 0.02)
    if requested > 0 and actual >= requested - tolerance:
        return 'target_reached'
    if _tail_error_line(log_path):
        return 'stream_error'
    if timed_out:
        return 'timeout'
    return 'short'


def record_attempt(ffmpeg: str, ffprobe: str, url: str, output, duration: float,
                   *, include_audio: bool = False, wall_timeout: float = 30.0,
                   rw_timeout_us: int = 10_000_000) -> dict:
    """执行一次 ffmpeg 录制并校验结果；会保留错误日志和已录到的有效媒体。"""
    output = Path(output)
    log_path = output.with_suffix('.log')
    output.parent.mkdir(parents=True, exist_ok=True)
    # 避免 ffmpeg 启动失败时误把上一次同名的旧分段当成本次结果。
    for stale in (output, log_path):
        if stale.exists():
            stale.unlink()
    command = build_record_command(
        ffmpeg, url, output, duration, include_audio=include_audio,
        rw_timeout_us=rw_timeout_us)
    started_at = _now_iso()
    timed_out = False
    error = None
    returncode = None
    with log_path.open('w', encoding='utf-8') as log_handle:
        try:
            completed = subprocess.run(
                command, stdout=log_handle, stderr=subprocess.STDOUT,
                timeout=max(1.0, float(wall_timeout)))
            returncode = completed.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            error = 'ffmpeg 超过墙钟上限，已终止'
        except OSError as exc:
            error = f'ffmpeg 启动失败: {exc}'
    finished_at = _now_iso()

    exists = output.exists() and output.stat().st_size > 0
    probe = (probe_media(ffprobe, output) if exists
             else {'ok': False, 'error': '没有输出文件'})
    status = _classify_attempt(probe, duration, log_path, timed_out)
    if returncode not in (0, None) and status in ('failed', 'short'):
        status = 'ffmpeg_failed'
    stream_error = _tail_error_line(log_path) or None
    if status == 'target_reached':
        stream_error = None
    return {
        'file': output.name,
        'path': str(output),
        'log': str(log_path),
        'started_at': started_at,
        'finished_at': finished_at,
        'requested_duration_sec': duration,
        'exit_code': returncode,
        'timed_out': timed_out,
        'error': error or (probe.get('error') if not probe.get('ok') else None),
        'stream_error': stream_error,
        'status': status,
        'probe': probe,
        'size_bytes': output.stat().st_size if output.exists() else 0,
    }


def record_with_retries(ffmpeg: str, ffprobe: str, url: str, out_dir,
                        duration: float, attempts: int = 3,
                        retry_delay: float = 2.0, *,
                        include_audio: bool = False,
                        wall_grace: float = 30.0) -> dict:
    """按目标媒体时长录制；提前断流则继续录新分段，直到达到目标或次数用完。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    started_at = _now_iso()
    segments = []
    attempts_log = []
    total_duration = 0.0
    target_reached = False

    for attempt_index in range(1, max(1, int(attempts)) + 1):
        remaining = max(1.0, float(duration) - total_duration)
        output = out_dir / f'segment_{attempt_index:03d}.flv'
        result = record_attempt(
            ffmpeg, ffprobe, url, output, duration=remaining,
            include_audio=include_audio,
            wall_timeout=remaining + max(0.0, wall_grace))
        result['attempt'] = attempt_index
        attempts_log.append(result)
        probe = result.get('probe') or {}
        actual = float(probe.get('duration_sec') or 0.0)
        if actual > 0 and result.get('status') in (
                'target_reached', 'stream_error', 'short', 'timeout'):
            # 即使流提前断，已录到的有效画面仍保留为可用样本。
            segments.append(result)
            total_duration += actual
        if float(duration) > 0 and total_duration >= float(duration) - max(
                1.0, float(duration) * 0.02):
            target_reached = True
            break
        if attempt_index < int(attempts) and retry_delay > 0:
            time.sleep(retry_delay)

    finished_at = _now_iso()
    statuses = [item.get('status') for item in attempts_log]
    manifest = {
        'type': 'rtmp_recording',
        'url': redact_url(url),
        'target_duration_sec': float(duration),
        'total_duration_sec': round(total_duration, 3),
        'target_reached': target_reached,
        'max_attempts': int(attempts),
        'started_at': started_at,
        'finished_at': finished_at,
        'video_only': not include_audio,
        'status': 'complete' if target_reached else (
            'partial' if segments else 'failed'),
        'segment_count': len(segments),
        'files': [item['file'] for item in segments],
        'segments': segments,
        'attempts': attempts_log,
        'statuses': statuses,
        'stream_error_count': sum(
            1 for item in attempts_log if item.get('status') == 'stream_error'),
        'failed_attempt_count': sum(
            1 for item in attempts_log
            if item.get('status') not in (
                'target_reached', 'stream_error', 'short', 'timeout')),
    }
    (out_dir / 'recording.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='录制眼镜 RTMP 流（自动分段重试）')
    parser.add_argument(
        '--url', default='rtmp://127.0.0.1:1935/live/xiangqi',
        help='拉流地址（默认本机 MediaMTX 转发地址）')
    parser.add_argument(
        '--out', default='replay_sets/rtmp_capture',
        help='输出目录（默认 replay_sets/rtmp_capture，目录不入 git）')
    parser.add_argument(
        '--duration', type=float, default=120.0,
        help='目标有效媒体时长（秒，默认 120）')
    parser.add_argument(
        '--attempts', type=int, default=8,
        help='最多尝试次数；每次断流后写新分段（默认 8）')
    parser.add_argument(
        '--retry-delay', type=float, default=2.0,
        help='重试前等待秒数（默认 2）')
    parser.add_argument(
        '--wall-grace', type=float, default=30.0,
        help='单次 ffmpeg 墙钟超时额外宽限秒数（默认 30）')
    parser.add_argument(
        '--ffmpeg', default=os.environ.get('FFMPEG_PATH', ''),
        help='ffmpeg 可执行文件路径（默认 PATH）')
    parser.add_argument(
        '--ffprobe', default=os.environ.get('FFPROBE_PATH', ''),
        help='ffprobe 可执行文件路径（默认与 ffmpeg 同目录或 PATH）')
    parser.add_argument(
        '--audio', action='store_true',
        help='同时复制音频轨（默认只录视频轨）')
    parser.add_argument(
        '--overwrite', action='store_true',
        help='允许覆盖已有 recording.json 和同名分段')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.duration <= 0:
        print('--duration 必须大于 0')
        return 2
    if args.attempts < 1:
        print('--attempts 至少为 1')
        return 2
    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    if (out_dir / 'recording.json').exists() and not args.overwrite:
        print(f'{out_dir / "recording.json"} 已存在；请换目录或加 --overwrite')
        return 2
    try:
        ffmpeg = find_binary('ffmpeg', args.ffmpeg)
        ffprobe = find_ffprobe(ffmpeg, args.ffprobe)
    except FileNotFoundError as exc:
        print(exc)
        return 2

    print(f'开始录制 {redact_url(args.url)} -> {out_dir}，目标 {args.duration:g}s，'
          f'最多 {args.attempts} 次尝试')
    manifest = record_with_retries(
        ffmpeg, ffprobe, args.url, out_dir, args.duration,
        attempts=args.attempts, retry_delay=args.retry_delay,
        include_audio=args.audio, wall_grace=args.wall_grace)
    print(
        f"录制结束：状态 {manifest['status']}，有效分段 {manifest['segment_count']} 个，"
        f"合计 {manifest['total_duration_sec']:.2f}s；"
        f"达到目标={manifest['target_reached']}，"
        f"断流/输入错误 {manifest['stream_error_count']} 次")
    for item in manifest['attempts']:
        probe = item.get('probe') or {}
        print(
            f"[{item['attempt']}] {item['file']} {item['status']} "
            f"duration={probe.get('duration_sec', 0)}s "
            f"frames={probe.get('frame_count', 0)} "
            f"exit={item.get('exit_code')}")
    print(f'manifest: {out_dir / "recording.json"}')
    return 0 if manifest['segment_count'] else 1


if __name__ == '__main__':
    sys.exit(main())
