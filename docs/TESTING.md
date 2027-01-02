# 测试策略、测试方案与用例清单

> 适用仓库：`xiangqi_analyzer`（`feature_round5`）
> 文档基线：2027-01-02，pytest 收集 **368** 个用例，系统冒烟脚本 **8/8** 通过。
> 维护约定：新增、删除或重命名 `tests/` 下的用例时，同步更新本文第 5 节、分类计数与 README 中的用例数。

## 1. 测试目标与质量门槛

本项目的测试首先服务于**识别/分析链路正确性**与**桌面实时运行的稳定性**，重点覆盖以下风险：

- 棋盘检测、FEN 生成和中文记谱错误导致推荐/语音不可用；
- 实时分析的并发、超时、停止/重启、配置热更新与输入源切换导致旧结果污染；
- 设置页保存、配置持久化和密码/token 日志泄露；
- 模拟器自动下棋误点、对手回合重复点击或窗口移动后坐标失配；
- 浏览器页面、手机语音页和回放基准的功能回归。

提交质量门槛：

1. 每个缺陷修复或功能变更都带对应回归用例；
2. 提交前运行 `python -m pytest` 与 `python test_system.py`，两者均需返回 0；
3. 默认测试不依赖真实 Pikafish 引擎、真实摄像头/视频流、真实手机或外网；可选真实模型测试在缺少资产时跳过而不是失败。

## 2. 测试策略

### 2.1 分层策略

| 层级 | 工具 | 覆盖内容 | 执行时机 |
|---|---|---|---|
| 单元测试 | pytest | 记谱、FEN、几何/箭头、配置、日志脱敏、指标、状态机等纯逻辑 | 每次提交 |
| 隔离集成测试 | pytest + 替身对象 | Flask 接口、实时循环、引擎 UCI 假进程、配置/用户流程、回放 runner | 每次提交 |
| 并发/超时测试 | pytest + `threading.Event`/队列 | 引擎请求串行、停止/重启、写入失败、迟到响应、停止时在途搜索 | 每次提交 |
| 模拟器自动下棋测试 | pytest + 假窗口/注入 clicker | 走法后局面推导、帧坐标加窗口原点、点击顺序与失败安全、对手回合抑制、提交前拦截确认性重搜、点击期间暂停恢复 | 每次提交 |
| 可选真实模型端到端 | pytest + 真实 ONNX 检测器/桩引擎 | 上传旋转图时 auto 执子、朝向与中文记谱 | 模型子模块资产存在时 |
| 系统冒烟 | `test_system.py`（脚本式） | 模块导入、目录/文件、类与路由、依赖版本 | 每次提交前及部署前 |
| 手工专项 | `tests/test_debug.py`、`tests/test_pikafish.py` | 交互式调试与真实 Pikafish 引擎检查 | 需要时手动运行，默认排除 |


### 2.2 隔离与确定性原则

- **临时目录隔离**：配置、用户文件、JSON 输出、测试视频与图片写入 pytest 的 `tmp_path`，不污染仓库和用户的 `config/config.json`。
- **外部依赖替身**：模型检测器、引擎进程、SocketIO、视频流/模拟器截图、回放输入、浏览器 Wake Lock 均用测试替身；默认套件可离线执行。
- **受控并发**：用 `threading.Event`、阻塞队列和短超时构造确定的先后来验证竞态，而不是靠随机 sleep 猜测时序。
- **时间与超时**：引擎等待用 `time.monotonic()` 计算剩余时间，并向队列 `get(timeout=...)` 传实际剩余值。
- **回归驱动**：issue #1 的 R01–R19 每项都有独立回归文件/用例，修复提交与测试在同一提交内。
- **可跳过而非失败**：HEIC 可选依赖、Node Wake Lock 行为测试、真实模型 E2E 与部分视频写入能力按环境可用性跳过，并在文档中注明。


### 2.3 测试替身与测试数据

| 替身/数据 | 用途 | 典型位置 |
|---|---|---|
| `_FakeProcess` / 阻塞 stdout/stdin | 模拟 UCI 握手、search、quit、迟到响应和真实管道阻塞 | `test_engine*.py`、`test_progressive_gate.py` |
| 假分析器 | 精确控制 `prepare_analysis`/`finish_analysis` 的返回、阻塞点和引擎调用 | `test_fen_dedup.py`、`test_stop_inflight.py`、`test_replay_realtime_mode.py` 等 |
| 假采集/帧序列 | 控制帧差、ROI 移动、稳定帧闸门与采集失败 | `test_roi_frame_diff.py`、`test_gate_detection_failure.py`、`test_source_switch.py` |
| 假检测器/假 ONNX 运行时 | 验证模拟检测器拒绝、provider 选择/注入/回退与预热 | `test_mock_detector.py`、`test_onnx_runtime.py`、`test_warmup.py` |
| Node + 假 Wake Lock | 直接执行真实 `/voice` 脚本，检查锁申请/释放时序 | `test_voice_wake_lock.py` |
| 注入 clicker/sleeper 的自动下棋器 | 验证点击坐标、点击顺序和间隔，不移动真实鼠标 | `test_auto_play.py` |
| 临时图片/视频/set 目录 | 上传、EXIF/HEIC、回放 runner 的输入输出 | `tmp_path`、`test_image_io.py`、`test_replay_scripts.py` |


## 3. 测试方案与执行

### 3.1 环境准备

- Python 3.11（当前本机验证版本），运行时依赖见 `requirements.txt`；开发/测试依赖见 `requirements-dev.txt`（pytest、black、flake8）。
- 默认 pytest 套件不需要真实 Pikafish 可执行文件；引擎相关测试使用假进程。
- 可选：安装 `pillow-heif`（HEIC 用例）、Node.js（Wake Lock 行为用例）、完整 ONNX 模型与 `Chinese_Chess_Recognition` 示例图（真实检测器 E2E）。

### 3.2 命令

```bash
# 全量 pytest（pytest.ini 已默认 -q，并排除脚本式测试）
python -m pytest

# 单个测试文件 / 单个用例
python -m pytest tests/test_replay_realtime_mode.py
python -m pytest tests/test_voice_wake_lock.py::test_voice_wake_lock_releases_on_stop_and_late_acquisition

# 系统冒烟（独立脚本，不属于 pytest 收集）
python test_system.py

# 手工专项（默认不进入 pytest）
python tests/test_pikafish.py <Pikafish可执行文件>
python tests/test_debug.py --interactive
```

### 3.3 pytest 配置与排除项

- `pytest.ini`：`testpaths = tests`，`python_files = test_*.py`，默认 `addopts` 带 `-q` 并忽略 `tests/test_debug.py`、`tests/test_pikafish.py`。
- `tests/test_debug.py` 与 `tests/test_pikafish.py` 是脚本式/依赖真实引擎的工具，不作为 pytest 套件执行；二者分别用上面的命令手动运行。
- `tests/conftest.py` 将仓库根目录加入 `sys.path`，并提供临时配置路径 fixture。
- 目前未在依赖中配置 pytest-cov；下文第 9 节把覆盖率工具列为后续补强项。

### 3.4 当前验证基线

- `python -m pytest`：**368 passed**（本机环境；可选依赖不可用时对应项为 skipped，不计失败）。
- `python test_system.py`：**8/8 passed**。
- 分类计数（见第 5 节）：A 配置、用户与设置持久化 36；B 图像解码、检测器与模型运行时 31；C 棋盘朝向、执子推断与棋盘视图 36；D 记谱、棋盘渲染与语音播报 49；E 引擎 UCI、渐进输出与并发/超时 20；F 实时分析链路、去重与运行状态 62；G 诊断、指标、日志与离线回放 42；H Web 接口、页面与可选真实模型端到端 18；I 模拟器自动下棋 40；J MuMu IPC 增强控制 18；K Pikafish 适配与真实棋谱 16。

## 4. 测试点矩阵

| 功能域 | 关键测试点 | 主要测试文件 |
|---|---|---|
| 配置与持久化 | 默认值/深拷贝、范围钳制、CLI 优先级、保存失败不替换内存配置、按输入源记忆阈值与 source_value、用户密码与上限 | `test_config.py`、`test_config_save_failure.py`、`test_threshold_settings.py`、`test_source_value_memory.py`、`test_users.py` |
| Web/API | 登录/注销、上传单图与批量、配置/用户/诊断接口、设置页必要字段、/voice 页面鉴权 | `test_web_api.py`、`test_diagnostics*.py`、`test_voice.py` |
| 图像输入 | EXIF 方向校正、HEIC 可选依赖与错误提示、坏图/空图拒绝、上传接口尺寸传递 | `test_image_io.py`、`test_board_view.py` |
| 检测器/模型运行时 | 模拟检测器拒绝与演示模式、ONNX provider 回退/注入、预热异步状态与失败容错 | `test_mock_detector.py`、`test_onnx_runtime.py`、`test_warmup.py` |
| 棋盘/执子几何 | 红帅九宫行方向、180° 归一化、auto 几何推断与连续帧迟滞、显式执子覆盖、方向/坐标显示一致性 | `test_layout_orientation.py`、`test_side_inference.py`、`test_board_view.py`、`test_analyzer_utils.py` |
| 记谱/箭头/语音 | 红黑路号、进退平、同列 2–5 子、多纵线重兵统一编号、箭头投影与尺寸、语音文本与页面脚本、Wake Lock | `test_xiangqi_notation.py`、`test_multi_file_pawn_notation.py`、`test_board_render.py`、`test_voice*.py` |
| 引擎/UCI | uci 握手、setoption、走子方 FEN、bestmove/score、渐进 info 回调、请求锁、并发首次启动、读超时与 stop/迟到响应 | `test_engine.py`、`test_engine_concurrency.py`、`test_engine_timeouts.py`、`test_progressive_gate.py` |
| 帧差与 ROI | 签名/阈值、变化检测、动态 ROI、局部小变化命中、静态帧跳过、阈值按来源读取 | `test_frame_diff.py`、`test_roi_frame_diff.py` |
| FEN/闸门/去重 | 合法性规则、质量拒识、连续稳定帧、失败/拒识重置、FEN+执子去重、ROI/箭头随去重更新；分场景策略（模拟器 2 帧/冻结计数、RTMP 0.1s 短窗逐格融合、支持度与窗口过期、配置切换重建） | `test_fen_validation.py`、`test_fen_dedup.py`、`test_gate_detection_failure.py`、`test_progressive_gate.py`、`test_dedup_roi_arrow_tracking.py`、`test_stability_policies.py` |
| 实时生命周期 | 运行中改配置重建、停止/重启丢弃在途结果、切换输入源释放旧对象、独立上传不污染视频执子、启动重置防抖 | `test_runtime_config_rebuild.py`、`test_stop_inflight.py`、`test_source_switch.py`、`test_upload_side_independence.py` |
| 预览/箭头刷新 | 底图签名不变时箭头变化也推送、旧局面清箭头、箭头重投影、去重不重复推送 | `test_preview_arrow_refresh.py`、`test_dedup_roi_arrow_tracking.py` |
| 诊断/日志/回放 | 指标计数、窗口/累计百分比与阶段耗时、诊断 API/页面、稳定通过/去重/实际提交区分、引擎失败与 RTMP 重连计数、脱敏幂等、回放汇总、实时回放与 Web 计数一致、监控脚本 JSON/CSV 输出 | `test_metrics.py`、`test_diagnostics*.py`、`test_log_redaction.py`、`test_replay*.py`、`test_monitoring.py` |
| 模拟器自动下棋 | 推荐走法后局面推导、起点/终点屏幕坐标、窗口原点、点击顺序/间隔、失败不冒泡、仅模拟器真实结果、非当前用户回合不重复点击、提交前拦截确认性重搜、点击期间暂停恢复、等待对手时忽略过渡局面、搜索完成后复核当前局面并丢弃过期推荐、新局初始局面复位上一盘等待状态（执红/执黑先手）、结算/3D 结算/断线/阻塞弹窗界面保护、单方长将三轮循环判断、将军检测、非将军候选过滤、评分差上限、普通重复不变招、无替代暂停自动点击 | `test_auto_play.py`、`test_auto_play_stale_guard.py`、`test_ui_state.py`、`test_variation.py`、`test_stream_processor` 相关替身 |
| MuMu IPC 增强控制 | 默认窗口方式、配置校验、DLL/安装目录探测、RGBA/翻转解码、触控按下抬起、检测与百分比、启用前检测、连接失败不回退、启动准备与停止释放、设置页提示和检测按钮 | `test_mumu_ipc.py`（假 DLL/假控制器，无真实 MuMu 依赖） |
| Pikafish 适配 | 完整双方走子历史与回放校验、悔棋/漏帧重置、长将循环与真实 81 手输棋棋谱、引擎命令携带历史、规则模式配置、Ponder 匹配/不匹配/取消/超时与旧结果隔离、引擎选项合并 | `test_game_history.py`、`test_losing_game_history.py`、`test_ponder.py` |
| 可选真实 E2E | 真实检测器 + 桩引擎：旋转图 auto 判黑、朝向、走子方与中文记谱 | `test_auto_side_e2e.py`（资产存在时） |

## 5. 用例分类与逐项清单

以下清单由 pytest 实际收集结果生成，共 **368** 个用例（参数化按展开后的 3 个节点分别列出）。用途来自测试 docstring/断言与本仓库约定；同一测试文件的用例放在一起，按功能域分类。

| 分类 | 主题 | 用例数 |
|---|---|---|
| A | 配置、用户与设置持久化 | 36 |
| B | 图像解码、检测器与模型运行时 | 31 |
| C | 棋盘朝向、执子推断与棋盘视图 | 36 |
| D | 记谱、棋盘渲染与语音播报 | 49 |
| E | 引擎 UCI、渐进输出与并发/超时 | 20 |
| F | 实时分析链路、去重与运行状态 | 62 |
| G | 诊断、指标、日志与离线回放 | 42 |
| H | Web 接口、页面与可选真实模型端到端 | 18 |
| I | 模拟器自动下棋 | 40 |
| J | MuMu IPC 增强控制 | 18 |
| K | Pikafish 适配与真实棋谱 | 16 |

### A. 配置、用户与设置持久化（36 个）

验证默认配置、规范化/钳制、文件保存与失败回滚、CLI 合并、用户账户，以及设置页按输入源记忆阈值和信号源值。

#### `tests/test_config.py`（15 个）

| 用例 | 用途 |
|---|---|
| `test_default_config_is_copied` | 默认配置每次返回新对象，避免被调用方修改 |
| `test_normalize_clamps_ranges` | 数值参数被限制在合法范围 |
| `test_normalize_falls_back_on_invalid_enum` | 非法枚举回退到默认值 |
| `test_normalize_deep_merges_tunnel_config` | 只提交部分隧道字段时不丢失其他默认值 |
| `test_save_and_load_roundtrip` | 配置保存后可以原样读回 |
| `test_load_missing_file_returns_defaults` | 配置文件不存在时返回默认配置 |
| `test_merge_cli_args_overrides_only_given_values` | 命令行参数只覆盖显式指定的项 |
| `test_check_config_reports_missing_engine` | 缺少引擎时给出提示但不抛异常 |
| `test_save_config_writes_utf8_json` | 保存的 JSON 不转义中文且带缩进 |
| `test_physical_cpu_count_is_sane` | 物理核数在 1 到逻辑核数之间 |
| `test_default_uci_options` | 默认线程数取物理核数，哈希 512MB |
| `test_normalize_uci_options_overrides_and_clamps` | 显式配置的 UCI 选项生效并夹取到合法范围 |
| `test_normalize_uci_options_ignores_unknown_and_bad_shapes` | 未知选项被忽略，非对象回退默认值 |
| `test_normalize_frame_diff_threshold` | 画面变化阈值支持字符串、并夹取到非负范围 |
| `test_normalize_onnx_providers` | provider 列表支持字符串、去重，非法值回退默认 |

#### `tests/test_config_save_failure.py`（3 个）

| 用例 | 用途 |
|---|---|
| `test_config_save_failure_keeps_runtime_and_analyzer` | config_file 指向目录本身：写入失败返回 500，内存配置与分析器不变 |
| `test_config_update_aborts_before_analyzer_on_false_save` | save_config 返回 False：不替换配置、不释放分析器、不递增轮次 |
| `test_config_update_success_replaces_runtime_and_reloads` | 保存成功才替换运行配置；写出的 JSON 重载后能读到新值 |

#### `tests/test_source_value_memory.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_default_source_values_use_type_defaults` | 没有历史记录时各输入源采用自己的默认值 |
| `test_load_config_migrates_legacy_single_source_value` | 旧配置只有 source_value：迁移到当前输入源，其他来源为默认值 |
| `test_api_source_type_switch_uses_remembered_values` | 只切换 source_type 时，运行时 source_value 自动取该来源记住的值 |
| `test_settings_page_renders_each_source_from_memory` | 设置页每个输入框只显示自己输入源的值，不再共用当前 source_value |
| `test_settings_save_roundtrip_and_switch` | 保存设置后各输入源的值都被记住，重载与切换时读取各自的值 |
| `test_legacy_source_value_update_preserves_other_sources` | 旧接口只提交 source_value 时只更新当前输入源，其他来源历史保留 |
| `test_cli_source_type_switch_uses_remembered_value` | 命令行只切换输入源类型时也使用该来源记住的值 |

#### `tests/test_threshold_settings.py`（5 个）

| 用例 | 用途 |
|---|---|
| `test_load_config_migrates_legacy_single_threshold` | 旧配置只有单值：迁移为当前输入源阈值，其他场景保留默认 |
| `test_load_config_prefers_explicit_thresholds_over_legacy` | 同时存在新阈值字典时，以字典为准，不被旧单值覆盖 |
| `test_legacy_post_sets_current_source_and_preserves_others` | 旧接口单值只改当前输入源；写回文件、运行配置与诊断阈值一致 |
| `test_thresholds_payload_merges_per_source` | 只提交一个场景的阈值时保留其他场景，不会被默认值覆盖 |
| `test_settings_save_and_reload_uses_source_threshold` | 设置页保存当前输入源的阈值后，重载页面、诊断和实际帧差判断都生效 |

#### `tests/test_users.py`（6 个）

| 用例 | 用途 |
|---|---|
| `test_password_is_hashed` | 密码不以明文保存 |
| `test_legacy_plaintext_password_is_upgraded` | 旧的明文密码可登录，并在登录后升级为哈希 |
| `test_users_persist_and_reload` | 用户写入文件后可重新加载 |
| `test_max_users_limits_accounts` | 超过上限时无法继续添加 |
| `test_remove_user_clears_sessions` | 删除用户同时清理其会话 |
| `test_list_users_hides_password` | 用户列表不包含密码字段 |

### B. 图像解码、检测器与模型运行时（31 个）

验证图片输入（EXIF/HEIC/错误输入）、模拟检测器的拒绝与演示模式、ONNX Runtime provider 选择/回退以及预热状态机。

#### `tests/test_image_io.py`（9 个）

| 用例 | 用途 |
|---|---|
| `test_exif_orientation_6_is_corrected` | 竖拍照片（EXIF Orientation=6）：解码后宽高互换，方向与 exif_transpose 一致 |
| `test_exif_orientation_1_unchanged` | EXIF Orientation=1 的照片方向保持不变。 |
| `test_decode_image_file_same_as_bytes` | 同一张带 EXIF 的照片从文件路径与字节流解码得到一致结果。 |
| `test_invalid_image_raises_clear_error` | 损坏图片或空字节流抛出明确的 ImageDecodeError。 |
| `test_heic_without_dependency_raises_hint` | 未安装 pillow-heif 时 HEIC 解码失败并提示转 JPEG |
| `test_heic_roundtrip` | 安装了 pillow-heif 时可解码真实 HEIC 图片 |
| `test_upload_route_corrects_exif_orientation` | 上传接口先按 EXIF 校正方向，再交给分析器。 |
| `test_upload_route_accepts_heic` | 安装 pillow-heif 时上传接口接受真实 HEIC，并送入校正后形状的图像。 |
| `test_upload_route_heic_missing_dep_returns_hint` | 缺少 pillow-heif 时上传 HEIC 返回 400 并提示转 JPEG，不调用分析器。 |

#### `tests/test_onnx_runtime.py`（8 个）

| 用例 | 用途 |
|---|---|
| `test_normalize_providers_variants` | 字符串/列表/非法值都能规范化 |
| `test_select_providers_filters_and_appends_cpu` | 只保留可用 provider，并保证 CPU 兜底在最后 |
| `test_configure_gpu_available_preloads` | CUDA 可用时选中 CUDA 并执行 preload_dlls |
| `test_configure_gpu_unavailable_falls_back` | CUDA 不可用时回退 CPU，且不做无意义的 DLL 预加载 |
| `test_preload_failure_is_tolerated` | preload_dlls 抛异常时不影响后续回退 |
| `test_patched_session_injects_providers` | 子模块未显式传 providers 时自动补上配置值 |
| `test_patched_session_keeps_explicit_providers` | 调用方显式传入 providers 时不被覆盖 |
| `test_detector_retries_with_cpu_when_gpu_session_fails` | GPU 会话创建失败时自动回退 CPU 并重试 |

#### `tests/test_warmup.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_detector_warmup_runs_dummy_for_both_models` | warmup 对 pose 与 classifier 各执行一次零输入推理 |
| `test_detector_warmup_swallows_failure` | 预热失败不抛异常，只标记 ok=False 与 failed 列表 |
| `test_detector_warmup_mock_detector_skipped` | 检测器不可用（模拟模式）时跳过预热 |
| `test_analyzer_warmup_catches_exception` | XiangqiAnalyzer.warmup 不让异常冒到调用方 |
| `test_start_warmup_success` | 后台预热成功：状态 done/ok=True |
| `test_start_warmup_failure_does_not_raise` | 预热抛出异常：只记录状态，不抛出、不影响服务 |
| `test_start_warmup_analyzer_unavailable` | 分析器不可用（如引擎路径未配置）时跳过预热并记录状态 |

#### `tests/test_mock_detector.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_mock_detect_result_is_marked` | 检测器不可用而生成模拟棋盘时，结果带 mock=True 标记。 |
| `test_prepare_analysis_rejects_mock_by_default` | 默认（allow_mock_detector=False）：模拟检测结果被直接拒绝，不进后续流程 |
| `test_prepare_analysis_marks_mock_when_explicitly_allowed` | 显式开启演示模式：结果保留并带 mock=True 标记 |
| `test_serialize_result_mock_has_no_voice_text` | 模拟结果序列化后 voice_text 为 None，避免把演示数据播报给用户。 |
| `test_loop_mock_detector_never_calls_engine_or_voices` | 正常模式+空白帧+模拟检测器：引擎 0 调用、无 analysis_result（无语音） |
| `test_loop_mock_detector_demo_mode_is_marked_and_silent` | 显式演示模式：引擎被调用一次，但结果带 mock=True 且 voice_text 为 None |
| `test_config_allow_mock_default_false` | allow_mock_detector 默认 False，字符串 "true" 可被规范化为 True。 |

### C. 棋盘朝向、执子推断与棋盘视图（36 个）

验证布局到 FEN 的 180° 归一化、红帅九宫方向、红/黑视角的几何执子推断与连续帧迟滞、显示朝向和坐标/降采样视图一致性。

#### `tests/test_analyzer_utils.py`（10 个）

| 用例 | 用途 |
|---|---|
| `test_parse_time_info_supports_string_and_number` | 检测器返回的耗时字符串能解析为秒数 |
| `test_safe_float_handles_common_inputs` | 数值字段容错，保证前端 toFixed 不报错 |
| `test_serialize_result_converts_numpy` | numpy 数组与标量都能转换为 JSON 可序列化类型 |
| `test_encode_image_rejects_invalid_input` | 无效图像返回 None 而不是抛异常 |
| `test_board_layout_to_fen_keeps_red_at_bottom` | 红帅在下方时布局直接按行输出 |
| `test_board_layout_to_fen_handles_inverted_view` | 红帅在上方时旋转180度并交换红黑 |
| `test_board_layout_to_fen_treats_occluded_as_empty` | 遮挡位置 x 按空位处理，避免生成非法 FEN |
| `test_side_to_move_mapping` | 我方执子映射到 FEN 的走子方 |
| `test_explicit_side_ignores_geometry_inference` | 显式 red/black：走子方与朝向保持原样，不受原图几何影响 |
| `test_auto_side_to_move_follows_resolved_side` | auto 解析出生效执子后，走子方随之为 w/b（不再返回 None） |

#### `tests/test_board_view.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_orientation_follows_player_side` | 我方执子决定显示朝向 |
| `test_red_bottom_keeps_fen_order` | 执红时显示顺序与 FEN 顺序一致，红方在下方 |
| `test_black_bottom_rotates_180_degrees` | 执黑时黑方在下方，棋盘与坐标一起旋转 |
| `test_view_squares_match_fen_board` | 显示格与坐标一一对应，且与 FEN 顺序棋盘一致 |
| `test_display_index_is_inverse_of_itself` | 180 度旋转执行两次回到原位 |
| `test_board_squares_cover_all_90_points` | 坐标表覆盖 10x9 且不重复 |
| `test_invalid_board_shape_raises` | 尺寸不合法的棋盘直接报错 |

#### `tests/test_side_inference.py`（14 个）

| 用例 | 用途 |
|---|---|
| `test_red_king_bottom_infers_red` | 红帅投影在原图下方 → 用户执红 |
| `test_red_king_top_infers_black` | 原图旋转 180° 后红帅投影在上方 → 用户执黑 |
| `test_missing_kings_falls_back_to_all_pieces` | 一方将/帅被遮挡时，用双方棋子投影 y 的中位数比较 |
| `test_only_red_king_visible_still_works` | 只有红帅可见时也可用棋子中位 y 判断 |
| `test_occluded_cells_are_ignored` | 遮挡 x 不参与推断（不能被当成黑方棋子） |
| `test_absent_or_invalid_geometry_returns_none` | 缺少几何、空棋盘、退化坐标 → None（不得猜测） |
| `test_stabilizer_first_frame_applies_immediately` | 尚无生效执子时，首帧有效推断立即生效 |
| `test_stabilizer_alternating_frames_do_not_switch` | 交替帧（red/black 抖动）不切换朝向 |
| `test_stabilizer_alternating_black_start_does_not_switch` | 从执黑开始交替帧同样不切换 |
| `test_stabilizer_switches_after_three_consecutive_frames` | 连续 3 帧推断一致才切换 |
| `test_stabilizer_switches_back_after_three_consecutive_frames` | 切回另一方向同样需要连续 3 帧 |
| `test_stabilizer_interrupt_resets_candidate_count` | 中途出现一帧不同推断 → 候选计数清零重来 |
| `test_stabilizer_none_frames_do_not_change_state` | 无有效几何（None）不参与计数、不打断候选 |
| `test_stabilizer_custom_window_and_reset` | window 可配置；reset 清空所有状态 |

#### `tests/test_layout_orientation.py`（5 个）

| 用例 | 用途 |
|---|---|
| `test_red_king_in_any_palace_row_keeps_orientation[7]` | 红帅位于九宫第 7 行时，正向布局保持原样、旋转 180° 的布局还原为同一合法 FEN。 |
| `test_red_king_in_any_palace_row_keeps_orientation[8]` | 红帅位于九宫第 8 行时，正向布局保持原样、旋转 180° 的布局还原为同一合法 FEN。 |
| `test_red_king_in_any_palace_row_keeps_orientation[9]` | 红帅位于九宫第 9 行时，正向布局保持原样、旋转 180° 的布局还原为同一合法 FEN。 |
| `test_row7_case_matches_issue_repro` | issue 的具体复现：4k4/.../3K5/9/9 原局面合法，不能变成红帅不在九宫 |
| `test_missing_king_does_not_rotate_arbitrarily` | 找不到红帅时保持原样（交给 validate_fen 拒绝），不盲目旋转 |

### D. 记谱、棋盘渲染与语音播报（49 个）

验证标准中文记谱（含多纵线重兵）、棋盘箭头几何与绘制、语音文本生成、/voice 页面与 Wake Lock 生命周期。

#### `tests/test_xiangqi_notation.py`（21 个）

| 用例 | 用途 |
|---|---|
| `test_square_to_rowcol` | UCI 坐标换算：rank 0 在红方底线（行9） |
| `test_file_number_depends_on_side` | 红方路号从右往左（a=九…i=一），黑方从左往右（a=1…i=9） |
| `test_number_text_by_side` | 红方中文数字，黑方阿拉伯数字 |
| `test_red_cannon_to_center` | 红炮二平五：h2e2（xqbase 标准示例） |
| `test_black_knight_uses_arabic_numbers` | 黑方走法使用阿拉伯数字：马8进7 |
| `test_red_knight_advance` | 马二进三：h0g2；马八进七：b0c2（右/左马） |
| `test_red_pawn_advance` | 兵三进一：g3g4；兵七进一：c3c4（红方从右往左数） |
| `test_red_rook_flat_move` | 车九平八：a0b0（红方 a 为九路、b 为八路） |
| `test_black_rook_flat_move` | 黑车1平2 |
| `test_red_advisor_uses_target_file` | 仕六进五：相/仕/马 的进/退跟目标列（d 为六路、e 为五路） |
| `test_two_rooks_same_file_front_and_back` | 同列双子用前/后区分 |
| `test_black_two_pawns_same_file_front_and_back` | 黑方同列双子同样用前/后，数字用阿拉伯 |
| `test_retreat_notation` | 红方后退：b 为八路，炮八退一 |
| `test_three_same_file_pawns_use_front_middle_back` | 同列 3 个兵使用 前/中/后 |
| `test_four_same_file_pawns_use_front_two_three_back` | 同列 4 个兵使用 前/二/三/后 |
| `test_five_same_file_pawns_use_front_two_three_four_back` | 同列 5 个兵使用 前/二/三/四/后 |
| `test_black_pawns_front_is_closest_to_red_side` | 黑方 前 = 更靠近红方底线的一枚（行号更大） |
| `test_black_four_pawns_labels` | 黑方 4 个卒同样使用 前/二/三/后 |
| `test_six_same_file_pieces_is_out_of_rules` | 同列超过 5 个（规则之外）明确返回错误 |
| `test_empty_origin_is_reported` | 起点没有棋子 |
| `test_side_mismatch_is_reported` | 走子方与棋子颜色不一致 |

#### `tests/test_multi_file_pawn_notation.py`（3 个）

| 用例 | 用途 |
|---|---|
| `test_issue_repro_multi_file_pawns_are_numbered` | d/f 两线各两兵，e 线单兵不参与：f8=一、f6=二、d8=三、d6=四 |
| `test_black_mirror_multi_file_pawns_use_arabic_numbers` | 镜像黑方：d/f 两线各两卒，按黑方视角 d 在右，编号 1/2/3/4 |
| `test_single_heavy_file_keeps_front_back_and_plain_file` | 只有一条纵线有多个兵时仍用前/后；其他纵线单兵仍用普通路号 |

#### `tests/test_board_render.py`（16 个）

| 用例 | 用途 |
|---|---|
| `test_board_point_corners` | 四角行列换算结果与角点一致 |
| `test_board_point_center_is_symmetric` | 中心点位于棋盘中央 |
| `test_to_original_identity_when_same_corners` | 原图四角与棋盘四角一致时投影不变 |
| `test_to_original_scales_with_keypoints` | 原图坐标是棋盘坐标的两倍时，投影结果翻倍 |
| `test_to_original_returns_none_for_degenerate_matrix` | 退化关键点无法求逆时返回 None 而不抛异常 |
| `test_draw_arrow_does_not_mutate_input` | 绘制返回新图，原图不变 |
| `test_draw_arrow_uses_requested_color` | 箭头颜色按走子方传入 |
| `test_draw_on_board_requires_coordinates` | 缺少坐标时返回 None |
| `test_draw_on_original_draws_when_coordinates_exist` | 有原图坐标时能画出箭头 |
| `test_arrow_metrics_scale_with_cell_size` | 箭头尺寸随格子尺寸等比缩放 |
| `test_arrow_metrics_do_not_depend_on_move_distance` | 同样的格子尺寸下，箭头参数与走法距离无关 |
| `test_board_cell_size_matches_corner_spacing` | 棋盘图格子尺寸由四角间距得出 |
| `test_original_cell_size_matches_board_when_identical` | 原图与棋盘图坐标系一致时，格子尺寸相同 |
| `test_head_size_is_fixed_regardless_of_move_length` | 短走法与长走法的箭头头部一样大（都按格子比例） |
| `test_head_size_scales_with_cell_not_image_size` | 大图/小图上头部按格子比例缩放 |
| `test_draw_on_board_uses_cell_size_from_arrow` | 棋盘绘制使用 arrow 中的格子尺寸 |

#### `tests/test_voice.py`（8 个）

| 用例 | 用途 |
|---|---|
| `test_build_voice_text_red` | 红方走法生成带“红方”前缀的中文播报文本。 |
| `test_build_voice_text_black` | 黑方走法使用“黑方”前缀与阿拉伯数字记谱。 |
| `test_build_voice_text_fallbacks` | 无中文记谱时回退坐标；无走法或非字典输入返回 None。 |
| `test_red_notation_and_voice_use_standard_file_numbers` | 红方路号从右往左：h2e2 → 炮二平五 → 语音“红方，炮二平五” |
| `test_serialize_result_includes_voice_text` | 分析结果序列化时自动附加 voice_text。 |
| `test_voice_page_requires_login` | 未登录访问 /voice 重定向到登录页。 |
| `test_voice_page_contains_speech_hooks` | 语音页包含开关、Web Speech、Socket 监听、中文语言和 Wake Lock 申请等必要钩子。 |
| `test_nav_has_voice_link` | 首页导航包含 /voice 入口。 |

#### `tests/test_voice_wake_lock.py`（1 个）

| 用例 | 用途 |
|---|---|
| `test_voice_wake_lock_releases_on_stop_and_late_acquisition` | 用 Node 运行真实 /voice 脚本与 Wake Lock 替身，验证正常停止释放、申请前快速停止再开启时迟到锁立即释放、重开仅一个活动锁、可见性不重复申请。 |

### E. 引擎 UCI、渐进输出与并发/超时（20 个）

验证假进程上的 UCI 握手、选项、走子方、bestmove/info 解析、渐进回调、请求串行、并发首次启动、阻塞读取超时与迟到响应隔离。

#### `tests/test_engine.py`（5 个）

| 用例 | 用途 |
|---|---|
| `test_engine_sends_uci_options` | 启动后按配置下发 Threads/Hash |
| `test_engine_skips_options_when_empty` | 未配置 UCI 选项时不下发 setoption |
| `test_engine_parses_best_move` | 解析 bestmove 与 cp 评分 |
| `test_engine_sends_requested_side_to_move` | FEN 中的走子方来自调用方参数 |
| `test_engine_infers_side_when_not_given` | 未指定走子方时按红帅位置推断 |

#### `tests/test_engine_concurrency.py`（2 个）

| 用例 | 用途 |
|---|---|
| `test_concurrent_searches_wait_and_keep_their_own_results` | R05：第一个搜索未完成前，第二个请求不能写 position/go，结果和进度归属正确 |
| `test_concurrent_first_requests_create_only_one_engine` | 两个请求同时首次分析时只创建一个引擎进程 |

#### `tests/test_engine_timeouts.py`（2 个）

| 用例 | 用途 |
|---|---|
| `test_wait_for_response_times_out_while_engine_is_alive` | 握手：写端 0.4 秒后才发 readyok，0.05 秒超时必须按期抛出 |
| `test_search_timeout_returns_promptly_stops_and_isolates_late_bestmove` | 搜索：引擎沉默时按期返回 timeout；stop 后迟到的 bestmove 不污染下一次请求 |

#### `tests/test_progressive_gate.py`（11 个）

| 用例 | 用途 |
|---|---|
| `test_parse_uci_info_cp` | 解析 UCI info 的 depth、seldepth、score cp、pv、move、nodes、nps、time。 |
| `test_parse_uci_info_mate_and_negative_cp` | 解析 mate（杀棋）评分与负 cp 评分。 |
| `test_parse_uci_info_ignores_non_info_lines` | bestmove、info string 与空行等非评分行不影响解析。 |
| `test_engine_progress_callback_receives_depth_and_score` | 渐进输出：info 行实时回调 depth/score/pv，不改变最终 bestmove |
| `test_engine_progress_callback_exception_is_tolerated` | 回调抛异常不打断引擎读取 |
| `test_stable_gate_requires_consecutive_frames` | 稳定帧闸门要求同一 FEN 连续 N 帧，FEN 变化后重新计数。 |
| `test_stable_gate_invalid_and_reset` | 无效 FEN 清空计数，reset 生效，窗口为 1 时首帧放行。 |
| `test_evaluate_frame_quality` | 质量检查对遮挡和低置信度拒识，并验证等于阈值时通过。 |
| `test_analysis_loop_stable_gate_and_progress` | 实时循环中遮挡拒识会重置计数、同 FEN 去重、新 FEN 重新累计，并验证渐进 progress 回调与事件计数。 |
| `test_index_template_has_engine_progress_hooks` | 首页包含渐进输出的显示区域与 socket 处理 |
| `test_config_defaults_for_gate` | 稳定帧数与最低置信度的默认值及越界规范化。 |

### F. 实时分析链路、去重与运行状态（62 个）

验证帧差/动态 ROI、FEN 合法性、稳定闸门失败重置、FEN+执子去重、去重时的 ROI/箭头更新、预览刷新、上传执子隔离、分场景稳定确认（模拟器 2 帧、RTMP 短窗逐格融合）及停止/重启/改配置/输入源切换的竞态。

#### `tests/test_frame_diff.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_signature_is_small_grayscale` | 签名是小尺寸 float32 灰度图 |
| `test_signature_handles_grayscale_and_invalid_input` | 灰度输入可用，None/空图返回 None |
| `test_identical_frames_have_zero_difference` | 同一帧差异为 0，且视为无变化 |
| `test_small_noise_below_threshold_is_ignored` | 轻微噪声低于阈值时视为无变化 |
| `test_large_change_exceeds_threshold` | 明显变化（如走子）超过阈值 |
| `test_zero_threshold_never_skips` | 阈值为 0 表示不做跳过 |
| `test_missing_or_mismatched_signature_is_treated_as_changed` | 缺少历史帧或尺寸不一致时按有变化处理，避免漏分析 |

#### `tests/test_roi_frame_diff.py`（13 个）

| 用例 | 用途 |
|---|---|
| `test_roi_from_keypoints_bounding_box` | ROI 来自检测到的棋盘四角（外接矩形） |
| `test_roi_from_keypoints_padding_and_clamp` | padding 向外扩展并裁剪到画面范围 |
| `test_roi_from_keypoints_invalid_returns_none` | 无关键点/NaN/尺寸非法 → None（不生成静态兜底 ROI） |
| `test_region_signature_equals_crop_signature` | ROI 签名等于对裁剪区域直接生成签名 |
| `test_region_signature_invalid_returns_none` | 无效 ROI、空帧或退化区域返回 None，合法区域可生成签名。 |
| `test_roi_catches_small_change_full_frame_would_skip` | 棋盘 ROI 内的小变化：全屏 MSE 低于阈值被忽略，ROI 内 MSE 能检出 |
| `test_roi_static_background_ignored` | ROI 外部的计时器/水花变化不影响 ROI 差分 |
| `test_scene_thresholds_defaults` | 默认：模拟器静止画面阈值低，实拍视频流阈值高 |
| `test_scene_thresholds_normalize` | 场景阈值可覆盖、钳制并忽略未知场景 |
| `test_scene_thresholds_bad_shape_falls_back` | frame_diff_thresholds 不是对象时回退默认场景阈值。 |
| `test_config_example_thresholds_match_defaults` | config.example.json 的场景阈值与默认配置保持一致 |
| `test_threshold_for_source` | frame_diff_threshold_for 按当前 source_type 取阈值 |
| `test_analysis_loop_dynamic_roi_follows_detection` | ROI 由每帧检测结果动态生成：检测更新 keypoints → ROI 跟随移动 |

#### `tests/test_fen_validation.py`（9 个）

| 用例 | 用途 |
|---|---|
| `test_valid_fens_pass` | 合法开局与子力较少的合法局面通过 validate_fen。 |
| `test_missing_kings_rejected` | 缺少红帅或黑将的 FEN 被拒绝并返回“双将”原因。 |
| `test_facing_kings_rejected` | 将帅同列且中间无遮挡（照面）被拒绝；有棋子遮挡时合法。 |
| `test_pawn_on_illegal_row_rejected` | 红兵/黑卒出现在规则不允许的行时被拒绝；己方兵线合法。 |
| `test_advisor_and_elephant_restrictions` | 仕/士越出九宫、相/象过河或落在非法位置时被拒绝。 |
| `test_king_out_of_palace_rejected` | 将帅越出九宫时被拒绝。 |
| `test_malformed_fen_rejected` | 空串、行数/列数错误、未知字符等畸形 FEN 被拒绝。 |
| `test_piece_count_limits` | 同类棋子数量超过规则上限（例如多个车）时被拒绝。 |
| `test_loop_rejects_invalid_fen_without_engine` | 非法 FEN 一律拒识：引擎零调用、计数 gate_rejected_invalid；后续合法 FEN 流程不受影响 |

#### `tests/test_fen_dedup.py`（4 个）

| 用例 | 用途 |
|---|---|
| `test_loop_skips_repeated_fen_and_counts` | 连续 5 帧 FEN_A 只提交一次引擎；换 FEN_B 后再次提交 |
| `test_dedup_key_includes_player_side` | R02: auto 从红切到黑后，同一 FEN 需按黑方重新搜索，不能命中去重 |
| `test_dedup_cache_cleared_on_stop_and_config_update` | 停止分析或保存配置时清空 FEN 去重缓存，避免跨轮次沿用过期的“已分析”状态。 |
| `test_dedup_cache_cleared_on_start` | 开始新一轮分析时清空 FEN 去重缓存。 |

#### `tests/test_gate_detection_failure.py`（1 个）

| 用例 | 用途 |
|---|---|
| `test_detection_failure_resets_stable_frame_gate` | A,A,None,A,A,A：只有第 6 帧凑满连续 3 帧并提交引擎 |

#### `tests/test_dedup_roi_arrow_tracking.py`（1 个）

| 用例 | 用途 |
|---|---|
| `test_dedup_tracks_moved_board_reprojects_arrow_and_skips_static` | 同一 FEN 棋盘从左半屏移到右半屏时，去重不提交引擎，但 ROI/帧差签名更新到右侧并重新投影已有箭头；随后静止帧被跳过，仅一次推送。 |

#### `tests/test_preview_arrow_refresh.py`（2 个）

| 用例 | 用途 |
|---|---|
| `test_static_frame_refreshes_preview_once_when_arrow_arrives` | 固定画面：首帧无箭头预览 → 收到走法后补一次带箭头预览 → 后续静止不再推 |
| `test_new_position_clears_stale_arrow_before_engine_search` | 新局面通过校验后、提交引擎前，旧走法箭头必须已从预览状态摘掉 |

#### `tests/test_runtime_config_rebuild.py`（2 个）

| 用例 | 用途 |
|---|---|
| `test_config_save_while_running_rebuilds_analyzer` | 运行中保存配置后旧分析器退出，实时循环按新配置自动重建并继续分析。 |
| `test_rebuild_failure_does_not_crash_loop` | 重建失败只告警（去重日志），不抛异常、running 保持 True |

#### `tests/test_source_switch.py`（4 个）

| 用例 | 用途 |
|---|---|
| `test_stop_releases_stream_processor` | 停止分析时调用旧视频流处理器的 stop() 并清空引用。 |
| `test_config_update_releases_old_source` | 配置更新切换流地址时释放旧处理器并保存新 source_value。 |
| `test_capture_loop_recreates_stream_when_url_changes` | 采集循环发现 RTMP 地址变化后停止旧流并创建新地址处理器，收到新帧。 |
| `test_capture_loop_recreates_emulator_when_window_changes` | 采集循环发现模拟器名称/窗口变化后重建 EmulatorCapture。 |

#### `tests/test_stop_inflight.py`（2 个）

| 用例 | 用途 |
|---|---|
| `test_stop_discards_inflight_result` | 搜索阻塞期间停止分析，释放后旧结果与进度不写回、不推送，缓存保持清空。 |
| `test_restart_old_inflight_result_does_not_overwrite_new` | 停止后立即重启，旧搜索返回不覆盖新结果、不推送旧事件，旧线程能退出。 |

#### `tests/test_upload_side_independence.py`（4 个）

| 用例 | 用途 |
|---|---|
| `test_independent_images_use_own_side_and_do_not_pollute_video` | 4 张独立图的几何推断 red/black/black/black，视频之后仍重新防抖 |
| `test_finish_analysis_uses_prepared_side_for_engine_notation_and_voice` | prepare 红方后共享状态已被改成黑方，完成旧请求仍按红方搜索/记谱/播报 |
| `test_analyze_image_disables_video_side_history` | 独立图片入口显式关闭连续帧执子历史 |
| `test_start_analysis_resets_side_history` | 重新开始实时分析时丢弃上一轮连续视频的执子防抖历史 |

#### `tests/test_stability_policies.py`（13 个）

| 用例 | 用途 |
|---|---|
| `test_config_defaults_and_scene_clamping` | 分场景稳定配置默认值、非法策略回退与范围钳制 |
| `test_analysis_interval_is_selected_by_scene` | 仅 scene+stream 使用短采样间隔，其他源保持 `analysis_interval` |
| `test_build_gate_by_source_and_policy` | 按策略/输入源选择连续闸门或短窗融合闸门 |
| `test_temporal_consensus_requires_samples_and_confirmations` | 短窗需达到最少样本数，融合候选还需连续确认 |
| `test_temporal_consensus_tolerates_missing_cells_and_occlusion` | 逐格缺失可投票；遮挡超限/方向不明帧不入窗但不丢历史 |
| `test_temporal_consensus_support_gate_and_window_expiry` | 平均支持度不足拒绝；超出窗口的旧样本过期 |
| `test_evaluate_stream_consensus_counts_submit_and_dedup` | 短窗放行、引擎提交、FEN 去重与计数；stale 不更新窗口 |
| `test_scene_emulator_uses_two_frames_and_freezes_on_no_change` | scene 模拟器 2 帧确认，帧差无变化冻结而不重置计数 |
| `test_scene_stream_loop_bypasses_frame_diff_and_uses_short_interval` | scene RTMP 循环绕过帧差并采用短采样节拍 |
| `test_consensus_engine_uses_fused_board_not_raw_frame` | 融合纠正单帧错误后，引擎实际分析融合棋盘而非原始单帧 |
| `test_config_switch_rebuilds_gate_and_diagnostics` | 保存配置后重建稳定闸门，诊断数据反映策略与模式 |
| `test_settings_and_diagnostics_templates_expose_scene_policy` | 设置页提供策略开关，诊断页显示模式与短窗状态 |
| `test_rtmp_replay_uses_scene_consensus_by_default_interval` | RTMP 回放按 scene 策略自动采用 0.1 秒与短窗融合 |

### G. 诊断、指标、日志与离线回放（42 个）

验证分段计时/计数器与诊断 API/页面、引擎实际提交与失败计数、监控窗口统计与脚本输出、RTMP 分段录制/真实时长校验、RTMP 重连计数、失败帧与识别率报告、日志敏感信息脱敏、回放帧读取/耗时汇总，以及实时链路回放与 Web 循环的计数一致性。

#### `tests/test_metrics.py`（5 个）

| 用例 | 用途 |
|---|---|
| `test_stage_stats_are_milliseconds` | 阶段统计：count/mean/min/max/last（毫秒） |
| `test_record_ignores_invalid_values` | None/NaN/负数/非数值不计入 |
| `test_counters_ratio_and_reset` | 计数器累加、比例与重置 |
| `test_metrics_global_is_singleton` | 模块级 metrics 是同一实例，方便跨模块记录 |
| `test_analysis_loop_logs_stage_timings` | 分析循环输出一行分段耗时日志，并记录 Web 层阶段指标 |

#### `tests/test_diagnostics.py`（4 个）

| 用例 | 用途 |
|---|---|
| `test_diagnostics_requires_login` | 未登录访问诊断页跳转登录，JSON 接口返回 401 |
| `test_diagnostics_page_shows_metrics` | 诊断页展示分段计时均值、provider、帧差命中率、闸门放行率 |
| `test_diagnostics_api_returns_rates_and_provider` | JSON 诊断接口给出命中率、放行率与 provider |
| `test_nav_has_diagnostics_link` | 登录后的导航栏包含诊断入口 |

#### `tests/test_diagnostics_engine_submitted.py`（2 个）

| 用例 | 用途 |
|---|---|
| `test_diagnostics_separates_engine_submitted_from_gate_passed` | 5 帧进入闸门：3 次稳定通过、2 次去重、实际仅 1 次提交引擎 |
| `test_diagnostics_engine_submitted_defaults_to_zero` | 旧诊断数据没有 engine_submitted 计数时显示 0，而不是沿用 passed |

#### `tests/test_log_redaction.py`（9 个）

| 用例 | 用途 |
|---|---|
| `test_mask_secret_keeps_edges` | mask_secret 保留首尾少量字符并掩码中间，正确处理短值和空值。 |
| `test_mask_text_dict_style` | 日志中的 Python dict 形式 token/password 被脱敏，非敏感字段保留。 |
| `test_mask_text_json_style` | 日志中的 JSON 形式认证 token 被脱敏，普通配置字段保留。 |
| `test_mask_text_key_value_style` | key=value、key: value、client_secret= 等敏感文本格式被脱敏。 |
| `test_mask_text_does_not_touch_non_sensitive_keys` | max_tokens、tokenizer、tokens 等非敏感键不会被误判为敏感信息。 |
| `test_mask_sensitive_recursive` | mask_sensitive 递归处理嵌套 dict/list 中的敏感字段，且不修改原对象。 |
| `test_logging_filter_masks_record` | 日志记录经过过滤器后，handler 输出不含明文 |
| `test_install_log_redaction_is_idempotent` | install_log_redaction 幂等，重复安装只附加一个脱敏过滤器。 |
| `test_web_config_update_log_is_masked` | 保存配置时日志中的 auth_token 被脱敏（Web 路径） |

#### `tests/test_replay_scripts.py`（5 个）

| 用例 | 用途 |
|---|---|
| `test_extract_video_frames` | 按间隔抽帧并写出 meta.json |
| `test_load_frames_prefers_meta_order` | load_frames 优先按 meta.json 中顺序读取 |
| `test_load_frames_falls_back_to_sorted_files` | 没有 meta.json 时按文件名排序 |
| `test_summarize_wall` | 墙钟耗时汇总 |
| `test_run_replay_end_to_end_with_fake_analyzer` | run_replay 使用假分析器跑通：输出汇总 JSON、逐帧行 |

#### `tests/test_replay_realtime_mode.py`（3 个）

| 用例 | 用途 |
|---|---|
| `test_realtime_replay_matches_web_loop_counts` | 5 张相同图、稳定帧 3：回放实时模式与真实 Web 循环都只提交 1 次引擎 |
| `test_realtime_replay_reports_rejections` | 实时回放输出实际检测、三类拒识、去重和引擎提交次数 |
| `test_default_replay_still_uses_single_image_path` | 未传 --realtime 时保留原单图路径，不产生实时闸门计数 |

#### `tests/test_monitoring.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_metrics_stage_stats_include_total_ms` | 阶段统计额外提供 total_ms，供监控脚本计算采样窗口均值 |
| `test_build_monitor_counts_computes_rates_and_breakdown` | 基线差值计算检测成功率、拒识分类、闸门通过率、自动下棋/变招/RTMP 计数 |
| `test_summarize_snapshot_window_uses_counter_and_stage_deltas` | 诊断快照与基线的窗口计数/阶段均值汇总、累计模式与 CSV 行 |
| `test_collect_samples_fixed_duration_and_manual_interrupt` | 固定时长采样和 Ctrl+C 手动中断均保留已采样本 |
| `test_monitor_cli_once_writes_json_and_csv` | 监控脚本 --once 登录采样并写出 JSON/CSV 和终端汇总 |
| `test_rtmp_reconnect_metrics` | RTMP 重连尝试/成功/失败写入统一 metrics 计数器 |
| `test_analysis_loop_counts_engine_failures` | 引擎提交后返回 None 时记录 engine_failures |

#### `tests/test_rtmp_t04.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_redact_url_and_build_record_command` | 录制 manifest 脱敏用户名/密码/query 值；ffmpeg 默认只录视频并复制编码 |
| `test_record_attempt_checks_real_duration_not_only_exit_code` | ffmpeg 退出码 0 但真实时长不足时判为 stream_error，达到目标才判 target_reached |
| `test_record_with_retries_keeps_partial_segments_and_stops_at_target` | 提前断流保留分段，累计有效媒体达到目标后停止并写出 manifest |
| `test_rtmp_replay_saves_failure_frames_and_indices` | 真实判定链路回放：四类失败各存原帧、索引/CSV/报告正确，质量拒识保留检测 FEN |
| `test_rtmp_replay_frame_diff_skips_unchanged_frames` | 动态 ROI 帧差生效，后续相同帧跳过检测且不提交引擎 |
| `test_rtmp_replay_ui_guard_blocks_before_detection` | 界面保护命中时保存拦截帧但不调用检测器，也不算棋盘识别失败；RTMP 回放默认只启用模板、关闭通用遮罩 |
| `test_rtmp_replay_reads_segments_from_recording_manifest` | 只传 recording.json 时按分段顺序读取，并用每段开始时间计算近似绝对时间 |

### H. Web 接口、页面与可选真实模型端到端（18 个）

验证登录会话、图片/批量上传、配置/用户/诊断接口、页面必要钩子；可选的真实检测器（桩引擎）端到端验证 auto 执子、朝向和记谱。

#### `tests/test_web_api.py`（15 个）

| 用例 | 用途 |
|---|---|
| `test_status_requires_login` | /api/status 未登录返回 401 |
| `test_status_contains_tunnel_section` | 登录后状态包含隧道信息 |
| `test_upload_returns_serialized_result` | 上传图片返回可序列化结果与图片 data URI |
| `test_settings_page_contains_board_and_arrow_hooks` | 首页包含按朝向渲染的棋盘与箭头绘制逻辑 |
| `test_settings_page_contains_uci_options` | 设置页包含引擎线程数与哈希表配置 |
| `test_config_update_persists_frame_diff_threshold` | 画面变化阈值可保存 |
| `test_config_update_persists_uci_options` | 设置页提交的 UCI 选项被保存 |
| `test_get_analyzer_passes_uci_options` | 按需创建分析器时把 UCI 选项传下去 |
| `test_upload_batch_returns_notation` | 批量结果包含中文记谱字段 |
| `test_upload_batch_continues_after_bad_file` | 批量分析中单张坏文件不影响其他图片 |
| `test_upload_batch_rejects_too_many_files` | 超过上限时直接拒绝 |
| `test_config_update_is_persisted` | 设置页提交的配置写入文件并生效 |
| `test_users_api_create_and_delete` | 用户接口可新增与删除，且不返回密码 |
| `test_cannot_delete_current_user` | 不能删除当前登录用户 |
| `test_settings_page_renders_new_sections` | 设置页包含我方执子与内网穿透配置 |

#### `tests/test_auto_side_e2e.py`（3 个）

| 用例 | 用途 |
|---|---|
| `test_upload_rotated_image_auto_infers_black` | 旋转 180° 的图 + auto → 黑方在下、按黑方走子、阿拉伯数字记谱 |
| `test_upload_original_image_auto_infers_red` | 原图（红方在下）+ auto → 仍判红 |
| `test_upload_rotated_image_explicit_sides_unchanged` | 显式 red/black 行为不变：black → 黑在下按黑走；red → 红在下按红走 |

### I. 模拟器自动下棋（40 个）

验证自动下棋的坐标换算、点击执行、安全边界、对手回合抑制、提交前拦截确认性重搜、界面状态保护、整局局面历史与变招、多候选过滤和分析循环节拍；默认配置关闭，鼠标点击通过注入替身验证，不移动真实鼠标。

#### `tests/test_auto_play.py`（11 个）

| 用例 | 用途 |
|---|---|
| `test_expected_fen_after_move_and_capture` | 应用 UCI 走法生成期望局面且不修改原棋盘；空起点/非法走法返回 None，并验证棋盘转 FEN。 |
| `test_move_screen_points_adds_window_origin_and_rounds` | 箭头帧内坐标加模拟器窗口原点并四舍五入；无效箭头、原点或非数值返回 None。 |
| `test_auto_player_clicks_start_then_destination_with_pause` | 验证先点击起点、等待设定间隔、再点击终点；无效箭头不产生点击。 |
| `test_auto_player_click_failure_is_reported_without_raising` | 鼠标点击抛异常时返回 False、不继续点击终点，且不把异常冒泡到分析线程。 |
| `test_auto_player_disables_and_restores_pyautogui_pause` | 点击期间临时将 pyautogui 的 PAUSE 置零，成功或失败后都恢复原值，避免默认暂停叠加到两次点击。 |
| `test_window_rect_and_capture_origin_from_pyautogui` | 假 pyautogui 窗口验证窗口矩形与截图原点(left, top)；窗口最小化或找不到返回 None。 |
| `test_auto_play_setting_defaults_off_and_roundtrips` | auto_play 默认 False，字符串 true 可规范化；POST 保存后运行配置和设置页开关读取生效。 |
| `test_auto_play_clicks_only_for_emulator_real_result_matching_window` | 关闭开关、非模拟器输入、mock 演示结果、窗口位置变化时均不点击；条件满足才按屏幕坐标点击。 |
| `test_auto_play_waits_for_opponent_after_own_move` | 己方点击后记住预期新局面，检测到该局面时抑制下一次点击；对手走子改变局面后才允许再次点击。 |
| `test_analysis_loop_triggers_auto_play_after_engine_result` | 用假模拟器帧和假分析器运行真实 analysis_loop，确认引擎完成后触发两次点击并记录预期新局面。 |
| `test_analysis_loop_skips_engine_for_own_move_and_resumes` | 真实 analysis_loop 连续处理 A、B、C 三个局面：B 为己方点击后的预期局面，在提交引擎前被拦截且不计实际提交引擎；对手走子到 C 后恢复搜索和点击；循环休眠扣除本轮耗时。 |

#### `tests/test_auto_play_stale_guard.py`（6 个）

| 用例 | 用途 |
|---|---|
| `test_is_opponent_reply_accepts_exactly_one_opponent_move` | 只接受对手单步走子：两个格子变化、起点清空、终点出现对手棋子；同局、连续多步、己方走子、非法形状/执子均拒绝，并覆盖吃子。 |
| `test_evaluate_prepared_rejects_transition_and_allows_opponent_reply` | 等待对手时过渡局面返回 auto_transient 且不提交引擎、重置闸门；己方确认局面只记 auto_own_move；对手恰好一步回应才 submit；缺少预期棋盘时宁可不搜索。 |
| `test_analysis_loop_discards_stale_result_instead_of_clicking` | 引擎返回前重新抓帧发现局面已变化：丢弃推荐、不点击、不发布 analysis_result，记录 auto_stale_result_discarded。 |
| `test_auto_play_result_still_current_checks_all_conditions` | 复核覆盖棋盘变化、遮挡、低置信度、检测失败以及“己方走子后的确认局面”；全部不通过时拒绝点击。 |
| `test_new_game_initial_position_resets_stale_wait_state` | 标准初始局面复位上一盘残留的预期局面/执子/箭头；执黑时初始局面去重不搜索、红方单步回应后才 submit；执红时直接 submit；当前局刚在初始局面点击的预期局面保留，初始局面去重、己方落子后确认跳过。 |
| `test_analysis_loop_recovers_from_stale_state_on_new_game` | 真实 analysis_loop 从上一盘残留预期状态恢复：新局初始局面（执黑）不搜索，红方首着后搜索并点击，预期状态更新为黑方落子后的局面。 |

#### `tests/test_ui_state.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_ui_state_detector_matches_templates_and_keeps_playing_for_normal_frame` | 765 宽与 1080×1920 缩放帧都能匹配结果页/3D 结算/断线模板；空白或正常对局帧保持 playing，关闭检测器不拦截。 |
| `test_ui_state_detector_generic_modal_and_extension_template` | 中央大面板可识别为阻塞遮罩；blocking_*.png 扩展模板自动加载。 |
| `test_generic_overlay_can_be_disabled_per_call_for_stream_frames` | 通用遮罩可按调用跳过，stream 判定为关闭而模拟器/屏幕保持开启；关闭通用遮罩后结果页模板仍能命中。 |
| `test_web_ui_guard_skips_generic_overlay_for_stream_but_keeps_templates` | 实时循环按 source_type 动态选择：stream 中通用遮罩不再误拦中央矩形，结算页模板仍暂停分析。 |
| `test_analysis_loop_blocks_ui_state_and_resumes_after_playing` | 真实分析循环遇到结果页帧不检测/不提交引擎并累计拦截帧数，恢复对局后重新分析。 |
| `test_auto_play_fresh_check_rejects_ui_blocked_frame` | 点击前复核发现结果页时直接拒绝自动点击、不再检测棋盘。 |
| `test_ui_state_diagnostics_and_status_show_blocked_page` | 诊断接口、状态接口、首页与诊断页显示界面保护状态/原因和拦截帧数。 |

#### `tests/test_variation.py`（16 个）

| 用例 | 用途 |
|---|---|
| `test_is_in_check_rook_cannon_horse_and_pawn` | 车/炮/马/兵对帅/将的将军判断。 |
| `test_is_in_check_initial_position_and_facing_kings` | 初始局面不被将军；将帅照面被识别为将军。 |
| `test_long_check_requires_three_complete_cycles` | 单方连续将军必须形成三个完整循环（同一局面第 4 次出现）才触发规则变招；新局清空历史。 |
| `test_variation_tracker_clears_history_when_browsing_back_to_last_decision` | 回到上一次决策局面视为悔棋：清空局面历史并从该局面重新计数。 |
| `test_generic_repetition_cycles_do_not_force_variation` | 普通重复循环即使多次出现也不自动变招（不会因历史走法/历史 FEN 任意换步）。 |
| `test_filter_long_check_candidates_only_rejects_continuing_check` | 长将变招只排除继续将军的候选；不将军候选保留，必胜将杀允许，缺少棋盘时保守拒绝。 |
| `test_filter_long_check_candidates_enforces_score_loss_limit` | 继续将军候选被排除；降分超过阈值的非将军候选被拒绝；缺少评分时保守拒绝，必胜/必败将杀按量级比较。 |
| `test_finish_analysis_variation_only_when_requested_keeps_manual_best` | 手动分析默认仍用引擎最佳着；只有请求长将规则变招时才发起 MultiPV 并改走非将军候选。 |
| `test_finish_analysis_variation_without_alternative_marks_autoplay_pause` | 所有候选都继续将军时保留最佳着供展示，但标记 no_alternative 让自动点击暂停。 |
| `test_finish_analysis_rule_variation_pauses_when_score_drops_too_much` | 非将军候选的评分下降超过上限时不硬换，保留原最佳并标记评分上限原因、暂停自动点击。 |
| `test_parse_uci_info_multipv` | UCI info 解析 multipv 序号、候选走法与评分。 |
| `test_engine_requests_and_parses_multipv` | 引擎收到 MultiPV 请求时返回按序候选，并在后续普通搜索恢复 MultiPV=1。 |
| `test_variation_config_defaults_and_clamping` | 规则变招默认关闭、阈值默认 4，字符串布尔与 4–10 夹取生效。 |
| `test_settings_page_exposes_variation_controls_and_saves` | 设置页展示规则变招开关/阈值，POST /api/config 持久化并回显。 |
| `test_analysis_loop_triggers_rule_variation_after_three_long_check_cycles` | 自动下棋长将循环三次：第 4 次到达同一局面才请求非将军候选并点击替代着，记录触发/选出/点击计数。 |
| `test_maybe_auto_play_pauses_without_alternative` | 无替代走法时只暂停自动点击并给出说明，不改变预期局面；普通结果仍可点击。 |

### J. MuMu IPC 增强控制（18 个）

验证默认窗口方式的兼容性、MuMu IPC 的可用性检测与性能对比、RGBA 画面解码、触控注入、失败不回退鼠标和设置页交互。全部使用假 DLL/假控制器，不依赖真实 MuMu；真实 DLL 的前置验证见交付说明。

#### `tests/test_mumu_ipc.py`（18 个）

| 用例 | 用途 |
|---|---|
| `test_emulator_control_config_defaults_and_normalization` | 控制方式默认 `window`；路径去除首尾空格、实例编号钳制到 0-99，非法控制方式回退默认。 |
| `test_find_mumu_ipc_dll_in_supported_layouts` | 在 `shell/sdk` 与 `nx_device/<版本>/shell/sdk` 两种目录布局下定位 DLL，缺失时返回 None。 |
| `test_resolve_mumu_install_root_explicit_and_auto` | 显式安装目录、`shell` 子目录、可执行文件路径都能归一化到安装根；自动探测可使用注册表候选路径。 |
| `test_resolve_mumu_install_root_missing_path_reports_reason` | 显式路径不存在、无可探测 MuMu 时抛出带原因的错误。 |
| `test_mumu_ipc_capture_decodes_rgba_shape_flip_and_origin` | 假 DLL 返回 `(height,width,4)` RGBA 上下颠倒数据，验证解码为 BGR、上下翻转、原点为 (0,0) 与断开清理。 |
| `test_mumu_ipc_tap_uses_one_finger_and_releases` | 通过单指按下/抬起注入触控，验证 finger_id=1、坐标与短暂停留，然后释放触点。 |
| `test_mumu_ipc_tap_rejects_invalid_coordinate_and_failed_press` | 坐标越界、按下失败、抬起失败时报错，按下失败不会误发抬起；抬起失败会抛出。 |
| `test_check_mumu_ipc_success_and_failure` | 检测成功时返回分辨率、触控接口、IPC/窗口采集耗时；路径不存在时返回失败阶段和原因。 |
| `test_benchmark_capture_reduction_percentage` | 采集耗时对比：40ms→4ms 得 90.0%、10 倍；缺基准时为 None，IPC 更慢时百分比为负。 |
| `test_create_emulator_backend_uses_configured_mode_and_closes` | 默认模式创建窗口截图后端；`mumu_ipc` 创建/连接 IPC 后端；释放采集源时关闭 IPC 控制器。 |
| `test_auto_play_uses_mumu_ipc_tap_without_window_origin` | IPC 模式下自动下棋改用控制器的 `tap`，坐标不再加窗口原点，仍保留走子间隔，不调用 pyautogui。 |
| `test_mumu_ipc_check_endpoint_success_and_failure` | 设置页检测接口返回检测结果/百分比；失败时 `success=false` 并带具体原因。 |
| `test_mumu_ipc_check_endpoint_requires_login_and_stopped` | 检测接口未登录返回 401；分析运行中返回 409。 |
| `test_mumu_ipc_config_enable_requires_preflight_and_saves` | 从窗口方式启用 MuMu IPC 前必须通过服务端预检，失败不保存；通过后保存模式与实例参数。 |
| `test_mumu_ipc_unrelated_config_change_skips_recheck` | 已启用 MuMu IPC 后只改思考时间等无关设置，不重新探测模拟器。 |
| `test_start_analysis_mumu_ipc_failure_does_not_fall_back` | 启动时 MuMu IPC 连接失败返回 400、`running=false`、不创建鼠标回退后端。 |
| `test_start_analysis_mumu_ipc_prepares_backend_and_stop_closes` | 启动前准备并连接 IPC 后端；停止时关闭控制器并清空采集对象。 |
| `test_settings_page_exposes_mumu_ipc_controls_and_tooltip` | 设置页包含控制方式、安装路径、实例编号、检测按钮、圆形提示图标、Bootstrap tooltip、性能口径说明和检测脚本。 |

### K. Pikafish 适配与真实棋谱（16 个）

覆盖完整双方走子历史、基准 FEN + moves 回放校验、引擎历史命令、重复局面规则模式配置、Ponder 匹配/取消/超时/旧结果隔离，以及 2027-01-02 17:24 真实 JJ 输棋棋谱。

#### `tests/test_game_history.py`（7 个）

| 用例 | 用途 |
|---|---|
| `test_history_tracks_own_click_and_opponent_reply` | 初始局面、我方点击、对手回应逐步补齐历史，`position` 命令可回放至当前 FEN。 |
| `test_history_follows_long_check_cycle_and_replays_exactly` | 长将循环的双方走法逐手追加，基准 FEN + moves 始终精确回放到当前局面。 |
| `test_history_resets_on_undo_or_discontinuity` | 悔棋/无法回放时清空旧历史并以当前 FEN 为新基准，绝不发送错误历史。 |
| `test_history_initializes_at_midgame_and_rejects_invalid_move` | 残局中途开始时以当前局面初始化；非法点击不污染历史。 |
| `test_history_rejects_board_fen_mismatch` | 棋盘数组与 FEN 不一致时拒绝记录。 |
| `test_build_position_command_requires_replay_to_current_position` | 只有回放到当前棋盘且轮次一致的完整历史才生成 `position ... moves`，否则回退当前 FEN。 |
| `test_finish_analysis_passes_history_and_reports_usage` | `finish_analysis` 将历史传给引擎并在结果中报告 `history.used/plies/fallback`。 |

#### `tests/test_ponder.py`（8 个）

| 用例 | 用途 |
|---|---|
| `test_ponder_starts_and_matching_request_gets_ponderhit` | 预测请求完全匹配时发送 `ponderhit` 并复用结果；结果标记 `ponder_hit`，历史随请求发送。 |
| `test_ponder_mismatch_cancels_and_never_reuses_prediction` | 历史/请求不匹配时先 `stop` 后台搜索，再正常搜索真实局面；不使用预测结果。 |
| `test_ponder_cancel_releases_engine_for_normal_search` | 显式取消后引擎可立即进行普通搜索。 |
| `test_finish_analysis_propagates_ponder_claim_and_hit` | 实时分析把 `allow_ponder_claim` 透传给引擎，并返回 `ponder_hit/ponder_move`。 |
| `test_ponder_config_defaults_and_settings` | Ponder 默认关闭、最大时长钳制、设置页包含开关和时长输入。 |
| `test_repetition_rule_mode_config_and_engine_options` | `repetition_rule` 默认 AsianRule、非法值回退、合并为 `Repetition Rule` UCI 选项，设置页提供选择。 |
| `test_maybe_start_ponder_builds_predicted_history_and_request` | 点击后按对手预测着法构造下一局面和历史，并传给后台思考；只有对手确实走该步才可能命中。 |
| `test_maybe_start_ponder_rejects_wrong_side_prediction` | 用己方棋子冒充对手预测时不启动后台思考。 |

#### `tests/test_losing_game_history.py`（1 个）

| 用例 | 用途 |
|---|---|
| `test_real_losing_game_replays_through_tracker` | 真实 81 手 JJ 输棋棋谱逐手通过应用历史跟踪器，无 discontinuity；最终引擎命令包含全部 81 手。 |

## 6. issue #1 修复专项回归映射（R01–R19）

每个问题的修复提交均包含对应回归测试；完整的问题描述和验收过程见 GitHub issue #1。

| 项目 | 修复内容 | 修复提交 | 主要回归测试 |
|---|---|---|---|
| R01 | 红方中文记谱路号从右往左 | `4a03cb5` | `tests/test_xiangqi_notation.py`、`tests/test_voice.py` |
| R02 | FEN 去重键加入实际执子 | `f7c5940` | `tests/test_fen_dedup.py` |
| R03 | 检测器不可用时默认拒绝模拟推荐与语音 | `9a1f6b9` | `tests/test_mock_detector.py` |
| R04 | 红帅九宫第 7 行不误翻转棋盘 | `2ebf0bb` | `tests/test_layout_orientation.py` |
| R05 | 同一引擎进程 UCI 全交互串行化 | `9aed058` | `tests/test_engine_concurrency.py` |
| R06 | 运行中保存配置自动重建分析器 | `b14d539` | `tests/test_runtime_config_rebuild.py` |
| R07 | 停止/重启后丢弃在途旧搜索结果 | `bbfd69e` | `tests/test_stop_inflight.py` |
| R08 | 切换输入源/地址时释放旧采集对象 | `d97d8a5` | `tests/test_source_switch.py` |
| R09 | 独立上传按本图判断执子，不污染视频防抖 | `3880d92` | `tests/test_upload_side_independence.py` |
| R10 | 引擎阻塞读取遵守超时并隔离迟到响应 | `b7d66b5` | `tests/test_engine_timeouts.py` |
| R11 | 检测失败重置稳定帧计数 | `ef15220` | `tests/test_gate_detection_failure.py` |
| R12 | 设置页画面变化阈值按输入源保存并生效 | `81266a4` | `tests/test_threshold_settings.py` |
| R13 | 去重时仍更新 ROI/签名并重投影箭头 | `707a9f7` | `tests/test_dedup_roi_arrow_tracking.py` |
| R14 | 静止画面因箭头变化刷新预览 | `326f756` | `tests/test_preview_arrow_refresh.py` |
| R15 | 回放复用实时判定并输出计数 | `2f0f919` | `tests/test_replay_realtime_mode.py` |
| R16 | 配置先落盘成功再替换运行配置 | `4433bc8` | `tests/test_config_save_failure.py` |
| R17 | 多纵线重兵按规范统一编号 | `86f347b` | `tests/test_multi_file_pawn_notation.py` |
| R18 | 诊断区分稳定通过、去重与实际提交 | `1455824` | `tests/test_diagnostics_engine_submitted.py` |
| R19 | 停止语音播报释放 Wake Lock | `098085e` | `tests/test_voice_wake_lock.py` |

## 7. 系统冒烟与脚本式专项

### 7.1 `test_system.py`（独立脚本，8 项）

运行 `python test_system.py` 时按模块导入、目录/文件、类与路由、依赖版本依次检查并输出摘要：

| 系统测试函数 | 用途 |
|---|---|
| `test_imports` | 导入核心模块，确认运行依赖可用。 |
| `test_directory_structure` | 检查关键目录与文件（配置、模型、模板、脚本等）存在。 |
| `test_chess_analyzer` | 检查分析器类、公开方法、棋子映射等结构可用。 |
| `test_stream_processor` | 检查视频流/截图相关类与便捷函数存在。 |
| `test_tunnel_service` | 检查 ngrok/frp 隧道类与工厂函数存在。 |
| `test_web_app` | 检查 Flask 应用、SocketIO 以及 /、/login、/settings、/logout 路由存在。 |
| `test_dependencies` | 检查 Python、OpenCV、NumPy 版本满足运行要求。 |
| `test_main_program` | 检查 main.py 与 XiangqiAnalyzerService 存在。 |

### 7.2 默认排除的脚本式检查

| 脚本 | 用途 | 运行方式 |
|---|---|---|
| `tests/test_debug.py` | 通用调试工具：检测/配置/日志/依赖等诊断输出，可交互调试 | `python tests/test_debug.py [--interactive]` |
| `tests/test_pikafish.py` | 使用真实 Pikafish 可执行文件检查路径、权限和实际走法 | `python tests/test_pikafish.py <引擎路径>` |


### 7.3 可选条件

- `tests/test_auto_side_e2e.py`：只有 `Chinese_Chess_Recognition/examples/demo002.png`、姿态模型和分类模型存在时运行，否则整体 skip；它使用真实检测器但用桩引擎，不要求真实 Pikafish。
- `test_image_io.py` 的两个 HEIC 用例：未安装 `pillow-heif` 时 skip。
- `test_voice_wake_lock.py`：Node 不可用时 skip；有 Node 时运行真实页面脚本 + 假 Wake Lock。
- `test_replay_scripts.py::test_extract_video_frames`：当前环境无法创建测试视频（VideoWriter 不可用）时 skip。


## 8. 维护约定

1. 新功能/缺陷修复先加回归用例，再在提交说明中写清测试验证结果；涉及竞态时优先用事件/队列构造确定性时序。
2. 测试文件按功能域命名，尽量靠近被测模块；新增文件时同时加入本文第 5 节对应分类并在 PR/issue 中说明。
3. 更新测试数量时以 `python -m pytest --collect-only -q` 的实际收集结果为准（记得保留 `pytest.ini` 对两个脚本式文件的忽略）；同步检查 README、QUICK_START、TROUBLESHOOTING、USER_GUIDE 中的数字。
4. 不要提交临时回放数据、真实用户配置、用户文件、报告 JSON 或引擎二进制；使用 `tmp_path` 或 `.gitignore` 覆盖的目录。


## 9. 当前缺口与后续补测建议

以下为建议项，不代表当前套件已覆盖；它们与第 5 节的现有用例区分开记录，便于下一阶段安排：

- **真实引擎/模型端到端**：默认套件使用假进程和桩检测；可增加显式环境变量开关的 `Pikafish + ONNX` 端到端用例（真实开局、悔棋/换局、GPU/CPU provider）。
- **浏览器 DOM/真实移动端**：`test_voice_wake_lock.py` 在 Node 中验证脚本事件与锁对象，尚未覆盖真实浏览器点击、语音权限弹窗、蓝牙音频路由与屏幕实际常亮；可用 Playwright/真机人工验收补充。
- **真实视频流/模拟器**：已加入监控脚本、统一指标和 RTMP 分段录制/回放/失败帧脚本（`scripts/monitor/monitor.py`、`scripts/rtmp/`），T04 已用真实眼镜流完成一轮本地录制与失败帧排查；默认 pytest 仍用假帧/假视频验证地址切换、重建、报告计数与重试逻辑，长时间真实 RTMP 稳定性与自动断线重连集成测试仍属后续加固。
- **自动下棋真实窗口**：自动下棋的坐标和回合逻辑通过假窗口/注入 clicker 验证；已在真实 MuMu 上做过手工观察（点击前复核、新局复位、MuMu IPC 等），但鼠标、DPI 缩放、窗口焦点和点击生效时延的自动化端到端验收仍待补强。
- **性能回归**：已有回放 runner 与阶段耗时/计数输出，但未设置硬件相关的 CI 性能阈值；建议固定硬件和回放集，对 `--realtime` 的 `detect_ms`/`engine_ms`/跳过率做趋势对比。
- **覆盖率与静态质量**：未配置 pytest-cov/ruff 门禁；可先引入 `pytest-cov` 生成报告，重点关注实时循环、异常分支和浏览器脚本的遗漏路径。
- **真实硬件/长稳测试**：长时运行（数小时）内存/线程/引擎重启、多个并发上传、手机浏览器后台切换与 Wake Lock 自动恢复，适合作为发布前人工/soak 测试补充。
