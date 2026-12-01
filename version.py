# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.3.0"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.3.0 更新内容
- **永久股票名称映射表（`stock_name_store.py`）**：在用户数据目录持久化维护代码与简称对应关系（支持 `.stock_names_meta.json` 7 天定期复核、ZIP 备份导入导出及测试路径隔离），统一修复北交所 `920xxx` 等新号段识别，实现新上市股自动补全、更名/ST/*ST 定期热更新以及已退市股名称永久保底（并支持 F10 资料兜底）。
- **回测与买卖台账全链路自动显名（`api/backtest.py`, `api/trading.py`, `api/watchlist.py`, `api/report_viewer.py`）**：策略回测图表卡片、预览弹窗、监控报告表格、选股追踪绩效表，以及买卖台账分股汇总（含已清仓非自选股）与单股流水自动显示真实股票简称，并支持录入代码时实时提示名称。
- **关注池极简录入与台账窄栏流水排版（`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`）**：移除关注池「名称（留空自动识别）」输入框与每行名称编辑按钮，输入代码即可自动识别；将台账左下角「单股原始流水」重排为紧凑两行式明细列表，彻底消除窄栏横向滚动条。"""

RELEASE_CHANGELOG_EN = """### Floe v2.3.0 Release Highlights
- **Persistent Stock Name Registry (`stock_name_store.py`)**: Maintains a persistent code-to-name mapping in the user data directory with 7-day periodic verification metadata, ZIP backup/restore support, and fixed `.BJ` (`920xxx`) / `.SH` / `.SZ` suffix inference—supporting newly listed stocks, ST/rename updates, and delisted stock retention with F10 fallback.
- **Automatic Stock Names Across Backtest & Trading Ledger (`api/backtest.py`, `api/trading.py`, `api/watchlist.py`, `api/report_viewer.py`)**: Automatically displays and backfills stock names in backtest chart tiles, report tables, selection tracking performance, portfolio summaries (including closed non-watchlist positions), and live 6-digit code input hints.
- **Streamlined Watchlist Input & Compact Ledger Records (`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`)**: Removed manual name input and inline edit buttons in Watchlist for one-field auto-resolution, and redesigned the bottom-left raw ledger list into a two-line compact layout without horizontal scrolling."""
