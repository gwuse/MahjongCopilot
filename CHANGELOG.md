# MahjongCopilot 改动说明

> **隐私与合规说明**：本地模型权重（`models/*.pth`）、三麻扩展库（`libriichi3p/*`）、浏览器登录态（`browser_data/`）、复盘牌谱（`replays/`）及本地配置（`settings.json`）**均不包含在公开仓库中**，已通过 `.gitignore` 严格忽略，仅用于本地运行与本地打包。

---

## v0.8.3 更新说明

* **物理鼠标避让与坐标同步机制**（`game/browser.py`、`game/cursor.py`）：
  * 通过合成事件短滑窗（`2s` / `±3px` 容差）配合页面被动监听（`{capture: true, passive: true}`），精准识别真实物理鼠标在游戏窗口内的移动、点击与滚轮活动，页面重载或切标签页后自动重建监听；
  * 检测到物理鼠标活动后立即递增 `cursor_gen` 打断空闲游移并暂停 `IdleCursorActor` `3.5s`（移出窗口 `mouseleave` 后冷却收敛至 `1.2s`），同时将内部虚拟光标 `_mouse_pos` 同步到物理光标位置，杜绝双鼠标来回乒乓瞬移；
  * 虚拟鼠标可视化层在物理避让期间以淡紫色 `#B388FF` 静默跟随（不绘制机器人绿线尾迹），全量 **71 项**单元测试全部通过。

---

## v0.8.2 更新说明

* **拟人化鼠标轨迹引擎与连续光标**（`game/cursor.py`、`game/browser.py`、`game/automation.py`）：
  * 新增纯 Python 拟人运动学模块，采用非对称 Minimum-Jerk 速度曲线（快启慢收）、自然腕部弧度、Ornstein-Uhlenbeck 相关微颤、长距离概率轻微过冲回拉、8ms 采样步进与 Windows 粗粒度时钟补偿，并全程追踪真实虚拟光标位置 `_mouse_pos`；
  * 废除全屏 `±0.5` 三次乱跳折线，手牌与按钮落点升级为截断二维高斯分布，悬停/按住时长改为右偏分布，点击按下期增加 $\le 1.2\text{px}$ 安全微抖；
  * 新增常驻后台分阶段空闲光标（`IdleCursorActor`）：自己回合偏向手牌区扫视，他人回合低频停靠与微漂，指数休息收敛至目标活跃占比；主动操作思考期保持空闲、移动/点击瞬间按 generation 令牌无竞争抢占，并自动从思考延迟中扣除趋近耗时；拖拽中断时 `finally` 兜底释放左键。
* **实时虚拟鼠标位置与轨迹可视化**（`game/browser.py`、`gui/settings_window.py`、`bot_manager.py`）：
  * 新增独立穿透层画布实时显示当前虚拟光标准星、650ms 渐隐轨迹尾迹与点击扩散波纹（空闲蓝青 / 主动翠绿 / 按下琥珀橙），截图识别期间自动隐藏不影响模板匹配；支持在设置页随时开关（默认开启）。
* **修复段位场选房页悬停缩放卡死**（`game/img_proc.py`）：
  * 为 `RANKED_LEVELS` / `RANKED_MODES` 预生成 1.07× 悬停缩放模板变体并加入低色差二级兜底，解决点击「段位场」后光标悬停在「铜之间」触发按钮放大导致反复识别 `UNKNOWN` 卡住的问题；同时新增顶左对齐视口纯色留白裁剪。
* **消除 Chromium 密钥提示条与底部黑边**（`game/browser.py`）：
  * 启动 Chromium 自动注入 `GOOGLE_API_KEY="no"` 等环境变量屏蔽顶部“缺少 Google API 密钥”横幅；
  * 改用 `no_viewport=True` 配合 CDP `Browser.setWindowBounds` 精确拟合标题栏/地址栏开销并自动将普通窗口贴合为严格 16:9，同步自适应 HUD/鼠标叠加画布与相对初始 DPI 的缩放检测，消除底部黑边及 125%/150% 高分屏误报缩放异常。
* **单元测试扩展**：新增 `tests/test_cursor.py`，全量 **70 项**单元测试全部通过。

---

## v0.8.1 更新说明

* **AI 教练评分体系升级为价值偏差 $\Delta Q$**（`game/coach.py`）：
  * 优先直接读取模型原始 `q_values` 计算每手价值偏差 $\Delta Q = Q^* - Q_{\text{player}}$（无原始 Q 值时自动回退至 $\ln(p^* / p)$），并生成 **0～100 分 AI 评分**与**均偏 $\Delta Q$**；
  * 将失误分级细化为 **`[恶手]`**（$\Delta Q \ge 1.8$ 且 $p \le 15\%$）、**`[微瑕]`**（$\Delta Q \ge 0.8$）与 **`[分歧]`**，复盘摘要按 $\Delta Q$ 从大到小排序，避免小落差高熵分歧排在真正大恶手前面；
  * 状态栏与 HUD 同步展示 `AI评分 | 一致率 | 恶手数` 及最近恶手的 `ΔQ`。
* **消除 Windows 下 Chrome `--no-sandbox` 提示条**（`game/browser.py`）：Windows 桌面端启动 Chromium 不再传递 `--no-sandbox`（仅保留在 Linux root 容器下启用），彻底消除顶部黄色安全警告横幅并恢复完整浏览器沙盒保护。
* **本地调试日志全面脱敏**（`bot_manager.py`、`mitm.py`）：新增 `redact_sensitive_data()`，自动屏蔽 `oauth2Check` / `oauth2Login` / `authGame` 请求包与 Aliyun 上报日志中的 `accessToken`、`token`、`randomKey`、`device_id` 等敏感字段，防止分享本地 `.log` 文件时泄露凭据。
* **单元测试扩展**：`tests/test_core.py` 新增 $\Delta Q$ 评分/分级排序与日志脱敏测试，全量 **43 项**单元测试通过。

---

## v0.8.0 更新说明

### 1. 性能、稳定性与并发修复
* **消除 GUI 50ms 轮询卡顿**：
  * 重构 `common/mj_analyzer.py` 的标准向听算法为**分花色独立求解 + 递归后缀 `@lru_cache` 记忆化**，清一色 4 次牌效计算由 `4.2s` 降至 `6.8ms`（热缓存 `1.6ms`），提速 600 倍以上；
  * 新增 `build_annotated_guide()` 缓存层，GUI 与浏览器 HUD 共享结果，同一局面每 50ms 轮询零重复计算。
* **解除推理/网络期间 GUI 锁死**：缩窄 `GameState._lock` 仅保护内存状态读写，在 `bot.init_bot()`、`react()`、`react_batch()` 及局末写盘期间释放锁，解决模型推理/MJAPI 重试时界面假死及“计算中/同步中”无法显示的问题。
* **修复浏览器启动偶发识别不到**：`MitmController.start()` 同步设置 `proxy_str` 并新增 `wait_ready()` 等待本地代理端口就绪后再拉起 Chromium；复用持久上下文默认页 `pages[0]`、忽略导航期瞬时异常不杀监控线程、支持接管存活标签页及刷新覆盖旧 `lobby_flow_id`。

### 2. 视觉识别、大厅状态机与自动化升级
* **16:9 内容区裁剪 + 局部 ROI 粗到精滑窗匹配**（`game/img_proc.py`、`resources/roi/*.png`）：新增 11 张轻量局部按钮/饰件模板，通过灰度 NCC + 色差 MAD + `±2.5%` 滑窗容错，兼容 125%/150% HiDPI 窗口帧偏差与 16:10/21:9 黑边，且抗换肤/活动背景干扰。
* **大厅与结算闭环多状态机**（`game/automation.py`）：单张截图同时识别主界面、段位场次、模式选择、匹配中、终局金色确认、点数蓝色确认、获得奖励弹窗、设置/活动弹窗以及寻觅/商店二级页返回箭头，实现闭环校验点击与误入弹窗/商店自动自愈。
* **点击位置安全随机偏移**：在手牌、鸣牌按钮及大厅按钮安全盒内施加随机落点偏移（保持原鼠标移动轨迹不变）。
* **拟人化延迟与风控护栏**：
  * 引入基于决策熵 + Logit-Normal 右偏分布的思考延迟，并调优默认延迟为 `0.4~1.2s`，立直后强制摸切与 `NONE` 过牌更利落；
  * 新增自动续局风控护栏（最大续局数、连吃末位止损、每 N 局周期长休息），`ActionStepDelay` 改为 `_stop_event.wait()` 可即时中断并清理倒计时状态；仅对正常完赛局计数。

### 3. HUD、教练统计、主界面与安全保护
* **听牌常驻与三麻规则增强**：新增 `calc_tenpai_info()`，听牌期间在 HUD 与主窗口持续显示所有听牌、实时剩余枚数（含已枯 0 枚）、振听预警（舍牌/立直/同巡振听）与牌山余枚；三麻模式正确排除 `2m~8m` 进张与万子筋/壁误判，Top-N 候选项附带牌效对比。
* **AI 教练统计修正**：立直决策新增比较宣言打牌（同步转换 `reach_dahai['meta']` 计算宣言牌概率落差），并过滤立直后无备选动作的强制摸切，避免一致率虚高；局末自动保存牌谱遵循 `enable_coach_replay` 开关。
* **主程序 UI 与设置页升级**：主界面新增模式预设/快速随机档/复盘目录/窗口置顶快捷栏、常驻听牌与余枚条、Top-3 可视化概率进度条与按花色着色手牌展示；设置窗口改为带滚动条容器并固定底部保存/取消栏，兼容 1080p@150% 屏幕。
* **防上游自动更新覆盖保护**：`updater.py` 默认拦截 `update.mjcopilot.com` 自动更新（可在设置中手动解锁），新增防降级守卫与整数元组版本号比较；打包脚本 `scripts/generate_exe.bat` 升级为自动备份并无损还原本地登录态、牌谱与配置。
* **单元测试扩展**：`tests/test_core.py` 扩展至 41 项单元测试全部通过。

---

## v0.7.0 更新说明 (vs 原版 v0.6.0)

本节记录 `v0.7.0` 相对于原版 `MahjongCopilot v0.6.0` 的基础功能新增、体验优化、稳定性修复与安全加固。

---

## 一、核心功能新增

### 1. 游戏内 HUD 全面升级
* **推荐常驻显示**：重构推荐展示逻辑（`GameState.get_display_reaction()`），推荐提示不再在切牌或他家动作后立刻消失，而是**持续显示至下一条 AI 推荐到来或本局结束**；自动化执行仍严格绑定 `get_pending_reaction()`，避免误触过期操作。
* **手牌上方概率柱与最优牌高亮**：实现了原本留空的 HUD 指示器层（`game/browser.py`、`bot_manager.py`），在每张候选手牌（含摸牌）正上方绘制概率柱状条与百分比，并以绿色发光边框高亮 AI 最优推荐牌。
* **牌效与防守信息叠加**：新增纯 Python 零依赖分析模块 `common/mj_analyzer.py`：
  * 自动计算推荐切牌后的**向听数**（支持一般形含副露、七对子、国士无双）及结合场上可见牌数扣减后的**剩余有效进张枚数**，直接叠加在推荐标题旁（如 `[听牌 进张8枚]`）。
  * 当他家立直时，实时追踪各家牌河与立直后切牌，在对应手牌上方标注彩色防守安全角标：**`现`**（现物）、**`壁`**（4 枚可见壁）、**`筋`**（筋牌）。
* **信息框排版优化**：将状态与统计信息框从左下角（原位置易遮挡最左侧手牌）移至**右上角**（`?`/设置按钮下方空白区），文字与背景框按内容宽度**靠右上对齐**，彻底避免遮挡手牌。

### 2. AI 教练与自动牌谱复盘
* 新增 `game/coach.py` 模块并接入对局状态机：
  * **实时 AI 一致率与恶手提醒**：自动对比玩家实际动作与 AI 推荐概率，实时统计本局 AI 一致率与恶手数，并在右上角 HUD 中**整局持续展示最近 5 条恶手**（暖黄色高亮）。
  * **自动保存 MJAI 牌谱与局后复盘摘要**：对局结束自动导出标准 MJAI JSONL 牌谱（`replays/<时间戳>_<模式>_seat<座位>.mjai.json`）及局后复盘报告（`*_review.txt`，含总一致率、恶手数与最大 5 个失误巡目），并在主界面显示复盘摘要。

### 3. 自动化策略与配置项增强
* **AI 选项随机化（0～5 档）重设计**：调整 `randomize_action()` 分布公式为平滑梯度：
  * `0`：严格执行 AI 最高推荐（100% 第 1 候选）；
  * `1` ～ `4`：按指数 $p = (5 - n) / 2$ 平滑过渡（`3` 档为 AI 原始概率分布，`4` 档更偏向随机）；
  * `5`：在前三手候选中**完全等概率随机**。
* **继续下一局随机倒计时**：新增 `auto_join_delay_lower` / `auto_join_delay_upper`（默认 `2.0~6.0s`），回到主界面准备续局时加入随机等待倒计时，并为大厅重试间隔增加随机抖动。
* **非 16:9 视口坐标适配**：新增 `Automation.to_client_coords()`，按 `min(w/16, h/9)` 与居中偏移换算像素坐标，兼容超宽屏及 4:3/16:10 窗口。
* **设置页与多语言补齐**：在“设置”窗口新增「手牌概率柱与防守角标」开关、「一致率/恶手与自动牌谱」开关以及「继续下一局延迟(秒)」配置，并补齐中英文多语言文案（`common/lan_str.py`）。

---

## 二、关键 Bug 修复与体验优化

| 问题 / 场景 | 原版行为 | v0.7.0 修复 |
| :--- | :--- | :--- |
| **主界面自动操作前闪烁缩小 1/3** | Windows 150% HiDPI 下 `page.screenshot()` 触发视口缩放覆写导致画面闪缩 | 改为持久 CDP 会话调用 `Page.captureScreenshot(fromSurface=True)`，并在截图瞬间临时隐藏 HUD `<canvas>`，彻底消除闪烁且不受悬浮文字干扰 |
| **自动点击点到物理鼠标位置** | 先 `move` 再延迟 `0.3~0.5s` 后无坐标 `down/up`，鼠标在窗口内时会劫持点击坐标 | `ActionStepClick` / `ActionStepMouseDown` 显式携带目标 `(x, y)`，改为 Playwright 原子 `page.mouse.click(x, y, delay)` |
| **打完一把后自动续局误点进商店** | `_end_game_iter()` 先测主菜单再盲等 `2~3s` 后点击右下角 `(14.35, 8.12)`，恰好点中主界面商店图标 | 重写为先等待再检测、点击前一瞬间二次复检主菜单；`_join_game_iter()` 倒计时后复检主菜单并增加入队冷却 |
| **HUD 推荐框无法清屏** | `_action_overlay_clear_guide()` 的 JS 立即执行函数漏掉末尾 `()` | 补全 `})();` 并改用 `json.dumps()` 安全转义所有 HUD 文本 |
| **退出或重启 MITM 报错 `Event loop is closed`** | `mitmproxy` 往 root logger 挂载的 handler 在事件循环关闭后仍触发回调 | 关闭事件循环前自动卸载对应 `MitmLogHandler`，并为应用 `LOGGER` 设置 `propagate = False` |
| **MITM 代理修改端口后无法热重启** | 跨线程直接调用 `DumpMaster.shutdown()` 导致端口未释放 | 改为 `loop.call_soon_threadsafe(dump_master.shutdown)` 并恢复热重启入口 |
| **断线重连同步慢且浪费 API 额度** | `ms_sync_game()` 逐条调用 `input()` 触发多次单步推理 | 累积历史事件后通过 `react_batch()` 一次性批量回放 |
| **空闲 500Hz 忙轮询耗 CPU** | `BotManager` 与 `GameBrowser` 使用 `get_nowait() + sleep(0.002)` | 改为阻塞式 `queue.get(timeout=0.05)` |
| **跨线程竞态与异常标志卡死** | `GameState` 与 `BotMjai` 无锁访问；异常时 `is_bot_calculating` / `is_ms_syncing` 不复位 | 引入 `threading.RLock`，对外返回手牌副本快照，并用 `try ... finally` 保证状态复位 |
| **析构函数发起网络请求不可靠** | `BotMjapi.__del__` 中执行 `stop_bot` / `logout` | 在 `Bot` 基类新增显式 `close()`，在切换模型与退出时主动释放 |
| **杂项逻辑缺陷** | `liqi_data_name in LiqiAction.Hule` 子串误判；`randomize_action` 空列表越界；`liqi.json` 重复读盘且未 `with` 关闭；`.lq.Route.heartbeat` 持续刷警告日志；Playwright 未设 `PLAYWRIGHT_BROWSERS_PATH=0` 找不到内置 Chromium | 全部修复，静默忽略未知 `Route` 心跳包，并新增自动检测 `.local-browsers` 逻辑 |

---

## 三、安全与工程化改进

* **本地安全加固**：
  * `mitmproxy` 显式绑定 `listen_host="127.0.0.1"`，防止局域网暴露本地代理端口；
  * `common/utils.py` 中 `sub_run_args()` 改为 `shell=False`；
  * `oauth2Login` 登录响应日志脱敏（仅记录 `accountId` 与 `flow_id`，不记录 token）；
  * `updater.py` 新增 Zip Slip 路径穿越检查、可选 `.sha256` 校验，以及非打包环境（`sys.frozen == False`）防误杀保护。
* **依赖与构建规范**：
  * `requirements.txt` 锁定 `numpy>=1.24,<2`、`protobuf>=4.21,<5`，避免与 `torch==2.2.1` 发生 ABI 冲突；
  * 新增一键启动脚本 `start.bat`（支持双击无黑框启动及 `--console` 查看实时日志）；
  * 升级 `scripts/generate_exe.bat`，打包前自动备份并保留 `dist\MahjongCopilot\libriichi3p`，自动同步 `models/` 与 `replays/`；
  * 更新应用图标（紫罗兰渐变背景 + 金色圆角边框），与原版清晰区分。
* **自动化测试**：新增 `tests/test_core.py`（28 项单元测试，覆盖协议编解码、状态机与同步、向听/进张/防守分析、AI 教练与复盘导出、原子点击与自动续局防误点、多比例坐标、随机化档位与更新器安全校验）。

---

## 四、目录与文件变更总览

* **新增文件**：`common/mj_analyzer.py`、`game/coach.py`、`tests/test_core.py`、`start.bat`、`CHANGELOG.md`
* **核心修改**：`bot_manager.py`、`game/game_state.py`、`game/browser.py`、`game/automation.py`、`gui/main_gui.py`、`gui/settings_window.py`、`bot/bot.py`、`bot/local/bot_local.py`、`bot/mjapi/bot_mjapi.py`、`mitm.py`、`liqi.py`、`updater.py`、`common/settings.py`、`common/lan_str.py`、`common/log_helper.py`、`common/utils.py`、`requirements.txt`、`scripts/generate_exe.bat`、`resources/icon.*`、`version`、`.gitignore`
