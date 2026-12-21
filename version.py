# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.4.2"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.4.2 更新内容
- **修复 Windows 桌面端 `pythonnet` / `clr_loader` 加载拦截（`packaging/scripts/build_desktop.py`, `floe_app.py`）**：Windows 构建在 `Floe.exe` 同级自动生成开启 `<loadFromRemoteSources enabled="true" />` 的 `Floe.exe.config`；启动桌面窗口前自动清理 `pythonnet` / `clr_loader` / `webview` 等目录下 DLL/PYD/EXE 的 `:Zone.Identifier` 互联网下载标记。
- **补齐 PyInstaller 显式依赖收集与 CI 构建校验（`packaging/pyinstaller/floe.spec`, `.github/workflows/release-floe.yml`）**：Windows 打包显式 `collect_all` 收集 `pythonnet`、`clr_loader` 与 `webview` 运行时及动态库；CI 与本地 Windows 构建强制校验 `Floe.exe.config` 与 `Python.Runtime.dll` 存在，杜绝产出残缺包。
- **桌面窗口引擎启动失败自动降级浏览器模式（`floe_app.py`）**：将 `webview.create_window()` 与 `webview.start()` 纳入异常兜底，遇到 `.NET`/WebView2 初始化失败时不再弹窗闪退，而是平滑切换为系统浏览器模式并保留系统托盘入口与后台服务；新增 3 项回归测试。"""

RELEASE_CHANGELOG_EN = """### Floe v2.4.2 Release Highlights
- **Fix Windows `pythonnet` / `clr_loader` Assembly Blocking (`packaging/scripts/build_desktop.py`, `floe_app.py`)**: Generates `Floe.exe.config` with `<loadFromRemoteSources enabled="true" />` next to `Floe.exe` and clears `:Zone.Identifier` Mark-of-the-Web streams on `pythonnet`, `clr_loader`, and `webview` binaries before launching the desktop window.
- **Explicit PyInstaller Collection & CI Verification (`packaging/pyinstaller/floe.spec`, `.github/workflows/release-floe.yml`)**: Explicitly runs `collect_all` for `pythonnet`, `clr_loader`, and `webview` on Windows builds and verifies `Floe.exe.config` plus `Python.Runtime.dll` before publishing.
- **Graceful Browser Fallback on Desktop Engine Failure (`floe_app.py`)**: Wraps `webview.create_window()` and `webview.start()` so `.NET`/WebView2 initialization failures automatically fall back to system browser mode without crashing or rebinding the local server port; adds 3 regression tests."""
