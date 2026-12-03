"""Isolated fixtures for the read-only AI participation views. No live model is called."""
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ai_automation import AgentAutomation
from backend.market import CONFIG
from backend.predictions import PredictionArchive
from backend.providers import ProviderInput, ProviderStore, build_provider_router


class MockVault:
    supported=True

    def __init__(self):
        self.items={}

    def read(self, ref):
        return self.items.get(ref)

    def write(self, ref, value):
        self.items[ref]=value


class ParticipationTests(unittest.TestCase):
    def test_stock_activity_separates_roles_configuration_permission_and_connection_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'fixture.sqlite'
            store=ProviderStore(path,MockVault())
            provider=store.save(ProviderInput(name='fixture',base_url='https://fixture.test/v1',api_key='fixture-secret',
                                              protocol='responses',model='current-fixture'))
            instrument=lambda symbol: CONFIG[symbol]
            AgentAutomation(store,instrument)
            with store.events.connect() as db:
                db.execute('CREATE TABLE runs(symbol TEXT,horizon INTEGER,result TEXT)')
                db.executemany('INSERT INTO runs VALUES(?,?,?)',[
                    ('BILI',1,'{}'),('BILI',1,'{"mode":"no-ai"}'),('BILI',3,'{"mode":"verified-ai"}'),
                    ('600487.SH',1,'{"mode":"verified-ai"}')])
                db.execute('INSERT INTO agent_routes VALUES(?,?,?,?)',('audit',provider['id'],'current-fixture','responses'))
                db.execute('INSERT INTO ai_authorizations(grant_id,state,decided_at,policy) VALUES(?,?,?,?)',
                           ('fixture','active','2025-01-01','{"symbols":["600487.SH"]}'))
                # More than a page of results from one role must never hide another role's last completion.
                for index,(symbol,role) in enumerate([('BILI','audit')]+[('BILI','research')]*24+[('600487.SH','intelligence')]):
                    payload={'verdict':'supported','reasoning':'fixture reasoning','hypothesis':f'fixture plan {index}',
                             'evidence':'never return this private field'}
                    db.execute('INSERT INTO agent_results VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                               (str(index),role,symbol,None,None,provider['id'],'prior-fixture','responses',
                                f'2025-01-{index+1:02}T00:00:00+00:00',json.dumps(payload),'{}'))
            calls=[]
            def upstream(request):
                calls.append(request.url.path)
                return httpx.Response(200,json={'output_text':'OK'})
            app=FastAPI()
            app.include_router(build_provider_router(path,instrument,store=store,client_factory=lambda *_:
                httpx.Client(transport=httpx.MockTransport(upstream))))
            with TestClient(app) as client:
                response=client.post('/api/v1/providers/test',json={'provider':provider['id'],'consent':True})
                self.assertEqual(response.status_code,200)
                response=client.get('/api/v1/agents/activity?symbol=BILI')
                self.assertEqual(response.status_code,200)
                data=response.json()
                self.assertEqual(data['roles']['audit'],{'completed':1,'configured_model':'current-fixture',
                    'last_model':'prior-fixture','last_completed':'2025-01-01T00:00:00+00:00','last_excerpt':'supported'})
                self.assertEqual(data['roles']['intelligence']['completed'],0)
                self.assertEqual(data['roles']['research']['completed'],24)
                self.assertEqual(data['roles']['research']['last_excerpt'],'fixture plan 24')
                self.assertEqual(data['automatic_permission'],'outside_scope')
                self.assertEqual(data['one_day_experiments'],{'core':1,'no-ai':1})
                self.assertNotIn('fixture-secret',response.text)
                self.assertNotIn('private field',response.text)
                second=client.get('/api/v1/agents/activity?symbol=600487.SH').json()
                self.assertEqual(second['automatic_permission'],'active')
                self.assertEqual(second['roles']['intelligence']['last_excerpt'],'fixture reasoning')
                self.assertEqual(len(calls),1)  # Only the separate, mocked connectivity request.

    def test_archive_reads_only_attest_matching_issued_price_and_frozen_ai_inputs(self):
        with tempfile.TemporaryDirectory() as temp:
            archive=PredictionArchive(Path(temp)/'fixture.sqlite',lambda symbol:CONFIG[symbol],None,None)
            weights={'M00':.35,'M05-LGB':.65}
            release={'model':'M05-LGB','mode':'verified-ai','recipe':{'weights':weights}}
            issued={'weights':weights,'price_model':'M05-LGB','release':release,'freeze_fingerprint':'freeze',
                    'research_fingerprints':{'verified-ai':'ai-input'}}
            frozen={'fingerprint':'freeze','releases':{'1':release},'inputs':{'verified-ai':{
                'fingerprint':'ai-input','manifest':{'reviews':['fixture-review']},'latest':{'reviewed_ai_sentiment_7d':0}}}}
            cases=[
                ('reviewed_input',issued,frozen),
                ('baseline',{**issued,'price_model':'M00','weights':{'M00':1},'fallback_reason':'retired',
                             'shadows':{'verified-ai':{'status':'recorded'}}},frozen),
                ('without_ai',{**issued,'release':{**release,'mode':'no-ai'}},None),
                ('unconfirmed',{**issued,'freeze_fingerprint':'other'},frozen),
                ('unconfirmed',issued,None),
                ('unconfirmed',issued,{**frozen,'inputs':{'verified-ai':{**frozen['inputs']['verified-ai'],
                    'latest':{'reviewed_ai_sentiment_7d':None}}}}),
                ('unconfirmed',{**issued,'weights':{'M00':.7,'M05-LGB':.3}},frozen),
                ('unconfirmed',{},None),
            ]
            with archive.store.connect() as db:
                for i,(_,prediction,freeze) in enumerate(cases):
                    day=f'2025-01-{i+1:02}'
                    db.execute('INSERT INTO predictions VALUES(?,?,?,?,?,?,?,?)',(str(i),'BILI',day,day,1,day,day,json.dumps(prediction)))
                    if freeze:
                        db.execute('INSERT INTO prediction_freezes VALUES(?,?,?,?,?)',('BILI',day,day,day,json.dumps(freeze)))
            output={row['id']:row for row in archive.list('BILI')['items']}
            for i,(expected,original,_) in enumerate(cases):
                with self.subTest(index=i):
                    self.assertEqual(output[str(i)]['price_ai_source'],expected)
                    self.assertEqual(output[str(i)]['forecast'],original)


if __name__=='__main__':
    unittest.main()
