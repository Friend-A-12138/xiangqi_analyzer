"""实时分析监控脚本：采样诊断接口并输出检测成功率等指标。

用法（仓库根目录执行）：
    python scripts/monitor/monitor.py --duration 60 --interval 2 \
        --json logs/monitor.json --csv logs/monitor.csv

    # 只取一次当前累计值（不等待）
    python scripts/monitor/monitor.py --once --json logs/monitor_once.json

    # 手动停止：--duration 0，按 Ctrl+C 结束后仍会写出汇总
    python scripts/monitor/monitor.py --duration 0 --interval 2

密码可用 ``XIANGQI_PASSWORD`` 环境变量提供，避免出现在命令行历史中。
"""
import argparse
import csv
import getpass
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from src.monitoring import csv_row, summarize_snapshot  # noqa: E402


class MonitorError(RuntimeError):
    """监控采样失败（登录、HTTP 或数据格式错误）。"""


def create_session():
    return requests.Session()


def login_session(session, base_url: str, username: str, password: str,
                  timeout: float = 10.0) -> None:
    response = session.post(
        base_url + '/login',
        data={'username': username, 'password': password},
        timeout=timeout, allow_redirects=False)
    if response.status_code not in (200, 302, 303):
        raise MonitorError(
            f'登录请求失败: HTTP {response.status_code}')


def fetch_diagnostics(session, base_url: str,
                      timeout: float = 10.0) -> dict:
    response = session.get(base_url + '/api/diagnostics', timeout=timeout)
    if response.status_code == 401:
        raise MonitorError('登录失败或会话已过期（/api/diagnostics 返回 401）')
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise MonitorError(f'诊断接口请求失败: {exc}') from exc
    try:
        data = response.json()
    except ValueError as exc:
        raise MonitorError('诊断接口返回的不是 JSON') from exc
    if not isinstance(data, dict):
        raise MonitorError('诊断接口返回格式错误')
    return data


def _now_iso() -> str:
    return datetime.now().isoformat(timespec='seconds')


def collect_samples(fetch, duration: float, interval: float,
                    once: bool = False, *,
                    clock=None, sleep=None):
    """采集诊断样本列表；返回 (samples, interrupted)。

    ``fetch`` 是无参函数，返回诊断 JSON。单独拆出便于测试和离线复用。
    """
    clock = clock or time.monotonic
    sleep = sleep or time.sleep
    first = fetch()
    samples = [{'time': _now_iso(), 'snapshot': first}]
    if once:
        return samples, False

    started = clock()
    interrupted = False
    try:
        while True:
            if duration > 0:
                remaining = duration - (clock() - started)
                if remaining <= 0:
                    break
                sleep_for = min(interval, remaining)
            else:
                sleep_for = interval
            sleep(max(0.0, sleep_for))
            snapshot = fetch()
            samples.append({'time': _now_iso(), 'snapshot': snapshot})
            if duration > 0 and (clock() - started) >= duration:
                break
    except KeyboardInterrupt:
        interrupted = True
    return samples, interrupted


def build_report(samples, baseline, once: bool,
                 args, interrupted: bool = False, started_at=None) -> dict:
    final = samples[-1]['snapshot'] if samples else baseline
    summary = summarize_snapshot(final, None if once else baseline)
    return {
        'meta': {
            'url': args.url.rstrip('/'),
            'username': args.username,
            'started_at': started_at or _now_iso(),
            'finished_at': _now_iso(),
            'requested_duration_sec': args.duration,
            'interval_sec': args.interval,
            'once': bool(once),
            'sample_count': len(samples),
            'interrupted': bool(interrupted),
        },
        'baseline': baseline,
        'samples': samples,
        'summary': summary,
    }


def _write_json(report: dict, path: str) -> None:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


def _write_csv(samples, path: str) -> None:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for sample in samples:
        row = {'time': sample.get('time')}
        row.update(csv_row(sample.get('snapshot')))
        rows.append(row)
    fieldnames = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with out_path.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def print_summary(summary: dict, meta: dict) -> None:
    counts = summary.get('counters', {})
    stages = summary.get('stages', {})
    print('\n=== 监控汇总 ===')
    if meta.get('once'):
        print('模式：单次累计值（不是窗口增量）')
    elif meta.get('interrupted'):
        print('模式：手动停止（截至最后一次采样的窗口增量）')
    else:
        print(f"模式：固定时长 {meta.get('requested_duration_sec')} 秒，"
              f"采样 {meta.get('sample_count')} 次")
    print(
        f"检测：尝试 {counts.get('detections', 0)} 次，"
        f"成功 {counts.get('detect_successes', 0)} 次，"
        f"成功率 {counts.get('detect_success_rate', 0.0) * 100:.1f}%，"
        f"检测失败 {counts.get('detect_failures', 0)} 次")
    print(
        f"拒识：遮挡 {counts.get('gate_rejected_occluded', 0)} · "
        f"低置信度 {counts.get('gate_rejected_confidence', 0)} · "
        f"非法 FEN {counts.get('gate_rejected_invalid', 0)}")
    print(
        f"闸门：等待 {counts.get('gate_waiting', 0)} · "
        f"通过 {counts.get('gate_passed', 0)} · "
        f"去重 {counts.get('fen_dedup_skipped', 0)} · "
        f"提交引擎 {counts.get('engine_submitted', 0)} · "
        f"引擎失败 {counts.get('engine_failures', 0)}")
    print(
        f"自动下棋：己方确认跳过 {counts.get('auto_own_move_skipped', 0)} · "
        f"过渡拒绝 {counts.get('auto_transient_rejected', 0)} · "
        f"丢弃过期推荐 {counts.get('auto_stale_result_discarded', 0)}")
    print(
        f"界面保护拦截：{counts.get('ui_guard_blocked', 0)} 帧 · "
        f"变招触发 {counts.get('variation_triggered', 0)} · "
        f"替代着 {counts.get('variation_alternative_chosen', 0)} · "
        f"无替代暂停 {counts.get('variation_no_alternative', 0)} · "
        f"悔棋清空历史 {counts.get('variation_history_reset', 0)}")
    print(
        f"RTMP：读取 {counts.get('rtmp_frames_read', 0)} 帧 · "
        f"读失败 {counts.get('rtmp_read_failures', 0)} · "
        f"重连 {counts.get('rtmp_reconnect_attempts', 0)} 次"
        f"（成功 {counts.get('rtmp_reconnect_success', 0)}）")
    if stages:
        parts = []
        for name in ('capture', 'ui_guard', 'diff', 'detect', 'recognize',
                     'engine', 'auto_verify', 'auto_play', 'total'):
            if name in stages:
                parts.append(
                    f"{name}={stages[name].get('mean_ms', 0.0):.1f}ms"
                    f"(p95 {stages[name].get('p95_ms', 0.0):.1f})")
        if parts:
            print('阶段均值：' + ' · '.join(parts))


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='中国象棋实时分析监控')
    parser.add_argument('--url', default='http://127.0.0.1:5000',
                        help='服务地址（默认 http://127.0.0.1:5000）')
    parser.add_argument('--username', default='admin',
                        help='登录用户名（默认 admin）')
    parser.add_argument(
        '--password', default=os.environ.get('XIANGQI_PASSWORD', ''),
        help='登录密码；默认读取 XIANGQI_PASSWORD 环境变量')
    parser.add_argument('--duration', type=float, default=60.0,
                        help='采样时长（秒）；0 表示直到 Ctrl+C 手动停止')
    parser.add_argument('--interval', type=float, default=2.0,
                        help='采样间隔（秒，默认 2）')
    parser.add_argument('--once', action='store_true',
                        help='只取一次诊断并输出累计值')
    parser.add_argument('--timeout', type=float, default=10.0,
                        help='HTTP 超时（秒）')
    parser.add_argument('--json', dest='out_json', default='',
                        help='输出完整 JSON 报告路径')
    parser.add_argument('--csv', dest='out_csv', default='',
                        help='输出每次采样 CSV 的路径')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.duration < 0:
        print('--duration 不能为负数')
        return 2
    if args.interval <= 0:
        print('--interval 必须大于 0')
        return 2
    password = args.password
    if not password:
        if sys.stdin.isatty():
            password = getpass.getpass('分析服务登录密码: ')
        else:
            print('缺少密码：请使用 --password 或 XIANGQI_PASSWORD 环境变量')
            return 2

    base_url = args.url.rstrip('/')
    started_at = _now_iso()
    try:
        session = create_session()
        login_session(session, base_url, args.username, password,
                      args.timeout)
        baseline = fetch_diagnostics(session, base_url, args.timeout)
        samples, interrupted = collect_samples(
            lambda: fetch_diagnostics(session, base_url, args.timeout),
            args.duration, args.interval, once=args.once)
    except MonitorError as exc:
        print(f'监控失败: {exc}')
        return 1
    except requests.RequestException as exc:
        print(f'监控网络错误: {exc}')
        return 1

    report = build_report(
        samples, baseline, args.once, args, interrupted=interrupted,
        started_at=started_at)
    meta = report['meta']
    summary = report['summary']
    if args.out_json:
        _write_json(report, args.out_json)
    if args.out_csv:
        _write_csv(samples, args.out_csv)
    print_summary(summary, meta)
    if args.out_json:
        print(f'JSON 已写入: {Path(args.out_json).resolve()}')
    if args.out_csv:
        print(f'CSV 已写入: {Path(args.out_csv).resolve()}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
