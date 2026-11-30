# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.2.2"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.2.2 更新内容
- **修复「15m 抢跑备选」初筛蓄势池误为空的问题（`stocks_filter/step5_front_run.py`）**：第 4 步批量筛选会将新算出的日线指标写入隔离快照目录 `data/.selection_snapshots/<run_id>/`，此前第 5 步只从主 `data/` 目录读取指标文件，导致大量初筛标的被直接跳过；现从 `final_holdings_status.json` 读取 `run_id` 优先命中快照目录指标与 `_qfq.csv` 对齐前复权，同时对截止日做精确校验（防止回退主目录时误用历史陈旧指标）。"""

RELEASE_CHANGELOG_EN = """### Floe v2.2.2 Release Highlights
- **Fixed Empty Pool in 15m Front-Run Screener (`stocks_filter/step5_front_run.py`)**: Batch filtering writes newly computed daily indicators to isolated snapshot directories under `data/.selection_snapshots/<run_id>/`, whereas the step-5 sidecar previously only checked the main `data/` directory and skipped most candidates. Step 5 now resolves `run_id` from `final_holdings_status.json` to read snapshot indicators and `_qfq.csv` first, and enforces exact as-of date matching on fallback to avoid stale indicators."""
