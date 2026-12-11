# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.4.0"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.4.0 更新内容
- **跨平台应用内自动更新与渠道识别（`updater.py`, `api/settings.py`, `templates/index.html`）**：支持 macOS `.app`、Windows `.zip`、Linux `.AppImage`、npm CLI、Homebrew Cask 与源码态自动识别；采用官方源或双独立镜像 SHA256 交叉校验、CPU 架构二进制头核验（含 Rosetta 2 自动纠偏为原生 `arm64`）、按 `job_id` 隔离下载取消及独立守护脚本平滑重启，支持「忽略此版本」与国内镜像加速。
- **全链路安全、并发与子进程超时加固（`app_paths.py`, `api/*`, `data_collector.py`, `templates/index.html`）**：以 AST 字面量安全解析替代 `exec()` / `eval()`，结合线程锁、原子写入及损坏配置 `.corrupt.*.bak` 自动备份；单步脚本执行启用白名单无 shell 调用并补齐子进程树超时回收；前端新增离线 `DOMParser` HTML 净化器（`sanitizeHtml` / `safeMd`）消除 Markdown 渲染 XSS 隐患，同步优化 `i18n` 增量 DOM 监听性能。
- **核心架构精简与隐藏缺陷修复（`llm_client.py`, `Process/base_analyzer.py`, `collector_utils.py`, `utils.py`, `check_data_updates.py`）**：完整分析流水线改由 `check_data_updates.py --mode all --ensure-companions` 门禁消除 13 步重复采集；统一收敛 16 处 LLM 调用、结构化分析器基类与增量 CSV 工具；修复无 TA-Lib 纯 Python 路径 ADX 计算崩溃、Tushare 连接池单例复用、AI 模式切换 `fallback_models` 恢复、15m 行情断网缓存回退及多处空表/零分母边界异常；回归测试扩充至 398 项。"""

RELEASE_CHANGELOG_EN = """### Floe v2.4.0 Release Highlights
- **Cross-Platform In-App Auto-Updater (`updater.py`, `api/settings.py`, `templates/index.html`)**: Automatically detects macOS `.app`, Windows `.zip`, Linux `.AppImage`, npm CLI, Homebrew Cask, and source installs; verifies releases via official or dual-mirror cross-checked SHA256 digests and native executable binary headers (with Rosetta 2 auto-correction to `arm64`), isolates per-`job_id` cancellation, restarts cleanly via an external helper script, and supports skipping versions and mirror acceleration.
- **End-to-End Security, Concurrency & Subprocess Hardening (`app_paths.py`, `api/*`, `data_collector.py`, `templates/index.html`)**: Replaces `exec()` / `eval()` with AST literal parsing (`parse_python_literal_assignment`) backed by thread locks, atomic writes, and `.corrupt.*.bak` backups; enforces an allowlisted shell-free runner for single-step tools and process-tree timeout cleanup; adds an offline `DOMParser` HTML sanitizer (`sanitizeHtml` / `safeMd`) against Markdown XSS plus incremental `i18n` mutation observation.
- **Architecture Consolidation & Edge-Case Fixes (`llm_client.py`, `Process/base_analyzer.py`, `collector_utils.py`, `utils.py`, `check_data_updates.py`)**: Deduplicates full-analysis collection behind `check_data_updates.py --mode all --ensure-companions`; centralizes 16 LLM call sites, 4 `Process/` analyzer bases, and atomic CSV dedup helpers; fixes pure-Python ADX calculation, Tushare pool reuse, `fallback_models` restoration, 15m offline fallback, exchange margin error propagation, and zero-division guards; expands the test suite to 398 tests."""
