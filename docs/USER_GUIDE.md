# 中国象棋AI分析器 - 使用指南

## 📚 目录

1. [安装与启动](#安装与启动)
2. [配置说明](#配置说明)
3. [输入源配置](#输入源配置)
4. [Web 界面使用](#web-界面使用)
5. [中文记谱与箭头](#中文记谱与箭头)
6. [GPU 加速](#gpu-加速)
7. [内网穿透](#内网穿透)
8. [测试与日志](#测试与日志)

## 🚀 安装与启动

```bash
git submodule update --init --recursive
pip install -r requirements.txt
pip install -r requirements-onnxruntime-cpu.txt   # 或 -gpu.txt
python main.py
```

访问 <http://localhost:5000>，默认账号 `admin / admin123`、`guest / guest123`。
Pikafish 引擎与模型的准备见 [QUICK_START.md](QUICK_START.md)。

## ⚙️ 配置说明

配置文件为 `config/config.json`，也可以直接在 Web 设置页修改，保存后写回同一文件。

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `engine_path` | 空 | Pikafish 可执行文件路径 |
| `pose_model_path` | `onnx/pose/4_v6-0301.onnx` | 姿态检测模型 |
| `classifier_model_path` | `onnx/layout_recognition/nano_v3-0319.onnx` | 棋子分类模型 |
| `source_type` | `file` | `file` / `stream` / `emulator` / `screen` |
| `source_value` | 空 | 当前 `source_type` 生效的输入源值，由 `source_values[source_type]` 同步，见「输入源配置」 |
| `source_values` | `{"file":"","stream":"rtmp://127.0.0.1:1935/live/xiangqi","emulator":"MuMu","screen":""}` | 各输入源分别记住的最后保存值；设置页切换输入源时自动填入对应值，没有历史记录时使用这里的默认值 |
| `player_side` | `red` | 我方执子：`red` / `black` / `auto`，同时决定棋盘显示朝向。`auto` 按原图红帅/黑将上下位置推断：红帅在下→执红，红帅在上→执黑；首帧生效，之后连续 3 帧一致才切换 |
| `auto_play` | false | 仅模拟器模式：引擎分析完成后自动点击推荐走法的起点和终点（默认关闭）。点击方式由 `emulator_control_mode` 决定；己方走子生效后会在提交引擎前跳过确认性重搜并等待对手走子；非模拟器输入不会点击 |
| `variation_enabled` | false | 规则变招开关（仅自动下棋）：只在单方长将明确成立时，改走不继续将军的候选；普通重复局面以及长捉、长杀等复杂棋例不自动换步；手动分析仍显示引擎最佳着 |
| `variation_threshold` | 4 | 长将循环确认：同一局面出现次数（含首次，4–10）。默认 4 = 首局面 + 3 个完整循环；只有我方循环中每步都将军且对方没有反将才触发；没有非将军候选时暂停自动点击 |
| `variation_max_score_loss` | 100 | 变招候选相对原最佳着允许的最大评分下降（centipawn，0–500）；超过上限则暂停自动点击并保留原最佳供展示 |
| `emulator_control_mode` | `window` | 模拟器控制方式：`window`＝窗口截图 + 系统鼠标（默认、通用，需要窗口可见且不被遮挡）；`mumu_ipc`＝MuMu 外部渲染器 IPC 增强（仅 MuMu，需先检测通过） |
| `mumu_install_path` | 空 | MuMu 安装根目录（包含 `shell` 或 `nx_device`）；留空时自动从运行中的进程、卸载注册表和常见目录探测 |
| `mumu_instance_index` | `0` | MuMu 多开实例编号（0-99），主实例通常为 0 |
| `think_time` | 2000 | 引擎思考时间（毫秒） |
| `ponder_enabled` | false | 仅模拟器自动下棋：等待对手时按引擎预测着法后台思考；只有 FEN、轮次、think_time、MultiPV 和完整历史全部匹配才复用，否则取消；默认关闭 |
| `ponder_max_seconds` | 10 | Ponder 最长秒数（2–60）；超时自动取消并丢弃，实际下限不低于 think_time + 2 秒 |
| `analysis_interval` | 3 | 实时分析间隔（秒）；模拟器/屏幕/兼容模式使用 |
| `stability_policy` | `legacy` | 稳定确认策略：`legacy` 保持旧行为；`scene` 启用分场景策略（模拟器 2 帧、RTMP 0.1 秒采样 + 短窗逐格融合、屏幕保持连续 3 帧） |
| `emulator_stable_frame_count` | 2 | `scene` 模式下模拟器连续确认帧数 |
| `stream_analysis_interval` | 0.1 | `scene` 模式下 RTMP/眼镜分析采样间隔（秒，0.05–1.0） |
| `stream_consensus_window_sec` | 0.5 | RTMP 短窗融合窗口（秒） |
| `stream_consensus_min_samples` | 5 | 短窗内最少可用样本数 |
| `stream_consensus_min_cell_obs` | 2 | 每个格子最少有效观测次数 |
| `stream_consensus_max_occluded_cells` | 10 | 单帧遮挡超过该格数时不入窗（不清空历史） |
| `stream_consensus_confirmations` | 2 | 融合候选连续确认次数 |
| `stream_consensus_min_support` | 0.9 | 平均逐格支持度下限 |
| `frame_diff_threshold` | 3.0 | 画面变化阈值（灰度均方差），0 不跳过；场景化阈值缺失时回退 |
| `frame_diff_thresholds` | `{"file":3.0,"emulator":5.0,"screen":8.0,"stream":12.0}` | 按输入源场景的帧差阈值：模拟器静止画面默认 5.0（实测渲染噪声上限 2.72），实拍/视频流抖动阈值更高。比较范围为最近检测得到的动态棋盘 ROI |
| `max_users` | 5 | 账号数量与在线人数上限（1-20） |
| `uci_options` | `Threads=物理核数, Hash=512` | 引擎启动时下发；`Hash` 单位 MB |
| `repetition_rule` | `AsianRule` | 新版 Pikafish 的重复/长将长捉规则模式；旧引擎忽略。`ChineseRule` 是简化版，不等于完整 CXA 2020 或 JJ |
| `onnx_providers` | `["CUDAExecutionProvider","CPUExecutionProvider"]` | 检测模型 provider，不可用时自动回退 CPU |
| `stable_frame_count` | 3 | 连续稳定帧数：`legacy` 模式所有实时源使用；`scene` 模式下屏幕输入使用 |
| `min_confidence` | 0.5 | 连续确认模式下平均置信度低于该值的帧拒识；含遮挡 `x` 的帧一律拒识（RTMP 短窗模式使用逐格证据与支持度） |
| `enable_tunnel` | false | 是否启用内网穿透 |
| `tunnel_type` | ngrok | `ngrok` / `frp` |
| `tunnel_config` | `{}` | ngrok：`auth_token`、`region`；frp：`server_addr`、`server_port`、`token`、`subdomain` |

> 设置页的输入源值按类型分别记忆：切换「信号源类型」时，流地址、模拟器名称/窗口标题、截图区域会自动填入各自最后保存的值；从未保存过的类型使用默认值（模拟器 `MuMu`、流地址 `rtmp://127.0.0.1:1935/live/xiangqi`）。保存时写入完整 `source_values` 并同步当前 `source_value`；旧配置只有 `source_value` 时，加载后迁移到当前输入源，其他输入源保留默认值。

> 设置页的「画面变化阈值」按**当前输入源**读写 `frame_diff_thresholds[source_type]`：切换输入源会显示各自保存的值，保存时保留其他输入源。旧配置若只有 `frame_diff_threshold` 而没有 `frame_diff_thresholds`，加载时会将该单值迁移到当前 `source_type` 的场景阈值（其他场景保留默认值）。

> **稳定确认策略**：设置页「稳定确认策略」默认 `legacy`，所有实时源仍要求 FEN 连续 `stable_frame_count` 帧一致。
> 选择 `scene` 后：模拟器改为连续 2 帧（`emulator_stable_frame_count`），帧差“无变化”时只冻结计数不重置；
> RTMP/眼镜改为 0.1 秒采样并绕过帧差跳过，最近 0.5 秒的样本逐格加权投票，单帧遮挡/低置信度/非法 FEN
> 不会直接清空历史，只有融合 FEN 合法、每格观测数达标、平均支持度 ≥0.9 且候选连续确认 2 次才提交引擎；
> 屏幕输入保持连续 3 帧。界面保护命中时仍会清空稳定历史。`auto_play` 仍仅适用于模拟器，
> 单图/批量上传不受影响。高级短窗参数可在配置文件中调整，详见 [README.md](../README.md)。

### 命令行参数

```bash
python main.py --engine-path Pikafish/src/pikafish.exe \
               --source-type emulator --source-value "MuMu" \
               --no-browser --port 5000
```

命令行参数的优先级高于配置文件。

## 🎥 输入源配置

| 类型 | `source_value` 示例 | 说明 |
|---|---|---|
| 图片文件 `file` | 空 | 在 Web 页面上传图片 |
| 视频流 `stream` | `rtmp://localhost/live/chess` | OpenCV 打开 RTMP/RTSP 流 |
| 模拟器 `emulator` | `MuMu` 或完整窗口标题 | 设置页可点「刷新窗口」选择 |
| 屏幕 `screen` | `100,100,800,600` | `x,y,width,height`，留空为全屏；支持中文逗号 |

> 模拟器自动下棋：在设置页「模拟器」配置中勾选「分析完成后自动点击走法（自动下棋）」。开启后引擎每给出一步推荐，会按检测到的棋盘位置先点击起点、再点击目标点；仅模拟器输入生效。默认窗口鼠标方式下，模拟器窗口必须可见且不被其他窗口遮挡。请从轮到我方走子时开始分析；己方走子生效后（检测到点击后的新局面）会在提交引擎前识别并跳过确认性重搜，等待对手走子，再分析并点击下一手。等待对手期间只接受己方确认局面、上一已分析局面或对手恰好走一步后的新局面，动画中间帧不会触发引擎。引擎搜索完成后、实际点击前还会重新抓帧识别并确认棋盘、执子、遮挡和置信度；若期间局面已变化，本次推荐会丢弃且不点击，下一轮按新棋盘重新搜索。检测到结算/结果页、3D 结算、断线或阻塞弹窗（含长将/裁决等提示）时，会暂停引擎提交和自动点击，界面恢复后再继续；识别到的暂停原因会显示在首页提示和诊断页。RTMP/眼镜输入只使用固定/扩展界面模板，不启用通用居中矩形遮罩，避免把实物棋盘误判成阻塞弹窗；模拟器/屏幕仍保留通用遮罩兜底。检测到标准开局初始局面时会重置上一盘的等待状态：我方执红直接开始分析，我方执黑先等待红方第一步。窗口鼠标方式点击期间会临时关闭 `pyautogui` 的默认暂停以降低额外耗时，点击间隔不变。使用 `auto` 执子时请确保 auto 判断准确；初次使用建议先观察一两步确认点击落点。
>
> **规则变招、完整历史与 Ponder**：自动下棋会记录双方完整走子，回放校验后发给 Pikafish（`position ... moves`）；新版引擎按 `repetition_rule` 模式在搜索中处理长将/长捉等循环。应用层的 MultiPV 兜底仍只处理“单方长将三个完整循环”：默认阈值 4（同一局面出现次数，含首次，可配置 4–10），并排除评分相对原最佳下降超过 `variation_max_score_loss`（默认 100cp，可配 0–500）的候选；无合格候选时只暂停自动点击。自动判罚目前不等同完整 CXA 2020，也不应假定 `ChineseRule` 等于 JJ；实际 JJ 长捉棋例与引擎模式对照见 [PIKAFISH_ADAPTER.md](PIKAFISH_ADAPTER.md)。Ponder 默认关闭，只有预测着法、局面、轮次、think_time、MultiPV 和完整历史全部匹配时才复用，否则取消并正常搜索。

规则依据和未覆盖的应用层棋例范围见 [VARIATION_RULES.md](VARIATION_RULES.md)。

> **MuMu IPC 增强（可选）**：默认仍使用「窗口截图 + 系统鼠标」，通用性最好。Windows 上符合条件时，可在「模拟器控制方式」切换为「MuMu IPC 增强」，然后停止分析并点击「检测 MuMu IPC」。要求：64 位 Windows；正在运行的 MuMu 安装目录包含 `shell/sdk/external_renderer_ipc.dll`（路径留空会自动探测）；多开时填写正确实例编号。检测只读取画面并检查接口，不会点击游戏；检测通过后才允许保存并启用，成功时会显示截图采集相对窗口方式的实测耗时对比。
>
> MuMu IPC 模式直接读取模拟器画面并向模拟器注入触摸，不占用宿主鼠标，坐标就是模拟器画面坐标，因此不再依赖窗口位置；稳定帧检测、引擎搜索和识别流程仍然保留。页面上显示的百分比**仅代表截图采集阶段**，不等于单步或整局提速，实际耗时还受引擎思考时间、稳定帧等待等影响。若在开始分析或运行过程中连接失败，会暂停并提示，不会静默改用鼠标点击；随时可以切回默认窗口方式。

图片上传会按 EXIF Orientation 自动校正方向；HEIC（iPhone 照片）需安装可选依赖
`pip install -r requirements-heic.txt`（pillow-heif），未安装时会提示转为 JPEG。

## 🌐 Web 界面使用

- **首页**：开始/停止分析、实时预览、棋盘分析、推荐走法、单图上传、批量分析
- **设置页**：引擎与模型路径、信号源、模拟器控制方式与 MuMu IPC 检测、自动下棋与变招（开关、阈值）、我方执子、思考时间、分析间隔、画面变化阈值、
  引擎线程数/哈希表、内网穿透、用户管理
- **棋盘分析**：显示 FEN、行列坐标、朝向徽标、棋盘布局与走法箭头；朝向随「我方执子」变化
- **用户管理**：在线人数、添加/删除用户（密码 PBKDF2 哈希存储，保存在 `config/users.json`）

## 📖 中文记谱与箭头

推荐走法会同时显示坐标与中文记谱，例如：

| 坐标 | 中文记谱 | 说明 |
|---|---|---|
| `h2e2` | 炮二平五 | 红方右炮平中（h 为红二路） |
| `b2e2` | 炮八平五 | 红方左炮平中（b 为红八路） |
| `h0g2` | 马二进三 | 红方右马 |
| `b0c2` | 马八进七 | 红方左马 |
| `h9g7` | 马8进7 | 黑方使用阿拉伯数字 |

规则（按《象棋竞赛规则》）：

- 红方用中文数字，黑方用阿拉伯数字；**路号按走子方自己的视角从右往左数**：
  红方 `i`=一路 … `h`=二路 … `a`=九路；黑方 `a`=1路 … `h`=8路 … `i`=9路
- 车/炮/兵/卒/帅/将的进/退跟移动行数，马/相/仕跟目标列
- 同列多个同种棋子：2 个用「前/后」，3 个用「前/中/后」，
  4 个用「前/二/三/后」，5 个用「前/二/三/四/后」
- 同方兵/卒分布在两条及以上纵线且每条都有多个时，只对这些纵线上的兵/卒统一编号：
  按己方视角从右到左、同列从前到后依次为「一兵/二兵/三兵…」或「1卒/2卒/3卒…」；
  其他纵线上的单兵/单卒不参与编号，仍用普通路号（如「兵五进一」）
- 「前」= 更靠近对方底线的一枚（红黑各自视角）
- 吃子不额外加「吃」，也不追加「将/绝杀」

箭头：红方红色、黑方蓝色，头部长度 = 0.5 格、线宽 = 0.08 格，与走法长短、图片大小无关。
无法记谱时（例如同列超过 5 个，规则之外）会显示坐标并给出原因。

## ⚡ GPU 加速

默认 CPU；NVIDIA 显卡可按 README 的「GPU 加速（可选）」切换 `onnxruntime-gpu`，
实测单图检测从 0.216s 降到 0.028s。首次推理约 12 秒属于正常预热。

## 🔓 内网穿透

1. 设置页选择 ngrok 或 frp 并填写令牌/服务器信息
2. 点击「保存配置」→「启动穿透」
3. 页面显示公网 URL 后即可远程访问，点击「停止」关闭

需要本机安装 `ngrok` 或 `frpc` 客户端。

## 📈 监控脚本

服务运行时可用监控脚本采样 `/api/diagnostics`，输出终端汇总、JSON 和 CSV，关注检测成功率、拒识分类、稳定确认（含短窗样本/候选/支持度拒绝）、引擎提交/失败、自动下棋、界面保护、变招和 RTMP 重连等指标：

```bash
# 固定采样 60 秒
python scripts/monitor/monitor.py --duration 60 --interval 2 \
  --json logs/monitor.json --csv logs/monitor.csv

# 手动停止（Ctrl+C 后仍生成汇总）
python scripts/monitor/monitor.py --duration 0 --interval 2
```

密码可通过 `XIANGQI_PASSWORD` 环境变量提供。指标定义、JSON 结构以及和回放脚本的统计口径见 [MONITORING.md](MONITORING.md)。

## 🧪 测试与日志

```bash
python test_system.py          # 系统完整性
python -m pytest               # 368 个单元/接口用例
python tests/test_pikafish.py <引擎路径>
python tests/test_debug.py --interactive
```

日志位于 `logs/xiangqi_analyzer.log`，实时分析跳过的记录形如
`画面无变化，跳过（差异 0.00 < 阈值 3）`。
