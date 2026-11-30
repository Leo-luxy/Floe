# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.2.0"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.2.0 更新内容
- **15 分钟细粒度行情与「15m 抢跑备选」选股侧轨（`intraday_15m.py`, `stocks_filter/step5_front_run.py`, `data_hub`）**：新增 `stock_kline_15m` 多源能力路由（腾讯 / 新浪 / 东财自动容灾切换）与隔离的 `data_intraday/15m/` 滚动缓存（自动对齐前复权并限留近 15 交易日 + 冷门 GC）；在市场选股第 4 步之后非阻塞运行抢跑侧轨精选 0~3 只候选，并在短线/波段快速研判中注入日内结构摘要。
- **快速研判分周期独立生成、结果置顶与精简刷新**：短线（`short`）、中线（`medium`）、长线（`long`）分别独立命名保存与精确读取，同天互不覆盖；报告中将「AI 技术趋势分析结果」提至首屏最上方，日更步切换为 `--mode price` 消除无关数据断连报错。
- **完整分析按日期分块总报告 & 归档中心体验升级**：完整分析面板按生成日期倒序分块仅展示总报告，新完整分析完成后自动清理更早日期旧子报告（完整保护历史总报告、跨午夜同批次及最新快速研判）；报告归档中心按日期分块卡片展示并默认打开最新总报告。
- **选股结果内容指纹校验防误报（`api/stock_selection.py`）**：策略回测补算指标刷写同内容文件时，按 `source_sha256` / `indicators_sha256` 二次核对内容指纹，消除假更新提示。"""

RELEASE_CHANGELOG_EN = """### Floe v2.2.0 Release Highlights
- **15-Minute Intraday K-Line Feed & Front-Run Watch Sidecar (`intraday_15m.py`, `stocks_filter/step5_front_run.py`)**: Added multi-provider `stock_kline_15m` capability (Tencent/Sina/EastMoney failover), QFQ-aligned rolling 15-day storage under `data_intraday/15m/`, non-blocking 0–3 candidate front-run screening after main selection, and intraday structure injection for short/medium quick AI analysis.
- **Horizon-Separated Quick Analysis & Conclusion-First Layout**: Quick AI reports now save and resolve independently per horizon (`short`/`medium`/`long`) with `## AI技术趋势分析结果` placed at the top and price-only freshness checks (`--mode price`).
- **Date-Grouped Summary Reports & Auto-Cleanup of Stale Sub-Reports**: Full Analysis views now display summary reports grouped by generation date and automatically prune older-date sub-reports once a newer summary completes; Report Archive groups entries in date cards and opens the latest summary by default.
- **Content-Hash Verification for Screener Freshness (`api/stock_selection.py`)**: Compares `source_sha256` / `indicators_sha256` before warning about post-screener file modifications."""
