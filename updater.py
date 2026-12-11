#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Floe 跨平台自更新核心模块（macOS / Windows / Linux / npm / Git 源码）

职责：
1. 识别当前运行实例的安装形态与自更新策略（macos_dmg / windows_zip / linux_appimage /
   linux_tar / macos_tar / npm_cache / git_pull / source_protected）；
2. 从 GitHub Releases 获取官方可信 SHA256 指纹（支持官方直连、局部代理与多源国内镜像交叉校验）；
3. 官方源优先 + 国内加速镜像自动兜底流式下载（支持速率监控、慢速切换、随时取消与强制 SHA256 校验）；
4. 防 Zip-Slip / Tar-Slip 安全解包，并通过独立守护脚本完成原子替换、用户数据白名单保护与环境净化重启。
"""

import ast
from datetime import datetime
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

import app_paths
import net_guard
import user_settings as us
import version

_DOMESTIC_DOWNLOAD_MIRRORS = (
    'https://ghfast.top/',
    'https://gh-proxy.com/',
)

_DOMESTIC_CASK_CDNS = (
    f'https://testingcf.jsdelivr.net/gh/{version.GITHUB_REPO}@main/packaging/homebrew/Casks/floe.rb',
    f'https://fastly.jsdelivr.net/gh/{version.GITHUB_REPO}@main/packaging/homebrew/Casks/floe.rb',
)

# 便携模式 / 目录式升级时严禁覆盖或删除的用户资产白名单
PROTECTED_USER_ENTRIES = frozenset({
    'floe_data',
    '.portable',
    'user_settings.json',
    'watchlist.py',
    'trading_records.py',
    'stock_names.json',
    '.task_status_cache.json',
    'data',
    'data_intraday',
    'stocks_filter',
    'backup',
    'log',
    'updates',
})

_SHA256_HEX_RE = re.compile(r'^[0-9a-fA-F]{64}$')
_SHA256SUM_LINE_RE = re.compile(r'^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$')

_RUNTIME_CTX = {
    'mode': 'web',
    'port': 3130,
    'dev_flag': False,
    'window_getter': None,
    'tray_getter': None,
}

_STATE_LOCK = threading.RLock()
_CANCEL_EVENT = threading.Event()
_JOB_CANCEL_EVENTS = {}
_UPDATE_STATE = {
    'job_id': '',
    'phase': 'idle',
    'progress': 0,
    'downloaded_bytes': 0,
    'total_bytes': 0,
    'speed_bps': 0.0,
    'eta_seconds': None,
    'source_label': '',
    'target_version': '',
    'target_tag': '',
    'asset_name': '',
    'strategy': '',
    'sha256_expected': '',
    'sha256_actual': '',
    'staged_info': None,
    'error': '',
    'can_retry': True,
    'updated_at': 0.0,
}


def register_runtime_context(
    mode: str = 'web',
    port: int = 3130,
    dev_flag: bool = False,
    window_getter=None,
    tray_getter=None,
) -> None:
    """记录当前宿主的运行模式（desktop / web）、监听端口与窗口引用，供更新重启恢复同模式。"""
    clean_mode = 'desktop' if str(mode or '').strip().lower() == 'desktop' else 'web'
    try:
        clean_port = int(port)
    except (TypeError, ValueError):
        clean_port = 3130
    with _STATE_LOCK:
        _RUNTIME_CTX['mode'] = clean_mode
        _RUNTIME_CTX['port'] = clean_port
        _RUNTIME_CTX['dev_flag'] = bool(dev_flag)
        _RUNTIME_CTX['window_getter'] = window_getter
        _RUNTIME_CTX['tray_getter'] = tray_getter


def get_runtime_context() -> dict:
    """返回当前注册的宿主运行上下文副本。"""
    with _STATE_LOCK:
        return dict(_RUNTIME_CTX)


def parse_semver(ver_str: str) -> tuple:
    """解析语义化版本号为三元组用于大小比较。"""
    cleaned = str(ver_str or '').strip().lstrip('vV')
    nums = [int(x) for x in re.findall(r'\d+', cleaned)[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _is_rosetta_translated() -> bool:
    """在 macOS 冻结态下若当前 x86_64 进程运行在 Apple Silicon Rosetta 2 转译层中，返回 True。"""
    if sys.platform != 'darwin' or not app_paths.is_frozen():
        return False
    try:
        res = subprocess.run(
            ['sysctl', '-n', 'sysctl.proc_translated'],
            capture_output=True, text=True, timeout=1.5,
        )
        return res.returncode == 0 and (res.stdout or '').strip() == '1'
    except Exception:
        return False


def classify_client_arch() -> str:
    """识别当前客户端真实的 CPU 目标架构（arm64 / x64 / x86）。"""
    mach = (platform.machine() or '').strip().lower()
    if os.name == 'nt':
        wow_arch = (os.environ.get('PROCESSOR_ARCHITEW6432') or '').strip().upper()
        if wow_arch == 'ARM64':
            return 'arm64'
        if wow_arch == 'AMD64':
            return 'x64'
    if mach in ('arm64', 'aarch64') or mach.startswith('armv8'):
        return 'arm64'
    if mach in ('x86_64', 'amd64', 'x64'):
        if _is_rosetta_translated():
            return 'arm64'
        return 'x64'
    if mach in ('i386', 'i686', 'x86', 'ia32'):
        return 'x86'
    return 'x64'


def _detect_arch_tag() -> str:
    return classify_client_arch()


def _detect_os_family() -> str:
    if sys.platform == 'darwin':
        return 'darwin'
    if os.name == 'nt' or sys.platform.startswith('win'):
        return 'nt'
    return 'linux'


def extract_asset_arch(filename: str) -> str:
    """按文件名分隔符边界解析安装包目标架构（universal / arm64 / x64 / x86 / ''）。"""
    low = os.path.basename(str(filename or '')).strip().lower()
    if not low:
        return ''
    tokens = [t for t in re.split(r'[-_.]+', low) if t]
    if 'universal' in tokens:
        return 'universal'
    if any(t in ('arm64', 'aarch64') for t in tokens):
        return 'arm64'
    if any(t in ('x64', 'amd64', 'intel') for t in tokens) or 'x86_64' in low:
        return 'x64'
    if any(t in ('ia32', 'i386', 'i686', 'x86', 'win32') for t in tokens):
        return 'x86'
    return ''


def is_asset_arch_compatible(os_family: str, client_arch: str, asset_arch: str) -> tuple:
    """判断安装包架构与当前客户端是否兼容，返回 (compatible, arch_bonus)。不兼容直接硬拒绝。"""
    c_arch = (client_arch or 'x64').lower()
    a_arch = (asset_arch or '').lower()

    if c_arch == 'x86':
        if a_arch == 'x86':
            return True, 15
        return False, -999

    if os_family == 'darwin':
        if c_arch == 'arm64':
            if a_arch == 'arm64':
                return True, 15
            if a_arch == 'universal':
                return True, 10
            return False, -999
        if c_arch == 'x64':
            if a_arch == 'x64':
                return True, 15
            if a_arch == 'universal':
                return True, 10
            return False, -999
        return False, -999

    if os_family == 'nt':
        if c_arch == 'x64':
            if a_arch == 'x64':
                return True, 15
            if a_arch == '':
                return True, 2
            return False, -999
        if c_arch == 'arm64':
            if a_arch == 'arm64':
                return True, 15
            if a_arch == 'x64':
                return True, 6
            if a_arch == '':
                return True, 2
            return False, -999
        return False, -999

    # Linux 及其他类 Unix 系统
    if c_arch == 'arm64':
        if a_arch == 'arm64':
            return True, 15
        return False, -999
    if c_arch == 'x64':
        if a_arch == 'x64':
            return True, 15
        return False, -999
    return False, -999


def verify_executable_binary_arch(exe_path: str, os_family: str = None, client_arch: str = None) -> None:
    """
    校验解包后主可执行文件头的真实机器码 CPU 架构，防止错误架构或损坏二进制进入替换阶段。
    """
    fam = os_family or _detect_os_family()
    c_arch = (client_arch or classify_client_arch()).lower()
    with open(exe_path, 'rb') as fh:
        head = fh.read(4096)
    if len(head) < 4:
        raise RuntimeError(f'可执行文件损坏或过小：{os.path.basename(exe_path)}')

    if fam == 'darwin':
        if len(head) < 12:
            raise RuntimeError('macOS Mach-O 文件头长度不足')
        magic_le = struct.unpack_from('<I', head, 0)[0]
        magic_be = struct.unpack_from('>I', head, 0)[0]
        cpu_arches = set()
        if magic_le == 0xFEEDFACF:  # MH_MAGIC_64 (little-endian)
            cputype = struct.unpack_from('<I', head, 4)[0]
            if cputype == 0x0100000C:
                cpu_arches.add('arm64')
            elif cputype == 0x01000007:
                cpu_arches.add('x64')
        elif magic_be in (0xCAFEBABE, 0xCAFEBABF):  # FAT_MAGIC / FAT_MAGIC_64
            nfat = struct.unpack_from('>I', head, 4)[0]
            stride = 20 if magic_be == 0xCAFEBABE else 32
            for idx in range(min(nfat, 16)):
                off = 8 + idx * stride
                if off + 4 > len(head):
                    break
                cputype = struct.unpack_from('>I', head, off)[0]
                if cputype == 0x0100000C:
                    cpu_arches.add('arm64')
                elif cputype == 0x01000007:
                    cpu_arches.add('x64')
        else:
            raise RuntimeError(f'非有效的 macOS Mach-O 可执行文件：{os.path.basename(exe_path)}')

        if c_arch not in cpu_arches:
            raise RuntimeError(
                f'安装包二进制 CPU 架构不匹配：本机为 {c_arch}，安装包仅包含 {sorted(cpu_arches) or "未知"}'
            )
        return

    if fam == 'nt':
        if head[:2] != b'MZ' or len(head) < 0x40:
            raise RuntimeError(f'非有效的 Windows PE 可执行文件：{os.path.basename(exe_path)}')
        pe_off = struct.unpack_from('<I', head, 0x3C)[0]
        if pe_off + 6 > len(head) or head[pe_off:pe_off + 4] != b'PE\x00\x00':
            raise RuntimeError(f'Windows PE 签名损坏：{os.path.basename(exe_path)}')
        machine = struct.unpack_from('<H', head, pe_off + 4)[0]
        pe_map = {0x8664: 'x64', 0xAA64: 'arm64', 0x014C: 'x86'}
        bin_arch = pe_map.get(machine, '')
        allowed = {'x64': {'x64'}, 'arm64': {'arm64', 'x64'}, 'x86': {'x86'}}.get(c_arch, {c_arch})
        if bin_arch not in allowed:
            raise RuntimeError(
                f'Windows 安装包 CPU 架构不匹配：本机为 {c_arch}，安装包为 {bin_arch or hex(machine)}'
            )
        return

    # Linux ELF
    if head[:4] != b'\x7fELF' or len(head) < 20:
        raise RuntimeError(f'非有效的 Linux ELF 可执行文件：{os.path.basename(exe_path)}')
    ei_data = head[5]
    endian = '>' if ei_data == 2 else '<'
    e_machine = struct.unpack_from(endian + 'H', head, 18)[0]
    elf_map = {0x003E: 'x64', 0x00B7: 'arm64', 0x0003: 'x86'}
    bin_arch = elf_map.get(e_machine, '')
    if bin_arch != c_arch:
        raise RuntimeError(
            f'Linux 安装包 CPU 架构不匹配：本机为 {c_arch}，安装包为 {bin_arch or hex(e_machine)}'
        )


def _detect_channel_internal() -> str:
    explicit = os.environ.get('FLOE_INSTALL_CHANNEL', '').strip().lower()
    if explicit in ('homebrew', 'npm', 'app_bundle', 'source'):
        return explicit
    exe_lower = os.path.abspath(sys.executable or '').lower()
    if 'homebrew' in exe_lower or 'cellar' in exe_lower or 'caskroom' in exe_lower:
        return 'homebrew'
    if 'node_modules' in exe_lower or os.environ.get('FLOE_NPM_WRAPPER') == '1':
        return 'npm'
    if app_paths.is_frozen():
        return 'app_bundle'
    return 'source'


def get_npm_cache_base() -> str:
    """返回与 packaging/npm/lib/installer.js 对齐的跨平台 npm 缓存根目录。"""
    home = os.path.expanduser('~')
    if sys.platform == 'darwin':
        return os.path.join(home, 'Library', 'Caches', 'Floe')
    if os.name == 'nt':
        local_app = os.environ.get('LOCALAPPDATA') or os.path.join(home, 'AppData', 'Local')
        return os.path.join(local_app, 'Floe', 'Cache')
    xdg_cache = os.environ.get('XDG_CACHE_HOME') or os.path.join(home, '.cache')
    return os.path.join(xdg_cache, 'floe')


def _is_dir_writable(dir_path: str) -> bool:
    if not dir_path or not os.path.isdir(dir_path):
        return False
    probe = os.path.join(dir_path, f'.floe_upd_probe_{os.getpid()}_{uuid.uuid4().hex[:6]}')
    try:
        with open(probe, 'w', encoding='utf-8') as fh:
            fh.write('1')
        os.remove(probe)
        return True
    except OSError:
        return False


def _resolve_macos_app_bundle(exe_path: str) -> str:
    norm = os.path.abspath(exe_path or '').replace('\\', '/')
    marker = '.app/Contents/'
    idx = norm.find(marker)
    if idx != -1:
        return norm[:idx + 4]
    return ''


def _probe_git_source_status(bundle_dir: str) -> dict:
    """检查源码态仓库是否具备安全 git pull 原地升级条件（存在有效 remote 且无本地脏改动）。"""
    git_dir = os.path.join(bundle_dir, '.git')
    if not os.path.isdir(git_dir):
        return {
            'can_pull': False,
            'reason_zh': '当前为纯源码目录（非 Git 克隆且未打包），请前往 GitHub Releases 手动下载或覆盖新版本。',
            'reason_en': 'Running from plain source directory without .git metadata; please download from GitHub Releases.',
        }
    git_bin = shutil.which('git')
    if not git_bin:
        return {
            'can_pull': False,
            'reason_zh': '本机未检测到 git 命令，无法执行源码拉取更新。',
            'reason_en': 'git executable not found on PATH; cannot perform source pull update.',
        }
    try:
        rem = subprocess.run(
            [git_bin, '-C', bundle_dir, 'remote', 'get-url', 'origin'],
            capture_output=True, text=True, timeout=3.0,
        )
        remote_url = (rem.stdout or '').strip()
        if rem.returncode != 0 or not remote_url:
            return {
                'can_pull': False,
                'reason_zh': '当前本地源码仓库未配置 origin 远程地址（开发保护模式），请通过同步流程更新，或手动前往发布页下载桌面安装包。',
                'reason_en': 'Local source repository has no origin remote (dev-protected mode); skipping automatic git pull.',
            }
        if 'floe' not in remote_url.lower():
            return {
                'can_pull': False,
                'reason_zh': f'当前仓库 origin ({remote_url}) 非官方 Floe 仓库，已保护源码不被覆盖。',
                'reason_en': f'Origin remote ({remote_url}) does not match Floe repository; source pull blocked.',
            }
        st = subprocess.run(
            [git_bin, '-C', bundle_dir, 'status', '--porcelain', '--untracked-files=no'],
            capture_output=True, text=True, timeout=3.0,
        )
        if st.returncode != 0 or (st.stdout or '').strip():
            return {
                'can_pull': False,
                'reason_zh': '检测到当前源码目录存在未提交的本地代码修改，为防止覆盖您的改动，已阻止一键 git pull。',
                'reason_en': 'Uncommitted local source modifications detected; automatic git pull disabled to protect your work.',
            }
        return {'can_pull': True, 'remote_url': remote_url, 'reason_zh': '', 'reason_en': ''}
    except Exception as exc:
        return {
            'can_pull': False,
            'reason_zh': f'Git 仓库状态检查失败：{exc}',
            'reason_en': f'Failed to inspect git repository state: {exc}',
        }


def detect_runtime_target(channel: str = None) -> dict:
    """识别当前平台、分发渠道与可执行应用内自更新目标信息。"""
    resolved_channel = channel or _detect_channel_internal()
    arch = _detect_arch_tag()
    plat = sys.platform
    exe_path = os.path.abspath(sys.executable or '')

    if resolved_channel == 'npm':
        return {
            'strategy': 'npm_cache',
            'channel': 'npm',
            'platform': plat,
            'arch': arch,
            'can_in_app_update': True,
            'target_path': get_npm_cache_base(),
            'blocked_reason_zh': '',
            'blocked_reason_en': '',
        }

    if app_paths.is_frozen():
        if plat == 'darwin':
            app_bundle = _resolve_macos_app_bundle(exe_path)
            if app_bundle:
                target_app = app_bundle
                redirected = False
                if app_bundle.startswith('/Volumes/') or '/AppTranslocation/' in app_bundle:
                    redirected = True
                    apps_global = '/Applications/Floe.app'
                    apps_user = os.path.join(os.path.expanduser('~'), 'Applications', 'Floe.app')
                    if _is_dir_writable('/Applications') or os.path.isdir(apps_global):
                        target_app = apps_global
                    else:
                        target_app = apps_user
                return {
                    'strategy': 'macos_dmg',
                    'channel': resolved_channel,
                    'platform': plat,
                    'arch': arch,
                    'can_in_app_update': True,
                    'target_path': target_app,
                    'current_app_path': app_bundle,
                    'redirected_from_readonly': redirected,
                    'blocked_reason_zh': '',
                    'blocked_reason_en': '',
                }
            return {
                'strategy': 'macos_tar',
                'channel': resolved_channel,
                'platform': plat,
                'arch': arch,
                'can_in_app_update': True,
                'target_path': os.path.dirname(exe_path),
                'blocked_reason_zh': '',
                'blocked_reason_en': '',
            }

        if os.name == 'nt':
            return {
                'strategy': 'windows_zip',
                'channel': resolved_channel,
                'platform': plat,
                'arch': arch,
                'can_in_app_update': True,
                'target_path': os.path.dirname(exe_path),
                'blocked_reason_zh': '',
                'blocked_reason_en': '',
            }

        appimage_path = os.environ.get('APPIMAGE', '').strip()
        if appimage_path:
            return {
                'strategy': 'linux_appimage',
                'channel': resolved_channel,
                'platform': plat,
                'arch': arch,
                'can_in_app_update': True,
                'target_path': os.path.abspath(appimage_path),
                'blocked_reason_zh': '',
                'blocked_reason_en': '',
            }
        return {
            'strategy': 'linux_tar',
            'channel': resolved_channel,
            'platform': plat,
            'arch': arch,
            'can_in_app_update': True,
            'target_path': os.path.dirname(exe_path),
            'blocked_reason_zh': '',
            'blocked_reason_en': '',
        }

    # 非冻结源码运行态：检查是否为可安全 ff-only 拉取的官方 Git 克隆
    bundle_dir = app_paths.get_bundle_dir()
    git_probe = _probe_git_source_status(bundle_dir)
    if git_probe['can_pull']:
        return {
            'strategy': 'git_pull',
            'channel': 'source',
            'platform': plat,
            'arch': arch,
            'can_in_app_update': True,
            'target_path': bundle_dir,
            'blocked_reason_zh': '',
            'blocked_reason_en': '',
        }

    return {
        'strategy': 'source_protected',
        'channel': 'source',
        'platform': plat,
        'arch': arch,
        'can_in_app_update': False,
        'target_path': bundle_dir,
        'blocked_reason_zh': git_probe['reason_zh'],
        'blocked_reason_en': git_probe['reason_en'],
    }


def match_asset_for_strategy(assets: list, strategy: str, arch: str = None, os_family: str = None) -> dict:
    """根据运行态自更新策略，从 Release assets 中严格匹配兼容本机 OS 与 CPU 架构的安装包资产。"""
    resolved_arch = (arch or _detect_arch_tag()).lower()
    fam = os_family or (
        'darwin' if strategy in ('macos_dmg', 'macos_tar') else (
            'nt' if strategy == 'windows_zip' else (
                'linux' if strategy in ('linux_appimage', 'linux_tar') else _detect_os_family()
            )
        )
    )

    scored = []
    for item in (assets or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get('name') or '').strip()
        low = name.lower()
        url = str(item.get('browser_download_url') or '').strip()
        if not name or not url or low.endswith(('.txt', '.sha256', '.sig', '.blockmap')):
            continue

        asset_arch = extract_asset_arch(name)
        fmt_score = 0

        if strategy == 'macos_dmg':
            if low.endswith('.dmg'):
                fmt_score = 20
        elif strategy == 'macos_tar' or (strategy == 'npm_cache' and fam == 'darwin'):
            if any(k in low for k in ('macos', 'darwin', 'mac')) and low.endswith('.tar.gz'):
                fmt_score = 20
        elif strategy == 'windows_zip' or (strategy == 'npm_cache' and fam == 'nt'):
            if any(k in low for k in ('win', 'windows')) and low.endswith('.zip'):
                fmt_score = 20
        elif strategy == 'linux_appimage':
            if low.endswith('.appimage'):
                fmt_score = 25
        elif strategy == 'linux_tar' or (strategy == 'npm_cache' and fam == 'linux'):
            if 'linux' in low and low.endswith('.tar.gz'):
                fmt_score = 20
        else:
            # source_protected / git_pull 仅作手动下载推荐展示
            if fam == 'darwin' and low.endswith('.dmg'):
                fmt_score = 15
            elif fam == 'nt' and any(k in low for k in ('win', 'windows')) and low.endswith(('.zip', '.exe', '.msi')):
                fmt_score = 18 if low.endswith('.zip') else 15
            elif fam == 'linux' and low.endswith('.appimage'):
                fmt_score = 18
            elif fam == 'linux' and 'linux' in low and low.endswith('.tar.gz'):
                fmt_score = 12

        if fmt_score <= 0:
            continue

        compatible, arch_bonus = is_asset_arch_compatible(fam, resolved_arch, asset_arch)
        if not compatible:
            continue

        total_score = fmt_score + arch_bonus
        size_bytes = int(item.get('size') or 0)
        scored.append((total_score, {
            'name': name,
            'url': url,
            'size': size_bytes,
            'size_mb': round(size_bytes / (1024 * 1024), 1),
            'digest': str(item.get('digest') or '').strip(),
            'arch': asset_arch,
        }))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1] if scored else None


def parse_sha256sums_text(text: str, target_filename: str) -> str:
    """从 SHA256SUMS.txt 文本中提取精确匹配文件名的 64 位 SHA256 哈希值。"""
    target_base = os.path.basename(str(target_filename or '').strip())
    if not target_base:
        return ''
    for line in str(text or '').splitlines():
        m = _SHA256SUM_LINE_RE.match(line)
        if not m:
            continue
        digest, fname = m.group(1).lower(), os.path.basename(m.group(2).strip())
        if fname == target_base and _SHA256_HEX_RE.match(digest):
            return digest
    return ''


def _parse_cask_sha256(rb_text: str, expected_version: str, arch: str) -> str:
    """从 Homebrew Cask floe.rb 中提取与版本号及架构严格匹配的官方 SHA256。"""
    ver_m = re.search(r'version\s+["\']([^"\']+)["\']', rb_text)
    if not ver_m or ver_m.group(1).strip().lstrip('vV') != str(expected_version).strip().lstrip('vV'):
        return ''
    key = 'arm' if arch == 'arm64' else 'intel'
    m = re.search(rf'\b{key}:\s*["\']([0-9a-fA-F]{{64}})["\']', rb_text)
    return m.group(1).lower() if m else ''


def _build_mirror_url(mirror_prefix: str, raw_url: str) -> str:
    prefix = str(mirror_prefix or '').strip()
    if not prefix:
        return raw_url
    return prefix.rstrip('/') + '/' + raw_url.lstrip('/')


def _fetch_text_via_url(url: str, timeout: float = 6.0, use_proxy_helper: bool = True) -> str:
    req = urllib.request.Request(
        url,
        headers={'User-Agent': f'{version.APP_NAME}/{version.APP_VERSION}'},
    )
    if use_proxy_helper:
        with net_guard.urlopen_with_optional_proxy(req, timeout=timeout) as resp:
            return resp.read().decode('utf-8', errors='replace')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return resp.read().decode('utf-8', errors='replace')


def resolve_expected_sha256(release: dict, asset: dict, tag: str, custom_mirror: str = '') -> tuple:
    """
    获取目标安装包的权威期望 SHA256 哈希值，返回 (sha256_hex, source_desc)。
    规则：
    1. 优先读取 GitHub Releases API asset.digest（sha256:...）；
    2. 次选官方 SHA256SUMS.txt（经 net_guard 直连或局部系统代理）；
    3. 国内无代理环境回退：
       - macOS .dmg 可由 jsDelivr CDN 上对应版本的 Cask 文件读取；
       - 从两个独立镜像源拉取 SHA256SUMS.txt，仅当两者一致才采信（防单镜像篡改）。
    """
    asset_name = str((asset or {}).get('name') or '').strip()
    raw_digest = str((asset or {}).get('digest') or '').strip()
    if raw_digest.lower().startswith('sha256:'):
        cand = raw_digest.split(':', 1)[1].strip().lower()
        if _SHA256_HEX_RE.match(cand):
            return cand, 'GitHub Release API digest'

    clean_tag = str(tag or '').strip()
    sums_url = ''
    for item in (release.get('assets') or []):
        if str(item.get('name') or '').strip() == 'SHA256SUMS.txt':
            sums_url = str(item.get('browser_download_url') or '').strip()
            break
    if not sums_url and clean_tag:
        sums_url = f'https://github.com/{version.GITHUB_REPO}/releases/download/{clean_tag}/SHA256SUMS.txt'

    if sums_url:
        try:
            txt = _fetch_text_via_url(sums_url, timeout=6.0, use_proxy_helper=True)
            parsed = parse_sha256sums_text(txt, asset_name)
            if parsed:
                return parsed, 'GitHub Official SHA256SUMS.txt'
        except Exception:
            pass

    clean_ver = clean_tag.lstrip('vV')
    if asset_name.lower().endswith('.dmg'):
        arch = 'arm64' if 'arm64' in asset_name.lower() else 'x64'
        for cdn_url in _DOMESTIC_CASK_CDNS:
            try:
                rb_txt = _fetch_text_via_url(cdn_url, timeout=4.0, use_proxy_helper=False)
                cask_sha = _parse_cask_sha256(rb_txt, clean_ver, arch)
                if cask_sha:
                    return cask_sha, 'Official Repo Cask CDN'
            except Exception:
                continue

    if sums_url:
        mirror_pool = []
        if custom_mirror:
            mirror_pool.append(custom_mirror)
        for m in _DOMESTIC_DOWNLOAD_MIRRORS:
            if m not in mirror_pool:
                mirror_pool.append(m)

        observed = []
        for m_prefix in mirror_pool:
            m_url = _build_mirror_url(m_prefix, sums_url)
            try:
                txt = _fetch_text_via_url(m_url, timeout=5.0, use_proxy_helper=False)
                parsed = parse_sha256sums_text(txt, asset_name)
                if parsed:
                    observed.append((m_prefix, parsed))
            except Exception:
                continue

        # 两个以上独立镜像源返回完全一致的 SHA256 才采信，不允许单自定义镜像自证
        if len(observed) >= 2:
            counts = {}
            for _, hval in observed:
                counts[hval] = counts.get(hval, 0) + 1
            for hval, cnt in counts.items():
                if cnt >= 2:
                    return hval, 'Dual-Mirror Cross-Verified SHA256SUMS.txt'

    return '', ''


def _get_updates_root() -> str:
    root = os.path.join(app_paths.get_user_data_dir(), 'updates')
    os.makedirs(root, exist_ok=True)
    return root


def _cleanup_old_updates(keep_job_id: str = '') -> None:
    updates_root = os.path.join(app_paths.get_user_data_dir(), 'updates')
    if not os.path.isdir(updates_root):
        return
    for entry in os.listdir(updates_root):
        if keep_job_id and keep_job_id in entry:
            continue
        full = os.path.join(updates_root, entry)
        try:
            if os.path.isdir(full):
                shutil.rmtree(full, ignore_errors=True)
            else:
                os.remove(full)
        except OSError:
            pass


def _get_job_cancel_event(job_id: str) -> threading.Event:
    with _STATE_LOCK:
        ev = _JOB_CANCEL_EVENTS.get(job_id)
        if ev is None:
            ev = threading.Event()
            _JOB_CANCEL_EVENTS[job_id] = ev
        return ev


def _is_job_cancelled(job_id: str = '') -> bool:
    if _CANCEL_EVENT.is_set():
        return True
    if job_id:
        with _STATE_LOCK:
            ev = _JOB_CANCEL_EVENTS.get(job_id)
        if ev is not None and ev.is_set():
            return True
    return False


def _update_state(*, expected_job_id: str = '', **kwargs) -> None:
    with _STATE_LOCK:
        if expected_job_id and _UPDATE_STATE.get('job_id') != expected_job_id:
            return
        _UPDATE_STATE.update(kwargs)
        _UPDATE_STATE['updated_at'] = time.time()


def get_update_status() -> dict:
    """获取当前应用内更新任务的状态快照。"""
    with _STATE_LOCK:
        return dict(_UPDATE_STATE)


def cancel_update_download() -> dict:
    """取消正在进行的下载任务并清理临时分片文件。"""
    _CANCEL_EVENT.set()
    with _STATE_LOCK:
        cur_job = str(_UPDATE_STATE.get('job_id') or '')
        if cur_job and cur_job in _JOB_CANCEL_EVENTS:
            _JOB_CANCEL_EVENTS[cur_job].set()
        for ev in _JOB_CANCEL_EVENTS.values():
            ev.set()
        cur_phase = _UPDATE_STATE.get('phase')
        if cur_phase in ('downloading', 'verifying', 'extracting'):
            _UPDATE_STATE['phase'] = 'cancelled'
            _UPDATE_STATE['error'] = '已取消更新下载'
            _UPDATE_STATE['updated_at'] = time.time()
        snap = dict(_UPDATE_STATE)
    return snap


class _DownloadCancelledError(Exception):
    pass


class _SlowDownloadError(Exception):
    pass


def _stream_download_single_source(
    url: str,
    dest_part_path: str,
    expected_size: int,
    use_proxy_helper: bool,
    enforce_speed_guard: bool,
    source_label: str,
    job_id: str = '',
) -> tuple:
    """流式下载单个候选源并实时计算 SHA256 与进度，返回 (sha256_hex, downloaded_bytes)。"""
    app_paths.ensure_ssl_certificates()
    req = urllib.request.Request(
        url,
        headers={'User-Agent': f'{version.APP_NAME}/{version.APP_VERSION}'},
    )
    if os.path.exists(dest_part_path):
        try:
            os.remove(dest_part_path)
        except OSError:
            pass

    def _open_stream():
        if use_proxy_helper:
            return net_guard.urlopen_with_optional_proxy(req, timeout=10.0)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(req, timeout=12.0)

    hasher = hashlib.sha256()
    downloaded = 0
    started = time.monotonic()
    last_tick = started
    last_bytes = 0

    with _open_stream() as resp:
        hdr_len = 0
        try:
            hdr_len = int(resp.headers.get('Content-Length') or 0)
        except (TypeError, ValueError):
            hdr_len = 0
        total_bytes = hdr_len or int(expected_size or 0)

        with open(dest_part_path, 'wb') as out_fh:
            while True:
                if _is_job_cancelled(job_id):
                    raise _DownloadCancelledError('用户取消下载')
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_fh.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)

                now = time.monotonic()
                elapsed = now - started
                if enforce_speed_guard and elapsed >= 6.0:
                    avg_bps = downloaded / max(elapsed, 0.001)
                    if avg_bps < 25 * 1024 and (total_bytes <= 0 or downloaded < total_bytes):
                        raise _SlowDownloadError(f'官方直连速度过慢 ({avg_bps / 1024:.1f} KB/s)，自动切换加速镜像')

                dt = now - last_tick
                if dt >= 0.25 or (total_bytes > 0 and downloaded >= total_bytes):
                    inst_bps = (downloaded - last_bytes) / max(dt, 0.001)
                    avg_bps = downloaded / max(elapsed, 0.001)
                    smooth_bps = inst_bps * 0.6 + avg_bps * 0.4
                    eta = int((total_bytes - downloaded) / smooth_bps) if (total_bytes > downloaded and smooth_bps > 100) else None
                    pct = min(99, int(downloaded * 100 / total_bytes)) if total_bytes > 0 else 0
                    _update_state(
                        expected_job_id=job_id,
                        progress=pct,
                        downloaded_bytes=downloaded,
                        total_bytes=total_bytes,
                        speed_bps=round(smooth_bps, 1),
                        eta_seconds=eta,
                        source_label=source_label,
                    )
                    last_tick = now
                    last_bytes = downloaded

    return hasher.hexdigest().lower(), downloaded


def validate_safe_archive_member(dest_dir: str, member_path: str) -> str:
    """校验归档成员路径不存在绝对路径或 .. 穿越，返回目标绝对路径。"""
    clean = str(member_path or '').replace('\\', '/')
    if not clean or clean.startswith('/') or re.match(r'^[A-Za-z]:', clean):
        raise ValueError(f'归档包含非法绝对路径成员：{member_path}')
    parts = [p for p in clean.split('/') if p not in ('', '.')]
    if any(p == '..' for p in parts):
        raise ValueError(f'归档包含路径穿越成员：{member_path}')
    real_root = os.path.realpath(dest_dir)
    target = os.path.realpath(os.path.join(real_root, *parts))
    if target != real_root and not target.startswith(real_root + os.sep):
        raise ValueError(f'归档成员试图写出目标目录之外：{member_path}')
    return target


def safe_extract_zip(zip_path: str, dest_dir: str) -> None:
    """防 Zip-Slip 安全解压 .zip 文件。"""
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path, 'r') as zf:
        for info in zf.infolist():
            target = validate_safe_archive_member(dest_dir, info.filename)
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
                continue
            # 拒绝 symlink 类型的 zip 外部属性
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f'归档包含不受支持的符号链接：{info.filename}')
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, 'r') as src, open(target, 'wb') as dst:
                shutil.copyfileobj(src, dst, length=65536)


def safe_extract_tar_gz(tar_path: str, dest_dir: str) -> None:
    """防 Tar-Slip 安全解压 .tar.gz 文件（拒绝越界软链接/硬链接与路径穿越）。"""
    os.makedirs(dest_dir, exist_ok=True)
    real_root = os.path.realpath(dest_dir)
    with tarfile.open(tar_path, 'r:gz') as tf:
        for member in tf.getmembers():
            target = validate_safe_archive_member(dest_dir, member.name)
            if member.issym() or member.islnk():
                link_target = str(member.linkname or '').replace('\\', '/')
                if link_target.startswith('/'):
                    raise ValueError(f'归档包含绝对路径链接：{member.name} -> {member.linkname}')
                base_dir = real_root if member.islnk() else os.path.dirname(target)
                resolved_link = os.path.realpath(os.path.join(base_dir, link_target))
                if resolved_link != real_root and not resolved_link.startswith(real_root + os.sep):
                    raise ValueError(f'归档链接试图指向目标目录之外：{member.name} -> {member.linkname}')
                if member.issym():
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if os.path.lexists(target):
                        os.remove(target)
                    os.symlink(member.linkname, target)
                else:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    if os.path.lexists(target):
                        os.remove(target)
                    os.link(resolved_link, target)
                continue
            if member.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            if not member.isfile():
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            src_f = tf.extractfile(member)
            if src_f is None:
                continue
            with src_f, open(target, 'wb') as dst_f:
                shutil.copyfileobj(src_f, dst_f, length=65536)
            try:
                os.chmod(target, member.mode & 0o777)
            except OSError:
                pass


def _find_extracted_app_root(extract_dir: str, expected_exe_name: str) -> str:
    """定位解压目录中包含目标主可执行文件的根目录。"""
    direct = os.path.join(extract_dir, expected_exe_name)
    if os.path.isfile(direct):
        return extract_dir
    nested = os.path.join(extract_dir, 'Floe', expected_exe_name)
    if os.path.isfile(nested):
        return os.path.join(extract_dir, 'Floe')
    for root, _, files in os.walk(extract_dir):
        if expected_exe_name in files:
            return root
    raise RuntimeError(f'解压后的更新包中未找到主程序 {expected_exe_name}')


def _stage_downloaded_package(strategy: str, pkg_path: str, staged_dir: str, target_info: dict, target_ver: str) -> dict:
    """按平台策略安全解包或校验待替换产物，并复核真实可执行二进制文件头 CPU 架构。"""
    os.makedirs(staged_dir, exist_ok=True)
    client_arch = target_info.get('arch') or classify_client_arch()

    if strategy == 'macos_dmg':
        mnt_dir = os.path.join(staged_dir, 'mnt')
        staged_app = os.path.join(staged_dir, 'Floe.app')
        os.makedirs(mnt_dir, exist_ok=True)
        attached = False
        try:
            subprocess.run(
                ['hdiutil', 'attach', '-nobrowse', '-readonly', '-noverify', '-mountpoint', mnt_dir, pkg_path],
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
            attached = True
            src_app = os.path.join(mnt_dir, 'Floe.app')
            if not os.path.isdir(src_app):
                # 兜底扫描挂载点根层 .app
                cands = [os.path.join(mnt_dir, n) for n in os.listdir(mnt_dir) if n.endswith('.app')]
                if not cands:
                    raise RuntimeError('DMG 镜像中未找到 Floe.app')
                src_app = cands[0]
            bin_check = os.path.join(src_app, 'Contents', 'MacOS', 'floe')
            if not os.path.isfile(bin_check):
                raise RuntimeError('DMG 内的 Floe.app 缺少主执行文件 Contents/MacOS/floe')
            verify_executable_binary_arch(bin_check, os_family='darwin', client_arch=client_arch)
            subprocess.run(['ditto', src_app, staged_app], check=True, timeout=120)
        finally:
            if attached:
                subprocess.run(['hdiutil', 'detach', mnt_dir, '-force'], capture_output=True, timeout=20)
        subprocess.run(['xattr', '-cr', staged_app], capture_output=True, timeout=20)
        return {
            'strategy': strategy,
            'staged_app': staged_app,
            'target_app': target_info['target_path'],
        }

    if strategy == 'windows_zip':
        unpack_dir = os.path.join(staged_dir, 'unpacked')
        safe_extract_zip(pkg_path, unpack_dir)
        src_root = _find_extracted_app_root(unpack_dir, 'Floe.exe')
        verify_executable_binary_arch(os.path.join(src_root, 'Floe.exe'), os_family='nt', client_arch=client_arch)
        return {
            'strategy': strategy,
            'src_dir': src_root,
            'dst_dir': target_info['target_path'],
        }

    if strategy == 'linux_appimage':
        verify_executable_binary_arch(pkg_path, os_family='linux', client_arch=client_arch)
        staged_bin = os.path.join(staged_dir, os.path.basename(pkg_path))
        shutil.move(pkg_path, staged_bin)
        os.chmod(staged_bin, 0o755)
        return {
            'strategy': strategy,
            'staged_appimage': staged_bin,
            'target_appimage': target_info['target_path'],
        }

    if strategy in ('linux_tar', 'macos_tar'):
        unpack_dir = os.path.join(staged_dir, 'unpacked')
        safe_extract_tar_gz(pkg_path, unpack_dir)
        src_root = _find_extracted_app_root(unpack_dir, 'floe')
        exe_bin = os.path.join(src_root, 'floe')
        fam = 'darwin' if strategy == 'macos_tar' else 'linux'
        verify_executable_binary_arch(exe_bin, os_family=fam, client_arch=client_arch)
        os.chmod(exe_bin, 0o755)
        return {
            'strategy': strategy,
            'src_dir': src_root,
            'dst_dir': target_info['target_path'],
        }

    if strategy == 'npm_cache':
        cache_base = target_info['target_path']
        ver_dir = os.path.join(cache_base, f'v{target_ver}')
        tmp_extract = os.path.join(staged_dir, 'npm_unpacked')
        if pkg_path.lower().endswith('.zip'):
            safe_extract_zip(pkg_path, tmp_extract)
            exe_name = 'Floe.exe'
            fam = 'nt'
        else:
            safe_extract_tar_gz(pkg_path, tmp_extract)
            exe_name = 'floe'
            fam = target_info.get('platform') or _detect_os_family()
            fam = 'darwin' if fam == 'darwin' else 'linux'
        src_root = _find_extracted_app_root(tmp_extract, exe_name)
        verify_executable_binary_arch(os.path.join(src_root, exe_name), os_family=fam, client_arch=client_arch)
        target_floe_dir = os.path.join(ver_dir, 'Floe')
        if os.path.isdir(target_floe_dir):
            shutil.rmtree(target_floe_dir, ignore_errors=True)
        os.makedirs(ver_dir, exist_ok=True)
        shutil.move(src_root, target_floe_dir)
        new_exe = os.path.join(target_floe_dir, exe_name)
        if os.name != 'nt':
            os.chmod(new_exe, 0o755)
        # 原子写入 active_version.json 供 bin/floe.js / lib/installer.js 立即识别新版
        active_meta_path = os.path.join(cache_base, 'active_version.json')
        tmp_meta = f'{active_meta_path}.{uuid.uuid4().hex[:8]}.tmp'
        with open(tmp_meta, 'w', encoding='utf-8') as fh:
            json.dump({
                'version': target_ver,
                'exe_path': new_exe,
                'updated_at': datetime.now().isoformat(timespec='seconds'),
            }, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_meta, active_meta_path)
        return {
            'strategy': strategy,
            'new_exe': new_exe,
            'ver_dir': ver_dir,
            'target_version': target_ver,
        }

    raise RuntimeError(f'不支持的应用内解包策略：{strategy}')


def _read_version_from_file(version_py_path: str) -> str:
    with open(version_py_path, 'r', encoding='utf-8') as fh:
        tree = ast.parse(fh.read(), mode='exec')
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == 'APP_VERSION':
                val = ast.literal_eval(node.value)
                return str(val).strip()
    return ''


def _run_git_pull_job(job_id: str, target_info: dict, target_ver: str) -> None:
    bundle_dir = target_info['target_path']
    git_bin = shutil.which('git') or 'git'
    try:
        _update_state(
            expected_job_id=job_id,
            phase='downloading',
            progress=25,
            source_label='Git Official Origin',
        )
        subprocess.run([git_bin, '-C', bundle_dir, 'fetch', 'origin', 'main'], check=True, capture_output=True, text=True, timeout=45)
        if _is_job_cancelled(job_id):
            return
        _update_state(expected_job_id=job_id, phase='extracting', progress=75)
        subprocess.run([git_bin, '-C', bundle_dir, 'merge', '--ff-only', 'origin/main'], check=True, capture_output=True, text=True, timeout=30)
        new_ver = _read_version_from_file(os.path.join(bundle_dir, 'version.py')) or target_ver
        _update_state(
            expected_job_id=job_id,
            phase='ready_to_restart',
            progress=100,
            staged_info={
                'strategy': 'git_pull',
                'bundle_dir': bundle_dir,
                'target_version': new_ver,
            },
            error='',
        )
    except Exception as exc:
        _update_state(
            expected_job_id=job_id,
            phase='failed',
            error=f'源码仓库更新失败：{exc}',
            can_retry=True,
        )


def start_update_job(release: dict, custom_mirror: str = '') -> dict:
    """启动后台更新下载、SHA256 校验与解包任务。"""
    target_info = detect_runtime_target()
    if not target_info.get('can_in_app_update'):
        return {
            'success': False,
            'code': 'IN_APP_UNSUPPORTED',
            'strategy': target_info.get('strategy'),
            'message': target_info.get('blocked_reason_zh') or '当前运行模式不支持应用内自动更新',
            'message_en': target_info.get('blocked_reason_en') or 'In-app update is unavailable for this install mode.',
        }

    latest_tag = str(release.get('tag_name') or '').strip()
    latest_ver = latest_tag.lstrip('vV')
    if not latest_ver:
        return {'success': False, 'message': '缺少目标版本号'}

    strategy = target_info['strategy']

    with _STATE_LOCK:
        if _UPDATE_STATE.get('phase') in ('downloading', 'verifying', 'extracting'):
            return {'success': True, 'already_running': True, 'job': dict(_UPDATE_STATE)}

        _CANCEL_EVENT.clear()
        job_id = uuid.uuid4().hex[:10]
        _JOB_CANCEL_EVENTS[job_id] = threading.Event()

        if strategy == 'git_pull':
            _UPDATE_STATE.update({
                'job_id': job_id,
                'phase': 'downloading',
                'progress': 10,
                'downloaded_bytes': 0,
                'total_bytes': 0,
                'speed_bps': 0.0,
                'eta_seconds': None,
                'source_label': 'Git Origin',
                'target_version': latest_ver,
                'target_tag': latest_tag or f'v{latest_ver}',
                'asset_name': 'git origin/main',
                'strategy': strategy,
                'sha256_expected': '',
                'sha256_actual': '',
                'staged_info': None,
                'error': '',
                'can_retry': True,
                'updated_at': time.time(),
            })
            t = threading.Thread(target=_run_git_pull_job, args=(job_id, target_info, latest_ver), daemon=True)
            t.start()
            return {'success': True, 'job': dict(_UPDATE_STATE)}

        asset = match_asset_for_strategy(release.get('assets') or [], strategy, target_info.get('arch'))
        if not asset or not asset.get('url'):
            return {
                'success': False,
                'code': 'ASSET_NOT_FOUND',
                'message': f'未在 Release {latest_tag} 中找到匹配当前系统 ({strategy}/{target_info.get("arch")}) 的安装包资产',
            }

        expected_size = int(asset.get('size') or 0)
        updates_root = _get_updates_root()
        usage = shutil.disk_usage(updates_root)
        min_required = max(expected_size * 3, 300 * 1024 * 1024)
        if usage.free < min_required:
            free_mb = int(usage.free / (1024 * 1024))
            req_mb = int(min_required / (1024 * 1024))
            return {
                'success': False,
                'code': 'INSUFFICIENT_DISK',
                'message': f'可用磁盘空间不足：剩余 {free_mb} MB，安全更新至少需要 {req_mb} MB',
            }

        _cleanup_old_updates(keep_job_id=job_id)

        _UPDATE_STATE.update({
            'job_id': job_id,
            'phase': 'downloading',
            'progress': 0,
            'downloaded_bytes': 0,
            'total_bytes': expected_size,
            'speed_bps': 0.0,
            'eta_seconds': None,
            'source_label': '正在校验官方 SHA256 指纹...',
            'target_version': latest_ver,
            'target_tag': latest_tag or f'v{latest_ver}',
            'asset_name': asset['name'],
            'strategy': strategy,
            'sha256_expected': '',
            'sha256_actual': '',
            'staged_info': None,
            'error': '',
            'can_retry': True,
            'updated_at': time.time(),
        })

    t = threading.Thread(
        target=_run_binary_update_job,
        args=(job_id, release, asset, target_info, latest_tag, latest_ver, custom_mirror),
        daemon=True,
        name=f'FloeUpdater-{job_id}',
    )
    t.start()
    return {'success': True, 'job': get_update_status()}


def _run_binary_update_job(
    job_id: str,
    release: dict,
    asset: dict,
    target_info: dict,
    latest_tag: str,
    latest_ver: str,
    custom_mirror: str,
) -> None:
    updates_root = _get_updates_root()
    job_dir = os.path.join(updates_root, f'job_{job_id}')
    os.makedirs(job_dir, exist_ok=True)
    part_path = os.path.join(job_dir, asset['name'] + '.part')
    pkg_path = os.path.join(job_dir, asset['name'])
    staged_dir = os.path.join(job_dir, 'staged')

    try:
        expected_sha, sha_src = resolve_expected_sha256(release, asset, latest_tag, custom_mirror=custom_mirror)
        if not expected_sha:
            raise RuntimeError('未能获取官方权威 SHA256 校验指纹，出于安全保护已中止应用内更新（可前往 GitHub Releases 手动下载）')

        _update_state(expected_job_id=job_id, sha256_expected=expected_sha, source_label=f'已获可信指纹 ({sha_src})')
        if _is_job_cancelled(job_id):
            raise _DownloadCancelledError('用户取消下载')

        raw_url = asset['url']
        candidates = []
        clean_custom = str(custom_mirror or os.environ.get('FLOE_GITHUB_MIRROR') or '').strip()
        if clean_custom:
            candidates.append((_build_mirror_url(clean_custom, raw_url), False, False, '自定义镜像 · SHA256 校验'))
        # 官方源优先：若有代理走代理隧道，否则直连并开启慢速检测
        has_live_proxy = bool(net_guard._resolve_live_http_proxy('https'))
        candidates.append((raw_url, True, not has_live_proxy, 'GitHub 官方源'))
        for m_prefix in _DOMESTIC_DOWNLOAD_MIRRORS:
            candidates.append((_build_mirror_url(m_prefix, raw_url), False, False, '国内加速镜像 · 强制 SHA256 校验'))

        actual_sha = ''
        last_err = None
        for cand_url, use_proxy, guard_speed, label in candidates:
            if _is_job_cancelled(job_id):
                raise _DownloadCancelledError('用户取消下载')
            _update_state(expected_job_id=job_id, source_label=label)
            try:
                actual_sha, dl_bytes = _stream_download_single_source(
                    cand_url,
                    part_path,
                    int(asset.get('size') or 0),
                    use_proxy_helper=use_proxy,
                    enforce_speed_guard=guard_speed,
                    source_label=label,
                    job_id=job_id,
                )
                break
            except _DownloadCancelledError:
                raise
            except Exception as exc:
                last_err = exc
                if os.path.exists(part_path):
                    try:
                        os.remove(part_path)
                    except OSError:
                        pass
                continue

        if not actual_sha:
            raise RuntimeError(f'所有更新下载源均不可达或中断：{last_err}')

        _update_state(expected_job_id=job_id, phase='verifying', progress=100, sha256_actual=actual_sha)
        if actual_sha.lower() != expected_sha.lower():
            if os.path.exists(part_path):
                os.remove(part_path)
            raise RuntimeError(
                f'安装包 SHA256 安全校验未通过（期望 {expected_sha[:12]}...，实际 {actual_sha[:12]}...），已自动清除损坏文件'
            )

        os.replace(part_path, pkg_path)
        _update_state(expected_job_id=job_id, phase='extracting', progress=100)
        staged_info = _stage_downloaded_package(
            target_info['strategy'],
            pkg_path,
            staged_dir,
            target_info,
            latest_ver,
        )
        # 归档解包完成后清理原始下载包节省磁盘
        if os.path.exists(pkg_path):
            try:
                os.remove(pkg_path)
            except OSError:
                pass

        _update_state(
            expected_job_id=job_id,
            phase='ready_to_restart',
            progress=100,
            staged_info=staged_info,
            error='',
        )
    except _DownloadCancelledError:
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass
        _update_state(expected_job_id=job_id, phase='cancelled', error='已取消更新下载')
    except Exception as exc:
        for p in (part_path, pkg_path):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        _update_state(
            expected_job_id=job_id,
            phase='failed',
            error=str(exc),
            can_retry=True,
        )


def build_clean_relaunch_env(base_env: dict = None) -> dict:
    """剥离当前 PyInstaller/子进程防重入环境变量，确保新版本能干净启动主窗口/服务。"""
    env = dict(os.environ if base_env is None else base_env)
    for key in (
        'FLOE_SUBPROCESS',
        '_MEIPASS2',
        'PYTHONPATH',
        'PYTHONHOME',
        'DYLD_LIBRARY_PATH',
        'LD_LIBRARY_PATH',
        'TCL_LIBRARY',
        'TK_LIBRARY',
        '_GP_ANA_ACTUAL_PORT',
        'APPIMAGE',
        'APPDIR',
        'OWD',
    ):
        env.pop(key, None)
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return env


def generate_windows_update_script(script_path: str) -> str:
    """生成带 UTF-8 BOM 的 Windows 独立更新替换脚本，确保中文路径零乱码且严守便携数据白名单。"""
    protected_ps = ', '.join(f"'{name}'" for name in sorted(PROTECTED_USER_ENTRIES))
    content = f"""# Floe Windows Atomic Self-Updater (UTF-8 with BOM)
$ErrorActionPreference = 'Stop'

$oldPid = [int]$env:FLOE_OLD_PID
$srcDir = $env:FLOE_SRC_DIR
$dstDir = $env:FLOE_DST_DIR
$relaunchMode = $env:FLOE_RELAUNCH_MODE
$relaunchPort = $env:FLOE_RELAUNCH_PORT
$updatesJobDir = $env:FLOE_JOB_DIR
$elevatedFlag = $env:FLOE_ELEVATED
$protectedLower = @({protected_ps})

function Test-DirWritable([string]$dirPath) {{
    try {{
        $probe = Join-Path $dirPath (".floe_probe_" + [Guid]::NewGuid().ToString("N"))
        [IO.File]::WriteAllText($probe, "ok")
        Remove-Item -LiteralPath $probe -Force -ErrorAction SilentlyContinue
        return $true
    }} catch {{
        return $false
    }}
}}

function Wait-FloeExit([int]$targetPid, [string]$targetDir) {{
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline) {{
        $alive = $false
        if ($targetPid -gt 0) {{
            try {{
                $p = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
                if ($null -ne $p -and -not $p.HasExited) {{ $alive = $true }}
            }} catch {{}}
        }}
        if (-not $alive) {{
            try {{
                $exeMatch = Join-Path $targetDir "Floe.exe"
                $procs = Get-Process -Name "Floe" -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -eq $exeMatch }}
                if ($procs) {{ $alive = $true }}
            }} catch {{}}
        }}
        if (-not $alive) {{ return }}
        Start-Sleep -Milliseconds 300
    }}
    try {{
        Get-Process -Id $targetPid -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    }} catch {{}}
    Start-Sleep -Milliseconds 600
}}

Wait-FloeExit -targetPid $oldPid -targetDir $dstDir

if (-not (Test-DirWritable $dstDir)) {{
    if ($elevatedFlag -ne '1') {{
        $env:FLOE_ELEVATED = '1'
        Start-Process -FilePath "powershell.exe" -ArgumentList @(
            "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", $PSCommandPath
        ) -Verb RunAs
        exit 0
    }}
    throw "No write permission to $dstDir"
}}

$backupDir = Join-Path $dstDir (".floe_update_bak_" + $PID)
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

$movedToBackup = @()
$copiedEntries = @()

try {{
    foreach ($item in Get-ChildItem -LiteralPath $dstDir -Force) {{
        if ($item.Name -eq $backupDir -or $item.Name.StartsWith('.floe_update_bak_')) {{ continue }}
        if ($protectedLower -contains $item.Name.ToLowerInvariant()) {{ continue }}
        $destBak = Join-Path $backupDir $item.Name
        for ($try = 0; $try -lt 10; $try++) {{
            try {{
                Move-Item -LiteralPath $item.FullName -Destination $destBak -Force
                $movedToBackup += $item.Name
                break
            }} catch {{
                if ($try -eq 9) {{ throw }}
                Start-Sleep -Milliseconds 350
            }}
        }}
    }}

    foreach ($srcItem in Get-ChildItem -LiteralPath $srcDir -Force) {{
        $dstPath = Join-Path $dstDir $srcItem.Name
        if (($protectedLower -contains $srcItem.Name.ToLowerInvariant()) -and (Test-Path -LiteralPath $dstPath)) {{
            continue
        }}
        Copy-Item -LiteralPath $srcItem.FullName -Destination $dstPath -Recurse -Force
        $copiedEntries += $srcItem.Name
    }}

    Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
}} catch {{
    foreach ($cName in $copiedEntries) {{
        Remove-Item -LiteralPath (Join-Path $dstDir $cName) -Recurse -Force -ErrorAction SilentlyContinue
    }}
    foreach ($bName in $movedToBackup) {{
        $bSrc = Join-Path $backupDir $bName
        $bDst = Join-Path $dstDir $bName
        if (Test-Path -LiteralPath $bSrc) {{
            Move-Item -LiteralPath $bSrc -Destination $bDst -Force -ErrorAction SilentlyContinue
        }}
    }}
    Remove-Item -LiteralPath $backupDir -Recurse -Force -ErrorAction SilentlyContinue
    throw
}}

if ($updatesJobDir -and (Test-Path -LiteralPath $updatesJobDir)) {{
    Remove-Item -LiteralPath $updatesJobDir -Recurse -Force -ErrorAction SilentlyContinue
}}

$newExe = Join-Path $dstDir "Floe.exe"
$argList = @()
if ($relaunchMode -eq 'web') {{
    $argList += @("--web", "--no-browser")
    if ($relaunchPort) {{ $argList += @("--port", $relaunchPort) }}
}}
if ($argList.Count -gt 0) {{
    Start-Process -FilePath $newExe -ArgumentList $argList -WorkingDirectory $dstDir
}} else {{
    Start-Process -FilePath $newExe -WorkingDirectory $dstDir
}}
"""
    with open(script_path, 'w', encoding='utf-8-sig', newline='\r\n') as fh:
        fh.write(content)
    return script_path


def generate_macos_update_script(script_path: str) -> str:
    """生成 macOS .app 安全原子替换并重启的独立 Shell 脚本（支持提权与自动回滚）。"""
    content = """#!/bin/sh
set -u

OLD_PID="${FLOE_OLD_PID:-}"
STAGED_APP="${FLOE_STAGED_APP:-}"
TARGET_APP="${FLOE_TARGET_APP:-}"
RELAUNCH_MODE="${FLOE_RELAUNCH_MODE:-desktop}"
RELAUNCH_PORT="${FLOE_RELAUNCH_PORT:-3130}"
JOB_DIR="${FLOE_JOB_DIR:-}"

if [ -n "$OLD_PID" ]; then
    i=0
    while kill -0 "$OLD_PID" 2>/dev/null; do
        i=$((i + 1))
        if [ "$i" -ge 100 ]; then
            kill -TERM "$OLD_PID" 2>/dev/null || true
            sleep 1
            break
        fi
        sleep 0.25
    done
fi

sleep 0.35
TARGET_PARENT=$(dirname "$TARGET_APP")
mkdir -p "$TARGET_PARENT" 2>/dev/null || true

CAN_WRITE=0
if [ -w "$TARGET_PARENT" ] && { [ ! -e "$TARGET_APP" ] || [ -w "$TARGET_APP" ]; }; then
    CAN_WRITE=1
fi

if [ "$CAN_WRITE" = "1" ]; then
    BAK_APP="${TARGET_APP}.bak.$$"
    rm -rf "$BAK_APP" 2>/dev/null || true
    if [ -e "$TARGET_APP" ]; then
        mv "$TARGET_APP" "$BAK_APP"
    fi
    if ditto "$STAGED_APP" "$TARGET_APP"; then
        xattr -cr "$TARGET_APP" 2>/dev/null || true
        rm -rf "$BAK_APP" 2>/dev/null || true
    else
        rm -rf "$TARGET_APP" 2>/dev/null || true
        if [ -e "$BAK_APP" ]; then
            mv "$BAK_APP" "$TARGET_APP" 2>/dev/null || true
        fi
        exit 1
    fi
else
    osascript - "$STAGED_APP" "$TARGET_APP" <<'OSA'
on run argv
    set srcApp to quoted form of (item 1 of argv)
    set dstApp to quoted form of (item 2 of argv)
    set bakApp to quoted form of ((item 2 of argv) & ".bak")
    set shCmd to "rm -rf " & bakApp & "; if [ -e " & dstApp & " ]; then mv " & dstApp & " " & bakApp & "; fi; if ditto " & srcApp & " " & dstApp & "; then xattr -cr " & dstApp & " 2>/dev/null || true; rm -rf " & bakApp & "; else rm -rf " & dstApp & "; [ -e " & bakApp & " ] && mv " & bakApp & " " & dstApp & "; exit 1; fi"
    do shell script shCmd with administrator privileges
end run
OSA
fi

if [ -n "$JOB_DIR" ] && [ -d "$JOB_DIR" ]; then
    rm -rf "$JOB_DIR" 2>/dev/null || true
fi

if [ "$RELAUNCH_MODE" = "web" ]; then
    nohup "$TARGET_APP/Contents/MacOS/floe" --web --no-browser --port "$RELAUNCH_PORT" >/dev/null 2>&1 &
else
    open -n "$TARGET_APP"
fi
"""
    with open(script_path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(content)
    os.chmod(script_path, 0o755)
    return script_path


def generate_linux_update_script(script_path: str, is_appimage: bool) -> str:
    """生成 Linux (.AppImage / .tar.gz) 安全原子替换并重启脚本。"""
    protected_case = '|'.join(sorted(PROTECTED_USER_ENTRIES))
    if is_appimage:
        content = """#!/bin/sh
set -u
OLD_PID="${FLOE_OLD_PID:-}"
STAGED_BIN="${FLOE_STAGED_APPIMAGE:-}"
TARGET_BIN="${FLOE_TARGET_APPIMAGE:-}"
RELAUNCH_MODE="${FLOE_RELAUNCH_MODE:-desktop}"
RELAUNCH_PORT="${FLOE_RELAUNCH_PORT:-3130}"
JOB_DIR="${FLOE_JOB_DIR:-}"

if [ -n "$OLD_PID" ]; then
    i=0
    while kill -0 "$OLD_PID" 2>/dev/null; do
        i=$((i + 1))
        [ "$i" -ge 100 ] && break
        sleep 0.25
    done
fi
sleep 0.4

BAK_BIN="${TARGET_BIN}.bak.$$"
if [ -e "$TARGET_BIN" ]; then
    mv -f "$TARGET_BIN" "$BAK_BIN"
fi
if mv -f "$STAGED_BIN" "$TARGET_BIN"; then
    chmod +x "$TARGET_BIN"
    rm -f "$BAK_BIN" 2>/dev/null || true
else
    [ -e "$BAK_BIN" ] && mv -f "$BAK_BIN" "$TARGET_BIN" 2>/dev/null || true
    exit 1
fi
[ -n "$JOB_DIR" ] && rm -rf "$JOB_DIR" 2>/dev/null || true

if [ "$RELAUNCH_MODE" = "web" ]; then
    nohup "$TARGET_BIN" --web --no-browser --port "$RELAUNCH_PORT" >/dev/null 2>&1 &
else
    nohup "$TARGET_BIN" >/dev/null 2>&1 &
fi
"""
    else:
        content = f"""#!/bin/sh
set -u
OLD_PID="${{FLOE_OLD_PID:-}}"
SRC_DIR="${{FLOE_SRC_DIR:-}}"
DST_DIR="${{FLOE_DST_DIR:-}}"
RELAUNCH_MODE="${{FLOE_RELAUNCH_MODE:-desktop}}"
RELAUNCH_PORT="${{FLOE_RELAUNCH_PORT:-3130}}"
JOB_DIR="${{FLOE_JOB_DIR:-}}"

if [ -n "$OLD_PID" ]; then
    i=0
    while kill -0 "$OLD_PID" 2>/dev/null; do
        i=$((i + 1))
        [ "$i" -ge 100 ] && break
        sleep 0.25
    done
fi
sleep 0.35

BAK_DIR="${{DST_DIR}}/.floe_update_bak_$$"
mkdir -p "$BAK_DIR"
for item in "$DST_DIR"/* "$DST_DIR"/.*; do
    base=$(basename "$item")
    case "$base" in
        .|..|.floe_update_bak_*|{protected_case}) continue ;;
    esac
    [ -e "$item" ] && mv "$item" "$BAK_DIR/"
done

if cp -Rp "$SRC_DIR"/. "$DST_DIR"/; then
    chmod +x "$DST_DIR/floe" 2>/dev/null || true
    rm -rf "$BAK_DIR" 2>/dev/null || true
else
    for bitem in "$BAK_DIR"/* "$BAK_DIR"/.*; do
        bbase=$(basename "$bitem")
        [ "$bbase" = "." ] || [ "$bbase" = ".." ] && continue
        [ -e "$bitem" ] && mv "$bitem" "$DST_DIR/" 2>/dev/null || true
    done
    rm -rf "$BAK_DIR" 2>/dev/null || true
    exit 1
fi

[ -n "$JOB_DIR" ] && rm -rf "$JOB_DIR" 2>/dev/null || true
if [ "$RELAUNCH_MODE" = "web" ]; then
    nohup "$DST_DIR/floe" --web --no-browser --port "$RELAUNCH_PORT" >/dev/null 2>&1 &
else
    nohup "$DST_DIR/floe" >/dev/null 2>&1 &
fi
"""
    with open(script_path, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(content)
    os.chmod(script_path, 0o755)
    return script_path


def schedule_graceful_shutdown(delay: float = 0.45) -> None:
    """在 HTTP 响应发回前端后优雅关闭桌面窗口与服务端并退出进程，释放文件锁与监听端口。"""
    ctx = get_runtime_context()

    def _shutdown_worker():
        time.sleep(max(0.1, float(delay)))
        tray_getter = ctx.get('tray_getter')
        if callable(tray_getter):
            try:
                tray_obj = tray_getter()
                if tray_obj is not None and hasattr(tray_obj, 'stop'):
                    tray_obj.stop()
            except Exception:
                pass

        win_getter = ctx.get('window_getter')
        if callable(win_getter):
            try:
                win_obj = win_getter()
                if win_obj is not None and hasattr(win_obj, 'destroy'):
                    win_obj.destroy()
            except Exception:
                pass

        if sys.platform == 'darwin' and ctx.get('mode') == 'desktop':
            try:
                import AppKit
                from PyObjCTools import AppHelper
                AppHelper.callAfter(lambda: AppKit.NSApplication.sharedApplication().terminate_(None))
            except Exception:
                pass

        # 硬兜底保险：确保 1.5s 内必定退出释放进程/端口，防止守护线程阻塞替换脚本
        time.sleep(1.5)
        os._exit(0)

    t = threading.Thread(target=_shutdown_worker, daemon=True, name='FloeUpdateShutdown')
    t.start()


def apply_staged_update_and_restart() -> dict:
    """触发已就绪更新的独立替换脚本与进程优雅退出重拉。"""
    snap = get_update_status()
    if snap.get('phase') != 'ready_to_restart' or not isinstance(snap.get('staged_info'), dict):
        return {'success': False, 'message': '当前没有已就绪的更新安装包，请先完成下载与校验'}

    staged = snap['staged_info']
    strategy = staged.get('strategy')
    ctx = get_runtime_context()
    relaunch_mode = ctx.get('mode', 'web')
    relaunch_port = str(ctx.get('port', 3130))
    clean_env = build_clean_relaunch_env()
    clean_env['FLOE_RELAUNCH_MODE'] = relaunch_mode
    clean_env['FLOE_RELAUNCH_PORT'] = relaunch_port
    clean_env['FLOE_OLD_PID'] = str(os.getpid())

    updates_root = _get_updates_root()
    job_dir = os.path.join(updates_root, f'job_{snap.get("job_id")}')
    clean_env['FLOE_JOB_DIR'] = job_dir if os.path.isdir(job_dir) else ''

    _update_state(phase='restarting')

    if strategy == 'macos_dmg':
        script_path = os.path.join(updates_root, 'apply_macos_update.sh')
        generate_macos_update_script(script_path)
        clean_env['FLOE_STAGED_APP'] = staged['staged_app']
        clean_env['FLOE_TARGET_APP'] = staged['target_app']
        subprocess.Popen(
            ['/bin/sh', script_path],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    elif strategy == 'windows_zip':
        script_path = os.path.join(updates_root, 'apply_win_update.ps1')
        generate_windows_update_script(script_path)
        clean_env['FLOE_SRC_DIR'] = staged['src_dir']
        clean_env['FLOE_DST_DIR'] = staged['dst_dir']
        creationflags = 0
        for flag_name in ('DETACHED_PROCESS', 'CREATE_NEW_PROCESS_GROUP', 'CREATE_NO_WINDOW'):
            creationflags |= int(getattr(subprocess, flag_name, 0))
        subprocess.Popen(
            ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', script_path],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    elif strategy in ('linux_appimage', 'linux_tar', 'macos_tar'):
        is_ai = (strategy == 'linux_appimage')
        script_path = os.path.join(updates_root, 'apply_unix_update.sh')
        generate_linux_update_script(script_path, is_appimage=is_ai)
        if is_ai:
            clean_env['FLOE_STAGED_APPIMAGE'] = staged['staged_appimage']
            clean_env['FLOE_TARGET_APPIMAGE'] = staged['target_appimage']
        else:
            clean_env['FLOE_SRC_DIR'] = staged['src_dir']
            clean_env['FLOE_DST_DIR'] = staged['dst_dir']
        subprocess.Popen(
            ['/bin/sh', script_path],
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    elif strategy == 'npm_cache':
        new_exe = staged['new_exe']
        clean_env['FLOE_INSTALL_CHANNEL'] = 'npm'
        clean_env['FLOE_NPM_WRAPPER'] = '1'
        cmd = [new_exe]
        if relaunch_mode == 'web':
            cmd.extend(['--web', '--no-browser', '--port', relaunch_port])
        # 后台静默同步 npm 全局元包（失败不影响新版本立即重启）
        npm_bin = shutil.which('npm')
        if npm_bin:
            try:
                subprocess.Popen(
                    [npm_bin, 'install', '-g', f'{version.NPM_PACKAGE}@latest'],
                    env=clean_env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=(os.name != 'nt'),
                )
            except Exception:
                pass
        popen_kwargs = {
            'env': clean_env,
            'stdin': subprocess.DEVNULL,
            'stdout': subprocess.DEVNULL,
            'stderr': subprocess.DEVNULL,
        }
        if os.name == 'nt':
            popen_kwargs['creationflags'] = (
                int(getattr(subprocess, 'DETACHED_PROCESS', 0))
                | int(getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0))
            )
        else:
            popen_kwargs['start_new_session'] = True
        subprocess.Popen(cmd, **popen_kwargs)
    elif strategy == 'git_pull':
        bundle_dir = staged['bundle_dir']
        entry_py = os.path.join(bundle_dir, 'floe_app.py' if relaunch_mode == 'desktop' else 'web_ui.py')
        if not os.path.isfile(entry_py):
            entry_py = os.path.join(bundle_dir, 'web_ui.py')
        cmd = [sys.executable, entry_py]
        if relaunch_mode == 'web' and os.path.basename(entry_py) == 'floe_app.py':
            cmd.extend(['--web', '--no-browser', '--port', relaunch_port])
        elif relaunch_mode == 'web':
            clean_env['GP_ANA_WEB_PORT'] = relaunch_port
        if ctx.get('dev_flag') and '--dev' not in cmd:
            cmd.append('--dev')
        popen_kwargs = {
            'cwd': bundle_dir,
            'env': clean_env,
            'stdin': subprocess.DEVNULL,
            'stdout': subprocess.DEVNULL,
            'stderr': subprocess.DEVNULL,
        }
        if os.name != 'nt':
            popen_kwargs['start_new_session'] = True
        subprocess.Popen(cmd, **popen_kwargs)
    else:
        return {'success': False, 'message': f'不支持的重启策略：{strategy}'}

    schedule_graceful_shutdown(delay=0.45)
    return {
        'success': True,
        'restarting': True,
        'launch_mode': relaunch_mode,
        'target_version': snap.get('target_version', ''),
    }
