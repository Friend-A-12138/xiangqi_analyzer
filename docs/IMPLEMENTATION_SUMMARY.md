# 实现总结

## ✅ 已实现功能

### 1. 检测与推理

| 功能 | 文件 | 说明 |
|---|---|---|
| 棋盘检测/棋子分类 | `src/chess_analyzer.py` + CCR 子模块 | BGR→RGB、透视校正、10×9 分类 |
| GPU 加速与回退 | `src/onnx_runtime.py` | provider 可配、`preload_dlls()`、会话注入、失败回退 CPU |
| FEN 生成 | `src/chess_analyzer.py` | 统一成红方在下；遮挡 `x` 按空位并在结果中计数 |
| 颜色校验 | `src/chess_validator.py` | 启发式，默认关闭硬翻转（实测误判较多） |

### 2. 展示与记谱

| 功能 | 文件 | 说明 |
|---|---|---|
| 显示朝向 | `src/board_view.py` | 执红红在下 / 执黑黑在下，坐标与 FEN 自洽 |
| 中文记谱 | `src/xiangqi_notation.py` | 红方中文数字、黑方阿拉伯；同列 2/3/4/5 子规则 |
| 走法箭头 | `src/board_render.py` | 头长 0.5 格、线宽 0.08 格；单应性投影回原图 |
| 前端渲染 | `web/templates/*` | 棋盘网格 + 行列坐标 + SVG 箭头；推荐区显示中文记谱 |

### 3. 引擎与实时

| 功能 | 文件 | 说明 |
|---|---|---|
| UCI 封装 | `src/chess_analyzer.py` | 启动下发 `Threads/Hash/Repetition Rule`、崩溃自动重启；支持 `go ponder/ponderhit/stop` |
| 完整对局历史 | `src/game_history.py`、`src/chess_analyzer.py`、`web/app.py` | 自动下棋记录基准 FEN + 双方完整 UCI 走法；搜索前回放校验棋盘和轮次，发送 `position fen ... moves ...`；悔棋/漏帧/不一致时退化为当前 FEN |
| Ponder（默认关闭） | `src/chess_analyzer.py`、`web/app.py` | 等待对手时按 `bestmove ... ponder` 的预测着法后台搜索；只有 FEN、轮次、think_time、MultiPV 与历史指纹全匹配才 `ponderhit` 复用，否则停止并用实际局面搜索；超时/停止/新局取消 |
| 走子方 | 配置 `player_side` | 传给引擎（red→红方走子、black→黑方走子）；`auto` 按原图红帅/黑将的上下位置推断用户方，连续 3 帧一致才切换 |
| 帧差分 | `src/frame_diff.py` | 160×120 灰度签名 + MSE 阈值，跳过无变化画面 |
| 实时推送 | `web/app.py` | SocketIO 推送结果，预览帧服务端叠加箭头 |
| 自动下棋与规则变招 | `src/auto_player.py`、`src/variation.py`、`src/xiangqi_rules.py`、`src/ui_state.py`、`web/app.py` | MuMu IPC/窗口点击、点击前复核、等待对手单步校验；完整历史交给引擎按规则模式判断长将/长捉；应用层仍保留单方长将三轮循环的 MultiPV 兜底，并限制候选相对原最佳的评分下降（默认 100cp）；无合格候选时只暂停自动点击；结算/3D 结算/断线/阻塞弹窗安全暂停 |

### 4. Web 与运维

| 功能 | 说明 |
|---|---|
| 用户管理 | PBKDF2 哈希、`config/users.json` 持久化、数量上限、在线统计 |
| 批量分析 | 一次最多 10 张，单张失败不中断 |
| 内网穿透 | ngrok/frp，Web 端配置与启停，状态展示 |
| 配置中心 | `config/config.json` 读写、校验、命令行覆盖 |
| 监控脚本 | `scripts/monitor/monitor.py` 采样 `/api/diagnostics`，输出检测成功率等指标、JSON/CSV；`src/monitoring.py` 与离线回放共用口径 |

## ⚙️ 配置项一览

| 键 | 默认值 | 备注 |
|---|---|---|
| `player_side` | `red` | red/black/auto |
| `think_time` | 2000 | 500-10000 |
| `analysis_interval` | 3 | 1-60 |
| `frame_diff_threshold` | 3.0 | 0 表示不跳过 |
| `max_users` | 5 | 1-20 |
| `uci_options` | Threads=物理核数，Hash=512 | 启动时下发 |
| `onnx_providers` | CUDA→CPU | 不可用自动回退 |
| `source_type/source_value` | file/空 | 见使用指南 |
| `emulator_control_mode` | `window` | `window` 为通用窗口方式；`mumu_ipc` 为 MuMu IPC 增强（需检测通过） |
| `mumu_install_path/mumu_instance_index` | 空/0 | MuMu 安装根目录（留空自动探测）与多开实例编号 |
| `variation_enabled` / `variation_threshold` | false / 4 | 规则变招开关（仅单方长将，自动下棋）与同一局面出现次数（含首次，4–10） |
| `variation_max_score_loss` | 100 | 变招候选相对原最佳的最大评分下降（centipawn，0–500）；超限暂停自动点击 |
| `ponder_enabled` / `ponder_max_seconds` | false / 10 | 自动下棋等待对手时的后台思考开关与最长时间（2–60） |
| `repetition_rule` | `AsianRule` | 新版 Pikafish 的重复/长将长捉规则模式；旧引擎忽略；不等同完整 CXA 2020 或 JJ |
| `enable_tunnel/tunnel_*` | 关闭/ngrok | 可选 |

## 🧪 验证结果

| 项目 | 结果 |
|---|---|
| `python -m pytest` | **368 passed** |
| `python test_system.py` | **8/8** |
| GPU provider 实测 | 会话 provider 为 `['CUDAExecutionProvider','CPUExecutionProvider']` |
| GPU 加速 | CPU 0.216s → GPU 0.028s（约 7.8×），首次推理 11.9s |
| 帧差分 | 静态帧跳过、变化帧分析（循环级验证） |
| 中文记谱 | 红/黑、进退平、同列 2/3/4/5 子均有用例 |

## ⚠️ 已知限制

- 遮挡（`x`）按空位处理，会改变局面，`occluded_count` 仅作提示；
- 不合法局面（如“将帅可被吃”）会被 Pikafish 2026 拒绝，分析返回失败；
- 颜色启发式（`enable_red_flip`）默认关闭；
- GPU 首次推理约 12 秒，实时模式第一帧会慢；
- 同列超过 5 个同种棋子属于规则外，记谱返回原因而非猜测；
- 会话保存在内存，重启后需重新登录（账号本身持久化）；
- 角色权限未分级，所有登录用户权限相同。
- 完整走子历史目前只接入模拟器自动下棋；上传来图、手动/屏幕/RTMP 路径仍按当前 FEN 单次搜索。
- Ponder 默认关闭，实际对局的命中率/CPU/步进收益还需部署后 A/B；只有带完整历史且请求指纹完全匹配时才会复用预测结果。
- `Repetition Rule` 需要 Pikafish 20270101 等新版；旧引擎会忽略该选项。`ChineseRule` 不是完整 CXA 2020，也不等同于 JJ；应用层没有实现完整棋例裁判。
- 界面识别使用内置截图模板；模拟器/屏幕等 UI 输入另有通用居中面板检测兜底，RTMP/眼镜 `stream` 输入只用模板（避免把实物棋盘误判成弹窗）。未覆盖的外观/按钮需补充 `assets/ui_templates/blocking_*.png`。T04 的真实 RTMP 录制、回放与失败帧排查已完成，后续识别率事项见 issue #4。
