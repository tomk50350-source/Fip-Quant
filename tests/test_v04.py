"""V0.4 regression fixtures. These tests use no live financial or AI requests."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.credentials import WindowsVault
from backend.event_quality import collapse_events, stock_relevance
from backend.fundamentals import parse_bili, parse_hengtong, sec_observations
from backend.intelligence import Event, Store, stamp
from backend.market import CONFIG, calendar, next_sessions
from backend.model_validation import price_gate, probability_gate, recent_matured
from backend.predictions import PredictionArchive
from backend.providers import build_provider_router
from backend.quant import fmat
from backend.research_candidates import garch_volatility
from backend.research_data import point_in_time_features


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class TestVault:
    supported = True

    def __init__(self):
        self.records = {}

    def read(self, reference):
        return self.records.get(reference)

    def write(self, reference, value):
        self.records[reference] = value

    def remove(self, reference):
        self.records.pop(reference, None)


class ProviderTests(unittest.TestCase):
    def test_three_agents_use_distinct_saved_gateways(self):
        trace = []
        def upstream(req):
            host=req.url.host
            if req.method=='GET':
                return httpx.Response(200,json={'data':[{'id':'good-model'}]})
            trace.append((host,req.url.path,json.loads(req.content)['model']))
            answers={
                'intel.example':{'direction':'positive','relevance':.9,'magnitude':.4,'horizon_days':1,
                                 'evidence':'verified excerpt','reasoning':'Only the excerpt is used.'},
                'audit.example':{'verdict':'supported','evidence':'verified excerpt','reason':'matches the fixture'},
                'research.example':{'hypothesis':'test a hypothesis','data':'daily fixture',
                                     'method':'time split','reject_if':'score worsens'},
            }
            answer=json.dumps(answers[host])
            body={'choices':[{'message':{'content':answer}}]} if req.url.path.endswith('/completions') else {'output_text':answer}
            return httpx.Response(200,json={**body,'usage':{'total_tokens':37}})

        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'providers.sqlite'
            event_store=Store(db)
            event_store.add([Event(symbol='BILI',source='fixture',category='news',title='Synthetic evidence',
                                   summary='verified excerpt',url='https://example.invalid/news',
                                   published_at='2025-01-01T00:00:00Z')])
            event=event_store.events('BILI',stamp())[0]
            with event_store.connect() as conn:
                conn.execute('CREATE TABLE runs(id TEXT,symbol TEXT,created TEXT,result TEXT)')
                conn.execute('INSERT INTO runs VALUES(?,?,?,?)',('fixture-run','BILI',stamp(),'{}'))
            vault=TestVault()
            proxies=[]
            def make_client(proxy,timeout):
                proxies.append(proxy)
                return httpx.Client(transport=httpx.MockTransport(upstream))
            app=FastAPI()
            app.include_router(build_provider_router(db,lambda symbol: CONFIG[symbol],vault=vault,client_factory=make_client))
            with TestClient(app) as c:
                ids=[]
                for name,host,profile,role in [('intel','intel.example','responses','intelligence'),
                    ('audit','audit.example','chat','audit'),('research','research.example','responses','research')]:
                    dto=dict(name=name,base_url=f'https://{host}/v1',model='default-model',protocol=profile,
                             api_key='fixture-key-for-'+name,proxy_url='https://fixture-proxy.invalid:8443')
                    result=c.post('/api/v1/providers',json=dto)
                    self.assertEqual(result.status_code,201,result.text)
                    self.assertNotIn(dto['api_key'],result.text)
                    identifier=result.json()['id']; ids.append(identifier)
                    saved=c.post('/api/v1/agents/routes/'+role,json=dict(provider=identifier,model=name+'-selected'))
                    self.assertEqual(saved.status_code,200,saved.text)
                response=c.get('/api/v1/providers')
                self.assertEqual(len(response.json()['items']),3)
                self.assertNotIn('fixture-proxy.invalid',response.text)
                self.assertEqual(c.post('/api/v1/providers/models',json={'provider':ids[0]}).json()['models'],['good-model'])
                self.assertEqual(c.post('/api/v1/providers/test',json={'provider':ids[0]}).status_code,422)
                self.assertEqual(c.post('/api/v1/providers/'+ids[0],json={'name':'intel','base_url':'https://other.example/v1'}).status_code,422)
                for role in ('intelligence','audit','research'):
                    body={'agent':role,'symbol':'BILI','consent':True}
                    if role!='research': body['event_id']=event['id']
                    result=c.post('/api/v1/agents/run',json=body)
                    self.assertEqual(result.status_code,200,result.text)
                    self.assertNotIn('fixture-key',result.text)
                self.assertEqual(len(c.get('/api/v1/agents/results?symbol=BILI').json()),3)
            self.assertEqual(trace,[('intel.example','/v1/responses','intel-selected'),
                                   ('audit.example','/v1/chat/completions','audit-selected'),
                                   ('research.example','/v1/responses','research-selected')])
            self.assertTrue(all(p=='https://fixture-proxy.invalid:8443' for p in proxies))
            self.assertNotIn(b'fixture-key',db.read_bytes())

    @unittest.skipUnless(WindowsVault.supported,'requires native Windows')
    def test_native_vault_reopens_under_same_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'vault-scope.sqlite'
            ref=uuid4().hex
            vault=WindowsVault(path)
            try:
                vault.write(ref,{'key':'unit-test-fake-credential','proxy':None})
                self.assertEqual(WindowsVault(path).read(ref)['key'],'unit-test-fake-credential')
                self.assertIsNone(WindowsVault(Path(tmp)/'different.sqlite').read(ref))
            finally:
                vault.remove(ref)
            self.assertIsNone(vault.read(ref))


class SourceTests(unittest.TestCase):
    def test_video_platform_credits_do_not_make_stock_news(self):
        for credit in ('#bilibili#', '｜bilibili｜', '（哔哩哔哩客户端下载）'):
            with self.subTest(credit=credit):
                self.assertFalse(stock_relevance('BILI','哔哩哔哩','本周新番推荐 '+credit,'UP 主分享 '+credit))
                self.assertTrue(stock_relevance('BILI','哔哩哔哩','本季度财报 '+credit,'哔哩哔哩公布收入'))

    def test_english_spelling_identifies_the_listed_company(self):
        for spelling in ('Hengtong Optic-Electric', 'HENGTONG OPTIC ELECTRIC', 'Hengtong Optic–Electric',
                         'Hengtong Optic ‑ Electric', 'Jiangsu Hengtong Optic-Electric Co., Ltd.'):
            with self.subTest(spelling=spelling):
                self.assertTrue(stock_relevance('600487.SH', '亨通光电', 'Company filing', spelling))
        for unrelated in ('Hengtong Group', 'Hengtong Optic-Electrical Parts', 'Telecom industry update'):
            with self.subTest(unrelated=unrelated):
                self.assertFalse(stock_relevance('600487.SH', '亨通光电', unrelated, ''))

    def test_cn_first_quarter_does_not_treat_percentage_as_cny(self):
        text=('证券代码：600487\n2026 年第一季度报告\n单位：元 币种：人民币\n'
              '营业收入 17,790,560,069.79 13,267,951,777.19 34.09\n'
              '归属于上市公司股东的净\n利润\n1,105,364,232.68 556,783,362.25 98.53\n'
              '经营活动产生的现金流量\n净额\n-193,663,046.38 76,648,500.75 -352.66')
        period,_,_,metrics=parse_hengtong(text)
        self.assertEqual(period,'2026Q1')
        self.assertEqual([(v['metric'],v['value'],v['basis']) for v in metrics],
            [('revenue',17790560069.79,'quarter'),('net_income_parent',1105364232.68,'quarter'),
             ('operating_cash_flow',-193663046.38,'quarter')])

    def test_bili_reports_rmb_and_negative_income(self):
        title='Bilibili Inc. Announces Third Quarter 2026 Financial Results'
        period,_,reported,metrics=parse_bili(title+'\nSHANGHAI, China, November 24, 2026\nTotal net revenues were RMB2.1 billion. Net loss was RMB33.1 million.')
        self.assertEqual((period,reported),('2026Q3','2026-11-24'))
        self.assertEqual([(m['value'],m['unit']) for m in metrics],[(2.1e9,'CNY'),(-33.1e6,'CNY')])

    def test_sec_facts_match_accession_form_unit_and_period(self):
        accession='0000000001-26-000123'
        submissions={'cik':'1723690','filings':{'recent':{'accessionNumber':[accession],
                     'acceptanceDateTime':['2026-04-14T20:00:00Z']}}}
        annual={'accn':accession,'start':'2025-01-01','end':'2025-12-31','form':'20-F','val':480_000}
        facts={'cik':1723690,'facts':{'us-gaap':{'Revenues':{'units':{
                 'CNY':[dict(annual,start='2025-10-01',val=12),annual], 'shares':[annual]}}}}}
        data,dates=sec_observations(submissions,facts)
        self.assertEqual(dates[accession],stamp(at('2026-04-14T20:00')))
        self.assertEqual(data[(accession,'2025-12-31','CNY')]['revenue']['value'],480_000)
        self.assertEqual(len(data),1)

    def test_cutoff_blocks_late_duplicate_and_late_ai(self):
        events=[dict(id='one',title='Company announces quarterly results',url='https://news.example/1?utm_source=d',
                     category='news',source='a',published_at=stamp(at('2025-02-03T15:00')),captured_at=stamp(at('2025-02-03T16:00')))]
        events.append({**events[0],'id':'two','url':'https://publisher.example/2','source':'b','captured_at':stamp(at('2025-02-05T22:00'))})
        merged=collapse_events(events)
        self.assertEqual(len(merged),1)
        self.assertEqual(len(merged[0]['source_links']),2)
        reviewed=[dict(event_id='two',available_at=stamp(at('2025-02-05T22:05')),score=.5)]
        values=point_in_time_features('BILI',[['2025-02-03'],['2025-02-05'],['2025-02-06']],[],events,reviewed,True)
        self.assertTrue(np.isnan(values[0,-1]) and np.isnan(values[1,-1]))
        self.assertEqual(values[2,-1],.5)
        self.assertEqual(values[2,3],1)


class DecisionTests(unittest.TestCase):
    def test_benchmark_return_stops_at_calendar_gap(self):
        bars=[[f'day-{i}',100,100,100,100,1,100+i] for i in range(90)]
        benchmark=[row for i,row in enumerate(bars) if i!=65]
        _,matrix=fmat(bars,benchmark,{row[0]:i for i,row in enumerate(bars)})
        self.assertTrue(np.isnan(matrix[66,9]))
        self.assertTrue(np.isfinite(matrix[68,9]))
        self.assertTrue(np.isnan(matrix[68,10]))
        self.assertTrue(np.isfinite(matrix[88,11]))

    def test_price_retires_and_probability_gates_separately(self):
        y=np.tile([1.,-1.],90)
        raw=np.where(y>0,.96,.04)
        base=np.full(len(y),.5)
        fitted,state=probability_gate(y,raw,base,recent_matured(np.arange(170),170,3),3,np.array([.96]),.5)
        self.assertEqual(state['status'],'active')
        self.assertGreater(fitted[0],.5)
        _,failed=probability_gate(y,base,base,np.arange(100),3,np.array([.96]),.5)
        self.assertNotEqual(failed['status'],'active')
        weights,states=price_gate({'M00':1,'M01':.8},{'M00':base*0,'M01':-y},y,np.arange(80))
        self.assertEqual(weights,{'M00':1.})
        self.assertEqual(states['M01'],'retired_on_matured_results')

    @unittest.skipIf(find_spec('arch') is None,'optional research dependency')
    def test_garch_forecast_ignores_returns_after_each_anchor(self):
        rng=np.random.default_rng(51)
        prices=np.cumsum(rng.normal(0,.012,480))
        idx=np.arange(350,360)
        changed=prices.copy()
        changed[360:]+=4
        a=garch_volatility(prices,idx,5)
        b=garch_volatility(changed,idx,5)
        self.assertTrue(np.isfinite(a).all())
        np.testing.assert_allclose(a,b)


class ArchiveTests(unittest.TestCase):
    def test_predate_records_and_postclose_outcome_are_append_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            local=Path(tmp)/'simulated.sqlite'
            clock=[at('2025-02-06T14:00')]
            bars=[['2025-02-05',100,102,99,100,500,100]]
            market={'bars':json.dumps(bars),'source':'fixture','hash':'synthetic','basis':'test',
                    'captured':stamp(at('2025-02-05T22:00'))}
            def active(connection,symbol,role):
                return market if role=='primary' else None
            archive=PredictionArchive(local,lambda symbol:CONFIG[symbol],lambda *args:None,active,lambda:clock[0])
            def forecast(symbol,prices,bench,horizon):
                target=next_sessions(CONFIG[symbol],prices[-1][0],horizon)[-1]
                return {'snapshot':dict(as_of=prices[-1][0],target=target,return_log=0,price=100,probability=.5,lo=91,hi=109)}
            with patch('backend.predictions.study',side_effect=forecast):
                self.assertEqual(archive.tick('BILI',manual=True)['created'],4)
                self.assertEqual(archive.tick('BILI',manual=True)['created'],0)
            clock[0]=at('2025-02-06T21:20')
            self.assertEqual(archive.tick('BILI',manual=True)['verified'],0)
            clock[0]=at('2025-02-06T21:40')
            market['bars']=json.dumps(bars+[['2025-02-06',100,104,99,101,550,101]])
            self.assertEqual(archive.tick('BILI',manual=True)['verified'],1)
            self.assertEqual(archive.tick('BILI',manual=True)['verified'],0)
            rows=archive.list('BILI')['items']
            self.assertEqual(rows[0]['outcome']['actual_close'],101)
            with self.assertRaises(sqlite3.IntegrityError),archive.store.connect() as db:
                db.execute('UPDATE predictions SET horizon=10')
