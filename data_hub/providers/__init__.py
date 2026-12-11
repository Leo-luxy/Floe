# -*- coding: utf-8 -*-
"""
数据源适配器包（providers）
提供统一股票代码标准化与日期辅助工具。
"""

from __future__ import annotations

from datetime import datetime
from typing import List, Tuple


def normalize_ticker(symbol: str) -> Tuple[str, str, str]:
    """将任意格式股票代码统一解析为 (标准后缀代码, 6位纯代码, 小写交易所代码)。

    例如：
      '300433.SZ' -> ('300433.SZ', '300433', 'sz')
      'sh600519'  -> ('600519.SH', '600519', 'sh')
      '002668'    -> ('002668.SZ', '002668', 'sz')
    """
    raw = str(symbol or "").strip()
    upper = raw.upper()
    if "." in upper:
        code, exch = upper.split(".", 1)
        code = code.zfill(6)
        exch_u = exch if exch in ("SH", "SZ", "BJ") else _infer_exchange(code)
        return f"{code}.{exch_u}", code, exch_u.lower()
    if upper.startswith(("SH", "SZ", "BJ")) and len(upper) >= 8:
        exch_u = upper[:2]
        code = upper[2:].zfill(6)
        return f"{code}.{exch_u}", code, exch_u.lower()
    code = upper.zfill(6)
    exch_u = _infer_exchange(code)
    return f"{code}.{exch_u}", code, exch_u.lower()


def _infer_exchange(code: str) -> str:
    if code.startswith(("4", "8", "92")):
        return "BJ"
    if code.startswith(("6", "9")):
        return "SH"
    return "SZ"


def to_em_secid(symbol: str) -> str:
    """转换为东方财富 push2 接口使用的 secid（1.600519 / 0.002668）。"""
    _, code, exch = normalize_ticker(symbol)
    market_num = "1" if exch == "sh" else "0"
    return f"{market_num}.{code}"


def to_prefix_symbol(symbol: str) -> str:
    """转换为腾讯/新浪前缀代码（sh600519 / sz002668）。"""
    _, code, exch = normalize_ticker(symbol)
    return f"{exch}{code}"


KLINE_15M_COLUMNS = ["datetime", "date", "open", "high", "low", "close", "volume", "amount"]


def normalize_kline_15m_df(rows: List[dict], datalen: int = 240, symbol: str = "") -> "pd.DataFrame":
    """统一标准化 15 分钟 K 线 DataFrame 的列顺序、时间格式、数值精度与排序去重。"""
    import pandas as pd

    if not rows:
        raise ValueError(f"15分钟K线有效记录为空: {symbol}")
    out = pd.DataFrame(rows)
    out["datetime"] = out["datetime"].astype(str).str.strip().str.slice(0, 16)
    out = out[out["datetime"].str.len() == 16].copy()
    out["date"] = out["datetime"].str.slice(0, 10)
    for col in ("open", "high", "low", "close"):
        out[col] = pd.to_numeric(out[col], errors="coerce").round(3)
    for col in ("volume", "amount"):
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0.0).round(2)
    out = out.dropna(subset=["datetime", "date", "open", "high", "low", "close"])
    out = out[out["close"] > 0].copy()
    if out.empty:
        raise ValueError(f"15分钟K线清洗后为空: {symbol}")
    out = out.sort_values("datetime").drop_duplicates(subset=["datetime"], keep="last")
    if datalen and int(datalen) > 0:
        out = out.tail(int(datalen))
    return out[KLINE_15M_COLUMNS].reset_index(drop=True)


def drop_suspended_zero_bars(df: "pd.DataFrame") -> "pd.DataFrame":
    """剔除停牌期间混入的零成交占位伪 K 线（volume==0 且 OHLC 含非正数）。

    注意：仅清理无成交零价占位行；若成交量 > 0 但 OHLC 出现非正数，说明真实行情损坏，
    必须保留给后续校验逻辑拦截，不得静默吞掉。
    """
    import pandas as pd

    if df is None or getattr(df, "empty", True):
        return df
    required = {"open", "high", "low", "close", "volume"}
    if not required.issubset(df.columns):
        return df

    op = pd.to_numeric(df["open"], errors="coerce")
    hi = pd.to_numeric(df["high"], errors="coerce")
    lo = pd.to_numeric(df["low"], errors="coerce")
    cl = pd.to_numeric(df["close"], errors="coerce")
    vol = pd.to_numeric(df["volume"], errors="coerce")

    zero_trade = vol == 0
    if "amount" in df.columns:
        amt = pd.to_numeric(df["amount"], errors="coerce")
        zero_trade = zero_trade & (amt.isna() | (amt == 0))

    non_positive_ohlc = (op <= 0) | (hi <= 0) | (lo <= 0) | (cl <= 0)
    mask = zero_trade & non_positive_ohlc
    if not bool(mask.any()):
        return df
    return df.loc[~mask].copy()


def recent_quarter_dates(years: int = 3) -> List[str]:
    """按时间倒序生成最近 N 年内截至今日的季度报告期末日期列表。"""
    today_str = datetime.now().strftime("%Y-%m-%d")
    current_year = datetime.now().year
    candidates: List[str] = []
    for y in range(current_year, current_year - max(1, years) - 1, -1):
        for suffix in ("12-31", "09-30", "06-30", "03-31"):
            dt_str = f"{y}-{suffix}"
            if dt_str <= today_str:
                candidates.append(dt_str)
    return candidates
