# -*- coding: utf-8 -*-
"""
stock_name_store.py
永久股票代码 <-> 简称映射表（stock_names.json）与多源自动补全层。

职责：
1. 在用户数据目录（或测试指定的隔离 data_dir）维护一份线程安全、原子写入的永久映射表；
2. 优先命中永久表，其次按本地来源（watchlist、company_basic.json、backtest_results_*.csv）查找；
3. 仍缺失且允许联网时，单股走 data_hub 多源实时行情（含 F10 公司基础信息兜底退市股），
   多股走腾讯批量网关一次查名，并自动持久化落盘；
4. 配合同目录 `.stock_names_meta.json` 记录每只股票最近一次在线核验时间，
   支持按 TTL 定期纠偏刷新（新股、更名、ST/*ST/摘帽），且已退市无返回时绝不清空已有名称；
5. 统一校验并过滤无效占位名称（空串、"-"、代码本身等）。
"""

from __future__ import annotations

import csv
import glob
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import app_paths

_CODE_FULL_RE = re.compile(r'^(\d{6})\.(SH|SZ|BJ)$')
_CODE_PREFIX_RE = re.compile(r'^(SH|SZ|BJ)(\d{6})$')
_CODE_DIGITS_RE = re.compile(r'^(\d{6})$')
_INVALID_PLACEHOLDERS = {'', '-', '--', 'N/A', 'NA', 'NONE', 'NULL', 'NAN'}

DEFAULT_REFRESH_TTL_SECONDS = 7 * 86400

_CACHE_LOCK = threading.RLock()
_FILE_CACHE: Dict[str, Dict[str, Any]] = {}


def normalize_code(raw_code: Any) -> str:
    """将股票代码规范化为 `XXXXXX.SH/SZ/BJ`，非合法 6 位 A 股代码返回空串。"""
    text = str(raw_code or '').strip().upper()
    if not text:
        return ''
    if _CODE_FULL_RE.fullmatch(text):
        return text
    if _CODE_PREFIX_RE.fullmatch(text) or _CODE_DIGITS_RE.fullmatch(text):
        try:
            from data_hub.providers import normalize_ticker
            full_code, code6, _ = normalize_ticker(text)
            if _CODE_FULL_RE.fullmatch(full_code) and len(code6) == 6:
                return full_code
        except Exception:
            m_pre = _CODE_PREFIX_RE.fullmatch(text)
            if m_pre:
                return f'{m_pre.group(2)}.{m_pre.group(1)}'
            if _CODE_DIGITS_RE.fullmatch(text):
                if text.startswith(('4', '8', '92')):
                    return f'{text}.BJ'
                if text.startswith(('6', '9')):
                    return f'{text}.SH'
                return f'{text}.SZ'
    return ''


def is_valid_stock_name(name: Any, ticker: str = '') -> bool:
    """校验股票简称是否真实有效（排除空串、占位符及代码本身）。"""
    if not isinstance(name, str):
        if name is None:
            return False
        text = str(name).strip()
    else:
        text = name.strip()

    if not text:
        return False
    upper = text.upper()
    if upper in _INVALID_PLACEHOLDERS:
        return False
    if _CODE_FULL_RE.fullmatch(upper) or _CODE_PREFIX_RE.fullmatch(upper) or _CODE_DIGITS_RE.fullmatch(upper):
        return False
    if ticker:
        raw_t = str(ticker).strip().upper()
        norm_t = normalize_code(raw_t)
        if upper == raw_t or (norm_t and upper == norm_t):
            return False
    return True


def _effective_data_dir(data_dir: Optional[str] = None) -> str:
    if data_dir:
        return os.path.abspath(str(data_dir))
    return os.path.abspath(app_paths.get_data_dir())


def resolve_store_path(data_dir: Optional[str] = None) -> str:
    """定位永久名称表路径；当显式传入隔离 data_dir（如单元测试）时落在该目录下，避免污染宿主机真实表。"""
    default_data_dir = os.path.abspath(app_paths.get_data_dir())
    if not data_dir or os.path.abspath(str(data_dir)) == default_data_dir:
        return os.path.abspath(app_paths.get_stock_names_file())
    return os.path.join(os.path.abspath(str(data_dir)), 'stock_names.json')


def _resolve_meta_path(store_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(store_path)), '.stock_names_meta.json')


def _atomic_write_json(target_path: str, payload: Any) -> None:
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    tmp_path = os.path.join(parent, f'.{os.path.basename(target_path)}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp')
    try:
        with open(tmp_path, 'w', encoding='utf-8') as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, target_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _read_store_unlocked(store_path: str) -> Dict[str, str]:
    if not os.path.isfile(store_path):
        _FILE_CACHE.pop(store_path, None)
        return {}
    try:
        st = os.stat(store_path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}

    cached = _FILE_CACHE.get(store_path)
    if cached and cached.get('sig') == sig:
        return dict(cached['data'])

    try:
        with open(store_path, 'r', encoding='utf-8') as fh:
            raw = json.load(fh)
    except Exception:
        return {}

    cleaned: Dict[str, str] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            norm_k = normalize_code(k)
            if norm_k and is_valid_stock_name(v, norm_k):
                cleaned[norm_k] = str(v).strip()

    _FILE_CACHE[store_path] = {'sig': sig, 'data': dict(cleaned)}
    return cleaned


def _write_store_unlocked(store_path: str, data: Mapping[str, str]) -> None:
    ordered = {k: data[k] for k in sorted(data.keys())}
    _atomic_write_json(store_path, ordered)
    try:
        st = os.stat(store_path)
        _FILE_CACHE[store_path] = {'sig': (st.st_mtime_ns, st.st_size), 'data': dict(ordered)}
    except OSError:
        _FILE_CACHE.pop(store_path, None)


def _load_checked_meta(store_path: str) -> Dict[str, float]:
    meta_path = _resolve_meta_path(store_path)
    if not os.path.isfile(meta_path):
        return {}
    try:
        with open(meta_path, 'r', encoding='utf-8') as fh:
            raw = json.load(fh)
        checked = (raw or {}).get('checked_at') if isinstance(raw, dict) else {}
        if not isinstance(checked, dict):
            return {}
        out: Dict[str, float] = {}
        for k, v in checked.items():
            nk = normalize_code(k)
            if not nk:
                continue
            try:
                out[nk] = float(v)
            except (TypeError, ValueError):
                continue
        return out
    except Exception:
        return {}


def _mark_checked(store_path: str, tickers: Iterable[str], ts: Optional[float] = None) -> None:
    clean_list = [normalize_code(t) for t in (tickers or [])]
    clean_list = [t for t in clean_list if t]
    if not clean_list:
        return
    now_ts = float(ts if ts is not None else time.time())
    meta_path = _resolve_meta_path(store_path)
    with _CACHE_LOCK:
        checked = _load_checked_meta(store_path)
        for t in clean_list:
            checked[t] = now_ts
        ordered = {k: checked[k] for k in sorted(checked.keys())}
        try:
            _atomic_write_json(meta_path, {'checked_at': ordered})
        except Exception:
            pass


def load_stock_names(data_dir: Optional[str] = None) -> Dict[str, str]:
    """读取永久股票简称映射表（返回浅拷贝）。"""
    store_path = resolve_store_path(data_dir)
    with _CACHE_LOCK:
        return dict(_read_store_unlocked(store_path))


def upsert_stock_names(
    mapping: Mapping[str, Any],
    *,
    data_dir: Optional[str] = None,
    overwrite: bool = False,
) -> Dict[str, str]:
    """批量合并合法简称到永久表并原子落盘，返回更新后的完整字典。"""
    store_path = resolve_store_path(data_dir)
    with _CACHE_LOCK:
        current = _read_store_unlocked(store_path)
        changed = False
        for raw_k, raw_v in (mapping or {}).items():
            norm_k = normalize_code(raw_k)
            if not norm_k or not is_valid_stock_name(raw_v, norm_k):
                continue
            clean_v = str(raw_v).strip()
            if overwrite or norm_k not in current:
                if current.get(norm_k) != clean_v:
                    current[norm_k] = clean_v
                    changed = True
        if changed:
            _write_store_unlocked(store_path, current)
        return dict(current)


def set_stock_name(
    ticker: str,
    name: Any,
    *,
    data_dir: Optional[str] = None,
    overwrite: bool = True,
) -> bool:
    """写入单只股票简称到永久表；若代码或名称无效则跳过并返回 False。"""
    norm_k = normalize_code(ticker)
    if not norm_k or not is_valid_stock_name(name, norm_k):
        return False
    store_path = resolve_store_path(data_dir)
    clean_v = str(name).strip()
    with _CACHE_LOCK:
        current = _read_store_unlocked(store_path)
        if not overwrite and norm_k in current:
            return False
        if current.get(norm_k) == clean_v:
            return True
        current[norm_k] = clean_v
        _write_store_unlocked(store_path, current)
        return True


def mark_stock_name_verified(
    ticker: str,
    name: Any,
    *,
    data_dir: Optional[str] = None,
) -> bool:
    """将实时行情核验到的最新官方简称热更新入永久表，并刷新核验时间戳。"""
    norm_k = normalize_code(ticker)
    if not norm_k or not is_valid_stock_name(name, norm_k):
        return False
    ok = set_stock_name(norm_k, name, data_dir=data_dir, overwrite=True)
    if ok:
        _mark_checked(resolve_store_path(data_dir), [norm_k])
    return ok


def _load_watchlist_map() -> Dict[str, str]:
    result: Dict[str, str] = {}
    try:
        from api.watchlist import load_watchlist
        for item in load_watchlist() or []:
            if not item or len(item) < 2:
                continue
            norm_k = normalize_code(item[0])
            if norm_k and is_valid_stock_name(item[1], norm_k):
                result[norm_k] = str(item[1]).strip()
    except Exception:
        pass
    return result


def _read_company_basic_name(eff_data_dir: str, norm_code: str) -> str:
    basic_file = os.path.join(eff_data_dir, norm_code, f'{norm_code}_company_basic.json')
    if not os.path.isfile(basic_file):
        return ''
    try:
        with open(basic_file, 'r', encoding='utf-8') as fh:
            info = (json.load(fh) or {}).get('basic_info') or {}
            cand = info.get('公司简称') or info.get('股票简称') or ''
            if is_valid_stock_name(cand, norm_code):
                return str(cand).strip()
    except Exception:
        pass
    return ''


def _read_backtest_csv_names(eff_data_dir: str, target_codes: Optional[set] = None) -> Dict[str, str]:
    found: Dict[str, str] = {}
    try:
        csv_paths = sorted(glob.glob(os.path.join(eff_data_dir, 'backtest_results_*.csv')), reverse=True)[:4]
    except Exception:
        csv_paths = []

    for csv_path in csv_paths:
        try:
            with open(csv_path, 'r', encoding='utf-8-sig') as fh:
                reader = csv.DictReader(fh)
                if not reader.fieldnames:
                    continue
                code_col = 'ticker' if 'ticker' in reader.fieldnames else (
                    '股票代码' if '股票代码' in reader.fieldnames else reader.fieldnames[0]
                )
                name_col = 'company_name' if 'company_name' in reader.fieldnames else (
                    '公司简称' if '公司简称' in reader.fieldnames else (
                        reader.fieldnames[1] if len(reader.fieldnames) >= 2 else ''
                    )
                )
                if not name_col:
                    continue
                for row in reader:
                    norm_k = normalize_code(row.get(code_col))
                    if not norm_k or norm_k in found:
                        continue
                    if target_codes is not None and norm_k not in target_codes:
                        continue
                    cand = row.get(name_col)
                    if is_valid_stock_name(cand, norm_k):
                        found[norm_k] = str(cand).strip()
        except Exception:
            continue
    return found


def seed_from_local_sources(data_dir: Optional[str] = None) -> Dict[str, str]:
    """扫描本地自选池与公司基本面文件，将已知简称批量沉淀入永久表（不覆盖已有项）。"""
    eff_data_dir = _effective_data_dir(data_dir)
    collected: Dict[str, str] = {}

    for code, name in _load_watchlist_map().items():
        collected.setdefault(code, name)

    if os.path.isdir(eff_data_dir):
        try:
            entries = os.listdir(eff_data_dir)
        except OSError:
            entries = []
        for entry in entries:
            norm_k = normalize_code(entry)
            if not norm_k:
                continue
            name = _read_company_basic_name(eff_data_dir, norm_k)
            if name:
                collected.setdefault(norm_k, name)

    for code, name in _read_backtest_csv_names(eff_data_dir).items():
        collected.setdefault(code, name)

    if collected:
        return upsert_stock_names(collected, data_dir=data_dir, overwrite=False)
    return load_stock_names(data_dir=data_dir)


def _lookup_local_name(
    norm_code: str,
    data_dir: Optional[str] = None,
    *,
    store_map: Optional[Mapping[str, str]] = None,
    watchlist_map: Optional[Mapping[str, str]] = None,
    csv_map: Optional[Mapping[str, str]] = None,
) -> str:
    """按 永久表 -> watchlist -> company_basic -> backtest_results CSV 顺序查找本地名称。"""
    s_map = store_map if store_map is not None else load_stock_names(data_dir)
    if norm_code in s_map and is_valid_stock_name(s_map[norm_code], norm_code):
        return s_map[norm_code]

    w_map = watchlist_map if watchlist_map is not None else _load_watchlist_map()
    if norm_code in w_map and is_valid_stock_name(w_map[norm_code], norm_code):
        return w_map[norm_code]

    eff_data_dir = _effective_data_dir(data_dir)
    basic_name = _read_company_basic_name(eff_data_dir, norm_code)
    if basic_name:
        return basic_name

    c_map = csv_map if csv_map is not None else _read_backtest_csv_names(eff_data_dir, {norm_code})
    if norm_code in c_map and is_valid_stock_name(c_map[norm_code], norm_code):
        return c_map[norm_code]

    return ''


def _extract_company_basic_name(payload: Any, norm_code: str) -> str:
    candidate_dicts: List[Mapping[str, Any]] = []
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, Mapping):
                candidate_dicts.append(item)
    elif isinstance(payload, Mapping):
        if isinstance(payload.get('basic_info'), Mapping):
            candidate_dicts.append(payload['basic_info'])
        candidate_dicts.append(payload)

    for d in candidate_dicts:
        for key in ('SECURITY_NAME_ABBR', '公司简称', '股票简称', 'ORG_SHORT_NAME'):
            cand = d.get(key)
            if is_valid_stock_name(cand, norm_code):
                return str(cand).strip()
    return ''


def _fetch_remote_single_status(norm_code: str) -> Tuple[str, bool]:
    """在线查询单只股票简称；返回 (简称, 是否有任意网络请求成功完成)。"""
    if not _CODE_FULL_RE.fullmatch(norm_code):
        return '', False

    any_completed = False
    try:
        import data_hub
        quote = data_hub.fetch('stock_realtime_quote', ticker=norm_code)
        any_completed = True
        q_name = str((quote or {}).get('name') or '').strip()
        if is_valid_stock_name(q_name, norm_code):
            return q_name, True
    except Exception:
        pass

    # 实时行情未拿到名称（如已退市、北交所冷门或停牌下线），兜底东财 F10 公司基础资料
    try:
        import data_hub
        basic = data_hub.fetch('stock_company_basic', ticker=norm_code, allow_empty=True)
        any_completed = True
        b_name = _extract_company_basic_name(basic, norm_code)
        if b_name:
            return b_name, True
    except Exception:
        pass

    return '', any_completed


def _fetch_remote_single(norm_code: str) -> str:
    name, _ = _fetch_remote_single_status(norm_code)
    return name


def _fetch_remote_names_batch_with_status(tickers: List[str]) -> Tuple[Dict[str, str], bool]:
    """在线批量查询股票简称，并返回 (简称字典, 是否有至少一次远程请求正常响应)。"""
    clean_tickers: List[str] = []
    seen = set()
    for t in tickers or []:
        nt = normalize_code(t)
        if nt and nt not in seen:
            seen.add(nt)
            clean_tickers.append(nt)

    if not clean_tickers:
        return {}, False

    try:
        app_paths.ensure_ssl_certificates()
    except Exception:
        pass

    if len(clean_tickers) == 1:
        name, ok = _fetch_remote_single_status(clean_tickers[0])
        return ({clean_tickers[0]: name} if name else {}), ok

    found: Dict[str, str] = {}
    any_ok = False
    all_supported = [t for t in clean_tickers if t.endswith(('.SH', '.SZ', '.BJ'))]

    if all_supported:
        try:
            from data_hub.providers import to_prefix_symbol
            from data_hub.transport import get_transport

            transport = get_transport()
            batch_size = 80
            for start in range(0, len(all_supported), batch_size):
                batch = all_supported[start:start + batch_size]
                symbols = [to_prefix_symbol(t) for t in batch]
                url = f"https://qt.gtimg.cn/q={','.join(symbols)}"
                try:
                    text = transport.urlopen_text(
                        url,
                        headers={'Referer': 'https://gu.qq.com/'},
                        encoding='gbk',
                        timeout=5.0,
                    )
                    any_ok = True
                except Exception:
                    continue
                for raw_line in str(text or '').strip().split(';'):
                    if '~' not in raw_line or '=' not in raw_line:
                        continue
                    lhs, rhs = raw_line.split('=', 1)
                    sym = lhs.strip().split('_')[-1]
                    norm_t = normalize_code(sym)
                    if not norm_t:
                        continue
                    parts = rhs.strip().strip('"').split('~')
                    if len(parts) >= 2 and is_valid_stock_name(parts[1], norm_t):
                        found[norm_t] = parts[1].strip()
        except Exception:
            pass

    for t in clean_tickers:
        if t in found:
            continue
        fallback_name, single_ok = _fetch_remote_single_status(t)
        if single_ok:
            any_ok = True
        if fallback_name:
            found[t] = fallback_name

    return found, any_ok


def _fetch_remote_names_batch(tickers: List[str]) -> Dict[str, str]:
    """在线批量查询股票简称；单股走 data_hub 多源降级，多股优先走腾讯批量网关并逐只兜底。"""
    found, _ = _fetch_remote_names_batch_with_status(tickers)
    return found


def resolve_stock_names(
    tickers: Iterable[Any],
    *,
    allow_remote: bool = True,
    data_dir: Optional[str] = None,
    persist: bool = True,
    refresh_stale: bool = False,
    max_age_seconds: float = DEFAULT_REFRESH_TTL_SECONDS,
) -> Dict[str, str]:
    """批量解析股票简称并自动沉淀回永久映射表；开启 refresh_stale 时会定期纠偏更名/ST 状态。"""
    normalized_list: List[str] = []
    seen = set()
    for raw in tickers or []:
        nt = normalize_code(raw)
        if nt and nt not in seen:
            seen.add(nt)
            normalized_list.append(nt)

    if not normalized_list:
        return {}

    store_path = resolve_store_path(data_dir)
    store_map = load_stock_names(data_dir)
    resolved: Dict[str, str] = {}
    missing_from_store: List[str] = []

    for nt in normalized_list:
        val = store_map.get(nt, '')
        if is_valid_stock_name(val, nt):
            resolved[nt] = val
        else:
            missing_from_store.append(nt)

    newly_discovered: Dict[str, str] = {}
    still_missing: List[str] = []

    if missing_from_store:
        eff_data_dir = _effective_data_dir(data_dir)
        watchlist_map = _load_watchlist_map()
        csv_map = _read_backtest_csv_names(eff_data_dir, set(missing_from_store))

        for nt in missing_from_store:
            local_name = _lookup_local_name(
                nt,
                data_dir=data_dir,
                store_map=store_map,
                watchlist_map=watchlist_map,
                csv_map=csv_map,
            )
            if local_name:
                resolved[nt] = local_name
                newly_discovered[nt] = local_name
            else:
                still_missing.append(nt)

    remote_checked_ok: List[str] = []
    if still_missing and allow_remote:
        remote_found, any_ok = _fetch_remote_names_batch_with_status(still_missing)
        for nt, r_name in remote_found.items():
            if is_valid_stock_name(r_name, nt):
                resolved[nt] = r_name
                newly_discovered[nt] = r_name
        if any_ok:
            remote_checked_ok.extend(still_missing)

    if persist and newly_discovered:
        upsert_stock_names(newly_discovered, data_dir=data_dir, overwrite=False)

    # 定期刷新已有但超期的股票（识别更名、ST/*ST 戴帽摘帽），绝不用空值覆盖已退市股票的旧名
    if refresh_stale and allow_remote:
        now_ts = time.time()
        checked_meta = _load_checked_meta(store_path)
        stale_tickers = [
            nt for nt in normalized_list
            if nt in store_map and nt not in remote_checked_ok
            and (now_ts - checked_meta.get(nt, 0.0)) > max(0.0, float(max_age_seconds))
        ]
        if stale_tickers:
            refreshed_map, any_ok = _fetch_remote_names_batch_with_status(stale_tickers)
            valid_updates: Dict[str, str] = {}
            for nt, new_name in refreshed_map.items():
                if is_valid_stock_name(new_name, nt):
                    resolved[nt] = new_name
                    if store_map.get(nt) != new_name:
                        valid_updates[nt] = new_name
            if persist and valid_updates:
                upsert_stock_names(valid_updates, data_dir=data_dir, overwrite=True)
            if any_ok:
                remote_checked_ok.extend(stale_tickers)

    if persist and remote_checked_ok:
        _mark_checked(store_path, remote_checked_ok)

    return resolved


def get_stock_name(
    ticker: Any,
    *,
    allow_remote: bool = True,
    data_dir: Optional[str] = None,
    persist: bool = True,
    refresh_stale: bool = False,
    max_age_seconds: float = DEFAULT_REFRESH_TTL_SECONDS,
) -> str:
    """解析单只股票的真实简称，查不到时返回空串。"""
    norm_code = normalize_code(ticker)
    if not norm_code:
        return ''
    mapping = resolve_stock_names(
        [norm_code],
        allow_remote=allow_remote,
        data_dir=data_dir,
        persist=persist,
        refresh_stale=refresh_stale,
        max_age_seconds=max_age_seconds,
    )
    return mapping.get(norm_code, '')
