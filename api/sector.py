# api/sector.py
# 板块分析 API
# 遵循 api/backtest.py 的自包含 Blueprint 模式
# 提供：数据采集触发、分析触发、状态轮询、报告获取

import os
import sys
import subprocess
import json
import time
from datetime import datetime
from flask import Blueprint, request, jsonify
import threading
import queue
from .common import (
    try_acquire_active_task,
    release_active_task,
    build_task_conflict_response,
)

# 创建蓝图
sector_bp = Blueprint('sector', __name__)

# 任务队列和状态管理
sector_task_queue = queue.Queue()
sector_task_status = {}

# 项目路径
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    from config import DATA_DIR
except ImportError:
    DATA_DIR = os.path.join(project_root, 'data')

SECTOR_DATA_DIR = os.path.join(DATA_DIR, 'sector')
SECTOR_REPORT_DIR = os.path.join(SECTOR_DATA_DIR, 'reports')


def _spawn_sector_cmd(cmd: str):
    """统一启动板块子进程（兼容源码态解释器与 PyInstaller 冻结态）。"""
    try:
        import app_paths as _ap
        real_cmd = _ap.rewrite_shell_python_cmd(cmd)
        env = _ap.subprocess_env()
        run_cwd = _ap.get_user_data_dir() if _ap.is_packaged_mode() else project_root
    except Exception:
        real_cmd = (f'"{sys.executable}" ' + cmd[len('python '):]) if cmd.startswith('python ') else cmd
        env = os.environ.copy()
        run_cwd = project_root
    popen_extra = {}
    if os.name == 'nt':
        popen_extra['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    else:
        popen_extra['start_new_session'] = True
    return subprocess.Popen(
        real_cmd, shell=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=False, bufsize=0,
        cwd=run_cwd, env=env,
        **popen_extra,
    )


def _run_sector_cmd_with_timeout(cmd: str, on_line=None, timeout_seconds: int = 600, messages=None) -> int:
    """带超时保护执行板块子进程并逐行回调输出，超时返回 124 并终止整棵进程树。"""
    process = _spawn_sector_cmd(cmd)
    out_queue = queue.Queue()
    reader_done = threading.Event()

    def _reader():
        try:
            for line in _iter_sector_lines(process):
                out_queue.put(line)
        except Exception:
            pass
        finally:
            reader_done.set()

    reader_thread = threading.Thread(target=_reader, name='sector-stream-reader', daemon=True)
    reader_thread.start()

    deadline = time.monotonic() + float(timeout_seconds)
    poll_fn = getattr(process, 'poll', None)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            try:
                import app_paths as _ap_kill
                _ap_kill.terminate_process_tree(process)
            except Exception:
                try:
                    process.kill()
                except Exception:
                    pass
            try:
                if process.stdout:
                    process.stdout.close()
            except Exception:
                pass
            if isinstance(messages, list):
                messages.append(f'执行超时（超过 {int(timeout_seconds)} 秒），已终止板块子进程')
            return 124

        try:
            line = out_queue.get(timeout=min(0.1, remaining))
        except queue.Empty:
            exited = (poll_fn() is not None) if callable(poll_fn) else reader_done.is_set()
            if exited and reader_done.is_set() and out_queue.empty():
                break
            continue

        if on_line:
            on_line(line)

    rc = process.wait()
    try:
        if process.stdout:
            process.stdout.close()
    except Exception:
        pass
    return rc


def _iter_sector_lines(process):
    """按行解码板块子进程输出：UTF-8 优先，失败自动回退 GB18030（兼容单测 StringIO 与真实 BytesIO 管道）。"""
    while True:
        raw = process.stdout.readline()
        if not raw:
            break
        if isinstance(raw, str):
            yield raw
        else:
            try:
                import app_paths as _ap_dec
                yield _ap_dec.decode_subprocess_bytes(raw)
            except Exception:
                try:
                    yield raw.decode('utf-8')
                except UnicodeDecodeError:
                    yield raw.decode('gb18030', errors='replace')

# 内存缓存：避免同一进程内反复请求 akshare
_board_list_cache = {}


def _fetch_board_list_on_demand(sector_type):
    """按需获取板块列表，优先读缓存/CSV，不存在则自动从 akshare 拉取

    Args:
        sector_type: 'industry' | 'concept'

    Returns:
        pd.DataFrame | None: 板块列表 DataFrame，失败返回 None
    """
    import pandas as pd

    # 1. 内存缓存
    if sector_type in _board_list_cache:
        return _board_list_cache[sector_type]

    # 2. 磁盘缓存
    type_dir = os.path.join(SECTOR_DATA_DIR, sector_type)
    board_list_path = os.path.join(type_dir, '_board_list.csv')
    if os.path.exists(board_list_path):
        try:
            df = pd.read_csv(board_list_path)
            _board_list_cache[sector_type] = df
            return df
        except Exception:
            pass

    # 3. 统一经由 data_hub 实时拉取（自动协同 net_guard 与东财/同花顺降级）
    try:
        import data_hub

        os.makedirs(type_dir, exist_ok=True)
        df = data_hub.fetch("sector_board_list", board_type=sector_type)
        if df is not None and not df.empty:
            df.to_csv(board_list_path, index=False, encoding='utf-8-sig')
            _board_list_cache[sector_type] = df
            return df
    except Exception:
        pass  # 网络不可用时静默失败，后续逻辑会 fallback 到硬编码映射

    return None


# 常用板块代码 → (名称, 标准指数代码) 硬编码映射
_FALLBACK_BOARD_INFO = {
    'BK0477': ('黄金',       'sh000819'),
    'BK0478': ('有色金属',   'sh000819'),
    'BK0479': ('煤炭',       'sz399990'),
    'BK0480': ('钢铁',       'sh000823'),
    'BK0481': ('电力',       'sz399990'),
    'BK0482': ('银行',       'sz399986'),
    'BK0483': ('证券',       'sz399993'),
    'BK0484': ('保险',       'sz399994'),
    'BK0485': ('房地产',     'sz399420'),
    'BK0486': ('汽车',       'sh000827'),
    'BK0487': ('医药',       'sz399808'),
    'BK0488': ('白酒',       'sz399997'),
    'BK0489': ('半导体',     'sz399809'),
    'BK0490': ('新能源',     'sz399809'),
}

# 行业名称 → 标准指数代码
_SECTOR_NAME_TO_INDEX = {
    '有色金属': 'sh000819', '科创芯片': 'sh000685',
    '钢铁': 'sh000823', '机械设备': 'sh000827', '轻工制造': 'sh000847',
    '煤炭': 'sz399990', '银行': 'sz399986', '证券': 'sz399993',
    '保险': 'sz399994', '白酒': 'sz399997', '医疗': 'sz399989',
    '医药': 'sz399808', '电子': 'sz399809', '半导体': 'sz399809',
    '芯片': 'sz399809', '军工': 'sz399967', '计算机': 'sz399998',
    '家电': 'sz399996', '基建': 'sz399995', '食品饮料': 'sz399807',
    '传媒': 'sz399810', '物流': 'sz399813', '农业': 'sz399814',
    '房地产': 'sz399420', '金融': 'sz399419', '信息技术': 'sz399418',
    '消费': 'sz399416', '制造业': 'sz399415',
    '上证指数': 'sh000001', '深证成指': 'sz399001', '创业板指': 'sz399006',
    '科创50': 'sh000688', '沪深300': 'sh000300',
    '上证50': 'sh000016', '中证500': 'sh000905', '中证1000': 'sh000852',
}


def _resolve_board_name(sector_type, sector_code):
    """从板块列表中查找板块名称（优先查 board_list，失败则用硬编码兜底）

    Args:
        sector_type: 'industry' | 'concept'
        sector_code: 板块代码

    Returns:
        str | None: 板块名称，未找到返回 None
    """
    import pandas as pd

    # 1. 尝试从 board_list 查找
    board_df = _fetch_board_list_on_demand(sector_type)
    if board_df is not None:
        try:
            code_col = '板块代码' if '板块代码' in board_df.columns else board_df.columns[0]
            name_col = '板块名称' if '板块名称' in board_df.columns else board_df.columns[1]
            matched = board_df[board_df[code_col].astype(str).str.strip() == sector_code]
            if len(matched) > 0:
                return str(matched.iloc[0][name_col]).strip()
        except Exception:
            pass

    # 2. 硬编码映射兜底（API 不可用时）
    if sector_code in _FALLBACK_BOARD_INFO:
        return _FALLBACK_BOARD_INFO[sector_code][0]

    # 3. 如果是标准指数代码，尝试从映射表反查名称
    for name, idx_code in _SECTOR_NAME_TO_INDEX.items():
        if idx_code == sector_code:
            return name

    return None


def run_sector_task(task_id, task_type, params):
    """后台执行板块任务

    Args:
        task_id: 任务ID
        task_type: 'collect' | 'analyze_ranking' | 'analyze_single' | 'analyze_broad'
        params: 任务参数
    """
    try:
        messages = []
        sector_task_status[task_id] = {
            'status': 'running', 'progress': 0, 'messages': messages.copy()
        }

        # ---- 数据采集任务 ----
        if task_type == 'collect':
            collect_type = params.get('collect_type', 'all')
            messages.append(f'[1/2] 开始采集板块数据 (类型: {collect_type})...')
            sector_task_status[task_id] = {
                'status': 'running', 'progress': 10,
                'messages': messages.copy()
            }

            cmd = f'python sector_data_collector.py --type {collect_type}'
            if collect_type == 'industry':
                cmd += ' --top 30'

            progress = 10

            def _on_collect_line(line):
                nonlocal progress
                if line.strip():
                    msg = line.strip()
                    messages.append(msg)
                    if progress < 90:
                        progress = min(90, progress + 3)
                    sector_task_status[task_id] = {
                        'status': 'running', 'progress': progress,
                        'messages': messages.copy()
                    }

            rc = _run_sector_cmd_with_timeout(cmd, on_line=_on_collect_line, timeout_seconds=600, messages=messages)
            if rc == 0:
                messages.append('[2/2] 数据采集完成')
                sector_task_status[task_id] = {
                    'status': 'completed', 'progress': 100,
                    'messages': messages.copy(),
                    'timestamp': datetime.now().strftime('%Y%m%d_%H%M%S'),
                }
            else:
                sector_task_status[task_id] = {
                    'status': 'failed', 'progress': 100,
                    'messages': messages + [f'采集失败，返回码: {rc}'],
                }
            return

        # ---- 分析任务 ----
        analysis_type_map = {
            'analyze_single': 'single',
            'analyze_broad': 'broad',
        }
        analysis_mode = analysis_type_map.get(task_type, 'single')

        sector_code = params.get('sector_code', '')
        sector_type = params.get('sector_type', 'industry')

        # 分析前始终重新采集最新数据，确保数据时效性
        data_dir = os.path.join(SECTOR_DATA_DIR, sector_type, sector_code)
        daily_file = os.path.join(data_dir, f'{sector_code}_daily.csv')

        messages.append(f'[数据准备] 正在获取板块 {sector_code} 最新数据...')
        sector_task_status[task_id] = {
            'status': 'running', 'progress': 5,
            'messages': messages.copy()
        }

        collect_cmd = f'python sector_data_collector.py --type {sector_type} --code {sector_code}'
        board_name = _resolve_board_name(sector_type, sector_code) or ''
        if board_name:
            collect_cmd += f' --name "{board_name}"'

        collect_progress = 5

        def _on_single_collect_line(line):
            nonlocal collect_progress
            if line.strip():
                msg = line.strip()
                messages.append(msg)
                if collect_progress < 40:
                    collect_progress = min(40, collect_progress + 3)
                sector_task_status[task_id] = {
                    'status': 'running', 'progress': collect_progress,
                    'messages': messages.copy()
                }

        collect_rc = _run_sector_cmd_with_timeout(collect_cmd, on_line=_on_single_collect_line, timeout_seconds=600, messages=messages)
        if collect_rc != 0:
            sector_task_status[task_id] = {
                'status': 'failed', 'progress': 100,
                'messages': messages + [f'数据采集失败，返回码: {collect_rc}'],
            }
            return

        if not os.path.exists(daily_file):
            sector_task_status[task_id] = {
                'status': 'failed', 'progress': 100,
                'messages': messages + [f'数据采集后仍未找到数据文件: {daily_file}，请确认板块代码是否正确'],
            }
            return
        messages.append('[数据准备] 最新数据获取成功，开始分析...')

        # ---- 单板块分析：也需刷新大盘指数数据，确保大盘对比时效性 ----
        if task_type == 'analyze_single':
            # 大盘对比使用 sh000001（上证指数），先刷新到最新
            messages.append('[数据准备] 正在刷新大盘指数(sh000001)数据以确保对比时效性...')
            sector_task_status[task_id] = {
                'status': 'running', 'progress': 40,
                'messages': messages.copy()
            }

            broad_collect_cmd = 'python sector_data_collector.py --type broad_index --code sh000001 --name "上证指数"'

            def _on_broad_single_line(line):
                if line.strip():
                    messages.append(line.strip())
                    sector_task_status[task_id] = {
                        'status': 'running', 'progress': 40,
                        'messages': messages.copy()
                    }

            broad_rc = _run_sector_cmd_with_timeout(broad_collect_cmd, on_line=_on_broad_single_line, timeout_seconds=600, messages=messages)
            if broad_rc != 0:
                # 非致命：大盘刷新失败不影响板块分析本身
                messages.append('[数据准备] ⚠ 大盘指数数据刷新失败，对比部分将使用历史数据')

        # ---- 大盘全景分析：先采集所有大盘指数最新数据 ----
        if task_type == 'analyze_broad':
            messages.append('[数据准备] 正在获取所有大盘指数最新数据...')
            sector_task_status[task_id] = {
                'status': 'running', 'progress': 42,
                'messages': messages.copy()
            }

            broad_collect_cmd = 'python sector_data_collector.py --type broad_index'

            def _on_broad_all_line(line):
                if line.strip():
                    messages.append(line.strip())
                    sector_task_status[task_id] = {
                        'status': 'running', 'progress': 42,
                        'messages': messages.copy()
                    }

            broad_rc = _run_sector_cmd_with_timeout(broad_collect_cmd, on_line=_on_broad_all_line, timeout_seconds=600, messages=messages)
            if broad_rc != 0:
                sector_task_status[task_id] = {
                    'status': 'failed', 'progress': 100,
                    'messages': messages + [f'大盘指数数据采集失败，返回码: {broad_rc}'],
                }
                return
            messages.append('[数据准备] 大盘指数数据获取成功，开始分析...')

        messages.append(f'[分析] 开始板块 AI 分析 (代码: {sector_code})...')
        sector_task_status[task_id] = {
            'status': 'running', 'progress': 45,
            'messages': messages.copy()
        }

        cmd_parts = [f'python analyze_sector.py --mode {analysis_mode}']
        if sector_code:
            cmd_parts.append(f' --sector {sector_code}')
        cmd_parts.append(f' --type {sector_type}')
        cmd = ' '.join(cmd_parts)

        report_path = None
        progress = 45

        def _on_analyze_line(line):
            nonlocal report_path, progress
            if line.strip():
                msg = line.strip()
                messages.append(msg)
                # 检测报告保存路径
                if '报告已保存' in msg:
                    report_path = msg.split(':')[-1].strip()
                if progress < 90:
                    progress = min(90, progress + 3)
                sector_task_status[task_id] = {
                    'status': 'running', 'progress': progress,
                    'messages': messages.copy()
                }

        analyze_timeout = 1800 if analysis_mode == 'broad' else 600
        analyze_rc = _run_sector_cmd_with_timeout(cmd, on_line=_on_analyze_line, timeout_seconds=analyze_timeout, messages=messages)

        if analyze_rc == 0:
            # 查找最新的报告文件
            if not report_path:
                # 从输出中查找或搜索 reports 目录（递归）
                os.makedirs(SECTOR_REPORT_DIR, exist_ok=True)
                all_md = []
                for root, dirs, files in os.walk(SECTOR_REPORT_DIR):
                    for f in files:
                        if f.endswith('.md'):
                            all_md.append(os.path.join(root, f))
                if all_md:
                    report_path = max(all_md, key=os.path.getmtime)

            sector_task_status[task_id] = {
                'status': 'completed', 'progress': 100,
                'messages': messages.copy(),
                'report_path': report_path,
                'timestamp': datetime.now().strftime('%Y%m%d_%H%M%S'),
            }
        else:
            sector_task_status[task_id] = {
                'status': 'failed', 'progress': 100,
                'messages': messages + [f'分析失败，返回码: {analyze_rc}'],
            }

    except Exception as e:
        sector_task_status[task_id] = {
            'status': 'failed', 'progress': 100,
            'messages': [f'任务执行异常：{str(e)}'],
        }
    finally:
        release_active_task(task_id)


def sector_worker():
    """板块分析后台工作线程"""
    while True:
        task = sector_task_queue.get()
        if task is None:
            break
        task_id, task_type, params = task
        run_sector_task(task_id, task_type, params)
        sector_task_queue.task_done()


# 启动工作线程
sector_worker_thread = threading.Thread(target=sector_worker, daemon=True)
sector_worker_thread.start()


# ==================== API 路由 ====================

@sector_bp.route('/sector_collect', methods=['POST'])
def sector_collect():
    """触发板块数据采集

    POST JSON:
        collect_type: 'broad_index' | 'industry' | 'all'
    """
    data = request.get_json() or {}
    collect_type = data.get('collect_type', 'all')

    task_id = f"sector_collect_{int(time.time())}"
    sector_task_status[task_id] = {
        'status': 'pending', 'progress': 0,
        'messages': [f'数据采集任务已加入队列 (类型: {collect_type})'],
    }
    acquired, active = try_acquire_active_task(
        task_id,
        task_key='sector-collect',
        page_key='sector',
        task_name='板块数据更新',
        task_detail=f'类型: {collect_type}',
        status_getter=lambda tid=task_id: sector_task_status.get(tid),
    )
    if not acquired:
        sector_task_status.pop(task_id, None)
        return jsonify(build_task_conflict_response(active))

    try:
        sector_task_queue.put((task_id, 'collect', {'collect_type': collect_type}))
    except Exception:
        sector_task_status.pop(task_id, None)
        release_active_task(task_id)
        raise

    return jsonify({
        'success': True,
        'task_id': task_id,
        'message': f'数据采集任务已启动 ({collect_type})',
    })


@sector_bp.route('/sector_analyze', methods=['POST'])
def sector_analyze():
    """触发板块分析（默认单板块深度分析，调用本地 AI）

    POST JSON:
        sector_code: str (板块代码，如 BK0477 / sh000001 / HSI)
        sector_type: 'broad_index' | 'industry' | 'hk_index'
    """
    data = request.get_json() or {}
    sector_code = data.get('sector_code', '')
    sector_type = data.get('sector_type', 'industry')

    # 验证
    if not sector_code:
        return jsonify({'success': False, 'message': '请提供板块代码 sector_code'})

    task_id = f"sector_analysis_{int(time.time())}"
    sector_task_status[task_id] = {
        'status': 'pending', 'progress': 0,
        'messages': [f'板块分析任务已加入队列 (代码: {sector_code})'],
    }
    acquired, active = try_acquire_active_task(
        task_id,
        task_key='sector-analyze',
        page_key='sector',
        task_name='板块 AI 分析',
        task_detail=sector_code,
        status_getter=lambda tid=task_id: sector_task_status.get(tid),
    )
    if not acquired:
        sector_task_status.pop(task_id, None)
        return jsonify(build_task_conflict_response(active))

    try:
        sector_task_queue.put((task_id, 'analyze_single', {
            'sector_code': sector_code,
            'sector_type': sector_type,
        }))
    except Exception:
        sector_task_status.pop(task_id, None)
        release_active_task(task_id)
        raise

    return jsonify({
        'success': True,
        'task_id': task_id,
        'message': f'板块分析任务已启动 ({sector_code})',
    })


@sector_bp.route('/sector_task_status/<task_id>')
def sector_task_status_route(task_id):
    """获取任务状态（用于轮询）

    Returns JSON:
        status: 'pending' | 'running' | 'completed' | 'failed' | 'not_found'
        progress: 0-100
        messages: [str, ...]
        report_path: str (完成时)
    """
    status = sector_task_status.get(task_id, {
        'status': 'not_found',
        'progress': 0,
        'messages': ['任务不存在或已过期'],
    })
    return jsonify(status)


@sector_bp.route('/sector_list', methods=['GET'])
def list_sectors():
    """获取可分析的板块列表

    Query params:
        type: 'broad_index' | 'industry' | 'concept' | 'all' (默认: all)
    """
    sector_type = request.args.get('type', 'all')

    sectors = []
    type_dirs = []
    if sector_type in ('broad_index', 'all'):
        type_dirs.append(('broad_index', '大盘指数'))
    if sector_type in ('hk_index', 'all'):
        type_dirs.append(('hk_index', '港股指数'))
    if sector_type in ('industry', 'all'):
        type_dirs.append(('industry', '行业板块'))
    if sector_type in ('concept', 'all'):
        type_dirs.append(('concept', '概念板块'))

    for stype, stype_cn in type_dirs:
        type_dir = os.path.join(SECTOR_DATA_DIR, stype)
        if not os.path.exists(type_dir):
            continue

        # 收集已有日线数据的板块
        codes_with_data = set()
        for code in sorted(os.listdir(type_dir)):
            code_path = os.path.join(type_dir, code)
            if not os.path.isdir(code_path):
                continue
            meta_file = os.path.join(code_path, f'{code}_meta.json')
            daily_file = os.path.join(code_path, f'{code}_daily.csv')
            if not os.path.exists(daily_file):
                continue
            codes_with_data.add(code)
            meta = {}
            if os.path.exists(meta_file):
                try:
                    with open(meta_file, 'r', encoding='utf-8') as f:
                        meta = json.load(f)
                except Exception:
                    pass
            sectors.append({
                'code': code,
                'name': meta.get('name', code),
                'short_name': meta.get('short_name', ''),
                'type': stype,
                'type_cn': stype_cn,
                'last_updated': meta.get('last_updated', ''),
                'data_rows': meta.get('data_rows', 0),
                'data_end': meta.get('data_end', ''),
                'has_data': True,
            })

        # 对于 industry/concept 类型，按需拉取板块列表（首次自动从 akshare 获取）
        if stype in ('industry', 'concept'):
            board_df = _fetch_board_list_on_demand(stype)
            if board_df is not None:
                try:
                    import pandas as pd
                    code_col = '板块代码' if '板块代码' in board_df.columns else board_df.columns[0]
                    name_col = '板块名称' if '板块名称' in board_df.columns else board_df.columns[1]
                    for _, row in board_df.iterrows():
                        code = str(row[code_col]).strip()
                        if code in codes_with_data:
                            continue  # 已有日线数据的跳过
                        name = str(row[name_col]).strip() if pd.notna(row[name_col]) else code
                        sectors.append({
                            'code': code,
                            'name': name,
                            'short_name': name,
                            'type': stype,
                            'type_cn': stype_cn,
                            'last_updated': '',
                            'data_rows': 0,
                            'data_end': '',
                            'has_data': False,
                        })
                except Exception:
                    pass  # 读取板块列表失败时静默跳过

    # 按名称排序
    sectors.sort(key=lambda x: x['name'])
    return jsonify({'success': True, 'sectors': sectors})


@sector_bp.route('/sector_report/<task_id>')
def get_sector_report(task_id):
    """获取已完成任务的报告内容

    Args:
        task_id: 任务ID
    """
    task_info = sector_task_status.get(task_id, {})
    if task_info.get('status') != 'completed':
        return jsonify({
            'success': False,
            'message': '任务尚未完成或不存在',
        })

    report_path = task_info.get('report_path', '')
    if report_path and os.path.exists(report_path):
        with open(report_path, 'r', encoding='utf-8') as f:
            content = f.read()
        return jsonify({
            'success': True,
            'content': content,
            'filename': os.path.basename(report_path),
        })

    # 备用：从 reports 目录递归查找最新报告
    if os.path.exists(SECTOR_REPORT_DIR):
        all_md = []
        for root, dirs, files in os.walk(SECTOR_REPORT_DIR):
            for f in files:
                if f.endswith('.md'):
                    all_md.append(os.path.join(root, f))
        if all_md:
            latest = max(all_md, key=os.path.getmtime)
            with open(latest, 'r', encoding='utf-8') as f:
                content = f.read()
            return jsonify({
                'success': True,
                'content': content,
                'filename': os.path.basename(latest),
            })

    return jsonify({
        'success': False,
        'message': '未找到报告文件',
    })


@sector_bp.route('/sector_reports', methods=['GET'])
def list_sector_reports():
    """列出所有历史板块分析报告（递归扫描，按类别→板块→报告组织）"""
    os.makedirs(SECTOR_REPORT_DIR, exist_ok=True)
    reports = []
    for root, dirs, files in os.walk(SECTOR_REPORT_DIR):
        for f in files:
            if f.endswith('.md'):
                fpath = os.path.join(root, f)
                rel_path = os.path.relpath(fpath, SECTOR_REPORT_DIR)
                # 解析路径: e.g. "broad_index/sh000001/sector_single_xxx.md"
                parts = rel_path.replace('\\', '/').split('/')
                category = parts[0] if len(parts) > 1 else ''
                sector = parts[1] if len(parts) > 2 else ''
                reports.append({
                    'name': rel_path,
                    'category': category,
                    'sector': sector,
                    'filename': os.path.basename(f),
                    'size': os.path.getsize(fpath),
                    'mtime': datetime.fromtimestamp(
                        os.path.getmtime(fpath)
                    ).strftime('%Y-%m-%d %H:%M'),
                })
    # 按时间降序
    reports.sort(key=lambda x: x['mtime'], reverse=True)
    return jsonify({'success': True, 'reports': reports})


@sector_bp.route('/sector_report_content/<path:report_name>')
def get_sector_report_content(report_name):
    """按相对路径获取报告内容（路径格式: category/sector/filename.md）"""
    # 安全检查：防止路径遍历，只允许在 SECTOR_REPORT_DIR 内
    report_path = os.path.normpath(os.path.join(SECTOR_REPORT_DIR, report_name))
    # 确保解析后的路径仍在 SECTOR_REPORT_DIR 下
    if not report_path.startswith(os.path.normpath(SECTOR_REPORT_DIR)):
        return jsonify({
            'success': False,
            'message': '非法路径',
        })

    if not os.path.exists(report_path):
        return jsonify({
            'success': False,
            'message': '报告文件不存在',
        })

    with open(report_path, 'r', encoding='utf-8') as f:
        content = f.read()

    return jsonify({
        'success': True,
        'content': content,
        'filename': os.path.basename(report_name),
    })
