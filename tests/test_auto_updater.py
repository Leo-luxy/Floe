import hashlib
import io
import json
import os
import pathlib
import platform
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import zipfile

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _make_macho_header(arch: str) -> bytes:
    """构造最小合法 macOS Mach-O 64 位或 Universal Fat 二进制头（用于测试真实 CPU 架构校验）。"""
    if arch == 'universal':
        # FAT_MAGIC (big-endian) + 2 slices: arm64 (0x0100000C) + x86_64 (0x01000007)
        hdr = struct.pack('>II', 0xCAFEBABE, 2)
        hdr += struct.pack('>IIIII', 0x0100000C, 0, 0x1000, 0x100, 12)
        hdr += struct.pack('>IIIII', 0x01000007, 3, 0x2000, 0x100, 12)
        return hdr.ljust(64, b'\x00')
    cputype = 0x0100000C if arch == 'arm64' else 0x01000007
    return struct.pack('<II', 0xFEEDFACF, cputype).ljust(64, b'\x00')


def _make_pe_header(arch: str) -> bytes:
    """构造最小合法 Windows PE 二进制头。"""
    buf = bytearray(128)
    buf[0:2] = b'MZ'
    struct.pack_into('<I', buf, 0x3C, 0x40)
    buf[0x40:0x44] = b'PE\x00\x00'
    mach = {'x64': 0x8664, 'arm64': 0xAA64, 'x86': 0x014C}[arch]
    struct.pack_into('<H', buf, 0x44, mach)
    return bytes(buf)


def _make_elf_header(arch: str) -> bytes:
    """构造最小合法 Linux ELF 二进制头。"""
    buf = bytearray(64)
    buf[0:4] = b'\x7fELF'
    buf[4] = 2  # ELFCLASS64
    buf[5] = 1  # ELFDATA2LSB
    e_mach = {'x64': 0x003E, 'arm64': 0x00B7, 'x86': 0x0003}[arch]
    struct.pack_into('<H', buf, 18, e_mach)
    return bytes(buf)


class AutoUpdaterCoreAndApiTest(unittest.TestCase):
    """覆盖 Floe 全平台自更新核心模块、安全校验、npm 兼容、任务互斥与前后端联动。"""

    def setUp(self):
        import updater
        updater._UPDATE_STATE.update({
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
        })
        updater._CANCEL_EVENT.clear()

    def test_detect_runtime_targets_and_readonly_dmg_redirect(self):
        import updater

        # 1. macOS 普通 .app 路径
        with mock.patch.object(sys, 'platform', 'darwin'), \
             mock.patch.object(os, 'name', 'posix'), \
             mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', '/Applications/Floe.app/Contents/MacOS/floe'), \
             mock.patch.dict(os.environ, {'FLOE_INSTALL_CHANNEL': ''}, clear=False):
            info = updater.detect_runtime_target(channel='app_bundle')
            self.assertEqual(info['strategy'], 'macos_dmg')
            self.assertTrue(info['can_in_app_update'])
            self.assertEqual(info['target_path'], '/Applications/Floe.app')
            self.assertFalse(info['redirected_from_readonly'])

        # 2. macOS 只读 DMG 挂载卷 /AppTranslocation 自动重定向至 /Applications 或 ~/Applications
        with mock.patch.object(sys, 'platform', 'darwin'), \
             mock.patch.object(os, 'name', 'posix'), \
             mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', '/Volumes/Floe 2.3.1/Floe.app/Contents/MacOS/floe'), \
             mock.patch.object(updater, '_is_dir_writable', return_value=False), \
             mock.patch('os.path.isdir', return_value=False):
            info_ro = updater.detect_runtime_target(channel='app_bundle')
            self.assertEqual(info_ro['strategy'], 'macos_dmg')
            self.assertTrue(info_ro['redirected_from_readonly'])
            self.assertTrue(info_ro['target_path'].endswith(os.path.join('Applications', 'Floe.app')))

        # 3. Windows 便携版（含中文目录）
        with mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch.object(os, 'name', 'nt'), \
             mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', '/tmp/量化工具/Floe/Floe.exe'):
            info_win = updater.detect_runtime_target(channel='app_bundle')
            self.assertEqual(info_win['strategy'], 'windows_zip')
            self.assertTrue(info_win['can_in_app_update'])
            self.assertTrue(info_win['target_path'].endswith(os.path.join('量化工具', 'Floe')))

        # 4. Linux AppImage
        with mock.patch.object(sys, 'platform', 'linux'), \
             mock.patch.object(os, 'name', 'posix'), \
             mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', '/tmp/.mount_FloeXYZ/usr/bin/floe'), \
             mock.patch.dict(os.environ, {'APPIMAGE': '/home/user/Applications/Floe.AppImage'}, clear=False):
            info_ai = updater.detect_runtime_target(channel='app_bundle')
            self.assertEqual(info_ai['strategy'], 'linux_appimage')
            self.assertEqual(info_ai['target_path'], os.path.abspath('/home/user/Applications/Floe.AppImage'))

        # 5. npm 渠道跨平台一致走 npm_cache
        info_npm = updater.detect_runtime_target(channel='npm')
        self.assertEqual(info_npm['strategy'], 'npm_cache')
        self.assertTrue(info_npm['can_in_app_update'])

    def test_source_mode_protection_vs_clean_official_git(self):
        import updater

        # 无 origin 的本地源码目录必须受保护，阻止自动覆盖
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, '.git'))
            with mock.patch.object(sys, 'frozen', False, create=True), \
                 mock.patch('app_paths.get_bundle_dir', return_value=tmp), \
                 mock.patch('shutil.which', return_value='/usr/bin/git'), \
                 mock.patch('subprocess.run', return_value=subprocess.CompletedProcess(['git'], 1, stdout='', stderr='')):
                res = updater.detect_runtime_target(channel='source')
                self.assertEqual(res['strategy'], 'source_protected')
                self.assertFalse(res['can_in_app_update'])
                self.assertTrue(res['blocked_reason_zh'])

            # 有官方 origin 且工作区干净时允许 git_pull
            def _clean_git(cmd, **kwargs):
                if 'get-url' in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout='git@github.com:Leo-luxy/Floe.git\n', stderr='')
                return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

            with mock.patch.object(sys, 'frozen', False, create=True), \
                 mock.patch('app_paths.get_bundle_dir', return_value=tmp), \
                 mock.patch('shutil.which', return_value='/usr/bin/git'), \
                 mock.patch('subprocess.run', side_effect=_clean_git):
                res_ok = updater.detect_runtime_target(channel='source')
                self.assertEqual(res_ok['strategy'], 'git_pull')
                self.assertTrue(res_ok['can_in_app_update'])

    def test_windows_script_bom_and_protected_entries_and_clean_relaunch_env(self):
        import updater

        with tempfile.TemporaryDirectory() as tmp:
            ps1_path = os.path.join(tmp, 'apply_win_update.ps1')
            updater.generate_windows_update_script(ps1_path)
            raw = pathlib.Path(ps1_path).read_bytes()
            # 必须以 UTF-8 BOM 开头，避免 Windows PowerShell 5.1 读取中文路径报错
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
            text = raw.decode('utf-8-sig')
            for protected_name in ('floe_data', 'user_settings.json', 'watchlist.py', 'trading_records.py', 'data'):
                self.assertIn(protected_name, text)

        dirty_env = {
            'PATH': '/usr/bin',
            'FLOE_SUBPROCESS': '1',
            '_MEIPASS2': '/tmp/_MEI999',
            'PYTHONPATH': '/tmp/_MEI999',
            'DYLD_LIBRARY_PATH': '/tmp/_MEI999',
            'LD_LIBRARY_PATH': '/tmp/_MEI999',
            '_GP_ANA_ACTUAL_PORT': '3135',
            'APPIMAGE': '/tmp/old.AppImage',
        }
        cleaned = updater.build_clean_relaunch_env(dirty_env)
        for bad_key in ('FLOE_SUBPROCESS', '_MEIPASS2', 'PYTHONPATH', 'DYLD_LIBRARY_PATH', 'LD_LIBRARY_PATH', '_GP_ANA_ACTUAL_PORT', 'APPIMAGE'):
            self.assertNotIn(bad_key, cleaned)
        self.assertEqual(cleaned.get('PYINSTALLER_RESET_ENVIRONMENT'), '1')
        self.assertEqual(cleaned.get('PATH'), '/usr/bin')

    def test_archive_extraction_blocks_zip_slip_and_tar_slip(self):
        import updater

        with tempfile.TemporaryDirectory() as tmp:
            evil_zip = os.path.join(tmp, 'evil.zip')
            with zipfile.ZipFile(evil_zip, 'w') as zf:
                zf.writestr('../../escape.txt', 'pwned')
            with self.assertRaises(ValueError):
                updater.safe_extract_zip(evil_zip, os.path.join(tmp, 'out_zip'))
            self.assertFalse(os.path.exists(os.path.join(tmp, 'escape.txt')))

            evil_tar = os.path.join(tmp, 'evil.tar.gz')
            with tarfile.open(evil_tar, 'w:gz') as tf:
                ti = tarfile.TarInfo(name='Floe/link_out')
                ti.type = tarfile.SYMTYPE
                ti.linkname = '/etc/passwd'
                tf.addfile(ti)
            with self.assertRaises(ValueError):
                updater.safe_extract_tar_gz(evil_tar, os.path.join(tmp, 'out_tar'))

    def test_mirror_fallback_download_and_sha256_verification_enforcement(self):
        import updater

        payload_bytes = _make_elf_header('x64') + (b'FLOE_TEST_BINARY_' * 500)
        good_sha = hashlib.sha256(payload_bytes).hexdigest()
        bad_sha = '0' * 64
        asset_name = 'Floe-v9.9.9-linux-x86_64.AppImage'
        raw_url = f'https://github.com/Leo-luxy/Floe/releases/download/v9.9.9/{asset_name}'

        release = {
            'tag_name': 'v9.9.9',
            'assets': [
                {'name': asset_name, 'browser_download_url': raw_url, 'size': len(payload_bytes)},
                {'name': 'SHA256SUMS.txt', 'browser_download_url': 'https://github.com/Leo-luxy/Floe/releases/download/v9.9.9/SHA256SUMS.txt'},
            ],
        }

        class _ChunkResp:
            def __init__(self, content: bytes):
                self._buf = io.BytesIO(content)
                self.headers = {'Content-Length': str(len(content))}
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, n=-1):
                return self._buf.read(n)

        with tempfile.TemporaryDirectory() as tmp:
            target_appimage = os.path.join(tmp, 'Floe.AppImage')
            pathlib.Path(target_appimage).write_bytes(b'\x7fELF_OLD')
            fake_target = {
                'strategy': 'linux_appimage',
                'channel': 'app_bundle',
                'platform': 'linux',
                'arch': 'x64',
                'can_in_app_update': True,
                'target_path': target_appimage,
            }

            sums_text = f'{good_sha}  {asset_name}\n'.encode('utf-8')
            requested_urls = []

            def _mock_urlopen_proxy(req_obj, timeout=10.0):
                u = req_obj.full_url if hasattr(req_obj, 'full_url') else str(req_obj)
                requested_urls.append(('proxy_helper', u))
                if u.endswith('SHA256SUMS.txt'):
                    return _ChunkResp(sums_text)
                raise urllib.error.URLError('official github timeout')

            class _FakeDirectOpener:
                def open(self, req_obj, timeout=12.0):
                    u = req_obj.full_url if hasattr(req_obj, 'full_url') else str(req_obj)
                    requested_urls.append(('mirror_direct', u))
                    return _ChunkResp(payload_bytes)

            with mock.patch.dict(os.environ, {'FLOE_USER_DATA_DIR': tmp}, clear=False), \
                 mock.patch.object(updater, 'detect_runtime_target', return_value=fake_target), \
                 mock.patch('net_guard.urlopen_with_optional_proxy', side_effect=_mock_urlopen_proxy), \
                 mock.patch('urllib.request.build_opener', return_value=_FakeDirectOpener()):
                res = updater.start_update_job(release)
                self.assertTrue(res['success'])
                for _ in range(80):
                    st = updater.get_update_status()
                    if st['phase'] in ('ready_to_restart', 'failed'):
                        break
                    time.sleep(0.05)

            st = updater.get_update_status()
            self.assertEqual(st['phase'], 'ready_to_restart', st)
            self.assertEqual(st['sha256_actual'], good_sha)
            self.assertTrue(any('ghfast.top' in u for _, u in requested_urls))

            # 验证 SHA256 不匹配时必须硬拦截并清理临时文件
            bad_sums = f'{bad_sha}  {asset_name}\n'.encode('utf-8')

            def _mock_bad_sums(req_obj, timeout=10.0):
                u = req_obj.full_url if hasattr(req_obj, 'full_url') else str(req_obj)
                if u.endswith('SHA256SUMS.txt'):
                    return _ChunkResp(bad_sums)
                raise urllib.error.URLError('official github timeout')

            with mock.patch.dict(os.environ, {'FLOE_USER_DATA_DIR': tmp}, clear=False), \
                 mock.patch.object(updater, 'detect_runtime_target', return_value=fake_target), \
                 mock.patch('net_guard.urlopen_with_optional_proxy', side_effect=_mock_bad_sums), \
                 mock.patch('urllib.request.build_opener', return_value=_FakeDirectOpener()):
                res_bad = updater.start_update_job(release)
                self.assertTrue(res_bad['success'])
                for _ in range(80):
                    st2 = updater.get_update_status()
                    if st2['phase'] in ('ready_to_restart', 'failed'):
                        break
                    time.sleep(0.05)

            st2 = updater.get_update_status()
            self.assertEqual(st2['phase'], 'failed')
            self.assertIn('SHA256', st2['error'])
            # 确保恶意文件未被放入 staged 目录且 .part 已被清理
            leftover_parts = list(pathlib.Path(tmp).rglob('*.part'))
            self.assertEqual(leftover_parts, [])

    @unittest.skipUnless(shutil.which('node'), '需要 Node 验证 npm 启动器')
    def test_npm_cache_in_app_update_and_node_installer_resolution(self):
        import updater

        with tempfile.TemporaryDirectory() as tmp:
            cache_base = os.path.join(tmp, 'npm_cache')
            os.makedirs(cache_base, exist_ok=True)
            pkg_tar = os.path.join(tmp, 'Floe-v9.9.9-pkg.tar.gz')
            exe_name = 'Floe.exe' if os.name == 'nt' else 'floe'
            src_bin = os.path.join(tmp, exe_name)
            host_arch = updater.classify_client_arch()
            if sys.platform == 'darwin':
                bin_bytes = _make_macho_header(host_arch)
            elif os.name == 'nt':
                bin_bytes = _make_pe_header(host_arch)
            else:
                bin_bytes = _make_elf_header(host_arch)
            pathlib.Path(src_bin).write_bytes(bin_bytes)
            with tarfile.open(pkg_tar, 'w:gz') as tf:
                tf.add(src_bin, arcname=f'Floe/{exe_name}')

            staged_dir = os.path.join(tmp, 'staged')
            staged = updater._stage_downloaded_package(
                'npm_cache',
                pkg_tar,
                staged_dir,
                {'strategy': 'npm_cache', 'target_path': cache_base},
                '9.9.9',
            )
            self.assertTrue(os.path.isfile(staged['new_exe']))
            meta_file = os.path.join(cache_base, 'active_version.json')
            self.assertTrue(os.path.isfile(meta_file))

            # 用 Node 执行 packaging/npm/lib/installer.js 验证其自动选出升级后的 v9.9.9 可执行文件
            installer_js = str(PROJECT_ROOT / 'packaging' / 'npm' / 'lib' / 'installer.js')
            node_script = f"""
const path = require('path');
const os = require('os');
const origHome = os.homedir;
os.homedir = () => {json.dumps(tmp)};
process.env.LOCALAPPDATA = {json.dumps(tmp)};
process.env.XDG_CACHE_HOME = {json.dumps(tmp)};
const installer = require({json.dumps(installer_js)});
// 将 resolve 路径直接测试 active_version.json 判定：写入真实 OS 对应目录后运行 ensureBinaryInstalled
const baseDir = installer.getCacheBaseDir();
const fs = require('fs');
fs.mkdirSync(path.join(baseDir, 'v9.9.9', 'Floe'), {{ recursive: true }});
const spec = installer.resolvePlatformAsset('2.3.1');
const exeReal = path.join(baseDir, 'v9.9.9', spec.exeRelPath);
fs.writeFileSync(exeReal, 'ok');
fs.writeFileSync(path.join(baseDir, 'active_version.json'), JSON.stringify({{ version: '9.9.9', exe_path: exeReal }}));
installer.ensureBinaryInstalled('2.3.1').then((picked) => {{
  console.log(JSON.stringify({{ picked, expected: exeReal }}));
}});
"""
            res = subprocess.run([shutil.which('node'), '-e', node_script], capture_output=True, text=True, timeout=10)
            self.assertEqual(res.returncode, 0, res.stderr)
            out = json.loads(res.stdout)
            self.assertEqual(out['picked'], out['expected'])

    def test_active_task_mutex_and_skip_version_endpoints(self):
        import web_ui
        import user_settings as us
        import app_paths
        import updater
        from api import common as api_common

        fake_release = {
            'tag_name': 'v99.2.0',
            'name': 'Floe Version 99.2.0',
            'published_at': '2026-12-10T10:00:00Z',
            'html_url': 'https://github.com/Leo-luxy/Floe/releases/tag/v99.2.0',
            'body': '### Highlights\n- In-app updater',
            'assets': [
                {'name': 'Floe-v99.2.0-macos-arm64.dmg', 'browser_download_url': 'https://example.com/a.dmg', 'size': 1024},
            ],
        }

        class _FakeResp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return json.dumps(fake_release).encode('utf-8')

        with tempfile.TemporaryDirectory() as tmp:
            fake_settings = os.path.join(tmp, 'user_settings.json')
            with mock.patch.dict(os.environ, {'FLOE_USER_DATA_DIR': tmp}, clear=False), \
                 mock.patch.object(us, 'SETTINGS_FILE', fake_settings):
                app_paths.ensure_user_data_layout(tmp)
                client = web_ui.app.test_client()

                # 1. 保存 auto_check_update 并跳过 v99.2.0
                p_res = client.post('/api/settings/save_preferences', json={'auto_check_update': False}).get_json()
                self.assertTrue(p_res['success'])
                self.assertFalse(p_res['preferences']['auto_check_update'])

                sk_res = client.post('/api/settings/update/skip_version', json={'version': '99.2.0'}).get_json()
                self.assertTrue(sk_res['success'])

                with mock.patch('urllib.request.urlopen', return_value=_FakeResp()):
                    chk = client.get('/api/settings/check_update?auto=1').get_json()
                self.assertTrue(chk['success'])
                self.assertTrue(chk['has_update'])
                self.assertTrue(chk['is_skipped'])
                self.assertFalse(chk['auto_check_update'])

                # 2. 占用活跃任务槽位时，start 和 apply 都必须被拦截返回 ACTIVE_TASK_RUNNING
                dummy_tasks = {'t_busy': {'status': 'running', 'progress': 55, 'messages': ['步骤 2/4']}}
                acquired, _ = api_common.try_acquire_active_task(
                    't_busy', 'selection', 'selection', '市场选股',
                    status_getter=lambda: dummy_tasks['t_busy'],
                )
                self.assertTrue(acquired)
                try:
                    start_blocked = client.post('/api/settings/update/start', json={}).get_json()
                    self.assertFalse(start_blocked['success'])
                    self.assertEqual(start_blocked['code'], 'ACTIVE_TASK_RUNNING')

                    apply_blocked = client.post('/api/settings/update/apply', json={}).get_json()
                    self.assertFalse(apply_blocked['success'])
                    self.assertEqual(apply_blocked['code'], 'ACTIVE_TASK_RUNNING')

                    # force_with_active_task=True 时放行到达 updater
                    with mock.patch.object(updater, 'apply_staged_update_and_restart', return_value={'success': True, 'restarting': True}) as m_apply:
                        apply_forced = client.post('/api/settings/update/apply', json={'force_with_active_task': True}).get_json()
                    self.assertTrue(apply_forced['success'])
                    m_apply.assert_called_once()
                finally:
                    api_common.release_active_task('t_busy')

    @unittest.skipUnless(shutil.which('node'), '需要 Node 验证前端弹窗逻辑')
    def test_frontend_auto_popup_skip_and_manual_trigger(self):
        html = (PROJECT_ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        script_start = html.rindex('<script>') + len('<script>')
        script_end = html.rindex('</script>')
        script_body = html[script_start:script_end]

        self.assertIn('id="softwareUpdateModal"', html)
        self.assertIn('id="topbar-update-pill"', html)
        self.assertIn('id="set-auto-check-update"', html)

        harness = """
const vm = require('node:vm');
const nodes = new Map();
function el(id) {
  if (!nodes.has(id)) nodes.set(id, {
    id, innerHTML: '', textContent: '', value: '', href: '', checked: true, disabled: false,
    style: { setProperty(k, v) { this[k] = v; } },
    className: '',
    classList: { contains: () => false, toggle: () => {}, add: () => {}, remove: () => {} },
    setAttribute: () => {},
    appendChild: () => {},
  });
  return nodes.get(id);
}
let modalShownCount = 0;
const context = {
  document: {
    documentElement: { getAttribute: () => 'light', setAttribute: () => {} },
    getElementById: el,
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: () => ({ className: '', innerHTML: '', style: {}, remove: () => {} }),
  },
  window: {
    bootstrap: { Modal: { getOrCreateInstance: () => ({ show: () => { modalShownCount += 1; }, hide: () => {} }) } }
  },
  marked: { parse: (s) => '<p>' + s + '</p>' },
  localStorage: { getItem: () => null, setItem: () => {} },
  fetch: () => Promise.resolve({ json: () => Promise.resolve({ success: true, has_update: true, is_skipped: true, current_version: '2.3.1', latest_version: '2.4.0', latest_tag: 'v2.4.0', release_notes: '- feat', can_in_app_update: true }) }),
  setTimeout: () => {},
  console,
};
vm.createContext(context);
vm.runInContext(SOURCE, context);
const autoAllowNew = context.wbShouldAutoShowUpdateModal({ success: true, has_update: true, is_skipped: false }, true);
const autoSuppressSkipped = context.wbShouldAutoShowUpdateModal({ success: true, has_update: true, is_skipped: true }, true);
const manualAllowSkipped = context.wbShouldAutoShowUpdateModal({ success: true, has_update: true, is_skipped: true }, false);
context.runStartupAutoUpdateCheck();
setImmediate(() => {
  console.log(JSON.stringify({
    autoAllowNew,
    autoSuppressSkipped,
    manualAllowSkipped,
    modalShownAfterSkippedAuto: modalShownCount,
    pillDisplayAfterAuto: el('topbar-update-pill').style.display,
  }));
});
""".replace('SOURCE', json.dumps(script_body))

        res = subprocess.run([shutil.which('node'), '-e', harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertTrue(out['autoAllowNew'])
        self.assertFalse(out['autoSuppressSkipped'])
        self.assertTrue(out['manualAllowSkipped'])
        self.assertEqual(out['modalShownAfterSkippedAuto'], 0)
        self.assertEqual(out['pillDisplayAfterAuto'], 'inline-flex')

    def test_all_client_os_arch_channel_matching_matrix_and_binary_header_guard(self):
        """矩阵验收：验证 11 种客户端组合精确命中对应包、绝不误下异构 CPU 包，且解包阶段校验真实 Mach-O/PE/ELF 头。"""
        import web_ui
        import user_settings as us
        import app_paths
        import updater

        tag = 'v2.4.0'
        dl = f'https://github.com/Leo-luxy/Floe/releases/download/{tag}'
        full_ci_assets = [
            {'name': f'Floe-{tag}-macos-arm64.dmg', 'browser_download_url': f'{dl}/Floe-{tag}-macos-arm64.dmg', 'size': 90_000_000},
            {'name': f'Floe-{tag}-macos-arm64.tar.gz', 'browser_download_url': f'{dl}/Floe-{tag}-macos-arm64.tar.gz', 'size': 85_000_000},
            {'name': f'Floe-{tag}-macos-x64.dmg', 'browser_download_url': f'{dl}/Floe-{tag}-macos-x64.dmg', 'size': 92_000_000},
            {'name': f'Floe-{tag}-macos-x64.tar.gz', 'browser_download_url': f'{dl}/Floe-{tag}-macos-x64.tar.gz', 'size': 87_000_000},
            {'name': f'Floe-{tag}-windows-x64.zip', 'browser_download_url': f'{dl}/Floe-{tag}-windows-x64.zip', 'size': 95_000_000},
            {'name': f'Floe-{tag}-linux-x86_64.AppImage', 'browser_download_url': f'{dl}/Floe-{tag}-linux-x86_64.AppImage', 'size': 98_000_000},
            {'name': f'Floe-{tag}-linux-x64.tar.gz', 'browser_download_url': f'{dl}/Floe-{tag}-linux-x64.tar.gz', 'size': 94_000_000},
            {'name': 'SHA256SUMS.txt', 'browser_download_url': f'{dl}/SHA256SUMS.txt', 'size': 512},
        ]

        # 1. macOS Apple Silicon (.app) -> arm64.dmg
        p1 = updater.match_asset_for_strategy(full_ci_assets, 'macos_dmg', arch='arm64', os_family='darwin')
        self.assertEqual(p1['name'], f'Floe-{tag}-macos-arm64.dmg')

        # 2. macOS Intel (.app) -> x64.dmg；且若列表缺失 x64.dmg 只留 arm64.dmg 时，绝不误选 arm64
        p2 = updater.match_asset_for_strategy(full_ci_assets, 'macos_dmg', arch='x64', os_family='darwin')
        self.assertEqual(p2['name'], f'Floe-{tag}-macos-x64.dmg')
        only_arm_dmg = [a for a in full_ci_assets if 'x64' not in a['name']]
        self.assertIsNone(updater.match_asset_for_strategy(only_arm_dmg, 'macos_dmg', arch='x64', os_family='darwin'))

        # 3. Apple Silicon 误装 Intel 包跑在 Rosetta 2 下 -> 自动纠偏识别 arm64 并拉取原生 arm64.dmg
        with mock.patch.object(sys, 'platform', 'darwin'), \
             mock.patch.object(os, 'name', 'posix'), \
             mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', '/Applications/Floe.app/Contents/MacOS/floe'), \
             mock.patch('platform.machine', return_value='x86_64'), \
             mock.patch.object(updater, '_is_rosetta_translated', return_value=True):
            rosetta_target = updater.detect_runtime_target(channel='app_bundle')
            self.assertEqual(rosetta_target['arch'], 'arm64')
            p3 = updater.match_asset_for_strategy(full_ci_assets, rosetta_target['strategy'], arch=rosetta_target['arch'], os_family='darwin')
            self.assertEqual(p3['name'], f'Floe-{tag}-macos-arm64.dmg')

        # 4. macOS npm 渠道 (arm64 / x64) 含国内 CDN 合成列表校验 -> 必须选 .tar.gz 而非 .dmg
        import api.settings as set_api
        with mock.patch.object(us, 'get_ui_language', return_value='zh-CN'):
            with mock.patch('urllib.request.build_opener') as m_opener:
                class _CdnResp:
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                    def read(self): return b'APP_VERSION = "2.4.0"\nRELEASE_CHANGELOG_ZH = "ok"\n'
                m_opener.return_value.open.return_value = _CdnResp()
                cdn_rel = set_api._fetch_release_via_domestic_cdn()
        p4_arm = updater.match_asset_for_strategy(cdn_rel['assets'], 'npm_cache', arch='arm64', os_family='darwin')
        p4_x64 = updater.match_asset_for_strategy(cdn_rel['assets'], 'npm_cache', arch='x64', os_family='darwin')
        self.assertEqual(p4_arm['name'], f'Floe-{tag}-macos-arm64.tar.gz')
        self.assertEqual(p4_x64['name'], f'Floe-{tag}-macos-x64.tar.gz')

        # 5. Windows x64 桌面与 npm -> windows-x64.zip；若只有 windows-arm64.zip 则硬拒绝
        p5 = updater.match_asset_for_strategy(full_ci_assets, 'windows_zip', arch='x64', os_family='nt')
        self.assertEqual(p5['name'], f'Floe-{tag}-windows-x64.zip')
        only_win_arm = [{'name': f'Floe-{tag}-windows-arm64.zip', 'browser_download_url': f'{dl}/w-arm.zip', 'size': 1}]
        self.assertIsNone(updater.match_asset_for_strategy(only_win_arm, 'windows_zip', arch='x64', os_family='nt'))

        # 6. Windows arm64：无原生 arm64 包允许兼容命中 windows-x64.zip，有原生 arm64 包则优先命中原生
        p6_compat = updater.match_asset_for_strategy(full_ci_assets, 'windows_zip', arch='arm64', os_family='nt')
        self.assertEqual(p6_compat['name'], f'Floe-{tag}-windows-x64.zip')
        with_win_arm = full_ci_assets + only_win_arm
        p6_native = updater.match_asset_for_strategy(with_win_arm, 'windows_zip', arch='arm64', os_family='nt')
        self.assertEqual(p6_native['name'], f'Floe-{tag}-windows-arm64.zip')

        # 7. Windows 32 位 x86 硬拒绝 64 位包
        self.assertIsNone(updater.match_asset_for_strategy(full_ci_assets, 'windows_zip', arch='x86', os_family='nt'))

        # 8 & 9. Linux x86_64 AppImage 与 tar.gz / npm 严格隔离
        p8 = updater.match_asset_for_strategy(full_ci_assets, 'linux_appimage', arch='x64', os_family='linux')
        p9 = updater.match_asset_for_strategy(full_ci_assets, 'linux_tar', arch='x64', os_family='linux')
        p9_npm = updater.match_asset_for_strategy(full_ci_assets, 'npm_cache', arch='x64', os_family='linux')
        self.assertEqual(p8['name'], f'Floe-{tag}-linux-x86_64.AppImage')
        self.assertEqual(p9['name'], f'Floe-{tag}-linux-x64.tar.gz')
        self.assertEqual(p9_npm['name'], f'Floe-{tag}-linux-x64.tar.gz')

        # 10. Linux aarch64 (arm64)：当前 Release 无 arm64 Linux 包时必须返回 None，且 /api/settings/check_update 禁用应用内更新
        self.assertIsNone(updater.match_asset_for_strategy(full_ci_assets, 'linux_appimage', arch='arm64', os_family='linux'))
        self.assertIsNone(updater.match_asset_for_strategy(full_ci_assets, 'linux_tar', arch='arm64', os_family='linux'))

        fake_release_99 = {
            'tag_name': 'v99.3.0',
            'name': 'Floe Version 99.3.0',
            'published_at': '2026-12-10T10:00:00Z',
            'html_url': 'https://github.com/Leo-luxy/Floe/releases/tag/v99.3.0',
            'body': 'Release',
            'assets': full_ci_assets,
        }

        class _FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(fake_release_99).encode('utf-8')

        with tempfile.TemporaryDirectory() as tmp:
            fake_settings = os.path.join(tmp, 'user_settings.json')
            with mock.patch.dict(os.environ, {'FLOE_USER_DATA_DIR': tmp, 'APPIMAGE': '/tmp/Floe.AppImage'}, clear=False), \
                 mock.patch.object(us, 'SETTINGS_FILE', fake_settings), \
                 mock.patch.object(sys, 'platform', 'linux'), \
                 mock.patch.object(os, 'name', 'posix'), \
                 mock.patch.object(sys, 'frozen', True, create=True), \
                 mock.patch('platform.machine', return_value='aarch64'), \
                 mock.patch('urllib.request.urlopen', return_value=_FakeResp()):
                app_paths.ensure_user_data_layout(tmp)
                client = web_ui.app.test_client()
                chk = client.get('/api/settings/check_update').get_json()
            self.assertTrue(chk['success'])
            self.assertEqual(chk['client_arch'], 'arm64')
            self.assertFalse(chk['can_in_app_update'])
            self.assertIsNone(chk['recommended_asset'])
            self.assertIn('arm64', chk['blocked_reason_zh'])

        # 若 Node 可用，同时验证 npm installer.js 对 linux-arm64 与 win32-ia32 报错拦截
        if shutil.which('node'):
            installer_js = str(PROJECT_ROOT / 'packaging' / 'npm' / 'lib' / 'installer.js')
            node_chk = f"""
const assert = require('assert');
const inst = require({json.dumps(installer_js)});
assert.strictEqual(inst.resolvePlatformAsset('2.4.0', 'darwin', 'arm64').archiveName, 'Floe-v2.4.0-macos-arm64.tar.gz');
assert.strictEqual(inst.resolvePlatformAsset('2.4.0', 'darwin', 'x64').archiveName, 'Floe-v2.4.0-macos-x64.tar.gz');
assert.strictEqual(inst.resolvePlatformAsset('2.4.0', 'win32', 'x64').archiveName, 'Floe-v2.4.0-windows-x64.zip');
assert.strictEqual(inst.resolvePlatformAsset('2.4.0', 'linux', 'x64').archiveName, 'Floe-v2.4.0-linux-x64.tar.gz');
assert.throws(() => inst.resolvePlatformAsset('2.4.0', 'linux', 'arm64'), /Unsupported Linux CPU architecture/);
assert.throws(() => inst.resolvePlatformAsset('2.4.0', 'win32', 'ia32'), /Unsupported Windows CPU architecture/);
console.log('NPM_MATRIX_OK');
"""
            n_res = subprocess.run([shutil.which('node'), '-e', node_chk], capture_output=True, text=True, timeout=10)
            self.assertEqual(n_res.returncode, 0, n_res.stderr)
            self.assertIn('NPM_MATRIX_OK', n_res.stdout)

        # 11. 真实机器码文件头架构复核：同架构及 Universal 放行，异构立即拦截抛错
        with tempfile.TemporaryDirectory() as tmp:
            mac_arm = pathlib.Path(tmp) / 'mac_arm'
            mac_x64 = pathlib.Path(tmp) / 'mac_x64'
            mac_uni = pathlib.Path(tmp) / 'mac_uni'
            win_x64 = pathlib.Path(tmp) / 'win_x64.exe'
            win_arm = pathlib.Path(tmp) / 'win_arm.exe'
            lin_x64 = pathlib.Path(tmp) / 'lin_x64'
            lin_arm = pathlib.Path(tmp) / 'lin_arm'

            mac_arm.write_bytes(_make_macho_header('arm64'))
            mac_x64.write_bytes(_make_macho_header('x64'))
            mac_uni.write_bytes(_make_macho_header('universal'))
            win_x64.write_bytes(_make_pe_header('x64'))
            win_arm.write_bytes(_make_pe_header('arm64'))
            lin_x64.write_bytes(_make_elf_header('x64'))
            lin_arm.write_bytes(_make_elf_header('arm64'))

            updater.verify_executable_binary_arch(str(mac_arm), os_family='darwin', client_arch='arm64')
            updater.verify_executable_binary_arch(str(mac_uni), os_family='darwin', client_arch='arm64')
            updater.verify_executable_binary_arch(str(mac_uni), os_family='darwin', client_arch='x64')
            with self.assertRaises(RuntimeError):
                updater.verify_executable_binary_arch(str(mac_x64), os_family='darwin', client_arch='arm64')
            with self.assertRaises(RuntimeError):
                updater.verify_executable_binary_arch(str(mac_arm), os_family='darwin', client_arch='x64')

            updater.verify_executable_binary_arch(str(win_x64), os_family='nt', client_arch='x64')
            updater.verify_executable_binary_arch(str(win_x64), os_family='nt', client_arch='arm64')
            with self.assertRaises(RuntimeError):
                updater.verify_executable_binary_arch(str(win_arm), os_family='nt', client_arch='x64')

            updater.verify_executable_binary_arch(str(lin_x64), os_family='linux', client_arch='x64')
            updater.verify_executable_binary_arch(str(lin_arm), os_family='linux', client_arch='arm64')
            with self.assertRaises(RuntimeError):
                updater.verify_executable_binary_arch(str(lin_x64), os_family='linux', client_arch='arm64')


if __name__ == '__main__':
    unittest.main()
