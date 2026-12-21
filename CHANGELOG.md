# v2.4.2 — 修复 Windows 桌面端 pythonnet 加载失败 · 内置 .NET 远程源许可与浏览器自动降级

> 🛠️ 核心主题：**彻底修复 Windows 裸 `.zip` 下载解压版启动时因 `pythonnet` / `clr_loader` 加载 `Python.Runtime.dll` 报错闪退的问题，补齐 `.exe.config` 远程源许可、`:Zone.Identifier` 自动解锁、PyInstaller 显式收集校验与桌面窗口失败平滑降级浏览器模式**。

---

## 🐛 修复

- **修复 Windows 桌面端 `pythonnet` / `clr_loader` 加载拦截（`packaging/scripts/build_desktop.py`, `floe_app.py`）**：
  - Windows 构建时自动在 `Floe.exe` 同级生成 `Floe.exe.config` 并启用 `<loadFromRemoteSources enabled="true" />`，解除 `.NET Framework` 对浏览器下载解压目录中未签名 DLL 的加载拦截。
  - 新增 `_unblock_windows_bundle_dlls()`，在 Windows 启动桌面窗口前自动清除根目录及 `pythonnet` / `clr_loader` / `webview`（含 `_internal/`）下 `.dll` / `.pyd` / `.exe` 的 `:Zone.Identifier` 备用数据流（Mark of the Web）。
- **桌面窗口引擎启动失败自动降级为浏览器模式（`floe_app.py`）**：
  - 将 `webview.create_window()` 与 `webview.start()` 整体纳入异常兜底；当 `.NET` / WebView2 等桌面组件初始化抛出异常时不再弹窗闪退，而是复用已启动的本地 Flask 服务自动打开系统浏览器，并保留系统托盘菜单入口（点击显示主窗口在降级模式下改为打开浏览器页面）。

---

## 📦 打包与 CI 强化

- **PyInstaller 显式依赖收集与构建门禁（`packaging/pyinstaller/floe.spec`, `packaging/scripts/build_desktop.py`, `.github/workflows/release-floe.yml`）**：
  - Windows 打包分支显式执行 `collect_all` 收集 `pythonnet`、`clr_loader` 与 `webview` 全部数据文件、动态库与子模块（含 `webview.platforms.winforms` / `edgechromium`）。
  - Windows 本地打包与 GitHub Actions 构建新增硬校验：确认 `Floe.exe.config`（含 `loadFromRemoteSources`）与 `_internal/pythonnet/runtime/Python.Runtime.dll` 存在并冒烟执行 `--version` / `--doctor`。

---

## ✅ 质量

- 在 `tests/test_floe_desktop.py` 新增 3 项回归测试（Windows `:Zone.Identifier` 清理验证、`webview.start()` 抛异常自动降级浏览器且不重复绑端口验证、`Floe.exe.config` XML 合法性与 spec 显式收集校验），全量单元测试扩充至 **404 项**（发布仓库运行 403 项通过，另 1 项因无本地 `data/` 目录条件跳过）；`npm` CLI 入口通过 `node --check` 语法校验。

---

# v2.4.1 — 批量回测进程内提速 · 数据源分级节流 · 选股无输出卡死超时优化

> ⚡ 核心主题：**将批量回测筛选改为默认进程内直调消除近千次子进程冷启动开销，补齐数据源分级节流与 V8 上下文复用，并区分「无输出卡死」与「长批处理总超时」避免大批量选股误杀**。

---

## ⚡ 性能优化

- **批量回测筛选进程内直调（`stocks_filter/batch_backtest_filter.py`）**：
  - 将逐股行情更新（`data_collector`）、技术指标计算（`daily/stock_daily_indicator_calculator.py`）与无图趋势回测（`trend_following_backtest`）由原本每只股票串行拉起 3 个独立子进程，改为默认在同一进程内直调并缓存模块实例。
  - 在大批量选股（数百只标的）场景下消除了近千次 Python/打包器冷启动与重复导入耗时，并在多只股票间持续复用 `data_hub` 熔断器与连接池状态；同时通过 `_use_inprocess_runner()` 检测机制完整保留单测 mock 子进程路径兼容。
- **数据源分级节流与 V8 解码上下文复用（`data_collector.py`）**：
  - `_decode_sina_klc_payload()` 改为复用带 `threading.Lock` 保护的 `py_mini_racer.MiniRacer()` 实例（异常时自动关闭置空并重建重试一次），避免每只股票重复初始化 V8 上下文。
  - `_sleep_between_fetches()` 根据 `_LAST_FETCH_SOURCE` 动态分级节流：命中新浪维持 `0.8–1.5s` 温和限速，自动切换至东财/腾讯/Tushare 后缩短为 `0.15–0.35s`；同时为 `stock_zh_a_daily` 内两处新浪接口 `requests.get()` 补齐 `timeout=20`。

---

## 🛡️ 超时与稳定性修复

- **选股区分「无输出卡死」与「长批处理总超时」（`api/stock_selection.py`）**：
  - `run_command_with_output()` 新增 `idle_timeout_seconds`（默认连续 `300` 秒没有任何标准输出即判定疑似卡死，立即终止进程树并返回 `124` 附明确提示）。
  - 针对持续输出进度的 `batch_backtest_filter.py`，默认总墙钟超时由 `1800` 秒放宽至 `7200` 秒（2 小时），其余步骤维持 `1800` 秒总超时，彻底解决大批量正常跑批在收尾阶段被硬超时误杀的问题。

---

## ✅ 质量

- 在 `tests/test_batch_filter.py` 新增 3 项回归测试（进程内指标与回测端到端无子进程验证、无输出卡死拦截与持续输出放行/批筛 7200s 默认超时验证、按数据源分级节流验证），全量单元测试扩充至 **401 项**（发布仓库运行 400 项通过，另 1 项因无本地 `data/` 目录条件跳过）；`npm` 安装器与 CLI 入口通过 `node --check` 语法校验。

---

# v2.4.0 — 跨平台应用内自动更新 · 全链路安全与并发加固 · 核心架构精简

> 🚀 核心主题：**新增跨平台应用内版本检查与安全热更新体系，完成交易台账、自选池、脚本调度与前端渲染的全链路安全与并发加固，并系统收敛 LLM 调用与结构化分析底座**。

---

## 🆕 新增

- **跨平台应用内自动更新与渠道感知（`updater.py`, `api/settings.py`, `templates/index.html`）**：
  - 自动识别 macOS `.app`、Windows `.zip`、Linux `.AppImage`、npm CLI、Homebrew Cask 与源码部署模式，从 GitHub Releases 或国内加速镜像拉取最新版本与发布说明。
  - 实现官方 `asset.digest` / `SHA256SUMS.txt` 与双独立镜像交叉验证，叠加本地 Mach-O / PE / ELF 原生可执行头校验（支持 Apple Silicon Rosetta 2 自动纠偏拉取原生 `arm64` 安装包）。
  - 支持按 `job_id` 隔离下载取消与状态回写，使用独立外部守护脚本完成目录原子替换与平滑重启，并支持设置页「忽略此版本」与自定义镜像配置。

---

## 🛡️ 安全与稳定性加固

- **配置解析、锁保护与输入校验（`app_paths.py`, `api/trading.py`, `api/watchlist.py`, `api/settings.py`, `floe_app.py`, `tushare_client.py`）**：
  - 全仓移除不安全的 `exec()` / `eval()`，统一改用 AST 字面量安全解析（`parse_python_literal_assignment`），结合 `RLock` 互斥与原子写盘；损坏非空 `watchlist.py` 会自动生成 `.corrupt.<ts>.bak` 备份而不静默覆盖。
  - `api/trading.py` 补全 `NaN`/布尔类型/非法日期格式拦截；`api/settings.py` 备份导入改为先全量内存校验再原子写入；`floe_app.py` 桌面通知改为 `osascript` `argv` 传参防注入；`tushare_client.py` 改为按 Token 序列复用 `TusharePool` 单例。
- **子进程白名单、超时回收与前端 XSS 净化（`api/detailed.py`, `api/backtest.py`, `api/sector.py`, `api/stock_selection.py`, `templates/index.html`, `static/js/i18n.js`）**：
  - `api/detailed.py` 为单步工具执行建立 `ALLOWED_SINGLE_PROGRAMS` 严格白名单与无 shell 子进程调用（600s 超时）；为回测、板块、选股任务补齐超时终止进程树（`terminate_process_tree`）及 `plt.close` 句柄释放。
  - 前端新增离线 `DOMParser` HTML 净化器（`sanitizeHtml` / `safeMd`）接管全部 Markdown 报告渲染以阻断 XSS，补全轮询渲染 `escapeHtml` 与网络抖动退避重连，同时将 `i18n.js` 的 `MutationObserver` 改为增量翻译新增节点。

---

## ⚡ 架构精简与缺陷修复

- **完整分析流水线去冗余与模块公共化（`api/common.py`, `check_data_updates.py`, `llm_client.py`, `Process/base_analyzer.py`, `collector_utils.py`）**：
  - 完整分析流程改为前置 `check_data_updates.py --mode all --ensure-companions` 按需采集门禁，消除此前 13 步无条件重复拉取。
  - 新建 `llm_client.py`、`Process/base_analyzer.py` 与 `collector_utils.py`，将 16 处 LLM 调用、4 个五维结构化分析器及 6 个采集器的增量合并写入统一收敛，同时移除 5 个零引用历史死脚本。
- **隐蔽计算与边界容错修复（`utils.py`, `indicator_provenance.py`, `data_collector.py`, `intraday_15m.py`, `data_hub/providers/exchange.py`, `stocks_filter/step2_daily_basic.py`, `daily/*`, `shenwan_config/*`）**：
  - 修复无 TA-Lib 纯 Python 路径 `plus_dm`/`minus_dm` 为 `ndarray` 导致 `.rolling()` 崩溃的缺陷；修复云端/本地 AI 模式切换后 `fallback_models` 未恢复、15m 行情异常未回退本地缓存、交易所两融全部失败误写 7 天免采集标记、融资融券首日为 0 除零及申万阈值遇 `None`/`NaN` 崩溃等边界隐患。

---

## ✅ 质量

- 新增 `tests/test_auto_updater.py` 与 `tests/test_audit_hardening.py` 回归套件，全量单元测试扩充至 **398 项**（发布仓库运行 397 项通过，另 1 项因无本地 `data/` 目录条件跳过）；`npm` 安装器与 CLI 入口通过 `node --check` 语法校验。

---

# v2.3.1 — 过滤前复权行情停牌零值伪 K 线 · 本地历史自动自愈 · 选股指标失败明细透传

> 🛠️ 核心主题：**修复部分股票在停牌期间被上游数据源混入零成交占位伪 K 线（`open/high/low=0`）导致选股计算技术指标落盘校验失败（退出码 1）的问题，并补齐本地历史自愈与增量写入前完整性校验**。

---

## 🐛 修复

- **前复权日线停牌零值占位伪 K 线过滤（`data_hub/providers/__init__.py`, `data_hub/providers/eastmoney.py`, `data_hub/providers/tencent.py`, `data_hub/providers/tushare_prov.py`, `data_collector.py`）**：
  - 新增 `drop_suspended_zero_bars()` 并在新浪、东方财富、腾讯、Tushare 四大前复权日线通道及采集出口统一接入，自动剔除 `volume == 0`（且 `amount` 为 0 或空）同时 OHLC 含非正值的停牌占位记录，避免触发 `fingerprint_frame` 非正价格校验报错（退出码 1）及污染后续窗口技术指标；对 `volume > 0` 的真实异常价格记录仍严格保留给校验层拦截。
- **本地历史遗留停牌脏行自动自愈与增量落盘前校验（`data_collector.py`）**：
  - `update_ticker_incremental()` 读取本地历史前复权文件时，若检测到遗留停牌零值占位行且清理后通过完整性校验，自动将旧文件备份至 `backup/qfq/` 并原子重写修复；若存在非停牌真实 OHLC 损坏则返回退出码 `3` 触发全量重建。
  - 首次或增量追加 `new_rows` 落盘前新增 `validate_rebuild_frame` 完整性校验，未通过时返回退出码 `2` 拒绝写入，防止异常记录污染本地文件。

---

## ⚡ 优化

- **批筛单股指标计算失败明细透传（`stocks_filter/batch_backtest_filter.py`）**：
  - 当 `stock_daily_indicator_calculator.py` 非零退出时，在降级状态原因中附带子进程错误尾部摘要，便于从前端提示直接定位原因。

---

## ✅ 质量

- 在 `tests/test_collector_adjust.py` 新增 `SuspendedZeroBarTest`（覆盖首次抓取/`--rebuild` 停牌零值过滤、本地历史无新日与有新日自动备份自愈、有成交损坏新行拒绝写入）；全量回归单元测试扩充至 **380 项**（发布仓库运行 379 项全部通过，另 1 项因无本地 `data/` 目录条件跳过）。

---

# v2.3.0 — 永久股票名称映射表 · 回测与买卖台账自动显名 · 关注池极简录入与窄栏流水优化

> 🚀 核心主题：**新增统一的永久股票代码与简称映射表机制，彻底打通策略回测与买卖台账全链路自动显名，支持新上市、更名/ST 刷新与退市保底，同时精简关注池录入并重构台账左下角窄栏原始流水展示**。

---

## 🆕 新增

- **永久股票名称映射表（`stock_name_store.py`, `app_paths.py`, `api/settings.py`）**：
  - 在用户数据目录维护线程安全、原子写入的永久映射表 `stock_names.json` 与核验元数据 `.stock_names_meta.json`，本地查名优先命中永久表，依次回退关注池、`company_basic.json` 与 `backtest_results_*.csv`；缺失且允许联网时，单股走 `data_hub` 多源实时行情（含 F10 基础资料兜底已退市股），多股走腾讯批量网关一次查名并自动沉淀落盘。
  - 修复北交所新号段（`920xxx` → `.BJ`）及 `689xxx`/`900xxx` 等代码的交易所后缀识别（`data_hub/providers/__init__.py`, `api/common.py`, `api/watchlist.py`, `templates/index.html`）。
  - 支持 7 天 TTL 自动复核与实时行情热更新（`mark_stock_name_verified()`），可自动同步更名与 ST/*ST 摘帽/戴帽变化；对已退市股绝不用空值覆盖或清除已有简称。
  - 将 `stock_names.json` 纳入设置页 `.zip` 备份导出与安全校验恢复流程，并在 `packaging/pyinstaller/floe.spec` 显式声明打包。

---

## ⚡ 优化

- **回测与买卖台账全链路自动显名（`api/backtest.py`, `backtest_all_stocks.py`, `api/trading.py`, `api/watchlist.py`, `api/report_viewer.py`, `templates/index.html`）**：
  - 策略回测图表卡片、预览弹窗标题、监控报告表格（含修复已带简称列但填有代码占位符的历史表格）及选股追踪绩效表均自动显示并补全公司简称。
  - 买卖台账分股收益表（含已清仓且不在关注池的股票）与单股原始流水自动补全简称；输入 6 位代码时防抖查询并实时展示标的名称提示。
  - 新增 `GET /api/stock_names` 与 `GET /api/stock_name/<stock_code>` 接口；报告归档中心同步复用永久名称表。
- **关注池极简录入与台账左下角窄栏流水重构（`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`）**：
  - 移除关注股票池添加栏中的「名称（留空自动识别）」输入框及关注列表每行名称旁的 `✎` 修改按钮，输入代码即可自动识别简称。
  - 将买卖台账左下角「单股原始流水」从易触发横向滚动的 5 列宽表调整为适配 `286px` 窄栏的紧凑两行式明细列表（方向、日期、删除按钮 + 3 位小数均价、股数、单笔成交额），并重构标题与标的胶囊上下换行排布。

---

## ✅ 质量

- 新增 `tests/test_stock_name_store.py`（12 项单元与 Node VM 前端验证用例），覆盖永久表隔离读写、批量查名缓存命中、北交所 `920xxx` 识别、更名/ST 刷新、退市股保底与 F10 兜底、备份恢复、极简关注池及窄栏流水渲染验证；全量回归单元测试扩充至 **377 项**（发布仓库运行 376 项全部通过，另 1 项因无本地 `data/` 目录条件跳过）。

---

# v2.2.2 — 修复 15m 抢跑备选未读取选股快照目录导致蓄势池为空的问题

> 🚀 核心主题：**修复市场选股第 5 步侧轨「15m 抢跑备选」未读取第 4 步隔离快照目录指标导致初筛蓄势池误为空（0 只）的问题**。

---

## 🐛 修复

- **修复「15m 抢跑备选」侧轨未读取 `.selection_snapshots/<run_id>/` 日线指标（`stocks_filter/step5_front_run.py`）**：
  - 第 4 步批量回测筛选会将新算出的 `{ticker}_indicators.csv` 保存在隔离快照目录 `data/.selection_snapshots/<run_id>/`；此前第 5 步侧轨仅查询主 `data/` 目录，致使绝大多数初筛股票在日线蓄势预筛阶段被跳过、`screened_pool_count` 误为 `0`。
  - 现从 `final_holdings_status.json` 解析 `run_id`，优先读取快照目录中的 `{ticker}_indicators.csv` 与 `{ticker}_qfq.csv`（用于 15m 前复权对齐），不存在时再回退主目录；并在读取指标时增加 `date_str[-1] == asof_dash` 精确截止日校验，防止主目录历史陈旧指标文件混入。
  - 同步在输出结构补充 `daily_ready_total` 字段记录蓄势底座总数，便于区分蓄势池规模与 15m 扫描上限（默认 40 只）。

---

## ✅ 质量

- 在 `tests/test_intraday_front_run.py` 新增 `test_front_run_reads_indicators_from_selection_snapshot_dir` 快照隔离回归用例，全量回归单元测试扩充至 **365 项**（本仓库运行时执行 364 项全部通过，另 1 项因无本地 `data/` 目录条件跳过）。

---

# v2.2.1 — 买卖台账布局与整行点选交互优化 · 深浅色主题滚动条适配

> 🚀 核心主题：**优化买卖台账双栏布局、对齐排版与整行点选流水交互，并全面适配深/浅色主题原生滚动条样式**。

---

## ⚡ 优化

- **买卖台账双栏布局、对齐排版与点选交互（`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`）**：
  - 适度收窄买卖台账左侧录入栏宽度，释放右侧持仓与收益明细表格宽度，避免股票名称因空间挤压被迫折行。
  - 将「实时现价」等价格来源标签固定换行置于现价正下方；盈亏金额正负号与数值强制同行展示，盈亏百分比默认换行置于下方对齐。
  - 精简操作列按钮，去除冗余「流水」按钮、保留 `n 手明细`；点击买卖台账任意个股整行区域即可将对应股票代码填入左侧并载入原始流水与持仓明细。
- **深/浅色主题原生滚动条适配（`static/css/workbench.css`）**：
  - 为 `light` 与 `dark` 主题分别配置对应的 `color-scheme`、`--scrollbar-*` 变量、`scrollbar-width/color` 与 `::-webkit-scrollbar*` 规则，使页面及内部滚动区域随当前主题自适应外观。

---

## ✅ 质量

- 回归单元测试扩充至 **364 项**（新增 `TradingLedgerLayoutTests` 买卖台账布局与滚动条校验；本仓库运行时执行 363 项全部通过，另 1 项因无本地 `data/` 目录条件跳过）。

---

# v2.2.0 — 15m 细粒度行情与抢跑备选侧轨 · 个股研判周期独立命名与结果置顶 · 完整分析按日期分块与旧子报告自动清理

> 🚀 核心主题：**引入 15 分钟细粒度行情路由与「15m 抢跑备选」选股侧轨，重塑快速研判与完整五维报告的阅读与归档体验（短/中/长线独立命名与结果置顶、按生成日期分块展示总报告、自动清理历史旧子报告），并修复回测补算引发的选股误报与快速研判非核心接口阻断问题**。

---

## 🆕 新增

- **15 分钟细粒度行情路由与日内结构分析（`data_hub`, `intraday_15m.py`, `calculate_technical_trend_ds.py`）**：
  - 在 `data_hub` 注册 `stock_kline_15m` 能力，集成腾讯、新浪与东方财富三源自动容灾切换。
  - 新增 `intraday_15m.py`，将 15m K 线物理隔离存储在 `data_intraday/15m/`（自动对齐日线前复权价格、限留近 15 个交易日/240 根并自动清理冷门过期文件），提炼 15m 趋势方向、均线动量、日内承接分位、尾盘动量与背离等微观结构指标；在短线（`short`）与中线（`medium`）快速研判中自动注入 15m 日内结构。
- **「15m 抢跑备选」选股侧轨（`stocks_filter/step5_front_run.py`, `selection_result_store.py`, `api/stock_selection.py`, `templates/index.html`, `static/js/i18n.js`）**：
  - 在市场选股第 4 步之后以非阻塞侧轨从初筛蓄势池中精选 0~3 只满足 15m 量价共振条件的候选标的，独立保存至 `front_run_latest.json` 及每日快照目录 `selection_history/<asof>/front_run.json`，绝不污染 `final_holdings.csv` 与策略回测绩效，并在前端选股结果下方以独立参考卡片呈现。

---

## ⚡ 优化

- **快速研判分周期独立生成与「AI 分析结果」置顶（`analyze_technical_trend.py`, `api/quick_analysis.py`, `api/common.py`, `templates/index.html`）**：
  - 短期交易（`short`）、中期持仓（`medium`）、长期投资（`long`）的快速研判报告与提示词按周期独立命名保存（`_short_` / `_medium_` / `_long_`），同一交易日内互不覆盖；Markdown 标题与正文显式标明交易周期，并将 `## AI技术趋势分析结果` 提至报告最顶部方便第一眼阅读（原版提示词与全部基础指标明细完整保留）。
  - `/api/quick_report/<stock_code>` 支持按 `strategy_mode` 精确读取对应周期的最新报告，并向下兼容历史无后缀报告文件。
- **完整分析按生成日期分块展示总报告 & 归档中心升级（`api/common.py`, `api/analysis.py`, `api/report_viewer.py`, `stock_ai_comprehensive_analyzer.py`, `templates/index.html`, `static/css/workbench.css`）**：
  - 完整分析面板 `/api/reports/<stock_code>` 默认按生成日期倒序分块仅展示综合总报告（`comprehensive_analysis` / `final_decision`），避免多次运行后与大量子报告混杂；提供一键跳转至「报告归档中心」查看全部单维度子报告。
  - 当新的完整分析生成最新总报告后，自动清理更早日期的历史旧子报告（仅保留旧日期总报告，完整保护跨午夜同批次运行与后续快速研判），并在命令行与 Web 任务两条链路同时生效。
  - 报告归档中心 `/api/stock_reports/<stock_code>` 修复原先按类型去重丢失历史日期及遗漏 `peer_comparison` / `final_decision` 的问题，中栏改为独立日期分块卡片展示（带短/中/长线与总/子报告徽章），并默认自动打开最新总报告。

---

## 🐛 修复

- **按内容指纹校验选股结果更新提示，消除策略回测后误报（`api/stock_selection.py`）**：
  - 当 `qfq.csv` 或 `indicators.csv` 的修改时间晚于选股完成时间时，进一步与 `source_manifest` 中的 `source_sha256` / `indicators_sha256` 比对内容指纹，彻底消除回测补算相同内容指标后误报“数据已更新”的问题。
- **快速研判日更步骤切换为 `--mode price`（`api/common.py`）**：
  - 将 `run_quick_task` 第一步从 `check_data_updates.py --mode daily` 改为 `--mode price`，仅更新并核验 K 线行情与技术指标，彻底消除资金流等非快速研判依赖接口偶发断连导致的任务失败。

---

## ✅ 质量

- 回归单元测试扩充至 **362 项**（全部通过），新增 `tests/test_intraday_front_run.py` 与 `tests/test_stock_analysis_reports.py`，完整覆盖 15m 数据对齐与抢跑侧轨、快速研判分周期命名与置顶、总报告按日期分块、旧子报告清理与跨午夜保护以及前端归档默认打开总报告行为。

---

# v2.1.0 — 单任务运行互斥保护 · 动态运行态按钮 · 实时任务冲突进度弹窗与 Homebrew 分发修复

> 🛡️ 核心主题：**引入前后端协同的全局单任务执行锁与实时进度冲突弹窗，彻底杜绝并发触发任务导致的数据指纹竞态或限流失败，并修复 Homebrew Cask 架构声明被哈希更新脚本误覆盖的跨平台分发隐患**。

---

## 🆕 新增

- **全局单任务运行互斥保护与实时查询端点（`api/common.py`, `api/analysis.py`, `api/quick_analysis.py`, `api/stock_selection.py`, `api/backtest.py`, `api/sector.py`, `api/detailed.py`）**：
  - 新增线程安全的全局活跃任务槽锁（`try_acquire_active_task` / `get_active_task_info` / `release_active_task`），覆盖市场选股、策略回测、快速研判、完整五维分析、板块 AI 分析/数据更新以及系统设置运维脚本执行（只读查询除外），在任务终态时自动自愈释放；同时在 `web_ui.py` 与 `floe_app.py --web` 启用 `threaded=True`，保障进度轮询不阻塞。
  - 新增 `GET /api/active_task` 接口，支持前端实时查询正在运行的任务名称、详情、百分比进度与最新日志摘要，多标签页或刷新后也可自动拦截与恢复。
- **动态运行态按钮与冲突进度实时弹窗（`templates/index.html`, `static/css/workbench.css`, `static/js/i18n.js`）**：
  - 当前正在执行任务对应的启动按钮自动进入旋转加载态并显示对应任务名称（如「正在进行市场选股」「正在进行策略回测」「正在进行快速研判」等），任务完成后自动恢复可点击原状。
  - 当任意任务正在运行时，点击页面内其他「开始任务」按钮不再无反应或报错，而是立即弹出实时冲突提示弹窗（`#taskConflictModal`），动态展示当前正在运行的任务名称、实时进度条、最新步骤动态与「前往查看该任务 →」快捷跳转按钮，完整适配深浅色主题与中英双语切换。

---

## 🐛 修复

- **修复 Homebrew Cask `arch` 架构字段被误覆盖的问题（`packaging/scripts/update_cask_sha.py`, `packaging/homebrew/Casks/floe.rb`）**：
  - 收紧 `update_cask_sha.py` 的正则匹配规则仅针对 `sha256` 区块替换 `arm`/`intel` 哈希，并恢复 `floe.rb` 顶部的 `arch arm: "arm64", intel: "x64"` 声明，避免 macOS Homebrew 安装器拼接出错误的 `.dmg` 下载地址。

---

## ✅ 质量

- 回归单元测试扩充至 **343 项**（全部通过），新增 `tests/test_task_mutex.py` 覆盖后端全部异步/同步任务路由并发互斥、前端按钮运行态与弹窗流程模拟以及 `update_cask_sha.py` 架构声明保护校验。

---

# v2.0.3 — 修复 Windows 选股中文乱码 · 批筛预检 `UnicodeEncodeError` 崩溃 · 子进程全链路编码加固

> 🛠️ 核心主题：**彻底根治 Windows 桌面版在中文系统代码页（`cp936/GBK`）下运行选股、数据采集及多维分析时的日志乱码与编码崩溃，并加固干净构建态 `config.py` 模板兜底**。

---

## 🐛 修复

- **修复 Windows 版市场选股中文乱码与 `batch_backtest_filter.py` 返回码 3 失败（`floe_app.py`, `app_paths.py`, `stocks_filter/batch_backtest_filter.py`）**：
  - 在 `app_paths.ensure_utf8_stdio()` 与 `floe_app._ensure_valid_stdio()` 中，无论 `sys.stdout` / `sys.stderr` 是否为 `None`，启动时（含 `--run-script` 子进程调度前）均强制重配置为 `UTF-8 (errors='replace')`；并在 `step1_daily.py`、`step2_daily_basic.py`、`step3_filter.py`、`data_collector.py`、`check_data_updates.py` 入口激活保护。
  - 修复 Windows 下子进程默认按 `cp936/GBK` 输出中文被父进程按 `UTF-8 (errors='replace')` 解码为替换符 `\ufffd`（``），进而导致 `batch_backtest_filter.py` 在打印预检子进程输出时触发 `UnicodeEncodeError: 'gbk' codec can't encode character '\ufffd'` 并直接退出码 3 中断的问题；批筛异常分支同步输出明确报错详情。
- **全链路子进程管道双编码安全解码与静默执行（`api/stock_selection.py`, `api/common.py`, `api/backtest.py`, `api/sector.py`, `api/detailed.py`, `check_data_updates.py`）**：
  - 所有子进程实时流读取器改用二进制行读入并经 `decode_subprocess_bytes` 解码（`UTF-8` 优先，失败自动回退 `GB18030`），兼容操作系统原生命令行输出；Windows 下统一附加 `CREATE_NO_WINDOW`。
- **打包态缺失 `config.py` 自动模板兜底（`packaging/pyinstaller/floe.spec`, `app_paths.py`）**：
  - 若构建环境缺少 `config.py`，打包阶段自动将 `config.example.py` 打包为 `config.py`；运行阶段若包内与用户数据目录均无 `config.py`，自动由模板初始化。

---

## ✅ 质量

- 回归单元测试扩充至 **339 项**（全部通过），在 `tests/test_floe_desktop.py` 中新增 Windows `cp936/gbk` 流重配置与 GBK 子进程字节流还原专项测试。

---

# v2.0.2 — 统一数据中心 `data_hub` · 全链路多源容灾 · 跨平台桌面与选股稳定性加固

> 🛠️ 核心主题：**统一数据中心 `data_hub` 架构重构与跨平台桌面端（macOS / Windows / Linux）全链路选股、AI 研判、权限隔离及网络连通性加固**。

---

## 🆕 新增

- **统一数据中心 `data_hub`（35 项能力路由 + 能力级源熔断 + 共享磁盘缓存）**：
  - 将全项目 17 个数据采集、实时行情、全市场选股与板块入口全部收口至 `data_hub`，统一由 6 大底层适配器（`eastmoney` / `tencent` / `sina` / `ths` / `exchange` / `tushare`）按优先级链调度，内置 `UnifiedTransport`（18s HTTP / 25s 全局 socket 超时、`net_guard` 协同护盾、拟真浏览器头）。
  - **能力级 `SourceCircuitBreaker`**：单个子接口连续失败 3 次后进入 120s 冷却自动跳过并切换备选源，且按能力粒度隔离，避免冷门接口故障误伤同源核心行情通道。
  - **`market_cache` 原子级共享磁盘缓存**：对历史分红（`6h`）、东财盈利预测（`6h`）、板块列表与成分股（`1h~6h`）、申万一/二/三级分类（`7d`）及三大财务报表（`600s`）启用原子缓存，消除多股分析时重复下载全市场大表与 `stock_company_info_collector` / `financial_indicators_collector` 双份重拉。
- **全链路多源降级与单股极速采集**：
  - **融资融券**：`batch_margin_collector.py` 优先使用东财单股直查（`0.2s` 返回 9 列完整历史，非两融标的自动记录 7 天 `_margin_na.json` 跳过标记），失败时仅按股票所属单一交易所按日回溯，彻底消除五维分析第 6 步卡顿。
  - **前复权与行情/基本面**：前复权日线支持「新浪 → 东财 → 腾讯纯 JSON 分片 → Tushare」4 级自动切换；估值支持「东财 → 乐咕」；主股东支持「新浪 → 东财 F10」；资金流支持「akshare → 东财 `push2his` 直连」；板块列表/日线支持「东财 → 同花顺」；机构持股 `org_hold_collector.py` 动态探测最新可用报告期并移除硬编码相对路径。
  - **分析子进程合并**：五维完整分析与详细面板将 5 次串行 `eastmoney_fetcher.py` 子进程合并为单次 `--type all`。

---

## 🐛 修复

- **选股 `step2` 免费 Tushare 账号同日全集自动补齐**：积分不足或频次受限时自动经公开批量行情网关（约 `0.5s`）补齐同日基础指标，并严格校验 `trade_date` 与 100% 沪深代码覆盖。
- **选股日志保留与失败状态收敛**：修复 `api/stock_selection.py` 子进程输出脱离与失败后状态框残留；支持失败原因实时展示。
- **打包态只读应用包路径隔离**：修复 `Process/` 决策模块、`shenwan_config/`、`api/common.py` 与 `data_collector.py` 读取或写入包内相对路径的问题，全部收归用户可写数据目录。
- **防后台子进程弹窗重启与静默执行**：冻结态统一走 `--run-script` + `FLOE_SUBPROCESS=1` 防嵌套 GUI 守卫，Windows 启用 `CREATE_NO_WINDOW` 与 UTF-8 管道编码。
- **修复 `mini-racer` 依赖冲突与无 V8 兜底**：`requirements.txt` 与打包工作流由 `py_mini_racer` 修正为 `mini-racer>=0.12.4`，并支持无 V8 时无感切换纯 JSON 前复权通道。
- **日更超限防挂起**：全采集脚本启用 25s socket 超时与 240s 命令树超时终止（Windows 使用 `taskkill /F /T`），实时透传子进程进度。
- **修复云端 DeepSeek API 长响应 3 秒误杀超时与误报检查 Ollama**：修复本机存在存活代理端口时 `net_guard.urlopen_with_optional_proxy` 将大模型 `180s` 对话超时误截断为 `3s` 及 HTTPS 显式隧道协议错误；全量分析器按实际后端动态打印日志与精准错误提示，不再在云端 API 模式下误报「请检查Ollama服务」。
- **修复推理模型思考链耗尽 `max_tokens=8192` 导致分析报告为空**：`call_openai_compatible_chat` 不再对常规研报分析强行截断 `max_tokens=8192`（留空以适配 `deepseek-flash` 等带思考链推理模型的原生输出配额，并兼容强制要求 `max_tokens` 网关的 HTTP 400 回退），新增思考超限空正文自愈重试与显式报错兜底，同步修复估值分析未读取 `_company_basic.json` 与两层决策空仓时当前价显示 `0.00` 等问题。
- **修复股东/机构/北向季度数据被按 5 交易日误判过期**：`shareholder_num`、`shareholder`、`institutional`、`north_holdings` 改按报告季度（`kind='quarter'`, 滞后 0 季度）核验，最新季报与季中户数披露不再误判失效；综合分析实时股价接入 `data_hub`，申万成分上游列数漂移时温和降级。

---

## ✅ 质量

- 回归单元测试扩充至 **338 项**（全部通过），新增 `tests/test_data_hub.py`、`tests/test_daily_update_stall.py` 与云端 API 长超时/思考链配额防截断专项校验。

---

# v2.0.1 — 桌面安装包 HTTPS 证书链修复 · 境外检查更新局部代理回退 · Windows 便携回退

> 🛠️ 核心主题：**跨平台桌面安装包开箱即用连通性与权限容错补强**。解决云端构建桌面包在用户设备上丢失 OpenSSL 默认根证书路径导致的 HTTPS 报错，并完善受限网络与受控目录环境下的零配置启动体验。

---

## 🐛 修复

- **桌面安装包 HTTPS 根证书链自动挂载 (`app_paths.py`, `packaging/pyinstaller/floe.spec`)**：修复 GitHub Actions 云端构建的桌面二进制因 `libcrypto` 硬编码构建机证书路径（下载至用户设备后路径不存在）导致 API 连接验证、检查更新及实时行情探测报 `[SSL: CERTIFICATE_VERIFY_FAILED]` / `URLError` 的问题；现打包内置 `certifi` 根证书束并在启动时自动注入 `SSL_CERT_FILE`、`REQUESTS_CA_BUNDLE` 及 `ssl._create_default_https_context`，同时透传给全部 `--run-script` 子进程。
- **境外检查更新与云端 API 局部代理智能回退 (`net_guard.py`, `user_settings.py`, `api/settings.py`)**：在保持全部 A 股国内数据源 `100%` 纯净直连（`no_proxy=*`）的前提下，当检查 GitHub 更新或访问境外大模型接口发生网络阻断/超时且检测到本机系统代理端口在线时，自动构造无全局污染的局部隧道单次重试，并展开显示 `URLError` 内部具体异常类型。
- **Windows AppData 权限受阻自动回退便携模式 (`app_paths.py`, `floe_app.py`)**：修复部分开启「受控文件夹访问」或安装第三方安全管家的 Windows 设备拦截 `%APPDATA%\Floe` 写入（`[WinError 5] 拒绝访问`）导致启动失败的问题；自动实测目录写权限并降级至程序同级 `Floe_Data` 便携目录，同步收拢受限的 `TEMP`、`WEBVIEW2_USER_DATA_FOLDER` 与 `MPLCONFIGDIR` 缓存。
- **npm 全局包规范化 (`packaging/npm/package.json`)**：规范化 `bin` 入口相对路径，消除 npm 10+ 校验警告。

---

## ✅ 质量

- 回归单元测试扩充至 **311 项**（全部通过），新增失效构建机证书路径修复、局部代理隧道回退与 Windows 受控目录自动便携降级专项测试。

---

# v2.0.0 — 品牌焕新 Floe · 现代量化工作台 · 跨平台桌面应用与多渠道分发

> 🚀 核心主题：**开箱即用的跨平台桌面软件与量化工作流全面升级**。项目正式命名为 **Floe**（适合中国宝宝体质的 A 股选股软件），告别繁琐配置与显卡门槛，实现「一键安装 + 云端/本地双模 AI + 三步闭环选股回测 + 分厘级 FIFO 台账」。

---

## 🆕 新增

### 1. 跨平台独立桌面端与多渠道分发
- **独立桌面应用 (`floe_app.py`)**：基于 `pywebview` 原生系统渲染引擎封装独立桌面窗口，macOS 集成黑白极简小企鹅菜单栏状态图标（`NSStatusBar`），Windows / Linux 集成系统托盘（`pystray`），支持 `--web` 浏览器模式与 `--doctor` 命令行诊断。
- **用户数据目录安全隔离 (`app_paths.py`)**：打包模式下自动将配置、自选股、交易台账与行情报告隔离至系统标准应用数据目录（macOS `~/Library/Application Support/Floe`、Windows `%APPDATA%\Floe`、Linux `~/.local/share/floe`），升级替换安装包零数据丢失；冻结二进制支持 `--run-script` 统一调度全部子进程。
- **自动化打包与三端分发 (`packaging/`)**：提供 PyInstaller 精简打包流水线（排除冗余深度学习体积依赖）、GitHub Actions 三大系统自动构建 Release 工作流、Homebrew Cask (`brew install --cask floe`) 与 npm 全局 CLI (`@leo-luxy/floe`)。

### 2. 全新现代量化工作台 UI 与个性化体验
- **三步闭环主线导航**：左侧暗色导航栏 + 顶栏流水线胶囊将核心动线收敛为 `01 市场选股 → 02 关注股票池 → 03 策略回测与监控`，配备浅色/深色双主题及内置离线前端静态资源（零外网 CDN 阻塞）。
- **红涨 / 绿跌双企鹅应用图标**：内置「红涨昂首瞭望款」与「绿跌委屈闭眼款」两套高清圆角图标，支持在「系统设置」中实时切换（同步更新侧边栏、网页 Favicon 及 macOS Dock 图标）。
- **中英双语界面与英文 AI 研报 (`static/js/i18n.js`)**：支持 `简体中文 / English` 一键切换；切换为英文后，新生成的个股与板块 AI 分析报告自动注入英文撰写指令。
- **关于我们与在线更新检查**：顶栏新增「关于我们」弹窗（展示当前版本号、核心能力、版本更新日志、GitHub 仓库主页与作者联系邮箱），设置页支持一键在线比对 GitHub 最新 Release、环境/权限体检及全量个人数据 `.zip` 备份导出/导入（带 AST 安全语法校验）。

### 3. 云端 DeepSeek / OpenAI 兼容 API + 本地 Ollama 双引擎
- **图形化两步强制校验接入 (`user_settings.py`, `api/settings.py`)**：支持 DeepSeek、硅基流动、通义千问、Moonshot 及任意 OpenAI 兼容接口；必须先点击「1. 连接并拉取模型列表」真实连通并选定模型后方可保存，全局透明桥接全仓库 `ollama.Client` / `ollama.chat` 调用。
- **Tushare Token 界面化管理**：支持直接在网页端验证并保存主备 Tushare Token，无需手动修改受 Git 跟踪的源码文件。

### 4. 核心选股、回测与实盘台账升级
- **市场选股仅展示当日新入场**：默认严格过滤 `入场日期 == 数据截止日` 的当日新触发信号标的，自动剥离早期入场的存量持仓副产物。
- **默认简化版策略与本机选股追踪**：回测页面默认启用简化版策略（`MA5 > MA20`），新增 `/api/backtest/get_selected_performance` 追踪本设备历次选股新入场标的自首次入选日起的真实累计回测收益。
- **三位小数（`0.001` 元）FIFO 买卖记录台账**：支持分厘级成交价录入与单条删除，按先进先出（FIFO）逐手核算已落袋实现收益、实时现价浮动盈亏与账户累计总收益，支持展开逐手明细；关注池新增行内修改股票名称功能。
- **端口冲突自动顺延**：默认安全绑定 `127.0.0.1:3130`（`debug=False`），若端口被占用或受限自动探测顺延至 `3131+` 空闲端口。

---

## ✅ 质量

- 回归单元测试扩充至 **309 项**（全部通过），新增端口冲突顺延、三位小数 FIFO 核算、选股队列绩效与跨平台桌面路径隔离专项测试。

---

# v1.6.0 — 选股统一交易日 · 回测身份校验 · 失败可观测

> 🎯 核心主题：**结果可信**。让“显示完成”不再等于“结果正确”，并让失败的批次显式暴露、可复盘。

---

## 🆕 新增

### 选股：整批统一交易日
- 整批冻结唯一行情截止日，候选的行情、指标、回测全部在隔离快照内计算，真实数据不被截断
- 当日行情未齐时整批回退前一交易日；个别停牌（不超过 0.5%）按正常状态处理，不再拖累全批
- 候选池日期与统一日期不一致时自动按该日期重建整套初筛，避免“今日初筛配昨日回测”

### 选股：每日留存
- 每个成功批次按交易日归档最终名单（含名单、状态指纹、运行日志），失败/限流/仅初筛不写入
- 页面新增“查看日期”，可回看历史结果；同日多次运行保留历次运行记录

### 回测：产物身份
- 回测产物带运行身份、参数指纹、来源快照与内容 SHA256；复权重建或参数变化后旧结果自动失效
- 行情与指标的来源双向绑定，同日行情变化也必须重算指标

### Tushare 主备 token
- 主 token 命中频率超限时自动切换备用 token 重试同一请求，并记住可用者；全部限流才回退

---

## 🐛 修复

- 交易日确定：删除会滞后一天的第三方探测兜底，探测与取数统一走同一接口；取到旧日期会明确告警
- 回测报告与图表不再因身份校验失败而空白：优先展示身份完整产物，缺失时回退最近文件并标注“未核验”
- 选股任务展示修复：进度条可见、结果表去重时间列、处理时间保留到秒
- 首页禁用缓存，避免升级后仍加载旧前端

---

## ⚠️ 升级提示

- 本次改动了选股、回测、数据更新与前端展示，**升级后建议重跑一次批量回测**，以生成带新身份的产物
- 旧的选股结果文件不会自动迁移；如需保留历史，请在升级前备份 `stocks_filter/` 下的名单文件

---

## ✅ 质量

- 回归测试扩充至 **296 项**，覆盖身份校验、失败状态、混合日期、留存与前端展示

---
# v1.5.0 — 文档重构 · 回测修复 · 依赖清理

> 🧹 核心主题：**工程整理**。重构文档体系、修复回测页默认显示问题、清理冗余脚本与依赖。

---

## 🆕 新增

### 技术文档体系
| 文档 | 内容 |
|------|------|
| `Introduction.md` | **技术详解** —— 系统架构、五维决策体系、模块技术档案、数据字典、33 个 API 路由参考、设计演进与已知限制 |
| `README.md` | 重写为面向使用者的**部署与使用主文档** —— 分平台 11 步部署流程、依赖安装、Token 申请、9 条常见问题排查、安全注意事项 |

### 任务状态持久化
- `api/common.py` —— 任务状态写入 `.task_status_cache.json`，服务重启后已完成的任务记录不再丢失

---

## 🐛 Bug 修复

| 问题 | 修复 |
|------|------|
| **回测页默认显示几百天前的过时报告** | 监控报告、回测结果、回测图表的「取最新」逻辑改用**真实日期排序**。原先用字符串降序，`monitor_report_simplified_20260527.md` 会因字母 `s` 大于数字而排在 `monitor_report_20260928.md` 之前 |
| 交易记录日期框硬编码为固定日期 | 改为默认显示当天；添加记录后重置为当天而非清空 |
| `em_financial_collector.py` 遇到 JSON 返回 null 时异常 | 增加空值判断 |
| 依赖清单缺少 Web 框架 | `flask` 补入 `requirements.txt` |

---

## 🧹 清理

| 项目 | 说明 |
|------|------|
| 冗余脚本 | 移除无任何引用的脚本；清理失效的模块设计文档（合并入 `Introduction.md`） |
| 冗余依赖 | 移除 `demjson`、`pandas-datareader`、`yfinance`（代码零引用）。其中 `demjson` 依赖 Python 3.12 已移除的 `imp` 模块，是此前 3.12+ 无法安装依赖的主因 |
| 运行产物 | 选股流水线 CSV、任务状态缓存、Numbers 工作文件移出版本控制并加入 `.gitignore` |

---

## ⚠️ 升级提示

- Python 支持范围明确为 **3.9 ~ 3.12**（`numpy==1.26.3` 不支持 3.13）
- 依赖清单已可直接安装，无需再手动补装 `flask`
- 部署文档已从 `DEPLOYMENT_GUIDE.md` 迁入 `README.md`，该文件不再单独存在

---

# v1.4.0 — 市场选股 · 自选股管理

> 📊 核心主题：**全市场筛选能力 + Web 交互增强**。

---

## 🆕 新增功能

| 模块 | 功能 |
|------|------|
| **市场选股** | `stocks_filter/` 四步流水线：全市场日线 → 基础指标 → 多条件筛选 → 批量趋势回测，输出最终持仓（需 Tushare token） |
| **自选股管理** | `api/watchlist.py` + `watchlist.py`，Web 界面增删查；回测与分析优先使用关注列表 |
| **板块分析增强** | 四大板块类型（大盘/行业/概念/港股）AI 深度分析 |

---

## 🐛 Bug 修复

| 问题 | 修复 |
|------|------|
| 板块分析 KDJ 计算错误 | 弃用 `talib.STOCH` 默认参数（`fastk_period=5`+SMA），改用 A 股标准 9 日 EMA 算法 |
| 板块分析大盘对比数据过时 | 分析前刷新大盘指数数据，并增加时效性检测警告 |
| 指数代码误调成分股 API 导致连接中断 | 指数代码不再调用东方财富行业板块成分股接口 |
| `collect_broad_index_daily` 变量未初始化 | 修复 `NameError` |

---

## 🔧 增强

- 回测报告显示公司简称
- 数据抓取增加超时控制
- 大盘指数采集增加新浪财经主力数据源，东方财富降级为兜底

---

# v1.3.0 — 板块分析 · 数据源增强

> 📊 从 v1.2.0 的 55 个模块扩展到 **58 个模块**。核心主题：**板块维度覆盖 + 数据源可靠性**。

---

## 🆕 新增功能

### 板块分析系统
从个股维度扩展到板块维度，支持四大板块类型的 AI 深度分析：

| 模块 | 功能 |
|------|------|
| `sector_data_collector.py` | **板块数据采集器** — 支持大盘指数 / 行业板块 / 概念板块 / 港股指数，新浪财经主力数据源+东方财富兜底 |
| `analyze_sector.py` | **板块分析引擎** — 技术指标计算 + LLM 分析报告生成，支持 single（单板块深度）和 broad（大盘全景）两种模式 |
| `api/sector.py` | **板块分析 API** — 自包含 Blueprint，数据采集/分析触发/状态轮询/报告获取全流程 |

### Web 界面扩展
- `templates/index.html` — 新增板块分析页面：类型选择（大盘/行业/港股）、板块下拉选择/手动输入、AI 分析按钮、任务进度实时展示、历史报告浏览
- `web_ui.py` — 注册 sector API 蓝图

---

## 🔧 数据源增强

| 改进 | 说明 |
|------|------|
| **新浪财经主力数据源** | 大盘指数采集增加新浪财经作为主力数据源，东方财富降级为兜底方案，提高数据获取成功率 |
| **固定文件名覆盖** | 板块异动和资金流向数据文件使用固定文件名，每次覆盖避免历史文件堆积 |

---

## 🐛 Bug 修复

| 问题 | 修复 |
|------|------|
| `collect_broad_index_daily` 中 `df` 未初始化导致 `NameError` | 修复变量作用域问题，确保异常路径也能正确处理 |
| 板块分析使用过期数据 | 分析前始终重新采集最新数据，解决数据时效性问题 |

---

## 📊 版本对比

| | v1.2.0 | v1.3.0 |
|------|--------|--------|
| 模块总数 | 55 | 58 |
| 分析维度 | 个股五维度 | 个股五维度 + 板块分析 |
| 板块类型 | — | 大盘指数 / 行业 / 概念 / 港股 |
| 数据源 | 东方财富为主 | 新浪财经主力 + 东方财富兜底 |
| API 蓝图 | 6 个 | 7 个（+板块分析） |

---

# v1.2.0 — 架构重构 · 统一 API · 多层决策

> 🏗️ 从 v1.1.0 的 41 个模块扩展到 **55 个模块**。核心主题：**统一化 + 模块化 + 智能决策**。

---

## 🏛️ 架构重构

### 统一数据抓取
- **新增** `eastmoney_fetcher.py` — 统一的东方财富数据抓取入口，支持 `--type` 参数切换数据类型
- **移除** 5 个独立 fetch 脚本：
  - ~~`fetch_stock_market_performance.py`~~
  - ~~`fetch_industry_valuation.py`~~
  - ~~`fetch_industry_peers.py`~~
  - ~~`fetch_industry_growth.py`~~
  - ~~`fetch_dupont_analysis.py`~~

### 统一批量分析
- **新增** `batch_analyze.py` — 统一的批量分析入口，`--mode periodic|daily` 切换模式
- **移除** 3 个独立 batch 脚本：
  - ~~`batch_analyze_all.py`~~
  - ~~`batch_analyze_daily.py`~~
  - ~~`batch_analyze_periodic.py`~~

### 统一数据更新检查
- **重构** `check_data_updates.py` — 合并了原 `check_periodic_data_updates.py` 的功能，`--mode daily|periodic|all`
- **移除** ~~`check_periodic_data_updates.py`~~

### API 模块共享
- **新增** `api/common.py` — 交易所映射、任务队列管理、步骤执行引擎（DRY 原则）
- `api/analysis.py`、`api/detailed.py`、`api/trading.py`、`api/report_viewer.py` 统一引用

---

## 🧠 新增 Process/ 分析引擎

五维度 JSON 摘要 + 两层决策系统，实现从原始数据到交易计划的完整 AI 决策链：

| 模块 | 功能 | 决策权重 |
|------|------|----------|
| `Process/financial_structured_analyzer.py` | 财务数据 → 结构化 JSON 摘要 | 25% |
| `Process/sentiment_valuation_analyzer.py` | 情绪 + 估值分析 → JSON | 15% |
| `Process/shareholder_structure_analyzer.py` | 股东结构分析 → JSON | 10% |
| `Process/research_report_analyzer.py` | 研报观点提取 → JSON | 10% |
| `Process/financial_analysis_enhancer.py` | 财务深度增强 | — |
| `Process/multi_strategy_analyzer.py` | 多策略 LLM 分析（趋势/波段/均值回归） | — |
| `Process/two_layer_decision_analyzer.py` | **两层决策**：冲突检测 + 持仓交易计划 | 技术 40% |

### 两层决策流程
```
第1层：五维度冲突检测与综合研判
  财务(25%) + 情绪估值(15%) + 技术趋势(40%) + 股东结构(10%) + 研报观点(10%)
  ↓
第2层：结合持仓生成具体交易计划（买入/卖出/观望 + 仓位 + 止损位）
```

---

## 🚀 新增功能模块

### API 扩展
| 模块 | 功能 |
|------|------|
| `api/quick_analysis.py` | **快速分析 API** — 仅 K 线 + 技术趋势，支持 short/medium/long 三种策略视角 |
| `api/backtest.py` | **回测 API** — 趋势跟踪策略回测 |
| `api/common.py` | 共享工具模块（交易所映射、任务队列） |

### 数据采集增强
| 模块 | 功能 |
|------|------|
| `batch_margin_collector.py` | 批量融资融券数据采集 |
| `stock_market_data_collector.py` | +融资融券数据抓取函数（SSE + SZSE） |

### 回测系统
| 模块 | 功能 |
|------|------|
| `backtest_all_stocks.py` | 全股票批量回测 |
| `trend_following_backtest.py` | 趋势跟踪策略回测引擎 |

### 技术分析增强
- `daily/data_analysis.py` — 新增 **OBV、ATR、ADX、MFI** 四项技术指标
- `calculate_technical_trend_ds.py` — DeepSeek 驱动的技术趋势分析（替代旧版 `analyze_technical_trend_ds.py`）

### 行业配置
- **新增** `shenwan_config/` — 申万行业阈值配置模块，支持按市值自动选择配置

### Web 界面
- `web_ui.py` — 注册 quick_analysis 和 backtest API 蓝图

---

## 🔧 功能增强

| 模块 | 改进内容 |
|------|---------|
| `daily/quantitative_strategy.py` | **信号去重** — 防止连续重复买卖信号；新增 `actual_buy`/`actual_sell` 列追踪实际执行；新增 `trades` 交易记录 |
| `stock_company_info_collector.py` | **CSV 去重优化** — 智能行 ID 生成；损坏文件自动检测删除；追加/覆盖模式智能切换 |
| `stock_market_data_collector.py` | **融资融券数据** — 完整的 margin data 抓取函数，支持增量更新 |
| `daily/stock_daily_indicator_calculator.py` | 换手率列优先从 qfq 文件读取 |
| `analyze_technical_trend.py` | 支持 `--strategy` 参数切换趋势跟踪/均值回归/波段/中性四种策略视角 |

---

## 🐛 Bug 修复

| 问题 | 修复 |
|------|------|
| `api/analysis.py` 中错误使用 `analyze_performance_forecast.py` 采集数据 | 改为正确的 `important_missing_data_collector.py` |
| Ollama API 参数名错误 (`max_tokens`) | 全部改为 `num_predict`，部分文件令牌上限提升至 8192 |
| 多个分析模块令牌数减半导致输出不完整 | 取消减半，使用完整 max_tokens |

---

## 🔒 安全改进

- `.gitignore` 新增 `config.py` 排除规则
- `config.example.py` 模板更新至 v1.2 配置结构（含 STRATEGY_PROMPTS）
- `trading_records.py` 保持空模板 + gitignore 保护

---

## 📊 版本对比

| | v1.1.0 | v1.2.0 |
|------|--------|--------|
| 模块总数 | 41 | 55 |
| 数据抓取入口 | 5 个独立脚本 | 1 个统一入口 + `--type` |
| 批量分析入口 | 3 个独立脚本 | 1 个统一入口 + `--mode` |
| 分析引擎 | 单层 LLM | 五维度 + 两层决策 |
| API 端点 | 4 个蓝图 | 6 个蓝图（+快速分析、回测） |
| 技术指标 | 12 个 | 16 个（+OBV, ATR, ADX, MFI） |
| 量化策略 | 基础信号 | 信号去重 + 实际执行追踪 |

---

**完整 changelog**: https://github.com/Leo-luxy/Floe/compare/v1.1.0...v1.2.0
