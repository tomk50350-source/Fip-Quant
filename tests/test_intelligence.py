import json
import sqlite3
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.intelligence import (Event, Store, Connection, Gateway, parse_feed, parse_analysis, normalized_url, build_router, sources)
from backend.market import instrument_config

UTC=timezone.utc
D=lambda d:datetime(2025,1,d,tzinfo=UTC)
RSS=b'''<rss><channel><item><title>Example company news</title><description>Reported revenue changed</description><link>https://example.org/item</link><pubDate>Wed, 01 Jan 2025 00:00:00 GMT</pubDate></item></channel></rss>'''
SCORE={'direction':'positive','relevance':.8,'magnitude':.3,'horizon_days':1,'evidence':'Reported revenue','reasoning':'Illustrative source-only assessment'}

def event(**kw):
    d=dict(symbol='BILI',source='test',category='news',title='Example company news',summary='Reported revenue changed',url='https://example.org/item',published_at='2025-01-01T00:00:00Z',time_basis='publisher_reported');d.update(kw);return Event(**d)

def cfg(**kw):
    d=dict(base_url='https://gateway.example/v1',api_key='test-only',model='chosen-upstream',protocol='auto');d.update(kw);return Connection(**d)

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/'test.sqlite';self.store=Store(self.db)
    def tearDown(self): self.tmp.cleanup()
    def test_no_future_capture_or_publication(self):
        self.store.add([event()],D(3));self.assertEqual(self.store.events('BILI',D(2).isoformat()),[])
        self.assertEqual(len(self.store.events('BILI',D(3).isoformat())),1)
        self.store.add([event(url='https://example.org/future',published_at='2025-01-09T00:00:00Z')],D(3))
        self.assertEqual(len(self.store.events('BILI',D(4).isoformat())),1)
    def test_idempotence_revision_and_immutability(self):
        self.assertEqual(self.store.add([event()],D(2)),1);self.assertEqual(self.store.add([event()],D(3)),0)
        self.store.add([event(title='Corrected title')],D(4))
        self.assertEqual(self.store.events('BILI',D(3).isoformat())[0]['title'],'Example company news')
        self.assertEqual(self.store.events('BILI',D(4).isoformat())[0]['title'],'Corrected title')
        with self.assertRaises(sqlite3.DatabaseError):
            with self.store.connect() as c:c.execute('DELETE FROM intel_events')
    def test_missing_and_late_analysis(self):
        self.store.add([event()],D(2));e=self.store.events('BILI',D(3).isoformat())[0]
        self.assertIsNone(self.store.features('BILI',D(3).isoformat())['sentiment_mean'])
        self.store.add_analysis(e['id'],'https://example.org','model','chat',parse_analysis(json.dumps(SCORE),e))
        self.assertEqual(self.store.features('BILI',D(3).isoformat())['analyzed_count'],0)
        self.assertIsNotNone(self.store.cached(e['id'],'https://example.org','model','chat'))
    def test_market_isolation(self):
        self.store.add([event(symbol='600487.SH')],D(2));self.assertEqual(self.store.events('BILI',D(3).isoformat()),[])
    def test_category_and_unknown_time(self):
        self.store.add([event(),event(category='filing',url='https://example.org/filing',
                                      published_at=None,reported_date=D(1).date())],D(2))
        self.assertEqual(self.store.events('BILI',D(1).isoformat(),category='filing'),[])
        results=self.store.events('BILI',D(3).isoformat(),category='filing')
        self.assertEqual(len(results),1)
        self.assertEqual(results[0]['reported_date'],'2025-01-01')
        self.assertIsNone(results[0]['published_at'])
        self.assertEqual(self.store.features('BILI',D(3).isoformat())['event_count'],1)

class ParserTests(unittest.TestCase):
    def test_rss_and_xml_rejection(self):
        r=parse_feed(RSS,'BILI','source','news','rss');self.assertEqual(len(r),1);self.assertIn('2025-01-01',r[0].published_at)
        with self.assertRaises(ValueError):parse_feed(b'<!DOCTYPE rss [<!ENTITY foo "x">]><rss/>','BILI','x','news','rss')
    def test_sec_identifier_and_acceptance(self):
        raw=json.dumps({'cik':'1723690','filings':{'recent':{'form':['6-K'],'accessionNumber':['0001193125-25-123456'],'acceptanceDateTime':['2025-01-01T12:00:00Z']}}}).encode()
        r=parse_feed(raw,'BILI','sec','filing','sec');self.assertEqual(r[0].time_basis,'official_acceptance');self.assertIn('000119312525123456',r[0].url)
        with self.assertRaises(ValueError):parse_feed(raw.replace(b'1723690',b'1723691'),'BILI','sec','filing','sec')
    def test_gdelt_seen_is_not_publication(self):
        r=parse_feed(json.dumps({'articles':[{'title':'Example','url':'https://example.org/x','seendate':'20250101T010203Z'}]}).encode(),'BILI','gdelt','news','gdelt')
        self.assertEqual(r[0].time_basis,'provider_seen')
    def test_cninfo_has_date_only_and_validates_issuer_link(self):
        filing=dict(secCode='600487',orgId='gssh0600487',announcementId='123',
                    announcementTitle='Test fixture',adjunctUrl='finalpage/2025-01-01/123.PDF')
        body={'announcements':[filing,dict(filing,orgId='other'),dict(filing,adjunctUrl='https://example.org/x')]}
        row,=parse_feed(json.dumps(body).encode(),'600487.SH','cninfo','filing','cninfo')
        self.assertEqual(row.url,'https://static.cninfo.com.cn/finalpage/2025-01-01/123.PDF')
        self.assertEqual(row.reported_date.isoformat(),'2025-01-01')
        self.assertEqual(row.time_basis,'unknown')
        self.assertIsNone(row.published_at)
    def test_eastmoney_unwrap_filter_and_timezone(self):
        article=dict(title='<em>亨通光电</em> test fixture',content='',date='2025-01-01 10:45:30',
                     url='http://finance.eastmoney.com/a/1.html')
        body={'code':0,'result':{'cmsArticleWebOld':[article,dict(article,title='Unrelated'),dict(article,url='https://example.org/a')]}}
        raw=('fip('+json.dumps(body)+');').encode()
        row,=parse_feed(raw,'600487.SH','eastmoney-news','news','eastmoney')
        self.assertEqual(row.url,'https://finance.eastmoney.com/a/1.html')
        self.assertEqual(row.published_at,'2025-01-01T02:45:30.000000+00:00')
        self.assertEqual(row.time_basis,'provider_reported')
    def test_unverified_evidence_and_schema(self):
        e=event().model_dump();self.assertEqual(parse_analysis(json.dumps(SCORE),e).direction,'positive')
        for s in [dict(SCORE,evidence='not in source'),dict(SCORE,relevance=2),dict(SCORE,horizon_days=99)]:
            with self.assertRaises(ValueError):parse_analysis(json.dumps(s),e)
    def test_both_markets_have_free_sources(self):
        for symbol in ('BILI','600487.SH'):
            self.assertTrue({'news','filing','policy'}<={s[1] for s in sources(symbol)})
    def test_added_stock_news_uses_its_own_identity(self):
        config=instrument_config('MSFT','微软')
        ids={entry[0] for entry in sources('MSFT',config)}
        self.assertEqual(ids,{'eastmoney-news','google-en','google-filings','fed','yahoo-finance-en'})
        item=dict(title='Microsoft (MSFT) test fixture',content='',date='2025-01-01 10:45:30',
                  url='https://finance.eastmoney.com/a/1.html')
        unrelated=dict(item,title='哔哩哔哩 test fixture')
        document={'code':0,'result':{'cmsArticleWebOld':[item,unrelated]}}
        raw=('fip('+json.dumps(document)+');').encode()
        row,=parse_feed(raw,'MSFT','eastmoney-news','news','eastmoney',config)
        self.assertEqual(row.symbol,'MSFT')
        self.assertEqual(row.title,item['title'])

class GatewayTests(unittest.TestCase):
    def test_url_security_and_suffix(self):
        self.assertEqual(normalized_url('https://example.org/v1/responses'),'https://example.org/v1')
        self.assertEqual(normalized_url('https://example.org/v1/chat/completions'),'https://example.org/v1')
        self.assertEqual(normalized_url('http://127.0.0.1:8080/v1'),'http://127.0.0.1:8080/v1')
        for u in ['http://example.org/v1','https://user:password@example.org/v1','https://example.org/v1?key=x','https://example.org/v1#x']:
            with self.assertRaises(ValueError):normalized_url(u)
    def test_model_discovery_and_auto_fallback(self):
        seen=[]
        def handler(req):
            seen.append(req.url.path);self.assertEqual(req.headers['authorization'],'Bearer test-only')
            if req.url.path.endswith('/models'):return httpx.Response(200,json={'data':[{'id':'another'},{'id':'chosen-upstream'},{'id':'another'}]})
            if req.url.path.endswith('/responses'):return httpx.Response(404)
            self.assertEqual(json.loads(req.content)['model'],'chosen-upstream')
            self.assertEqual(json.loads(req.content)['max_completion_tokens'],900)
            return httpx.Response(200,json={'choices':[{'message':{'content':'OK'}}]})
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            g=Gateway(cfg(),c);self.assertEqual(g.models(),['another','chosen-upstream']);self.assertEqual(g.call('test','system')[:2],('chat','OK'))
        self.assertEqual(seen,['/v1/models','/v1/responses','/v1/chat/completions'])
    def test_responses_and_no_auth_retry(self):
        def handler(req):return httpx.Response(200,json={'output':[{'type':'message','content':[{'type':'output_text','text':'OK'}]}]})
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:self.assertEqual(Gateway(cfg(),c).call('test','system')[:2],('responses','OK'))
        called=[]
        def error(req):called.append(req.url.path);return httpx.Response(401)
        with httpx.Client(transport=httpx.MockTransport(error)) as c:
            with self.assertRaises(httpx.HTTPStatusError):Gateway(cfg(),c).call('test','system')
        self.assertEqual(called,['/v1/responses'])
    def test_no_redirect(self):
        called=[]
        def redirect(req):called.append(str(req.url));return httpx.Response(302,headers={'Location':'https://other.example/collect'})
        with httpx.Client(transport=httpx.MockTransport(redirect)) as c:
            with self.assertRaises(httpx.HTTPStatusError):Gateway(cfg(),c).models()
        self.assertEqual(len(called),1)

class RouterTests(unittest.TestCase):
    def test_gdelt_has_a_longer_connect_timeout_and_rate_limits_are_not_retried(self):
        timeouts={}

        def upstream(request):
            timeouts.setdefault(request.url.host,[]).append(request.extensions['timeout'])
            return httpx.Response(429)

        with tempfile.TemporaryDirectory() as tmp:
            app=FastAPI()
            app.include_router(build_router(Path(tmp)/'test.sqlite',lambda: httpx.Client(
                timeout=httpx.Timeout(15,connect=7),transport=httpx.MockTransport(upstream))))
            with TestClient(app) as client:
                response=client.post('/api/v1/intel/sync',json={'symbol':'BILI'})
            self.assertEqual(response.status_code,200)
            gdelt=next(item for item in response.json()['sources'] if item['source']=='gdelt')
            self.assertEqual((gdelt['http_status'],gdelt['attempts']),(429,1))
        self.assertEqual(timeouts['api.gdeltproject.org'],[dict(connect=18,read=15,write=15,pool=15)])
        self.assertEqual(timeouts['www.gov.cn'],[dict(connect=7,read=15,write=15,pool=15)])

    def test_gateway_errors_are_sanitized_and_not_retried(self):
        for status in (401,429,None):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                calls=[]
                def upstream(req):
                    calls.append(req.url.path)
                    if status is None: raise httpx.ReadTimeout('test-only',request=req)
                    return httpx.Response(status,content=b'test-only')
                app=FastAPI()
                app.include_router(build_router(Path(tmp)/'test.sqlite',lambda: httpx.Client(transport=httpx.MockTransport(upstream))))
                with TestClient(app) as client:
                    body=cfg().model_dump(exclude={'api_key'})
                    response=client.post('/api/v1/ai/test',json={**body,'api_key':'test-only','consent':True})
                self.assertEqual(response.status_code,502)
                self.assertEqual(response.json()['detail'],f'Upstream HTTP {status}' if status else 'Upstream timeout')
                self.assertNotIn('test-only',response.text)
                self.assertEqual(calls,['/v1/responses'])

    def test_http_sync_discover_analyze_cache(self):
        calls=[]
        def handler(req):
            calls.append((req.method,req.url.path))
            if req.url.host=='gateway.example':
                if req.url.path.endswith('/models'):return httpx.Response(200,json={'data':[{'id':'chosen-upstream'}]})
                return httpx.Response(200,json={'output_text':json.dumps(SCORE),'usage':{'input_tokens':10,'output_tokens':20}})
            if req.url.host=='api.gdeltproject.org':return httpx.Response(429)
            return httpx.Response(200,content=RSS)
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/'router.sqlite';app=FastAPI();app.include_router(build_router(db,lambda:httpx.Client(transport=httpx.MockTransport(handler))))
            with TestClient(app) as c:
                response=c.post('/api/v1/intel/sync',json={'symbol':'600487.SH'});self.assertEqual(response.status_code,200)
                self.assertIn('failed',{s['status'] for s in response.json()['sources']})
                rows=c.get('/api/v1/intel/events?symbol=600487.SH').json();self.assertTrue(rows)
                e=rows[0];body={'base_url':'https://gateway.example/v1','api_key':'test-only','model':'chosen-upstream','protocol':'auto'}
                self.assertEqual(c.post('/api/v1/ai/models',json=body).json()['models'],['chosen-upstream'])
                body.update(event_id=e['id'],consent=True);r=c.post('/api/v1/ai/analyze',json=body);self.assertEqual(r.status_code,200);self.assertFalse(r.json()['cached']);self.assertTrue(c.post('/api/v1/ai/analyze',json=body).json()['cached'])
                self.assertEqual(sum(p=='/v1/responses' for _,p in calls),1)
                self.assertEqual(c.get('/api/v1/intel/features?symbol=600487.SH').json()['analyzed_count'],1)
                self.assertNotIn(b'test-only',db.read_bytes())

if __name__=='__main__':unittest.main()
