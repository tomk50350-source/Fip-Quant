"""V0.5 regression checks using isolated fixtures and a controlled premarket clock."""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend.fundamentals import FilingStore
from backend.intelligence import Event, stamp
from backend.market import CONFIG, next_sessions
from backend.model_releases import decide, qualification, select_releases
from backend.predictions import PredictionArchive
from backend.quant import VERSION, fit_predict
from backend.research_data import load_research


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def init_tables(db):
    db.executescript('''CREATE TABLE dataset(symbol,role,hash,captured,bars);
        CREATE TABLE active(symbol,role,hash);
        CREATE TABLE runs(id,symbol,horizon,result);''')


class ResearchRegressions(unittest.TestCase):
    def test_market_models_ignore_appended_intelligence_columns(self):
        random=np.random.default_rng(23)
        x=random.normal(size=(150,12)); y=random.normal(0,.04,size=150)
        train=np.arange(140); predict=np.arange(140,150)
        extra=np.full((150,7),np.nan)
        extra[::3]=random.normal(size=(50,7))
        with patch('backend.quant.HistGradientBoostingRegressor') as tree:
            fitted=tree.return_value.fit.return_value
            fitted.predict.return_value=np.zeros(10)
            expected=fit_predict(x,y,train,predict,['M02','M04-T'],1)[0]
            actual=fit_predict(np.c_[x,extra],y,train,predict,['M02','M04-T'],1)[0]
            self.assertTrue(np.isfinite(actual['M02']).all())
            np.testing.assert_allclose(expected['M02'],actual['M02'])
            for args in tree.return_value.fit.call_args_list:
                self.assertEqual(args.args[0].shape,(140,12))

    def test_latest_after_1200_and_overnight_visibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=FilingStore(Path(tmp)/'fixture.sqlite').store
            with store.connect() as db:
                init_tables(db)
            def event(i,**kwargs):
                return Event(symbol='BILI',source=kwargs.pop('source','fixture'),category=kwargs.pop('category','news'),
                    title=kwargs.pop('title',f'a-{i}'),url=kwargs.pop('url',f'https://fixture.example/{i}'),**kwargs)
            store.add([event(i) for i in range(1200)],captured=at('2024-01-15T17:00'))
            store.add([event(1201),event(1202,url='https://fixture.example/0')],captured=at('2025-02-06T07:00'))
            store.add([event(1203)],captured=at('2025-02-06T14:20'))
            store.add([event(1204,published_at='2025-02-06T14:16:00Z')],captured=at('2025-02-06T14:00'))
            store.add([event(1205,source='fed',category='policy',reported_date='2024-01-10')],captured=at('2025-02-06T07:00'))
            with store.connect() as db:
                result=load_research(db,'BILI',[['2025-02-05']],'no-ai',as_of=at('2025-02-06T14:15'))
            self.assertEqual(len(result['manifest']['events']),1203)
            self.assertEqual(result['matrix'][0,3],1)
            self.assertEqual(result['matrix'][0,4],0)
            self.assertEqual(result['matrix'][0,5],1)

    def test_dated_official_reconstruction_waits_until_next_local_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            store=FilingStore(Path(tmp)/'fixture.sqlite').store
            with store.connect() as db:
                init_tables(db)
            for source,category in (('fed','policy'),('index','news')):
                store.add([Event(symbol='BILI',source=source,category=category,title=source,
                    url=f'https://fixture.example/{source}',reported_date='2025-02-05')],captured=at('2025-02-10T14:00'))
            bars=[['2025-02-05'],['2025-02-06']]
            with store.connect() as db:
                strict=load_research(db,'BILI',bars,'no-ai')
                rebuilt=load_research(db,'BILI',bars,'reconstructed')
            self.assertEqual(strict['manifest']['basis'],'strict_observed')
            self.assertEqual(rebuilt['manifest']['basis'],'official_reconstruction')
            self.assertTrue(np.isnan(strict['matrix'][:,3:]).all())
            self.assertTrue(np.isnan(rebuilt['matrix'][0,4]))
            self.assertEqual(rebuilt['matrix'][1,4],1)
            self.assertTrue(np.isnan(rebuilt['matrix'][:,[3,-1]]).all())


class ArchiveRegressions(unittest.TestCase):
    def test_freeze_retry_pins_data_falls_back_and_never_backfills(self):
        with tempfile.TemporaryDirectory() as tmp:
            local=Path(tmp)/'fixture.sqlite'
            FilingStore(local)
            clock=[at('2025-02-06T14:00')]
            bars=[['2025-02-05',100,102,99,100,500,100]]
            market={'bars':json.dumps(bars),'source':'fixture','hash':'original','basis':'test',
                    'captured':stamp(at('2025-02-05T22:00'))}
            alternate={**market,'hash':'alternate'}
            active=[market]; collected=[]
            def collect(symbol,config):
                collected.append(symbol)
                return {'sources':[{'source':'fixture','status':'ok'}]}
            def active_snapshot(db,symbol,role):
                return active[0] if role=='primary' else None
            def saved(db,symbol,role,fingerprint):
                return market if role=='primary' and fingerprint=='original' else None
            archive=PredictionArchive(local,lambda s:CONFIG[s],lambda *a:None,active_snapshot,
                lambda:clock[0],collect=collect,saved_snapshot=saved)
            with archive.store.connect() as db:
                init_tables(db)
            def model(symbol,prices,bench,horizon):
                if horizon!=1 and not retry[0]:
                    return {'snapshot':None}
                target=next_sessions(CONFIG[symbol],prices[-1][0],horizon)[-1]
                return {'snapshot':dict(as_of=prices[-1][0],target=target,return_log=.01,price=101,probability=.6,
                    lo=92,hi=110,m00=dict(return_log=0,price=100,probability=.5,lo=91,hi=109))}
            retry=[False]
            with patch('backend.predictions.study',side_effect=model):
                self.assertEqual(archive.tick('BILI')['created'],1)
                active[0]=alternate
                retry[0]=True
                clock[0]=at('2025-02-06T14:10')
                self.assertEqual(archive.tick('BILI')['created'],3)
                self.assertEqual(collected,['BILI'])
                rows=archive.list('BILI')['items']
                self.assertTrue(all(r['forecast']['market_hash']=='original' and r['forecast']['price']==100 for r in rows))
                self.assertTrue(all(r['forecast']['fallback_reason']=='no_validated_release' for r in rows))
                clock[0]=at('2025-02-07T21:50')
                self.assertEqual(archive.tick('BILI',manual=True)['created'],0)
                self.assertIsNone(archive.frozen('BILI','2025-02-07'))
            with self.assertRaises(sqlite3.IntegrityError),archive.store.connect() as db:
                db.execute('DELETE FROM prediction_freezes')

    def test_release_qualification_rollback_and_historical_reconstruction_exclusion(self):
        metric=dict(n=80,mae=1.,brier=.25,interval_coverage=.8,interval_width=.16)
        r=dict(version=VERSION,mode='no-ai',research_manifest={'basis':'strict_observed'},
            metrics={'M00':metric,'M04-F':{**metric,'brier':.23},'M05-LGB':{**metric,'mae':.98}},
            calibration_losses={'M00':1.,'M05-LGB':.98},gate_history=[{}],snapshot={'price_gate':{'M05-LGB':'active'}})
        self.assertEqual(qualification(r,'M05-LGB'),{'probability':True,'interval':True})
        with self.assertRaises(ValueError):
            qualification({**r,'mode':'reconstructed'},'M05-LGB')
        with tempfile.TemporaryDirectory() as tmp:
            archive=PredictionArchive(Path(tmp)/'fixture.sqlite',lambda s:CONFIG[s],lambda *a:None,lambda *a:None)
            with archive.store.connect() as db:
                init_tables(db)
                db.execute('INSERT INTO runs VALUES(?,?,?,?)',('valid','BILI',1,json.dumps(r)))
                first=stamp(at('2025-02-06T13:00')); second=stamp(at('2025-02-06T14:00'))
                chosen=decide(db,'BILI',1,first,'promote','Fixture passed','valid','M05-LGB')
                decide(db,'BILI',1,second,'rollback','Fixture rollback')
                self.assertEqual(select_releases(db,'BILI',first)['1']['id'],chosen['id'])
                self.assertEqual(select_releases(db,'BILI',second),{})
            with self.assertRaises(sqlite3.IntegrityError),archive.store.connect() as db:
                db.execute('UPDATE model_releases SET reason=?',('changed',))

    def test_released_candidate_rechecks_live_gate_and_inherits_baseline_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive=PredictionArchive(Path(tmp)/'fixture.sqlite',lambda s:CONFIG[s],lambda *a:None,lambda *a:None)
            release=dict(mode='no-ai',model='M05-LGB',components={'probability':False,'interval':False})
            frozen={'frozen_at':stamp(at('2025-02-06T14:00')),'releases':{'1':release},
                'inputs':{'no-ai':dict(fingerprint='known',manifest={'peers':{}},latest={'overnight_event_count':2})}}
            snapshot=dict(return_log=.01,price=101,probability=.6,lo=92,hi=110,
                m00=dict(return_log=0,price=100,probability=.5,lo=91,hi=109),
                price_gate={'M05-LGB':'active'},model_returns={'M05-LGB':.014})
            material={'fingerprint':'known'}
            with patch('backend.predictions.load_research',return_value=material), \
                 patch('backend.predictions.study',return_value={'snapshot':snapshot}) as model:
                first=archive.forecast('BILI',[],[],1,frozen)
                self.assertEqual(model.call_args.args[-1]['allowed_models'],{'M05-LGB'})
                self.assertEqual((first['price_model'],first['price'],first['probability'],first['lo']),('M05-LGB',101,.5,91))
                snapshot['price_gate']['M05-LGB']='retired_on_matured_results'
                second=archive.forecast('BILI',[],[],1,frozen)
                self.assertEqual((second['price_model'],second['price']),('M00',100))
