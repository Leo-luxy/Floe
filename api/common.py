# api/common.py
# API 模块共享代码：交易所映射、任务队列管理
import os
import re
import sys
import json
import signal
import subprocess
import time
import threading
import queue
from datetime import datetime

# 添加项目根目录
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(project_root)

try:
    import app_paths as _ap
    TASK_STATUS_FILE = _ap.get_task_cache_file()
except Exception:
    _ap = None
    TASK_STATUS_FILE = os.path.join(project_root, '.task_status_cache.json')

def _load_task_status():
    """从文件加载已保存的任务状态"""
    if os.path.exists(TASK_STATUS_FILE):
        try:
            with open(TASK_STATUS_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"  加载任务状态缓存失败: {e}")
    return {}

def _save_task_status():
    """将 task_status 持久化到文件"""
    try:
        # 只保存非 running 状态的任务（running 的任务重启后无法恢复）
        saved = {k: v for k, v in task_status.items()
                 if v.get('status') in ('completed', 'failed', 'not_found')}
        with open(TASK_STATUS_FILE, 'w', encoding='utf-8') as f:
            json.dump(saved, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"  保存任务状态缓存失败: {e}")

# ============================================================
# 股票代码 → 交易所后缀
# ============================================================
SSE_PREFIXES = ['600', '601', '603', '605', '688', '689']  # 上海证券交易所（含 605 主板、689 科创板CDR）
SZSE_PREFIXES = ['000', '001', '002', '003', '300', '301', '302']  # 深圳证券交易所

def get_exchange_suffix(stock_code: str) -> str:
    """根据6位数字股票代码返回交易所后缀"""
    code = str(stock_code or '').strip()
    if code.startswith(('4', '8', '92')):
        return '.BJ'
    if code.startswith(('60', '68', '90')):
        return '.SH'
    prefix = code[:3]
    if prefix in SSE_PREFIXES:
        return '.SH'
    elif prefix in SZSE_PREFIXES:
        return '.SZ'
    else:
        return '.SZ'  # 默认深圳


def normalize_stock_code(stock_code: str) -> str:
    """将 6 位股票代码或已带交易所后缀的代码规范化为 `XXXXXX.SH/SZ/BJ`。"""
    raw = str(stock_code or '').strip().upper()
    if raw.endswith(('.SH', '.SZ', '.BJ')):
        return raw
    return raw + get_exchange_suffix(raw)


# 个股报告类型映射表：(文件前缀关键字, report_type, 中文显示名称, 是否总报告, 组内排序优先级)
_STOCK_REPORT_TYPE_SPECS = (
    ('comprehensive_analysis', 'comprehensive_analysis', '股票综合分析总报告（含各子报告）', True, 0),
    ('final_decision', 'final_decision', '五维两层综合决策报告', True, 1),
    ('technical_trend_llm_analysis_short', 'technical_trend_llm_analysis_short', '技术趋势 AI 分析（短线）', False, 10),
    ('technical_trend_llm_analysis_medium', 'technical_trend_llm_analysis_medium', '技术趋势 AI 分析（中线）', False, 11),
    ('technical_trend_llm_analysis_long', 'technical_trend_llm_analysis_long', '技术趋势 AI 分析（长线）', False, 12),
    ('technical_trend_llm_analysis_mean_reversion', 'technical_trend_llm_analysis_mean_reversion', '技术趋势 AI 分析（均值回归）', False, 13),
    ('technical_trend_llm_analysis', 'technical_trend_llm_analysis', '技术趋势 AI 分析', False, 14),
    ('technical_trend', 'technical_trend', '技术趋势分析', False, 15),
    ('financial_statements_analysis', 'financial_statements_analysis', '财务报表分析', False, 20),
    ('financial_analysis', 'financial_analysis', '财务报表分析', False, 20),
    ('eastmoney_financial_analysis', 'eastmoney_financial_analysis', '东方财富财务分析', False, 21),
    ('em_financial_analysis', 'em_financial_analysis', '东方财富财务分析', False, 21),
    ('valuation_analysis', 'valuation_analysis', '估值分析', False, 22),
    ('fund_flow_analysis', 'fund_flow_analysis', '资金流向分析', False, 23),
    ('margin_data_analysis', 'margin_data_analysis', '融资融券分析', False, 24),
    ('performance_analysis', 'performance_analysis', '业绩预告与分红分析', False, 25),
    ('shareholder_structure_analysis', 'shareholder_structure_analysis', '股东结构分析', False, 26),
    ('research_reports_analysis', 'research_reports_analysis', '机构研报分析', False, 27),
    ('peer_comparison', 'peer_comparison', '同行对比分析', False, 28),
    ('short_strategy_analysis', 'short_strategy_analysis', '短线策略分析', False, 30),
    ('medium_strategy_analysis', 'medium_strategy_analysis', '中线策略分析', False, 31),
    ('long_strategy_analysis', 'long_strategy_analysis', '长线策略分析', False, 32),
    ('strategy_analysis', 'strategy_analysis', '多策略分析', False, 33),
)

_REPORT_DATE_RE = re.compile(r'_(\d{8})(?:_(\d{6}))?\.md$', re.IGNORECASE)


def parse_stock_report_file(full_stock_code: str, filename: str, file_path: str):
    """解析单个个股 Markdown 报告文件的日期、类型、总/子报告属性与展示标签。"""
    if not filename.endswith('.md'):
        return None
    if not os.path.isfile(file_path):
        return None

    lower_name = filename.lower()
    # prompt_info 为早期调试提示词转储，不属于正式分析报告
    if '_prompt_info_' in lower_name or lower_name.endswith('_prompt.md'):
        return None

    mtime = os.path.getmtime(file_path)
    mtime_dt = datetime.fromtimestamp(mtime)

    match = _REPORT_DATE_RE.search(filename)
    if match:
        date_key = match.group(1)
        time_raw = match.group(2)
        try:
            date_str = datetime.strptime(date_key, '%Y%m%d').strftime('%Y-%m-%d')
        except ValueError:
            date_key = mtime_dt.strftime('%Y%m%d')
            date_str = mtime_dt.strftime('%Y-%m-%d')
        if time_raw:
            time_str = f'{time_raw[0:2]}:{time_raw[2:4]}:{time_raw[4:6]}'
        else:
            time_str = mtime_dt.strftime('%H:%M')
    else:
        date_key = mtime_dt.strftime('%Y%m%d')
        date_str = mtime_dt.strftime('%Y-%m-%d')
        time_str = mtime_dt.strftime('%H:%M')

    # 剥离股票代码前缀和末尾日期后缀，再匹配报告类型
    core = filename
    prefix_token = f'{full_stock_code}_'
    if core.startswith(prefix_token):
        core = core[len(prefix_token):]
    core_no_date = re.sub(r'_\d{8}(?:_\d{6})?\.md$', '', core, flags=re.IGNORECASE).lower()

    report_type = 'other'
    label = filename
    is_summary = False
    priority = 99
    for keyword, rtype, rlabel, rsummary, rprio in _STOCK_REPORT_TYPE_SPECS:
        if core_no_date == keyword or keyword in core_no_date:
            report_type = rtype
            label = rlabel
            is_summary = rsummary
            priority = rprio
            break

    return {
        'name': filename,
        'path': f'{full_stock_code}/{filename}',
        'size': os.path.getsize(file_path),
        'mtime': mtime,
        'date': date_str,
        'date_key': date_key,
        'time_str': time_str,
        'report_type': report_type,
        'label': label,
        'is_summary': is_summary,
        'priority': priority,
    }


def collect_stock_reports(data_dir: str, full_stock_code: str, summary_only: bool = False):
    """收集并按生成日期倒序组织个股报告，返回 (flat_reports, date_groups, sub_report_count)。"""
    all_items = []
    for filename in os.listdir(data_dir):
        file_path = os.path.join(data_dir, filename)
        parsed = parse_stock_report_file(full_stock_code, filename, file_path)
        if parsed is not None:
            all_items.append(parsed)

    sub_report_count = sum(1 for item in all_items if not item['is_summary'])
    filtered = [item for item in all_items if item['is_summary']] if summary_only else all_items

    filtered.sort(
        key=lambda r: (
            -int(r['date_key']),
            0 if r['is_summary'] else 1,
            r['priority'],
            -r['mtime'],
            r['name'],
        )
    )

    groups = []
    group_map = {}
    for item in filtered:
        dkey = item['date_key']
        if dkey not in group_map:
            group_obj = {
                'date': item['date'],
                'date_key': dkey,
                'reports': [],
            }
            group_map[dkey] = group_obj
            groups.append(group_obj)
        group_map[dkey]['reports'].append(item)

    return filtered, groups, sub_report_count


def cleanup_old_full_analysis_subreports(
    data_dir: str,
    full_stock_code: str,
    run_started_at: float = None,
    cross_midnight_window_seconds: int = 4 * 3600,
) -> list:
    """当存在最新完整分析总报告时，删除更早日期的旧子报告，仅保留旧日期的总报告。

    保护规则：
    1. 没有任何总报告（comprehensive_analysis / final_decision）时，不删除任何文件。
    2. 总报告本身永不删除。
    3. 最新总报告当日及之后生成的报告（含新快速研判）永不删除。
    4. 跨午夜单次完整分析（如 23:5x 生成子报告、00:0x 生成总报告）受时间窗或任务起始时间保护，不误删。
    """
    if not os.path.isdir(data_dir):
        return []

    all_items = []
    for filename in os.listdir(data_dir):
        file_path = os.path.join(data_dir, filename)
        parsed = parse_stock_report_file(full_stock_code, filename, file_path)
        if parsed is not None:
            all_items.append(parsed)

    summaries = [item for item in all_items if item['is_summary']]
    if not summaries:
        return []

    latest_summary = max(summaries, key=lambda r: (r['date_key'], r['mtime']))
    latest_date_key = latest_summary['date_key']
    latest_mtime = float(latest_summary['mtime'])

    if run_started_at is not None:
        cutoff_mtime = min(float(run_started_at) - 60.0, latest_mtime - 60.0)
    else:
        cutoff_mtime = latest_mtime - float(cross_midnight_window_seconds)

    removed = []
    for item in all_items:
        if item['is_summary']:
            continue
        if item['date_key'] >= latest_date_key:
            continue
        if float(item['mtime']) >= cutoff_mtime:
            continue
        target_path = os.path.join(data_dir, item['name'])
        try:
            os.remove(target_path)
            removed.append(item['name'])
        except OSError:
            pass

    removed.sort()
    return removed

# ============================================================
# 统一任务队列和状态管理
# ============================================================
task_queue = queue.Queue()
task_status = _load_task_status()

_active_task_lock = threading.RLock()
_active_task_slot = None


def _extract_latest_message(messages) -> str:
    """从任务日志列表中提取最后一条非空文本，供冲突弹窗摘要展示。"""
    if not isinstance(messages, (list, tuple)):
        return ''
    for item in reversed(messages):
        text = str(item or '').strip()
        if text:
            return text
    return ''


def get_active_task_info():
    """获取当前正在运行的全局活跃任务信息；若底层任务已终态则自动自愈释放槽位。"""
    global _active_task_slot
    with _active_task_lock:
        slot = _active_task_slot
        if not slot:
            return None
        getter = slot.get('status_getter')
        raw = None
        if callable(getter):
            try:
                raw = getter()
            except Exception:
                raw = None
        if not isinstance(raw, dict) or raw.get('status') not in ('pending', 'running'):
            _active_task_slot = None
            return None

        try:
            progress = max(0, min(100, int(float(raw.get('progress') or 0))))
        except (TypeError, ValueError):
            progress = 0

        return {
            'task_id': slot['task_id'],
            'task_key': slot['task_key'],
            'page_key': slot['page_key'],
            'task_name': slot['task_name'],
            'task_detail': slot.get('task_detail', ''),
            'status': raw.get('status', 'running'),
            'progress': progress,
            'progress_label': str(raw.get('progress_label') or ''),
            'latest_message': _extract_latest_message(raw.get('messages')),
            'started_at': slot.get('started_at', ''),
            'extra': dict(slot.get('extra') or {}),
        }


def try_acquire_active_task(
    task_id: str,
    task_key: str,
    page_key: str,
    task_name: str,
    task_detail: str = '',
    status_getter=None,
    extra=None,
):
    """尝试占用全局单任务执行槽；若已有任务运行中则立即返回 (False, active_info)。"""
    global _active_task_slot
    with _active_task_lock:
        current = get_active_task_info()
        if current is not None:
            return False, current
        _active_task_slot = {
            'task_id': task_id,
            'task_key': task_key,
            'page_key': page_key,
            'task_name': task_name,
            'task_detail': task_detail or '',
            'status_getter': status_getter,
            'started_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'extra': dict(extra or {}),
        }
        return True, get_active_task_info()


def release_active_task(task_id: str = None):
    """释放全局单任务执行槽；传入 task_id 时仅在匹配时释放，防止误删新任务。"""
    global _active_task_slot
    with _active_task_lock:
        if _active_task_slot is None:
            return
        if task_id is None or _active_task_slot.get('task_id') == task_id:
            _active_task_slot = None


def build_task_conflict_response(active_info: dict) -> dict:
    """构造统一的任务互斥冲突响应体，包含当前运行任务与实时进度。"""
    info = active_info or {}
    name = str(info.get('task_name') or '后台任务')
    detail = str(info.get('task_detail') or '').strip()
    desc = f'{name}（{detail}）' if detail else name
    prog = int(info.get('progress') or 0)
    return {
        'success': False,
        'task_conflict': True,
        'active_task': info,
        'message': f'当前已有任务正在运行：{desc}（进度 {prog}%），请等待完成后再试',
    }

def _terminate_process_group(process):
    """终止子进程及其派生的整棵进程树（进程组），用于超时清理。"""
    try:
        if os.name == 'posix':
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        else:
            # Windows 下 shell=True 时 process 只是 cmd.exe，必须连同子进程树一起结束，
            # 否则后台 python 采集进程会继续运行、继续写文件
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    except ProcessLookupError:
        pass
    except Exception:
        try:
            process.kill()
        except Exception:
            pass
    try:
        process.wait(timeout=5)
    except Exception:
        pass


def _close_process_output(process):
    """关闭子进程输出管道，避免文件描述符泄漏。"""
    try:
        if process.stdout:
            process.stdout.close()
    except Exception:
        pass


STATUS_PREFIX = 'GP_DATA_STATUS='


def parse_data_status(line):
    text = line.strip()
    if not text.startswith(STATUS_PREFIX):
        return None
    try:
        status = json.loads(text[len(STATUS_PREFIX):])
        if not isinstance(status, dict) or not isinstance(status.get('warnings', []), list) or not isinstance(status.get('critical_failures', []), list):
            raise ValueError('invalid status schema')
        return status
    except (ValueError, TypeError):
        return {'critical_failures': ['无效的数据状态协议'], 'warnings': []}


def execute_step(step_name: str, command: str, cwd: str, messages: list, timeout_seconds: int = 300) -> tuple:
    """
    执行单个 shell 步骤，实时捕获输出。
    返回 (success: bool, detail: str)

    输出由后台线程读入队列，主线程只做带超时的等待，避免子进程长时间
    不输出时 readline 阻塞、令超时判断失效。超时会杀掉整个进程组
    （shell 及其派生的所有子进程），返回 False、detail='timeout'。

    Args:
        step_name: 步骤名称
        command: 要执行的命令
        cwd: 工作目录
        messages: 消息列表（用于记录输出）
        timeout_seconds: 超时时间（秒），默认5分钟
    """
    if not command:
        messages.append(f'  跳过: {step_name}')
        return True, 'skipped'

    # 步骤命令里写的是裸 python；统一转换为当前解释器或冻结态子命令
    if command.startswith('python '):
        if _ap is not None:
            command = _ap.rewrite_shell_python_cmd(command)
        else:
            prefix = f'"{sys.executable}" --run-script ' if getattr(sys, 'frozen', False) else f'"{sys.executable}" '
            command = prefix + command[len('python '):]

    try:
        env = _ap.subprocess_env() if _ap is not None else os.environ.copy()
        env.setdefault('PYTHONUNBUFFERED', '1')
        run_cwd = (_ap.get_user_data_dir() if (_ap is not None and _ap.is_packaged_mode()) else cwd)
        popen_extra = {}
        if os.name == 'nt':
            popen_extra['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        else:
            popen_extra['start_new_session'] = True

        process = subprocess.Popen(
            command,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=False,
            bufsize=0,
            cwd=run_cwd,
            env=env,
            **popen_extra,
        )

        output_queue = queue.Queue()
        reader_done = threading.Event()

        def _decode_raw(raw):
            if isinstance(raw, str):
                return raw
            if _ap is not None and hasattr(_ap, 'decode_subprocess_bytes'):
                return _ap.decode_subprocess_bytes(raw)
            try:
                return bytes(raw).decode('utf-8')
            except UnicodeDecodeError:
                return bytes(raw).decode('gb18030', errors='replace')

        def _reader():
            """后台逐行读取子进程输出，主线程不再直接阻塞在管道上。"""
            try:
                for line in process.stdout:
                    output_queue.put(_decode_raw(line))
            except Exception:
                pass
            finally:
                reader_done.set()

        reader_thread = threading.Thread(target=_reader, name='step-output-reader', daemon=True)
        reader_thread.start()

        data_warnings, data_failures = [], []
        deadline = time.monotonic() + float(timeout_seconds)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_process_group(process)
                _close_process_output(process)
                messages.append(f'  ⚠️ 步骤超时({timeout_seconds}秒)，已终止进程组')
                return False, 'timeout'

            try:
                line = output_queue.get(timeout=min(0.1, remaining))
            except queue.Empty:
                if process.poll() is not None and reader_done.is_set():
                    break
                continue

            if line is None:
                break
            if line.strip():
                messages.append(f'  {line.strip()}')
                status = parse_data_status(line)
                if status is not None:
                    data_warnings.extend(str(w) for w in status.get('warnings', []))
                    data_failures.extend(str(w) for w in status.get('critical_failures', []))
                    if status.get('degraded') and not status.get('warnings'):
                        data_warnings.append('子进程报告数据降级')

        returncode = process.wait()
        _close_process_output(process)
        if data_failures:
            return False, '; '.join(data_failures)
        if returncode == 0:
            if data_warnings:
                return True, STATUS_PREFIX + json.dumps({'degraded': True, 'warnings': data_warnings}, ensure_ascii=False)
            return True, 'success'
        return False, f'returncode={returncode}'
    except Exception as e:
        return False, str(e)

OPTIONAL_STEP_MARKER = '[可选]'


def _normalize_step(step):
    """规范化步骤声明，返回 (名称, 命令, 是否关键步骤)。

    支持三种写法：
        (名称, 命令)                          —— 关键步骤
        (名称, 命令, {'critical': False})     —— 可选步骤
        名称以 [可选] 开头                     —— 可选步骤
    """
    if not isinstance(step, (tuple, list)) or len(step) < 2:
        raise ValueError(f'步骤声明格式错误: {step!r}')
    name, command = step[0], step[1]
    options = step[2] if len(step) > 2 and isinstance(step[2], dict) else {}
    optional = (not bool(options.get('critical', True))) or str(name).startswith(OPTIONAL_STEP_MARKER)
    if str(name).startswith(OPTIONAL_STEP_MARKER):
        name = name[len(OPTIONAL_STEP_MARKER):].strip()
    return name, command, not optional


def _step_timeout_seconds(step_name):
    """根据步骤类型设置不同的超时时间（秒）。"""
    if step_name.startswith('[采集]') and ('日更数据' in step_name or '全量证据复核' in step_name):
        # 统一核验步骤串行检查 6~13 项数据，内部每条采集命令另有 240 秒上限
        return 1200
    if step_name.startswith('[采集]'):
        return 300  # 数据采集：5分钟
    if step_name.startswith('[计算]'):
        return 180  # 本地计算：3分钟
    if step_name.startswith('[分析]'):
        return 600  # 普通分析：10分钟
    if step_name.startswith('[摘要]'):
        return 900  # LLM摘要：15分钟
    if step_name.startswith('[决策]'):
        return 1200  # LLM决策：20分钟
    if step_name.startswith('[综合]'):
        return 1800  # AI综合分析：30分钟
    return 300  # 默认5分钟


def _execute_steps(task_id, full_stock_code, steps, label):
    """执行步骤列表的通用逻辑。

    关键步骤失败：立即停止后续步骤，任务 status='failed'，消息写明失败步骤与原因。
    可选步骤失败：继续执行，任务最终 status='completed' 但带 degraded=True 和 warnings，
    前端据此显式展示「已完成但有降级项」，不会看起来完全成功。

    返回 True 表示全部关键步骤成功（可能出现降级），False 表示关键步骤失败。
    """
    messages = []
    try:
        from config import DATA_DIR as _cfg_data_dir
        base_data_dir = _cfg_data_dir
    except Exception:
        base_data_dir = (_ap.get_data_dir() if _ap is not None else os.path.join(project_root, 'data'))
    data_dir = os.path.join(base_data_dir, full_stock_code)
    os.makedirs(data_dir, exist_ok=True)

    task_status[task_id] = {
        'status': 'running', 'progress': 0, 'messages': [],
        'stock_code': full_stock_code
    }
    _save_task_status()
    messages.append(label)
    total_steps = len(steps)
    messages.append(f"共 {total_steps} 个步骤，按顺序执行")

    normalized_steps = [_normalize_step(step) for step in steps]
    warnings = []

    for i, (step_name, command, critical) in enumerate(normalized_steps):
        display_name = step_name if critical else f'{OPTIONAL_STEP_MARKER} {step_name}'
        messages.append(f'【{i+1}/{total_steps}】{display_name}')
        task_status[task_id] = {
            'status': 'running',
            'progress': int((i / total_steps) * 100),
            'messages': messages.copy(),
            'stock_code': full_stock_code
        }
        _save_task_status()

        success, result = execute_step(step_name, command, project_root, messages,
                                       _step_timeout_seconds(step_name))
        if success:
            status = parse_data_status(result)
            if status:
                warnings.extend(str(w) for w in status.get('warnings', []))
            messages.append(f'  ✅ {display_name} 完成')
        elif critical:
            messages.append(f'  ❌ {display_name} 失败：{result}')
            messages.append(f'关键步骤失败，已停止后续 {total_steps - i - 1} 个步骤')
            task_status[task_id] = {
                'status': 'failed',
                'progress': int(((i + 1) / total_steps) * 100),
                'messages': messages.copy(),
                'stock_code': full_stock_code,
                'failed_step': display_name,
                'reason': result
            }
            _save_task_status()
            return False
        else:
            messages.append(f'  ⚠️ {display_name} 失败：{result}（可选步骤，继续执行）')
            warnings.append(f'{display_name}: {result}')

        task_status[task_id] = {
            'status': 'running',
            'progress': int(((i + 1) / total_steps) * 100),
            'messages': messages.copy(),
            'stock_code': full_stock_code
        }
        _save_task_status()

    if warnings:
        messages.append('========== 分析完成（降级：以下可选步骤未成功，相关证据可能缺失） ==========')
        for warning in warnings:
            messages.append(f'  - {warning}')
        task_status[task_id] = {
            'status': 'completed', 'progress': 100,
            'messages': messages, 'stock_code': full_stock_code,
            'degraded': True, 'warnings': warnings
        }
    else:
        messages.append("========== 分析完成 ==========")
        task_status[task_id] = {
            'status': 'completed', 'progress': 100,
            'messages': messages, 'stock_code': full_stock_code
        }
    _save_task_status()
    return True


# ============================================================
# 完整分析管道（/api/analyze）
# 全量数据采集 → 五维度 JSON → 两层决策 LLM
# 五维度均参与：财务 + 情绪估值 + 技术趋势 + 股东结构 + 研报观点
# 第一层：冲突检测与综合研判 → 第二层：结合持仓生成交易计划
# ============================================================
def run_analysis_task(task_id: str, stock_code: str, task_type: str):
    """完整分析：全量数据 + 五维度 JSON + 两层决策（仅支持 init）"""
    full_stock_code = stock_code + get_exchange_suffix(stock_code)

    try:
        if task_type != 'init':
            task_status[task_id] = {
                'status': 'failed', 'progress': 100,
                'messages': ['完整分析仅支持 task_type=init。每日快速查看请用 /api/quick_analyze']
            }
            return

        label = "========== 完整分析 · 五维度两层决策 =========="
        # 补充性质的数据源用第三项 {'critical': False} 标注：失败不阻断主流程，
        # 但任务最终会带 degraded=True + warnings，前端显式展示降级。
        steps = [
            # --- 数据采集 ---
            ('[采集] 低频数据', f'python stock_company_info_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 北向资金', f'python north_holdings.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 财务指标', f'python financial_indicators_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 东方财富财务', f'python em_financial_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 计算财务指标', f'python calculate_financial_indicators.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 日更数据', f'python check_data_updates.py --ticker {full_stock_code}'),
            ('[采集] 业绩预告与分红', f'python important_missing_data_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 前十大股东', f'python shareholders_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 股东户数', f'python shareholder_num_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 机构持股', f'python org_hold_collector.py --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 东财F10数据', f'python eastmoney_fetcher.py --type all --ticker {full_stock_code}', {'critical': False}),
            ('[采集] 申万行业', f'python shenwan_industry_collector.py --ticker {full_stock_code}', {'critical': False}),
            # 所有采集完成后统一复核，先写完整证据状态，再生成任何维度报告。
            ('[采集] 全量证据复核', f'python check_data_updates.py --mode all --ticker {full_stock_code}'),
            # --- 技术指标 ---
            ('[计算] 技术趋势数据', f'python calculate_technical_trend_ds.py --ticker {full_stock_code}'),
            # --- 各方面详细分析报告（MD） ---
            ('[分析] 财务报表分析', f'python analyze_financial_statements.py --ticker {full_stock_code}'),
            ('[分析] 研报分析', f'python analyze_research_reports.py --ticker {full_stock_code}'),
            ('[分析] 东方财富财务分析', f'python analyze_em_financial.py --ticker {full_stock_code}'),
            ('[分析] 业绩预告与分红分析', f'python analyze_performance_forecast.py --ticker {full_stock_code}'),
            ('[分析] 股东结构分析', f'python analyze_shareholder_structure.py --ticker {full_stock_code}'),
            ('[分析] 同行对比分析', f'python analyze_peer_comparison.py --ticker {full_stock_code}'),
            ('[分析] 资金流向分析', f'python analyze_fund_flow.py --ticker {full_stock_code}'),
            ('[分析] 融资融券分析', f'python analyze_margin_data.py --ticker {full_stock_code}'),
            ('[分析] 估值分析', f'python analyze_valuation_data.py --ticker {full_stock_code}'),
            ('[分析] 技术趋势AI分析', f'python analyze_technical_trend.py --ticker {full_stock_code}'),
            # --- 五维度 JSON 摘要 ---
            ('[摘要] 财务结构化', f'python Process/financial_structured_analyzer.py --ticker {full_stock_code}'),
            ('[摘要] 情绪估值', f'python Process/sentiment_valuation_analyzer.py --ticker {full_stock_code}'),
            ('[摘要] 股东结构', f'python Process/shareholder_structure_analyzer.py --ticker {full_stock_code}'),
            ('[摘要] 研报观点', f'python Process/research_report_analyzer.py --ticker {full_stock_code}'),
            # --- 两层决策（五维度冲突检测 + 交易计划） ---
            ('[决策] 五维度两层决策', f'python Process/two_layer_decision_analyzer.py --ticker {full_stock_code}'),
            # --- AI 综合分析 ---
            ('[综合] AI综合分析', f'python stock_ai_comprehensive_analyzer.py --ticker {full_stock_code}'),
        ]

        run_started_at = time.time()
        ok = _execute_steps(task_id, full_stock_code, steps, label)
        if ok:
            try:
                from config import DATA_DIR as _cfg_data_dir
                base_data_dir = _cfg_data_dir
            except Exception:
                base_data_dir = (_ap.get_data_dir() if _ap is not None else os.path.join(project_root, 'data'))
            stock_data_dir = os.path.join(base_data_dir, full_stock_code)
            removed = cleanup_old_full_analysis_subreports(
                stock_data_dir, full_stock_code, run_started_at=run_started_at
            )
            if removed and task_id in task_status:
                task_status[task_id].setdefault('messages', []).append(
                    f'🧹 已清理旧日期完整分析子报告 {len(removed)} 份（历史日期仅保留总报告）'
                )
                _save_task_status()
    except Exception as e:
        task_status[task_id] = {'status': 'failed', 'progress': 100, 'messages': [f'任务执行失败：{str(e)}']}
        _save_task_status()
    finally:
        release_active_task(task_id)


# ============================================================
# 快速分析管道（/api/quick_analyze）
# 仅 K 线数据 + 技术指标 → 技术趋势 AI，不做基本面
# 策略模式 → K线分析视角映射:
#   short  → trend_following (趋势跟踪)
#   medium → swing (波段交易)
#   long   → neutral (客观均衡)
# ============================================================
QUICK_STRATEGY_MAP = {
    'short': 'trend_following',
    'medium': 'swing',
    'long': 'neutral',
}

def run_quick_task(task_id: str, stock_code: str, task_type: str, strategy_mode: str = 'short'):
    """快速分析：仅 K 线 → 技术趋势 AI，仅支持每日更新"""
    mode_names = {'short': '短期交易', 'medium': '中期持仓', 'long': '长期投资'}
    mode_name = mode_names.get(strategy_mode, strategy_mode)
    kline_strategy = QUICK_STRATEGY_MAP.get(strategy_mode, 'trend_following')
    full_stock_code = stock_code + get_exchange_suffix(stock_code)

    try:
        if task_type != 'daily':
            task_status[task_id] = {
                'status': 'failed', 'progress': 100,
                'messages': ['快速分析仅支持 task_type=daily（每日K线更新+技术趋势分析）']
            }
            return

        label = f"========== 快速分析 · 每日更新（{mode_name}，K线视角: {kline_strategy}） =========="
        include_15m = strategy_mode in ('short', 'medium')
        if include_15m:
            steps = [
                ('日更K线数据更新', f'python check_data_updates.py --mode price --ticker {full_stock_code}'),
                ('[采集] 15m细粒度行情', f'python intraday_15m.py --ticker {full_stock_code} --gc', {'critical': False}),
                ('计算技术趋势数据', f'python calculate_technical_trend_ds.py --ticker {full_stock_code} --include-15m'),
                ('K线技术趋势AI分析', f'python analyze_technical_trend.py --strategy {kline_strategy} --ticker {full_stock_code}'),
            ]
        else:
            steps = [
                ('日更K线数据更新', f'python check_data_updates.py --mode price --ticker {full_stock_code}'),
                ('计算技术趋势数据', f'python calculate_technical_trend_ds.py --ticker {full_stock_code}'),
                ('K线技术趋势AI分析', f'python analyze_technical_trend.py --strategy {kline_strategy} --ticker {full_stock_code}'),
            ]

        _execute_steps(task_id, full_stock_code, steps, label)
    except Exception as e:
        task_status[task_id] = {'status': 'failed', 'progress': 100, 'messages': [f'任务执行失败：{str(e)}']}
        _save_task_status()
    finally:
        release_active_task(task_id)


# ============================================================
# 双队列：深度分析 / 快速分析
# ============================================================
analysis_queue = queue.Queue()   # 深度分析队列
quick_queue = queue.Queue()      # 快速分析队列

def _analysis_worker():
    """深度分析后台线程（无策略模式，固定中期权重）"""
    while True:
        task = analysis_queue.get()
        if task is None:
            break
        task_id, stock_code, task_type = task
        run_analysis_task(task_id, stock_code, task_type)
        analysis_queue.task_done()

def _quick_worker():
    """快速分析后台线程"""
    while True:
        task = quick_queue.get()
        if task is None:
            break
        task_id, stock_code, task_type, strategy_mode = task
        run_quick_task(task_id, stock_code, task_type, strategy_mode)
        quick_queue.task_done()

# 启动两个独立的后台线程
_analysis_thread = threading.Thread(target=_analysis_worker, daemon=True)
_analysis_thread.start()
_quick_thread = threading.Thread(target=_quick_worker, daemon=True)
_quick_thread.start()
