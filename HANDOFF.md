# HANDOFF.md

## 历史总账
- Phase 1（`17b884b`，已推送 `origin/main`）：完成 `game_pilot/` 模块化拆分、`Per-Monitor-V2` DPI、UIPI/IME/遮挡/黑屏诊断、`capture_id`+几何漂移校验、命名 `viewport`、无损 `latest_raw.png` 与 `mcp 2.x` 适配；17/17 单测与《Cypher》4K 150% DPI 实机通过。
- Phase 2（`62bafb4`，已推送 `origin/main`）：完成 `game_play` 双模式时间轴、纯 Pillow Montage、`game_record`、Raw Input (`WM_INPUT`) 物理接管急停与可选 HTML 回放，收敛为 6 工具；37/37 离线单测与《Cypher》6/6 真机验收全绿。

## 本次已完成项与核心文件
- 新增极简 AI 引导文档：`AGENTS.md`（规则/红线/命令/地图）、`CONTEXT_MAP.md`（6 工具/DSL/14 环境变量/错误码索引）、`HANDOFF.md`（本文）
- 对应已落盘核心文件：
  - 入口与配置：`game_pilot.py`、`pyproject.toml`、`.gitignore`
  - 引擎：`game_pilot/{__init__,errors,keys,win32_api,input_engine,capture,vision,montage,timeline,presence,debug_html,server,cli}.py`
  - 测试：`tests/test_{keys,vision,timeline,montage,presence,debug_html,server_surface}.py`

## 关键决策与排错线索
- 架构取舍：单进程直连 + 提权检测，暂缓双进程 Daemon、`game_session` 与 `vgamepad`（`register_release_hook` 已预留）
- 宿主读图：Antigravity 会将 Inline `ImageContent` 转存为本地 `.webp`，推荐 `GAME_PILOT_INLINE_IMAGE=0` 直接 `read_file` 轻量 `latest_view.webp`（`13KB` vs `latest_raw.png` `1.69MB`）
- 150% DPI 光标核对：此前点击中心 Y 差 `18px` 实为 Unity `CursorLockMode.Locked` 居中到 `window_rect`（标题栏 `37px/2`），非 DPI/SendInput 偏移
- Raw Input 实测：本机 `SendInput`（含 `look` 与 `click`）均为 `hDevice == 0` 零误触；物理鼠标移动 `29.1px >= 25px` 立即触发 `USER_TAKEOVER`，随后 `game_stop` 返回 `released_keys: 0`
- 工具刷新：增删改 MCP 工具后须在宿主断开重连 `game-pilot`，否则仍沿用旧缓存 schema
- IME 提示：微软拼音英文子模式（`hkl=0x08040804`, `ime_open=false`）已降级为 `NON_ENGLISH_LAYOUT_SOFT` (`info`)，仅 `ime_open=true` 强告警

## 下一步明确待办（均可选，当前可直接开玩）
- 按需提交并推送本次新增的 `AGENTS.md` / `CONTEXT_MAP.md` / `HANDOFF.md`
- 按需补充面向人类的 `README.md`；确认 `Proposal.md`（已随 `62bafb4` 推送）是否需要移出远端
- 如需 MP4 导出：安装 `ffmpeg`（`winget install Gyan.FFmpeg`）后调用时传 `save_mp4=True`
- 如需手柄游戏：基于 `input_engine.register_release_hook` 接入可选 `vgamepad` 模块
- 回归验证命令：`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`
