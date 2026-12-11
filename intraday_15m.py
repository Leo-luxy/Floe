#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
15 分钟细粒度行情存储、前复权对齐、滚动裁剪与日内微观特征提炼模块。

存储目录严格与日线 data/ 物理隔离：<user_data_dir>/data_intraday/15m/{ticker}_15m.csv。
每只股票仅滚动保留最近 15 个交易日（最多 240 根 15m K 线），确保 MACD/ADX/RSI/MA60
预热收敛且磁盘占用可控；同时提供超期冷门文件自动清理（GC）。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

try:
    import app_paths as _ap
    _ap.ensure_utf8_stdio()
except Exception:
    _ap = None

try:
    from config import DATA_DIR as _CFG_DATA_DIR
except Exception:
    _CFG_DATA_DIR = os.path.join(PROJECT_ROOT, "data")

from data_hub.providers import KLINE_15M_COLUMNS, normalize_ticker

MAX_TRADING_DAYS = 15
MAX_15M_BARS = 240
INTRADAY_CACHE_TTL_SECONDS = 180.0
DEFAULT_GC_MAX_AGE_DAYS = 10


def _resolve_data_dir(data_dir: Optional[str] = None) -> str:
    if data_dir:
        return data_dir
    if _ap is not None and _ap.is_packaged_mode():
        return _ap.get_data_dir()
    return _CFG_DATA_DIR


def _resolve_intraday_dir(intraday_dir: Optional[str] = None) -> str:
    if intraday_dir:
        return intraday_dir
    if _ap is not None and hasattr(_ap, "get_intraday_dir"):
        return _ap.get_intraday_dir("15m")
    return os.path.join(PROJECT_ROOT, "data_intraday", "15m")


def _fmt_asof_dash(asof: Optional[str]) -> Optional[str]:
    if not asof:
        return None
    digits = "".join(ch for ch in str(asof) if ch.isdigit())[:8]
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    text = str(asof).strip()[:10]
    return text if len(text) == 10 else None


def get_stock_15m_path(ticker: str, intraday_dir: Optional[str] = None) -> str:
    """返回标准化的个股 15m CSV 文件绝对路径。"""
    full_code, _, _ = normalize_ticker(ticker)
    base_dir = _resolve_intraday_dir(intraday_dir)
    return os.path.join(base_dir, f"{full_code}_15m.csv")


def cleanup_stale_intraday_files(
    intraday_dir: Optional[str] = None,
    max_age_days: int = DEFAULT_GC_MAX_AGE_DAYS,
) -> int:
    """清理超过指定天数未更新的冷门股 15m 缓存文件，返回删除文件数。"""
    base_dir = _resolve_intraday_dir(intraday_dir)
    if not os.path.isdir(base_dir):
        return 0
    cutoff = time.time() - max(1, int(max_age_days)) * 86400.0
    removed = 0
    try:
        for name in os.listdir(base_dir):
            if not name.endswith("_15m.csv"):
                continue
            fpath = os.path.join(base_dir, name)
            try:
                if os.path.isfile(fpath) and os.path.getmtime(fpath) < cutoff:
                    os.remove(fpath)
                    removed += 1
            except OSError:
                continue
    except OSError:
        return removed
    return removed


def _read_daily_qfq_close_map(ticker: str, data_dir: str) -> Dict[str, float]:
    """读取本地日线前复权收盘价映射（date -> close）。"""
    qfq_path = os.path.join(data_dir, ticker, f"{ticker}_qfq.csv")
    if not os.path.isfile(qfq_path):
        return {}
    try:
        df_qfq = pd.read_csv(qfq_path, usecols=["date", "close"])
    except Exception:
        return {}
    if df_qfq.empty:
        return {}
    df_qfq["date"] = pd.to_datetime(df_qfq["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    df_qfq["close"] = pd.to_numeric(df_qfq["close"], errors="coerce")
    df_qfq = df_qfq.dropna(subset=["date", "close"])
    return {str(r["date"]): float(r["close"]) for _, r in df_qfq.iterrows() if float(r["close"]) > 0}


def _align_15m_with_daily_qfq(
    df_15m: pd.DataFrame,
    ticker: str,
    data_dir: str,
) -> pd.DataFrame:
    """将未复权分钟线按交易日收盘比值对齐到本地前复权价格体系。"""
    if df_15m is None or df_15m.empty:
        return df_15m
    qfq_map = _read_daily_qfq_close_map(ticker, data_dir)
    if not qfq_map:
        return df_15m

    out = df_15m.copy()
    for d_str, idx_list in out.groupby("date", sort=False).groups.items():
        qfq_close = qfq_map.get(str(d_str))
        if not qfq_close or qfq_close <= 0:
            continue
        day_slice = out.loc[idx_list]
        last_dt = str(day_slice["datetime"].iloc[-1])
        if not last_dt.endswith("15:00"):
            continue
        last_bar_close = float(day_slice["close"].iloc[-1])
        if last_bar_close <= 0:
            continue
        ratio = qfq_close / last_bar_close
        if 0.2 < ratio < 5.0 and abs(ratio - 1.0) > 0.005:
            for col in ("open", "high", "low", "close"):
                out.loc[idx_list, col] = (out.loc[idx_list, col].astype(float) * ratio).round(3)
    return out


def _trim_15m_rolling(df: pd.DataFrame) -> pd.DataFrame:
    """严格去重并裁剪为最近 MAX_TRADING_DAYS 个交易日（最多 MAX_15M_BARS 根）。"""
    if df is None or df.empty:
        return pd.DataFrame(columns=KLINE_15M_COLUMNS)
    out = df.copy()
    out["datetime"] = out["datetime"].astype(str).str.strip().str.slice(0, 16)
    out["date"] = out["datetime"].str.slice(0, 10)
    for col in ("open", "high", "low", "close"):
        out[col] = pd.to_numeric(out[col], errors="coerce").round(3)
    for col in ("volume", "amount"):
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0.0).round(2)
    out = out.dropna(subset=["datetime", "date", "open", "high", "low", "close"])
    out = out[out["close"] > 0]
    out = out.sort_values("datetime").drop_duplicates(subset=["datetime"], keep="last")
    unique_dates = list(dict.fromkeys(out["date"].tolist()))
    if len(unique_dates) > MAX_TRADING_DAYS:
        keep_dates = set(unique_dates[-MAX_TRADING_DAYS:])
        out = out[out["date"].isin(keep_dates)]
    if len(out) > MAX_15M_BARS:
        out = out.tail(MAX_15M_BARS)
    return out[KLINE_15M_COLUMNS].reset_index(drop=True)


def _atomic_write_csv(df: pd.DataFrame, target_path: str) -> None:
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    tmp_path = f"{target_path}.{uuid.uuid4().hex}.tmp"
    try:
        df.to_csv(tmp_path, index=False, encoding="utf-8-sig")
        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _read_local_15m(path: str) -> Optional[pd.DataFrame]:
    if not os.path.isfile(path):
        return None
    try:
        df = pd.read_csv(path, dtype={"datetime": str, "date": str})
        if df.empty or not set(KLINE_15M_COLUMNS).issubset(df.columns):
            return None
        return _trim_15m_rolling(df)
    except Exception:
        return None


def _has_complete_day(df: pd.DataFrame, target_date_dash: str) -> bool:
    if df is None or df.empty or not target_date_dash:
        return False
    last_date = str(df["date"].iloc[-1])
    if last_date > target_date_dash:
        return True
    if last_date == target_date_dash:
        day_dts = df[df["date"] == target_date_dash]["datetime"].astype(str)
        return any(dt.endswith("15:00") for dt in day_dts)
    return False


def ensure_stock_15m(
    ticker: str,
    expected_asof: Optional[str] = None,
    data_dir: Optional[str] = None,
    intraday_dir: Optional[str] = None,
    force: bool = False,
) -> Tuple[Optional[pd.DataFrame], str]:
    """按需加载或抓取个股 15m 行情，自动完成缓存命中、前复权对齐、滚动裁剪与截止日截断。"""
    full_code, _, exch = normalize_ticker(ticker)
    if exch == "bj":
        return None, "unsupported_bj"

    eff_data_dir = _resolve_data_dir(data_dir)
    eff_intraday_dir = _resolve_intraday_dir(intraday_dir)
    csv_path = get_stock_15m_path(full_code, eff_intraday_dir)
    asof_dash = _fmt_asof_dash(expected_asof)

    cached_df = _read_local_15m(csv_path)
    if not force and cached_df is not None and not cached_df.empty:
        if asof_dash:
            if _has_complete_day(cached_df, asof_dash):
                sliced = cached_df[cached_df["date"] <= asof_dash].reset_index(drop=True)
                return (sliced if not sliced.empty else None), "cache"
        else:
            try:
                age = time.time() - os.path.getmtime(csv_path)
            except OSError:
                age = INTRADAY_CACHE_TTL_SECONDS + 1.0
            if age < INTRADAY_CACHE_TTL_SECONDS:
                return cached_df, "cache"
            qfq_map = _read_daily_qfq_close_map(full_code, eff_data_dir)
            if qfq_map:
                qfq_last = max(qfq_map.keys())
                if _has_complete_day(cached_df, qfq_last):
                    return cached_df, "cache"

    # 需要联网更新
    if _ap is not None:
        try:
            _ap.ensure_ssl_certificates()
        except Exception:
            pass
    try:
        import net_guard
        net_guard.ensure_network_ready()
    except Exception:
        pass

    import data_hub
    try:
        remote_df, src_name = data_hub.fetch_with_source(
            "stock_kline_15m",
            symbol=full_code,
            datalen=MAX_15M_BARS,
        )
    except Exception:
        remote_df, src_name = None, "error"
    if remote_df is None or remote_df.empty:
        if cached_df is not None and not cached_df.empty:
            sliced = cached_df[cached_df["date"] <= asof_dash].reset_index(drop=True) if asof_dash else cached_df
            return (sliced if not sliced.empty else None), "cache_fallback"
        return None, "empty"

    aligned = _align_15m_with_daily_qfq(remote_df, full_code, eff_data_dir)
    if cached_df is not None and not cached_df.empty:
        merged = pd.concat([cached_df, aligned], ignore_index=True)
    else:
        merged = aligned
    final_df = _trim_15m_rolling(merged)
    _atomic_write_csv(final_df, csv_path)

    if asof_dash:
        final_df = final_df[final_df["date"] <= asof_dash].reset_index(drop=True)
        if final_df.empty:
            return None, src_name
    return final_df, src_name


def _wilder_rsi(closes: pd.Series, period: int = 14) -> pd.Series:
    delta = closes.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            (df["high"] - df["low"]).abs(),
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=min(period, len(df))).mean()


def _detect_divergences(df: pd.DataFrame, dif: pd.Series) -> Tuple[bool, bool]:
    """检测近 15 日内的 15m 顶背离与底背离。"""
    if len(df) < 24:
        return False, False
    mid = len(df) // 2
    first_half = df.iloc[:mid]
    second_half = df.iloc[mid:]
    dif_first = dif.iloc[:mid]
    dif_second = dif.iloc[mid:]

    top_div = False
    bottom_div = False

    if not first_half.empty and not second_half.empty:
        p_hi1, p_hi2 = float(first_half["high"].max()), float(second_half["high"].max())
        d_hi1, d_hi2 = float(dif_first.max()), float(dif_second.max())
        # 价格创新高（>= +0.5%）但 DIF 明显未创新高（<= 85%）且当前尚未明显突破
        if p_hi2 > p_hi1 * 1.005 and d_hi1 > 0 and d_hi2 < d_hi1 * 0.85:
            top_div = True

        p_lo1, p_lo2 = float(first_half["low"].min()), float(second_half["low"].min())
        d_lo1, d_lo2 = float(dif_first.min()), float(dif_second.min())
        if p_lo2 < p_lo1 * 0.995 and d_lo1 < 0 and d_lo2 > d_lo1 * 0.85:
            bottom_div = True

    return top_div, bottom_div


def analyze_15m_structure(df_15m: Optional[pd.DataFrame]) -> Optional[Dict[str, Any]]:
    """从 15m K 线窗口提炼结构化技术指标、日内量价承接与支撑阻力摘要。"""
    if df_15m is None or len(df_15m) < 32:
        return None

    df = df_15m.copy().sort_values("datetime").reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume", "amount"):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype(float)
    df = df.dropna(subset=["open", "high", "low", "close", "volume"])
    if len(df) < 32:
        return None

    close = df["close"]
    ma5 = close.rolling(5, min_periods=5).mean()
    ma10 = close.rolling(10, min_periods=10).mean()
    ma20 = close.rolling(20, min_periods=20).mean()
    ma60 = close.rolling(60, min_periods=20).mean()

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_hist = (dif - dea) * 2.0

    rsi14 = _wilder_rsi(close, 14)
    atr14 = _compute_atr(df, 14)

    last_date = str(df["date"].iloc[-1])
    day_df = df[df["date"] == last_date].reset_index(drop=True)
    if day_df.empty:
        return None

    day_open = float(day_df["open"].iloc[0])
    day_high = float(day_df["high"].max())
    day_low = float(day_df["low"].min())
    day_close = float(day_df["close"].iloc[-1])
    day_amp_pct = ((day_high - day_low) / max(day_low, 1e-6)) * 100.0
    close_pos_in_day = (day_close - day_low) / max(day_high - day_low, 1e-6)
    close_pos_in_day = max(0.0, min(1.0, close_pos_in_day))

    # 上下午量能比
    times = day_df["datetime"].astype(str).str.slice(11, 16)
    pm_mask = times >= "13:00"
    if pm_mask.any() and (~pm_mask).any():
        am_vol = float(day_df.loc[~pm_mask, "volume"].sum())
        pm_vol = float(day_df.loc[pm_mask, "volume"].sum())
    else:
        half = max(1, len(day_df) // 2)
        am_vol = float(day_df.iloc[:half]["volume"].sum())
        pm_vol = float(day_df.iloc[half:]["volume"].sum())
    pm_vs_am_vol_ratio = (pm_vol / am_vol) if am_vol > 0 else 1.0

    # 尾盘 1 小时（最后 4 根）涨跌幅与量能比
    tail_n = min(4, len(day_df))
    tail_slice = day_df.tail(tail_n)
    prev_slice = day_df.iloc[:-tail_n]
    prev_idx = len(df) - len(day_df) + len(day_df) - tail_n - 1
    if prev_idx >= 0:
        base_close = float(df["close"].iloc[prev_idx])
    else:
        base_close = float(tail_slice["open"].iloc[0])
    tail_4bars_ret_pct = ((day_close - base_close) / max(base_close, 1e-6)) * 100.0
    tail_avg_vol = float(tail_slice["volume"].mean()) if not tail_slice.empty else 0.0
    prev_avg_vol = float(prev_slice["volume"].mean()) if not prev_slice.empty else tail_avg_vol
    tail_vol_ratio = (tail_avg_vol / prev_avg_vol) if prev_avg_vol > 0 else 1.0

    # 当日阳线 vs 阴线均量比
    up_bars = day_df[day_df["close"] >= day_df["open"]]
    down_bars = day_df[day_df["close"] < day_df["open"]]
    if down_bars.empty:
        up_down_vol_ratio = 2.5 if not up_bars.empty else 1.0
    elif up_bars.empty:
        up_down_vol_ratio = 0.4
    else:
        up_mean = float(up_bars["volume"].mean())
        down_mean = float(down_bars["volume"].mean())
        up_down_vol_ratio = (up_mean / down_mean) if down_mean > 0 else 1.5

    # 15 日 VWAP 与成交量加权密集支撑位
    total_vol = float(df["volume"].sum())
    total_amt = float(df["amount"].sum())
    vwap_15d = (total_amt / total_vol) if total_vol > 0 else day_close

    ma5_val = float(ma5.iloc[-1]) if pd.notna(ma5.iloc[-1]) else day_close
    ma10_val = float(ma10.iloc[-1]) if pd.notna(ma10.iloc[-1]) else day_close
    ma20_val = float(ma20.iloc[-1]) if pd.notna(ma20.iloc[-1]) else day_close
    ma60_val = float(ma60.iloc[-1]) if pd.notna(ma60.iloc[-1]) else ma20_val
    ma20_prev = float(ma20.iloc[-5]) if len(ma20) >= 5 and pd.notna(ma20.iloc[-5]) else ma20_val
    ma20_slope_pct = ((ma20_val - ma20_prev) / max(ma20_prev, 1e-6)) * 100.0

    dif_val = float(dif.iloc[-1])
    dea_val = float(dea.iloc[-1])
    hist_val = float(macd_hist.iloc[-1])
    hist_prev = float(macd_hist.iloc[-2]) if len(macd_hist) >= 2 else hist_val
    rsi_val = float(rsi14.iloc[-1])
    atr_val = float(atr14.iloc[-1]) if pd.notna(atr14.iloc[-1]) else 0.0

    # 在当前价下方按成交量分桶找最强筹码密集区，再与 MA20/MA60 取最近有效支撑
    below_df = df[df["close"] <= day_close]
    poc_support = None
    if len(below_df) >= 5 and float(below_df["volume"].sum()) > 0:
        lo_p = float(below_df["low"].min())
        hi_p = float(below_df["high"].max())
        if hi_p > lo_p:
            bins = np.linspace(lo_p, hi_p, 9)
            bin_idx = np.clip(np.digitize(below_df["close"].values, bins) - 1, 0, 7)
            vol_by_bin = np.bincount(bin_idx, weights=below_df["volume"].values, minlength=8)
            best_bin = int(np.argmax(vol_by_bin))
            poc_support = float((bins[best_bin] + bins[best_bin + 1]) / 2.0)

    support_candidates = [v for v in (poc_support, ma20_val, ma60_val, vwap_15d) if v is not None and v <= day_close * 1.002]
    if support_candidates:
        # 取距离当前收盘价最近且不高于收盘价 0.3% 以上的结构支撑
        valid_sups = [v for v in support_candidates if v <= day_close]
        dense_support_15m = max(valid_sups) if valid_sups else min(support_candidates)
    else:
        dense_support_15m = float(df["low"].tail(16).min())

    resistance_15m = float(df["high"].max())
    top_div, bottom_div = _detect_divergences(df, dif)

    if day_close > ma20_val > ma60_val and hist_val > 0:
        trend_15m = "BULLISH"
    elif day_close < ma20_val < ma60_val and hist_val < 0:
        trend_15m = "BEARISH"
    else:
        trend_15m = "CONSOLIDATION"

    is_distribution_spike = bool(
        (day_amp_pct >= 3.5 and close_pos_in_day < 0.42 and up_down_vol_ratio < 0.95)
        or (tail_4bars_ret_pct < -1.0 and close_pos_in_day < 0.45)
    )

    return {
        "last_datetime": str(df["datetime"].iloc[-1]),
        "last_date": last_date,
        "bars_count": int(len(df)),
        "trading_days": int(df["date"].nunique()),
        "trend_15m": trend_15m,
        "day_open": round(day_open, 3),
        "day_high": round(day_high, 3),
        "day_low": round(day_low, 3),
        "day_close": round(day_close, 3),
        "day_amp_pct": round(day_amp_pct, 2),
        "ma5_15m": round(ma5_val, 3),
        "ma10_15m": round(ma10_val, 3),
        "ma20_15m": round(ma20_val, 3),
        "ma60_15m": round(ma60_val, 3),
        "ma20_slope_pct": round(ma20_slope_pct, 3),
        "macd_dif_15m": round(dif_val, 4),
        "macd_dea_15m": round(dea_val, 4),
        "macd_hist_15m": round(hist_val, 4),
        "macd_hist_expanding": bool(hist_val > hist_prev and hist_val > 0),
        "rsi_15m": round(rsi_val, 2),
        "atr_15m": round(atr_val, 3),
        "close_pos_in_day": round(close_pos_in_day, 3),
        "pm_vs_am_vol_ratio": round(pm_vs_am_vol_ratio, 2),
        "tail_4bars_ret_pct": round(tail_4bars_ret_pct, 2),
        "tail_vol_ratio": round(tail_vol_ratio, 2),
        "up_down_vol_ratio": round(up_down_vol_ratio, 2),
        "vwap_15d": round(vwap_15d, 3),
        "dense_support_15m": round(float(dense_support_15m), 2),
        "resistance_15m": round(float(resistance_15m), 2),
        "top_divergence_15m": bool(top_div),
        "bottom_divergence_15m": bool(bottom_div),
        "is_distribution_spike": is_distribution_spike,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="抓取并滚动维护个股 15m 细粒度 K 线数据")
    parser.add_argument("--ticker", required=True, help="股票代码，如 000001.SZ")
    parser.add_argument("--asof", default=None, help="期望行情截止日 YYYYMMDD（可选）")
    parser.add_argument("--force", action="store_true", help="强制联网刷新")
    parser.add_argument("--gc", action="store_true", help="顺便清理超期冷门 15m 缓存")
    args = parser.parse_args(argv)

    if args.gc:
        cleanup_stale_intraday_files()

    try:
        df, src = ensure_stock_15m(args.ticker, expected_asof=args.asof, force=args.force)
    except Exception as exc:
        print(f"[15m] {args.ticker} 拉取失败: {exc}")
        return 1

    if df is None or df.empty:
        print(f"[15m] {args.ticker} 无可用数据（{src}）")
        return 1

    summary = analyze_15m_structure(df)
    last_dt = str(df["datetime"].iloc[-1])
    trend = summary.get("trend_15m") if summary else "N/A"
    print(f"[15m] {args.ticker} 更新成功: 共 {len(df)} 根 (截至 {last_dt}, 来源={src}, 趋势={trend})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
