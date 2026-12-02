
import json, math, os, sqlite3, tempfile, time, unittest
from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from backend.market import CONFIG, calendar, checked, instrument_config, parse_csv, next_sessions, parse_yahoo
from backend.quant import study
tmp=tempfile.TemporaryDirectory()
os.environ['FIP_DB']=str(Path(tmp.name)/'verify.sqlite')
from backend.app import app, db

def fixture(symbol='BILI',end='2025-03-01',n=520):
    c=instrument_config(symbol)
    days=calendar(c).sessions_in_range('2022-01-01',end)[-n:]
    p=60
    bars=[]
    for i,d in enumerate(days):
        old=p
        p=old*math.exp(.001+.017*math.sin(i*.822)+.014*math.cos(i*.039))
        bars.append([str(d.date()),old,max(old,p)*1.008,min(old,p)*.992,p,1325000+3000*(i%27),p])
    return bars

class CalendarAndModel(unittest.TestCase):
    def test_market_dates(self):
        cn=CONFIG['600487.SH']; us=CONFIG['BILI']
        self.assertEqual(next_sessions(cn,'2026-09-30',1),['2026-10-08'])
        self.assertEqual(next_sessions(us,'2026-11-25',1),['2026-11-27'])
        self.assertEqual(calendar(us).session_close('2026-11-27').hour,18)
        self.assertEqual(calendar(us).session_close('2026-07-02').hour,20)
    def test_ohlc_reject(self):
        for values in [(9,11,10,12,9,12),(9,12,8,10,0,10),(9,12,8,10,99,float('nan'))]:
            with self.assertRaises(ValueError): checked('2025-01-02',*values)
    def test_duplicate_and_weekend_rejection(self):
        for text in ['2025-01-02,9,12,8,10,99,10\n2025-01-02,9,12,8,10,99,10','2025-01-04,9,12,8,10,99,10']:
            with self.assertRaises(ValueError):
                parse_csv('date,open,high,low,close,volume,adj_close\n'+text,CONFIG['BILI'])
    def test_insufficient_samples(self):
        with self.assertRaises(ValueError): study('BILI',fixture(n=100),[],20)
    def test_multi_day_limits_and_gap_guard(self):
        b=fixture(); b.pop(-4)
        r=study('BILI',b,[],5)
        self.assertIsNone(r['snapshot'])
        self.assertIsNone(r['metrics']['M02'])
        self.assertLess(r['windows']['train'][1],r['windows']['cal'][0])
        self.assertLess(r['windows']['cal'][1],r['windows']['test'][0])
        self.assertLessEqual(abs(sum(r['weights'].values())-1),1e-12)
    def test_no_peeking_from_first_held_block(self):
        b=fixture(); r=study('BILI',b,[],3)
        d=r['points'][0]['date']; i=next(i for i,row in enumerate(b) if row[0]==d)
        for row in b[i:]:
            for p in (1,2,3,4,6):row[p]*=1.08
        q=study('BILI',b,[],3)
        self.assertEqual(r['weights'],q['weights'])
        self.assertAlmostEqual(r['points'][0]['estimate'],q['points'][0]['estimate'])
        self.assertAlmostEqual(r['points'][0]['probability'],q['points'][0]['probability'])
        self.assertGreater(abs(r['points'][0]['actual']-q['points'][0]['actual']),.05)
    def test_both_markets_reference_contract(self):
        for s in CONFIG:
            p=fixture(s)
            r=study(s,p,p,1)
            self.assertIsNotNone(r['metrics']['M02'])
            self.assertEqual(r['metrics']['M04-F']['coverage'],1)
            self.assertGreater(r['metrics']['M00']['interval_width'],0)
            self.assertTrue(0<=r['metrics']['M00']['interval_coverage']<=1)
            a=r['snapshot'];self.assertEqual(len(next_sessions(CONFIG[s],a['as_of'],1)),1)
            self.assertLess(a['lo'],a['hi'])
            self.assertGreater(a['probability'],0)
            self.assertLess(a['probability'],1)

class Backend(unittest.TestCase):
    def test_watchlist_adds_and_preserves_examples(self):
        with TestClient(app) as c:
            unknown=c.get('/api/v1/market/000001.SZ')
            self.assertEqual(unknown.status_code,404)
            self.assertEqual(c.post('/api/v1/jobs/sync',json={'symbol':'000001.SZ'}).status_code,404)
            self.assertEqual(c.post('/api/v1/instruments',json={'market':'SH','code':'000001.SZ'}).status_code,422)
            self.assertEqual(c.post('/api/v1/instruments',json={'market':'US','code':'../MSFT'}).status_code,422)
            self.assertEqual(c.post('/api/v1/instruments',json={'market':'SH','code':'600487.SS'}).status_code,409)
            response=c.post('/api/v1/instruments',json={'market':'SZ','code':' 000001.sz ','name':'平安银行'})
            self.assertEqual(response.status_code,201)
            self.assertEqual(response.json()['symbol'],'000001.SZ')
            self.assertEqual(response.json()['currency'],'CNY')
            self.assertEqual(c.post('/api/v1/instruments',json={'market':'SZ','code':'000001','name':'替换名称'}).status_code,409)
        with TestClient(app) as c:
            listing={item['symbol']:item for item in c.get('/api/v1/instruments').json()}
            self.assertTrue({'BILI','600487.SH','000001.SZ'}<=listing.keys())
            self.assertEqual(listing['000001.SZ']['name'],'平安银行')
            self.assertEqual(c.get('/api/v1/market/000001.SZ').json()['config']['ticker'],'000001.SZ')
            self.assertEqual(c.get('/api/v1/intel/events',params={'symbol':'000001.SZ'}).json(),[])
            self.assertEqual(c.get('/api/v1/intel/events',params={'symbol':'UNLISTED'}).status_code,404)

    def test_new_us_symbol_reaches_import_and_backtest(self):
        with TestClient(app) as c:
            added=c.post('/api/v1/instruments',json={'market':'US','code':'brk.b'})
            self.assertEqual(added.status_code,201)
            self.assertEqual(added.json()['symbol'],'BRK-B')
            self.assertEqual(added.json()['currency'],'USD')
            rows=fixture(symbol='BRK-B')
            content='date,open,high,low,close,volume,adj_close\n'+'\n'.join(','.join(map(str,row)) for row in rows)
            response=c.post('/api/v1/import',json={'symbol':'BRK-B','content':content})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()['rows'],len(rows))
            self.assertFalse(c.get('/api/v1/market/BRK-B').json()['config']['ticker'].endswith('.SS'))
            response=c.post('/api/v1/backtests',json={'symbol':'BRK-B','horizon':1})
            self.assertEqual(response.status_code,202)
            job_url='/api/v1/jobs/'+response.json()['id']
            for _ in range(200):
                job=c.get(job_url).json()
                if job['status'] in ('done','failed'): break
                time.sleep(.07)
            self.assertEqual(job['status'],'done',job.get('error'))
            result=c.get('/api/v1/research/BRK-B/1').json()
            self.assertEqual(result['result']['symbol'],'BRK-B')
            self.assertFalse(result['stale'])
            runs=c.get('/api/v1/experiments?symbol=BRK-B').json()
            self.assertEqual([run['run_id'] for run in runs],[result['result']['run_id']])

    def test_gateway_validation_does_not_echo_inputs(self):
        secret='fake-gateway-secret-for-regression-only'
        with TestClient(app) as c:
            cases=[
                c.post('/api/v1/ai/test',json={'api_key':secret,'protocol':secret,'base_url':42}),
                c.post('/api/v1/ai/models',json={'base_url':'https://example.org/v1','api_key':secret,secret:'unknown'}),
                c.post('/api/v1/ai/analyze',content='{"api_key":"'+secret+'",',headers={'Content-Type':'application/json'}),
            ]
            for response in cases:
                self.assertEqual(response.status_code,422)
                self.assertNotIn(secret,response.text)
                self.assertEqual(response.headers['Cache-Control'],'no-store')
            self.assertEqual(c.post('/api/v1/ai/models',json={'api_key':secret},headers={'Origin':'https://other.example'}).status_code,403)
            self.assertEqual(c.get('/intel').status_code,200)

    def test_bad_origin_and_payload(self):
        c=TestClient(app)
        self.assertEqual(c.post('/api/v1/backtests',json={'symbol':'BILI','horizon':1},headers={'Origin':'https://example.invalid'}).status_code,403)
        self.assertEqual(c.post('/api/v1/backtests',json={'symbol':'BILI','horizon':2}).status_code,422)
        self.assertEqual(c.get('/api/v1/health',headers={'Host':'example.invalid'}).status_code,400)
    def test_empty_import_async_replay_immutable(self):
        c=TestClient(app)
        spec={'symbol':'BILI','horizon':1}
        self.assertEqual(c.post('/api/v1/backtests',json=spec).status_code,409)
        self.assertEqual(c.get('/api/v1/research/BILI/1').json(),{'result':None,'stale':False})
        b=fixture()
        header='date,open,high,low,close,volume,adj_close\n'
        content=header+'\n'.join(','.join(map(str,row)) for row in b)
        self.assertEqual(c.post('/api/v1/import',json=dict(symbol='BILI',content='abc invalid blob')).status_code,422)
        self.assertEqual(c.post('/api/v1/import',json=dict(symbol='BILI',content=content)).json()['rows'],len(b))
        def run():
            response=c.post('/api/v1/backtests',json=spec)
            self.assertEqual(response.status_code,202)
            jid=response.json()['id']
            for _ in range(100):
                res=c.get('/api/v1/jobs/'+jid).json()
                if res['status']=='done': return res['summary']
                if res['status']=='failed': self.fail(res['error'])
                time.sleep(.07)
            self.fail('job timeout')
        q=run(); self.assertFalse(q['cached'])
        qq=run();self.assertEqual(q['run_id'],qq['run_id']); self.assertTrue(qq['cached'])
        c.close()
        with TestClient(app) as c:
            self.assertEqual(c.get('/api/v1/experiments/'+q['run_id']).json()['snapshot']['as_of'],b[-1][0])
        with db() as cx:
            with self.assertRaises(sqlite3.DatabaseError): cx.execute('UPDATE runs SET result=? WHERE id=?',('{}',q['run_id']))

