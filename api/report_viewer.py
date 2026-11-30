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
    stocks = []
    
    if os.path.exists(data_dir):
        for stock_dir in os.listdir(data_dir):
            # 检查是否是股票目录（包含.SH或.SZ后缀）
            if '.SH' in stock_dir or '.SZ' in stock_dir:
                # 提取股票代码和名称
                stock_code = stock_dir
                stock_name = stock_code  # 暂时使用股票代码作为名称
                
                # 尝试从公司信息文件中获取股票名称
                company_info_file = os.path.join(data_dir, stock_dir, f'{stock_dir}_company_basic.json')
                if os.path.exists(company_info_file):
                    try:
                        with open(company_info_file, 'r', encoding='utf-8') as f:
                            company_info = json.load(f)
                            # 尝试从 basic_info 中获取公司简称或股票简称
                            if 'basic_info' in company_info:
                                if '公司简称' in company_info['basic_info']:
                                    stock_name = company_info['basic_info']['公司简称']
                                elif '股票简称' in company_info['basic_info']:
                                    stock_name = company_info['basic_info']['股票简称']
                    except:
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
