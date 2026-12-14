"""Exercise the first authorization through a frozen forecast with simulated providers."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ai_automation import AgentAutomation
from backend.fundamentals import FilingStore
from backend.intelligence import Event, stamp
from backend.market import CONFIG
from backend.predictions import PredictionArchive, news_direction
from backend.providers import ProviderInput, ProviderStore
from test_v06 import LocalVault


class PremarketAI(unittest.TestCase):
    def test_first_grant_frozen_direction_and_independent_close_check(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'forecast.db'
            FilingStore(path)
            store=ProviderStore(path,LocalVault())
            provider=store.save(ProviderInput(name='demo',base_url='https://fixture.test/v1',
                                              api_key='fixture-secret',model='demo'))
            calls=[]
            def upstream(request):
                calls.append(request.url.path)
                analysis=dict(direction='positive',relevance=.95,magnitude=.4,horizon_days=1,
                              evidence='Fixture',reasoning='Synthetic')
                audit=dict(verdict='supported',evidence='Fixture',reason='Synthetic')
                response={'usage':dict(input_tokens=20,output_tokens=30,total_tokens=50)}
                if request.url.path.endswith('/responses'):
                    response['output_text']=json.dumps(analysis)
                else:
                    response['choices']=[{'message':{'content':json.dumps(audit)}}]
                return httpx.Response(200,json=response)

            now=datetime(2025,2,6,13,50,tzinfo=timezone.utc)
            instrument=CONFIG.__getitem__
            automation=AgentAutomation(store,instrument,lambda:now,
                lambda *_:httpx.Client(transport=httpx.MockTransport(upstream)))
            market=[['2025-02-05',100,101,99,100,1000,100]]
            def collect(symbol,config):
                store.events.add([Event(symbol=symbol,category='news',source='fixture',
                    title='Fixture',url='https://fixture.test/news')],captured=now)
                return {'sources':[{'category':'news','status':'ok'}]}
            def snapshot(db,symbol,role,*args):
                return db.execute('SELECT * FROM dataset WHERE symbol=? AND role=?',(symbol,role)).fetchone()
            archive=PredictionArchive(path,instrument,lambda *_:None,snapshot,lambda:now,collect,
                                      snapshot,aligned=True,automation=automation.run)
            with store.events.connect() as db:
                db.execute('CREATE TABLE runs(id,symbol,horizon,result)')
                db.execute('CREATE TABLE dataset(symbol,role,hash,captured,source,basis,bars)')
                db.execute('INSERT INTO dataset VALUES(?,?,?,?,?,?,?)',
                           ('BILI','primary','data',stamp(now),'fixture','test',json.dumps(market)))
                db.executemany('INSERT INTO agent_routes VALUES(?,?,?,NULL)',
                               [(role,provider['id'],'demo') for role in ('intelligence','audit')])
            app=FastAPI()
            app.include_router(automation.router())
            app.include_router(archive.router())
            with TestClient(app) as client:
                endpoint='/api/v1/agents/automation'
                initial=client.get(endpoint)
                self.assertNotIn('fixture-secret',initial.text)
                revisions={key:value['revision'] for key,value in initial.json()['current_routes'].items()}
                body=dict(confirmed=True,symbols=['BILI'],enable_schedule=True,daily_tokens=20000,
                          daily_microusd=100000,expected_authorization=0,expected_routes=revisions,
                          prices={key:dict(input=1000000,output=2000000) for key in revisions})
                self.assertEqual(client.post(endpoint,json=body).status_code,422)
                self.assertFalse(archive.schedule('BILI')['enabled'])
                body['protocols']={'intelligence':'responses','audit':'chat'}
                self.assertEqual(client.post(endpoint,json={**body,'expected_routes':{}}).status_code,409)
                self.assertEqual(client.post(endpoint,json=body).status_code,200)
                self.assertEqual(client.post(endpoint,json=body).status_code,409)
                self.assertTrue(archive.schedule('BILI')['enabled'])
                self.assertFalse(archive.schedule('600487.SH')['enabled'])
                self.assertFalse(calls)
                with patch('backend.providers.stamp',return_value=stamp(now)):
                    archive.tick('BILI')
                    archive.tick('BILI')
                self.assertEqual(calls,['/v1/responses','/v1/chat/completions'])
                self.assertEqual(archive.list('BILI')['latest_automation']['completed'],2)
                now=now.replace(hour=14,minute=6)
                baseline=dict(return_log=0.,price=100,probability=.5,lo=91,hi=109)
                point=dict(**baseline,as_of=market[0][0],target='2025-02-06',anchor=100,m00=baseline)
                with patch('backend.predictions.HORIZONS',[1]), patch('backend.predictions.study',return_value={'snapshot':point}):
                    self.assertEqual(archive.tick('BILI')['created'],1)
                row=archive.list('BILI')['items'][0]
                self.assertEqual(row['forecast']['news_direction']['direction'],'up')
                self.assertEqual(row['price_ai_source'],'baseline')
                self.assertEqual(row['forecast']['shadows']['verified-ai']['status'],'unavailable')
                now=now.replace(hour=21,minute=40)
                market.append(['2025-02-06',100,102,99,101,1100,101])
                with store.events.connect() as db:
                    db.execute('UPDATE dataset SET bars=?',(json.dumps(market),))
                self.assertEqual(archive.tick('BILI')['verified'],1)
                after=archive.list('BILI')['items'][0]
                self.assertTrue(after['outcome']['news_direction_hit'])
                self.assertEqual(after['forecast'],row['forecast'])

    def test_neutral_and_missing_inputs_abstain(self):
        for score in (0,None,float('nan')):
            inputs=dict(manifest={'reviews':['a']},latest={'reviewed_ai_sentiment_7d':score})
            self.assertIsNone(news_direction({'inputs':{'verified-ai':inputs}}))
        self.assertIsNone(news_direction({'inputs':{}}))
