import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.intelligence import Event, Store, build_router, collect_intelligence, digest, parse_feed, sources, stamp
from backend.market import instrument_config


def utc(day):
    return datetime(2025, 1, day, tzinfo=timezone.utc)


def observation(source, title, url, day=1, **kwargs):
    return Event(symbol='BILI',source=source,category='news',title=title,url=url,published_at=stamp(utc(day)),
                 time_basis='provider_reported',**kwargs)


class NewsBrowseTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/'browse.sqlite')

    def test_scopes_precede_pagination_and_keep_same_event_sources(self):
        foreign=observation('google-en','Company announces an additional dividend for January','https://news.google.com/articles/1',
                            publisher='Reuters',publisher_url='https://www.reuters.com')
        local=observation('eastmoney-news',foreign.title,'https://finance.eastmoney.com/old',2)
        more=[observation('eastmoney-news',f'Local {i}',f'https://example.com/local/{i}',3) for i in range(23)]
        # Raw articles already known on Jan 3; later article and publication must stay hidden at this cutoff.
        self.store.add([foreign,local,*more],utc(3))
        self.store.add([observation('gdelt','Tomorrow news','https://www.reuters.com/world/tomorrow',5)],utc(3))
        self.store.add([observation('google-en','Not observed yet','https://example.com/late',1)],utc(4))
        as_of=stamp(utc(3))
        first=self.store.news_page('BILI',as_of,'all',0,6)
        self.assertEqual(first['counts'],dict(all=24,domestic=24,overseas=1,english=1,media=1))
        self.assertTrue(first['has_more'])
        second=self.store.news_page('BILI',first['cutoff'],'all',6,6)
        self.assertTrue({x['id'] for x in first['items']}.isdisjoint(x['id'] for x in second['items']))
        outside=self.store.news_page('BILI',as_of,'overseas',0,6)
        one,=outside['items']
        self.assertEqual(one['url'],foreign.url)
        self.assertEqual(len(one['source_links']),2)
        self.assertEqual(one['origin']['media'],'路透社')
        self.assertFalse(outside['has_more'])
        self.assertFalse(self.store.news_page('600487.SH',as_of,'all',0,10)['items'])

    def test_english_edition_for_added_stocks_uses_both_name_and_ticker(self):
        for symbol,region,name,code in [('300003.SZ','CN','乐普医疗','300003'),('MSFT','US','微软','MSFT')]:
            channels={source:url for source,_,_,url in sources(symbol,{'name':name,'region':region})}
            self.assertEqual('google-zh' in channels,region=='CN')
            query=parse_qs(urlsplit(channels['google-en']).query)
            self.assertIn(name,query['q'][0])
            self.assertIn(code,query['q'][0])
            self.assertEqual(query['hl'],['en-US'])

    def test_yahoo_uses_each_registered_vendor_ticker(self):
        for symbol,ticker in [('BILI','BILI'),('600487.SH','600487.SS'),('600000.SH','600000.SS'),
                              ('300003.SZ','300003.SZ'),('920002.BJ','920002.BJ'),('BRK-B','BRK-B')]:
            channels={source:url for source,_,_,url in sources(symbol,instrument_config(symbol))}
            link=urlsplit(channels['yahoo-finance-en'])
            self.assertEqual(link.hostname,'feeds.finance.yahoo.com')
            self.assertEqual(parse_qs(link.query),{'s':[ticker],'lang':['en-US'],'region':['US']})

    def test_browse_hides_old_platform_only_credits_without_deleting_observations(self):
        title='舞蹈视频转发 #bilibili#（哔哩哔哩客户端下载）'
        credit=observation('google-zh',title,'https://news.google.com/articles/old-credit')
        self.store.add([credit],utc(2))
        self.assertEqual(self.store.news_page('BILI',stamp(utc(2)),'all',0,10)['items'],[])
        self.assertEqual(self.store.events('BILI',stamp(utc(2)))[0]['title'],title)
        channels={source:url for source,_,_,url in sources('BILI',instrument_config('BILI'))}
        for source,topic in [('google-en','earnings'),('google-zh','财报')]:
            q=parse_qs(urlsplit(channels[source]).query)['q'][0]
            self.assertIn(topic,q)
            self.assertIn(' OR ',q)

    def test_yahoo_in_premarket_and_english_browse_keeps_link_site_and_filters_unrelated_items(self):
        rss=b"""<rss><channel>
          <item><title>Bilibili fixture earnings</title><link>https://finance.yahoo.com/article/1</link>
          <pubDate>Wed, 01 Jan 2025 00:00:00 GMT</pubDate></item>
          <item><title>BILI earnings transcript</title><link>https://www.fool.com/article/2</link>
          <pubDate>Wed, 01 Jan 2025 00:00:00 GMT</pubDate></item>
          <item><title>Different company</title><link>https://finance.yahoo.com/article/3</link></item>
          </channel></rss>"""
        def fixture(request):
            if request.url.host=='feeds.finance.yahoo.com':
                return httpx.Response(200,content=rss)
            return httpx.Response(404)
        result=collect_intelligence(self.store,'BILI',instrument_config('BILI'),
                                    lambda:httpx.Client(transport=httpx.MockTransport(fixture)),premarket=True)
        receipt=next(item for item in result['sources'] if item['source']=='yahoo-finance-en')
        self.assertEqual((receipt['received'],receipt['relevant'],receipt['inserted']),(3,2,2))
        pages=self.store.news_page('BILI',stamp(),'english',0,10)
        self.assertEqual(pages['counts'],dict(all=2,domestic=0,overseas=2,english=2,media=1))
        sites={row['origin']['host']:row for row in pages['items']}
        yahoo=sites['finance.yahoo.com']
        self.assertTrue(yahoo['origin']['platform'])
        self.assertIsNone(yahoo['origin']['publisher'])
        self.assertIsNone(yahoo['origin']['media'])
        self.assertEqual(yahoo['time_basis'],'provider_reported')
        self.assertEqual(sites['www.fool.com']['origin']['basis'],'link')

    def test_new_and_old_google_attribution_have_different_evidence(self):
        xml=b"""<rss><channel><item><title>Bilibili results - Example Wire</title>
          <link>https://news.google.com/articles/2</link><source url="https://news.example.cn">Example Wire</source>
          </item></channel></rss>"""
        parsed,=parse_feed(xml,'BILI','google-en','news','rss')
        self.assertEqual((parsed.publisher,parsed.publisher_url),('Example Wire','https://news.example.cn'))
        old=observation('google-en','BILI title - Reuters','https://news.google.com/articles/3')
        spoof=observation('gdelt','Another news','https://reuters.com.example.net/x')
        direct=observation('gdelt','Different topic','https://www.reuters.com/world/1')
        cn=observation('google-zh','Chinese edition','https://news.google.com/articles/zh',
                       publisher='Yahoo Finance',publisher_url='https://ca.finance.yahoo.com')
        financial=observation('google-en','Financial commentary','https://news.google.com/articles/seeking',
                              publisher='Seeking Alpha',publisher_url='https://seekingalpha.com')
        self.store.add([parsed,old,spoof,direct,cn,financial],utc(2))
        rows=self.store.news_page('BILI',stamp(utc(2)),'all',0,10)
        self.assertEqual(rows['counts']['overseas'],6)
        self.assertEqual(rows['counts']['english'],3)
        self.assertEqual(rows['counts']['media'],2)
        english=self.store.news_page('BILI',stamp(utc(2)),'english',0,10)['items']
        self.assertTrue(all(item['source']=='google-en' for item in english))
        origin={r['url']:r['origin'] for r in rows['items']}
        self.assertEqual(origin[old.url]['basis'],'title')
        self.assertIsNone(origin[old.url]['media'])
        self.assertEqual(origin[parsed.url]['basis'],'feed')
        self.assertEqual(origin[direct.url]['basis'],'link')
        self.assertIsNone(origin[spoof.url]['media'])
        self.assertTrue(origin[cn.url]['platform'])
        self.assertIsNone(origin[cn.url]['media'])
        self.assertEqual(origin[financial.url]['media'],'Seeking Alpha')
        # Identical legacy input keeps its original event identity when resynced.
        legacy=old.model_dump(mode='json',exclude={'reported_date','publisher','publisher_url'})
        self.assertEqual(self.store.get(digest(legacy))['url'],old.url)
        self.assertEqual(self.store.add([old],utc(3)),0)

    def test_source_reports_survive_subsequent_partial_runs_and_obey_cutoff(self):
        records=[
            ('BILI',stamp(utc(2)),[dict(source='google-en',category='news',status='ok',relevant=0,received=0),
                                   dict(source='gdelt',category='news',status='failed',http_status=429)]),
            ('BILI',stamp(utc(3)),[dict(source='google-en',category='news',status='ok',relevant=2,received=5)]),
            ('600487.SH',stamp(utc(2)),[dict(source='gdelt',category='news',status='ok',received=3)]),
        ]
        with self.store.connect() as db:
            db.executemany('INSERT INTO intel_sync_log(symbol,collected_at,result) VALUES(?,?,?)',
                           ((stock,when,json.dumps(items)) for stock,when,items in records))
        app=FastAPI();app.include_router(build_router(self.store.path))
        with TestClient(app) as c:
            def reports(day):
                response=c.get('/api/v1/intel/source-status',params={'symbol':'BILI','cutoff':stamp(utc(day))})
                self.assertEqual(response.status_code,200)
                return {row['source']:row for row in response.json()}
            self.assertFalse(reports(1)['google-en']['attempts'])
            self.assertEqual(reports(2)['google-en']['attempts'][0]['received'],0)
            last=reports(3)
            self.assertEqual(last['gdelt']['attempts'][0]['http_status'],429)
            self.assertEqual(last['gdelt']['collected_at'],stamp(utc(2)))
            self.assertEqual(last['google-en']['attempts'][0]['relevant'],2)
            self.assertEqual(c.get('/api/v1/intel/news',params={'symbol':'BILI','scope':'invented'}).status_code,422)
            self.assertEqual(c.get('/api/v1/intel/source-status',params={'symbol':'BILI','cutoff':'bad'}).status_code,422)

    def test_gdelt_http_ok_distinguishes_empty_invalid_and_throttled_content(self):
        def response(raw):
            with tempfile.TemporaryDirectory() as tmp:
                def upstream(req):
                    return httpx.Response(200,content=raw) if req.url.host=='api.gdeltproject.org' else httpx.Response(404)
                app=FastAPI();app.include_router(build_router(Path(tmp)/'sync.sqlite',
                    lambda:httpx.Client(transport=httpx.MockTransport(upstream))))
                with TestClient(app) as client:
                    sync=client.post('/api/v1/intel/sync',json={'symbol':'600487.SH'})
                return next(r for r in sync.json()['sources'] if r['source']=='gdelt')
        empty=response(b'{"articles":[]}')
        self.assertEqual((empty['status'],empty['received']),('ok',0))
        for raw in (b'{"error":"bad query"}',b'<html>invalid</html>'):
            data=response(raw)
            self.assertEqual((data['status'],data['http_status'],data['reason']),('failed',200,'Invalid source response format'))
            self.assertNotIn('retry_at',data)
        limited=response(b'Please limit requests to one every 5 seconds.')
        self.assertEqual((limited['status'],limited['http_status'],limited['reason']),('failed',200,'Upstream rate limit'))
        self.assertTrue(limited['retry_at'])


if __name__=='__main__':
    unittest.main()
