# MahjongCopilot 改动说明 (v0.7.0 vs 原版 v0.6.0)

本文档完整记录了本分支（`v0.7.0`）相对于原版 `MahjongCopilot v0.6.0` 的所有功能新增、体验优化、稳定性修复与安全加固。

> **隐私与合规说明**：本地模型权重（`models/*.pth`）及三麻扩展库（`libriichi3p/*`）**不包含在公开仓库中**，已通过 `.gitignore` 严格忽略，仅用于本地运行与本地打包。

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
