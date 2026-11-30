# version.py
# Floe 统一版本与渠道元数据单一真源

APP_NAME = "Floe"
APP_SLOGAN_ZH = "适合中国宝宝体质的 A 股选股软件"
APP_SLOGAN_EN = "A-Share Screener Tailored for CN Investors"
APP_DISPLAY_ZH = f"{APP_NAME} · {APP_SLOGAN_ZH}"
APP_DISPLAY_EN = f"{APP_NAME} · {APP_SLOGAN_EN}"
APP_VERSION = "2.2.1"
AUTHOR_EMAIL = "luleo856@gmail.com"

GITHUB_REPO = "Leo-luxy/Floe"
GITHUB_RELEASES_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"

CLI_COMMAND = "floe"
HOMEBREW_TAP = "Leo-luxy/tap"
HOMEBREW_CASK = "floe"
NPM_PACKAGE = "@leo-luxy/floe"

RELEASE_CHANGELOG_ZH = """### Floe v2.2.1 更新内容
- **买卖台账双栏布局与整行点选流水优化（`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`）**：适度收窄买卖台账左侧录入栏宽度，释放右侧持仓表格宽度以避免股票名称被迫换行；「实时现价」等价格来源标签默认换行置于现价正下方，盈亏金额正负号与数值强制同行展示、盈亏百分比默认换行对齐；操作列简化为 `n 手明细`（移除冗余「流水」按钮），点击任意个股整行区域即可将代码填入左侧并调出原始流水。
- **深/浅色主题原生滚动条适配（`static/css/workbench.css`）**：为浅色与深色主题配置对应 `color-scheme`、`--scrollbar-*` 与滚动条伪元素样式，页面及内部滚动区域可随当前主题自适应外观。"""

RELEASE_CHANGELOG_EN = """### Floe v2.2.1 Release Highlights
- **Trading Ledger Layout & Row-Click UX Refinement (`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`)**: Narrowed the left input column of the trading ledger so stock names stay unwrapped in the right table; placed price source labels neatly below the latest price, kept signed PnL amounts on a single line with percentage wrapped beneath, replaced redundant row actions with `N lots`, and made clicking anywhere on a stock row populate the ticker and load its ledger history.
- **Theme-Aware Scrollbar Styling (`static/css/workbench.css`)**: Added light/dark `color-scheme`, `--scrollbar-*` tokens, and scrollbar rules so page and container scrollbars automatically follow the active theme."""
