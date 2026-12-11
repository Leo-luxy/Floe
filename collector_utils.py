# collector_utils.py
"""采集器共享 JSON 日期编码与原子增量 CSV 写入工具。"""
from __future__ import annotations

import csv
import json
import os
import uuid
from datetime import date, datetime
from typing import Callable, Iterable, Sequence

import pandas as pd


class DateEncoder(json.JSONEncoder):
    """自定义 JSON 编码器，统一处理 date / datetime / pandas.Timestamp。"""

    def default(self, obj):
        if isinstance(obj, (date, datetime)):
            try:
                return obj.strftime("%Y-%m-%d")
            except Exception:
                return None
        if isinstance(obj, pd.Timestamp):
            try:
                if pd.isna(obj):
                    return None
                return obj.strftime("%Y-%m-%d")
            except Exception:
                return None
        return super().default(obj)


def merge_save_csv(
    file_path: str,
    data: Iterable[dict],
    fieldnames: Sequence[str],
    key_fn: Callable[[dict], object],
    *,
    skip_empty_key: bool = False,
) -> None:
    """安全增量合并并原子写入 CSV 文件（保留已有顺序优先去重）。"""
    rows = list(data or [])
    if not rows:
        return

    abs_path = os.path.abspath(file_path)
    os.makedirs(os.path.dirname(abs_path), exist_ok=True)

    existing_data: list[dict] = []
    if os.path.exists(abs_path) and os.path.getsize(abs_path) > 0:
        try:
            with open(abs_path, "r", encoding="utf-8-sig") as f:
                existing_data = list(csv.DictReader(f))
        except Exception:
            existing_data = []

    seen = set()
    merged: list[dict] = []
    for row in existing_data + rows:
        key = key_fn(row)
        if skip_empty_key:
            if key and key in seen:
                continue
            if key:
                seen.add(key)
        else:
            if key in seen:
                continue
            seen.add(key)
        merged.append(row)

    all_fieldnames = list(fieldnames)
    for row in merged:
        for k in row.keys():
            if k not in all_fieldnames:
                all_fieldnames.append(k)

    tmp_path = f"{abs_path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=all_fieldnames)
            writer.writeheader()
            writer.writerows(merged)
        os.replace(tmp_path, abs_path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
