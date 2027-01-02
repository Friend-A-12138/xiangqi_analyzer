# 中国象棋AI分析器

基于深度学习和象棋引擎的中国象棋实时分析系统，支持棋盘检测、棋子识别、AI推荐走法与中文记谱。

## ✨ 功能特性

- 🎯 **智能棋盘检测**: 自动识别中国象棋棋盘和棋子位置
- 🤖 **AI走法推荐**: 集成 Pikafish 引擎，提供专业的走法建议
- 🖱️ **模拟器增强控制（可选）**: 默认窗口截图 + 系统鼠标；Windows MuMu 可切换到 MuMu IPC 增强，检测通过后直接读取模拟器画面并在模拟器内点击，不占用宿主鼠标
- 📖 **中文记谱**: 坐标走法自动翻译为「马二进三」「炮二平五」等标准记谱
- 🔊 **语音播报**: 手机浏览器打开 `/voice` 页面，点「开启语音播报」后每次新定稿结果会朗读「红方，炮二平五」，可经蓝牙从眼镜扬声器输出
- ➡️ **走法箭头**: 在棋盘与实时预览上叠加起点到终点的箭头
- 📹 **多源输入**: 支持图片、RTMP 流、模拟器截图、屏幕截图
- 🖼️ **批量分析**: 一次上传多张棋谱图片，逐张输出 FEN 与推荐走法
- 🌐 **Web 界面**: 实时显示分析结果，棋盘朝向跟随「我方执子」
- ⚡ **GPU 加速（可选）**: 检测模型可切换到 CUDA，实测约 7.8 倍加速
- 🔓 **内网穿透**: 支持 ngrok/frp，可在设置页直接配置与启停
- 👥 **用户管理**: 多用户访问，可配置数量上限并在页面上增删用户
- ♟️ **我方执子**: 指定红方/黑方走子，避免引擎按错误一方分析

## 💻 环境要求

- **Python 3.11**：本项目在 **Python 3.11.9 / Windows** 上完成验证（其他 3.11.x 版本通常可用）
- **Pikafish 引擎**：使用官方 release 二进制（见下文），或自行编译
- **检测模型**：仓库已内置 `onnx/pose/4_v6-0301.onnx` 与 `onnx/layout_recognition/nano_v3-0319.onnx`
- **检测器子模块**：`Chinese_Chess_Recognition`，验证版本为提交 `4bcaf91`
- **GPU（可选）**：NVIDIA 显卡 + CUDA 运行库，见「GPU 加速（可选）」

## 🚀 快速开始

### 1. 获取代码与子模块

```bash
git clone <本仓库地址>
cd xiangqi_analyzer
git submodule update --init --recursive
```

检测器代码位于 `Chinese_Chess_Recognition` 子模块，必须先初始化，否则只能使用模拟检测器。

> 验证基准：`Chinese_Chess_Recognition` 提交 `4bcaf91`。仓库中的子模块指针由维护者更新，若你拉取到别的提交，请以该版本为参照。

### 2. 安装 Python 依赖

```bash
# 1) 运行时依赖（不包含 ONNX Runtime）
pip install -r requirements.txt

# 2) ONNX Runtime：按硬件二选一
pip install -r requirements-onnxruntime-cpu.txt   # 默认：CPU 推理
# pip install -r requirements-onnxruntime-gpu.txt # 可选：NVIDIA GPU
```

> 基础依赖故意不含 ONNX Runtime：CPU 版与 GPU 版共用 `onnxruntime` 模块，混装会互相覆盖。重装 `requirements.txt` 不会动已安装的 GPU 版。

开发/测试还需要：

```bash
pip install -r requirements-dev.txt   # 包含运行时依赖 + pytest/black/flake8
```

**可选：HEIC 图片支持**（iPhone 照片）：

```bash
pip install -r requirements-heic.txt   # pillow-heif==1.9.0；不装不影响 JPEG/PNG
```

未安装 pillow-heif 时上传 HEIC 会返回明确提示（请转 JPEG 或安装依赖），不会导致服务异常。
所有上传图片会按 EXIF Orientation 自动校正方向（`cv2` 不处理 EXIF，竖拍照片此前会旋转 90°）。

### 3. 准备 Pikafish 引擎

从 [Pikafish 官方 Releases](https://github.com/official-pikafish/Pikafish/releases) 下载最新发布包。本项目验证的是 **Pikafish 2026-09-06**，包内包含：

- `Pikafish-Windows-x86-64-universal.exe`（Windows 可执行文件）
- `pikafish.nnue`（神经网络权重，必需）

Windows 下可用系统自带的 `tar` 解压（已验证）：

```bash
tar -xf Pikafish.2026-09-06.7z -C Pikafish/src
```

Linux/macOS 请使用 `7z`/`p7zip` 解压。随后把可执行文件与 `pikafish.nnue` 放在同一目录，常见做法：

```text
Pikafish/src/pikafish.exe      # 与 pikafish.nnue 同目录
Pikafish/src/pikafish.nnue
```

- 也可以在设置页/配置文件中指定任意路径（`engine_path`）。
- **引擎二进制与 nnue 不入库**，请勿提交到仓库。
- Linux/macOS 需要执行权限：`chmod +x /path/to/pikafish`。

### 4. 启动服务

```bash
python main.py
# 或指定引擎/信号源
python main.py --engine-path Pikafish/src/pikafish.exe --source-type screen
```

也可以使用 `start.bat`（Windows）或 `start.sh`（Linux/macOS）。启动后访问 <http://localhost:5000>，默认账号：

- `admin` / `admin123`
- `guest` / `guest123`

## ⚡ GPU 加速（可选）

检测模型基于 ONNX Runtime。默认安装 CPU 版；NVIDIA 显卡可切换 GPU 版，实测单图检测约 **7.8 倍**加速。

### 前提

- NVIDIA 显卡（本机验证：RTX 5060 Ti 8GB）
- 显卡驱动正常（本机验证：617.42）
- CUDA 13 的 pip 运行库（本机验证版本见下）

### 安装（CUDA 13，已验证）

```bash
# 1) 先卸载 CPU 版，避免两个包共用 onnxruntime 模块
pip uninstall -y onnxruntime onnxruntime-gpu

# 2) 安装 GPU 版
pip install -r requirements-onnxruntime-gpu.txt

# 3) 安装 CUDA 13 运行库（本机已验证的组合，单行命令）
pip install nvidia-cuda-runtime==13.5.37 nvidia-cublas==13.10.0.20 nvidia-cudnn-cu13==9.28.1.4 nvidia-cufft==12.5.0.14 nvidia-curand==10.4.5.25 nvidia-cuda-nvrtc==13.5.37 nvidia-nvjitlink==13.5.37
```

> `onnxruntime-gpu` 自身只依赖 `numpy/flatbuffers/protobuf/packaging`，**不会自动安装 CUDA 运行库**；上面的 nvidia 包是单独安装的。
> CUDA 12 环境：本机未验证。请按 [ONNX Runtime 官方兼容表](https://onnxruntime.ai/docs/execution-providers/CUDA-ExecutionProvider.html) 选择匹配 CUDA 12 的 `onnxruntime-gpu` 版本，再执行上面前两步。

### 验证

```bash
python -c "import onnxruntime as ort; print(ort.__version__, ort.get_available_providers())"
```

输出中应包含 `CUDAExecutionProvider`。启动服务后日志会打印真实生效的 provider，例如：

```text
onnxruntime 1.32.0 可用 providers: ['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider']
请求 providers: ['CUDAExecutionProvider', 'CPUExecutionProvider'] -> 实际使用: ['CUDAExecutionProvider', 'CPUExecutionProvider']
pose 模型实际 provider: ['CUDAExecutionProvider', 'CPUExecutionProvider']
classifier 模型实际 provider: ['CUDAExecutionProvider', 'CPUExecutionProvider']
```

### 配置

```json
"onnx_providers": ["CUDAExecutionProvider", "CPUExecutionProvider"]
```

- 默认值即上面的顺序：优先 CUDA，不可用时自动回退 CPU。
- 只想要 CPU：改为 `["CPUExecutionProvider"]`。
- CUDA 不可用或会话创建失败时，程序会记录警告并自动用 CPU 重建，不会中断分析。
- Windows 上 pip 安装的 CUDA DLL 不在 PATH，程序在创建会话前会自动调用 `onnxruntime.preload_dlls()`；这也是不调用时 `get_providers()` 只剩 CPU 的原因。

### 实测收益

测试条件：示例图 `examples/demo002.png`（476×448），预热 3 次后取 5 次中位数。

| provider | 内部 detect_time | 端到端耗时（检测部分） |
|---|---|---|
| CPU | 0.25 s | **0.216 s** |
| GPU (CUDA) | 0.03 s | **0.028 s** |
| GPU 首次推理 | — | **11.9 s**（首次包含 CUDA kernel 编译与显存分配） |

### 首次预热说明

GPU 第一次推理会明显变慢（本机约 12 秒），之后稳定在 0.03 秒左右。

- **服务启动时会自动预热**：`main.py` 在初始化完成后于后台线程执行一次 dummy 推理
  （pose 与 classifier 各一次零输入前向），提前完成 CUDA kernel 编译与显存分配。
- 预热在后台进行，不阻塞 Web 启动；**预热失败不会阻断启动**，仅记录 WARNING 日志并
  回退到正常分析路径（届时首帧仍可能承担首次编译耗时）。
- 预热状态可在 `/diagnostics` 页面查看（见「服务诊断」）。
- 仍未预热时也可以手动先上传/分析一张图，再开始实时分析。

### 共存冲突的坑

- `onnxruntime`（CPU）与 `onnxruntime-gpu` 安装的是**同一个 Python 包路径**，同时存在会导致 `import onnxruntime` 行为不确定或 DLL 冲突。
- 切换方向前务必先 `pip uninstall -y onnxruntime onnxruntime-gpu`，再安装目标版本。
- 不要用 `pip install -r requirements.txt --upgrade` 之后又单独装 GPU 版：基础依赖里没有 ONNX Runtime，重复安装基础依赖是安全的；但手动 `pip install onnxruntime` 会覆盖 GPU 版。

## 📋 使用流程

### 场景1: 分析单张图片

1. 启动服务并登录
2. 在「上传图片分析」中选择图片，点击「分析图片」（无需先点「开始分析」）
3. 查看 FEN、棋盘布局、**中文记谱**、推荐走法与**箭头**

### 场景2: 批量分析棋谱图片

1. 首页「棋谱批量分析」选择多张图片（一次最多 10 张）
2. 点击「批量分析」，表格逐张显示 FEN、坐标走法、**中文记谱**、评估与耗时

### 场景3: 实时分析模拟器

1. 启动模拟器与对局
2. 设置页配置：信号源「模拟器」、模拟器名称或窗口标题（可点「刷新窗口」选择）、我方执子、引擎路径
3. 保存后返回首页，点击「开始分析」
4. 实时预览上会叠加走法箭头；画面无变化时会自动跳过检测（日志：`画面无变化，跳过`）
5. 如需自动下棋，在设置页「模拟器名称或窗口标题」下方勾选「分析完成后自动点击走法（自动下棋）」并保存。请从轮到我方走子时开始；引擎给出推荐后会先点击起点、再点击目标点。仅在模拟器模式下生效；己方走子生效后会在提交引擎前识别确认局面并跳过重复搜索，等待对手走子后再继续。等待对手时会忽略动画过渡局面；引擎返回后、点击前会再次抓帧识别，若局面已变化则丢弃本次推荐、不点击。检测到标准开局初始局面时会重置上一盘的自动下棋等待状态：我方执红直接开始分析，我方执黑先等待红方第一步。检测到结算/结果页、3D 结算、断线或阻塞弹窗时，暂停引擎提交与自动点击，画面恢复后继续。可另开「规则变招：仅单方长将时自动改走」（默认关闭，阈值默认 4）：仅当我方连续将军形成三个完整循环（同一局面出现 4 次）时，才排除继续将军的候选；普通重复局面以及长捉、长杀等复杂棋例不会自动换步。没有不继续将军的候选时只暂停自动点击，手动分析仍显示最佳着
   > 自动下棋会向引擎发送完整双方走子历史；新版 Pikafish 还可显式选择重复局面规则模式。规则变招候选默认最多允许相对原最佳下降 100 centipawn，超限则暂停自动点击。Ponder（等待对手时后台思考）默认关闭；细节和限制见 [docs/PIKAFISH_ADAPTER.md](docs/PIKAFISH_ADAPTER.md)
6. 可选 MuMu IPC 增强：在「模拟器控制方式」选择「MuMu IPC 增强」，停止分析后点击「检测 MuMu IPC」。检测通过才允许保存；成功会显示截图采集耗时相对窗口方式的实测对比。该模式通过 MuMu 外部渲染器 IPC 截图并注入触摸，保留稳定帧检测。默认窗口鼠标方式保持通用；运行时若 MuMu IPC 连接失败会暂停并提示，不会静默改用鼠标

### 场景4: 通过内网穿透远程访问

1. 设置页填写 ngrok AuthToken（或 frp 服务器信息）
2. 保存配置 → 启动穿透 → 页面显示公网 URL

### 场景5: RTMP 流 + 手机语音播报到眼镜

1. 电脑启动 MediaMTX（`mediamtx` 目录的 `start_mediamtx.bat`，见其 `README.txt`），
   小米眼镜 App 推流到 `rtmp://<电脑IP>:1935/live/xiangqi`
2. 设置页：信号源「RTMP/RTSP流」，信号源值 `rtmp://127.0.0.1:1935/live/xiangqi`，
   「我方执子」显式选红/黑（侧拍视角别用 auto），保存并点「开始分析」
3. 手机（已通过蓝牙连接眼镜）打开 `http://<电脑IP>:5000/voice` 并登录，
   点「开启语音播报」
4. 每次出现新的定稿结果，手机会念出 `红方，炮二平五`（结果里的 `voice_text` 字段），
   声音经手机当前媒体输出（蓝牙眼镜）播放；同时在大字区域显示这句

> 手机需要保持 `/voice` 页面在前台（建议屏幕常亮；页面会尝试申请 Wake Lock，但部分浏览器仅
> HTTPS 才允许）。停止播报会立即释放已持有的屏幕常亮锁；快速关闭再开启时，迟到的旧申请也会被立即释放，只保留当前会话的锁。分析、RTMP 拉流仍在电脑上运行；导航栏的「语音播报」入口在电脑上也能打开预览。
> 同一个新局面（FEN + 播报文本）只念一次；`voice_text` 也会随 `analysis_result` 推到首页。

## ⚙️ 配置说明

### 配置文件 (config/config.json)

```json
{
  "engine_path": "Pikafish/src/pikafish.exe",
  "pose_model_path": "onnx/pose/4_v6-0301.onnx",
  "classifier_model_path": "onnx/layout_recognition/nano_v3-0319.onnx",
  "source_type": "file",
  "source_value": "",
  "source_values": {"file": "", "stream": "rtmp://127.0.0.1:1935/live/xiangqi", "emulator": "MuMu", "screen": ""},
  "player_side": "red",
  "allow_mock_detector": false,
  "auto_play": false,
  "variation_enabled": false,
  "variation_threshold": 4,
  "variation_max_score_loss": 100,
  "think_time": 2000,
  "ponder_enabled": false,
  "ponder_max_seconds": 10,
  "analysis_interval": 3,
  "stability_policy": "legacy",
  "emulator_stable_frame_count": 2,
  "stream_analysis_interval": 0.1,
  "stream_consensus_window_sec": 0.5,
  "stream_consensus_min_samples": 5,
  "stream_consensus_min_cell_obs": 2,
  "stream_consensus_max_occluded_cells": 10,
  "stream_consensus_confirmations": 2,
  "stream_consensus_min_support": 0.9,
  "frame_diff_threshold": 3.0,
  "frame_diff_thresholds": {"file": 3.0, "emulator": 5.0, "screen": 8.0, "stream": 12.0},
  "max_users": 5,
  "uci_options": {
    "Threads": 14,
    "Hash": 512
  },
  "repetition_rule": "AsianRule",
  "onnx_providers": ["CUDAExecutionProvider", "CPUExecutionProvider"],
  "stable_frame_count": 3,
  "min_confidence": 0.5,
  "enable_tunnel": false,
  "tunnel_type": "ngrok",
  "tunnel_config": {
    "auth_token": "",
    "region": "ap"
  }
}
```

| 配置项 | 默认 | 说明 |
|---|---|---|
| `engine_path` | 空 | Pikafish 可执行文件路径 |
| `source_type` / `source_value` | `file` / 空 | `file`、`stream`（流地址）、`emulator`（名称或窗口标题）、`screen`（`x,y,w,h`）；`source_value` 是当前 `source_type` 生效的值 |
| `source_values` | 见下 | 各输入源分别记住的最后保存值：`{"file": "", "stream": "rtmp://127.0.0.1:1935/live/xiangqi", "emulator": "MuMu", "screen": ""}`。设置页切换输入源时自动填入对应值；没有历史记录时使用这里的默认值 |
| `player_side` | `red` | 我方执子：`red` 红方走子 / `black` 黑方走子 / `auto` 按原图红帅与黑将的上下位置推断用户方（红帅在下→执红，红帅在上→执黑；首帧生效，之后连续 3 帧一致才切换）；棋盘朝向随其变化 |
| `allow_mock_detector` | `false` | 默认 `false`：检测器子模块不可用时直接拒绝（不提交引擎、不产生语音）。仅演示用途可设为 `true`，结果会带 `mock: true`、`voice_text: null`，界面显示“演示模式”警告 |
| `auto_play` | `false` | 仅模拟器模式：分析完成后自动点击推荐走法的起点和终点。点击后端由 `emulator_control_mode` 决定；己方走子生效后会在提交引擎前跳过确认性重搜，等待对手走下一手再继续；等待期间忽略过渡局面，搜索完成后点击前复核当前棋盘，过期推荐不点击；检测到新局初始局面会重置上一盘等待状态；非模拟器输入不会触发点击 |
| `variation_enabled` | `false` | 仅自动下棋生效的规则变招开关：仅单方长将明确成立时，改走不继续将军的引擎候选；普通重复、长捉/长杀等复杂棋例不自动判罚；手动分析仍显示引擎最佳着；阻塞弹窗由界面保护优先暂停 |
| `variation_threshold` | `4` | 长将循环确认：同一局面出现次数（含首次，范围 4–10）。默认 4 表示首局面 + 3 个完整循环；只有最近循环中我方每一步都将军且对方没有反将才触发。没有不继续将军的候选时暂停自动点击，不随机落子 |
| `variation_max_score_loss` | `100` | 规则变招时相对原最佳允许的最大评分下降（centipawn，100 = 1.00 分，范围 0–500）。超过上限的候选不点击；没有合格候选时暂停自动点击并记录原因。设置为 0 表示只允许不差于原最佳的候选 |
| `emulator_control_mode` | `window` | 模拟器控制方式：`window`＝窗口截图 + `pyautogui`（默认、通用）；`mumu_ipc`＝MuMu 外部渲染器 IPC 增强（仅 MuMu，需在设置页检测通过并保存）。默认方式要求窗口可见且不被遮挡 |
| `mumu_install_path` | 空 | MuMu 安装根目录（包含 `shell` 或 `nx_device`）；留空时按运行中的 MuMu 进程、Windows 卸载注册表和常见目录自动探测 |
| `mumu_instance_index` | `0` | MuMu 多开实例编号（0-99）；只有多开时需要改，主实例通常为 0 |
| `think_time` | 2000 | 引擎思考时间（毫秒） |
| `ponder_enabled` | false | 仅模拟器自动下棋：己方点击后按引擎预测的对手着法后台思考（UCI `go ponder`）；仅当 FEN、走子方、think_time、MultiPV 和完整历史指纹全部匹配时复用，否则取消并用实际局面正常搜索。默认关闭，需评估 CPU 和实际命中率后再开启 |
| `ponder_max_seconds` | 10 | Ponder 最长时间（秒，范围 2–60）；超时自动取消和丢弃；实际启动下限不低于 think_time + 2 秒 |
| `analysis_interval` | 3 | 实时分析间隔（秒）；模拟器/屏幕/兼容模式使用，分场景 RTMP 改用 `stream_analysis_interval` |
| `stability_policy` | `legacy` | 稳定确认策略：`legacy` 所有实时源沿用旧连续帧规则；`scene` 按输入源分场景（模拟器 2 帧、RTMP 短窗逐格融合、屏幕保持 `stable_frame_count`） |
| `emulator_stable_frame_count` | 2 | `scene` 模式下模拟器连续确认帧数（1–30）；`legacy` 模式忽略此项 |
| `stream_analysis_interval` | 0.1 | `scene` 模式下 RTMP/眼镜分析采样节拍（秒，0.05–1.0） |
| `stream_consensus_window_sec` | 0.5 | RTMP 短窗融合的时间窗口（秒，0.1–2.0） |
| `stream_consensus_min_samples` | 5 | 窗口内至少需要的可用样本数（2–30） |
| `stream_consensus_min_cell_obs` | 2 | 每个格子至少需要的有效观测次数（1–30；`x` 不计） |
| `stream_consensus_max_occluded_cells` | 10 | 单帧遮挡格数超过该值时不入窗（0–90），但不删除已有历史样本 |
| `stream_consensus_confirmations` | 2 | 融合候选需要连续一致的次数（1–10） |
| `stream_consensus_min_support` | 0.9 | 逐格加权投票的平均支持度下限（0–1） |
| `frame_diff_threshold` | 3.0 | 画面变化阈值（灰度均方差），`0` 表示不跳过；`frame_diff_thresholds` 缺失该场景时作为回退 |
| `frame_diff_thresholds` | 见下 | 按输入源场景化的帧差阈值：`{"file": 3.0, "emulator": 5.0, "screen": 8.0, "stream": 12.0}`（模拟器静止画面阈值较低、实拍抖动/视频流阈值高；模拟器默认 5.0 来自实测渲染噪声上限 2.72） |
| `max_users` | 5 | 账号数量与在线人数上限（1-20） |
| `uci_options` | 物理核数 / 512 | 引擎启动时下发：`Threads` 默认取 CPU 物理核数，`Hash` 单位 MB |
| `repetition_rule` | `AsianRule` | 新版 Pikafish 的重复局面规则模式：`AsianRule`、`ChineseRule`、`SkyRule`、`ComputerRule`、`YitianRule`、`AllowChase`、`NoJudgement`。旧引擎会忽略该选项；不要把 `ChineseRule` 当成完整 CXA 2020 或 JJ |
| `onnx_providers` | CUDA→CPU | ONNX Runtime provider，不可用时自动回退 CPU |
| `stable_frame_count` | 3 | 连续稳定帧数：`legacy` 模式所有实时源使用；`scene` 模式下屏幕输入使用 |
| `min_confidence` | 0.5 | 平均置信度低于该值的帧直接拒识；含遮挡（`x`）的帧一律拒识 |
| `enable_tunnel` / `tunnel_type` / `tunnel_config` | 关闭 / ngrok | 内网穿透配置 |

规则依据、实现边界和未覆盖的棋例见 [docs/VARIATION_RULES.md](docs/VARIATION_RULES.md)；完整走子历史、Pikafish 2027.01.01 规则模式、Ponder 和真实输棋棋谱验证见 [docs/PIKAFISH_ADAPTER.md](docs/PIKAFISH_ADAPTER.md)。

完整示例见 [config/config.example.json](config/config.example.json)。配置文件由 Web 设置页读写，修改后重启或保存设置即生效。

> 设置页的输入源值按类型分别记忆：切换「信号源类型」时，流地址、模拟器名称/窗口标题、截图区域会自动填入各自最后保存的值；从未保存过的类型使用 `source_values` 默认值（模拟器 `MuMu`、流地址 `rtmp://127.0.0.1:1935/live/xiangqi`）。保存时写入完整 `source_values` 并同步当前 `source_value`；旧配置只有 `source_value` 而没有 `source_values` 时，加载后将其迁移到当前输入源，其他输入源保留默认值。

> 设置页的「画面变化阈值」按**当前输入源**读写 `frame_diff_thresholds[source_type]`：切换输入源会显示各自保存的值，保存时保留其他输入源。旧配置若只有 `frame_diff_threshold` 而没有 `frame_diff_thresholds`，加载时会将该单值迁移到当前 `source_type` 的场景阈值（其他场景保留默认值）；`frame_diff_threshold` 仅作为兼容回退项保留。

> ⚠️ **`player_side=auto` 的几何假设与限制**：auto 通过把红帅/黑将投影回原图，比较两者在原图中的**上下位置**
> 判断用户执子（假定屏幕下方是用户方——JJ 象棋等对局应用的默认视角）。
> **侧拍/斜拍镜头下该假设会失效**（棋盘的画面上下位置不再对应真实执子），auto 可能判错；
> 侧拍场景请在设置页显式指定「我方执子」为 `red` 或 `black`（`player_side`），不要依赖 `auto`。

> 帧差分比较的是**当前检测到的棋盘区域（动态 ROI）**：每次检测成功后用该帧检测到的棋盘四角
> （keypoints，原图坐标）外接矩形重新生成 ROI，棋盘在画面中移动时 ROI 随之更新，不使用固定/硬编码区域。
> 还没有 ROI 时先执行一次检测。ROI 外部的计时器、动画等变化不再触发分析。
> 实拍抖动画面请使用 `stream` 场景（默认阈值 12.0）或自行调整 `frame_diff_thresholds`；`frame_diff_threshold` 为旧配置兼容项。

**稳定确认与渐进输出（实时循环）**：默认 `stability_policy=legacy` 保持旧行为——检测后先做质量检查，
有棋子被遮挡（`x`）或平均置信度低于 `min_confidence` 的帧直接拒识；通过了质量检查的帧，还需 FEN 连续
`stable_frame_count` 帧一致才提交引擎，避免换局/动画中间帧抖动引发误判。

设置为 `stability_policy=scene` 后按输入源拆分：

- **模拟器 `emulator`**：连续 `emulator_stable_frame_count`（默认 2）个合法 FEN 一致即放行，仍按
  `analysis_interval` 采样；帧差判定无变化时冻结计数而不是重置。自动下棋点击前的局面复核保持不变。
- **RTMP/眼镜 `stream`**：按 `stream_analysis_interval`（默认 0.1 秒）连续采样，短窗融合期间不执行帧差跳过。
  最近 `stream_consensus_window_sec`（默认 0.5 秒）内的样本逐格按置信度加权投票；被遮挡格按缺失处理，
  单帧遮挡超过 `stream_consensus_max_occluded_cells`（默认 10）或找不到红帅无法定向的帧不入窗，但不会清空
  已有窗口。只有融合后的 FEN 合法、窗口内至少 `stream_consensus_min_samples`（默认 5）个样本、每格至少
  `stream_consensus_min_cell_obs`（默认 2）次有效观测、平均逐格支持度不低于
  `stream_consensus_min_support`（默认 0.9），并且融合候选连续确认
  `stream_consensus_confirmations`（默认 2）次后才提交引擎。引擎分析与最终结果使用融合后的棋盘，
  不会沿用可能仍含错误棋子的当前单帧。界面保护命中时仍会清空短窗历史。
- **屏幕 `screen`**：继续使用 `stable_frame_count` 连续确认。

`scene` 模式只影响实时循环与对应回放脚本，单图/批量上传不受影响；`auto_play` 仍只对模拟器生效。
如果以后在 RTMP 上启用自动点击，应使用比手动语音播报更严格的证据/确认参数，不能直接复用默认语音参数。
引擎搜索过程中会持续解析 UCI `info`（depth/score/pv），
通过 WebSocket 事件 `engine_progress` 在页面上实时显示当前深度、分数与临时最佳走法；
`bestmove` 返回后才作为最终结果推送并生效。上传/批量单图分析不受稳定帧闸门影响。
同一 FEN 成功分析后会记录 `last_analyzed_fen`：即使画面噪声反复触发帧差/检测并再次通过闸门，
也不会对同一 FEN 重复提交引擎或重复推送，计数 `fen_dedup_skipped`；开始/停止分析或更新配置会清空该缓存。
提交引擎前还会校验 FEN 合法性（双将俱全、将帅不照面、兵卒/士象位置、各兵种数量上限）：
非法 FEN 一律拒识、不提交引擎，计数 `gate_rejected_invalid`，日志注明具体原因。

### 命令行参数

```bash
python main.py [选项]

  -c, --config CONFIG       配置文件路径
  -e, --engine-path PATH    Pikafish 引擎路径
  -s, --source-type TYPE    file/stream/emulator/screen
  -v, --source-value VALUE  信号源值
  --enable-tunnel           启用内网穿透
  --tunnel-type TYPE        ngrok/frp
  --tunnel-token TOKEN      内网穿透令牌
  -p, --port PORT           Web 端口（默认 5000）
  --host HOST               Web 主机（默认 0.0.0.0）
  --no-browser              不自动打开浏览器
  --debug                   调试模式
```

## 🔧 常见问题

### 问题1: 引擎无法启动或没有执行权限

```bash
# Linux/macOS
chmod +x /path/to/pikafish
# Windows：右键属性 → 安全 → 完全控制
```

确认 `pikafish.nnue` 与可执行文件在同一目录。

### 问题2: 棋盘检测不准确

1. 确认已执行 `git submodule update --init --recursive`
2. 检查模型文件路径
3. 调整拍摄角度、距离与光照

### 问题3: Web 界面无法访问

检查服务是否启动、端口是否被占用、防火墙是否放行。

### 问题4: GPU 明明是好的，`get_providers()` 却只有 CPU

- 先按「GPU 加速」章节确认 `get_available_providers()` 包含 CUDA；
- 确认 `onnx_providers` 配置包含 `CUDAExecutionProvider`；
- Windows 下需要 `preload_dlls()`（程序已自动调用）；手动测试时可这样验证：
  ```bash
  python -c "import onnxruntime as ort; ort.preload_dlls(); s=ort.InferenceSession('onnx/pose/4_v6-0301.onnx', providers=['CUDAExecutionProvider','CPUExecutionProvider']); print(s.get_providers())"
  ```

### 问题5: 装完 GPU 版之后推理报 DLL/模块错误

多为 CPU 版与 GPU 版混装，按下面顺序重装：

```bash
pip uninstall -y onnxruntime onnxruntime-gpu
pip install -r requirements-onnxruntime-gpu.txt
```

## 📦 项目结构

```text
xiangqi_analyzer/
├── main.py                     # 主程序入口（CLI + Web 启动）
├── requirements.txt            # 运行时依赖（不含 ONNX Runtime）
├── requirements-dev.txt        # 开发依赖
├── requirements-heic.txt       # 可选：HEIC 支持（pillow-heif）
├── requirements-onnxruntime-cpu.txt / -gpu.txt
├── pytest.ini
├── test_system.py              # 系统完整性测试
├── start.bat / start.sh
├── docs/                       # 文档（以本目录为准）
├── assets/ui_templates/        # 结算/3D 结算/断线等界面状态模板与 README
├── src/
│   ├── config.py               # 配置加载/校验/保存
│   ├── chess_analyzer.py       # 检测器与引擎封装
│   ├── chess_validator.py      # 棋盘颜色校验
│   ├── board_view.py           # 显示朝向与坐标映射
│   ├── board_render.py         # 箭头坐标与绘制
│   ├── xiangqi_notation.py     # 中文记谱
│   ├── frame_diff.py           # 帧差分（跳过无变化画面）
│   ├── onnx_runtime.py         # ONNX provider 选择与注入
│   ├── stream_processor.py     # 流/屏幕/模拟器截图
│   ├── ui_state.py             # 结算/结果页、3D 结算、断线、阻塞弹窗识别
│   ├── variation.py            # 自动下棋局面历史、单方长将循环判定与规则变招候选过滤
│   ├── game_history.py         # 自动下棋完整双方走子历史、回放校验与引擎历史指纹
│   ├── xiangqi_rules.py        # 将/帅被将军判断（规则变招用）
│   ├── monitoring.py           # 监控脚本与回放共用的计数/比率汇总
│   └── tunnel_service.py       # 内网穿透
├── scripts/monitor/            # 实时监控脚本（采样 /api/diagnostics）
├── scripts/rtmp/               # RTMP 分段录制、回放检测、失败帧与识别率报告
├── web/
│   ├── app.py                  # Flask 应用与接口
│   └── templates/              # 页面模板
├── onnx/                       # 检测模型
├── Chinese_Chess_Recognition/  # 检测器代码（Git 子模块）
├── Pikafish/                   # 引擎源码（Git 子模块，可放 release 二进制）
├── config/                     # 配置（含示例）
├── tests/                      # pytest 用例与调试脚本
└── logs/                       # 运行日志
```

## 🎯 应用场景

1. **在线对局辅助**：模拟器/屏幕截图模式，实时查看推荐走法
2. **棋谱批量分析**：一次上传多张棋谱图片，整理 FEN 与推荐
3. **教学演示**：RTMP 流 + Web 界面，实时讲解
4. **远程分析**：内网穿透，随时随地访问

## 🧪 测试与调试

```bash
# 系统完整性测试（模块导入/目录/路由）
python test_system.py

# pytest 用例（配置/用户/序列化/记谱/箭头/队形/接口等，368 个）
python -m pytest

# Pikafish 引擎测试
python tests/test_pikafish.py /path/to/pikafish

# 通用调试工具
python tests/test_debug.py
python tests/test_debug.py --interactive
```

完整测试策略、测试方案、测试点、分类与逐项用例用途见 [docs/TESTING.md](docs/TESTING.md)。

日志：`logs/xiangqi_analyzer.log`。

## 📊 性能指标

### 延迟（本机实测）

| 项目 | 实测 |
|---|---|
| 单图检测（CPU） | 0.216 s |
| 单图检测（GPU / RTX 5060 Ti） | 0.028 s |
| GPU 首次推理 | 11.9 s（含 CUDA kernel 编译） |
| 引擎分析 | 由 `think_time` 控制（默认 2 s） |
| 完整单图分析 | 检测耗时 + 引擎思考时间 |
| Web 页面加载 | 未单独复测（本地 Flask 开发服务器） |

### 准确率

- 棋盘检测 >95%、棋子识别 >98%、走法推荐专业级：**历史宣称，未在本环境复测**。

> 日志脱敏：写入日志（控制台/文件）前会对 `auth_token`、`authtoken`、`token`、`secret`、`password`、
> `api_key` 等敏感键的值打码（如 `ab****89`），配置更新日志里的 `tunnel_config.auth_token` 同样不会以明文出现。
> 过滤器安装在日志 handler 上（`src/log_redaction.py`），子 logger 的日志同样生效。

## 🩺 服务诊断

登录后访问 `/diagnostics`（导航栏「诊断」）查看进程内指标：

- **分段计时均值**：capture / ui_guard / diff / detect / recognize / engine / render / auto_verify / auto_play / total，以及 preview_capture / preview_render / warmup（次数、均值、P95、最小、最大、最近）；`ui_guard` 是界面状态识别耗时，`auto_verify` 是自动下棋在引擎返回后、点击前复核当前画面的耗时；
- **当前 ONNX provider**：实际生效的 provider、配置值、可用列表与 onnxruntime 版本、两个模型会话的 provider；
- **帧差分命中率**：`frame_diff_changed / frame_diff_checked`（触发分析的比例）与跳过率；
- **稳定确认**：当前策略（`legacy`/`scene`）、确认模式（连续帧/短窗融合）、实际分析间隔和当前窗口状态（样本数、覆盖时长、逐格支持度、候选连续次数）；连续模式下显示连续帧数，短窗模式下显示 `stream_consensus_*`（样本计入、方向不明/遮挡超限跳过、合法候选、支持度拒绝、确认输出）。同时保留稳定通过率 `gate_passed / gate_checked`、去重跳过、实际提交引擎 `engine_submitted`、等待稳定与三类拒识等计数；短窗模式下三类拒识不再适用；
- **界面保护与规则变招**：界面保护当前状态/命中来源/累计拦截帧数；规则变招（仅单方长将）开关、同一局面出现次数阈值、评分差上限、局面记录/重复局面、最近判定原因、触发/替代着/实际点击/无替代暂停/悔棋清空历史次数；
- **完整对局历史与 Ponder**：`history` 包含基准 FEN、双方 UCI 走法、历史步数、重置/不连续次数和最近原因；引擎结果带 `history.used/plies/fallback`；/api/diagnostics 还提供 Ponder 开关、最大时长和当前是否活动。计数器新增 `game_history_used`、`game_history_move_appended`、`game_history_reset`、`ponder_started`、`ponder_hits`；
- **RTMP/眼镜界面保护**：`stream` 输入只使用固定/扩展界面模板，不启用通用居中矩形遮罩，避免把眼镜视角里的实物棋盘误判成阻塞弹窗；模拟器/屏幕输入仍保留通用遮罩兜底；
- 启动预热状态（进行中/成功/失败原因）与当前去抖阈值配置。

数据保存在进程内存，重启清零；页面每 5 秒自动刷新。`/api/diagnostics` 返回同样的 JSON（需登录）。

### 监控脚本

长时间运行或真机排查时，可采样诊断接口输出终端汇总、JSON 与 CSV（检测成功率、拒识分类、闸门、自动下棋、界面保护、变招、RTMP 和阶段耗时）：

```bash
python scripts/monitor/monitor.py --duration 60 --interval 2 \
  --json logs/monitor.json --csv logs/monitor.csv
```

密码推荐通过环境变量 `XIANGQI_PASSWORD` 提供；`--duration 0` 可按 Ctrl+C 手动结束并仍生成汇总，`--once` 只取一次当前累计值。指标定义、输出结构与离线回放的口径一致性见 [docs/MONITORING.md](docs/MONITORING.md)。

### 眼镜 RTMP 录制、回放与失败帧

眼镜 RTMP 不稳定时，用分段重试录制并用真实检测模型回放，保存失败原帧、逐帧索引和识别率报告（issue #2 T04）：

```bash
python scripts/rtmp/record_rtmp.py --url rtmp://127.0.0.1:1935/live/xiangqi \
  --out replay_sets/rtmp_20270102_1230 --duration 120 --attempts 8

python scripts/rtmp/run_rtmp_replay.py \
  --recording replay_sets/rtmp_20270102_1230/recording.json \
  --config config/config.json \
  --output replay_sets/rtmp_20270102_1230/analysis --every 1.0
```

录制器用 ffprobe 实际时长校验，能把断流/重连与视觉识别失败分开；回放输出 `report.md`、`summary.json`、`frames.jsonl`、`failure_index.csv` 和 `failures/` 原帧。真实相机画面与回放数据不入 git；录制/回放、失败分类与报告字段见 [docs/RTMP_REPLAY.md](docs/RTMP_REPLAY.md)。

## ✅ 已验证环境

| 项目 | 版本/说明 |
|---|---|
| 操作系统 | Windows（本机验证） |
| Python | 3.11.9 |
| ONNX Runtime（CPU） | 1.31.1 |
| ONNX Runtime（GPU） | 1.32.0 + CUDA 13 pip 运行库（nvidia-cuda-runtime 13.5.37 等） |
| 显卡 / 驱动 | RTX 5060 Ti 8GB / 617.42 |
| OpenCV / NumPy | 5.0.0 / 2.4.6（CPU 环境）；5.1.0 / 2.4.6（GPU 环境） |
| Pikafish | 2026-09-06 官方 release（含 pikafish.nnue） |
| Chinese_Chess_Recognition | 提交 4bcaf91 |

## 🤝 贡献指南

1. Fork 项目并创建特性分支
2. 提交前运行 `python -m pytest` 与 `python test_system.py`
3. 第三方代码（`Chinese_Chess_Recognition/`、`Pikafish/`）不要直接修改，请到上游仓库提交 PR

## 📄 许可证

本项目采用 MIT 许可证；第三方代码的许可证请参考各自仓库。
