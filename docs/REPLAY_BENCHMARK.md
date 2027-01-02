# 回放集与离线基准（P0-1）

用于"先量化再优化"的固定输入集。**回放数据体积大，不入 git**；仓库只保存生成脚本与说明。
所有命令在仓库根目录执行。

## 两套回放集

| 类型 | 生成方式 | 建议规模 | 用途 |
|---|---|---|---|
| 模拟器抓帧序列 | `capture_emulator_frames.py` 从模拟器窗口抓帧 | 30–60 帧，间隔 1s | 静止画面场景（模拟器）基准 |
| 手机实拍视频抽帧 | `extract_video_frames.py` 从手机录像抽帧 | 60–120 帧，间隔 0.5s | 抖动/透视/移动棋盘场景基准 |

输出目录（默认 `replay_sets/<name>/`，已加入 `.gitignore`）：

```text
replay_sets/<name>/
├── frame_0000.png / frame_0000.jpg
├── ...
└── meta.json        # 类型、窗口/视频来源、时间戳、每帧形状
```

### 1) 模拟器抓帧序列

```bash
python scripts/replay/capture_emulator_frames.py \
    --name emulator_20261229 --window MuMu --count 30 --interval 1.0
```

要求：模拟器窗口已打开并处于对局过程中；依赖 pyautogui/mss（安装见 `requirements.txt`）。

### 2) 手机实拍视频抽帧

```bash
python scripts/replay/extract_video_frames.py \
    --video D:/clips/phone_game.mp4 --name phone_20261229 --every 0.5 --max-frames 60
```

视频由手机拍摄，包含棋盘移动、手持抖动、光照变化；脚本按 fps 换算间隔抽帧，保存为 JPEG。

## 运行离线基准

```bash
# 只测检测（不启动引擎，最快）
python scripts/replay/run_replay.py --set replay_sets/emulator_20261229 --detect-only

# 完整分析：检测 + 引擎；think-time 可调
python scripts/replay/run_replay.py --set replay_sets/phone_20261229 --think-time 500 --json out/phone.json

# 实时判断链路回放：帧差 → 检测 → 质量/FEN → 稳定闸门 → 去重 → 引擎
python scripts/replay/run_replay.py --set replay_sets/phone_20261229 --realtime --think-time 500 --json out/phone_realtime.json

# 只跑前 10 帧
python scripts/replay/run_replay.py --set replay_sets/emulator_20261229 --detect-only --limit 10
```

- 使用 `config/config.json` 中的模型/引擎/provider 路径（`--config` 可换）。
- 默认（单图模式）与 `--realtime` 互不影响：默认逐张调用 `analyze_image()` 测单图/单次完整耗时；`--realtime` 使用与 Web 实时循环相同的帧差、质量/FEN 校验、稳定帧闸门和去重判定，只有放行且不重复时才提交引擎。
- `stability_policy=scene` 且输入源为模拟器时，`--realtime` 使用 `emulator_stable_frame_count`（默认 2）连续确认；屏幕输入仍用 `stable_frame_count`。静态图片集没有短窗融合所需的时间戳，因此 `scene+stream` 会提示改用 `scripts/rtmp/run_rtmp_replay.py` 回放 RTMP 视频。
- 单图模式输出：逐帧 `wall_ms`、`detect_ms`、`recognize_ms`、`engine_ms`，以及 `summary`（阶段均值、墙钟 mean/median/min/max）。
- `--realtime` 模式额外为每帧输出 `action`（`frame_diff_skipped`、`detection_failed`、`gate_rejected_*`、`gate_waiting`、`dedup`、`submit`）和 `engine_submitted`，并在 `summary.realtime_counts` 输出 `detections`、帧差跳过/变化数、`gate_checked`、`gate_waiting`、三类拒识、`gate_rejected_total`、`gate_passed`、`fen_dedup_skipped`、`engine_submitted`。相同序列与 Web 实时循环的计数口径一致。
- `--detect-only`、`--realtime` 和不带模式的单图/完整分析互斥。
- 建议先跑一遍让 GPU 预热，再记录结果；GPU 首次推理会慢（见 README「GPU 加速」）。
- `metrics.reset()` 在每个回放集开始时执行，因此同一进程多次运行互不影响。

## 分段计时（分析循环内）

实时分析循环每轮输出一行 INFO 日志：

```text
⏱ 分段耗时: capture=12.3ms diff=0.5ms detect=38.0ms recognize=20.1ms engine=2004.0ms render=4.2ms auto_play=0.0ms total=2080.5ms
```

| 阶段 | 来源 |
|---|---|
| `capture` | 分析循环取帧耗时 |
| `diff` | 帧差分计算耗时 |
| `detect` | `ChessboardDetector.detect()` 整体耗时（含关键点 + 分类） |
| `recognize` | 透视变换 + 棋子分类耗时（`stage_times.classify`） |
| `engine` | `PikafishEngine.get_best_move()` 墙钟耗时（含思考时间） |
| `render` | 结果序列化 + WebSocket 推送耗时 |
| `auto_play` | 模拟器自动下棋的两次点击及间隔耗时（仅开启自动下棋时记录） |
| `total` | 本轮循环总耗时 |

预览采集循环另有 `preview_capture` / `preview_render` 两项指标（不打印 INFO 日志，诊断页可见）。
所有指标由 `src/metrics.py` 的进程内 `metrics` 收集，诊断页 `/diagnostics` 展示均值、P95 与命中率。

## 建议的验证流程

1. 生成两套回放集（模拟器、手机实拍各一套），保存到 `replay_sets/`；
2. 先跑基线 JSON（如 `out/baseline_emulator.json`、`out/baseline_phone.json`）；
3. 之后每项优化（局部 ROI 差分、稳定帧闸门等）完成后用**同一组**命令重跑并对比 `summary`；逐帧/逐局优化效果可用 `--realtime` 对照 `realtime_counts` 中的检测、拒识、去重与引擎提交次数；
4. 对比时同时关注 `detect_ms` 是否上升（识别负担）与 `wall_ms` 是否下降（跳过浪费的检测/引擎）。

## RTMP 录像专项回放

真实眼镜 RTMP 不能只当成静态图片集：流会断、画面有双手/角度变化，还需要把采集故障与视觉识别失败分开。使用 T04 专用脚本：

```bash
python scripts/rtmp/record_rtmp.py --url rtmp://127.0.0.1:1935/live/xiangqi \
  --out replay_sets/rtmp_20270102_1230 --duration 120 --attempts 8

python scripts/rtmp/run_rtmp_replay.py \
  --recording replay_sets/rtmp_20270102_1230/recording.json \
  --config config/config.json --output replay_sets/rtmp_20270102_1230/analysis \
  --every 1.0 --think-time 2000
```

录制器按实际媒体时长判断是否提前断流并自动分段重试；回放器走与实时循环相同的界面保护、帧差、质量/FEN、稳定闸门和去重流程，输出逐帧索引、失败原帧与识别率报告。失败原因定义、产物字段和解读边界见 [RTMP_REPLAY.md](RTMP_REPLAY.md)。
