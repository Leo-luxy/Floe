# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.4.1"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.4.1 更新内容
- **批量回测筛选进程内直调提速（`stocks_filter/batch_backtest_filter.py`）**：将逐股行情采集、指标计算与趋势回测由每只串行拉起 3 个独立子进程改为默认进程内直调复用模块、连接池与 `data_hub` 熔断器状态（同时完整保留单测 mock 回退兼容），消除近千次冷启动开销，大幅缩短全市场选股耗时。
- **数据源分级节流与 V8 解码上下文复用（`data_collector.py`）**：复用带锁保护的 `MiniRacer` V8 解密上下文（失败自动重建重试一次），补齐新浪历史与股本接口 `timeout=20` 防挂死；`_sleep_between_fetches()` 改为按实际命中数据源分级节流（新浪 `0.8–1.5s`，东财/腾讯/Tushare `0.15–0.35s`）。
- **选股区分「无输出卡死」与「长批处理总超时」（`api/stock_selection.py`）**：`run_command_with_output` 新增 `idle_timeout_seconds`（默认连续 300 秒无任何输出判定疑似卡死并终止进程树返回 `124`），而持续有进度输出的 `batch_backtest_filter.py` 默认总超时放宽至 `7200` 秒（2 小时），避免大批量正常跑批在收尾前被误杀；新增 3 项回归验证。"""

RELEASE_CHANGELOG_EN = """### Floe v2.4.1 Release Highlights
- **In-Process Batch Screening Execution (`stocks_filter/batch_backtest_filter.py`)**: Executes per-stock market updates, indicator calculation, and trend backtesting directly in-process by default—reusing loaded modules, HTTP pools, and `data_hub` circuit-breaker states while preserving mock-based subprocess fallbacks—eliminating hundreds of cold starts during large screening batches.
- **Source-Aware Rate Limiting & V8 Decoder Reuse (`data_collector.py`)**: Reuses a thread-safe `MiniRacer` V8 context (with one automatic reset-and-retry on failure), adds missing `timeout=20` guards to Sina history/share requests, and adjusts `_sleep_between_fetches()` dynamically by active source (`0.8–1.5s` for Sina vs `0.15–0.35s` for EastMoney/Tencent/Tushare).
- **Idle-Hang vs. Long-Batch Timeout Separation (`api/stock_selection.py`)**: Adds `idle_timeout_seconds` (default `300s` with zero output treated as a stalled subprocess and terminated with exit code `124`), while raising the total wall-clock timeout for actively progressing `batch_backtest_filter.py` runs to `7200s` (2 hours); adds 3 regression tests."""
