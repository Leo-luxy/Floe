# -*- coding: utf-8 -*-
"""15 分钟细粒度行情、选股第 5 步抢跑备选侧轨与短线/波段快速研判回归测试（纯离线）。"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
from flask import Flask

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import api.common as api_common
import api.stock_selection as sel_api
import data_hub
import intraday_15m
import selection_result_store as store
import stocks_filter.batch_backtest_filter as bf
import stocks_filter.step5_front_run as step5
from analyze_technical_trend import TechnicalTrendLLMAnalyzer
from calculate_technical_trend_ds import StockTechnicalTrendAnalyzer


def _trading_days_list(end_date_str="2026-11-20", n_days=18):
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d")
    days = []
    cur = end_dt
    while len(days) < n_days:
        if cur.weekday() < 5:
            days.append(cur.strftime("%Y-%m-%d"))
        cur -= timedelta(days=1)
    return list(reversed(days))


def _make_15m_df(days, base_price=10.0, bullish=True, spike=False):
    times = [
        "09:45", "10:00", "10:15", "10:30", "10:45", "11:00", "11:15", "11:30",
        "13:15", "13:30", "13:45", "14:00", "14:15", "14:30", "14:45", "15:00",
    ]
    rows = []
    px = float(base_price)
    for d_idx, day in enumerate(days):
        is_last = (d_idx == len(days) - 1)
        for t_idx, tm in enumerate(times):
            if bullish:
                step = 0.015 if not (is_last and t_idx >= 12) else 0.08
                o = px
                c = px + step
                h = c + 0.02
                l = o - 0.01
                vol = 120000.0 if (is_last and t_idx >= 12) else (80000.0 if t_idx >= 8 else 65000.0)
                px = c
            elif spike:
                if is_last:
                    if t_idx < 4:
                        o = px
                        c = px + 0.25
                        h = c + 0.05
                        l = o - 0.02
                        vol = 90000.0
                    else:
                        o = px
                        c = px - 0.08
                        h = o + 0.02
                        l = c - 0.02
                        vol = 150000.0
                    px = c
                else:
                    o = px
                    c = px + 0.005
                    h = c + 0.02
                    l = o - 0.02
                    vol = 50000.0
                    px = c
            else:
                # 震荡/弱势横盘
                delta = 0.02 if t_idx % 2 == 0 else -0.025
                o = px
                c = px + delta
                h = max(o, c) + 0.02
                l = min(o, c) - 0.02
                vol = 50000.0
                px = c

            rows.append({
                "datetime": f"{day} {tm}",
                "date": day,
                "open": round(o, 3),
                "high": round(h, 3),
                "low": round(l, 3),
                "close": round(c, 3),
                "volume": float(vol),
                "amount": round(((o + h + l + c) / 4.0) * vol, 2),
            })
    return pd.DataFrame(rows)


def _make_daily_indicators_csv(path, asof_dash="2026-11-20", ready=True, n_days=130):
    days = _trading_days_list(asof_dash, n_days=n_days)
    rows = []
    for idx, d in enumerate(days):
        c = 10.0 + idx * 0.03
        o = c - 0.05
        h = c + 0.05
        l = o - 0.04
        ma5 = c - 0.05 if ready else c - 0.30
        ma10 = c - 0.10
        ma20 = c - 0.20
        ma60 = c - 0.60
        ma120 = c - 1.00
        rows.append({
            "date": d,
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": 1000000.0,
            "MA5": round(ma5, 3),
            "MA10": round(ma10, 3),
            "MA20": round(ma20, 3),
            "MA60": round(ma60, 3),
            "MA120": round(ma120, 3),
            "volume_ratio": 1.25 if ready else 0.70,
            "ADX": 23.0 if ready else 14.0,
            "RSI": 60.0,
            "MACD_hist": 0.12 if ready else -0.08,
            "MACD": 0.25,
            "MACD_signal": 0.19,
            "MFI": 60.0,
            "ATR": 0.25,
            "BB_upper": round(c + 0.5, 2),
            "BB_middle": round(ma20, 2),
            "BB_lower": round(ma20 - 0.5, 2),
            "BB_pctB": 0.7,
            "Chaikin_MF": 0.1,
            "OBV": 1000000.0 + idx * 10000.0,
            "KDJ_K": 65.0,
            "KDJ_D": 60.0,
            "KDJ_J": 75.0,
            "CCI": 80.0,
        })
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)


class DataHub15mProvidersTest(unittest.TestCase):
    def setUp(self):
        data_hub.get_circuit_breaker().reset()
        self._saved_registry = {k: list(v) for k, v in data_hub.CAPABILITY_REGISTRY.items()}

    def tearDown(self):
        data_hub.CAPABILITY_REGISTRY.clear()
        data_hub.CAPABILITY_REGISTRY.update(self._saved_registry)
        data_hub.get_circuit_breaker().reset()

    def test_15m_capability_registered_and_parses_units_and_fallback(self):
        caps = data_hub.list_capabilities()
        self.assertEqual(caps["stock_kline_15m"], ["tencent", "sina", "eastmoney"])

        # 构造 32+ 根返回数据测试各源字段顺序及成交量归一（手->股 / 股->股）
        days = _trading_days_list("2026-11-20", 3)
        sample_df = _make_15m_df(days)

        tx_bars = [
            [r["datetime"].replace("-", "").replace(" ", "").replace(":", ""),
             str(r["open"]), str(r["close"]), str(r["high"]), str(r["low"]), str(r["volume"] / 100.0)]
            for _, r in sample_df.iterrows()
        ]
        tx_payload = {"data": {"sz000001": {"m15": tx_bars}}}

        sina_payload = [
            {"day": r["datetime"], "open": str(r["open"]), "high": str(r["high"]),
             "low": str(r["low"]), "close": str(r["close"]), "volume": str(r["volume"])}
            for _, r in sample_df.iterrows()
        ]

        em_klines = [
            f"{r['datetime']},{r['open']},{r['close']},{r['high']},{r['low']},{r['volume'] / 100.0},{r['amount']}"
            for _, r in sample_df.iterrows()
        ]
        em_payload = {"data": {"klines": em_klines}}

        fake_transport = mock.MagicMock()
        # 主源腾讯成功
        fake_transport.request_json.return_value = tx_payload
        with mock.patch("data_hub.providers.tencent.get_transport", return_value=fake_transport):
            df_tx, src_tx = data_hub.fetch_with_source("stock_kline_15m", symbol="000001.SZ", datalen=240)
        self.assertEqual(src_tx, "tencent")
        self.assertEqual(float(df_tx["volume"].iloc[0]), float(sample_df["volume"].iloc[0]))

        # 主源腾讯失败 -> 自动切换新浪
        fake_transport.request_json.side_effect = [ConnectionError("tx down"), sina_payload]
        with mock.patch("data_hub.providers.tencent.get_transport", return_value=fake_transport), \
             mock.patch("data_hub.providers.sina.get_transport", return_value=fake_transport):
            df_sina, src_sina = data_hub.fetch_with_source("stock_kline_15m", symbol="000001.SZ", datalen=240)
        self.assertEqual(src_sina, "sina")
        self.assertEqual(float(df_sina["volume"].iloc[0]), float(sample_df["volume"].iloc[0]))

        # 腾讯+新浪均失败 -> 自动切换东财
        fake_transport.request_json.side_effect = [ConnectionError("tx"), ConnectionError("sina"), em_payload]
        with mock.patch("data_hub.providers.tencent.get_transport", return_value=fake_transport), \
             mock.patch("data_hub.providers.sina.get_transport", return_value=fake_transport), \
             mock.patch("data_hub.providers.eastmoney.get_transport", return_value=fake_transport):
            df_em, src_em = data_hub.fetch_with_source("stock_kline_15m", symbol="000001.SZ", datalen=240)
        self.assertEqual(src_em, "eastmoney")
        self.assertEqual(float(df_em["volume"].iloc[0]), float(sample_df["volume"].iloc[0]))


class Intraday15mStorageAndAlignTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = os.path.join(self.tmp.name, "data")
        self.intraday_dir = os.path.join(self.tmp.name, "data_intraday", "15m")

    def test_rolling_15_days_qfq_alignment_cache_and_gc(self):
        ticker = "000001.SZ"
        days = _trading_days_list("2026-11-20", 18)
        raw_15m = _make_15m_df(days, base_price=20.0, bullish=True)

        # 构造前复权日线：最后一天发生 1:2 送转，前复权价为未复权的一半
        stock_dir = os.path.join(self.data_dir, ticker)
        os.makedirs(stock_dir, exist_ok=True)
        qfq_rows = []
        for idx, d in enumerate(days):
            day_last_close = float(raw_15m[raw_15m["date"] == d]["close"].iloc[-1])
            qfq_rows.append({"date": d, "close": round(day_last_close * 0.5, 2)})
        pd.DataFrame(qfq_rows).to_csv(os.path.join(stock_dir, f"{ticker}_qfq.csv"), index=False)

        with mock.patch("data_hub.fetch_with_source", return_value=(raw_15m, "tencent")) as m_fetch:
            df_out, src = intraday_15m.ensure_stock_15m(
                ticker,
                expected_asof="20261120",
                data_dir=self.data_dir,
                intraday_dir=self.intraday_dir,
            )
            self.assertEqual(src, "tencent")
            self.assertEqual(m_fetch.call_count, 1)
            # 18 天自动滚动裁剪为最近 15 个交易日（15 * 16 = 240 根）
            self.assertEqual(df_out["date"].nunique(), 15)
            self.assertEqual(len(df_out), 240)
            # 验证与日线前复权对齐（约 0.5 倍）
            self.assertAlmostEqual(float(df_out["close"].iloc[-1]), qfq_rows[-1]["close"], delta=0.05)

            # 第二次同截止日读取命中本地缓存，零网络请求
            df_cached, src2 = intraday_15m.ensure_stock_15m(
                ticker,
                expected_asof="20261120",
                data_dir=self.data_dir,
                intraday_dir=self.intraday_dir,
            )
            self.assertEqual(src2, "cache")
            self.assertEqual(m_fetch.call_count, 1)
            self.assertEqual(len(df_cached), 240)

        # 验证 GC 清理超过 10 天未更新的文件
        stale_file = os.path.join(self.intraday_dir, "600000.SH_15m.csv")
        Path(stale_file).write_text("datetime,date,open,high,low,close,volume,amount\n", encoding="utf-8")
        old_ts = time.time() - 12 * 86400
        os.utime(stale_file, (old_ts, old_ts))
        removed = intraday_15m.cleanup_stale_intraday_files(self.intraday_dir, max_age_days=10)
        self.assertEqual(removed, 1)
        self.assertFalse(os.path.isfile(stale_file))
        self.assertTrue(os.path.isfile(intraday_15m.get_stock_15m_path(ticker, self.intraday_dir)))


class FrontRunSelectionSidecarTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sel_dir = os.path.join(self.tmp.name, "stocks_filter")
        self.data_dir = os.path.join(self.tmp.name, "data")
        self.intraday_dir = os.path.join(self.tmp.name, "data_intraday", "15m")
        os.makedirs(self.sel_dir, exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)

        self.asof = "20261120"
        self.asof_dash = "2026-11-20"
        self.days = _trading_days_list(self.asof_dash, 16)

        # 构造 7 只初筛股票：
        # 600000.SH 已在 final_holdings（应排除）
        # 000001.SZ ~ 000004.SZ 均符合右侧蓄势+15m多头突破（最多取 Top 3）
        # 300001.SZ 冲高回落长上影派发（硬门槛淘汰）
        # 300002.SZ 日内震荡偏弱（低于 70 分淘汰）
        self.tickers = [
            "600000.SH", "000001.SZ", "000002.SZ", "000003.SZ",
            "000004.SZ", "300001.SZ", "300002.SZ",
        ]
        pd.DataFrame([
            {"股票代码": t, "股票名称": f"测试股{i}", "涨跌幅(%)": 2.5, "换手率(%)": 4.0}
            for i, t in enumerate(self.tickers)
        ]).to_csv(os.path.join(self.sel_dir, "stocks_daily_filtered.csv"), index=False, encoding="utf-8-sig")

        holdings_path = os.path.join(self.sel_dir, "final_holdings.csv")
        pd.DataFrame([{
            "股票代码": "600000.SH",
            "入场日期": "2026-11-10",
            "入场价格": 10.0,
            "当前日期": self.asof_dash,
            "当前价格": 11.0,
            "收益": 10.0,
            "离场类型": "final_close",
            "数据截止日": self.asof,
            "处理时间": "2026-11-20 15:30:00",
        }]).to_csv(holdings_path, index=False, encoding="utf-8-sig")
        with open(holdings_path, "rb") as fh:
            csv_sha = hashlib.sha256(fh.read()).hexdigest()
        self.status_path = os.path.join(self.sel_dir, "final_holdings_status.json")
        self.status_obj = {
            "completed": True, "valid": True, "void": False, "degraded": False,
            "state": "completed", "strategy": "simple", "params": bf.get_params("simple"),
            "data_asof": self.asof, "input_count": len(self.tickers),
            "processed": len(self.tickers), "holding": 1, "flat": len(self.tickers) - 1,
            "failed": 0, "holdings": 1, "input_tickers": self.tickers,
            "processed_tickers": self.tickers, "input_file": "stocks_daily_filtered.csv",
            "input_sha256": bf.file_hash(os.path.join(self.sel_dir, "stocks_daily_filtered.csv")),
            "source_manifest": {t: {} for t in self.tickers},
            "csv_sha256": csv_sha,
            "finished_at": "2026-11-20T15:35:00",
        }
        with open(self.status_path, "w", encoding="utf-8") as fh:
            json.dump(self.status_obj, fh, ensure_ascii=False)
        store.archive_daily(holdings_path, self.status_obj)

        for t in self.tickers:
            _make_daily_indicators_csv(
                os.path.join(self.data_dir, t, f"{t}_indicators.csv"),
                asof_dash=self.asof_dash,
                ready=(t != "300002.SZ"),
            )

    def test_front_run_caps_top3_filters_spike_and_preserves_holdings(self):
        before_csv = Path(os.path.join(self.sel_dir, "final_holdings.csv")).read_bytes()
        before_status = Path(self.status_path).read_bytes()

        def fake_fetch(cap, *, symbol, datalen=240, **kw):
            if symbol == "300001.SZ":
                return _make_15m_df(self.days, bullish=False, spike=True), "tencent"
            if symbol == "300002.SZ":
                return _make_15m_df(self.days, bullish=False, spike=False), "tencent"
            return _make_15m_df(self.days, bullish=True), "tencent"

        with mock.patch("data_hub.fetch_with_source", side_effect=fake_fetch):
            payload = step5.run_front_run_screen(
                selection_dir=self.sel_dir,
                data_dir=self.data_dir,
                intraday_dir=self.intraday_dir,
                sleep_seconds=0.0,
            )

        cands = payload["candidates"]
        tickers_out = [c["ticker"] for c in cands]
        # 严格最多 3 只，排除已在持仓的 600000.SH 和冲高回落的 300001.SZ
        self.assertEqual(len(cands), 3)
        self.assertNotIn("600000.SH", tickers_out)
        self.assertNotIn("300001.SZ", tickers_out)
        self.assertTrue(all(c["front_run_score"] >= 70.0 for c in cands))
        # 主选股文件与状态字节级零变动
        self.assertEqual(Path(os.path.join(self.sel_dir, "final_holdings.csv")).read_bytes(), before_csv)
        self.assertEqual(Path(self.status_path).read_bytes(), before_status)
        # 历史目录同步留存
        hist_fr = os.path.join(self.sel_dir, "selection_history", self.asof, "front_run.json")
        self.assertTrue(os.path.isfile(hist_fr))

        # 验证选股接口挂载 front_run（含当前结果与历史回看）
        app = Flask(__name__)
        app.register_blueprint(sel_api.stock_selection_bp)
        with mock.patch.object(sel_api, "SELECTION_DIR", self.sel_dir), \
             mock.patch.object(sel_api, "DATA_DIR", self.data_dir):
            client = app.test_client()
            res_cur = client.get("/stock_selection/get_result").get_json()
            self.assertTrue(res_cur["success"])
            self.assertEqual(len(res_cur["front_run"]["candidates"]), 3)
            res_hist = client.get(f"/stock_selection/history/{self.asof}").get_json()
            self.assertTrue(res_hist["success"])
            self.assertEqual(len(res_hist["front_run"]["candidates"]), 3)

    def test_front_run_does_not_force_fill_when_none_qualify_or_network_fails(self):
        with mock.patch("data_hub.fetch_with_source", side_effect=RuntimeError("network down")):
            payload = step5.run_front_run_screen(
                selection_dir=self.sel_dir,
                data_dir=self.data_dir,
                intraday_dir=self.intraday_dir,
                sleep_seconds=0.0,
            )
        self.assertEqual(payload["candidates"], [])
        self.assertTrue(payload["degraded"])

    def test_front_run_reads_indicators_from_selection_snapshot_dir(self):
        """第 4 步批筛把指标写入 .selection_snapshots/<run_id>/ 时，第 5 步能准确命中且拒绝陈旧主目录文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            sel_dir = os.path.join(tmp, "stocks_filter")
            data_dir = os.path.join(tmp, "data")
            intraday_dir = os.path.join(tmp, "data_intraday", "15m")
            run_id = "run_snap_001"
            snap_dir = os.path.join(data_dir, ".selection_snapshots", run_id)
            os.makedirs(sel_dir, exist_ok=True)
            os.makedirs(snap_dir, exist_ok=True)

            # 加入一只未进入快照、且主 data 目录仅有旧日期指标的干扰股 300003.SZ
            all_tickers = list(self.tickers) + ["300003.SZ"]
            pd.DataFrame([
                {"股票代码": t, "股票名称": f"快照股{i}", "涨跌幅(%)": 2.2, "换手率(%)": 3.5}
                for i, t in enumerate(all_tickers)
            ]).to_csv(os.path.join(sel_dir, "stocks_daily_filtered.csv"), index=False, encoding="utf-8-sig")

            holdings_path = os.path.join(sel_dir, "final_holdings.csv")
            pd.DataFrame([{
                "股票代码": "600000.SH",
                "入场日期": "2026-11-10",
                "入场价格": 10.0,
                "当前日期": self.asof_dash,
                "当前价格": 11.0,
                "收益": 10.0,
                "离场类型": "final_close",
                "数据截止日": self.asof,
                "处理时间": "2026-11-20 15:30:00",
            }]).to_csv(holdings_path, index=False, encoding="utf-8-sig")
            with open(holdings_path, "rb") as fh:
                csv_sha = hashlib.sha256(fh.read()).hexdigest()

            status_path = os.path.join(sel_dir, "final_holdings_status.json")
            status_obj = {
                "completed": True, "valid": True, "void": False, "degraded": False,
                "state": "completed", "strategy": "simple", "params": bf.get_params("simple"),
                "data_asof": self.asof, "run_id": run_id,
                "input_count": len(all_tickers), "processed": len(all_tickers),
                "holding": 1, "flat": len(all_tickers) - 1, "failed": 0, "holdings": 1,
                "input_tickers": all_tickers, "processed_tickers": all_tickers,
                "input_file": "stocks_daily_filtered.csv",
                "input_sha256": bf.file_hash(os.path.join(sel_dir, "stocks_daily_filtered.csv")),
                "source_manifest": {t: {} for t in all_tickers},
                "csv_sha256": csv_sha,
                "finished_at": "2026-11-20T15:35:00",
            }
            with open(status_path, "w", encoding="utf-8") as fh:
                json.dump(status_obj, fh, ensure_ascii=False)

            # 主目录仅放 _qfq.csv（不放当日 _indicators.csv），模仿批筛隔离场景
            qfq_days = _trading_days_list(self.asof_dash, n_days=10)
            qfq_df = pd.DataFrame([{"date": d, "close": round(10.0 + idx * 0.1, 2)} for idx, d in enumerate(qfq_days)])
            for t in all_tickers:
                os.makedirs(os.path.join(data_dir, t), exist_ok=True)
                qfq_df.to_csv(os.path.join(data_dir, t, f"{t}_qfq.csv"), index=False)

            # 干扰股 300003.SZ 在主目录只有旧日期 2026-10-15 指标
            _make_daily_indicators_csv(
                os.path.join(data_dir, "300003.SZ", "300003.SZ_indicators.csv"),
                asof_dash="2026-10-15",
                ready=True,
            )

            # 快照目录写入 self.tickers 当日最新指标与截断行情
            for t in self.tickers:
                _make_daily_indicators_csv(
                    os.path.join(snap_dir, t, f"{t}_indicators.csv"),
                    asof_dash=self.asof_dash,
                    ready=(t != "300002.SZ"),
                )
                qfq_df.to_csv(os.path.join(snap_dir, t, f"{t}_qfq.csv"), index=False)

            before_csv = Path(holdings_path).read_bytes()
            before_status = Path(status_path).read_bytes()

            def fake_fetch(cap, *, symbol, datalen=240, **kw):
                if symbol == "300001.SZ":
                    return _make_15m_df(self.days, bullish=False, spike=True), "tencent"
                if symbol == "300002.SZ":
                    return _make_15m_df(self.days, bullish=False, spike=False), "tencent"
                return _make_15m_df(self.days, bullish=True), "tencent"

            with mock.patch("data_hub.fetch_with_source", side_effect=fake_fetch):
                payload = step5.run_front_run_screen(
                    selection_dir=sel_dir,
                    data_dir=data_dir,
                    intraday_dir=intraday_dir,
                    sleep_seconds=0.0,
                )

            self.assertGreaterEqual(payload["daily_ready_total"], 3)
            self.assertGreaterEqual(payload["screened_pool_count"], 3)
            cands = payload["candidates"]
            tickers_out = [c["ticker"] for c in cands]
            self.assertEqual(len(cands), 3)
            self.assertNotIn("600000.SH", tickers_out)
            self.assertNotIn("300003.SZ", tickers_out)
            self.assertEqual(Path(holdings_path).read_bytes(), before_csv)
            self.assertEqual(Path(status_path).read_bytes(), before_status)


class QuickAnalysis15mRoutingTest(unittest.TestCase):
    def test_quick_task_routes_15m_only_for_short_and_medium(self):
        recorded = []

        def fake_execute(task_id, full_code, steps, label):
            recorded.append((task_id, steps))
            return True

        with mock.patch.object(api_common, "_execute_steps", side_effect=fake_execute):
            api_common.run_quick_task("q_short", "000001", "daily", "short")
            api_common.run_quick_task("q_med", "000001", "daily", "medium")
            api_common.run_quick_task("q_long", "000001", "daily", "long")
            api_common.run_analysis_task("full_init", "000001", "init")

        short_steps = recorded[0][1]
        med_steps = recorded[1][1]
        long_steps = recorded[2][1]
        init_steps = recorded[3][1]

        self.assertTrue(any("intraday_15m.py" in str(s[1]) for s in short_steps))
        self.assertTrue(any("--include-15m" in str(s[1]) for s in short_steps))
        self.assertTrue(any("intraday_15m.py" in str(s[1]) for s in med_steps))
        self.assertTrue(any("--include-15m" in str(s[1]) for s in med_steps))
        self.assertFalse(any("intraday_15m.py" in str(s[1]) for s in long_steps))
        self.assertFalse(any("--include-15m" in str(s[1]) for s in long_steps))
        self.assertFalse(any("intraday_15m" in str(s[1]) for s in init_steps))

    def test_trend_analyzer_and_llm_prompt_inject_15m_only_for_short_and_swing(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            intraday_dir = os.path.join(tmp, "data_intraday", "15m")
            ticker = "000001.SZ"
            ind_path = os.path.join(data_dir, ticker, f"{ticker}_indicators.csv")
            _make_daily_indicators_csv(ind_path, asof_dash="2026-11-20", ready=True, n_days=90)

            days = _trading_days_list("2026-11-20", 15)
            df_15m = _make_15m_df(days, bullish=True)
            intraday_15m._atomic_write_csv(df_15m, intraday_15m.get_stock_15m_path(ticker, intraday_dir))

            with mock.patch("calculate_technical_trend_ds.DATA_DIR", data_dir), \
                 mock.patch("analyze_technical_trend.DATA_DIR", data_dir):
                analyzer = StockTechnicalTrendAnalyzer(ind_path, include_15m=True, intraday_dir=intraday_dir)
                report = analyzer.run_analysis()
                self.assertIn("intraday_15m", report)
                self.assertEqual(report["multi_timeframe"].get("intraday_15m_trend"), report["intraday_15m"]["trend_15m"])

                short_llm = TechnicalTrendLLMAnalyzer(ticker, strategy="trend_following")
                short_llm.load_technical_trend_data()
                short_prompt = short_llm.generate_ai_prompt()
                self.assertIn("15分钟细粒度日内结构", short_prompt)

                long_llm = TechnicalTrendLLMAnalyzer(ticker, strategy="neutral")
                long_llm.load_technical_trend_data()
                long_prompt = long_llm.generate_ai_prompt()
                self.assertNotIn("15分钟细粒度日内结构", long_prompt)


if __name__ == "__main__":
    unittest.main()
