# -*- coding: utf-8 -*-
"""全面审计与工程加固的回归测试套件（覆盖 A+B 级修复与并发/安全/兜底契约）。"""
import copy
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class AuditHardeningTests(unittest.TestCase):
    """覆盖输入安全、异常边界、采集容错、并发保护与前端 XSS 净化。"""

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = pathlib.Path(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    # 1. api/trading.py & api/watchlist.py 安全解析、损坏备份与字段校验
    def test_trading_and_watchlist_ast_safety_and_validation(self):
        from flask import Flask
        import api.trading as trading_mod
        import api.watchlist as watchlist_mod

        rec_file = self.tmp_path / 'trading_records.py'
        wl_file = self.tmp_path / 'watchlist.py'
        data_dir = self.tmp_path / 'data'
        data_dir.mkdir(parents=True, exist_ok=True)

        app = Flask(__name__)
        app.register_blueprint(trading_mod.trading_bp, url_prefix='/api')
        app.register_blueprint(watchlist_mod.watchlist_bp, url_prefix='/api')
        client = app.test_client()

        with mock.patch.object(trading_mod, 'TRADING_RECORDS_FILE', str(rec_file)), \
             mock.patch.object(trading_mod, 'DATA_DIR', str(data_dir)), \
             mock.patch.object(watchlist_mod, 'WATCHLIST_FILE', str(wl_file)), \
             mock.patch.object(watchlist_mod, 'DATA_DIR', str(data_dir)):
            watchlist_mod._corrupt_watchlist_files.clear()

            # 1a. watchlist 含引号备注读写不破坏语法，且不截断双引号
            wl_mod_name = "测试'单\"双引号"
            resp = client.post('/api/watchlist/add', json={'stock_code': '600000', 'stock_name': wl_mod_name})
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.get_json()['success'])
            reloaded = watchlist_mod.load_watchlist()
            self.assertEqual(reloaded, [('600000.SH', wl_mod_name)])

            # 1b. 恶意表达式写入文件后，load_watchlist 与 _load_records_dict 安全拒绝且不执行
            pwn_marker = self.tmp_path / 'pwned.txt'
            malicious_wl = f"WATCHLIST = [('600000.SH', (__import__('pathlib').Path({repr(str(pwn_marker))}).write_text('1') or 'x'))]\n"
            wl_file.write_text(malicious_wl, encoding='utf-8')
            loaded_wl = watchlist_mod.load_watchlist()
            self.assertEqual(loaded_wl, [])
            self.assertFalse(pwn_marker.exists())

            # 1c. 损坏的非空 watchlist 后续保存时会先生成 .corrupt.*.bak 备份，不静默丢数据
            self.assertTrue(watchlist_mod.save_watchlist([('000001.SZ', '平安银行')]))
            baks = list(self.tmp_path.glob('watchlist.py.corrupt.*.bak'))
            self.assertEqual(len(baks), 1)
            self.assertIn('__import__', baks[0].read_text(encoding='utf-8'))

            # 1d. trading_records 含恶意表达式安全拒绝执行
            malicious_rec = f"TRADING_RECORDS = {{'600000.SH': (__import__('pathlib').Path({repr(str(pwn_marker))}).write_text('1') or [])}}\n"
            rec_file.write_text(malicious_rec, encoding='utf-8')
            with self.assertRaises(ValueError):
                trading_mod._load_records_dict()
            self.assertFalse(pwn_marker.exists())

            # 1e. 交易接口拒绝 NaN / bool / 非法日期 / 负股数
            rec_file.unlink(missing_ok=True)
            for bad_payload in (
                {'stock_code': '600000', 'date': '2026-12-01', 'type': 'buy', 'price': float('nan'), 'shares': 100},
                {'stock_code': '600000', 'date': '2026-12-01', 'type': 'buy', 'price': True, 'shares': 100},
                {'stock_code': '600000', 'date': '2026-02-30', 'type': 'buy', 'price': 10.5, 'shares': 100},
                {'stock_code': '600000', 'date': '2026-12-01', 'type': 'buy', 'price': 10.5, 'shares': -100},
                {'stock_code': '600000', 'date': '2026-12-01', 'type': 'buy', 'price': 10.5, 'shares': True},
            ):
                bad_payload_clean = dict(bad_payload)
                if isinstance(bad_payload_clean['price'], float) and np.isnan(bad_payload_clean['price']):
                    # JSON 传输字符串 'NaN'
                    bad_payload_clean['price'] = 'NaN'
                r = client.post('/api/add_trading_record', json=bad_payload_clean)
                self.assertFalse(r.get_json()['success'], msg=f'应拒绝非法载荷: {bad_payload}')

            # 合法记录可正常写入与读取
            ok_r = client.post('/api/add_trading_record', json={
                'stock_code': '600000', 'date': '2026-12-01', 'type': 'buy', 'price': 10.125, 'shares': 200
            })
            self.assertTrue(ok_r.get_json()['success'])
            recs = trading_mod._load_records_dict()
            self.assertEqual(recs['600000.SH'][0]['price'], 10.125)

    # 2. api/detailed.py 白名单拦截与 query_data 返回契约兼容
    def test_detailed_whitelist_and_query_data_contract(self):
        from flask import Flask
        import api.detailed as detailed_mod

        app = Flask(__name__)
        app.register_blueprint(detailed_mod.detailed_bp, url_prefix='/api')
        client = app.test_client()

        # 白名单外程序与含 shell 元字符参数被拒绝，且不会触发 subprocess
        with mock.patch.object(detailed_mod.subprocess, 'run') as mock_run:
            r1 = client.post('/api/execute_single_function', json={'program': 'rm -rf /', 'stock_code': '600000'})
            self.assertFalse(r1.get_json()['success'])
            r2 = client.post('/api/execute_single_function', json={'program': 'data_collector.py', 'stock_code': '600000;id'})
            self.assertFalse(r2.get_json()['success'])
            r3 = client.post('/api/execute_single_function', json={'program': 'data_collector.py;whoami', 'stock_code': '600000'})
            self.assertFalse(r3.get_json()['success'])
            mock_run.assert_not_called()

        # query_data 数据结构键集合保持不变
        stock_dir = self.tmp_path / '600000.SH'
        stock_dir.mkdir(parents=True, exist_ok=True)
        (stock_dir / '600000.SH_qfq.csv').write_text('date,close\n2026-12-01,10.0\n', encoding='utf-8')
        with mock.patch.object(detailed_mod, '_get_data_root', return_value=str(self.tmp_path)):
            qr = client.post('/api/detailed_function', json={
                'function_type': 'query_data', 'data_type': 'daily', 'stock_code': '600000'
            })
            payload = qr.get_json()
            self.assertTrue(payload['success'])
            items = json.loads(payload['output'])
            self.assertTrue(len(items) > 0)
            for item in items:
                self.assertEqual(
                    set(item.keys()),
                    {'file_name', 'exists', 'modified_time', 'content', 'update_frequency'},
                )
            qfq_entry = next(x for x in items if x['file_name'] == '600000.SH_qfq.csv')
            self.assertTrue(qfq_entry['exists'])

    # 3. utils.py 自实现路径无 TA-Lib 时可正常运行（不因 ndarray.rolling 崩溃）
    def test_utils_pure_python_fallback_adx_mfi_and_derived(self):
        import utils

        n = 80
        dates = pd.date_range('2026-01-01', periods=n, freq='B')
        close = np.linspace(10.0, 18.0, n) + np.sin(np.arange(n) * 0.4) * 0.5
        df = pd.DataFrame({
            'date': dates.strftime('%Y-%m-%d'),
            'open': close - 0.1,
            'high': close + 0.35,
            'low': close - 0.35,
            'close': close,
            'volume': np.linspace(1_000_000, 2_500_000, n),
        })

        with mock.patch.object(utils, 'talib_available', False):
            out = utils.calculate_technical_indicators(df)

        for col in ('ADX', 'MFI', 'BIAS5', 'BIAS10', 'BIAS20', 'DMA', 'PSY',
                    'MACD_hist_change', 'Price_MA5_Ratio', 'Volume_VOL5_Ratio', 'BB_pctB',
                    'VWAP', 'Volatility'):
            self.assertIn(col, out.columns, msg=f'缺少指标列 {col}')
        self.assertTrue(pd.notna(out['ADX'].iloc[-1]))
        self.assertTrue(pd.notna(out['MFI'].iloc[-1]))

    # 4. updater.py 单一自定义镜像拒绝自认证 SHA256 与按 job_id 隔离取消
    def test_updater_custom_mirror_no_self_cert_and_job_cancel_isolation(self):
        import updater

        release = {'assets': [{'name': 'Floe-setup.exe'}]}
        asset = {'name': 'Floe-setup.exe'}
        fake_sums = ('a' * 64) + '  Floe-setup.exe\n'

        def fake_fetch(url, timeout=6.0, use_proxy_helper=False):
            if url.startswith('https://evil.mirror.example/'):
                return fake_sums
            raise RuntimeError('mirror unavailable')

        with mock.patch.object(updater, '_fetch_text_via_url', side_effect=fake_fetch):
            sha, src = updater.resolve_expected_sha256(
                release, asset, 'v2.3.1', custom_mirror='https://evil.mirror.example'
            )
        self.assertEqual(sha, '')
        self.assertEqual(src, '')

        # 按 job_id 隔离：取消旧 job_id 不影响新 job_id
        updater._CANCEL_EVENT.clear()
        with updater._STATE_LOCK:
            updater._JOB_CANCEL_EVENTS.clear()
            updater._UPDATE_STATE['job_id'] = 'job-new'
        old_ev = updater._get_job_cancel_event('job-old')
        new_ev = updater._get_job_cancel_event('job-new')
        old_ev.set()
        self.assertTrue(updater._is_job_cancelled('job-old'))
        self.assertFalse(updater._is_job_cancelled('job-new'))
        new_ev.set()
        self.assertTrue(updater._is_job_cancelled('job-new'))
        with updater._STATE_LOCK:
            updater._JOB_CANCEL_EVENTS.clear()
            updater._UPDATE_STATE['job_id'] = ''

    # 5. user_settings.py 从 api 模式切回 ollama 模式恢复初始 fallback_models
    def test_user_settings_restores_initial_fallback_models(self):
        import user_settings

        settings_file = self.tmp_path / 'user_settings.json'
        fake_cfg = {
            'provider': 'ollama',
            'model': 'qwen3.6:35b',
            'base_url': 'http://localhost:11434',
            'fallback_models': ['qwen3.5:35b', 'qwen3:30b'],
            'api_key': '',
        }
        snapshot_map = dict(user_settings._INITIAL_FALLBACK_MODELS_BY_CFG)
        try:
            with mock.patch.object(user_settings, 'install_llm_bridge'):
                settings_file.write_text(json.dumps({
                    'ai': {
                        'provider': 'api',
                        'api_key': 'sk-test-1234',
                        'api_base': 'https://api.deepseek.com',
                        'api_model': 'deepseek-chat',
                    }
                }), encoding='utf-8')
                user_settings.apply_ai_settings(fake_cfg, path=str(settings_file))
                self.assertEqual(fake_cfg['provider'], 'api')
                self.assertEqual(fake_cfg['fallback_models'], [])

                settings_file.write_text(json.dumps({
                    'ai': {
                        'provider': 'ollama',
                        'ollama_base_url': 'http://localhost:11434',
                        'ollama_model': 'qwen3.6:35b',
                    }
                }), encoding='utf-8')
                user_settings.apply_ai_settings(fake_cfg, path=str(settings_file))
                self.assertEqual(fake_cfg['provider'], 'ollama')
                self.assertEqual(fake_cfg['fallback_models'], ['qwen3.5:35b', 'qwen3:30b'])
        finally:
            user_settings._INITIAL_FALLBACK_MODELS_BY_CFG.clear()
            user_settings._INITIAL_FALLBACK_MODELS_BY_CFG.update(snapshot_map)

    # 6. tushare_client.py 不含硬编码真实 token 且 get_pro_pool 按配置复用单例
    def test_tushare_client_no_hardcoded_tokens_and_singleton_pool(self):
        import tushare_client

        self.assertEqual(tushare_client.PRIMARY_TOKEN, 'YOUR_TUSHARE_TOKEN')
        self.assertEqual(tushare_client.BACKUP_TOKENS, [])
        tushare_client._POOLS_BY_TOKENS.clear()
        try:
            with mock.patch.object(tushare_client, 'resolve_tokens',
                                   return_value=['tok-primary-123', 'tok-backup-456']):
                p1 = tushare_client.get_pro_pool()
                p2 = tushare_client.get_pro_pool()
                self.assertIs(p1, p2)

            with mock.patch.object(tushare_client, 'resolve_tokens',
                                   return_value=['tok-primary-999']):
                p3 = tushare_client.get_pro_pool()
                self.assertIsNot(p1, p3)
        finally:
            tushare_client._POOLS_BY_TOKENS.clear()

    # 7. shenwan_config import * 正常及行业均值为 None/NaN 不崩溃
    def test_shenwan_config_star_import_and_null_thresholds_safe(self):
        import shenwan_config
        from shenwan_config.shenwan_industry_thresholds import ShenwanIndustryThresholds

        ns = {}
        exec('from shenwan_config import *', ns)
        self.assertIn('STOCK_TICKERS', ns)
        self.assertNotIn('TRADING_RECORDS', shenwan_config.__all__)

        mgr = ShenwanIndustryThresholds.__new__(ShenwanIndustryThresholds)
        mgr.industry_averages = {}
        mgr.level1_data = None

        avg_res = mgr._build_thresholds_from_average({
            '行业代码': '850111.SI',
            '市盈率TTM_25分位': None,
            '市盈率TTM_中位数': float('nan'),
            '股息率_平均': None,
            '市值_中位数': None,
            '净利润增长率_平均': None,
        })
        self.assertEqual(avg_res['pe_low'], 20.0)
        self.assertEqual(avg_res['cap_medium'], 100.0)

        lvl1_res = mgr._build_thresholds_from_level1({
            '行业名称': '电子',
            '静态市盈率': None,
            '市净率': float('nan'),
            '静态股息率': None,
        })
        self.assertEqual(lvl1_res['pe_medium'], 30.0)
        self.assertEqual(lvl1_res['pb_medium'], 2.5)
        self.assertEqual(lvl1_res['dividend_medium'], 2.0)

    # 8. intraday_15m 异常回退缓存 & exchange 全部出错显式抛异常
    def test_intraday_15m_fallback_and_exchange_raises_on_all_errors(self):
        import data_hub
        import intraday_15m
        from data_hub.providers import exchange as ex_mod

        ticker = '600000.SH'
        intraday_dir = self.tmp_path / '15m'
        intraday_dir.mkdir(parents=True, exist_ok=True)
        cached_df = pd.DataFrame([{
            'datetime': '2026-12-01 15:00',
            'date': '2026-12-01',
            'open': 10.4,
            'high': 10.6,
            'low': 10.3,
            'close': 10.5,
            'volume': 1000.0,
            'amount': 10500.0,
        }])
        cached_df.to_csv(intraday_dir / f'{ticker}_15m.csv', index=False, encoding='utf-8-sig')

        with mock.patch.object(data_hub, 'fetch_with_source',
                               side_effect=RuntimeError('network timeout')):
            df, src = intraday_15m.ensure_stock_15m(
                ticker,
                data_dir=str(self.tmp_path),
                intraday_dir=str(intraday_dir),
                force=True,
            )
        self.assertIsNotNone(df)
        self.assertFalse(df.empty)
        self.assertEqual(src, 'cache_fallback')

        with mock.patch.object(ex_mod.ak, 'stock_margin_detail_sse', side_effect=RuntimeError('SSE down')):
            with self.assertRaises(RuntimeError):
                ex_mod.fetch_stock_margin_exchange('600000.SH', start_date='20261201', end_date='20261202')

    # 9. templates/index.html sanitizeHtml XSS 剥离与合法内容保留
    @unittest.skipUnless(shutil.which('node'), '需要 Node 验证前端 XSS 净化逻辑')
    def test_frontend_sanitize_html_strips_xss_and_preserves_safe_markdown(self):
        html_src = (PROJECT_ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        start = html_src.index('const _SAFE_HTML_DROP_TAGS = new Set([')
        end = html_src.index('function getClientAppVersion()', start)
        sanitize_code = html_src[start:end]

        node_script = r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');

// 构造极简 DOM 模型来真实执行 sanitizeHtml 里的 DOMParser + walk 逻辑
function parseAttrs(raw) {
  const attrs = [];
  const re = /([a-zA-Z_:][\w:.-]*)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let m;
  while ((m = re.exec(raw)) !== null) {
    attrs.push({ name: m[1], value: m[2] ?? m[3] ?? m[4] ?? '' });
  }
  return attrs;
}

class MiniNode {
  constructor(nodeType, tagName = '', text = '') {
    this.nodeType = nodeType;
    this.tagName = tagName.toUpperCase();
    this.text = text;
    this.attributes = [];
    this.childNodes = [];
    this.parentNode = null;
  }
  appendChild(ch) { ch.parentNode = this; this.childNodes.push(ch); }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.childNodes = this.parentNode.childNodes.filter(c => c !== this);
  }
  removeAttribute(name) {
    const target = String(name).toLowerCase();
    this.attributes = this.attributes.filter(a => a.name.toLowerCase() !== target);
  }
  hasAttribute(name) {
    const target = String(name).toLowerCase();
    return this.attributes.some(a => a.name.toLowerCase() === target);
  }
  getAttribute(name) {
    const target = String(name).toLowerCase();
    const found = this.attributes.find(a => a.name.toLowerCase() === target);
    return found ? found.value : null;
  }
  setAttribute(name, val) {
    const target = String(name).toLowerCase();
    const found = this.attributes.find(a => a.name.toLowerCase() === target);
    if (found) found.value = String(val);
    else this.attributes.push({ name, value: String(val) });
  }
  get innerHTML() {
    return this.childNodes.map(c => {
      if (c.nodeType === 3) return c.text;
      const t = c.tagName.toLowerCase();
      const attrStr = c.attributes.map(a => ` ${a.name}="${a.value}"`).join('');
      return `<${t}${attrStr}>${c.innerHTML}</${t}>`;
    }).join('');
  }
}

class MiniDOMParser {
  parseFromString(html) {
    const body = new MiniNode(1, 'BODY');
    const stack = [body];
    const tokenRe = /<\/?([a-zA-Z][\w-]*)([^>]*)>|([^<]+)/g;
    let m;
    while ((m = tokenRe.exec(html)) !== null) {
      if (m[3]) {
        stack[stack.length - 1].appendChild(new MiniNode(3, '', m[3]));
      } else if (m[0].startsWith('</')) {
        const tag = m[1].toUpperCase();
        while (stack.length > 1) {
          const top = stack.pop();
          if (top.tagName === tag) break;
        }
      } else {
        const el = new MiniNode(1, m[1]);
        el.attributes = parseAttrs(m[2] || '');
        stack[stack.length - 1].appendChild(el);
        if (!m[2].trim().endsWith('/') && m[1].toLowerCase() !== 'img') {
          stack.push(el);
        }
      }
    }
    return { body };
  }
}

const context = {
  DOMParser: MiniDOMParser,
  escapeHtml: (s) => String(s).replace(/</g, '&lt;').replace(/>/g, '&gt;'),
};
vm.createContext(context);
vm.runInContext(CODE, context);

const dirty = '<h1>标题</h1><script>alert(1)</script><img src="https://ok.example/a.png" onerror="alert(2)"><a href="javascript:alert(3)">坏链接</a><a href="https://example.com">好链接</a><table><tr><td>99.5</td></tr></table><pre><code>x=1</code></pre>';
const clean = context.sanitizeHtml(dirty);
assert(!clean.includes('<script'), '应移除 script 标签');
assert(!clean.includes('onerror'), '应移除 on* 事件属性');
assert(!clean.includes('javascript:'), '应移除 javascript: 协议链接');
assert(clean.includes('<h1>标题</h1>'), '应保留标题');
assert(clean.includes('<table><tr><td>99.5</td></tr></table>'), '应保留表格');
assert(clean.includes('<pre><code>x=1</code></pre>'), '应保留代码块');
assert(clean.includes('rel="noopener noreferrer"'), '外链应补充安全属性');
console.log('OK');
""".replace('CODE', json.dumps(sanitize_code))

        proc = subprocess.run([shutil.which('node'), '-e', node_script], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
        self.assertEqual(proc.stdout.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
