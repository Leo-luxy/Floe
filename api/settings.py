import ast
from datetime import datetime
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
import zipfile

from flask import Blueprint, jsonify, request, send_file

import app_paths
from api import common as api_common
import config
import net_guard
import tushare_client
import updater
import user_settings as us
import version

settings_bp = Blueprint('settings', __name__)
_LAST_CHECKED_RELEASE = None


def detect_install_channel() -> str:
    """识别当前 Floe 实例的安装分发渠道（homebrew / npm / app_bundle / source）。"""
    explicit = os.environ.get('FLOE_INSTALL_CHANNEL', '').strip().lower()
    if explicit in ('homebrew', 'npm', 'app_bundle', 'source'):
        return explicit
    exe_lower = os.path.abspath(sys.executable).lower()
    if 'homebrew' in exe_lower or 'cellar' in exe_lower or 'caskroom' in exe_lower:
        return 'homebrew'
    if 'node_modules' in exe_lower or os.environ.get('FLOE_NPM_WRAPPER') == '1':
        return 'npm'
    if app_paths.is_frozen():
        return 'app_bundle'
    return 'source'


def _parse_semver(ver_str: str) -> tuple:
    """解析形如 'v2.0.0' 或 '1.6.0' 的版本号用于大小比较。"""
    cleaned = str(ver_str or '').strip().lstrip('vV')
    nums = [int(x) for x in re.findall(r'\d+', cleaned)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _match_platform_asset(assets: list) -> dict:
    """从 GitHub Release assets 中挑选最匹配当前操作系统与 CPU 架构的安装包（异构架构硬拒绝）。"""
    fam = updater._detect_os_family()
    client_arch = updater.classify_client_arch()

    scored = []
    for item in (assets or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        low = name.lower()
        url = str(item.get('browser_download_url') or '').strip()
        if not name or not url or low.endswith(('.txt', '.sha256', '.sig', '.blockmap')):
            continue

        fmt_score = 0
        if fam == 'darwin':
            if low.endswith('.dmg'):
                fmt_score = 20
            elif any(k in low for k in ('macos', 'darwin', 'mac', 'osx')) and low.endswith('.tar.gz'):
                fmt_score = 12
        elif fam == 'nt':
            if any(k in low for k in ('win', 'windows')) and low.endswith(('.zip', '.exe', '.msi')):
                fmt_score = 20 if low.endswith('.exe') else (18 if low.endswith('.zip') else 14)
        else:
            if low.endswith('.appimage'):
                fmt_score = 20
            elif 'linux' in low and low.endswith(('.tar.gz', '.deb')):
                fmt_score = 14

        if fmt_score <= 0:
            continue

        asset_arch = updater.extract_asset_arch(name)
        compatible, arch_bonus = updater.is_asset_arch_compatible(fam, client_arch, asset_arch)
        if not compatible:
            continue

        scored.append((fmt_score + arch_bonus, {
            'name': name,
            'url': url,
            'size_mb': round(int(item.get('size') or 0) / (1024 * 1024), 1),
            'arch': asset_arch,
        }))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1] if scored else None


def _validate_python_literal_assignment(source_text: str, expected_var: str, expected_type):
    """使用 AST 严格校验导入的 .py 备份文件只包含单个纯字面量赋值，杜绝任意代码执行。"""
    try:
        app_paths.parse_python_literal_assignment(source_text, expected_var, expected_type)
    except ValueError as exc:
        msg = str(exc)
        if '非纯字面量赋值' in msg:
            raise ValueError('备份文件包含非纯数据语句，已拦截导入') from exc
        if '缺少' in msg:
            raise ValueError(f'备份文件缺少 {expected_var} 定义') from exc
        raise


@settings_bp.route('/settings/status', methods=['GET'])
def get_settings_status():
    """检测本机 AI、Tushare、界面语言、网络模式与应用版本就绪状态。"""
    saved = us.load_user_settings()
    saved_ai = saved.get('ai') if isinstance(saved.get('ai'), dict) else {}
    saved_ts = saved.get('tushare') if isinstance(saved.get('tushare'), dict) else {}
    saved_ui = saved.get('ui') if isinstance(saved.get('ui'), dict) else {}
    saved_net = saved.get('network') if isinstance(saved.get('network'), dict) else {}

    ollama_url = str(saved_ai.get('ollama_base_url') or config.AI_CONFIG.get('ollama_base_url')
                     or config.AI_CONFIG.get('base_url') or 'http://localhost:11434').strip()
    ollama_model = str(saved_ai.get('ollama_model') or config.AI_CONFIG.get('ollama_model')
                       or 'qwen3.6:35b-a3b-mlx-bf16').strip()
    api_base = str(saved_ai.get('api_base') or config.AI_CONFIG.get('api_base')
                   or us.DEFAULT_API_BASE).strip()
    api_model = str(saved_ai.get('api_model') or config.AI_CONFIG.get('api_model')
                    or us.DEFAULT_API_MODEL).strip()
    api_key = str(saved_ai.get('api_key') or config.AI_CONFIG.get('api_key') or '').strip()
    api_configured = bool(api_key)

    ollama_online, ollama_models, _ = us.probe_ollama(ollama_url, timeout=0.6)

    explicit_provider = saved_ai.get('provider')
    if explicit_provider in ('api', 'ollama'):
        active_provider = explicit_provider
        ui_recommended_provider = explicit_provider
    else:
        active_provider = 'ollama' if ollama_online else ('api' if api_configured else 'ollama')
        ui_recommended_provider = 'ollama' if ollama_online else 'api'

    ai_ready = ((active_provider == 'api' and api_configured)
                or (active_provider == 'ollama' and ollama_online))

    try:
        tokens = tushare_client.resolve_tokens()
    except RuntimeError:
        tokens = []
    tushare_ready = len(tokens) > 0
    primary_masked = us.mask_secret(tokens[0]) if tokens else ''
    backup_masked = [us.mask_secret(t) for t in tokens[1:]]

    missing_items = []
    if not ai_ready:
        missing_items.append('AI模型/API')
    if not tushare_ready:
        missing_items.append('Tushare')

    return jsonify({
        'success': True,
        'ai_ready': ai_ready,
        'tushare_ready': tushare_ready,
        'needs_setup': (not ai_ready) or (not tushare_ready),
        'missing_items': missing_items,
        'app': {
            'name': version.APP_NAME,
            'version': version.APP_VERSION,
            'slogan_zh': version.APP_SLOGAN_ZH,
            'slogan_en': version.APP_SLOGAN_EN,
            'email': version.AUTHOR_EMAIL,
            'changelog_zh': version.RELEASE_CHANGELOG_ZH,
            'changelog_en': version.RELEASE_CHANGELOG_EN,
            'channel': detect_install_channel(),
            'platform': sys.platform,
            'arch': platform.machine(),
            'packaged': app_paths.is_packaged_mode(),
            'user_data_dir': app_paths.get_user_data_dir(),
            'repo_url': version.GITHUB_REPO_URL,
            'releases_url': version.GITHUB_RELEASES_PAGE,
        },
        'preferences': {
            'language': us.get_ui_language(),
            'icon_variant': ('bear' if str(saved_ui.get('icon_variant') or '').strip() == 'bear' else 'bull'),
            'network_mode': us.get_network_mode(),
            'desktop_notifications': bool(saved_ui.get('desktop_notifications', True)),
            'onboarding_done': bool(saved_ui.get('onboarding_done', False)),
            'auto_check_update': bool(saved_ui.get('auto_check_update', True)),
            'skipped_update_version': str(saved_ui.get('skipped_update_version') or ''),
            'github_mirror': str(saved_net.get('github_mirror') or ''),
        },
        'ai': {
            'provider': ui_recommended_provider,
            'active_provider': active_provider,
            'api_base': api_base,
            'api_model': api_model,
            'api_models': list(saved_ai.get('api_models') or []),
            'api_configured': api_configured,
            'api_key_masked': us.mask_secret(api_key),
            'ollama_base_url': ollama_url,
            'ollama_model': ollama_model,
            'ollama_online': ollama_online,
            'ollama_models': ollama_models,
        },
        'tushare': {
            'ready': tushare_ready,
            'token_count': len(tokens),
            'primary_masked': primary_masked,
            'backup_masked': backup_masked,
            'has_saved_override': bool(saved_ts.get('primary_token') or saved_ts.get('backup_tokens')),
        },
        'links': {
            'deepseek_api': us.DEEPSEEK_PLATFORM_URL,
            'tushare_token': us.TUSHARE_TOKEN_URL,
            'tushare_register': 'https://tushare.pro/register',
            'github_releases': version.GITHUB_RELEASES_PAGE,
        },
    })


@settings_bp.route('/settings/save_preferences', methods=['POST'])
def save_preferences():
    """保存界面语言（中/英）、网络直连/代理模式及桌面通知开关，并立即在当前进程生效。"""
    payload = request.get_json(silent=True) or {}
    current = us.load_user_settings()
    ui_block = dict(current.get('ui') or {})
    net_block = dict(current.get('network') or {})

    if 'language' in payload:
        lang = str(payload.get('language') or 'zh-CN').strip()
        ui_block['language'] = 'en-US' if lang.lower().startswith('en') else 'zh-CN'

    if 'icon_variant' in payload:
        ivar = str(payload.get('icon_variant') or 'bull').strip().lower()
        if ivar in ('bull', 'bear'):
            ui_block['icon_variant'] = ivar

    if 'desktop_notifications' in payload:
        ui_block['desktop_notifications'] = bool(payload.get('desktop_notifications'))

    if 'onboarding_done' in payload:
        ui_block['onboarding_done'] = bool(payload.get('onboarding_done'))

    if 'auto_check_update' in payload:
        ui_block['auto_check_update'] = bool(payload.get('auto_check_update'))

    if 'skipped_update_version' in payload:
        ui_block['skipped_update_version'] = str(payload.get('skipped_update_version') or '').strip().lstrip('vV')

    if 'github_mirror' in payload:
        raw_mirror = str(payload.get('github_mirror') or '').strip()
        if raw_mirror and (any(ch.isspace() for ch in raw_mirror) or not raw_mirror.startswith(('http://', 'https://'))):
            return jsonify({'success': False, 'message': 'GitHub 镜像地址必须以 http:// 或 https:// 开头且不能包含空白字符'})
        net_block['github_mirror'] = raw_mirror

    if 'network_mode' in payload:
        nmode = str(payload.get('network_mode') or 'direct').strip().lower()
        if nmode in ('direct', 'proxy'):
            net_block['mode'] = nmode
            net_guard.reconfigure_network_mode(nmode)

    current['ui'] = ui_block
    current['network'] = net_block
    us.save_user_settings(current)
    us.apply_ai_settings(config.AI_CONFIG)

    return jsonify({
        'success': True,
        'preferences': {
            'language': ui_block.get('language', 'zh-CN'),
            'icon_variant': ui_block.get('icon_variant', 'bull'),
            'network_mode': net_block.get('mode', 'direct'),
            'desktop_notifications': bool(ui_block.get('desktop_notifications', True)),
            'onboarding_done': bool(ui_block.get('onboarding_done', False)),
            'auto_check_update': bool(ui_block.get('auto_check_update', True)),
            'skipped_update_version': str(ui_block.get('skipped_update_version') or ''),
            'github_mirror': str(net_block.get('github_mirror') or ''),
        },
        'message': 'Preferences saved' if ui_block.get('language') == 'en-US' else '偏好设置已保存并生效',
    })


# 国内免代理可直连的官方仓库版本元数据 CDN 镜像（仅用于 GitHub API 受阻时只读提取最新版本号与更新说明）
_DOMESTIC_VERSION_CDNS = (
    f'https://testingcf.jsdelivr.net/gh/{version.GITHUB_REPO}@main/version.py',
    f'https://fastly.jsdelivr.net/gh/{version.GITHUB_REPO}@main/version.py',
)

# 国内实时行情出站网络连通性探活池（按稳定性排序，任一连通即证明出站网络正常，避免单点反爬误报）
_MARKET_FEED_PROBES = (
    (
        '新浪财经',
        'Sina Finance',
        'https://hq.sinajs.cn/list=sh000001',
        {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
            'Referer': 'https://finance.sina.com.cn/',
        },
    ),
    (
        '腾讯财经',
        'Tencent Finance',
        'https://qt.gtimg.cn/q=sh000001',
        {
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
        },
    ),
    (
        'Tushare 网关',
        'Tushare Gateway',
        'http://api.tushare.pro',
        {
            'User-Agent': 'Mozilla/5.0',
        },
    ),
)


def _extract_version_metadata_safely(py_source: str) -> dict:
    """使用 AST 纯字面量安全解析远程 version.py 中的版本号与发版说明（绝不执行任何代码）。"""
    tree = ast.parse(py_source, mode='exec')
    allowed_keys = {'APP_VERSION', 'RELEASE_CHANGELOG_ZH', 'RELEASE_CHANGELOG_EN'}
    extracted = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in allowed_keys:
                val = ast.literal_eval(node.value)
                if isinstance(val, str):
                    extracted[key] = val.strip()
    ver = extracted.get('APP_VERSION', '')
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:[-.][0-9A-Za-z]+)?', ver):
        raise ValueError(f'Invalid remote APP_VERSION: {ver!r}')
    return extracted


def _fetch_release_via_domestic_cdn(timeout: float = 3.5) -> dict:
    """当 GitHub API 在国内无代理网络受阻时，通过国内可直连 CDN 读取官方仓库最新版本号与更新日志。"""
    app_paths.ensure_ssl_certificates()
    direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last_err = None
    meta = None
    for cdn_url in _DOMESTIC_VERSION_CDNS:
        req = urllib.request.Request(
            cdn_url,
            headers={
                'User-Agent': f'{version.APP_NAME}/{version.APP_VERSION}',
                'Cache-Control': 'no-cache',
            },
        )
        try:
            with direct_opener.open(req, timeout=timeout) as resp:
                raw_text = resp.read().decode('utf-8', errors='replace')
            meta = _extract_version_metadata_safely(raw_text)
            break
        except Exception as exc:
            last_err = exc
            continue

    if not meta:
        raise last_err or urllib.error.URLError('Domestic version CDN unreachable')

    ver = meta['APP_VERSION']
    tag = f'v{ver}'
    is_en = (us.get_ui_language() == 'en-US')
    notes = (meta.get('RELEASE_CHANGELOG_EN') if is_en else meta.get('RELEASE_CHANGELOG_ZH')) or ''
    dl_base = f'https://github.com/{version.GITHUB_REPO}/releases/download/{tag}'
    synthetic_assets = [
        {'name': f'Floe-{tag}-macos-arm64.dmg', 'browser_download_url': f'{dl_base}/Floe-{tag}-macos-arm64.dmg', 'size': 0},
        {'name': f'Floe-{tag}-macos-arm64.tar.gz', 'browser_download_url': f'{dl_base}/Floe-{tag}-macos-arm64.tar.gz', 'size': 0},
        {'name': f'Floe-{tag}-macos-x64.dmg', 'browser_download_url': f'{dl_base}/Floe-{tag}-macos-x64.dmg', 'size': 0},
        {'name': f'Floe-{tag}-macos-x64.tar.gz', 'browser_download_url': f'{dl_base}/Floe-{tag}-macos-x64.tar.gz', 'size': 0},
        {'name': f'Floe-{tag}-windows-x64.zip', 'browser_download_url': f'{dl_base}/Floe-{tag}-windows-x64.zip', 'size': 0},
        {'name': f'Floe-{tag}-linux-x86_64.AppImage', 'browser_download_url': f'{dl_base}/Floe-{tag}-linux-x86_64.AppImage', 'size': 0},
        {'name': f'Floe-{tag}-linux-x64.tar.gz', 'browser_download_url': f'{dl_base}/Floe-{tag}-linux-x64.tar.gz', 'size': 0},
    ]
    return {
        'tag_name': tag,
        'name': f'{version.APP_NAME} Version {ver}',
        'published_at': '',
        'body': notes,
        'html_url': f'https://github.com/{version.GITHUB_REPO}/releases/tag/{tag}',
        'assets': synthetic_assets,
    }


def _fetch_latest_release_payload() -> tuple:
    """拉取最新 Release 元数据（GitHub API 优先，国内受阻回退 CDN），返回 (release_dict, error_dict)。"""
    current_ver = version.APP_VERSION
    req = urllib.request.Request(
        version.GITHUB_RELEASES_API,
        headers={
            'Accept': 'application/vnd.github+json',
            'User-Agent': f'{version.APP_NAME}/{current_ver}',
        },
    )
    try:
        with net_guard.urlopen_with_optional_proxy(req, timeout=4.5) as resp:
            return json.loads(resp.read().decode('utf-8', errors='replace')), None
    except urllib.error.HTTPError as http_exc:
        try:
            return _fetch_release_via_domestic_cdn(timeout=3.5), None
        except Exception:
            return None, {
                'success': False,
                'current_version': current_ver,
                'releases_url': version.GITHUB_RELEASES_PAGE,
                'message': f'GitHub Release 查询返回 HTTP {http_exc.code}，可点击前往发布页手动查看',
            }
    except Exception as first_exc:
        try:
            return _fetch_release_via_domestic_cdn(timeout=3.5), None
        except Exception:
            inner = getattr(first_exc, 'reason', None)
            err_tag = f'{type(first_exc).__name__}: {type(inner).__name__}' if inner is not None else type(first_exc).__name__
            return None, {
                'success': False,
                'current_version': current_ver,
                'releases_url': version.GITHUB_RELEASES_PAGE,
                'message': f'暂时无法连接 GitHub 更新源（{err_tag}）。若处于国内受限网络，可在设置中临时切换为「跟随系统代理」或直接访问发布页。',
            }


@settings_bp.route('/settings/check_update', methods=['GET'])
def check_for_updates():
    """对接 GitHub Releases 检测新版本；若国内网络直连 GitHub 受阻且未开代理，自动回退国内高速 CDN 版本源。"""
    global _LAST_CHECKED_RELEASE
    current_ver = version.APP_VERSION
    channel = detect_install_channel()

    upgrade_commands = {
        'homebrew': f'brew upgrade --cask {version.HOMEBREW_CASK}',
        'npm': f'npm install -g {version.NPM_PACKAGE}@latest',
        'source': 'git pull origin main',
        'app_bundle': '',
    }

    release, err_payload = _fetch_latest_release_payload()
    if err_payload is not None or not isinstance(release, dict):
        return jsonify(err_payload or {
            'success': False,
            'current_version': current_ver,
            'releases_url': version.GITHUB_RELEASES_PAGE,
            'message': '暂时无法获取版本更新信息',
        })

    _LAST_CHECKED_RELEASE = release
    latest_tag = str(release.get('tag_name') or '').strip()
    latest_clean = latest_tag.lstrip('vV') or current_ver
    has_update = _parse_semver(latest_clean) > _parse_semver(current_ver)

    target_info = updater.detect_runtime_target(channel=channel)
    strategy = target_info.get('strategy', '')
    client_arch = target_info.get('arch') or updater.classify_client_arch()
    assets = release.get('assets') or []
    strategy_asset = updater.match_asset_for_strategy(
        assets,
        strategy,
        client_arch,
    )
    matched_asset = strategy_asset or _match_platform_asset(assets)

    can_in_app_update = bool(target_info.get('can_in_app_update'))
    blocked_zh = target_info.get('blocked_reason_zh', '')
    blocked_en = target_info.get('blocked_reason_en', '')
    if can_in_app_update and strategy != 'git_pull' and strategy_asset is None:
        can_in_app_update = False
        blocked_zh = (
            f'当前 Release ({latest_tag or "v" + latest_clean}) 暂未提供适配 '
            f'{sys.platform} ({client_arch}) 的应用内更新包，已自动禁用二进制替换以防架构不兼容。'
        )
        blocked_en = (
            f'No matching prebuilt {strategy} package found for {sys.platform}-{client_arch} in '
            f'{latest_tag or "v" + latest_clean}; in-app update disabled to prevent architecture mismatch.'
        )

    saved = us.load_user_settings()
    saved_ui = saved.get('ui') if isinstance(saved.get('ui'), dict) else {}
    skipped_ver = str(saved_ui.get('skipped_update_version') or '').strip().lstrip('vV')
    is_skipped = bool(has_update and skipped_ver and latest_clean == skipped_ver)

    return jsonify({
        'success': True,
        'has_update': has_update,
        'is_skipped': is_skipped,
        'auto_check_update': bool(saved_ui.get('auto_check_update', True)),
        'skipped_update_version': skipped_ver,
        'current_version': current_ver,
        'latest_version': latest_clean,
        'latest_tag': latest_tag or f'v{latest_clean}',
        'release_name': str(release.get('name') or latest_tag),
        'published_at': str(release.get('published_at') or '')[:10],
        'release_notes': str(release.get('body') or '').strip()[:3000],
        'html_url': str(release.get('html_url') or version.GITHUB_RELEASES_PAGE),
        'channel': channel,
        'client_arch': client_arch,
        'upgrade_command': upgrade_commands.get(channel, ''),
        'recommended_asset': matched_asset,
        'can_in_app_update': can_in_app_update,
        'update_strategy': strategy,
        'blocked_reason_zh': blocked_zh,
        'blocked_reason_en': blocked_en,
        'active_task': api_common.get_active_task_info(),
        'update_job': updater.get_update_status(),
    })


@settings_bp.route('/settings/update/start', methods=['POST'])
def start_in_app_update():
    """启动一键应用内下载、SHA256 校验与解包准备任务（有后台运行任务时默认拦截提示）。"""
    global _LAST_CHECKED_RELEASE
    payload = request.get_json(silent=True) or {}
    force_active = bool(payload.get('force_with_active_task', False))

    active_task = api_common.get_active_task_info()
    if active_task and not force_active:
        t_name = active_task.get('task_name') or '后台分析任务'
        return jsonify({
            'success': False,
            'code': 'ACTIVE_TASK_RUNNING',
            'active_task': active_task,
            'message': f'检测到「{t_name}」正在运行，建议等待任务完成后再更新，或点击强制继续。',
        })

    release = _LAST_CHECKED_RELEASE
    if not isinstance(release, dict):
        release, err_payload = _fetch_latest_release_payload()
        if err_payload is not None or not isinstance(release, dict):
            return jsonify(err_payload or {'success': False, 'message': '无法拉取最新版本元数据'})
        _LAST_CHECKED_RELEASE = release

    saved_net = (us.load_user_settings().get('network') or {})
    custom_mirror = str(payload.get('github_mirror') or saved_net.get('github_mirror') or '').strip()
    if custom_mirror and (any(ch.isspace() for ch in custom_mirror) or not custom_mirror.startswith(('http://', 'https://'))):
        return jsonify({'success': False, 'message': 'GitHub 镜像地址必须以 http:// 或 https:// 开头且不能包含空白字符'})
    result = updater.start_update_job(release, custom_mirror=custom_mirror)
    return jsonify(result)


@settings_bp.route('/settings/update/status', methods=['GET'])
def get_in_app_update_status():
    """查询实时更新下载/校验/解包进度以及当前后台任务互斥状态。"""
    job = updater.get_update_status()
    return jsonify({
        'success': True,
        'job': job,
        'active_task': api_common.get_active_task_info(),
    })


@settings_bp.route('/settings/update/cancel', methods=['POST'])
def cancel_in_app_update():
    """取消当前进行中的应用内更新下载。"""
    job = updater.cancel_update_download()
    return jsonify({
        'success': True,
        'job': job,
        'message': '已取消下载更新包',
    })


@settings_bp.route('/settings/update/apply', methods=['POST'])
def apply_in_app_update():
    """执行最终替换并重启进入新版本（重启前再次检查是否有活跃选股/回测/AI任务）。"""
    payload = request.get_json(silent=True) or {}
    force_active = bool(payload.get('force_with_active_task', False))

    active_task = api_common.get_active_task_info()
    if active_task and not force_active:
        t_name = active_task.get('task_name') or '后台分析任务'
        return jsonify({
            'success': False,
            'code': 'ACTIVE_TASK_RUNNING',
            'active_task': active_task,
            'message': f'当前「{t_name}」仍在运行中，自动重启已暂停；等待任务结束或确认强制重启。',
        })

    res = updater.apply_staged_update_and_restart()
    return jsonify(res)


@settings_bp.route('/settings/update/skip_version', methods=['POST'])
def skip_update_version():
    """记录或清除需要跳过自动弹窗提醒的版本号。"""
    payload = request.get_json(silent=True) or {}
    target_ver = str(payload.get('version') or '').strip().lstrip('vV')
    current = us.load_user_settings()
    ui_block = dict(current.get('ui') or {})
    ui_block['skipped_update_version'] = target_ver
    current['ui'] = ui_block
    us.save_user_settings(current)
    return jsonify({
        'success': True,
        'skipped_update_version': target_ver,
        'message': f'已跳过版本 v{target_ver} 的自动弹窗提醒' if target_ver else '已恢复新版本提醒',
    })


@settings_bp.route('/settings/diagnostics', methods=['GET'])
def run_system_diagnostics():
    """运行电脑权限与系统运行环境自检（磁盘读写、本地回环、国内行情连通、数据源与平台信任指引）。"""
    checks = []
    user_dir = app_paths.get_user_data_dir()

    # 1. 本地应用数据目录读写权限与剩余空间
    try:
        os.makedirs(user_dir, exist_ok=True)
        probe_file = os.path.join(user_dir, f'.perm_probe_{uuid.uuid4().hex[:8]}')
        with open(probe_file, 'w', encoding='utf-8') as fh:
            fh.write('ok')
        os.remove(probe_file)
        usage = shutil.disk_usage(user_dir)
        free_gb = round(usage.free / (1024 ** 3), 1)
        fb_note_zh = '（已自动启用便携目录模式）' if app_paths.is_using_fallback_data_dir() else ''
        fb_note_en = ' (portable directory fallback active)' if app_paths.is_using_fallback_data_dir() else ''
        checks.append({
            'id': 'storage',
            'ok': True,
            'title_zh': '本地数据目录读写权限',
            'title_en': 'Local Data Directory Read/Write',
            'detail_zh': f'读写正常{fb_note_zh} · 可用磁盘空间 {free_gb} GB ({user_dir})',
            'detail_en': f'Read/write granted{fb_note_en} · {free_gb} GB free ({user_dir})',
        })
    except Exception as exc:
        checks.append({
            'id': 'storage',
            'ok': False,
            'title_zh': '本地数据目录读写权限',
            'title_en': 'Local Data Directory Read/Write',
            'detail_zh': f'目录不可写：{exc}',
            'detail_en': f'Directory not writable: {exc}',
        })

    # 2. 本地回环与防火墙安全策略
    host_cfg = os.environ.get('GP_ANA_WEB_HOST', '127.0.0.1').strip() or '127.0.0.1'
    loopback_only = host_cfg in ('127.0.0.1', 'localhost', '::1')
    checks.append({
        'id': 'firewall',
        'ok': True,
        'title_zh': '本地回环监听与防火墙保护',
        'title_en': 'Loopback Binding & Firewall Safety',
        'detail_zh': (f'仅绑定本机回环 ({host_cfg})，不暴露局域网端口，无需额外开启入站防火墙权限'
                      if loopback_only else f'当前监听全部网卡 ({host_cfg})，首次启动请允许系统防火墙放行'),
        'detail_en': (f'Bound strictly to loopback ({host_cfg}); no inbound firewall rule required'
                      if loopback_only else f'Listening on {host_cfg}; allow OS firewall prompt if shown'),
    })

    # 3. 国内实时行情网关出站网络权限（多源冗余探活，避免单点 CDN/反爬掐连接误报）
    app_paths.ensure_ssl_certificates()
    net_info = net_guard.status()
    feed_ok = False
    reached_zh = ''
    reached_en = ''
    last_feed_exc = None
    for name_zh, name_en, feed_url, feed_headers in _MARKET_FEED_PROBES:
        try:
            req = urllib.request.Request(feed_url, headers=feed_headers)
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                status_code = getattr(resp, 'status', 200)
                if 200 <= int(status_code) < 400:
                    feed_ok = True
                    reached_zh = name_zh
                    reached_en = name_en
                    break
        except urllib.error.HTTPError as http_exc:
            # Tushare 根地址对空 GET 可能返回 HTTP 400/405，同样证明 TCP/HTTP 出站已连通服务端
            if http_exc.code in (400, 403, 404, 405):
                feed_ok = True
                reached_zh = name_zh
                reached_en = name_en
                break
            last_feed_exc = http_exc
        except Exception as exc:
            last_feed_exc = exc

    if feed_ok:
        checks.append({
            'id': 'market_network',
            'ok': True,
            'title_zh': '出站网络与国内行情源连通性',
            'title_en': 'Outbound Network & Market Data Feed',
            'detail_zh': f'国内行情网关连通正常（{reached_zh}）· 当前策略：{net_info.get("detail", "直连")}',
            'detail_en': f'Market data feed reachable ({reached_en}) · Mode: {us.get_network_mode()}',
        })
    else:
        inner = getattr(last_feed_exc, 'reason', None) if last_feed_exc is not None else None
        err_tag = f'{type(inner).__name__}' if inner is not None else (
            type(last_feed_exc).__name__ if last_feed_exc is not None else 'Unreachable'
        )
        checks.append({
            'id': 'market_network',
            'ok': False,
            'title_zh': '出站网络与国内行情源连通性',
            'title_en': 'Outbound Network & Market Data Feed',
            'detail_zh': f'行情源连接受阻（{err_tag}），请检查系统网络或防火墙出站限制',
            'detail_en': f'Market feed unreachable ({err_tag}); check network or firewall',
        })

    # 4. 操作系统签名与信任指引提示
    if sys.platform == 'darwin':
        os_tip_zh = 'macOS 无需摄像头/麦克风/辅助功能等隐私权限；若他机首次打开提示“无法验证开发者”，执行 xattr -cr /Applications/Floe.app 即可放行'
        os_tip_en = 'No macOS privacy TCC permissions needed; if Gatekeeper prompts on first launch, run: xattr -cr /Applications/Floe.app'
    elif os.name == 'nt':
        os_tip_zh = 'Windows 无需管理员权限即可运行；若 SmartScreen 首次提示未知发布者，点击“更多信息 → 仍要运行”即可'
        os_tip_en = 'Runs without Administrator privileges; if Windows SmartScreen appears on first run, click More info -> Run anyway'
    else:
        os_tip_zh = 'Linux 直接赋予 AppImage 可执行权限（chmod +x）即可运行，无需 root 权限'
        os_tip_en = 'Make the AppImage executable (chmod +x) and run directly as normal user'

    checks.append({
        'id': 'os_trust',
        'ok': True,
        'title_zh': '系统安全沙盒与最小权限原则',
        'title_en': 'OS Sandbox & Least-Privilege Policy',
        'detail_zh': os_tip_zh,
        'detail_en': os_tip_en,
    })

    return jsonify({
        'success': True,
        'user_data_dir': user_dir,
        'network_mode': us.get_network_mode(),
        'checks': checks,
    })


@settings_bp.route('/settings/open_data_dir', methods=['POST'])
def open_user_data_dir():
    """在操作系统的访达 / 资源管理器中打开本地数据存储目录。"""
    target = app_paths.ensure_user_data_layout()
    try:
        if sys.platform == 'darwin':
            subprocess.Popen(['open', target])
        elif os.name == 'nt':
            os.startfile(target)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(['xdg-open', target])
        return jsonify({'success': True, 'path': target, 'message': f'已打开目录：{target}'})
    except Exception as exc:
        return jsonify({'success': False, 'path': target, 'message': f'无法自动打开目录（{exc}），路径：{target}'})


@settings_bp.route('/settings/export_backup', methods=['GET'])
def export_user_backup():
    """导出用户核心配置与资产台账备份包 (.zip)：包含关注池、买卖台账与 API 设置。"""
    buf = io.BytesIO()
    candidates = [
        ('user_settings.json', us.resolve_settings_file()),
        ('watchlist.py', app_paths.get_watchlist_file()),
        ('trading_records.py', app_paths.get_trading_records_file()),
        ('stock_names.json', app_paths.get_stock_names_file()),
    ]
    included = []
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for arcname, full_path in candidates:
            if os.path.isfile(full_path):
                zf.write(full_path, arcname=arcname)
                included.append(arcname)
        manifest = {
            'app': version.APP_NAME,
            'version': version.APP_VERSION,
            'exported_at': datetime.now().isoformat(timespec='seconds'),
            'files': included,
        }
        zf.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2))

    buf.seek(0)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    return send_file(
        buf,
        mimetype='application/zip',
        as_attachment=True,
        download_name=f'Floe_backup_{stamp}.zip',
    )


@settings_bp.route('/settings/import_backup', methods=['POST'])
def import_user_backup():
    """从备份包 (.zip) 安全校验并恢复关注池、交易台账与系统设置。"""
    upload = request.files.get('file')
    if not upload:
        return jsonify({'success': False, 'message': '请选择要导入的 Floe 备份 .zip 文件'})

    raw_bytes = upload.read(5 * 1024 * 1024 + 1)
    if len(raw_bytes) > 5 * 1024 * 1024:
        return jsonify({'success': False, 'message': '备份文件超过 5MB 安全上限，已拒绝导入'})

    try:
        pending_cfg = None
        pending_text_files = []
        with zipfile.ZipFile(io.BytesIO(raw_bytes), 'r') as zf:
            names = set(zf.namelist())
            if 'user_settings.json' in names:
                cfg_data = json.loads(zf.read('user_settings.json').decode('utf-8'))
                if not isinstance(cfg_data, dict):
                    raise ValueError('user_settings.json 格式无效')
                pending_cfg = cfg_data

            if 'watchlist.py' in names:
                wl_text = zf.read('watchlist.py').decode('utf-8')
                _validate_python_literal_assignment(wl_text, 'WATCHLIST', list)
                pending_text_files.append(('watchlist.py', app_paths.get_watchlist_file(), wl_text))

            if 'trading_records.py' in names:
                tr_text = zf.read('trading_records.py').decode('utf-8')
                _validate_python_literal_assignment(tr_text, 'TRADING_RECORDS', dict)
                pending_text_files.append(('trading_records.py', app_paths.get_trading_records_file(), tr_text))

            if 'stock_names.json' in names:
                sn_data = json.loads(zf.read('stock_names.json').decode('utf-8'))
                if not isinstance(sn_data, dict):
                    raise ValueError('stock_names.json 格式无效')
                cleaned_names = {}
                for k, v in sn_data.items():
                    if not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip():
                        raise ValueError('stock_names.json 包含无效键值')
                    cleaned_names[k.strip().upper()] = v.strip()
                pending_text_files.append((
                    'stock_names.json',
                    app_paths.get_stock_names_file(),
                    json.dumps(cleaned_names, ensure_ascii=False, indent=2),
                ))

        if pending_cfg is None and not pending_text_files:
            return jsonify({'success': False, 'message': '压缩包中未找到可恢复的配置文件'})

        restored = []
        if pending_cfg is not None:
            us.save_user_settings(pending_cfg)
            us.apply_ai_settings(config.AI_CONFIG)
            restored.append('user_settings.json')
        for label, target_path, content in pending_text_files:
            app_paths.atomic_write_text(target_path, content, encoding='utf-8')
            restored.append(label)

        return jsonify({
            'success': True,
            'restored': restored,
            'message': f'成功恢复 {len(restored)} 项数据（{", ".join(restored)}）',
        })
    except zipfile.BadZipFile:
        return jsonify({'success': False, 'message': '文件不是有效的 ZIP 压缩包'})
    except Exception as exc:
        return jsonify({'success': False, 'message': f'备份校验或恢复失败：{exc}'})


@settings_bp.route('/settings/fetch_models', methods=['POST'])
def fetch_ai_models():
    """第一步：验证 API / 本地 Ollama 连接并实时拉取可选模型列表。"""
    payload = request.get_json(silent=True) or {}
    provider = str(payload.get('provider') or 'api').strip().lower()
    saved_ai = (us.load_user_settings().get('ai') or {})

    if provider == 'ollama':
        base_url = str(payload.get('ollama_base_url') or saved_ai.get('ollama_base_url')
                       or 'http://localhost:11434').strip()
        online, models, err = us.probe_ollama(base_url, timeout=3.0)
        if not online:
            return jsonify({'success': False, 'message': f'无法连接本地 Ollama ({base_url})：{err}'})
        if not models:
            return jsonify({'success': False, 'message': f'已连接 {base_url}，但本机尚未拉取任何模型（请先执行 ollama pull）'})
        return jsonify({
            'success': True,
            'provider': 'ollama',
            'models': models,
            'message': f'连接通过，已获取 {len(models)} 个本地可用模型，请在下方选择后保存',
        })

    api_base = str(payload.get('api_base') or saved_ai.get('api_base') or us.DEFAULT_API_BASE).strip()
    api_key = str(payload.get('api_key') or '').strip()
    if not api_key and api_base == str(saved_ai.get('api_base') or us.DEFAULT_API_BASE).strip():
        api_key = str(saved_ai.get('api_key') or '').strip()
    if not api_key:
        return jsonify({'success': False, 'message': '请先填写 API Key 再点击验证连接'})

    try:
        models = us.fetch_openai_compatible_models(api_base=api_base, api_key=api_key, timeout=12)
        return jsonify({
            'success': True,
            'provider': 'api',
            'models': models,
            'message': f'API 链接验证通过！已获取 {len(models)} 个可用模型，请在下方选择后保存',
        })
    except Exception as exc:
        return jsonify({'success': False, 'message': f'API 连接验证失败：{exc}'})


@settings_bp.route('/settings/save_ai', methods=['POST'])
def save_ai_settings():
    """第二步：在连接通过并选定返回列表中的模型后，保存 AI 配置并即时生效。"""
    payload = request.get_json(silent=True) or {}
    provider = str(payload.get('provider') or 'api').strip().lower()
    if provider not in ('api', 'ollama'):
        return jsonify({'success': False, 'message': '无效的 AI 模式，仅支持 api 或 ollama'})

    selected_model = str(payload.get('selected_model') or payload.get('api_model')
                         or payload.get('ollama_model') or '').strip()
    if not selected_model:
        return jsonify({'success': False, 'message': '请先验证连接并从返回的模型列表中选择一个模型'})

    current = us.load_user_settings()
    ai_block = dict(current.get('ai') or {})
    ai_block['provider'] = provider

    if provider == 'api':
        ai_block['api_base'] = str(payload.get('api_base') or us.DEFAULT_API_BASE).strip() or us.DEFAULT_API_BASE
        ai_block['api_model'] = selected_model
        if isinstance(payload.get('verified_models'), list) and payload['verified_models']:
            ai_block['api_models'] = [str(m).strip() for m in payload['verified_models'] if str(m).strip()]
        new_key = str(payload.get('api_key') or '').strip()
        if payload.get('clear_api_key'):
            ai_block['api_key'] = ''
        elif new_key:
            ai_block['api_key'] = new_key
        if not str(ai_block.get('api_key') or '').strip():
            return jsonify({'success': False, 'message': '请填写有效的 API Key 并先通过连接验证'})
    else:
        ai_block['ollama_base_url'] = str(payload.get('ollama_base_url') or 'http://localhost:11434').strip()
        ai_block['ollama_model'] = selected_model

    current['ai'] = ai_block
    us.save_user_settings(current)
    us.apply_ai_settings(config.AI_CONFIG)

    return jsonify({'success': True, 'message': f'已启用模型 {selected_model}，配置立即生效'})


@settings_bp.route('/settings/test_ai', methods=['POST'])
def test_ai_settings():
    """测试当前填写的云端 API 或本地 Ollama 是否连通。"""
    payload = request.get_json(silent=True) or {}
    provider = str(payload.get('provider') or 'api').strip().lower()
    saved_ai = (us.load_user_settings().get('ai') or {})

    if provider == 'ollama':
        base_url = str(payload.get('ollama_base_url') or saved_ai.get('ollama_base_url')
                       or 'http://localhost:11434').strip()
        online, models, err = us.probe_ollama(base_url, timeout=2.5)
        if not online:
            return jsonify({'success': False, 'message': f'无法连接本地 Ollama ({base_url})：{err}'})
        return jsonify({
            'success': True,
            'message': f'本地 Ollama 连接正常，共检测到 {len(models)} 个已安装模型',
            'models': models,
        })

    api_base = str(payload.get('api_base') or saved_ai.get('api_base') or us.DEFAULT_API_BASE).strip()
    api_model = str(payload.get('api_model') or saved_ai.get('api_model') or us.DEFAULT_API_MODEL).strip()
    api_key = str(payload.get('api_key') or '').strip()
    if not api_key and api_base == str(saved_ai.get('api_base') or us.DEFAULT_API_BASE).strip():
        api_key = str(saved_ai.get('api_key') or '').strip()
    if not api_key:
        return jsonify({'success': False, 'message': '请先输入 API Key 再进行连接测试'})

    try:
        resp = us.call_openai_compatible_chat(
            api_base=api_base,
            api_key=api_key,
            model=api_model,
            messages=[{'role': 'user', 'content': '请仅回复OK两个字母'}],
            options={'temperature': 0.0, 'num_predict': 512},
            timeout=15,
        )
        reply = (resp.get('message') or {}).get('content', '').strip()
        return jsonify({'success': True, 'message': f'API 连通测试成功（模型 {api_model} 响应：{reply[:30]}）'})
    except Exception as exc:
        return jsonify({'success': False, 'message': f'API 连通失败：{exc}'})


@settings_bp.route('/settings/save_tushare', methods=['POST'])
def save_tushare_settings():
    """保存 Tushare 主备 Token 配置并校验可用性。"""
    payload = request.get_json(silent=True) or {}
    current = us.load_user_settings()
    ts_block = dict(current.get('tushare') or {})

    primary = str(payload.get('primary_token') or '').strip()
    backup_raw = payload.get('backup_tokens')

    if payload.get('clear_tokens'):
        ts_block = {'primary_token': '', 'backup_tokens': []}
    else:
        if primary:
            if primary == us.PLACEHOLDER_TOKEN:
                return jsonify({'success': False, 'message': '请填写您真实的 Tushare Token，不要填写占位符'})
            ts_block['primary_token'] = primary
        if backup_raw is not None:
            if isinstance(backup_raw, str):
                backups = [t.strip() for t in backup_raw.replace('\n', ',').split(',')
                           if t.strip() and t.strip() != us.PLACEHOLDER_TOKEN]
            elif isinstance(backup_raw, list):
                backups = [str(t).strip() for t in backup_raw
                           if str(t).strip() and str(t).strip() != us.PLACEHOLDER_TOKEN]
            else:
                backups = []
            ts_block['backup_tokens'] = backups

    current['tushare'] = ts_block
    us.save_user_settings(current)

    try:
        tokens = tushare_client.resolve_tokens()
    except RuntimeError as exc:
        return jsonify({'success': False, 'message': str(exc)})

    return jsonify({
        'success': True,
        'message': f'Tushare 配置已保存，当前共 {len(tokens)} 个有效 Token 可用',
        'token_count': len(tokens),
    })
