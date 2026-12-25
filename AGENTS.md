# AGENTS.md

## 1. 目标与边界
- 通用 Windows 单机游戏 MCP / CLI 控制器（`game-pilot`），零配置动态绑定目标窗口
- 仅限本地单机 / 无内核反作弊游戏；严禁修改游戏内存、存档或客户端文件
- 单进程直连 + Token 提权/UIPI 检测提示；不做双进程提权 Daemon，暂缓 `game_session` 与 `vgamepad`
- 详细工具签名、参数、环境变量与错误码见 [CONTEXT_MAP.md](CONTEXT_MAP.md)；当前进度与排错线索见 [HANDOFF.md](HANDOFF.md)

## 2. 运行环境
- OS：Windows 10/11 x64（多屏 + Per-Monitor-V2 DPI 感知）
- 唯一推荐解释器：`.\.venv\Scripts\python.exe`（Python 3.12.16，`uv` 管理）
- 核心依赖：`mcp 2.4.1`、`mss 10.2.0`、`pillow 13.0.0`、`pywin32 312`
- 勿用系统 `python`（Store 占位符）或 `py`（Python 3.15，缺少部分预编译轮子）
- `ffmpeg` 可选（未装时 `game_record`/`game_play` 自动优雅降级为纯 Pillow WebP Montage）

## 3. 核心文件路径地图
- `game_pilot.py` — 根目录薄兼容入口（CLI + MCP）
- `pyproject.toml` — 包元数据、脚本入口与可选 extras（`dxcam`/`wgc`/`gamepad`）
- `game_pilot/__init__.py` — Windows 校验与 `Per-Monitor-V2` DPI 初始化
- `game_pilot/errors.py` — 结构化 `PilotError`（`.code` / `.details` / `to_dict()`）
- `game_pilot/keys.py` — US 布局 ScanCode 映射、扩展键标志、侧键 `x1`/`x2`
- `game_pilot/win32_api.py` — 64-bit ctypes、窗口发现、前台锁、UIPI 提权、IME 检测、遮挡检测、`PrintWindow`、`register_abort_hook`
- `game_pilot/input_engine.py` — `SendInput` 批量注入、平滑相对 `look`、批处理 `run_actions`、`release_all`、`register_release_hook`
- `game_pilot/capture.py` — `mss` 优先抓屏、黑屏/遮挡 `PrintWindow` 兜底与健康诊断
- `game_pilot/vision.py` — `capture_id` 缓存、几何漂移拦截、命名 `viewport`、无损 `latest_raw.png`、网格与 WebP/JPEG 压缩
- `game_pilot/montage.py` — 线程内独立 `mss` 采样器、纯 Pillow 时间戳 Montage 与可选 MP4 导出
- `game_pilot/timeline.py` — `game_play` 双模式引擎（顺序行 DSL + 严格并行 JSON Timeline）与 1ms 定时器
- `game_pilot/presence.py` — 隐藏 `HWND_MESSAGE` 窗口 + Raw Input (`WM_INPUT`) 物理接管检测
- `game_pilot/debug_html.py` — 可选 HTML 会话回放（未设环境变量时零写入）
- `game_pilot/server.py` — 6 工具 MCP 服务端（优先 `mcp 2.x` `MCPServer`，兼容 `1.x` `FastMCP`）
- `game_pilot/cli.py` — CLI 全子命令入口（`list`/`info`/`snap`/`look`/`move`/`key`/`click`/`drag`/`scroll`/`type`/`seq`/`play`/`record`/`release`/`mcp`）
- `tests/` — 离线 `unittest`：`test_{keys,vision,timeline,montage,presence,debug_html,server_surface}.py`

## 4. 构建与验证命令
- 离线单测：`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`
- CLI 冒烟：`.\.venv\Scripts\python.exe game_pilot.py --help` / `list` / `--target <exe> info`
- 子命令检查：`.\.venv\Scripts\python.exe game_pilot.py play --help` / `record --help`
- 实机验收（须用户确认目标就绪）：`game_target(bind)` → `game_snap` → `game_act` / `game_play` / `game_record` / `game_stop`

## 5. 专业反驳条款
- 遇到破坏安全锁、引入全局低级钩子、违背单机边界、过度设计（如未确认即加提权 Daemon/常驻租约线程）或与实测冲突的指令，必须先列出技术风险与替代方案并请用户拍板，禁止盲从硬写
- 禁止编造实机视觉结论：宿主未内联渲染 `ImageContent` 时必须如实告知，并通过 `read_file` 读取落盘压缩图核验

## 6. 避坑红线（硬约束）
- 严禁 `WH_MOUSE_LL` / `WH_KEYBOARD_LL` 低级钩子；物理接管必须走隐藏 `HWND_MESSAGE` 窗口 + Raw Input（`WM_INPUT` + `RIDEV_INPUTSINK`），仅 `hDevice != 0` 视为物理输入，带滑窗鼠标死区（≥25px）、忽略 `RI_KEY_BREAK` 与启动宽限
- MCP 模式严禁向 `stdout` 打印任何日志（会破坏 JSON-RPC）
- 导入阶段必先启用 `Per-Monitor-V2` DPI（先于一切窗口/屏幕查询）
- 所有 Win32 ctypes 调用须显式声明 64-bit `argtypes`/`restype`；`PrintWindow` 必须在 `finally` 释放 DC/HBITMAP
- IME 检测必须使用 `SendMessageTimeoutW`（50ms，`SMTO_ABORTIFHUNG`），禁止阻塞 `SendMessageW`
- 抓屏保持 `mss` 优先（勿假设 `PrintWindow` 能抓 OpenGL）；`FrameSampler` 必须在采样线程内独立创建并关闭 `mss.mss()`（严禁跨线程共享）
- 磁盘原图 `latest_raw.png` 保持无损 PNG 供 `from_last_raw` 放大；视图与 Montage 落盘为轻量 WebP（≤1280px）
- `game_play` / `game_record` 严禁覆盖 `game_snap` 的 `capture_id` 点击帧
- 任何执行/异常退出路径的 `finally` 必须成对执行 `release_all()` 与 `winmm.timeEndPeriod(1)`
- 未设 `GAME_PILOT_DEBUG_HTML_DIR` 时严禁创建任何调试目录或文件
- 增删改 MCP 工具签名后必须提醒用户在宿主重载/重连 `game-pilot`，否则宿主沿用旧缓存 schema
