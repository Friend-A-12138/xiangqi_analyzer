# Pikafish 2027.01.01 适配与真实对局验证

> 日期：2027-01-02。本文记录本次适配的范围、开关、安全边界和验证数据。  
> **本次没有替换 D: 上的旧引擎，也没有 push 或部署；工作区里的最新官方纯引擎包见文末。**

## 1. 结论

1. 2027-01-02 17:24 那局失利的直接原因，已经用 JJ 客户端复盘核实：棋局在最后阶段形成黑车追赶红兵、双方来回循环，平台判我方（黑）负。之前程序每次只发当前 FEN，Pikafish 看不到循环过程，因此不会主动避开长捉/长将。
2. 把**完整双方走子历史**交给 Pikafish 后，新版 20270101 在最终循环局面会主动改走；不传历史、或选择允许长捉的规则模式，则继续循环。说明 Pikafish 的规则搜索本身是有效的，主要缺口在应用层输入。
3. 新增了完整历史跟踪、历史回放校验、`position ... moves` 发送、重复局面规则模式配置、Ponder（默认关闭）和变招候选评分差上限。
4. 已确认 JJ 的公开规则页面与实际自动判罚存在矛盾，**不能把 `ChineseRule` 直接当成 JJ 规则**。默认保留 Pikafish 的 `AsianRule`，并把模式做成显式配置；本次真实长捉局面中，AsianRule 和 ChineseRule 都能避免循环，尚不能据此区分二者与 JJ 的精确对应。
5. 本次不实现完整 CXA 2020 裁判模块。Pikafish + 完整历史 + 规则模式已经能改变该真实长捉循环；若后续对局仍发现带历史也漏判的棋例，再针对具体缺口补充规则，而不是预先重写全部棋例。

## 2. 完整走子历史

### 2.1 实现

新增 [src/game_history.py](../src/game_history.py)：

- 保存基准 FEN、基准走子方和双方完整 UCI 走法列表；
- 每次搜索前回放 `base_fen + moves`，要求得到的棋盘、轮到方与当前检测结果完全一致；
- 引擎命令为 `position fen <base> <w|b> - - 0 1 moves <moves...>`；
- 无法回放、轮次不一致、同一局面走子方变化、悔棋、漏帧或历史不连续时，**不发送旧历史**，把基准重置为当前 FEN；
- 新局初始局面、停止/重启/改配置、结算/阻塞界面会清理历史；
- 当前只对模拟器自动下棋路径接入完整历史。上传/手动单图/其他输入源仍保持原来的单 FEN 行为，避免在无法确认完整回合序列时误传历史。

`PikafishEngine.get_best_move()` 还会在发送前再做一次 `base_fen + moves` 回放校验；校验失败只回退当前 FEN，不会送一条错误历史。结果里返回 `history_used/history_plies/history_fallback`，供诊断使用。

### 2.2 真实输棋棋谱

从 JJ 客户端“棋谱 → 最近棋局”读取：

- 时间：2027-01-02 17:24，10 分钟场；
- 我方执黑，结果负，记录 41 回合；
- 共 81 手（红方第 41 手后黑方未再走，平台判负）；
- 第 32 回合黑车平 3 后，最后阶段形成黑车在 2/3 路、红兵在七/八路之间往返的循环。

完整 81 手已存入 `tests/test_losing_game_history.py` 做回归，并通过 [t04_measurements/jj_losing_game_20270102_1724.json](../../t04_measurements/jj_losing_game_20270102_1724.json) 保存逐手 FEN 和中文记谱。应用的历史跟踪器可以逐手复原全部 81 手，**不产生任何 discontinuity/reset**。

### 2.3 关键对照（新版 20270101，真实历史）

最终局面（红方走完 `41.兵七平八` 后轮到黑方），`Threads=1`、`Hash=64`、2000ms，各规则模式只改变 `Repetition Rule`：

| 输入 | 推荐着 | 是否继续追兵循环 |
|---|---|---|
| 不带历史，默认规则 | `c6b6` | 继续 |
| 完整历史 + AsianRule | `g5f7` | 改走 |
| 完整历史 + ChineseRule | `g5f7` | 改走 |
| 完整历史 + AllowChase | `c6b6` | 继续 |
| 完整历史 + NoJudgement | `c6b6` | 继续 |

同一局面用 `Threads=8`、`Hash=512` 时，具体着法会因搜索波动而变化（例如 AsianRule 曾选 `c6e6`、ChineseRule 曾选 `a6a5`），但结论一致：**启用重复/捉子裁决的模式会改走，AllowChase/NoJudgement 或不传历史会继续循环**。

第 36 回合（红方 `36.兵八平七` 后轮到黑方）的单线程对照：

| 输入 | 推荐着 |
|---|---|
| 不带历史 | `b6e6` |
| 完整历史 + NoJudgement | `b6c6`（与实战继续循环的黑着相同类型） |
| 完整历史 + AsianRule | `a6a5` |
| 完整历史 + ChineseRule | `b6e6` |

这组对照进一步说明：完整历史让引擎看到重复/捉子循环；规则模式决定它是否在该循环中改走。新引擎即使没有历史，搜索变化也可能碰巧选到不循环的走法，但这不是规则保证，不能代替历史输入。

原始结果：
- `t04_measurements/jj_losing_game_20270102_1724.json`
- `t04_measurements/jj_losing_game_rule_modes.json`
- `t04_measurements/jj_losing_game_cycle_scan.json`
- `t04_measurements/jj_losing_game_round36_single_thread.json`
- `t04_measurements/jj_losing_game_round36_modes_single_thread.json`

## 3. 重复局面规则模式与 JJ

### 3.1 新版引擎提供的模式

已实际运行官方 20270101 预编译包，UCI 返回：

- `Repetition Rule` 默认 `AsianRule`；
- 可选 `AsianRule`、`ChineseRule`、`SkyRule`、`ComputerRule`、`YitianRule`、`AllowChase`、`NoJudgement`；
- `Mate Threat Depth` 默认 120，范围 0–120；
- `AllowChase` 只禁长将，允许其它循环；`NoJudgement` 不做重复裁决。

GitHub 的 2026-09-06 release 与 master 源码没有这些选项；D: 当前 `dev-20260125` 也没有。要使用模式选择，必须使用经确认的官方 2027 预编译引擎，不能只更新 GitHub 子模块。

### 3.2 JJ 规则核对结果

公开资料相互矛盾：

- JJ 官方 2011 年帮助页《中国象棋规则》只列出“长将”违规，和棋包含连续 60 回合无吃子；没有写长捉。
- JJ 赛事页又写明规则“参考 99 中国象棋规则为基础，以 JJ 象棋电脑自动判罚为标准”。
- 社区帖子存在“JJ 不判长捉”的抱怨，也有“把长兑判成长捉”的视频标题。
- 本次真实对局：用户确认平台以长捉判负，客户端复盘也显示最后阶段确有车/兵往返循环。

因此：

- 不能把 JJ 简单等同于 `ChineseRule`，也不能等同完整 CXA 2020；
- 本次长捉局面中 AsianRule 与 ChineseRule 都能避免；尚不能从这一局判断 JJ 到底对应哪一种；
- 当前保守默认是 `AsianRule`，并在设置页明确提示限制。`AllowChase`、`NoJudgement` 不适合作为自动下棋默认；
- 要精确确认 JJ 模式，需要更多带平台裁决结果的长捉/长杀/一将一杀/联合捉子棋例，以及 JJ 实际判罚文案/复盘的对照。

### 3.3 应用配置

- `repetition_rule` 默认 `AsianRule`；
- 启动分析器时映射为 UCI `Repetition Rule`；旧引擎会忽略未知选项（已实测不会破坏 UCI 会话）；
- `/api/diagnostics` 与日志仍会暴露当前配置；Pikafish 的 version/支持情况需以 UCI 输出核对。

## 4. 变招候选评分差上限

`finish_analysis` 请求 `rule_variation='long_check'` 时：

- 仍先排除“继续将军且不是必胜将杀”的候选；
- 再排除相对原最佳着评分下降超过 `variation_max_score_loss` 的候选；
- 默认上限 **100 centipawn（1.00 分）**，范围 0–500；
- 候选缺少可比评分、或原最佳评分缺失时，保守拒绝该候选；
- 如果原最佳着本身符合条件，优先保留原最佳；
- 没有任何合格候选时，保留原最佳供展示并暂停自动点击，原因记为 `no_alternative_within_score_limit`。

结果 `variation` 中会包含原/选中评分、评分差、上限和每个被拒候选的原因。

## 5. Ponder（UCI 后台思考）

### 5.1 行为

- 默认关闭，配置 `ponder_enabled`；`ponder_max_seconds` 默认 10 秒（2–60，实际下限会自动不低于 think_time + 2 秒）；
- 仅模拟器自动下棋：己方点击后，若引擎返回了 `ponder_move`，且预测确实是对方的一步、完整历史也吻合，则调用 `go ponder movetime <think_time>`；
- 真实对手走子后，只有 **FEN、走子方、think_time、MultiPV 和历史指纹全部一致** 才发送 `ponderhit` 并复用结果；
- 不匹配时先 `stop` 后台搜索，再用实际局面正常搜索；预测结果绝不点击到实际局面；
- 超时自动 stop 并丢弃；
- 停止分析、改配置、新局、结算/阻塞界面会取消；
- 仍然走原有“搜索完成后重新抓帧、点击前复核”的安全检查；
- 上传/批量分析使用同一个引擎，遇到非自动下棋请求会先取消 ponder，避免交叉污染。

### 5.2 探针数据

新版引擎，Threads=1、Hash=32：

- `go ponder movetime 800`，在 500ms 时 `ponderhit`：继续到总计约 800ms 后返回 bestmove；
- 在约 1.7s 时 `ponderhit`：立即返回（后台已搜索超过 800ms）；
- 应用级探针首次等待 150ms 后认领匹配 ponder：从调用到返回约 658ms（总共约 808ms），结果带 `ponder_hit=true`；
- 改换不匹配局面：取消 ponder 后正常搜索，300ms think_time 下从调用到返回约 301ms，未复用预测结果；
- 超过 max_seconds：自动取消，`has_ponder()` 变为 false，后续正常搜索成功。

## 6. 测试

- 全量 pytest：**368 passed**（忽略 `test_debug.py`、`test_pikafish.py`，与既有基线命令一致）；
- 新增 `tests/test_game_history.py`、`tests/test_ponder.py`、`tests/test_losing_game_history.py`；
- 真实输棋棋谱 81 手逐手回放通过；
- Ponder 状态机、匹配/不匹配/取消、超时释放、匹配键、配置和 UI 均有测试；
- 评分差上限、规则模式配置、历史命令发送均有测试。

## 7. 待办与限制

- **D: 仍运行旧引擎 `dev-20260125`**，本次没有替换、没有部署、没有改 D: 配置。最新官方纯引擎包工作区位置：
  `t04_measurements/Pikafish_20270101/Pikafish-Windows-x86-64-universal.exe`，配套同目录 `pikafish.nnue`。
- Ponder 默认关闭；需要部署后用真实对局做 A/B，观察 `ponder_started`、`ponder_hits`、步进时间和 CPU/内存，再决定是否默认开启。
- 仅模拟器自动下棋路径接入完整历史；手动/上传/屏幕/RTMP路径暂未接入。
- JJ 的精确规则模式仍未被公开资料唯一确认；不要宣称 `ChineseRule` 等于 JJ 或完整 CXA 2020。
- Pikafish 规则模式/来源版本不完整统一，部署前需用目标引擎 `uci` 输出确认。
- 未实现完整 CXA 2020 棋例裁判；如后续有带历史仍漏判的明确棋例，再针对性补充。
