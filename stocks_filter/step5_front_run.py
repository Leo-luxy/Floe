#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
step5_front_run.py
选股第 5 步侧轨：从通过第 3 步初筛、但未进入第 4 步最终持仓的股票中，
先用本地日线指标做零网络请求右侧蓄势底座预筛，再按需拉取 15 分钟 K 线，
执行日内量价结构硬门槛校验与打分，宁缺毋滥精选 0~3 只「15m 抢跑备选」。

结果独立保存在 front_run_latest.json 与 selection_history/{asof}/front_run.json，
绝不修改 final_holdings.csv 与 final_holdings_status.json，也不进入策略回测绩效表。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(CURRENT_DIR)
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

try:
    import app_paths as _ap
    _ap.ensure_utf8_stdio()
    SELECTION_DIR = _ap.get_selection_dir()
    DATA_DIR = _ap.get_data_dir()
except Exception:
    _ap = None
    SELECTION_DIR = CURRENT_DIR
    try:
        from config import DATA_DIR
    except Exception:
        DATA_DIR = os.path.join(PROJECT_ROOT, "data")

import intraday_15m
import selection_result_store as store
from data_hub.providers import normalize_ticker


def _fmt_dash(asof8: str) -> str:
    return f"{asof8[:4]}-{asof8[4:6]}-{asof8[6:8]}"


def _load_watchlist_names() -> Dict[str, str]:
    names: Dict[str, str] = {}
    try:
        from api.watchlist import load_watchlist
        for item in load_watchlist():
            if item and len(item) >= 2 and item[1]:
                names[str(item[0]).strip().upper()] = str(item[1]).strip()
    except Exception:
        pass
    return names


def _resolve_stock_name(ticker: str, csv_name: str, watchlist_map: Dict[str, str], data_dir: str) -> str:
    if csv_name and csv_name != "-":
        return csv_name
    if ticker in watchlist_map:
        return watchlist_map[ticker]
    basic_file = os.path.join(data_dir, ticker, f"{ticker}_company_basic.json")
    if os.path.isfile(basic_file):
        try:
            with open(basic_file, "r", encoding="utf-8") as fh:
                info = json.load(fh).get("basic_info", {})
                val = str(info.get("公司简称") or info.get("股票简称") or "").strip()
                if val and val != "-":
                    return val
        except Exception:
            pass
    return ""


def _read_status_and_holdings(selection_dir: str, override_asof: Optional[str]) -> Tuple[str, set, set, Optional[str]]:
    status_path = os.path.join(selection_dir, "final_holdings_status.json")
    holdings_path = os.path.join(selection_dir, "final_holdings.csv")

    status: Dict[str, Any] = {}
    if os.path.isfile(status_path):
        with open(status_path, "r", encoding="utf-8") as fh:
            status = json.load(fh)

    asof = str(override_asof or status.get("data_asof") or "").strip()
    if len(asof) != 8 or not asof.isdigit():
        raise ValueError("缺少有效的选股行情截止日 data_asof")

    processed_set = set(status.get("processed_tickers") or [])
    run_id = str(status.get("run_id") or "").strip() or None
    holding_set = set()
    if os.path.isfile(holdings_path):
        with open(holdings_path, "r", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                code = str(row.get("股票代码") or "").strip().upper()
                if code:
                    holding_set.add(code)
    return asof, processed_set, holding_set, run_id


def _resolve_snapshot_dir(data_dir: str, run_id: Optional[str]) -> Optional[str]:
    """根据批筛 run_id 定位隔离快照目录；不存在或不合法时返回 None。"""
    if not run_id:
        return None
    rid = str(run_id).strip()
    if not rid or rid in (".", "..") or os.path.basename(rid) != rid:
        return None
    cand = os.path.join(data_dir, ".selection_snapshots", rid)
    return cand if os.path.isdir(cand) else None


def _resolve_indicator_path(ticker: str, data_dir: str, snapshot_dir: Optional[str] = None) -> Optional[str]:
    """优先读取本轮选股快照目录中的日线指标文件，不存在时再回退主 data 目录。"""
    if snapshot_dir:
        snap_ind = os.path.join(snapshot_dir, ticker, f"{ticker}_indicators.csv")
        if os.path.isfile(snap_ind):
            return snap_ind
    main_ind = os.path.join(data_dir, ticker, f"{ticker}_indicators.csv")
    return main_ind if os.path.isfile(main_ind) else None


def _load_filtered_candidates(selection_dir: str) -> List[Dict[str, Any]]:
    filtered_path = os.path.join(selection_dir, "stocks_daily_filtered.csv")
    if not os.path.isfile(filtered_path):
        return []
    df = pd.read_csv(filtered_path, dtype=str, keep_default_na=False)
    code_col = next((c for c in ("股票代码", "code", "证券代码", "stock_code") if c in df.columns), None)
    if not code_col:
        return []
    name_col = next((c for c in ("股票名称", "股票简称", "名称", "name") if c in df.columns), None)
    pct_col = next((c for c in ("涨跌幅(%)", "涨跌幅", "pct_chg") if c in df.columns), None)
    tr_col = next((c for c in ("换手率(%)", "换手率", "turnover_rate") if c in df.columns), None)

    seen = set()
    rows: List[Dict[str, Any]] = []
    for _, r in df.iterrows():
        raw_code = str(r.get(code_col) or "").strip()
        if not raw_code:
            continue
        try:
            full_code, _, exch = normalize_ticker(raw_code)
        except Exception:
            continue
        if exch == "bj" or full_code in seen:
            continue
        seen.add(full_code)
        pct_val = pd.to_numeric(r.get(pct_col), errors="coerce") if pct_col else np.nan
        tr_val = pd.to_numeric(r.get(tr_col), errors="coerce") if tr_col else np.nan
        rows.append({
            "ticker": full_code,
            "csv_name": str(r.get(name_col) or "").strip() if name_col else "",
            "pct_change": round(float(pct_val), 2) if pd.notna(pct_val) else None,
            "turnover_rate": round(float(tr_val), 2) if pd.notna(tr_val) else None,
        })
    return rows


def _evaluate_daily_readiness(
    ticker: str,
    asof_dash: str,
    data_dir: str,
    snapshot_dir: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """第 1 层（零网络请求）：基于本地日线指标评估右侧蓄势底座与距正式买点的差项。"""
    ind_path = _resolve_indicator_path(ticker, data_dir, snapshot_dir=snapshot_dir)
    if not ind_path:
        return None
    try:
        df = pd.read_csv(ind_path, float_precision="round_trip")
    except Exception:
        return None
    if df.empty or "date" not in df.columns or "close" not in df.columns:
        return None

    df["date_str"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    df = df.dropna(subset=["date_str"]).sort_values("date_str")
    df = df[df["date_str"] <= asof_dash].reset_index(drop=True)
    if len(df) < 60:
        return None
    if str(df["date_str"].iloc[-1]) != asof_dash:
        return None

    close_s = pd.to_numeric(df["close"], errors="coerce")
    open_s = pd.to_numeric(df["open"], errors="coerce") if "open" in df.columns else close_s
    high_s = pd.to_numeric(df["high"], errors="coerce") if "high" in df.columns else close_s
    low_s = pd.to_numeric(df["low"], errors="coerce") if "low" in df.columns else close_s
    vol_s = pd.to_numeric(df["volume"], errors="coerce") if "volume" in df.columns else pd.Series(0.0, index=df.index)

    ma5_s = pd.to_numeric(df["MA5"], errors="coerce") if "MA5" in df.columns else close_s.rolling(5).mean()
    ma20_s = pd.to_numeric(df["MA20"], errors="coerce") if "MA20" in df.columns else close_s.rolling(20).mean()
    ma60_s = pd.to_numeric(df["MA60"], errors="coerce") if "MA60" in df.columns else close_s.rolling(60).mean()
    ma120_s = pd.to_numeric(df["MA120"], errors="coerce") if "MA120" in df.columns else close_s.rolling(120, min_periods=60).mean()

    if "volume_ratio" in df.columns:
        vr_s = pd.to_numeric(df["volume_ratio"], errors="coerce")
    else:
        vr_s = vol_s / vol_s.rolling(20, min_periods=5).mean().replace(0.0, np.nan)

    adx_s = pd.to_numeric(df["ADX"], errors="coerce") if "ADX" in df.columns else pd.Series(20.0, index=df.index)
    rsi_s = pd.to_numeric(df["RSI"], errors="coerce") if "RSI" in df.columns else pd.Series(55.0, index=df.index)
    macd_hist_s = pd.to_numeric(df["MACD_hist"], errors="coerce") if "MACD_hist" in df.columns else pd.Series(0.0, index=df.index)

    c = float(close_s.iloc[-1])
    o = float(open_s.iloc[-1])
    h = float(high_s.iloc[-1])
    l = float(low_s.iloc[-1])
    ma5 = float(ma5_s.iloc[-1]) if pd.notna(ma5_s.iloc[-1]) else c
    ma20 = float(ma20_s.iloc[-1]) if pd.notna(ma20_s.iloc[-1]) else c
    ma60 = float(ma60_s.iloc[-1]) if pd.notna(ma60_s.iloc[-1]) else c
    ma120 = float(ma120_s.iloc[-1]) if pd.notna(ma120_s.iloc[-1]) else ma60
    vr = float(vr_s.iloc[-1]) if pd.notna(vr_s.iloc[-1]) else 1.0
    adx = float(adx_s.iloc[-1]) if pd.notna(adx_s.iloc[-1]) else 20.0
    adx_prev = float(adx_s.iloc[-2]) if len(adx_s) >= 2 and pd.notna(adx_s.iloc[-2]) else adx
    rsi = float(rsi_s.iloc[-1]) if pd.notna(rsi_s.iloc[-1]) else 55.0
    macd_h = float(macd_hist_s.iloc[-1]) if pd.notna(macd_hist_s.iloc[-1]) else 0.0
    macd_h_prev = float(macd_hist_s.iloc[-2]) if len(macd_hist_s) >= 2 and pd.notna(macd_hist_s.iloc[-2]) else macd_h

    if not (np.isfinite(c) and c > 0 and np.isfinite(ma20) and ma20 > 0 and np.isfinite(ma60) and ma60 > 0):
        return None

    # 右侧蓄势底座硬条件
    if not (c > ma60 and c >= ma120 * 0.98 and ma20 >= ma60 * 0.97):
        return None
    if ((c - ma20) / ma20) > 0.12 or rsi >= 78.0:
        return None
    close_pos = (c - l) / max(h - l, 1e-6) if h > l else 1.0
    if close_pos < 0.45 or c < o * 0.995:
        return None

    # 接近第 4 步正式买点的储备打分（0~30 分）
    readiness = 0.0
    gaps: List[str] = []

    if ma5 > ma20:
        readiness += 9.0
    else:
        ma_gap = (ma20 - ma5) / max(ma20, 1e-6)
        if ma_gap <= 0.02:
            readiness += 6.0 * (1.0 - ma_gap / 0.02) + 2.0
        gaps.append("日线MA5逼近金叉MA20")

    if macd_h > 0:
        readiness += 8.0
    elif macd_h > macd_h_prev:
        readiness += 5.0
        gaps.append("日线MACD临近翻红")
    else:
        gaps.append("差日线MACD转正")

    if adx > 25.0:
        readiness += 7.0
    else:
        adx_score = max(0.0, min(6.0, (adx / 25.0) * 5.0 + (1.0 if adx > adx_prev else 0.0)))
        readiness += adx_score
        gaps.append(f"差日线ADX确认({adx:.1f}<25)")

    if vr >= 1.1:
        readiness += 6.0
    elif vr >= 0.95:
        readiness += 3.5
        gaps.append(f"日线量比蓄势({vr:.2f})")
    else:
        gaps.append(f"日线量比偏温和({vr:.2f}<1.1)")

    if c <= ma120:
        gaps.append("日线贴近MA120待突破")

    daily_gap_hint = "；".join(gaps[:2]) if gaps else "差日线确认周期/冷却窗口"
    return {
        "daily_close": round(c, 2),
        "daily_readiness_score": round(min(30.0, readiness), 2),
        "daily_gap_hint": daily_gap_hint,
        "daily_volume_ratio": round(vr, 2),
        "daily_adx": round(adx, 2),
    }


def _score_intraday_15m(
    daily_meta: Dict[str, Any],
    s15: Dict[str, Any],
) -> Optional[Tuple[float, List[str]]]:
    """第 2 层：对 15m 结构做硬门槛排雷与综合评分（满分 100，返回 (score, reason_tags) 或 None）。"""
    day_close = float(s15["day_close"])
    ma5_15 = float(s15["ma5_15m"])
    ma20_15 = float(s15["ma20_15m"])
    ma60_15 = float(s15["ma60_15m"])
    hist_15 = float(s15["macd_hist_15m"])
    rsi_15 = float(s15["rsi_15m"])
    close_pos = float(s15["close_pos_in_day"])
    tail_ret = float(s15["tail_4bars_ret_pct"])
    tail_vr = float(s15["tail_vol_ratio"])
    pm_am = float(s15["pm_vs_am_vol_ratio"])
    up_down_vr = float(s15["up_down_vol_ratio"])

    # 硬门槛 1：15m 处于多头推动状态
    bull_ok = (
        s15["trend_15m"] == "BULLISH"
        or (day_close > ma20_15 and ma5_15 > ma20_15 and hist_15 > 0 and ma20_15 >= ma60_15 * 0.995)
    )
    if not bull_ok:
        return None
    # 硬门槛 2：严禁冲高回落派发与尾盘跳水
    if s15["is_distribution_spike"] or close_pos < 0.55 or tail_ret < -0.6:
        return None
    # 硬门槛 3：日内主动买盘量能占优
    if up_down_vr < 1.05:
        return None
    # 硬门槛 4：无 15m 顶背离且未严重超买
    if s15["top_divergence_15m"] or rsi_15 > 82.0:
        return None

    # 1) 15m 趋势与动量分（0~35 分）
    trend_score = 0.0
    if s15["trend_15m"] == "BULLISH":
        trend_score += 14.0
    else:
        trend_score += 9.0
    if ma5_15 > ma20_15 > ma60_15:
        trend_score += 6.0
    slope = float(s15["ma20_slope_pct"])
    trend_score += max(0.0, min(8.0, slope * 4.0))
    if s15["macd_hist_expanding"]:
        trend_score += 7.0
    elif hist_15 > 0:
        trend_score += 4.0

    # 2) 日内承接与尾盘突破分（0~35 分）
    flow_score = 0.0
    flow_score += max(0.0, min(11.0, (close_pos - 0.50) * 22.0))
    flow_score += max(0.0, min(9.0, (up_down_vr - 1.0) * 9.0))
    if tail_ret >= 0.4 and tail_vr >= 1.15:
        flow_score += 8.0
    elif tail_ret >= 0.0:
        flow_score += 4.0
    flow_score += max(0.0, min(7.0, (pm_am - 0.85) * 10.0))

    total = round(float(daily_meta["daily_readiness_score"]) + trend_score + flow_score, 1)

    tags: List[str] = []
    if s15["trend_15m"] == "BULLISH":
        tags.append("15m多头共振")
    else:
        tags.append("15m均线拐头")
    if tail_ret >= 0.4 and tail_vr >= 1.15:
        tags.append("尾盘放量突破")
    elif pm_am >= 1.05:
        tags.append("午后资金抢筹")
    if up_down_vr >= 1.25:
        tags.append("日内买盘占优")
    if close_pos >= 0.82:
        tags.append("强承接高位收盘")
    return total, tags[:3]


def run_front_run_screen(
    *,
    selection_dir: Optional[str] = None,
    data_dir: Optional[str] = None,
    intraday_dir: Optional[str] = None,
    override_asof: Optional[str] = None,
    max_fetch: int = 40,
    top_k: int = 3,
    min_score: float = 70.0,
    sleep_seconds: float = 0.12,
) -> Dict[str, Any]:
    """执行 15m 抢跑备选侧轨扫描并保存结果。"""
    eff_sel_dir = os.path.abspath(selection_dir or SELECTION_DIR)
    eff_data_dir = os.path.abspath(data_dir or DATA_DIR)
    eff_intraday_dir = intraday_dir

    asof, processed_set, holding_set, run_id = _read_status_and_holdings(eff_sel_dir, override_asof)
    asof_dash = _fmt_dash(asof)
    snapshot_dir = _resolve_snapshot_dir(eff_data_dir, run_id)
    filtered_rows = _load_filtered_candidates(eff_sel_dir)
    watchlist_map = _load_watchlist_names()

    # 排除已在 final_holdings.csv 的股票与未通过第 4 步预检处理的股票
    pool: List[Dict[str, Any]] = []
    for item in filtered_rows:
        t = item["ticker"]
        if t in holding_set:
            continue
        if processed_set and t not in processed_set:
            continue
        daily_meta = _evaluate_daily_readiness(t, asof_dash, eff_data_dir, snapshot_dir=snapshot_dir)
        if daily_meta is None:
            continue
        merged = dict(item)
        merged.update(daily_meta)
        pool.append(merged)

    pool.sort(key=lambda x: x["daily_readiness_score"], reverse=True)
    scan_targets = pool[: max(1, int(max_fetch))]

    scored_candidates: List[Dict[str, Any]] = []
    fetched_count = 0
    cache_hits = 0
    failed_count = 0

    for item in scan_targets:
        ticker = item["ticker"]
        qfq_data_dir = eff_data_dir
        if snapshot_dir and os.path.isfile(os.path.join(snapshot_dir, ticker, f"{ticker}_qfq.csv")):
            qfq_data_dir = snapshot_dir
        try:
            df_15m, src_name = intraday_15m.ensure_stock_15m(
                ticker,
                expected_asof=asof,
                data_dir=qfq_data_dir,
                intraday_dir=eff_intraday_dir,
            )
            if src_name == "cache":
                cache_hits += 1
            else:
                fetched_count += 1
                if sleep_seconds > 0:
                    time.sleep(sleep_seconds)
        except Exception as exc:
            failed_count += 1
            print(f"[抢跑侧轨] {ticker} 拉取 15m 失败（跳过）: {exc}")
            continue

        if df_15m is None or df_15m.empty:
            failed_count += 1
            continue
        if str(df_15m["date"].iloc[-1]) != asof_dash:
            continue

        s15 = intraday_15m.analyze_15m_structure(df_15m)
        if not s15:
            continue
        scored = _score_intraday_15m(item, s15)
        if not scored:
            continue
        score_val, reason_tags = scored
        if score_val < float(min_score):
            continue

        stock_name = _resolve_stock_name(ticker, item.get("csv_name", ""), watchlist_map, eff_data_dir)
        scored_candidates.append({
            "ticker": ticker,
            "name": stock_name,
            "close": round(float(s15["day_close"]), 2),
            "pct_change": item.get("pct_change"),
            "turnover_rate": item.get("turnover_rate"),
            "front_run_score": score_val,
            "support_15m": s15["dense_support_15m"],
            "resistance_15m": s15["resistance_15m"],
            "trend_15m": s15["trend_15m"],
            "close_pos_in_day": s15["close_pos_in_day"],
            "up_down_vol_ratio": s15["up_down_vol_ratio"],
            "tail_4bars_ret_pct": s15["tail_4bars_ret_pct"],
            "tail_vol_ratio": s15["tail_vol_ratio"],
            "reason_tags": reason_tags,
            "daily_gap_hint": item["daily_gap_hint"],
            "data_asof": asof,
        })

    scored_candidates.sort(key=lambda x: x["front_run_score"], reverse=True)
    final_list = scored_candidates[: max(0, int(top_k))]

    degraded = bool(scan_targets) and (failed_count >= len(scan_targets) or (failed_count > 0 and not final_list))
    payload = {
        "schema": 1,
        "data_asof": asof,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "filtered_total": len(filtered_rows),
        "daily_ready_total": len(pool),
        "screened_pool_count": len(scan_targets),
        "fetched_count": fetched_count,
        "cache_hits": cache_hits,
        "failed_count": failed_count,
        "min_score": float(min_score),
        "max_candidates": int(top_k),
        "degraded": degraded,
        "candidates": final_list,
    }
    store.save_front_run(eff_sel_dir, payload)
    intraday_15m.cleanup_stale_intraday_files(eff_intraday_dir)
    print(
        f"[抢跑侧轨] 截止 {asof}: 初筛蓄势池 {len(pool)} 只 (本次扫描上限 {len(scan_targets)} 只 / "
        f"缓存 {cache_hits} / 联网 {fetched_count} / 失败 {failed_count}) -> 精选 {len(final_list)} 只"
    )
    return payload


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="选股第 5 步侧轨：15m 抢跑备选精选")
    parser.add_argument("--asof", default=None, help="期望行情截止日 YYYYMMDD（默认读选股状态）")
    parser.add_argument("--max-fetch", type=int, default=40, help="最多拉取 15m 的右侧蓄势候选上限")
    parser.add_argument("--top-k", type=int, default=3, help="最多输出的抢跑备选数量")
    parser.add_argument("--min-score", type=float, default=70.0, help="抢跑及格分门槛（宁缺毋滥）")
    args = parser.parse_args(argv)

    try:
        run_front_run_screen(
            override_asof=args.asof,
            max_fetch=args.max_fetch,
            top_k=args.top_k,
            min_score=args.min_score,
        )
        return 0
    except Exception as exc:
        print(f"[抢跑侧轨] 执行异常（不影响主选股结果）: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
