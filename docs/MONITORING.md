# 实时分析监控脚本

用于在长时间运行、真机验证或眼镜 RTMP 排查时采集 `/api/diagnostics` 指标，输出终端汇总、完整 JSON 和逐次采样 CSV。脚本与服务端诊断接口、离线回放使用同一套计数口径（`src/monitoring.py`）。

## 基本用法

在仓库根目录执行，服务需要已启动并登录：

```bash
# 固定采样 60 秒，每 2 秒一次
python scripts/monitor/monitor.py --duration 60 --interval 2 \
  --json logs/monitor.json --csv logs/monitor.csv

# 只取一次当前累计值
python scripts/monitor/monitor.py --once --json logs/monitor_once.json

# 手动停止（Ctrl+C 后仍会写出 JSON/CSV 和汇总）
python scripts/monitor/monitor.py --duration 0 --interval 2
```

密码可以通过环境变量 `XIANGQI_PASSWORD` 提供，避免留在命令行历史中：

```bash
export XIANGQI_PASSWORD=你的密码
python scripts/monitor/monitor.py --duration 120 --interval 2
```

常用参数：

- `--url`：服务地址，默认 `http://127.0.0.1:5000`
- `--username`：登录用户名，默认 `admin`
- `--duration`：采样时长（秒），`0` 表示直到 Ctrl+C；默认 60
- `--interval`：采样间隔（秒），默认 2
- `--once`：只抓取一次并输出累计值（不是窗口增量）
- `--json` / `--csv`：输出文件路径

## 指标定义

### 检测与闸门

| 字段 | 定义 |
|---|---|
| `detections` | 进入检测器并调用 `prepare_analysis` 的次数（`detect_calls`） |
| `detect_successes` | 检测器返回了棋盘结果、进入质量/FEN/稳定帧判定的次数（`gate_checked`） |
| `detect_failures` | `detections - detect_successes` |
| `detect_success_rate` | `detect_successes / detections` |
| `valid_fen_rate` | `(gate_checked - gate_rejected_invalid) / gate_checked` |
| `gate_rejected_occluded` / `gate_rejected_confidence` / `gate_rejected_invalid` | 遮挡 / 低置信度 / 非法 FEN 拒识次数 |
| `gate_waiting` | 已进入稳定确认但尚未放行的次数：连续模式下为等待连续帧，短窗模式下为等待样本/合法候选/支持度/连续确认 |
| `gate_passed` | 通过稳定确认的次数（含随后被 FEN 去重跳过的帧）；短窗模式下包含融合确认输出 |
| `fen_dedup_skipped` | 稳定通过但同 FEN + 执子已分析、跳过引擎的次数 |
| `engine_submitted` | 真正调用引擎搜索的次数 |
| `engine_failures` | 提交引擎后未返回结果/失败的超时次数 |
| `frame_diff_changed` / `frame_diff_skipped` | 触发检测 / 被帧差跳过的次数 |

### RTMP 短窗融合（`stability_policy=scene`）

以下计数器只在分场景 RTMP 模式产生；兼容/连续确认模式下为 0。

| 字段 | 定义 |
|---|---|
| `stream_consensus_samples_used` | 通过方向与遮挡上限检查、真正加入短窗的样本数 |
| `stream_consensus_orientation_unknown` | 找不到红帅、无法确定棋盘朝向而未入窗的帧数（不清空已有窗口） |
| `stream_consensus_occluded_over_limit` | 遮挡格数超过 `stream_consensus_max_occluded_cells` 而未入窗的帧数（不清空已有窗口） |
| `stream_consensus_candidates` | 融合出的 FEN 合法且平均逐格支持度达标的次数 |
| `stream_consensus_support_rejected` | 融合 FEN 合法但平均逐格支持度低于下限的次数 |
| `stream_consensus_confirmed` | 融合候选达到连续确认次数并放行的次数（含随后被 FEN 去重跳过的帧） |

短窗模式下单帧的遮挡、低置信度和单帧 FEN 非法不再计入 `gate_rejected_*`，而是作为逐格证据
进入窗口；最终只有融合后的合法 FEN、支持度和连续确认同时满足才会提交引擎。因此此时
`valid_fen_rate` 和三类拒识计数不能直接解释为“多少帧不能用于下棋”。`frame_diff_*` 在短窗模式
不计数（不执行帧差跳过），界面保护命中仍会清空窗口。

### 自动下棋、界面保护与变招

| 字段 | 定义 |
|---|---|
| `auto_own_move_skipped` | 己方点击后的确认局面在提交引擎前被拦截的次数 |
| `auto_transient_rejected` | 等待对手时被拒绝的过渡/误识别局面数 |
| `auto_stale_result_discarded` | 搜索完成、点击前复核发现局面已变化并丢弃的推荐数 |
| `ui_guard_blocked` | 被界面保护拦截、未送引擎/点击的帧数 |
| `variation_triggered` | 检测到我方单方长将形成三个完整循环（同一局面出现 4 次）、请求引擎非将军候选的次数；普通重复局面不计 |
| `variation_alternative_chosen` | 长将规则变招过滤后选出非将军候选（或必胜将杀候选）的结果数 |
| `variation_clicked` | 自动下棋实际点击了长将规则变招替代着的次数 |
| `variation_no_alternative` | 长将规则变招触发但没有合格候选（没有不继续将军的候选，或候选评分下降超过上限/缺少可比评分）、暂停自动点击的次数 |
| `variation_history_reset` | 检测到回到上一次决策局面（悔棋/回退）而清空局面历史的次数 |
| `game_history_used` | 引擎搜索实际携带经回放校验的完整双方走子历史的次数 |
| `game_history_move_appended` | 应用历史跟踪器追加的走子数（我方点击与对手单步回应；非法/重复点击不计） |
| `game_history_reset` | 完整历史因漏帧、悔棋、轮次变化或不连续而重置为当前 FEN 的次数 |
| `ponder_started` | 等待对手时启动 UCI 后台思考的次数 |
| `ponder_hits` | 当前请求与后台 Ponder 的 FEN/轮次/think_time/MultiPV/历史指纹完全匹配，成功 `ponderhit` 并复用的次数 |

### RTMP 采集

| 字段 | 定义 |
|---|---|
| `rtmp_starts` / `rtmp_start_failures` | 流处理器启动成功 / 失败次数 |
| `rtmp_frames_read` | 读取线程收到的有效视频帧数 |
| `rtmp_read_failures` | `cap.read()` 返回失败的次数 |
| `rtmp_reconnect_attempts` / `rtmp_reconnect_success` / `rtmp_reconnect_failures` | 重连尝试、成功与失败次数 |

### 阶段耗时

`capture` / `ui_guard` / `diff` / `detect` / `recognize` / `engine` / `render` / `auto_verify` / `auto_play` / `total` 等阶段会输出 `count`、`mean_ms`、`p95_ms`、`max_ms`。

- 固定时长或手动停止模式下，脚本用基线与结束快照的 `total_ms`、`count` 差值计算**采样窗口均值**；
- `p95_ms` 是服务进程内最近 200 个样本的滑动 P95（不是监控窗口的严格 P95），用于观察趋势；
- `--once` 输出的是服务启动以来的累计值，不是窗口增量。

## 输出结构

JSON 包含：

```json
{
  "meta": {"url": "...", "started_at": "...", "sample_count": 31, "interrupted": false},
  "baseline": {"metrics": {"counters": {}}},
  "samples": [{"time": "...", "snapshot": {"metrics": {"counters": {}}}}],
  "summary": {
    "window_sec": 60.0,
    "counters": {"detect_success_rate": 0.93, "gate_rejected_occluded": 2},
    "stages": {"detect": {"count": 30, "mean_ms": 21.0, "p95_ms": 25.0}},
    "ui": {"state": "playing", "blocked": false},
    "variation": {"positions": 3, "repeated_positions": 0}
  }
}
```

CSV 每个采样一行，记录当时的累计计数和阶段均值；适合用表格工具做时间序列对比。

## 与离线回放一致性

`scripts/replay/run_replay.py --realtime` 的 `summary.realtime_counts` 与监控脚本都调用 `src/monitoring.py::build_monitor_counts`：`detections`、`detect_success_rate`、`gate_rejected_*`、`gate_passed`、`fen_dedup_skipped`、`engine_submitted` 等字段定义一致，可把回放结果与真实 RTMP 运行直接对比。

实时监控负责观察断流/重连与实时链路计数；真实 RTMP 录像、失败原帧和离线识别率报告使用 [RTMP_REPLAY.md](RTMP_REPLAY.md) 中的录制/回放脚本。两边共用本文的计数口径，但采集故障与视觉识别失败要分开解读。
