# CONTEXT_MAP.md

## 1. 6 个 MCP 工具速查（`game_pilot/server.py`）
- `game_target(action="list"|"info"|"focus"|"bind"|"viewports"|"delete_viewport", target="", filter_text="", viewport_name="")` — 窗口枚举、DPI/UIPI/IME/遮挡诊断、安全切前台（已前台 no-op）、会话动态绑定、命名 Viewport 管理
- `game_snap(target="", crop_x1=0, crop_y1=0, crop_x2=1, crop_y2=1, viewport="", define_viewport="", from_last_raw=False, scale=1.0, max_width=0, grid=False, nearest=False, backend="", inline=None, inline_format="", inline_quality=0)` — 抓屏或从无损 `latest_raw.png` 放大；返回 `capture_id`、诊断、`raw_path`、`image_path`（WebP）及可选 Inline 图
- `game_act(actions_json="", op="", target="", auto_focus=False, capture_id="", scope="normalized", x=-1, y=-1, x1=-1, y1=-1, x2=-1, y2=-1, button="left", clicks=1, key="", keys="", dx=0, dy=0, steps=0, ms=0, sprint=False, text="", mode="scancode", press_enter=False, horizontal=False, after_snap=False, settle_ms=200, grid=False, inline=None)` — 单步或 ≤40 步批处理（`click`/`drag`/`scroll`/`key`/`hold`/`move`/`look`/`type`/`wait`）；带 `capture_id` 新鲜度与几何漂移校验
- `game_play(script="", timeline_json="", target="", auto_focus=False, scope="normalized", capture_id="", montage=True, fps=3.0, max_frames=12, save_mp4=False, presence_guard=None, auto_release_dangling=False, inline=None)` — 双模式执行（二选一），可选时间戳 Montage（不覆盖 `capture_id`）
- `game_record(seconds=3.0, fps=3.0, max_frames=12, target="", save_mp4=False, inline=None)` — 纯观察定时录帧（不抢前台、不发输入），输出 WebP Montage + 可选 MP4
- `game_stop()` — 立即释放全部已追踪按键、鼠标按键与扩展钩子

## 2. `game_play` 双模式速查（`game_pilot/timeline.py`）
- 顺序行 DSL（`script`，`#` 注释，和弦用 `+`）：`down <keys>` / `up <keys>`、`tap <keys> [hold_ms]`、`hold <keys> <sec>`、`bdown <btn>` / `bup <btn>`、`click|lmb|rmb|mmb [btn] [x y]`、`look <dx> <dy> [sec]`、`scroll <clicks|dir amt>`、`type <text>`、`wait <sec>`、`shot`
- 并行 JSON Timeline（`timeline_json`，数组或 `{"total_ms": N, "events": [...]}`）：支持 `down`/`up`/`tap`/`button_down`/`button_up`/`look(dx,dy,duration_ms,rate_hz)`/`click`/`scroll`/`shot`；同毫秒边打包单次 `SendInput` 且严格 `ups-before-downs`
- 静态校验：默认拒绝重复 `down`、未匹配 `up`、未闭合长按与超时（传 `auto_release_dangling=True` 可自动补释放）；`look` 整数增量严格守恒

## 3. 环境变量（14 项）
- `GAME_PILOT_TARGET`（默认 `""`）— 默认目标进程/标题/`pid:N`/`hwnd:N`（留空则零配置，靠 `bind` 动态指定）
- `GAME_PILOT_OUT_DIR`（默认 `~/.game_pilot`）— 截图、Montage 与 `viewports.json` 输出目录
- `GAME_PILOT_BACKEND`（默认 `"auto"`）— `auto` | `mss` | `printwindow` | `dxcam_winrt` | `dxcam_dxgi`
- `GAME_PILOT_INLINE_IMAGE`（默认 `"1"`）— `"0"`/`"false"` 关闭 Inline `ImageContent`（纯路径模式）
- `GAME_PILOT_INLINE_MAX_WIDTH`（默认 `1280`）— 视图与拼图最大宽度（px）
- `GAME_PILOT_INLINE_FORMAT`（默认 `"webp"`）— 压缩视图格式：`webp` | `jpeg` | `png`
- `GAME_PILOT_INLINE_QUALITY`（默认 `82`）— WebP/JPEG 压缩质量（30–100）
- `GAME_PILOT_MAX_HOLD_MS`（默认 `2500`）— `game_act` 单键最长按住毫秒
- `GAME_PILOT_MAX_LOOK`（默认 `4000`）— 单次相对 `look` 最大像素增量
- `GAME_PILOT_MAX_PLAY_MS`（默认 `15000`）— `game_play` 单次最大时长毫秒
- `GAME_PILOT_PRESENCE`（默认 `"1"`）— `"0"` 关闭 Raw Input 物理接管检测
- `GAME_PILOT_PRESENCE_DEADZONE_PX`（默认 `25`）— 物理鼠标滑窗累计死区（px）
- `GAME_PILOT_PRESENCE_GRACE_MS`（默认 `120`）— 启动宽限期（ms）
- `GAME_PILOT_DEBUG_HTML_DIR`（默认 `""`）— 非空时写入会话级 HTML 图文回放；空值零写入

## 4. 错误码与诊断告警码
- `PilotError.code`：`TARGET_NOT_FOUND`、`TARGET_MINIMIZED`、`TARGET_INVALID`、`TARGET_NOT_FOREGROUND`、`FOCUS_FAILED`、`EMERGENCY_STOP`、`USER_TAKEOVER`、`STALE_CAPTURE_ID`、`FRAME_GEOMETRY_CHANGED`、`SENDINPUT_BLOCKED_UIPI`、`SENDINPUT_FAILED`、`INVALID_DSL`、`INVALID_TIMELINE`、`INVALID_INPUT`、`CAPTURE_FAILED`
- `warnings[].code`：
  - `warning`：`TARGET_ELEVATED_UIPI_BLOCK`、`NON_ENGLISH_IME`、`TARGET_OCCLUDED`、`TARGET_OFFSCREEN`、`BLACK_FRAME`、`WINDOW_MOVED_DURING_CAPTURE`、`FRAME_IDENTICAL`
  - `info`：`NON_ENGLISH_LAYOUT_SOFT`（中文布局但 `ime_open=false`，提示微软拼音 `Shift` 易误切中文）

## 5. 预留扩展接缝
- `win32_api.register_abort_hook(fn)` — 注入自定义中止条件（当前已接 `presence.py`）
- `input_engine.register_release_hook(fn)` — 注入异常/急停归零回调（预留未来 `vgamepad` 摇杆/扳机归零）
