# api/detailed.py
# 详细模式相关的API（单步数据抓取/分析/查询）
import os
import sys
import subprocess
import json
import time
from flask import Blueprint, request, jsonify

from .common import (
    get_exchange_suffix,
    try_acquire_active_task,
    release_active_task,
    build_task_conflict_response,
)

# 创建蓝图
detailed_bp = Blueprint('detailed', __name__)

# 单脚本执行白名单：仅允许前端及内部明确声明的受控脚本与固定参数
ALLOWED_SINGLE_PROGRAMS = {
    'analyze_em_financial.py': ('analyze_em_financial.py',),
    'analyze_financial_statements.py': ('analyze_financial_statements.py',),
    'analyze_fund_flow.py': ('analyze_fund_flow.py',),
    'analyze_margin_data.py': ('analyze_margin_data.py',),
    'analyze_peer_comparison.py': ('analyze_peer_comparison.py',),
    'analyze_performance_forecast.py': ('analyze_performance_forecast.py',),
    'analyze_research_reports.py': ('analyze_research_reports.py',),
    'analyze_shareholder_structure.py': ('analyze_shareholder_structure.py',),
    'analyze_technical_trend.py': ('analyze_technical_trend.py',),
    'analyze_valuation_data.py': ('analyze_valuation_data.py',),
    'batch_analyze.py --mode all': ('batch_analyze.py', '--mode', 'all'),
    'batch_analyze.py --mode daily': ('batch_analyze.py', '--mode', 'daily'),
    'batch_analyze.py --mode periodic': ('batch_analyze.py', '--mode', 'periodic'),
    'calculate_financial_indicators.py': ('calculate_financial_indicators.py',),
    'calculate_technical_trend_ds.py': ('calculate_technical_trend_ds.py',),
    'daily/batch_analysis.py': ('daily/batch_analysis.py',),
    'data_collector.py': ('data_collector.py',),
    'check_data_updates.py': ('check_data_updates.py',),
    'stock_company_info_collector.py': ('stock_company_info_collector.py',),
    'stock_market_data_collector.py': ('stock_market_data_collector.py',),
    'financial_indicators_collector.py': ('financial_indicators_collector.py',),
    'em_financial_collector.py': ('em_financial_collector.py',),
    'shenwan_industry_collector.py': ('shenwan_industry_collector.py',),
    'north_holdings.py': ('north_holdings.py',),
    'shareholders_collector.py': ('shareholders_collector.py',),
    'shareholder_num_collector.py': ('shareholder_num_collector.py',),
    'org_hold_collector.py': ('org_hold_collector.py',),
    'batch_margin_collector.py': ('batch_margin_collector.py',),
    'important_missing_data_collector.py': ('important_missing_data_collector.py',),
    'eastmoney_fetcher.py --type all': ('eastmoney_fetcher.py', '--type', 'all'),
    'eastmoney_fetcher.py --type market_performance': ('eastmoney_fetcher.py', '--type', 'market_performance'),
    'eastmoney_fetcher.py --type industry_valuation': ('eastmoney_fetcher.py', '--type', 'industry_valuation'),
    'eastmoney_fetcher.py --type industry_peers': ('eastmoney_fetcher.py', '--type', 'industry_peers'),
    'eastmoney_fetcher.py --type industry_growth': ('eastmoney_fetcher.py', '--type', 'industry_growth'),
    'eastmoney_fetcher.py --type dupont': ('eastmoney_fetcher.py', '--type', 'dupont'),
    'Process/financial_structured_analyzer.py': ('Process/financial_structured_analyzer.py',),
    'Process/sentiment_valuation_analyzer.py': ('Process/sentiment_valuation_analyzer.py',),
    'Process/shareholder_structure_analyzer.py': ('Process/shareholder_structure_analyzer.py',),
    'Process/research_report_analyzer.py': ('Process/research_report_analyzer.py',),
    'Process/two_layer_decision_analyzer.py': ('Process/two_layer_decision_analyzer.py',),
    'stock_ai_comprehensive_analyzer.py': ('stock_ai_comprehensive_analyzer.py',),
}

_QUERY_FILE_SPECS = {
    'periodic': (
        ('company_basic.json', '公司基本信息、经营范围、财务摘要等', '季度'),
        ('research_reports.csv', '研究报告数据', '季度'),
        ('financial_profit.csv', '财务报表-利润表数据', '季度'),
        ('financial_balance.csv', '财务报表-资产负债表数据', '季度'),
        ('north_holdings.csv', '北向资金持股数据', '季度'),
        ('financial_indicators.json', '毛利率、净利率、资产负债率、流动比率等财务指标', '季度'),
        ('dupont_data.csv', '从东方财富获取的杜邦分析数据', '季度'),
        ('growth_ratio_data.csv', '从东方财富获取的增长率数据', '季度'),
        ('main_financial_data.csv', '从东方财富获取的主要财务指标数据', '季度'),
        ('financial_indicators_calculated.json', '计算的财务指标数据，包括盈利能力、偿债能力、运营能力、现金流和成长能力指标', '季度'),
    ),
    'daily': (
        ('qfq.csv', '开盘价、收盘价、最高价、最低价、成交量、成交额等基础数据', '每日'),
        ('indicators.csv', '日线技术指标数据', '每日'),
        ('technical_trend_analysis.json', '日线技术趋势数据', '每日'),
        ('fund_flow.csv', '主力资金、超大单、大单、中单、小单的流入流出情况', '每日'),
        ('margin_data.csv', '融资余额、融券余额、融资买入额、融券卖出量等数据', '每日'),
        ('valuation.csv', '市盈率、市净率、市销率等估值指标', '每日'),
    ),
    'performance': (
        ('performance_forecast.csv', '公司业绩预告数据', '按需'),
        ('ex_dividend.csv', '公司分红记录', '按需'),
    ),
    'shareholder': (
        ('historical_shareholders.csv', '前十大持股股东数据', '季度'),
        ('shareholder_num.csv', '股东户数、户均持股等数据', '季度'),
        ('shareholder_num_info.csv', '股东户数详细信息数据', '季度'),
        ('institutional_holdings.csv', '机构持股明细数据', '季度'),
    ),
    'industry': (
        ('market_performance.json', '股票历史日度市场表现数据', '按需'),
        ('industry_valuation.json', '股票行业估值排名数据', '按需'),
        ('industry_peers.json', '股票同行业公司数据', '按需'),
        ('industry_growth.json', '股票行业成长能力排名数据', '按需'),
        ('dupont_analysis.json', '股票杜邦分析行业排名数据', '按需'),
        ('industry_info.json', '股票申万行业数据', '按需'),
    ),
}


def _get_data_root() -> str:
    try:
        from config import DATA_DIR as _cfg_data_dir
        return _cfg_data_dir
    except Exception:
        try:
            import app_paths as _ap
            return _ap.get_data_dir()
        except Exception:
            return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')


def _run_py_cmd(cmd, timeout: int = 600):
    """统一执行单步调试命令（兼容 argv 列表与 shell 字符串、源码态与冻结态，带超时保护）。"""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    use_shell = not isinstance(cmd, (list, tuple))
    try:
        import app_paths as _ap
        real_cmd = list(cmd) if not use_shell else _ap.rewrite_shell_python_cmd(cmd)
        env = _ap.subprocess_env()
        run_cwd = _ap.get_user_data_dir() if _ap.is_packaged_mode() else project_root
    except Exception:
        if not use_shell:
            real_cmd = list(cmd)
        else:
            real_cmd = (f'"{sys.executable}" ' + cmd[len('python '):]) if cmd.startswith('python ') else cmd
        env = os.environ.copy()
        run_cwd = project_root
    popen_extra = {}
    if os.name == 'nt':
        popen_extra['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        return subprocess.run(
            real_cmd, shell=use_shell, capture_output=True,
            text=True, encoding='utf-8', errors='replace',
            cwd=run_cwd, env=env, timeout=timeout,
            **popen_extra,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            real_cmd, 124, stdout='', stderr=f'执行超时（超过 {timeout} 秒）'
        )

@detailed_bp.route('/detailed_function', methods=['POST'])
def detailed_function():
    """执行详细功能"""
    data = request.json or {}
    function_type = str(data.get('function_type') or '').strip()
    data_type = str(data.get('data_type') or '').strip()
    stock_code = str(data.get('stock_code') or '').strip()
    
    if not stock_code or len(stock_code) != 6 or not stock_code.isdigit():
        return jsonify({
            'success': False,
            'message': '请输入6位数字的股票代码'
        })
    
    full_stock_code = stock_code + get_exchange_suffix(stock_code)

    op_state = None
    op_id = None
    if function_type in ('fetch_data', 'analyze_data'):
        if data_type not in ('daily', 'periodic', 'performance', 'shareholder', 'industry'):
            return jsonify({
                'success': False,
                'message': '无效的数据类型'
            })
        action_label = '抓取' if function_type == 'fetch_data' else '分析'
        op_id = f"detailed_{stock_code}_{int(time.time() * 1000)}"
        op_state = {
            'status': 'running',
            'progress': 10,
            'progress_label': f'正在{action_label} {data_type} 数据...',
            'messages': [f'正在{action_label} {full_stock_code} ({data_type})...'],
        }
        acquired, active = try_acquire_active_task(
            op_id,
            task_key='ops-detailed',
            page_key='settings-detailed',
            task_name='数据操作',
            task_detail=f'{full_stock_code} · {action_label}{data_type}',
            status_getter=lambda st=op_state: st,
        )
        if not acquired:
            return jsonify(build_task_conflict_response(active))

    def _run_batch_commands(commands):
        outputs = []
        total = max(1, len(commands))
        for idx, cmd in enumerate(commands):
            if op_state is not None:
                op_state['progress'] = int(10 + (85 * idx) / total)
                op_state['progress_label'] = f'正在执行 ({idx + 1}/{total})'
                op_state['messages'].append(f'[{idx + 1}/{total}] {cmd}')
            result = _run_py_cmd(cmd)
            outputs.append(f"执行命令: {cmd}\n输出: {result.stdout}\n错误: {result.stderr}\n返回码: {result.returncode}")
        if op_state is not None:
            op_state['progress'] = 95
        return outputs

    try:
        if function_type == 'fetch_data':
            # 抓取数据
            if data_type == 'periodic':
                # 抓取低频数据，依次执行五个程序
                commands = [
                    f'python stock_company_info_collector.py --ticker {full_stock_code}',
                    f'python north_holdings.py --ticker {full_stock_code}',
                    f'python financial_indicators_collector.py --ticker {full_stock_code}',
                    f'python em_financial_collector.py --ticker {full_stock_code}',
                    f'python calculate_financial_indicators.py --ticker {full_stock_code}'
                ]
                outputs = _run_batch_commands(commands)
                return jsonify({
                    'success': True,
                    'message': '低频数据抓取完成',
                    'output': '\n\n'.join(outputs)
                })
            else:
                # 其他数据类型的抓取
                if data_type == 'daily':
                    commands = [
                        f'python check_data_updates.py --ticker {full_stock_code}',
                        f'python calculate_technical_trend_ds.py --ticker {full_stock_code}',
                    ]
                    outputs = _run_batch_commands(commands)
                    return jsonify({'success': True, 'message': '日更数据抓取完成', 'output': '\n\n'.join(outputs)})
                elif data_type == 'performance':
                    # 抓取业绩预告与分红数据
                    command = f'python important_missing_data_collector.py --ticker {full_stock_code}'
                elif data_type == 'shareholder':
                    # 抓取股东数据，依次执行三个程序
                    commands = [
                        f'python shareholders_collector.py --ticker {full_stock_code}',
                        f'python shareholder_num_collector.py --ticker {full_stock_code}',
                        f'python org_hold_collector.py --ticker {full_stock_code}'
                    ]
                    outputs = _run_batch_commands(commands)
                    return jsonify({
                        'success': True,
                        'message': '股东数据抓取完成',
                        'output': '\n\n'.join(outputs)
                    })
                elif data_type == 'industry':
                    # 统一单进程抓取全部 5 类东财 F10 行业数据 + 申万行业数据
                    commands = [
                        f'python eastmoney_fetcher.py --type all --ticker {full_stock_code}',
                        f'python shenwan_industry_collector.py --ticker {full_stock_code}'
                    ]
                    outputs = _run_batch_commands(commands)
                    return jsonify({
                        'success': True,
                        'message': '同行对比数据抓取完成',
                        'output': '\n\n'.join(outputs)
                    })
                else:
                    return jsonify({
                        'success': False,
                        'message': '无效的数据类型'
                    })
                
                # 执行命令
                if op_state is not None:
                    op_state['progress'] = 35
                    op_state['messages'].append(command)
                result = _run_py_cmd(command)
                
                if result.returncode == 0:
                    return jsonify({
                        'success': True,
                        'message': '功能执行成功',
                        'output': result.stdout
                    })
                else:
                    return jsonify({
                        'success': False,
                        'message': '功能执行失败',
                        'error': result.stderr
                    })
        
        elif function_type == 'analyze_data':
            # 分析数据
            if data_type == 'periodic':
                # 分析低频数据
                command = f'python batch_analyze.py --mode periodic --ticker {full_stock_code}'
            elif data_type == 'daily':
                # 分析日更数据
                command = f'python batch_analyze.py --mode daily --ticker {full_stock_code}'
            elif data_type == 'performance':
                # 分析业绩预告与分红数据
                command = f'python analyze_performance_forecast.py --ticker {full_stock_code}'
            elif data_type == 'shareholder':
                # 分析股东数据
                command = f'python analyze_shareholder_structure.py --ticker {full_stock_code}'
            elif data_type == 'industry':
                # 分析同行对比数据
                command = f'python analyze_peer_comparison.py --ticker {full_stock_code}'
            else:
                return jsonify({
                    'success': False,
                    'message': '无效的数据类型'
                })
            
            # 执行命令
            if op_state is not None:
                op_state['progress'] = 35
                op_state['messages'].append(command)
            result = _run_py_cmd(command)
            
            if result.returncode == 0:
                return jsonify({
                    'success': True,
                    'message': '功能执行成功',
                    'output': result.stdout
                })
            else:
                return jsonify({
                    'success': False,
                    'message': '功能执行失败',
                    'error': result.stderr
                })
        
        elif function_type == 'query_data':
            # 查询数据
            data_dir = os.path.join(_get_data_root(), full_stock_code)

            if not os.path.exists(data_dir):
                return jsonify({
                    'success': False,
                    'message': f'未找到股票 {full_stock_code} 的数据'
                })

            specs = _QUERY_FILE_SPECS.get(data_type)
            if specs is not None:
                files_info = []
                for suffix, content_desc, freq in specs:
                    fname = f'{full_stock_code}_{suffix}'
                    fpath = os.path.join(data_dir, fname)
                    exists = os.path.exists(fpath)
                    files_info.append({
                        'file_name': fname,
                        'exists': exists,
                        'modified_time': os.path.getmtime(fpath) if exists else None,
                        'content': content_desc,
                        'update_frequency': freq,
                    })
                return jsonify({
                    'success': True,
                    'message': '查询成功',
                    'output': json.dumps(files_info, ensure_ascii=False, indent=2)
                })
            else:
                return jsonify({
                    'success': False,
                    'message': '无效的数据类型'
                })
        
        else:
            return jsonify({
                'success': False,
                'message': '无效的功能类型'
            })
    
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'执行功能失败：{str(e)}'
        })
    finally:
        if op_state is not None:
            op_state['status'] = 'completed'
        if op_id is not None:
            release_active_task(op_id)

@detailed_bp.route('/execute_single_function', methods=['POST'])
def execute_single_function():
    """执行单功能"""
    data = request.json or {}
    program = str(data.get('program') or '').strip()
    stock_code = str(data.get('stock_code') or '').strip()

    if not stock_code or len(stock_code) != 6 or not stock_code.isdigit():
        return jsonify({
            'success': False,
            'message': '请输入6位数字的股票代码'
        })

    if not program:
        return jsonify({
            'success': False,
            'message': '请选择要执行的程序'
        })

    spec = ALLOWED_SINGLE_PROGRAMS.get(program)
    if spec is None:
        return jsonify({
            'success': False,
            'message': f'不允许执行的程序: {program}'
        })

    full_stock_code = stock_code + get_exchange_suffix(stock_code)
    op_id = f"single_{stock_code}_{int(time.time() * 1000)}"
    op_state = {
        'status': 'running',
        'progress': 30,
        'progress_label': f'正在运行 {program}',
        'messages': [f'正在运行 {program} --ticker {full_stock_code}'],
    }
    acquired, active = try_acquire_active_task(
        op_id,
        task_key='ops-single',
        page_key='settings-single',
        task_name='脚本运行',
        task_detail=f'{program} ({full_stock_code})',
        status_getter=lambda st=op_state: st,
    )
    if not acquired:
        return jsonify(build_task_conflict_response(active))

    try:
        import app_paths as _ap
        script_rel, *fixed_args = spec
        argv = _ap.python_script_argv(script_rel, *fixed_args, '--ticker', full_stock_code)
        result = _run_py_cmd(argv)
        
        if result.returncode == 0:
            return jsonify({
                'success': True,
                'message': '程序执行成功',
                'output': result.stdout
            })
        else:
            return jsonify({
                'success': False,
                'message': '程序执行失败',
                'error': result.stderr
            })
    
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'执行程序失败：{str(e)}'
        })
    finally:
        op_state['status'] = 'completed'
        release_active_task(op_id)
