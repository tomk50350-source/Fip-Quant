"""V0.6 focused regressions. Controlled-clock rows and Agent responses are fixtures."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.ai_automation import AgentAutomation, GrantInput
from backend.forward_eval import ALIGNMENT, active_cohort, recipe
from backend.fundamentals import FilingStore
from backend.intelligence import Event, Store, stamp
from backend.market import CONFIG, calendar, next_sessions, utcnow
from backend.model_releases import forward_qualification
from backend.network import NetworkInput, NetworkSettings
from backend.predictions import PredictionArchive
from backend.providers import AgentInput, ProviderInput, ProviderStore, build_provider_router, prepare_agent
from backend.quant import VERSION, study
from backend.research_data import load_research


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


class LocalVault:
    supported=True

    def __init__(self):
        self.items={}

    def read(self,identifier):
        return self.items.get(identifier)

    def write(self,identifier,value):
        self.items[identifier]=value

    def remove(self,identifier):
        self.items.pop(identifier,None)


class PremarketTests(unittest.TestCase):
    def test_forward_labels_cannot_change_development_metrics(self):
        sessions=calendar(CONFIG['BILI']).sessions_in_range('2023-01-03','2024-10-31')[:420]
        increments=np.random.default_rng(16).normal(0,.012,len(sessions))
        prices=100*np.exp(np.cumsum(increments))
        base=[[d.date().isoformat(),p,p*1.01,p*.99,p,1000+j,p] for j,(d,p) in enumerate(zip(sessions,prices))]
        changed=[list(row) for row in base]
        for row in changed[380:]:
            for column in (1,2,3,4,6):
                row[column]*=1.2
        last=base[379][0]
        first=study('BILI',base,[],1,training_end=last)
        second=study('BILI',changed,[],1,training_end=last)
        self.assertEqual(first['windows'],second['windows'])
        self.assertEqual(first['metrics'],second['metrics'])
        self.assertNotEqual(first['snapshot']['anchor'],second['snapshot']['anchor'])

    def test_fixed_cutoff_replays_historical_overnight_and_scores_real_clock_shape(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'simulated.sqlite'
            FilingStore(path)
            ProviderStore(path,LocalVault())
            clock=[at('2025-02-06T13:56')]
            market=[['2025-02-05',100,101,99,100,1000,100]]
            captures=[]
            def collect(symbol,config):
                captures.append(symbol)
                archive.store.add([Event(symbol=symbol,source='fixture',category='news',title='Overnight evidence',
                    url='https://example.test/early')],captured=clock[0])
                return {'sources':[{'source':'fixture','category':'news','status':'ok'}]}
            def active(db,symbol,role):
                return db.execute('SELECT * FROM dataset WHERE symbol=? AND role=? ORDER BY captured DESC LIMIT 1',(symbol,role)).fetchone()
            def saved(db,symbol,role,fingerprint):
                return db.execute('SELECT * FROM dataset WHERE symbol=? AND role=? AND hash=?',(symbol,role,fingerprint)).fetchone()
            archive=PredictionArchive(path,lambda s:CONFIG[s],lambda *args:None,active,lambda:clock[0],
                                     collect=collect,saved_snapshot=saved,aligned=True)
            with archive.store.connect() as db:
                db.executescript('''CREATE TABLE dataset(symbol,role,hash,captured,source,basis,bars);
                  CREATE TABLE active(symbol,role,hash); CREATE TABLE runs(id,symbol,horizon,result);''')
                db.execute('INSERT INTO dataset VALUES(?,?,?,?,?,?,?)',('BILI','primary','early',stamp(at('2025-02-05T23:00')),'fixture','test',json.dumps(market)))

            def model(symbol,prices,match,horizon,material=None,training_end=None):
                self.assertEqual(training_end,'2025-02-05')
                target=next_sessions(CONFIG[symbol],prices[-1][0],horizon)[-1]
                baseline=dict(return_log=0.,price=100,probability=.5,lo=91,hi=109)
                root=dict(**baseline,as_of=prices[-1][0],target=target,anchor=100,m00=baseline)
                if material:
                    self.assertEqual(material['recipe'],recipe('no-ai'))
                    root['candidate_shadow']=dict(**baseline,as_of=prices[-1][0],target=target,anchor=100,
                                                 recipe=material['recipe']['fingerprint'],weights=material['recipe']['weights'])
                return {'snapshot':root}

            self.assertEqual(archive.tick('BILI')['status'],'waiting_for_freeze')
            self.assertIsNone(archive.frozen('BILI','2025-02-06'))
            clock[0]=at('2025-02-06T14:06')
            archive.store.add([Event(symbol='BILI',source='fixture',category='news',title='Late evidence',
                url='https://example.test/late')],captured=clock[0])
            with patch('backend.predictions.study',side_effect=model):
                self.assertEqual(archive.tick('BILI')['created'],4)
            freeze=archive.frozen('BILI','2025-02-06')
            self.assertEqual(freeze['decision_at'],stamp(at('2025-02-06T14:05')))
            self.assertEqual(freeze['inputs']['no-ai']['latest']['overnight_event_count'],1)
            self.assertEqual(captures,['BILI'])
            self.assertEqual(archive.list('BILI')['items'][0]['forecast']['shadows']['verified-ai']['status'],'unavailable')

            next_bars=market+[['2025-02-06',100,102,99,101,1050,101]]
            with archive.store.connect() as db:
                research=load_research(db,'BILI',next_bars,'no-ai',aligned=True)
                self.assertEqual(research['matrix'][0,5],1)
                self.assertTrue(np.isnan(research['matrix'][1,5]))
                db.execute('INSERT INTO dataset VALUES(?,?,?,?,?,?,?)',('BILI','primary','mature',stamp(at('2025-02-06T21:38')),'fixture','test',json.dumps(next_bars)))
            clock[0]=at('2025-02-06T21:40')
            self.assertEqual(archive.tick('BILI',manual=True)['verified'],1)
            item=archive.list('BILI')['items'][0]
            self.assertEqual(set(item['shadow_outcomes']),{'m00','no-ai'})
            self.assertEqual(item['shadow_outcomes']['m00']['market_hash'],'mature')
            self.assertEqual(item['forecast']['weights'],{'M00':1.})
            self.assertEqual(archive.tick('BILI',manual=True)['verified'],0)

            m=dict(n=80,mae=1.,brier=.25,interval_coverage=.8,interval_width=.16)
            with archive.store.connect() as db:
                cohort=active_cohort(db,'BILI',VERSION,'2025-02-06')
                research=dict(symbol='BILI',horizon=1,version=VERSION,mode='no-ai',cohort=cohort['id'],
                    training_end=cohort['train_through'],recipe=recipe('no-ai'),
                    research_manifest={'basis':'strict_observed','alignment':ALIGNMENT},
                    metrics={'M00':m,'M04-F':m,'M05-LGB':{**m,'mae':.9},'fixed_candidate':{**m,'mae':.94}},
                    calibration_losses={'M00':1.,'M05-LGB':.9},gate_history=[{}],snapshot={'price_gate':{'M05-LGB':'active'}})
                with self.assertRaisesRegex(ValueError,'前瞻验证'):
                    forward_qualification(db,research,'M05-LGB',stamp(clock[0]))
                research['recipe']={**recipe('no-ai'),'weights':{'M00':.1,'M05-LGB':.9}}
                with self.assertRaisesRegex(ValueError,'配方'):
                    forward_qualification(db,research,'M05-LGB',stamp(clock[0]))


class AgentAutomationTests(unittest.TestCase):
    def test_unverifiable_usage_preserves_reservation_and_stops_the_daily_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            store=ProviderStore(Path(temp)/'agents.sqlite',LocalVault())
            saved=store.save(ProviderInput(name='Fixture',base_url='https://fixture.test/v1',api_key='fixture-secret',
                                           protocol='responses',model='fixture-model'))
            with store.events.connect() as db:
                for role in ('intelligence','audit'):
                    db.execute('INSERT INTO agent_routes VALUES(?,?,?,?)',(role,saved['id'],'fixture-model','responses'))
            store.events.add([Event(symbol='BILI',source='fixture',category='news',title='Fixture event',url='https://fixture.test/news')])
            eid=store.events.events('BILI',stamp())[0]['id']
            service=AgentAutomation(store,lambda s:CONFIG[s])
            service.grant(GrantInput(confirmed=True,symbols=['BILI'],daily_tokens=8000,daily_microusd=20000,
                prices={role:{'input':2_000_000,'output':4_000_000} for role in ('intelligence','audit')}))
            body=AgentInput(agent='intelligence',symbol='BILI',event_id=eid)
            plan=prepare_agent(store,body)
            reservation,status=service.reserve(body,plan)
            self.assertEqual(status,'reserved')
            before=service.public()['microusd']
            self.assertEqual(service.settle(reservation),'unknown_usage')
            self.assertEqual(service.public()['microusd'],before)
            self.assertEqual(service.reserve(body,plan)[1],'unconfirmed_usage')

    def test_consent_daily_limits_pause_revoke_and_paired_execution(self):
        with tempfile.TemporaryDirectory() as temp:
            store=ProviderStore(Path(temp)/'agents.sqlite',LocalVault())
            provider=store.save(ProviderInput(name='Fixture',base_url='https://fixture.test/v1',api_key='fixture-secret',
                                              protocol='responses',model='fixture-model'))
            now=utcnow()
            with store.events.connect() as db:
                for role in ('intelligence','audit'):
                    db.execute('INSERT INTO agent_routes VALUES(?,?,?,?)',(role,provider['id'],'fixture-model','responses'))
            calls=[]
            replies=[{'direction':'neutral','relevance':.9,'magnitude':.2,'horizon_days':1,'evidence':'Bilibili fixture','reasoning':'Fixture only'},
                     {'verdict':'supported','evidence':'Bilibili fixture','reason':'Fixture only'}]
            def mock(request):
                result=replies[len(calls) % len(replies)]
                calls.append(request.url.path)
                return httpx.Response(200,json={'output_text':json.dumps(result),'usage':{'input_tokens':10,'output_tokens':20,'total_tokens':30}})
            service=AgentAutomation(store,lambda s:CONFIG[s],client_factory=lambda p,t:httpx.Client(transport=httpx.MockTransport(mock)))
            def add(index):
                store.events.add([Event(symbol='BILI',source='fixture',category='news',title='Bilibili fixture',
                    url=f'https://fixture.test/news/{index}')],captured=now-timedelta(minutes=1))
            def run():
                return service.run('BILI',now-timedelta(hours=1),now+timedelta(minutes=5))
            def grant(tokens,confirmed=True):
                return service.grant(GrantInput(confirmed=confirmed,symbols=['BILI'],daily_tokens=tokens,daily_microusd=10000,
                    prices={role:{'input':2_000_000,'output':2_000_000} for role in ('intelligence','audit')}))
            add(1)
            self.assertEqual(run()['reason'],'not_authorized')
            with self.assertRaises(HTTPException):
                grant(8000,False)
            grant(1)
            self.assertEqual(run()['items'][0]['status'],'daily_limit')
            self.assertFalse(calls)
            grant(8000)
            service.transition('pause')
            self.assertEqual(run()['reason'],'not_authorized')
            service.transition('resume')
            self.assertEqual([item['status'] for item in run()['items']],['settled','settled'])
            self.assertEqual(service.public()['tokens'],60)
            self.assertEqual(service.public()['microusd'],120)
            add(2)
            service.transition('revoke')
            self.assertEqual(run()['reason'],'not_authorized')
            self.assertEqual(calls,['/v1/responses','/v1/responses'])
            self.assertNotIn(b'fixture-secret',(Path(temp)/'agents.sqlite').read_bytes())

    def test_local_env_import_never_returns_key_or_contacts_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            local=path/'.env.local'
            local.write_text('FIP_AI_BASE_URL=https://fixture.test/v1\nFIP_AI_API_KEY=fixture-secret\n',encoding='utf-8')
            app=FastAPI()
            def no_http(*args):
                self.fail('An import must only write to the local vault')
            app.include_router(build_provider_router(path/'tmp.sqlite',lambda s:CONFIG[s],vault=LocalVault(),local_env=local,client_factory=no_http))
            with TestClient(app) as http:
                item=http.post('/api/v1/providers/import-local',json={})
                self.assertEqual(item.status_code,200)
                self.assertNotIn('fixture-secret',item.text)
                identical=http.post('/api/v1/providers/import-local',json={})
                self.assertEqual(item.json()['id'],identical.json()['id'])


class RoutingTests(unittest.TestCase):
    def test_gdelt_backoff_is_persistent_and_honors_retry_after(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'routing.sqlite'
            first=Store(path)
            start=at('2025-02-06T10:00')
            self.assertIsNone(first.reserve_source('gdelt',start))
            self.assertEqual(first.finish_source('gdelt',429,'240',start),stamp(start+timedelta(minutes=4)))
            second=Store(path)
            self.assertEqual(second.reserve_source('gdelt',start+timedelta(minutes=2)),stamp(start+timedelta(minutes=4)))
            later=start+timedelta(minutes=4)
            self.assertIsNone(second.reserve_source('gdelt',later))
            self.assertEqual(second.finish_source('gdelt',429,None,later),stamp(later+timedelta(minutes=2)))

    def test_network_modes_persist_without_storing_proxy_secret_in_sqlite(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'routing.sqlite'
            vault=LocalVault()
            settings=NetworkSettings(path,vault)
            self.assertEqual(settings.public()['mode'],'system')
            settings.save(NetworkInput(mode='custom',proxy='https://fixture:fixture-secret@proxy.example'))
            reopened=NetworkSettings(path,vault)
            self.assertEqual(reopened.connection()[0],'custom')
            self.assertNotIn(b'fixture-secret',path.read_bytes())
            reopened.save(NetworkInput(mode='direct'))
            self.assertEqual(settings.connection(),('direct',None))
