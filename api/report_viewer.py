# api/report_viewer.py
# 报告查看器相关的API
import os
import sys
import json
from flask import Blueprint, request, jsonify

from .common import get_exchange_suffix, normalize_stock_code, collect_stock_reports

# 创建蓝图
report_viewer_bp = Blueprint('report_viewer', __name__)

@report_viewer_bp.route('/stocks')
def get_stocks():
    """获取股票列表"""
    try:
        from config import DATA_DIR
        data_dir = DATA_DIR
    except Exception:
        data_dir = 'data'
    codes = []

    if os.path.exists(data_dir):
        for stock_dir in os.listdir(data_dir):
            if ('.SH' in stock_dir or '.SZ' in stock_dir or '.BJ' in stock_dir) and os.path.isdir(
                os.path.join(data_dir, stock_dir)
            ):
                codes.append(stock_dir)

    codes.sort()
    name_map = {}
    try:
        import stock_name_store
        name_map = stock_name_store.resolve_stock_names(
            codes, allow_remote=False, data_dir=data_dir
        )
    except Exception:
        name_map = {}

    stocks = []
    for stock_code in codes:
        stock_name = name_map.get(stock_code) or stock_code
        if stock_name == stock_code:
            company_info_file = os.path.join(data_dir, stock_code, f'{stock_code}_company_basic.json')
            if os.path.exists(company_info_file):
                try:
                    with open(company_info_file, 'r', encoding='utf-8') as f:
                        company_info = json.load(f)
                        if 'basic_info' in company_info:
                            if '公司简称' in company_info['basic_info']:
                                stock_name = company_info['basic_info']['公司简称']
                            elif '股票简称' in company_info['basic_info']:
                                stock_name = company_info['basic_info']['股票简称']
                except Exception:
                    pass

        stocks.append({
            'code': stock_code,
            'name': stock_name
        })

    return jsonify({
        'success': True,
        'stocks': stocks
    })

@report_viewer_bp.route('/stock_reports/<stock_code>')
def get_stock_reports(stock_code):
    """获取股票的全部报告档案（总报告 + 各维度子报告），按生成日期倒序分组。"""
    full_stock_code = normalize_stock_code(stock_code)
    try:
        from config import DATA_DIR
        data_dir = os.path.join(DATA_DIR, full_stock_code)
    except Exception:
        data_dir = os.path.join('data', full_stock_code)

    if not os.path.exists(data_dir):
        return jsonify({
            'success': False,
            'message': '股票数据不存在'
        })

    reports, groups, sub_report_count = collect_stock_reports(
        data_dir, full_stock_code, summary_only=False
    )

    return jsonify({
        'success': True,
        'stock_code': full_stock_code,
        'reports': reports,
        'groups': groups,
        'sub_report_count': sub_report_count,
    })
