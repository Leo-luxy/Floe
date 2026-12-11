from datetime import datetime
from flask import Blueprint, request, jsonify
import glob
import json
import os
import re
import shutil
import sys
import threading
import urllib.request

watchlist_bp = Blueprint('watchlist', __name__)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    import app_paths as _ap
    WATCHLIST_FILE = _ap.get_watchlist_file()
    DATA_DIR = _ap.get_data_dir()
except Exception:
    import app_paths as _ap
    WATCHLIST_FILE = os.path.join(PROJECT_ROOT, 'watchlist.py')
    DATA_DIR = os.path.join(PROJECT_ROOT, 'data')

_watchlist_lock = threading.RLock()
_corrupt_watchlist_files = set()


def normalize_stock_code(stock_code):
    """标准化股票代码，自动添加市场后缀"""
    stock_code = str(stock_code or '').strip().upper()
    if re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', stock_code):
        return stock_code
    digits = re.sub(r'\D', '', stock_code)
    if len(digits) == 6:
        if digits.startswith(('4', '8', '92')):
            return digits + '.BJ'
        if digits.startswith(('60', '68', '90')):
            return digits + '.SH'
        if digits.startswith(('00', '30')):
            return digits + '.SZ'
    return stock_code


def resolve_stock_name(normalized_code, allow_remote=True):
    """委托永久名称表解析股票简称，缺失时自动回退本地元数据与多源行情并持久化。"""
    import stock_name_store
    return stock_name_store.get_stock_name(
        normalized_code,
        allow_remote=allow_remote,
        data_dir=DATA_DIR,
    )


def load_watchlist():
    """安全解析关注列表文件（使用 AST 字面量校验，避免任意代码执行）。"""
    with _watchlist_lock:
        if os.path.exists(WATCHLIST_FILE):
            target = os.path.abspath(WATCHLIST_FILE)
            try:
                with open(WATCHLIST_FILE, 'r', encoding='utf-8') as fh:
                    raw_text = fh.read()
                parsed = _ap.parse_python_literal_assignment(raw_text, 'WATCHLIST', list)
                _corrupt_watchlist_files.discard(target)
                return list(parsed)
            except Exception as e:
                print(f"加载关注列表失败: {e}")
                try:
                    if os.path.getsize(WATCHLIST_FILE) > 0:
                        _corrupt_watchlist_files.add(target)
                except OSError:
                    pass
    return []


def save_watchlist(watchlist_items):
    """原子保存关注列表到文件，每行一只股票。"""
    with _watchlist_lock:
        target = os.path.abspath(WATCHLIST_FILE)
        if target in _corrupt_watchlist_files and os.path.isfile(WATCHLIST_FILE):
            bak_path = f"{WATCHLIST_FILE}.corrupt.{datetime.now().strftime('%Y%m%d_%H%M%S')}.bak"
            try:
                shutil.copy2(WATCHLIST_FILE, bak_path)
            except OSError:
                pass
            _corrupt_watchlist_files.discard(target)

        lines = [
            '# 关注股票列表',
            '# 格式: [(\'股票代码\', \'股票名称\'), ...]',
            '',
            'WATCHLIST = ['
        ]

        for i, item in enumerate(watchlist_items):
            code = str(item[0])
            name = str(item[1] if len(item) > 1 and item[1] else '')
            line = f"    ({repr(code)}, {repr(name)})"
            if i < len(watchlist_items) - 1:
                line += ','
            lines.append(line)

        lines.append(']')

        content = '\n'.join(lines) + '\n'
        _ap.atomic_write_text(WATCHLIST_FILE, content, encoding='utf-8')
        return True


@watchlist_bp.route('/watchlist/get', methods=['GET'])
def get_watchlist():
    """获取关注列表；按需补全缺失简称并定期复核更名/ST 状态。"""
    watchlist = load_watchlist()
    allow_remote = request.args.get('offline') != '1'
    if watchlist:
        try:
            import stock_name_store
            codes = [item[0] for item in watchlist if item and item[0]]
            resolved = stock_name_store.resolve_stock_names(
                codes,
                allow_remote=allow_remote,
                data_dir=DATA_DIR,
                refresh_stale=allow_remote,
            )
            changed = False
            refreshed = []
            for item in watchlist:
                code = item[0]
                old_name = item[1] if len(item) > 1 and item[1] else ''
                new_name = resolved.get(code, '')
                if new_name and new_name != old_name:
                    refreshed.append((code, new_name))
                    changed = True
                else:
                    refreshed.append((code, old_name))
            if changed:
                watchlist = refreshed
                save_watchlist(watchlist)
        except Exception:
            pass
    return jsonify({'success': True, 'data': watchlist})


@watchlist_bp.route('/watchlist/add', methods=['POST'])
def add_to_watchlist():
    """添加股票到关注列表（未提供简称时自动尝试补全）"""
    data = request.get_json(silent=True) or {}
    stock_code = str(data.get('stock_code', '')).strip()
    stock_name = str(data.get('stock_name', '')).strip()

    if not stock_code:
        return jsonify({'success': False, 'message': '股票代码不能为空'})

    normalized_code = normalize_stock_code(stock_code)
    watchlist = load_watchlist()

    for item in watchlist:
        if item[0] == normalized_code:
            return jsonify({'success': False, 'message': '该股票已在关注列表中', 'data': watchlist})

    if not stock_name:
        stock_name = resolve_stock_name(normalized_code)
    else:
        try:
            import stock_name_store
            stock_name_store.mark_stock_name_verified(
                normalized_code, stock_name, data_dir=DATA_DIR
            )
        except Exception:
            pass

    watchlist.append((normalized_code, stock_name))
    save_watchlist(watchlist)

    return jsonify({
        'success': True,
        'message': '添加成功',
        'added': {'code': normalized_code, 'name': stock_name},
        'data': watchlist
    })


@watchlist_bp.route('/watchlist/update_name', methods=['POST'])
def update_watchlist_name():
    """更新关注列表中某只股票的名称"""
    data = request.get_json(silent=True) or {}
    stock_code = str(data.get('stock_code', '')).strip()
    stock_name = str(data.get('stock_name', '')).strip()
    if not stock_code:
        return jsonify({'success': False, 'message': '股票代码不能为空'})

    normalized_code = normalize_stock_code(stock_code)
    watchlist = load_watchlist()
    updated = False
    new_watchlist = []
    for item in watchlist:
        if item[0] == normalized_code:
            final_name = stock_name or resolve_stock_name(normalized_code)
            new_watchlist.append((normalized_code, final_name))
            updated = True
        else:
            new_watchlist.append(item)

    if not updated:
        return jsonify({'success': False, 'message': '该股票不在关注列表中'})

    save_watchlist(new_watchlist)
    for item in new_watchlist:
        if item[0] == normalized_code and item[1]:
            try:
                import stock_name_store
                stock_name_store.mark_stock_name_verified(
                    normalized_code, item[1], data_dir=DATA_DIR
                )
            except Exception:
                pass
            break
    return jsonify({'success': True, 'message': '名称已更新', 'data': new_watchlist})


@watchlist_bp.route('/watchlist/remove', methods=['POST'])
def remove_from_watchlist():
    """从关注列表中删除股票"""
    data = request.get_json(silent=True) or {}
    stock_code = str(data.get('stock_code', '')).strip()

    if not stock_code:
        return jsonify({'success': False, 'message': '股票代码不能为空'})

    normalized_code = normalize_stock_code(stock_code)
    watchlist = load_watchlist()
    new_watchlist = [item for item in watchlist if item[0] != normalized_code]

    if len(new_watchlist) == len(watchlist):
        return jsonify({'success': False, 'message': '该股票不在关注列表中'})

    save_watchlist(new_watchlist)
    return jsonify({'success': True, 'message': '删除成功', 'data': new_watchlist})


@watchlist_bp.route('/stock_names', methods=['GET'])
def get_stock_names_map():
    """获取永久股票简称映射表；首次为空时自动从本地自选与公司资料预热。"""
    try:
        import stock_name_store
        names = stock_name_store.load_stock_names(data_dir=DATA_DIR)
        if not names:
            names = stock_name_store.seed_from_local_sources(data_dir=DATA_DIR)
        return jsonify({'success': True, 'data': names})
    except Exception as exc:
        return jsonify({'success': False, 'data': {}, 'message': f'读取股票名称表失败：{exc}'})


@watchlist_bp.route('/stock_name/<stock_code>', methods=['GET'])
def lookup_single_stock_name(stock_code):
    """按股票代码解析简称并自动沉淀入永久名称表。"""
    import stock_name_store
    norm_code = stock_name_store.normalize_code(stock_code)
    if not norm_code:
        return jsonify({'success': False, 'stock_code': '', 'name': '', 'message': '股票代码格式无效'})
    allow_remote = request.args.get('offline') != '1'
    try:
        name = stock_name_store.get_stock_name(
            norm_code, allow_remote=allow_remote, data_dir=DATA_DIR
        )
        return jsonify({'success': True, 'stock_code': norm_code, 'name': name})
    except Exception as exc:
        return jsonify({'success': False, 'stock_code': norm_code, 'name': '', 'message': str(exc)})
