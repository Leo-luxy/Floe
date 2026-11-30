"""验证快速研判结论前置提示词与完整分析/归档中心按日期分组总报告逻辑。"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime
from unittest import mock

from flask import Flask

from analyze_technical_trend import TechnicalTrendLLMAnalyzer
from api import analysis as analysis_api
from api import common as api_common
from api import quick_analysis as quick_analysis_api
from api import report_viewer as report_viewer_api


class QuickTrendPromptAndReportOrderTests(unittest.TestCase):
    """验证快速研判系统提示词、提示词板块顺序与生成 Markdown 顺序。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ticker = "300433.SZ"
        stock_dir = os.path.join(self.tmp.name, self.ticker)
        os.makedirs(stock_dir, exist_ok=True)

        trend_payload = {
            "meta": {"last_data_date": "2026-11-28"},
            "technical_indicators": {
                "close": 22.26,
                "MA5": 21.47,
                "MA10": 19.8,
                "MA20": 17.99,
                "RSI": 76.72,
                "DIF": 1.4782,
                "DEA": 0.9902,
                "K": 83.91,
                "D": 81.9,
                "J": 87.93,
                "ATR": 1.24,
                "OBV": 1330577584.0,
                "ADX": 36.23,
            },
            "indicator_trends": {"MA": "多头排列"},
            "trend_confidence": {"多头": 0.72},
            "trading_signal": {"action": "HOLD", "confidence": 0.65, "reason": "趋势强但短期超买"},
            "multi_timeframe": {"weekly_trend": "BULLISH", "daily_trend": "BULLISH", "divergence": "无"},
            "consistency_score": 0.55,
            "market_snapshot": "当前处于强势多头趋势中",
            "intraday_15m": {
                "trend_15m": "BULLISH",
                "last_datetime": "2026-11-28 15:00",
                "bars_count": 240,
                "ma5_15m": 22.1,
                "ma20_15m": 21.8,
                "ma20_slope_pct": 0.45,
                "ma60_15m": 21.2,
                "macd_hist_15m": 0.12,
                "rsi_15m": 62.3,
                "close_pos_in_day": 0.78,
                "up_down_vol_ratio": 1.35,
                "pm_vs_am_vol_ratio": 0.95,
                "tail_4bars_ret_pct": 0.5,
                "tail_vol_ratio": 1.1,
                "is_distribution_spike": False,
                "dense_support_15m": 21.6,
                "resistance_15m": 22.9,
                "top_divergence_15m": False,
                "bottom_divergence_15m": False,
            },
        }
        with open(os.path.join(stock_dir, f"{self.ticker}_technical_trend_analysis.json"), "w", encoding="utf-8") as f:
            json.dump(trend_payload, f, ensure_ascii=False)

        with open(os.path.join(stock_dir, f"{self.ticker}_company_basic.json"), "w", encoding="utf-8") as f:
            json.dump({"basic_info": {"公司简称": "蓝思科技", "板块名称层级": "消费电子"}}, f, ensure_ascii=False)

    def test_prompt_section_order_and_full_retention(self):
        with mock.patch("analyze_technical_trend.DATA_DIR", self.tmp.name):
            analyzer = TechnicalTrendLLMAnalyzer(self.ticker, strategy="trend_following")
            self.assertTrue(analyzer.load_technical_trend_data())
            analyzer.get_stock_info()
            prompt = analyzer.generate_ai_prompt()

        expected_sections = [
            "【趋势定性】",
            "【多空信号表】",
            "【关键价位】",
            "【风险与仓位管理】",
            "【止损和止盈】",
            "【具体交易策略】",
            "【核心逻辑一句话】",
        ]
        positions = [prompt.index(sec) for sec in expected_sections]
        self.assertEqual(positions, sorted(positions), "提示词板块应保持原版顺序")
        for keyword in (
            "15分钟细粒度日内结构",
            "强支撑1",
            "强阻力1",
            "逐笔止损建议",
            "整体止盈策略",
            "动态调整条件",
            "置信度：0-100%",
        ):
            self.assertIn(keyword, prompt)

    def test_system_prompt_is_original_and_ai_result_is_first_in_md(self):
        captured = {}

        class FakeClient:
            def __init__(self, host=None):
                captured["host"] = host

            def chat(self, model=None, messages=None, options=None):
                captured["messages"] = messages
                return {"message": {"content": "### 【核心逻辑一句话】\n等待回踩确认后轻仓介入。"}}

        fake_ollama = types.SimpleNamespace(Client=FakeClient)
        with mock.patch("analyze_technical_trend.DATA_DIR", self.tmp.name), \
             mock.patch.dict(sys.modules, {"ollama": fake_ollama}):
            analyzer = TechnicalTrendLLMAnalyzer(self.ticker, strategy="trend_following")
            analyzer.load_technical_trend_data()
            analyzer.get_stock_info()
            analyzer.trading_records = [{"date": "2026-11-20", "type": "buy", "price": 21.0, "shares": 100}]
            analyzer.position = analyzer.calculate_position()
            reply = analyzer.get_ai_analysis("test prompt")
            md_path = analyzer.save_analysis_to_md(reply)

        sys_msg = captured["messages"][0]["content"]
        self.assertEqual(sys_msg, "你是一位专业的金融分析师，擅长股票技术分析和投资建议。")

        md_text = pathlib.Path(md_path).read_text(encoding="utf-8")
        # 仅将 AI技术趋势分析结果 提到最前面，其余数据块按原顺序全部保留
        self.assertLess(md_text.index("## AI技术趋势分析结果"), md_text.index("## 分析时间"))
        self.assertLess(md_text.index("## 分析时间"), md_text.index("## 股票基本信息"))
        self.assertLess(md_text.index("## 股票基本信息"), md_text.index("## 技术指标数据"))
        self.assertLess(md_text.index("## 技术指标数据"), md_text.index("## 技术趋势分析摘要"))
        self.assertLess(md_text.index("## 技术趋势分析摘要"), md_text.index("## 交易记录与持仓情况"))
        for marker in ("当前价格: 22.26 元", "MA5:", "ADX:", "15分钟日内结构:"):
            self.assertIn(marker, md_text)


class ReportsGroupingApiTests(unittest.TestCase):
    """验证 /api/reports 与 /api/stock_reports 的总报告筛选和按日期排布契约。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ticker = "600313.SH"
        self.stock_dir = os.path.join(self.tmp.name, self.ticker)
        os.makedirs(self.stock_dir, exist_ok=True)

        # 构造两次完整运行（06-02 与 06-06）产生的总报告 + 各类子报告 + prompt_info
        files = [
            f"{self.ticker}_comprehensive_analysis_20260602.md",
            f"{self.ticker}_final_decision_20260602.md",
            f"{self.ticker}_financial_analysis_20260602.md",
            f"{self.ticker}_peer_comparison_20260602.md",
            f"{self.ticker}_comprehensive_analysis_20260606.md",
            f"{self.ticker}_final_decision_20260606.md",
            f"{self.ticker}_financial_analysis_20260606.md",
            f"{self.ticker}_fund_flow_analysis_20260606.md",
            f"{self.ticker}_peer_comparison_20260606.md",
            f"{self.ticker}_technical_trend_llm_analysis_20260605.md",
            f"{self.ticker}_prompt_info_20260606.md",
        ]
        for fname in files:
            with open(os.path.join(self.stock_dir, fname), "w", encoding="utf-8") as f:
                f.write(f"# {fname}\n")

        self.app = Flask(__name__)
        self.app.register_blueprint(analysis_api.analysis_bp, url_prefix="/api")
        self.app.register_blueprint(report_viewer_api.report_viewer_bp, url_prefix="/api")
        self.client = self.app.test_client()

    def test_full_analysis_reports_only_shows_summary_grouped_by_date(self):
        with mock.patch.object(analysis_api, "DATA_ROOT", self.tmp.name):
            resp = self.client.get("/api/reports/600313")
        payload = resp.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["scope"], "summary")
        self.assertEqual(payload["sub_report_count"], 6)
        self.assertEqual([g["date"] for g in payload["groups"]], ["2026-06-06", "2026-06-02"])

        # 每天内部优先 comprehensive_analysis，其次 final_decision，且不含任何子报告或 prompt_info
        self.assertEqual(
            [r["name"] for r in payload["groups"][0]["reports"]],
            [
                f"{self.ticker}_comprehensive_analysis_20260606.md",
                f"{self.ticker}_final_decision_20260606.md",
            ],
        )
        self.assertEqual(
            [r["name"] for r in payload["groups"][1]["reports"]],
            [
                f"{self.ticker}_comprehensive_analysis_20260602.md",
                f"{self.ticker}_final_decision_20260602.md",
            ],
        )
        for item in payload["reports"]:
            self.assertTrue(item["is_summary"])
            self.assertNotIn("\\", item["path"])

    def test_report_archive_contains_all_dates_and_sub_reports(self):
        with mock.patch("config.DATA_DIR", self.tmp.name):
            resp = self.client.get("/api/stock_reports/600313.SH")
        payload = resp.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual([g["date"] for g in payload["groups"]], ["2026-06-06", "2026-06-05", "2026-06-02"])

        all_names = [r["name"] for r in payload["reports"]]
        # 两个日期的同名子报告（如 financial_analysis 与 peer_comparison）必须同时保留
        self.assertIn(f"{self.ticker}_financial_analysis_20260602.md", all_names)
        self.assertIn(f"{self.ticker}_financial_analysis_20260606.md", all_names)
        self.assertIn(f"{self.ticker}_peer_comparison_20260602.md", all_names)
        self.assertIn(f"{self.ticker}_final_decision_20260606.md", all_names)
        self.assertNotIn(f"{self.ticker}_prompt_info_20260606.md", all_names)

        # 每个日期内总报告排在子报告前面
        day_0606 = payload["groups"][0]["reports"]
        self.assertTrue(day_0606[0]["is_summary"])
        self.assertTrue(day_0606[1]["is_summary"])
        self.assertFalse(day_0606[2]["is_summary"])


class CleanupOldSubreportsTests(unittest.TestCase):
    """验证存在新的完整分析总报告后，仅清理更早日期的旧子报告并保留跨午夜与无总报告场景。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ticker = "600313.SH"
        self.stock_dir = os.path.join(self.tmp.name, self.ticker)
        os.makedirs(self.stock_dir, exist_ok=True)

    def _touch_report(self, filename: str, dt: datetime):
        path = os.path.join(self.stock_dir, filename)
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"# {filename}\n")
        ts = dt.timestamp()
        os.utime(path, (ts, ts))
        return path

    def test_removes_older_subreports_keeps_old_summaries_and_newer_quick_reports(self):
        self._touch_report(f"{self.ticker}_comprehensive_analysis_20260602.md", datetime(2026, 6, 2, 11, 32))
        self._touch_report(f"{self.ticker}_final_decision_20260602.md", datetime(2026, 6, 2, 11, 30))
        self._touch_report(f"{self.ticker}_financial_analysis_20260602.md", datetime(2026, 6, 2, 11, 15))
        self._touch_report(f"{self.ticker}_peer_comparison_20260602.md", datetime(2026, 6, 2, 11, 22))
        self._touch_report(f"{self.ticker}_comprehensive_analysis_20260606.md", datetime(2026, 6, 6, 11, 51))
        self._touch_report(f"{self.ticker}_final_decision_20260606.md", datetime(2026, 6, 6, 11, 49))
        self._touch_report(f"{self.ticker}_financial_analysis_20260606.md", datetime(2026, 6, 6, 11, 33))
        self._touch_report(f"{self.ticker}_technical_trend_llm_analysis_20260608.md", datetime(2026, 6, 8, 9, 30))

        removed = api_common.cleanup_old_full_analysis_subreports(self.stock_dir, self.ticker)
        self.assertEqual(
            removed,
            [
                f"{self.ticker}_financial_analysis_20260602.md",
                f"{self.ticker}_peer_comparison_20260602.md",
            ],
        )
        remaining = set(os.listdir(self.stock_dir))
        self.assertIn(f"{self.ticker}_comprehensive_analysis_20260602.md", remaining)
        self.assertIn(f"{self.ticker}_final_decision_20260602.md", remaining)
        self.assertIn(f"{self.ticker}_comprehensive_analysis_20260606.md", remaining)
        self.assertIn(f"{self.ticker}_final_decision_20260606.md", remaining)
        self.assertIn(f"{self.ticker}_financial_analysis_20260606.md", remaining)
        self.assertIn(f"{self.ticker}_technical_trend_llm_analysis_20260608.md", remaining)

    def test_preserves_cross_midnight_same_run_subreports(self):
        self._touch_report(f"{self.ticker}_financial_analysis_20260605.md", datetime(2026, 6, 5, 23, 55))
        self._touch_report(f"{self.ticker}_peer_comparison_20260605.md", datetime(2026, 6, 5, 23, 58))
        self._touch_report(f"{self.ticker}_comprehensive_analysis_20260606.md", datetime(2026, 6, 6, 0, 8))

        removed = api_common.cleanup_old_full_analysis_subreports(self.stock_dir, self.ticker)
        self.assertEqual(removed, [])
        self.assertEqual(len(os.listdir(self.stock_dir)), 3)

    def test_no_summary_report_deletes_nothing(self):
        self._touch_report(f"{self.ticker}_financial_analysis_20260602.md", datetime(2026, 6, 2, 11, 15))
        self._touch_report(f"{self.ticker}_technical_trend_llm_analysis_20260605.md", datetime(2026, 6, 5, 10, 0))

        removed = api_common.cleanup_old_full_analysis_subreports(self.stock_dir, self.ticker)
        self.assertEqual(removed, [])
        self.assertEqual(len(os.listdir(self.stock_dir)), 2)


class QuickTaskPriceOnlyModeTests(unittest.TestCase):
    """验证快速研判仅更新 K 线行情与技术指标（--mode price），不耦合资金流等易波动非必须接口。"""

    def test_quick_task_uses_mode_price_for_all_strategies(self):
        captured = []

        def fake_execute_steps(task_id, full_stock_code, steps, label):
            captured.append((task_id, full_stock_code, steps))
            return True

        with mock.patch.object(api_common, "_execute_steps", side_effect=fake_execute_steps):
            for mode in ("short", "medium", "long"):
                api_common.run_quick_task(f"test_{mode}", "600410", "daily", strategy_mode=mode)

        self.assertEqual(len(captured), 3)
        for task_id, full_stock_code, steps in captured:
            self.assertEqual(full_stock_code, "600410.SH")
            first_cmd = steps[0][1]
            self.assertIn("check_data_updates.py --mode price", first_cmd)
            self.assertNotIn("--mode daily", first_cmd)

    def test_quick_reports_distinguish_short_medium_long_and_preserve_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            ticker = "300433.SZ"
            stock_dir = os.path.join(tmp, ticker)
            os.makedirs(stock_dir, exist_ok=True)
            trend_payload = {
                "meta": {"last_data_date": "2026-11-30"},
                "technical_indicators": {"close": 22.0, "MA5": 21.8, "MA10": 21.2, "MA20": 20.5, "RSI": 58.0, "DIF": 0.2, "DEA": 0.1, "K": 60.0, "D": 55.0, "J": 70.0, "ATR": 0.8, "OBV": 1000.0, "ADX": 28.0},
                "trading_signal": {"action": "HOLD", "confidence": 0.6},
                "multi_timeframe": {"weekly_trend": "BULLISH", "daily_trend": "BULLISH"},
            }
            with open(os.path.join(stock_dir, f"{ticker}_technical_trend_analysis.json"), "w", encoding="utf-8") as f:
                json.dump(trend_payload, f, ensure_ascii=False)
            with open(os.path.join(stock_dir, f"{ticker}_company_basic.json"), "w", encoding="utf-8") as f:
                json.dump({"basic_info": {"公司简称": "蓝思科技"}}, f, ensure_ascii=False)

            saved_paths = {}
            with mock.patch("analyze_technical_trend.DATA_DIR", tmp):
                for strat, tag in (("trend_following", "short"), ("swing", "medium"), ("neutral", "long")):
                    analyzer = TechnicalTrendLLMAnalyzer(ticker, strategy=strat)
                    self.assertTrue(analyzer.load_technical_trend_data())
                    analyzer.get_stock_info()
                    prompt_path = analyzer.save_prompt_to_local("p")
                    md_path = analyzer.save_analysis_to_md(f"结论-{tag}")
                    saved_paths[tag] = (prompt_path, md_path)

            # 同日生成互不覆盖，文件名、标题与归档标签均清晰区分
            for tag, expected_title, expected_label in (
                ("short", "短线·短期交易", "技术趋势 AI 分析（短线）"),
                ("medium", "中线·中期持仓", "技术趋势 AI 分析（中线）"),
                ("long", "长线·长期投资", "技术趋势 AI 分析（长线）"),
            ):
                p_path, m_path = saved_paths[tag]
                self.assertIn(f"_technical_trend_prompt_{tag}_", os.path.basename(p_path))
                self.assertIn(f"_technical_trend_llm_analysis_{tag}_", os.path.basename(m_path))
                self.assertTrue(os.path.exists(p_path))
                self.assertTrue(os.path.exists(m_path))
                text = pathlib.Path(m_path).read_text(encoding="utf-8")
                self.assertIn(expected_title, text.splitlines()[0])
                parsed = api_common.parse_stock_report_file(ticker, os.path.basename(m_path), m_path)
                self.assertEqual(parsed["label"], expected_label)

            # 即使短线文件 mtime 更新，指定 strategy_mode=medium 仍精准命中中线报告
            now_ts = time.time()
            os.utime(saved_paths["medium"][1], (now_ts - 120, now_ts - 120))
            os.utime(saved_paths["short"][1], (now_ts, now_ts))

            app = Flask(__name__)
            app.register_blueprint(quick_analysis_api.quick_analysis_bp, url_prefix="/api")
            client = app.test_client()
            with mock.patch("config.DATA_DIR", tmp):
                res_med = client.get("/api/quick_report/300433?strategy_mode=medium").get_json()
                res_short = client.get("/api/quick_report/300433?strategy_mode=short").get_json()
                res_long = client.get("/api/quick_report/300433?strategy_mode=long").get_json()
            self.assertIn("_medium_", res_med["report_path"])
            self.assertIn("_short_", res_short["report_path"])
            self.assertIn("_long_", res_long["report_path"])

            # 兼容历史无后缀文件
            legacy_file = os.path.join(stock_dir, f"{ticker}_technical_trend_llm_analysis_20260601.md")
            pathlib.Path(legacy_file).write_text("# legacy\n", encoding="utf-8")
            parsed_legacy = api_common.parse_stock_report_file(ticker, os.path.basename(legacy_file), legacy_file)
            self.assertEqual(parsed_legacy["label"], "技术趋势 AI 分析")


@unittest.skipUnless(shutil.which("node"), "需要Node验证前端报告分组渲染")
class FrontendReportRenderingTests(unittest.TestCase):
    """用 Node VM 验证 loadReports 与 loadStockReports 的按日期渲染行为。"""

    @classmethod
    def setUpClass(cls):
        cls.source = (pathlib.Path(__file__).resolve().parents[1] / "templates" / "index.html").read_text(encoding="utf-8")

    def test_load_reports_and_archive_render_date_groups(self):
        script_start = self.source.rindex("<script>") + len("<script>")
        script_end = self.source.rindex("</script>")
        script_body = self.source[script_start:script_end]
        harness = """
const vm = require('node:vm');
const nodes = new Map();
function el(id) {
  if (!nodes.has(id)) {
    nodes.set(id, {
      id, innerHTML: '', textContent: '', value: '', style: {}, className: '',
      dataset: {}, classList: { toggle: () => {}, add: () => {}, remove: () => {} },
      appendChild: () => {}
    });
  }
  return nodes.get(id);
}
el('stock-code').value = '600313';
const context = {
  document: {
    documentElement: { getAttribute: () => 'light', setAttribute: () => {} },
    getElementById: el,
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: () => ({ className: '', innerHTML: '', style: {}, remove: () => {} })
  },
  window: {},
  localStorage: { getItem: () => null, setItem: () => {} },
  marked: { parse: (s) => s },
  fetch: (url) => {
    if (url.startsWith('/api/reports/')) {
      return Promise.resolve({
        json: () => Promise.resolve({
          success: true,
          sub_report_count: 6,
          reports: [
            { name: '600313.SH_comprehensive_analysis_20260606.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260606.md', size: 2048, date: '2026-06-06', date_key: '20260606', time_str: '11:30', label: '股票综合分析总报告（含各子报告）', report_type: 'comprehensive_analysis', is_summary: true },
            { name: '600313.SH_comprehensive_analysis_20260602.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260602.md', size: 1024, date: '2026-06-02', date_key: '20260602', time_str: '10:00', label: '股票综合分析总报告（含各子报告）', report_type: 'comprehensive_analysis', is_summary: true }
          ],
          groups: [
            { date: '2026-06-06', date_key: '20260606', reports: [{ name: '600313.SH_comprehensive_analysis_20260606.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260606.md', size: 2048, date: '2026-06-06', date_key: '20260606', time_str: '11:30', label: '股票综合分析总报告（含各子报告）', report_type: 'comprehensive_analysis', is_summary: true }] },
            { date: '2026-06-02', date_key: '20260602', reports: [{ name: '600313.SH_comprehensive_analysis_20260602.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260602.md', size: 1024, date: '2026-06-02', date_key: '20260602', time_str: '10:00', label: '股票综合分析总报告（含各子报告）', report_type: 'comprehensive_analysis', is_summary: true }] }
          ]
        })
      });
    }
    if (url.startsWith('/api/stock_reports/')) {
      return Promise.resolve({
        json: () => Promise.resolve({
          success: true,
          reports: [{ name: '600313.SH_comprehensive_analysis_20260606.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260606.md', size: 2048, date: '2026-06-06', date_key: '20260606', label: '股票综合分析总报告（含各子报告）', is_summary: true }],
          groups: [
            {
              date: '2026-06-06',
              date_key: '20260606',
              reports: [
                { name: '600313.SH_comprehensive_analysis_20260606.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260606.md', size: 2048, date: '2026-06-06', date_key: '20260606', label: '股票综合分析总报告（含各子报告）', is_summary: true },
                { name: '600313.SH_financial_analysis_20260606.md', path: '600313.SH/600313.SH_financial_analysis_20260606.md', size: 1536, date: '2026-06-06', date_key: '20260606', label: '财务报表分析', is_summary: false }
              ]
            }
          ]
        })
      });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ success: true, content: '# ok' }) });
  },
  setTimeout: () => {},
  console
};
vm.createContext(context);
vm.runInContext(SOURCE, context);
context.loadReports();
context.loadStockReports('600313.SH', '农发种业');
setImmediate(() => {
  setImmediate(() => {
    console.log(JSON.stringify({
      fullHtml: el('reports-container-old').innerHTML,
      archiveHtml: el('reports-container').innerHTML,
      currentReport: el('current-report-name').textContent
    }));
  });
});
""".replace("SOURCE", json.dumps(script_body))
        res = subprocess.run([shutil.which("node"), "-e", harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertIn("2026-06-06", out["fullHtml"])
        self.assertIn("2026-06-02", out["fullHtml"])
        self.assertLess(out["fullHtml"].index("2026-06-06"), out["fullHtml"].index("2026-06-02"))
        self.assertIn("股票综合分析总报告", out["fullHtml"])
        self.assertIn("总报告", out["archiveHtml"])
        self.assertIn("子报告", out["archiveHtml"])
        self.assertEqual(out["currentReport"], "600313.SH/600313.SH_comprehensive_analysis_20260606.md")

    def test_archive_defaults_to_latest_summary_even_when_newer_date_has_only_subreport(self):
        script_start = self.source.rindex("<script>") + len("<script>")
        script_end = self.source.rindex("</script>")
        script_body = self.source[script_start:script_end]
        harness = """
const vm = require('node:vm');
const nodes = new Map();
function el(id) {
  if (!nodes.has(id)) {
    nodes.set(id, {
      id, innerHTML: '', textContent: '', value: '', style: {}, className: '',
      dataset: {}, classList: { toggle: () => {}, add: () => {}, remove: () => {} },
      appendChild: () => {}
    });
  }
  return nodes.get(id);
}
const context = {
  document: {
    documentElement: { getAttribute: () => 'light', setAttribute: () => {} },
    getElementById: el,
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: () => ({ className: '', innerHTML: '', style: {}, remove: () => {} })
  },
  window: {},
  localStorage: { getItem: () => null, setItem: () => {} },
  marked: { parse: (s) => s },
  fetch: (url) => {
    if (url.startsWith('/api/stock_reports/')) {
      return Promise.resolve({
        json: () => Promise.resolve({
          success: true,
          reports: [
            { name: '600313.SH_technical_trend_llm_analysis_20260608.md', path: '600313.SH/600313.SH_technical_trend_llm_analysis_20260608.md', size: 1024, date: '2026-06-08', date_key: '20260608', label: '技术趋势 AI 分析', is_summary: false },
            { name: '600313.SH_comprehensive_analysis_20260606.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260606.md', size: 2048, date: '2026-06-06', date_key: '20260606', label: '股票综合分析总报告（含各子报告）', is_summary: true },
            { name: '600313.SH_financial_analysis_20260606.md', path: '600313.SH/600313.SH_financial_analysis_20260606.md', size: 1536, date: '2026-06-06', date_key: '20260606', label: '财务报表分析', is_summary: false }
          ],
          groups: [
            {
              date: '2026-06-08',
              date_key: '20260608',
              reports: [
                { name: '600313.SH_technical_trend_llm_analysis_20260608.md', path: '600313.SH/600313.SH_technical_trend_llm_analysis_20260608.md', size: 1024, date: '2026-06-08', date_key: '20260608', label: '技术趋势 AI 分析', is_summary: false }
              ]
            },
            {
              date: '2026-06-06',
              date_key: '20260606',
              reports: [
                { name: '600313.SH_comprehensive_analysis_20260606.md', path: '600313.SH/600313.SH_comprehensive_analysis_20260606.md', size: 2048, date: '2026-06-06', date_key: '20260606', label: '股票综合分析总报告（含各子报告）', is_summary: true },
                { name: '600313.SH_financial_analysis_20260606.md', path: '600313.SH/600313.SH_financial_analysis_20260606.md', size: 1536, date: '2026-06-06', date_key: '20260606', label: '财务报表分析', is_summary: false }
              ]
            }
          ]
        })
      });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({ success: true, content: '# ok' }) });
  },
  setTimeout: () => {},
  console
};
vm.createContext(context);
vm.runInContext(SOURCE, context);
context.loadStockReports('600313.SH', '农发种业');
setImmediate(() => {
  setImmediate(() => {
    console.log(JSON.stringify({
      archiveHtml: el('reports-container').innerHTML,
      currentReport: el('current-report-name').textContent
    }));
  });
});
""".replace("SOURCE", json.dumps(script_body))
        res = subprocess.run([shutil.which("node"), "-e", harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertLess(out["archiveHtml"].index("2026-06-08"), out["archiveHtml"].index("2026-06-06"))
        self.assertEqual(out["currentReport"], "600313.SH/600313.SH_comprehensive_analysis_20260606.md")
        self.assertIn(
            'archive-rep-item active"\n                                         data-path="600313.SH/600313.SH_comprehensive_analysis_20260606.md"',
            out["archiveHtml"],
        )


if __name__ == "__main__":
    unittest.main()
