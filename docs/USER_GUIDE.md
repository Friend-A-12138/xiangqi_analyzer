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
| `emulator_control_mode` | `window` | 模拟器控制方式：`window`＝窗口截图 + 系统鼠标（默认、通用，需要窗口可见且不被遮挡）；`mumu_ipc`＝MuMu 外部渲染器 IPC 增强（仅 MuMu，需先检测通过） |
| `mumu_install_path` | 空 | MuMu 安装根目录（包含 `shell` 或 `nx_device`）；留空时自动从运行中的进程、卸载注册表和常见目录探测 |
| `mumu_instance_index` | `0` | MuMu 多开实例编号（0-99），主实例通常为 0 |
| `think_time` | 2000 | 引擎思考时间（毫秒） |
| `analysis_interval` | 3 | 实时分析间隔（秒） |
| `frame_diff_threshold` | 3.0 | 画面变化阈值（灰度均方差），0 不跳过；场景化阈值缺失时回退 |
| `frame_diff_thresholds` | `{"file":3.0,"emulator":5.0,"screen":8.0,"stream":12.0}` | 按输入源场景的帧差阈值：模拟器静止画面默认 5.0（实测渲染噪声上限 2.72），实拍/视频流抖动阈值更高。比较范围为最近检测得到的动态棋盘 ROI |
| `max_users` | 5 | 账号数量与在线人数上限（1-20） |
| `uci_options` | `Threads=物理核数, Hash=512` | 引擎启动时下发；`Hash` 单位 MB |
| `onnx_providers` | `["CUDAExecutionProvider","CPUExecutionProvider"]` | 检测模型 provider，不可用时自动回退 CPU |
| `stable_frame_count` | 3 | 稳定帧闸门：FEN 连续 N 帧一致才提交引擎（仅实时循环） |
| `min_confidence` | 0.5 | 平均置信度低于该值的帧拒识；含遮挡 `x` 的帧一律拒识 |
| `enable_tunnel` | false | 是否启用内网穿透 |
| `tunnel_type` | ngrok | `ngrok` / `frp` |
| `tunnel_config` | `{}` | ngrok：`auth_token`、`region`；frp：`server_addr`、`server_port`、`token`、`subdomain` |

> 设置页的输入源值按类型分别记忆：切换「信号源类型」时，流地址、模拟器名称/窗口标题、截图区域会自动填入各自最后保存的值；从未保存过的类型使用默认值（模拟器 `MuMu`、流地址 `rtmp://127.0.0.1:1935/live/xiangqi`）。保存时写入完整 `source_values` 并同步当前 `source_value`；旧配置只有 `source_value` 时，加载后迁移到当前输入源，其他输入源保留默认值。

> 设置页的「画面变化阈值」按**当前输入源**读写 `frame_diff_thresholds[source_type]`：切换输入源会显示各自保存的值，保存时保留其他输入源。旧配置若只有 `frame_diff_threshold` 而没有 `frame_diff_thresholds`，加载时会将该单值迁移到当前 `source_type` 的场景阈值（其他场景保留默认值）。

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

> 模拟器自动下棋：在设置页「模拟器」配置中勾选「分析完成后自动点击走法（自动下棋）」。开启后引擎每给出一步推荐，会按检测到的棋盘位置先点击起点、再点击目标点；仅模拟器输入生效。默认窗口鼠标方式下，模拟器窗口必须可见且不被其他窗口遮挡。请从轮到我方走子时开始分析；己方走子生效后（检测到点击后的新局面）会在提交引擎前识别并跳过确认性重搜，等待对手走子，再分析并点击下一手。等待对手期间只接受己方确认局面、上一已分析局面或对手恰好走一步后的新局面，动画中间帧不会触发引擎。引擎搜索完成后、实际点击前还会重新抓帧识别并确认棋盘、执子、遮挡和置信度；若期间局面已变化，本次推荐会丢弃且不点击，下一轮按新棋盘重新搜索。检测到标准开局初始局面时会重置上一盘的等待状态：我方执红直接开始分析，我方执黑先等待红方第一步。注意：如果服务或分析是在上一盘的结算页启动的，结算页残局仍可能被当作可下局面自动点击一次；建议在新局中或轮到我方走子时开始分析。窗口鼠标方式点击期间会临时关闭 `pyautogui` 的默认暂停以降低额外耗时，点击间隔不变。使用 `auto` 执子时请确保 auto 判断准确；初次使用建议先观察一两步确认点击落点。

> **MuMu IPC 增强（可选）**：默认仍使用「窗口截图 + 系统鼠标」，通用性最好。Windows 上符合条件时，可在「模拟器控制方式」切换为「MuMu IPC 增强」，然后停止分析并点击「检测 MuMu IPC」。要求：64 位 Windows；正在运行的 MuMu 安装目录包含 `shell/sdk/external_renderer_ipc.dll`（路径留空会自动探测）；多开时填写正确实例编号。检测只读取画面并检查接口，不会点击游戏；检测通过后才允许保存并启用，成功时会显示截图采集相对窗口方式的实测耗时对比。
>
> MuMu IPC 模式直接读取模拟器画面并向模拟器注入触摸，不占用宿主鼠标，坐标就是模拟器画面坐标，因此不再依赖窗口位置；稳定帧检测、引擎搜索和识别流程仍然保留。页面上显示的百分比**仅代表截图采集阶段**，不等于单步或整局提速，实际耗时还受引擎思考时间、稳定帧等待等影响。若在开始分析或运行过程中连接失败，会暂停并提示，不会静默改用鼠标点击；随时可以切回默认窗口方式。

图片上传会按 EXIF Orientation 自动校正方向；HEIC（iPhone 照片）需安装可选依赖
`pip install -r requirements-heic.txt`（pillow-heif），未安装时会提示转为 JPEG。

## 🌐 Web 界面使用

- **首页**：开始/停止分析、实时预览、棋盘分析、推荐走法、单图上传、批量分析
- **设置页**：引擎与模型路径、信号源、模拟器控制方式与 MuMu IPC 检测、我方执子、思考时间、分析间隔、画面变化阈值、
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

## 🧪 测试与日志

```bash
python test_system.py          # 系统完整性
python -m pytest               # 302 个单元/接口用例
python tests/test_pikafish.py <引擎路径>
python tests/test_debug.py --interactive
```

日志位于 `logs/xiangqi_analyzer.log`，实时分析跳过的记录形如
`画面无变化，跳过（差异 0.00 < 阈值 3）`。
