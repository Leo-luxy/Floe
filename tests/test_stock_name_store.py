# -*- coding: utf-8 -*-
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

import numpy as np
import pandas as pd

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


class StockNameStoreTests(unittest.TestCase):
    """永久股票名称表核心读写、隔离、优先级与批量补全测试。"""

    def test_store_validation_isolation_and_atomic_write(self):
        import app_paths
        import stock_name_store as sns

        with tempfile.TemporaryDirectory() as tmp:
            # 自定义 data_dir 必须隔离到 tmp/stock_names.json，不能指向默认用户路径
            self.assertEqual(
                os.path.abspath(sns.resolve_store_path(tmp)),
                os.path.abspath(os.path.join(tmp, 'stock_names.json')),
            )
            self.assertEqual(
                os.path.abspath(sns.resolve_store_path(app_paths.get_data_dir())),
                os.path.abspath(app_paths.get_stock_names_file()),
            )

            self.assertFalse(sns.is_valid_stock_name('', '600519.SH'))
            self.assertFalse(sns.is_valid_stock_name('-', '600519.SH'))
            self.assertFalse(sns.is_valid_stock_name('600519', '600519.SH'))
            self.assertFalse(sns.is_valid_stock_name('600519.SH', '600519.SH'))
            self.assertTrue(sns.is_valid_stock_name('贵州茅台', '600519.SH'))

            updated = sns.upsert_stock_names(
                {
                    '600519': '贵州茅台',
                    '000001.SZ': '-',
                    '300750.SZ': '300750.SZ',
                    'bad': '无效',
                },
                data_dir=tmp,
            )
            self.assertEqual(updated, {'600519.SH': '贵州茅台'})

            # 不覆盖已有项
            self.assertFalse(sns.set_stock_name('600519.SH', '茅台改', data_dir=tmp, overwrite=False))
            self.assertEqual(sns.load_stock_names(data_dir=tmp)['600519.SH'], '贵州茅台')
            # 允许覆盖
            self.assertTrue(sns.set_stock_name('600519.SH', '贵州茅台A', data_dir=tmp, overwrite=True))
            self.assertEqual(sns.load_stock_names(data_dir=tmp)['600519.SH'], '贵州茅台A')

    def test_local_source_priority_and_auto_persist(self):
        import api.watchlist as wl_api
        import stock_name_store as sns

        with tempfile.TemporaryDirectory() as tmp:
            # 构造 company_basic.json 与 backtest_results_*.csv
            c_dir = pathlib.Path(tmp) / '000858.SZ'
            c_dir.mkdir(parents=True)
            (c_dir / '000858.SZ_company_basic.json').write_text(
                json.dumps({'basic_info': {'公司简称': '五粮液'}}, ensure_ascii=False),
                encoding='utf-8',
            )
            pd.DataFrame([
                {'ticker': '300750.SZ', 'company_name': '宁德时代'},
                {'ticker': '002415.SZ', 'company_name': '002415.SZ'},
            ]).to_csv(pathlib.Path(tmp) / 'backtest_results_simple_20261120.csv', index=False, encoding='utf-8-sig')

            # 在永久表预置 600519.SH（优先级高于 watchlist 同名）
            sns.set_stock_name('600519.SH', '贵州茅台(永久表)', data_dir=tmp)

            with mock.patch.object(
                wl_api,
                'load_watchlist',
                return_value=[('600519.SH', '贵州茅台(自选)'), ('000001.SZ', '平安银行')],
            ):
                resolved = sns.resolve_stock_names(
                    ['600519.SH', '000001.SZ', '000858.SZ', '300750.SZ', '002415.SZ'],
                    allow_remote=False,
                    data_dir=tmp,
                )

            self.assertEqual(resolved['600519.SH'], '贵州茅台(永久表)')
            self.assertEqual(resolved['000001.SZ'], '平安银行')
            self.assertEqual(resolved['000858.SZ'], '五粮液')
            self.assertEqual(resolved['300750.SZ'], '宁德时代')
            self.assertNotIn('002415.SZ', resolved)

            persisted = sns.load_stock_names(data_dir=tmp)
            self.assertEqual(persisted['000001.SZ'], '平安银行')
            self.assertEqual(persisted['000858.SZ'], '五粮液')
            self.assertEqual(persisted['300750.SZ'], '宁德时代')

    def test_batch_remote_lookup_and_zero_network_cache_hit(self):
        import api.watchlist as wl_api
        import stock_name_store as sns

        class _FakeBatchResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return (
                    'v_sh600519="1~贵州茅台~600519~1500.00~1490.00~";\n'
                    'v_sz000858="51~五 粮 液~000858~140.00~139.00~";'
                ).encode('gbk')

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(wl_api, 'load_watchlist', return_value=[]), \
                 mock.patch('urllib.request.urlopen', return_value=_FakeBatchResp()) as mock_open:
                first = sns.resolve_stock_names(['600519.SH', '000858.SZ'], allow_remote=True, data_dir=tmp)
                self.assertEqual(first, {'600519.SH': '贵州茅台', '000858.SZ': '五 粮 液'})
                self.assertEqual(mock_open.call_count, 1)

            # 第二次查询必须直接命中永久表，零网络请求
            with mock.patch.object(wl_api, 'load_watchlist', return_value=[]), \
                 mock.patch('urllib.request.urlopen', side_effect=AssertionError('不应再次请求网络')):
                second = sns.resolve_stock_names(['600519.SH', '000858.SZ'], allow_remote=True, data_dir=tmp)
                self.assertEqual(second, {'600519.SH': '贵州茅台', '000858.SZ': '五 粮 液'})


class BacktestTradingAndWatchlistIntegrationTests(unittest.TestCase):
    """回测、买卖台账、关注池与备份接口集成测试。"""

    def test_watchlist_update_and_stock_name_endpoints(self):
        import web_ui
        import api.watchlist as wl_api
        import stock_name_store as sns

        with tempfile.TemporaryDirectory() as tmp:
            wl_file = os.path.join(tmp, 'watchlist.py')
            data_dir = os.path.join(tmp, 'data')
            os.makedirs(data_dir, exist_ok=True)
            with open(wl_file, 'w', encoding='utf-8') as fh:
                fh.write("WATCHLIST = [('300433.SZ', '蓝思科技')]\n")

            with mock.patch.object(wl_api, 'WATCHLIST_FILE', wl_file), \
                 mock.patch.object(wl_api, 'DATA_DIR', data_dir):
                client = web_ui.app.test_client()

                resp_map = client.get('/api/stock_names').get_json()
                self.assertTrue(resp_map['success'])
                self.assertEqual(resp_map['data'].get('300433.SZ'), '蓝思科技')

                resp_upd = client.post(
                    '/api/watchlist/update_name',
                    json={'stock_code': '300433.SZ', 'stock_name': '蓝思新名'},
                ).get_json()
                self.assertTrue(resp_upd['success'])
                self.assertEqual(sns.load_stock_names(data_dir=data_dir).get('300433.SZ'), '蓝思新名')

                resp_one = client.get('/api/stock_name/300433?offline=1').get_json()
                self.assertTrue(resp_one['success'])
                self.assertEqual(resp_one['stock_code'], '300433.SZ')
                self.assertEqual(resp_one['name'], '蓝思新名')

    def test_backtest_report_repair_stock_list_and_selected_performance(self):
        import web_ui
        import api.backtest as bt
        import api.stock_selection as sel_api
        import api.watchlist as wl_api
        import backtest_all_stocks as bas
        import selection_result_store as store
        import stock_name_store as sns

        with tempfile.TemporaryDirectory() as tmp:
            sel_dir = pathlib.Path(tmp) / 'stocks_filter'
            data_dir = pathlib.Path(tmp) / 'data'
            sel_dir.mkdir()
            (data_dir / '300433.SZ').mkdir(parents=True)

            # 1. 验证 add_company_names_to_report 能修复已存在简称列但填了代码占位符的表格
            sns.set_stock_name('600519.SH', '贵州茅台', data_dir=str(data_dir))
            sns.set_stock_name('300433.SZ', '蓝思科技', data_dir=str(data_dir))
            report_md = (
                "## 可入场（1只）\n\n"
                "| 股票代码 | 公司简称 | 状态 | 入场日期 |\n"
                "| :--- | :--- | :--- | :--- |\n"
                "| 600519.SH | 600519.SH | 可入场 | 2026-11-20 |\n"
            )
            with mock.patch.object(bt, 'DATA_DIR', str(data_dir)):
                fixed_md = bt.add_company_names_to_report(report_md)
            self.assertIn('| 600519.SH | 贵州茅台 | 可入场 |', fixed_md)

            # 2. 构造图表文件与行情，验证 /get_stock_list 与 /get_selected_performance
            (data_dir / '300433.SZ' / '300433.SZ_backtest_simple_20261120.png').write_bytes(b'PNG')
            dates = pd.bdate_range(end='2026-11-20', periods=160)
            prices = 10.0 * np.exp(np.linspace(0.0, 0.9, 160))
            pd.DataFrame({
                'date': dates.strftime('%Y-%m-%d'),
                'open': prices * 0.995,
                'high': prices * 1.01,
                'low': prices * 0.99,
                'close': prices,
                'volume': np.concatenate([np.full(150, 1000.0), np.full(10, 3500.0)]),
            }).to_csv(data_dir / '300433.SZ' / '300433.SZ_qfq.csv', index=False)

            first_asof = dates[-5].strftime('%Y%m%d')
            first_iso = dates[-5].strftime('%Y-%m-%d')
            out_csv = str(sel_dir / 'final_holdings.csv')
            df_hold = pd.DataFrame([
                ['300433.SZ', first_iso, '20.0', first_iso, '20.0', '0.0', 'final_close', first_asof, '2026-11-14 18:00:00'],
            ], columns=['股票代码', '入场日期', '入场价格', '当前日期', '当前价格', '收益', '离场类型', '数据截止日', '处理时间'])
            df_hold.to_csv(out_csv, index=False, encoding='utf-8-sig')
            with open(out_csv, 'rb') as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
            store.archive_daily(out_csv, {
                'completed': True, 'valid': True, 'void': False, 'state': 'completed',
                'degraded': False, 'data_asof': first_asof, 'holdings': 1, 'processed': 1,
                'csv_sha256': digest,
            })

            with mock.patch.object(sel_api, 'SELECTION_DIR', str(sel_dir)), \
                 mock.patch.object(bt, 'DATA_DIR', str(data_dir)), \
                 mock.patch.object(bas, 'DATA_DIR', str(data_dir)), \
                 mock.patch.object(bas, 'get_all_stocks', return_value=['300433.SZ']), \
                 mock.patch.object(bas, 'expected_trade_date', side_effect=RuntimeError('skip')), \
                 mock.patch.object(wl_api, 'load_watchlist', return_value=[]):
                client = web_ui.app.test_client()
                list_resp = client.get('/api/backtest/get_stock_list?mode=simple').get_json()
                self.assertTrue(list_resp['success'])
                self.assertEqual(list_resp['stocks'][0]['name'], '蓝思科技')

                perf_resp = client.get('/api/backtest/get_selected_performance?mode=simple').get_json()
                self.assertTrue(perf_resp['success'])
                self.assertEqual(perf_resp['data'][0]['company_name'], '蓝思科技')

    def test_trading_closed_non_watchlist_stock_gets_name_and_persists(self):
        import web_ui
        import api.trading as tr_api
        import api.watchlist as wl_api
        import stock_name_store as sns

        class _FakeGtResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return 'v_sz002939="51~长城证券~002939~8.65~8.50~8.52~";'.encode('gbk')

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, 'data')
            os.makedirs(data_dir, exist_ok=True)
            tr_file = os.path.join(tmp, 'trading_records.py')
            with open(tr_file, 'w', encoding='utf-8') as fh:
                fh.write(
                    "TRADING_RECORDS = {\n"
                    "    '002939.SZ': [\n"
                    "        {'date': '2026-11-10', 'type': 'buy', 'price': 8.0, 'shares': 100},\n"
                    "        {'date': '2026-11-12', 'type': 'sell', 'price': 8.6, 'shares': 100},\n"
                    "    ]\n"
                    "}\n"
                )

            with mock.patch.object(tr_api, 'TRADING_RECORDS_FILE', tr_file), \
                 mock.patch.object(tr_api, 'DATA_DIR', data_dir), \
                 mock.patch.object(wl_api, 'load_watchlist', return_value=[]), \
                 mock.patch('urllib.request.urlopen', return_value=_FakeGtResp()):
                client = web_ui.app.test_client()
                summary = client.get('/api/trading_portfolio_summary').get_json()
                self.assertTrue(summary['success'])
                self.assertEqual(summary['stocks'][0]['name'], '长城证券')
                # 名称已沉淀入永久表
                self.assertEqual(sns.load_stock_names(data_dir=data_dir).get('002939.SZ'), '长城证券')

                # 离线读取单股记录也能直接返回永久表中的名称
                rec_resp = client.get('/api/trading_records/002939?offline=1').get_json()
                self.assertTrue(rec_resp['success'])
                self.assertEqual(rec_resp['stock_name'], '长城证券')

    def test_settings_backup_includes_stock_names_json(self):
        import web_ui
        import app_paths
        import api.settings as set_api
        import user_settings as us

        with tempfile.TemporaryDirectory() as tmp:
            settings_file = os.path.join(tmp, 'user_settings.json')
            wl_file = os.path.join(tmp, 'watchlist.py')
            tr_file = os.path.join(tmp, 'trading_records.py')
            sn_file = os.path.join(tmp, 'stock_names.json')

            with open(settings_file, 'w', encoding='utf-8') as fh:
                json.dump({'ai': {}}, fh)
            with open(wl_file, 'w', encoding='utf-8') as fh:
                fh.write('WATCHLIST = []\n')
            with open(tr_file, 'w', encoding='utf-8') as fh:
                fh.write('TRADING_RECORDS = {}\n')
            with open(sn_file, 'w', encoding='utf-8') as fh:
                json.dump({'600519.SH': '贵州茅台'}, fh, ensure_ascii=False)

            with mock.patch.object(us, 'resolve_settings_file', return_value=settings_file), \
                 mock.patch.object(us, 'save_user_settings'), \
                 mock.patch.object(us, 'apply_ai_settings'), \
                 mock.patch.object(app_paths, 'get_watchlist_file', return_value=wl_file), \
                 mock.patch.object(app_paths, 'get_trading_records_file', return_value=tr_file), \
                 mock.patch.object(app_paths, 'get_stock_names_file', return_value=sn_file), \
                 mock.patch.object(set_api.config, 'AI_CONFIG', {}):
                client = web_ui.app.test_client()
                export_resp = client.get('/api/settings/export_backup')
                self.assertEqual(export_resp.status_code, 200)
                zip_bytes = export_resp.data

                with zipfile.ZipFile(io.BytesIO(zip_bytes), 'r') as zf:
                    self.assertIn('stock_names.json', zf.namelist())
                    self.assertEqual(json.loads(zf.read('stock_names.json').decode('utf-8')), {'600519.SH': '贵州茅台'})

                os.remove(sn_file)
                import_resp = client.post(
                    '/api/settings/import_backup',
                    data={'file': (io.BytesIO(zip_bytes), 'backup.zip')},
                    content_type='multipart/form-data',
                ).get_json()
                self.assertTrue(import_resp['success'])
                self.assertIn('stock_names.json', import_resp['restored'])
                with open(sn_file, 'r', encoding='utf-8') as fh:
                    self.assertEqual(json.load(fh), {'600519.SH': '贵州茅台'})

    @unittest.skipUnless(shutil.which('node'), '需要Node验证前端名称显示逻辑')
    def test_frontend_trading_and_backtest_name_display(self):
        css = (PROJECT_ROOT / 'static' / 'css' / 'workbench.css').read_text(encoding='utf-8')
        self.assertIn('.trading-record-list', css)
        self.assertIn('.trading-record-item', css)
        self.assertIn('overflow-x: hidden;', css)

        html = (PROJECT_ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        script_start = html.rindex('<script>') + len('<script>')
        script_end = html.rindex('</script>')
        script_body = html[script_start:script_end]

        harness = """
const vm = require('node:vm');
const nodes = new Map();
function el(id) {
  if (!nodes.has(id)) {
    nodes.set(id, {
      id, innerHTML: '', textContent: '', value: '', style: {}, className: '',
      dataset: {},
      classList: { toggle: () => {}, add: () => {}, remove: () => {}, contains: () => false },
      appendChild: () => {},
      removeAttribute: () => {}
    });
  }
  return nodes.get(id);
}
const context = {
  document: {
    documentElement: { getAttribute: () => 'dark', setAttribute: () => {} },
    getElementById: el,
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: () => ({ className: '', innerHTML: '', style: {}, remove: () => {} })
  },
  window: {},
  localStorage: { getItem: () => null, setItem: () => {} },
  fetch: (url) => {
    if (url.startsWith('/api/trading_records/')) {
      return Promise.resolve({
        json: () => Promise.resolve({
          success: true,
          stock_code: '002939.SZ',
          stock_name: '长城证券',
          records: [
            { date: '2026-11-10', type: 'buy', price: 8.123, shares: 500 },
            { date: '2026-11-15', type: 'sell', price: 8.65, shares: 500 }
          ]
        })
      });
    }
    if (url.startsWith('/api/backtest/get_stock_list')) {
      return Promise.resolve({
        json: () => Promise.resolve({
          success: true,
          stocks: [
            { ticker: '002939.SZ', name: '长城证券', chart_path: '002939.SZ/c.png' },
            { ticker: '600519.SH', name: '600519.SH', chart_path: '600519.SH/c.png' }
          ]
        })
      });
    }
    return Promise.resolve({ json: () => Promise.resolve({ success: true }) });
  },
  setTimeout: () => {},
  clearTimeout: () => {},
  console
};
vm.createContext(context);
vm.runInContext(SOURCE, context);
el('trading-stock-code').value = '002939';
context.loadTradingRecords();
context.loadBacktestStockList();
setImmediate(() => {
  setImmediate(() => {
    console.log(JSON.stringify({
      badge: el('trading-current-badge').textContent,
      currentName: el('trading-current-name').textContent,
      hint: el('trading-input-name-hint').textContent,
      recordsHtml: el('records-container').innerHTML,
      btHtml: el('backtest-stocks-container').innerHTML
    }));
  });
});
""".replace('SOURCE', json.dumps(script_body))

        res = subprocess.run([shutil.which('node'), '-e', harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out['badge'], '002939.SZ')
        self.assertEqual(out['currentName'], '长城证券')
        self.assertIn('长城证券', out['hint'])
        rec_html = out['recordsHtml']
        self.assertIn('trading-record-list', rec_html)
        self.assertIn('trading-record-item', rec_html)
        self.assertNotIn('wb-table', rec_html)
        self.assertIn('8.123 × 500 股', rec_html)
        self.assertIn('8.650 × 500 股', rec_html)
        self.assertIn('¥4,061.50', rec_html)
        self.assertIn('deleteSingleTradingRecord', rec_html)
        self.assertIn('长城证券', out['btHtml'])
        self.assertIn('点击查看回测净值与信号图', out['btHtml'])

    def test_bse_920_and_new_prefixes(self):
        import api.common as common_api
        import api.watchlist as wl_api
        from data_hub.providers import normalize_ticker
        import stock_name_store as sns

        self.assertEqual(normalize_ticker('920001')[0], '920001.BJ')
        self.assertEqual(normalize_ticker('689009')[0], '689009.SH')
        self.assertEqual(common_api.get_exchange_suffix('920001'), '.BJ')
        self.assertEqual(common_api.get_exchange_suffix('689009'), '.SH')
        self.assertEqual(wl_api.normalize_stock_code('920001'), '920001.BJ')
        self.assertEqual(sns.normalize_code('920001'), '920001.BJ')

    def test_rename_st_refresh_and_delisted_protection(self):
        import time
        import api.watchlist as wl_api
        import data_hub
        import stock_name_store as sns

        with tempfile.TemporaryDirectory() as tmp:
            sns.set_stock_name('600111.SH', '旧名股份', data_dir=tmp)
            sns.set_stock_name('600222.SH', '退市保底', data_dir=tmp)

            # 写入超过 7 天的旧 checked_at，触发 refresh_stale
            meta_path = sns._resolve_meta_path(sns.resolve_store_path(tmp))
            with open(meta_path, 'w', encoding='utf-8') as fh:
                json.dump({'checked_at': {'600111.SH': time.time() - 8 * 86400, '600222.SH': time.time() - 8 * 86400}}, fh)

            class _FakeBatchResp:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self):
                    # 600111 变更为 *ST新名；600222 已退市在行情接口不再返回
                    return 'v_sh600111="1~*ST新名~600111~3.20~3.15~";'.encode('gbk')

            with mock.patch.object(wl_api, 'load_watchlist', return_value=[]), \
                 mock.patch('urllib.request.urlopen', return_value=_FakeBatchResp()), \
                 mock.patch.object(data_hub, 'fetch', return_value={}):
                refreshed = sns.resolve_stock_names(
                    ['600111.SH', '600222.SH'],
                    allow_remote=True,
                    data_dir=tmp,
                    refresh_stale=True,
                )

            self.assertEqual(refreshed['600111.SH'], '*ST新名')
            # 退市股无返回时绝不清空已有名称
            self.assertEqual(refreshed['600222.SH'], '退市保底')
            persisted = sns.load_stock_names(data_dir=tmp)
            self.assertEqual(persisted['600111.SH'], '*ST新名')
            self.assertEqual(persisted['600222.SH'], '退市保底')

    def test_delisted_fallback_via_company_basic(self):
        import api.watchlist as wl_api
        import data_hub
        import stock_name_store as sns

        def _fake_fetch(cap, **kwargs):
            if cap == 'stock_realtime_quote':
                raise ValueError('已退市无实时行情')
            if cap == 'stock_company_basic':
                return {'SECURITY_NAME_ABBR': '退市整理'}
            raise AssertionError(f'Unexpected cap: {cap}')

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(wl_api, 'load_watchlist', return_value=[]), \
                 mock.patch.object(data_hub, 'fetch', side_effect=_fake_fetch):
                name = sns.get_stock_name('000999.SZ', allow_remote=True, data_dir=tmp)
                self.assertEqual(name, '退市整理')
                self.assertEqual(sns.load_stock_names(data_dir=tmp).get('000999.SZ'), '退市整理')

    @unittest.skipUnless(shutil.which('node'), '需要Node验证关注池极简表单')
    def test_watchlist_ui_removed_manual_name_input_and_edit_button(self):
        html = (PROJECT_ROOT / 'templates' / 'index.html').read_text(encoding='utf-8')
        i18n = (PROJECT_ROOT / 'static' / 'js' / 'i18n.js').read_text(encoding='utf-8')
        self.assertNotIn('id="watchlist-stock-name"', html)
        self.assertNotIn('promptEditWatchlistName', html)
        self.assertNotIn('名称（留空自动识别）', html)
        self.assertNotIn('名称（留空自动识别）', i18n)

        script_start = html.rindex('<script>') + len('<script>')
        script_end = html.rindex('</script>')
        script_body = html[script_start:script_end]

        harness = """
const vm = require('node:vm');
const nodes = new Map();
function el(id) {
  if (!nodes.has(id)) {
    nodes.set(id, {
      id, innerHTML: '', textContent: '', value: '', style: {}, className: '',
      dataset: {},
      classList: { toggle: () => {}, add: () => {}, remove: () => {}, contains: () => false },
      appendChild: () => {},
      removeAttribute: () => {}
    });
  }
  return nodes.get(id);
}
let postedBody = null;
const context = {
  document: {
    documentElement: { getAttribute: () => 'dark', setAttribute: () => {} },
    getElementById: el,
    querySelectorAll: () => [],
    addEventListener: () => {},
    createElement: () => ({ className: '', innerHTML: '', style: {}, remove: () => {} })
  },
  window: {},
  localStorage: { getItem: () => null, setItem: () => {} },
  fetch: (url, opts) => {
    if (url === '/api/watchlist/add') {
      postedBody = JSON.parse(opts.body);
      return Promise.resolve({
        json: () => Promise.resolve({
          success: true,
          added: { code: '920001.BJ', name: '北交所新股' },
          data: [['920001.BJ', '北交所新股']]
        })
      });
    }
    return Promise.resolve({ json: () => Promise.resolve({ success: true }) });
  },
  setTimeout: () => {},
  clearTimeout: () => {},
  console
};
vm.createContext(context);
vm.runInContext(SOURCE, context);
el('watchlist-stock-code').value = '920001';
context.addToWatchlist();
setImmediate(() => {
  setImmediate(() => {
    console.log(JSON.stringify({
      postedBody,
      norm920: context.normalizeTickerClient('920001'),
      tableHtml: el('watchlist-container').innerHTML
    }));
  });
});
""".replace('SOURCE', json.dumps(script_body))

        res = subprocess.run([shutil.which('node'), '-e', harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr)
        out = json.loads(res.stdout)
        self.assertEqual(out['postedBody'], {'stock_code': '920001', 'stock_name': ''})
        self.assertEqual(out['norm920'], '920001.BJ')
        self.assertIn('北交所新股', out['tableHtml'])
        self.assertNotIn('✎', out['tableHtml'])


if __name__ == '__main__':
    unittest.main()
