# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.3.1"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.3.1 更新内容
- **前复权日线停牌零值伪 K 线过滤（`data_hub/providers/`, `data_collector.py`）**：统一在四大前复权日线数据源（新浪、东方财富、腾讯、Tushare）及采集出口剔除停牌期间无成交且 OHLC 含零值的占位记录，解决部分曾停牌股票在选股计算技术指标落盘校验时触发退出码 1 失败的问题（有成交的真实异常价格仍严格拦截）。
- **本地历史行情自动自愈与增量写入前校验（`data_collector.py`）**：增量更新时若检测到本地历史文件遗留停牌零值占位行，自动备份原文件至 `backup/qfq/` 并原子清理修复；新增行情写入前强制执行完整性校验，杜绝异常记录污染本地数据。
- **批筛指标计算失败原因透传（`stocks_filter/batch_backtest_filter.py`）**：单股技术指标计算失败时附带子进程错误尾部摘要，便于在选股降级提示中直接定位具体原因。"""

RELEASE_CHANGELOG_EN = """### Floe v2.3.1 Release Highlights
- **Suspended Zero-Price Placeholder Bar Filtering (`data_hub/providers/`, `data_collector.py`)**: Automatically strips zero-volume non-positive OHLC placeholder bars returned during trading halts across all 4 forward-adjusted daily providers (Sina, EastMoney, Tencent, Tushare), preventing indicator provenance checks from failing with exit code 1 while preserving strict validation against genuine price corruption.
- **Legacy Local QFQ Self-Healing & Pre-Append Validation (`data_collector.py`)**: Incremental updates now automatically back up and atomically clean legacy local QFQ files containing suspended zero-price placeholder rows, and validate newly fetched rows before appending.
- **Actionable Batch Screening Indicator Error Details (`stocks_filter/batch_backtest_filter.py`)**: Surfaces subprocess error tails when single-stock indicator calculation fails during market screening."""
