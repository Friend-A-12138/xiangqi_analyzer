# 眼镜 RTMP 录制、回放与失败帧

对应 issue #2 的 T04：先录制真实眼镜视角，再用项目的真实检测模型回放，
保存失败原帧、逐帧判定和识别率报告。**先测量，不改模型、阈值、ROI 或
采集参数**；只有在报告中看到明确瓶颈后再决定改什么。

## 1. 采集链路

```
眼镜 App --RTMP--> MediaMTX :1935 --RTMP--> 中国象棋分析器（实时检测）
                                  \--ffmpeg--> 本地录像（只读拉流）
```

本仓库只读拉流，不改变 MediaMTX 或分析器正在使用的流。视频可能含真实
环境画面，**本地保存，不入 git，未经同意不要上传到公开 issue**。仓库的
`replay_sets/` 已在 `.gitignore` 中。

## 2. 录制（自动分段重试）

需要 PATH 中的 `ffmpeg`/`ffprobe`，或用 `--ffmpeg` / `--ffprobe` 指定：

```bash
python scripts/rtmp/record_rtmp.py \
  --url rtmp://127.0.0.1:1935/live/xiangqi \
  --out replay_sets/rtmp_20270102_1230 \
  --duration 120 --attempts 8
```

行为：

- 用 ffmpeg `-c copy` 保存，默认只保留视频轨（检测只需要画面；需要音频时加
  `--audio`）；
- 每次提前断流后，把已录到的有效媒体保留为 `segment_001.flv` 等分段，等待
  `--retry-delay` 秒后继续，直到有效媒体累计达到 `--duration` 或用完
  `--attempts`；
- **ffmpeg 在 RTMP 输入 I/O 错误时可能仍返回 0**，所以脚本用 ffprobe 的真实
  时长判定：`target_reached` / `stream_error` / `short` / `probe_failed` /
  `failed`，不把退出码 0 当作录制成功；
- `recording.json` 记录脱敏后的 URL、每段开始/结束时间、实际时长、帧数、
  分辨率、退出码、流错误和总状态（`complete` / `partial` / `failed`）。

输出示例：

```text
replay_sets/rtmp_20270102_1230/
├── recording.json
├── segment_001.flv
├── segment_001.log
└── ...
```

`stream_error_count` 和失败尝试次数属于采集链路，不要算进视觉识别率。

## 3. 同时用 T03 监控实时链路

实时服务需已经用 RTMP 作为输入并正在分析。在另一个终端执行：

```bash
export XIANGQI_PASSWORD=你的密码
python scripts/monitor/monitor.py --duration 120 --interval 2 \
  --json t04_measurements/live_monitor.json \
  --csv t04_measurements/live_monitor.csv
```

这会用基线差值采集实时 `detect_calls` / `gate_checked`、三类拒识、稳定
闸门、引擎提交、`rtmp_frames_read`、读取失败与重连。实时窗口和录像窗口
时间接近但不要求完全重合：实时窗口回答“流稳不稳、实时链路走到哪一步”，
录像回放回答“每个失败画面是什么、模型输出和置信度是多少”。指标口径见
[MONITORING.md](MONITORING.md)。

## 4. 回放录像

推荐使用与服务相同的 Python 运行环境（provider 会影响时延；CPU 回退也能
跑，但报告会如实记录实际 provider）。只传 `--recording` 时会按 manifest
的分段顺序处理：

```bash
python scripts/rtmp/run_rtmp_replay.py \
  --recording replay_sets/rtmp_20270102_1230/recording.json \
  --config config/config.json \
  --output replay_sets/rtmp_20270102_1230/analysis \
  --every 1.0 --think-time 2000
```

也可以显式传一个或多个 `--video`。常用参数：

- `--every`：按录像时间抽样间隔；未指定时，`legacy` 模式为 1 秒，分场景 RTMP 模式取
  `stream_analysis_interval`（默认 0.1 秒），与实时循环一致；分场景模式下若手动指定更大的
  间隔，需要保证短窗内仍能收集到 `stream_consensus_min_samples` 个样本，否则不会放行；
- `--think-time`：回放引擎思考时间，默认使用配置文件；
- `--max-frames`：限制样本量，0 为全部；
- `--no-ui-guard` / `--no-frame-diff`：仅用于隔离排查，默认与实时循环一致；
- `--max-failure-images`：默认 0（全部失败帧都保存）；需要控制磁盘时可设上限；
- `--overwrite`：覆盖该输出目录之前的回放产物（默认拒绝，避免混用旧失败帧）。

回放流程与 Web 实时循环的 RTMP 分支一致。默认 `legacy` 模式：

```
界面保护 -> 动态 ROI 帧差 -> prepare_analysis（真实 ONNX 模型）
         -> 遮挡/低置信度/FEN 校验 -> 稳定帧闸门 -> FEN 去重
         -> finish_analysis（真实 Pikafish，仅闸门放行且非重复时）
```

界面保护拦截帧与实时循环一样清空闸门、动态 ROI；帧差无变化时也重置闸门。
每个录像分段开始时重置稳定帧/去重状态，避免跨断流把不同时间拼成“连续稳定”。

配置 `stability_policy=scene` 时，回放按 RTMP/眼镜口径选择短窗逐格融合：

```
界面保护 -> prepare_analysis -> 短窗样本入窗（方向/遮挡上限）
         -> 逐格加权投票 -> 融合 FEN 合法 + 逐格支持度 -> 连续确认 -> FEN 去重
         -> finish_analysis（仅确认且非重复时）
```

短窗模式与实时循环一样绕过帧差跳过，保证静止棋盘也能以 10Hz 入窗；界面保护仍清空窗口，
检测失败不清空已有样本（按窗口时间自然过期）。单帧遮挡/低置信度/非法 FEN 不再整帧拒识，
确认放行后引擎分析与结果展示使用融合后的棋盘/FEN（不会继续使用当前单帧可能错误的棋盘），
因此 `frames.jsonl` 中通常只出现 `detection_failed` 失败类型和短窗 `waiting`，不再出现三类
`gate_rejected_*`。`summary.json` 的 `meta.sampling` 会记录 `stability_mode` 与实际
`every_sec`，`config` 会记录策略和全部短窗参数，`counts` 会记录 `stream_consensus_*` 计数器。

> 注意：短窗模式对 RTMP 录像有意义；回放静态图片集的
> `scripts/replay/run_replay.py` 在 `scene+stream` 配置下会直接报错退出，因为图片之间缺少可信的时间戳。

> **RTMP/眼镜场景的界面保护只使用固定/扩展模板**（结算页、3D 结算、断线及
> `blocking_*.png`），不启用“中央大矩形就是弹窗”的通用遮罩启发式。眼镜可能
> 拍摄实物棋盘，棋盘本身也是中央矩形；T04 测量中曾有 13/71 帧因此被误判为
> `overlay`。回放脚本默认与实时 `stream` 输入一致；`--no-ui-guard` 则是连同
> 模板一起关闭，仅用于隔离排查。修复前的原始对照输出仍在
> `analysis/`，修复后的复测应另建输出目录（如 `analysis_after_overlay_fix/`）。

## 5. 失败类型与产物

| 回放 action（连续确认模式） | `failure_type` | 原始帧/触发条件 |
|---|---|---|
| `detection_failed` | `detector_failed` | `prepare_analysis` 返回 `None`（检测器失败/未找到棋盘） |
| `rejected_occluded` | `occluded` | `occluded_count > 0`（遮挡优先于置信度判断） |
| `rejected_confidence` | `low_confidence` | `confidence < min_confidence` |
| `rejected_invalid` | `invalid_fen` | 检测到布局，但 FEN/棋盘校验不通过 |

界面保护（`ui_guard_blocked`）是安全暂停，不是棋盘识别失败统计；它单独
保存到 `blocked/`，并在摘要中计数。`waiting`、`dedup`、`frame_diff_skipped`
也保留在逐帧索引中，但不计入四类失败。

短窗融合模式下，上表三类 `rejected_*` 不适用：这些单帧问题进入逐格投票窗口，
只有检测器完全失败才记 `detection_failed`；窗口样本数、方向和遮挡跳过、合法候选、
支持度拒绝、连续确认分别见 `counts` 的 `stream_consensus_*` 字段。

输出目录：

```text
analysis/
├── report.md             # 样本量、成功率、失败分类占比、时延、典型失败帧
├── summary.json          # 聚合指标、模型/引擎/provider 配置、产物索引
├── frames.jsonl          # 每个采样帧的 action、FEN、置信度、耗时与时间戳
├── failure_index.csv     # 仅失败事件，含时间戳、原因、原帧相对路径
├── failures/             # 原始整帧 JPEG（未叠加识别框）
└── blocked/              # 界面保护拦截的原始整帧
```

每条索引包含：

- `sequence` / `segment` / `frame_index`：唯一序号、分段与录像帧号；
- `source_time_sec`：录像内相对时间；`recorded_at`：由 manifest 分段开始时间
  加相对时间得到的近似绝对时间；
- `failure_type` / `failure_detail` / `action`：失败原因与原因文本；
- `confidence` / `occluded_count` / `player_side` / `fen`：检测输出；
- `image_path`、`detect_ms`、`recognize_ms`、`prepare_wall_ms`、`wall_ms`。

`summary.json` 还记录实际检测模型及其 SHA-256、ONNX Runtime 可用/实际
provider、Pikafish 路径与 SHA-256、`uci_options`、`think_time`、采样间隔、
分段信息与 warmup 结果。测试中的报告与接口同 T03 共用
`src/monitoring.py` 的计数口径。

## 6. 如何解读

- **检测成功率** = `gate_checked / detect_calls`，只表示“检测器是否返回了
  棋盘结果”，不等于“这帧能用来下棋”；
- 遮挡/低置信度/非法 FEN 是检测成功后的质量拒识，另外看 `gate_pass_rate`、
  `engine_submitted` 和失败分类；
- RTMP 读失败/重连是采集链路，界面保护是安全状态机，两者与视觉识别率
  分开看；
- 本机 2027-01-02 实测数据和失败帧在本地 `t04_measurements/` 与
  `replay_sets/`，不随仓库提交；issue 只引用统计结论和本地路径。
