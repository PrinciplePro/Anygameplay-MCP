Ran check virtual desktop and Cypher window vs client center
Used tool: exit_plan_mode
Edited vision.py
Edited win32_api.py
Created presence.py
Created debug_html.py
Created montage.py
Created timeline.py
Edited server.py
Edited cli.py
Created test_timeline.py
Created test_montage.py
Created test_presence.py
Created test_debug_html.py
Edited test_server_surface.py
Ran run Phase 2 tests, CLI checks, and Raw Input self-test
Ran final git status check

Phase 2 已全部施工并通过离线单测、CLI 检查及无损 Raw Input `hDevice == 0` 自测（**未执行 `git commit`**，等你实机验收后提交）。

### 一、交付与护栏落实
* **`18px` Y 轴差异核对**：已实测 `window_rect=(0, 0, 3846, 2200)`（窗口中心 `(1923, 1100)`）、`client_box=(3, 37, 3840, 2160)`（客户区中心 `(1923, 1117)`，标题栏高 `37px`）；Unity 锁定光标会居中到**窗口外框中心**，导致比客户区中心偏上约 `18.5px`（`37/2`），**`GetClientRect`/`SendInput` 映射本身零偏移**。
* [vision.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/vision.py)：抽出 `encode_compressed_image`；即使 `GAME_PILOT_INLINE_IMAGE=0`，磁盘 `image_path`（`latest_view.webp` / `latest_crop.webp`）与 `montage_path` 也均为轻量 WebP（≤ 1280px），而 `latest_raw.png` 保持无损 PNG 供 `from_last_raw` 放大。
* [win32_api.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/win32_api.py)：`hkl` 为中文布局且 `ime_open == false` 降级为 `NON_ENGLISH_LAYOUT_SOFT`（`severity: "info"`，提示微软拼音 `Shift` 易误切中文，建议纯 US-ENG）；`ime_open == true` 保持强告警 `NON_ENGLISH_IME`。
* [timeline.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/timeline.py)：`game_play` 双模式引擎（顺序行 DSL + 严格并行 JSON Timeline，`ups-before-downs` 同毫秒批处理、`look` 整数增量守恒、默认静态拒绝未闭合 `down` 并提供 `auto_release_dangling=True`），使用 `time.perf_counter()` + `winmm.timeBeginPeriod(1)`（`finally` 配对 `timeEndPeriod(1)`）+ ≤ 2ms 自旋等待；**不覆盖 `game_snap` 的 `capture_id` 点击帧**。
* [montage.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/montage.py)：`FrameSampler` 线程内独立创建并关闭 `mss.mss()`，4K 抓帧后立刻缩略至 `tile_width=360`、上限 `16` 格；纯 Pillow 合成带 `#N +X.XXs` 时间戳的 WebP 拼图，无 `ffmpeg` 时优雅降级。
* [presence.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/presence.py)：隐藏 `HWND_MESSAGE` 窗口 + 独立消息泵线程 + `RIDEV_INPUTSINK`（零 `WH_*_LL` 钩子），滑窗累计死区 `≥ 25px`（默认 `window_s=0.35s`）、忽略 `RI_KEY_BREAK` 与 `120ms` 启动宽限。
* [debug_html.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/debug_html.py)：未设 `GAME_PILOT_DEBUG_HTML_DIR` 时零文件写入；开启后仅嵌入压缩 WebP 缩略图。
* [server.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/server.py) / [cli.py](file:///d:/My%20Coding/Anygameplay%20MCP/game_pilot/cli.py)：收敛为 **6 工具**（`game_target` / `game_snap` / `game_act` / `game_play` / `game_record` / `game_stop`），`game_act` 与 `game_play` 自动接入 Raw Input 物理接管中止；CLI 新增 `play` 与 `record`。
* 新增测试：[test_timeline.py](file:///d:/My%20Coding/Anygameplay%20MCP/tests/test_timeline.py)、[test_montage.py](file:///d:/My%20Coding/Anygameplay%20MCP/tests/test_montage.py)、[test_presence.py](file:///d:/My%20Coding/Anygameplay%20MCP/tests/test_presence.py)、[test_debug_html.py](file:///d:/My%20Coding/Anygameplay%20MCP/tests/test_debug_html.py)，并更新 [test_server_surface.py](file:///d:/My%20Coding/Anygameplay%20MCP/tests/test_server_surface.py)。

---

### 二、验证结果
* **`unittest`**：`37/37 OK`（0.390s）。
* **CLI 帮助检查**：`game_pilot.py --help` / `play --help` / `record --help` 均退出 `0`。
* **无损 Raw Input `hDevice == 0` 实机自测**：
  ```text
  monitor_started: True start_error: None
  synthetic_count: 1          # 注入的 F24 key-up (hDevice == 0)，未被误判
  physical_count: 33          # 刚好捕获到测试期间物理鼠标移动，成功分离
  triggered_reason: Physical mouse movement detected (30.2px >= 25px deadzone). Aborted and released inputs.
  ```
  `SendInput` 与真实硬件事件已被干净区分（稍后真机验收 `game_play` 时顺便确认相对鼠标 `look` 注入也不会误触中止）。

---

### 三、变更文件（待你验收后 commit）
* 修改：`game_pilot/{cli,server,vision,win32_api}.py`, `tests/test_server_surface.py`
* 新增：`game_pilot/{debug_html,montage,presence,timeline}.py`, `tests/test_{debug_html,montage,presence,timeline}.py`
* 未改动保留：`Proposal.md`

---

### 四、Phase 2 实机验收建议
1. 把 `mcp_config.json` 中 `GAME_PILOT_INLINE_IMAGE` 改为 `"0"` 并重启 `game-pilot` MCP（加载新增的 `game_play` / `game_record`）。
2. 通知我后我可直接在《Cypher》上逐项跑通：
   * `game_snap`（确认纯路径返回轻量 `.webp`，`latest_raw.png` 无损）
   * 移动窗口后用旧 `capture_id` 触发 `FRAME_GEOMETRY_CHANGED`
   * `game_type` 大写/符号/密码输入
   * `game_play`（DSL 与并行 JSON Timeline 各一次，核验 `look` 不误触发 `presence` 且生成清晰的带时间戳 Montage）
   * `game_record(seconds=2.0)` 纯观察录帧
   * 物理挪动鼠标触发 `USER_TAKEOVER` 立刻中止并释放按键

全部通过后我再执行 Phase 2 的 `git commit`。