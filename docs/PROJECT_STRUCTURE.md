# 项目结构说明

## 📂 目录结构

```text
xiangqi_analyzer/
├── main.py                       # 主程序入口：解析参数、启动 Web 与内网穿透
├── test_system.py                # 系统完整性测试（导入/目录/路由）
├── pytest.ini                    # pytest 配置（排除脚本式调试工具）
├── requirements.txt              # 运行时依赖（不含 ONNX Runtime）
├── requirements-dev.txt          # 开发依赖（pytest/black/flake8）
├── requirements-onnxruntime-cpu.txt
├── requirements-onnxruntime-gpu.txt
├── start.bat / start.sh          # 一键启动脚本
│
├── src/                          # 项目源码
│   ├── config.py                 # 配置默认值、加载、校验、保存、命令行合并
│   ├── chess_analyzer.py         # 检测器与 Pikafish 引擎封装、分析流程
│   ├── chess_validator.py        # 棋盘颜色校验（启发式，默认关闭硬翻转）
│   ├── board_view.py             # 显示朝向与 UCI 坐标映射
│   ├── board_render.py           # 箭头坐标计算与绘制（含单应性投影）
│   ├── xiangqi_notation.py       # 中文记谱
│   ├── frame_diff.py             # 帧差分签名与阈值判断
│   ├── side_inference.py         # auto 执子推断（原图几何）+ 3 帧迟滞稳定器
│   ├── onnx_runtime.py           # ONNX provider 选择、DLL 预加载、会话注入
│   ├── stream_processor.py       # RTMP/屏幕/模拟器截图
│   ├── mumu_ipc.py               # 可选 MuMu IPC 增强控制（外部渲染器截图/触控、前置检测）
│   ├── ui_state.py               # 结算/3D 结算/断线/阻塞弹窗识别
│   ├── variation.py              # 自动下棋局面历史、单方长将循环判定与规则变招候选过滤
│   ├── game_history.py           # 完整双方走子历史、基准 FEN + moves 回放校验
│   ├── xiangqi_rules.py          # 将/帅被将军判断（规则变招用）
│   ├── monitoring.py             # 监控/回放共用计数与成功率汇总
│   └── tunnel_service.py         # ngrok/frp 内网穿透
│
├── web/
│   ├── app.py                    # Flask 应用、REST API、SocketIO、用户管理
│   └── templates/                # base/login/index/settings
│
├── onnx/                         # 检测模型
├── assets/ui_templates/          # 界面状态识别模板与扩展说明
│   ├── pose/4_v6-0301.onnx
│   └── layout_recognition/nano_v3-0319.onnx
│
├── Chinese_Chess_Recognition/    # 检测器代码（Git 子模块，勿直接修改）
├── Pikafish/                     # 引擎源码（Git 子模块；可放官方 release 二进制）
├── config/                       # config.json / config.example.json / users.json
├── tests/                        # pytest 用例 + 调试脚本
├── scripts/monitor/              # /api/diagnostics 采样与报告脚本
├── scripts/rtmp/                 # RTMP 分段录制、回放检测、失败帧与识别率报告
└── logs/                         # 运行日志
```

## 🧩 模块职责

| 模块 | 职责 |
|---|---|
| `src/config.py` | 默认配置、`normalize_config` 校验、读写 `config/config.json`、CLI 合并 |
| `src/chess_analyzer.py` | `PikafishEngine`（UCI 交互、Threads/Hash/规则模式、完整历史 `position ... moves`、`go ponder/ponderhit/stop`、崩溃重启）、`ChessboardDetector`（子模块包装、provider 注入、朝向统一）、`XiangqiAnalyzer`（分析主流程） |
| `src/game_history.py` | 记录基准 FEN + 双方 UCI 走法；每步回放验证棋盘/轮次，不一致时重置；为引擎提供经校验的历史指纹 |
| `src/board_view.py` | FEN 顺序 ↔ 显示顺序（执黑旋转 180°），输出 `view/squares_view/orientation` |
| `src/board_render.py` | 棋盘行列 → 像素坐标、单应性投影回原图、按格子比例绘制箭头 |
| `src/xiangqi_notation.py` | 坐标走法 → 中文记谱（红中/黑阿、进退平、同列多子） |
| `src/frame_diff.py` | 160×120 灰度签名 + 均方差，判断画面是否变化 |
| `src/side_inference.py` | auto：把红帅/黑将投影回原图比较上下位置推断用户方；连续 3 帧一致才切换 |
| `src/onnx_runtime.py` | 选择可用 provider、`preload_dlls()`、包装 `InferenceSession` 注入 providers |
| `src/mumu_ipc.py` | 可选的 MuMu 外部渲染器 IPC 控制：进程/注册表目录探测、DLL 加载、RGBA 截图、单指触控、前置条件检测与采集基准 |
| `web/app.py` | 路由、上传/批量、实时循环、用户管理、隧道控制、结果序列化 |

## 🔄 数据流

```text
图片/视频帧
  → ChessboardDetector.detect（透视变换 + 棋子分类，ONNX provider 由 onnx_runtime 决定）
  → 统一成 FEN 顺序 → _board_to_fen
  → XiangqiAnalyzer（中文记谱、箭头坐标）
  → PikafishEngine（UCI 搜索，Threads/Hash/规则模式已设置；自动下棋可携带完整历史）
  → analyze_image 结果：
      fen / board / view / squares_view / orientation /
      best_move / best_move_cn / arrow / detect_time / confidence
  → web/app.py serialize_result → JSON / WebSocket
```

实时分析链路额外有三处优化：

1. 帧差分：`frame_diff_threshold` 以下跳过检测与引擎；
2. 服务端在预览帧上叠加箭头，前端棋盘用 SVG 叠加（坐标取自 `squares_view`）。
3. 自动下棋在等待对手时可后台 Ponder（默认关闭）；只有 FEN/轮次/think_time/MultiPV/历史完全匹配才复用，否则取消。

## 🧱 第三方代码规则

- `Chinese_Chess_Recognition/`、`Pikafish/` 均为 Git 子模块，**不要直接修改**；
- 项目通过 `src/onnx_runtime.py`、`sys.path` 注入等方式在主仓侧适配子模块；
- 引擎二进制与 `pikafish.nnue` 不入库；
- 子模块更新后先跑 `python -m pytest` 与 `python test_system.py`。

## 🧪 测试结构

- `tests/`：pytest 套件（当前收集 368 个用例），按配置持久化、图像/检测、朝向执子、记谱语音、引擎、实时链路、诊断回放、Web/端到端、模拟器自动下棋、MuMu IPC 增强控制、Pikafish 适配与真实棋谱 11 类组织；另有 `conftest.py` 提供路径与临时配置 fixture。
- `test_system.py`：独立系统冒烟（模块、目录/文件、类与路由、依赖版本，共 8 项）。
- `tests/test_debug.py`、`tests/test_pikafish.py`：脚本式调试/真实引擎检查，默认被 `pytest.ini` 排除，需手动运行。
- 完整测试策略、测试方案、测试点、11 类用例逐项用途与 issue 回归映射见 [TESTING.md](TESTING.md)。
