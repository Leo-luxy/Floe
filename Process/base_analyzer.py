# base_analyzer.py
"""Process 结构化分析器公共基类。"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Optional

import pandas as pd

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


def load_project_config():
    """加载根目录 config.py，避免与同路径下命名冲突。"""
    import importlib.util

    config_path = os.path.join(_PROJECT_ROOT, "config.py")
    spec = importlib.util.spec_from_file_location("project_config", config_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BaseStructuredAnalyzer:
    """五维结构化 JSON 分析器共享基类。"""

    def __init__(self, ticker: str, data_dir: Optional[str] = None, init_shenwan: bool = True):
        if data_dir is None:
            data_dir = load_project_config().DATA_DIR
        self.ticker = ticker
        self.stock_dir = os.path.join(data_dir, ticker)
        self.data: dict[str, Any] = {}
        self.company_name: Optional[str] = None
        self.result: dict[str, Any] = {}
        self.industry_thresholds = None
        if init_shenwan:
            from shenwan_config import get_shenwan_thresholds
            self.shenwan_manager = get_shenwan_thresholds()
        else:
            self.shenwan_manager = None

    @staticmethod
    def format_decimal(value: Any, places: int = 2) -> float:
        """统一格式化小数位数。"""
        if value is None or pd.isna(value):
            return 0.0
        try:
            return round(float(value), places)
        except (ValueError, TypeError):
            return 0.0

    @staticmethod
    def format_dict_decimals(data: Any) -> Any:
        """递归格式化字典/列表中所有数值的小数位数。"""
        if isinstance(data, dict):
            return {k: BaseStructuredAnalyzer.format_dict_decimals(v) for k, v in data.items()}
        if isinstance(data, list):
            return [BaseStructuredAnalyzer.format_dict_decimals(item) for item in data]
        if isinstance(data, (int, float)) and not isinstance(data, bool):
            if isinstance(data, int):
                return data
            try:
                if data.is_integer():
                    return int(data)
            except (ValueError, TypeError):
                pass
            return BaseStructuredAnalyzer.format_decimal(data)
        return data

    def _load_json(self, key: str, filename: str, sub_key: Optional[str] = None) -> None:
        filepath = os.path.join(self.stock_dir, filename)
        if os.path.exists(filepath):
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    content = json.load(f)
                self.data[key] = content if sub_key is None else content.get(sub_key, {})
                print(f"  加载 {filename} 成功")
            except Exception as e:
                print(f"  加载 {filename} 失败: {e}")
        else:
            print(f"  文件不存在: {filename}")

    def _load_csv(
        self,
        key: str,
        filename: str,
        *,
        encoding: Optional[str] = None,
        skip_bad_lines: bool = False,
        unit_label: str = "条数据",
    ) -> None:
        filepath = os.path.join(self.stock_dir, filename)
        if os.path.exists(filepath):
            try:
                kwargs: dict[str, Any] = {}
                if encoding:
                    kwargs["encoding"] = encoding
                if skip_bad_lines:
                    kwargs["on_bad_lines"] = "skip"
                df = pd.read_csv(filepath, **kwargs)
                self.data[key] = df
                print(f"  加载 {filename} 成功，共 {len(df)} {unit_label}")
            except Exception as e:
                print(f"  加载 {filename} 失败: {e}")
        else:
            print(f"  文件不存在: {filename}")

    def _load_industry_thresholds_from_company_basic(self, verbose_metrics: bool = True) -> None:
        """从 company_basic 的板块层级加载申万行业阈值。"""
        if self.shenwan_manager is None:
            return
        company_basic = self.data.get("company_basic")
        if not company_basic:
            self.industry_thresholds = self.shenwan_manager._get_default_thresholds()
            return

        basic_info = company_basic.get("basic_info", {})
        industry_level = basic_info.get("板块名称层级", "")
        if not industry_level:
            self.industry_thresholds = self.shenwan_manager._get_default_thresholds()
            return

        industry_parts = industry_level.split("-")
        industry_name = industry_parts[-1].strip() if industry_parts else ""
        if not industry_name:
            self.industry_thresholds = self.shenwan_manager._get_default_thresholds()
            return

        level1_info = self.shenwan_manager.get_level1_industry_info(industry_name)
        if not level1_info:
            level1_name = industry_parts[0].strip() if industry_parts else ""
            level1_info = self.shenwan_manager.get_level1_industry_info(level1_name)
            if level1_info:
                print(f"  精确匹配失败，使用一级行业: {level1_name}")

        if level1_info:
            self.industry_thresholds = self.shenwan_manager.get_industry_thresholds(
                industry_name=level1_info.get("行业名称")
            )
            print(f"  加载申万行业阈值成功: {level1_info.get('行业名称')}")
            if verbose_metrics:
                print(f"    PE基准: {self.industry_thresholds.get('pe_medium', 'N/A')}")
                print(f"    PB基准: {self.industry_thresholds.get('pb_medium', 'N/A')}")
        else:
            self.industry_thresholds = self.shenwan_manager._get_default_thresholds()
            print("  未找到申万行业数据，使用默认阈值")

    @staticmethod
    def _atomic_write_json(filepath: str, payload: Any) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(filepath)), exist_ok=True)
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        try:
            import app_paths as _ap
            _ap.atomic_write_text(filepath, content)
        except Exception:
            tmp_path = f"{filepath}.{os.getpid()}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(content)
            os.replace(tmp_path, filepath)
