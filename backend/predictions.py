"""Append-only live forecasts and outcomes, driven by exchange schedules."""
import hashlib
import json
import math
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from typing import Literal

from .forward_eval import ALIGNMENT, enroll, evidence, initialize_forward, public_cohort, timing
from .intelligence import Store, digest, parse_stamp, stamp
from .market import calendar, utcnow
from .model_releases import decide, initialize_releases, select_releases
from .quant import HORIZONS, VERSION, study
from .research_data import FEATURES, load_research


class ScheduleInput(BaseModel):
    symbol: str
    enabled: bool


class CycleInput(BaseModel):
    symbol: str


class ReleaseInput(BaseModel):
    symbol: str
    horizon: Literal[1,3,5,20]
    action: Literal['promote','rollback']
    reason: str = Field(min_length=1,max_length=300)
    run_id: str | None = None
    model: str | None = None


def price_ai_source(forecast, row):
    """Attribute the issued price only. Separate research trials are never used as evidence of adoption."""
    model=forecast.get('price_model')
    weights=forecast.get('weights') or {}
    if weights=={'M00':1.} and model in (None,'M00'):
        return 'baseline'
    release=forecast.get('release') or {}
    if (not model or forecast.get('fallback_reason') or model!=release.get('model')
            or weights.get(model,0)<=0):
        return 'unconfirmed'
    if release.get('mode')=='no-ai':
        return 'without_ai'
    ai_fingerprint=(forecast.get('research_fingerprints') or {}).get('verified-ai')
    if (release.get('mode')=='verified-ai' and ai_fingerprint and ai_fingerprint==row['ai_fingerprint']
            and row['freeze_hash'] and row['freeze_hash']==forecast.get('freeze_fingerprint')
            and row['release_record'] and json.loads(row['release_record'])==release
            and (release.get('recipe') or {}).get('weights')==weights
            and row['review_count'] and isinstance(row['ai_score'],(int,float)) and math.isfinite(row['ai_score'])):
        return 'reviewed_input'
    return 'unconfirmed'


def news_direction(frozen):
    """Independent one-session hypothesis. Never promoted as a price candidate."""
    inputs=frozen['inputs'].get('verified-ai',{})
    score=inputs.get('latest',{}).get('reviewed_ai_sentiment_7d')
    if not inputs.get('manifest',{}).get('reviews') or score is None or not math.isfinite(score) or score==0:
        return None
    return {'rule':'reviewed_sentiment_sign_v1','direction':'up' if score>0 else 'down',
            'score':score,'fingerprint':inputs['fingerprint']}


def latest_automation(row):
    if not row:
        return None
    report=json.loads(row['payload'])
    ai=next((item for item in report if item.get('source')=='automatic-ai'),{})
    items=ai.get('items',[])
    last=items[-1] if items else {}
    status=ai.get('status','not_run')
    if status=='checked':
        status=last.get('status','no_new_events')
    if status=='skipped':
        status=ai.get('reason','not_run')
    news_ok=any(item.get('category')=='news' and item.get('status')=='ok' for item in report)
    return {'session':row['issued_session'],'status':status,'news_ok':news_ok,
            'detail':last.get('detail'),'completed':sum(bool(item.get('id')) for item in items)}


class PredictionArchive:
    def __init__(self,path,instrument,sync,active,clock=utcnow,collect=None,saved_snapshot=None,*,aligned=False,automation=None):
        self.store=Store(path)
        self.instrument=instrument
        self.sync=sync
        self.active=active
        self.clock=clock
        self.collect=collect
        self.saved_snapshot=saved_snapshot
        self.aligned=aligned
        self.automation=automation
        self.lock=threading.Lock()
        self.last_attempt={}
        self.last_collection={}
        with self.store.connect() as db:
            initialize_releases(db)
            db.executescript('''
                CREATE TABLE IF NOT EXISTS prediction_schedule(symbol TEXT PRIMARY KEY,enabled INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS predictions(
                    id TEXT PRIMARY KEY,symbol TEXT NOT NULL,issued_session TEXT NOT NULL,target TEXT NOT NULL,
                    horizon INTEGER NOT NULL,generated_at TEXT NOT NULL,cutoff TEXT NOT NULL,payload TEXT NOT NULL,
                    UNIQUE(symbol,issued_session,horizon));
                CREATE TABLE IF NOT EXISTS prediction_outcomes(
                    prediction TEXT PRIMARY KEY REFERENCES predictions(id), verified_at TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prediction_cycles(
                    id INTEGER PRIMARY KEY,symbol TEXT NOT NULL,checked_at TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS prediction_freezes(
                    symbol TEXT NOT NULL,issued_session TEXT NOT NULL,frozen_at TEXT NOT NULL,
                    cutoff TEXT NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(symbol,issued_session));
                CREATE TABLE IF NOT EXISTS premarket_collection(id INTEGER PRIMARY KEY,symbol TEXT NOT NULL,
                    issued_session TEXT NOT NULL,started_at TEXT NOT NULL,completed_at TEXT NOT NULL,payload TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS freezes_no_update BEFORE UPDATE ON prediction_freezes
                    BEGIN SELECT RAISE(ABORT,'immutable premarket freeze'); END;
                CREATE TRIGGER IF NOT EXISTS freezes_no_delete BEFORE DELETE ON prediction_freezes
                    BEGIN SELECT RAISE(ABORT,'immutable premarket freeze'); END;
                CREATE TRIGGER IF NOT EXISTS predictions_no_update BEFORE UPDATE ON predictions
                    BEGIN SELECT RAISE(ABORT,'immutable prediction'); END;
                CREATE TRIGGER IF NOT EXISTS predictions_no_delete BEFORE DELETE ON predictions
                    BEGIN SELECT RAISE(ABORT,'immutable prediction'); END;
                CREATE TRIGGER IF NOT EXISTS outcomes_no_update BEFORE UPDATE ON prediction_outcomes
                    BEGIN SELECT RAISE(ABORT,'immutable outcome'); END;
                CREATE TRIGGER IF NOT EXISTS outcomes_no_delete BEFORE DELETE ON prediction_outcomes
                    BEGIN SELECT RAISE(ABORT,'immutable outcome'); END;
            ''')
            initialize_forward(db)

    def schedule(self,symbol,enabled=None):
        self.instrument(symbol)
        with self.store.connect() as db:
            if enabled is not None:
                db.execute('INSERT INTO prediction_schedule VALUES(?,?) ON CONFLICT(symbol) DO UPDATE SET enabled=excluded.enabled',
                           (symbol,enabled))
            row=db.execute('SELECT enabled FROM prediction_schedule WHERE symbol=?',(symbol,)).fetchone()
        return {'symbol':symbol,'enabled':bool(row and row['enabled']),'horizons':list(HORIZONS),
                'window':'开盘前 45 分钟起采集，提前 25 分钟冻结，提前 15 分钟停止写入。收盘 30 分钟后核验。'
                if self.aligned else '交易所开盘前 45 至 15 分钟，进程保持运行；收盘后 30 分钟起核验。'}

    def list(self,symbol):
        self.instrument(symbol)
        with self.store.connect() as db:
            rows=db.execute('''SELECT p.*,o.verified_at,o.payload AS outcome,
                         json_extract(f.payload,'$.fingerprint') AS freeze_hash,
                         json_extract(f.payload,'$.inputs."verified-ai".fingerprint') AS ai_fingerprint,
                         json_extract(f.payload,'$.inputs."verified-ai".latest.reviewed_ai_sentiment_7d') AS ai_score,
                         json_array_length(f.payload,'$.inputs."verified-ai".manifest.reviews') AS review_count,
                         json_extract(f.payload,'$.releases."' || p.horizon || '"') AS release_record
                         FROM predictions p LEFT JOIN prediction_outcomes o ON p.id=o.prediction
                         LEFT JOIN prediction_freezes f ON f.symbol=p.symbol AND f.issued_session=p.issued_session
                            AND json_extract(p.payload,'$.release.mode')='verified-ai'
                         WHERE p.symbol=?
                         ORDER BY p.issued_session DESC,p.horizon LIMIT 100''',(symbol,)).fetchall()
            log=db.execute('SELECT checked_at,payload FROM prediction_cycles WHERE symbol=? ORDER BY id DESC LIMIT 1',(symbol,)).fetchone()
            schedule=db.execute('SELECT enabled FROM prediction_schedule WHERE symbol=?',(symbol,)).fetchone()
            collection=db.execute('''SELECT issued_session,payload FROM premarket_collection
                WHERE symbol=? ORDER BY issued_session DESC,id DESC LIMIT 1''',(symbol,)).fetchone()
            shadows={}
            for outcome in db.execute('''SELECT s.* FROM shadow_outcomes s JOIN predictions p ON p.id=s.prediction
                WHERE p.symbol=? ORDER BY p.issued_session DESC,p.horizon LIMIT 300''',(symbol,)):
                shadows.setdefault(outcome['prediction'],{})[outcome['mode']]={'verified_at':outcome['verified_at'],**json.loads(outcome['payload'])}
        items=[]
        for row in rows:
            forecast=json.loads(row['payload'])
            items.append({**{key:row[key] for key in ('id','symbol','issued_session','target','horizon','generated_at','cutoff','verified_at')},
                          'forecast':forecast,'price_ai_source':price_ai_source(forecast,row),
                          'outcome':json.loads(row['outcome']) if row['outcome'] else None,
                          'shadow_outcomes':shadows.get(row['id'],{})})
        return {'items':items,'schedule_enabled':bool(schedule and schedule['enabled']),
                'latest_automation':latest_automation(collection),'latest_check':dict(checked_at=log['checked_at'],**json.loads(log['payload'])) if log else None}

    def log(self,symbol,result):
        with self.store.connect() as db:
            db.execute('INSERT INTO prediction_cycles(symbol,checked_at,payload) VALUES(?,?,?)',
                       (symbol,stamp(self.clock()),json.dumps(result,ensure_ascii=False)))
        return result

    def snapshot(self,symbol):
        with self.store.connect() as db:
            return self.active(db,symbol,'primary'), self.active(db,symbol,'benchmark')

    def frozen(self,symbol,session):
        with self.store.connect() as db:
            row=db.execute('SELECT payload FROM prediction_freezes WHERE symbol=? AND issued_session=?',
                           (symbol,session)).fetchone()
        return json.loads(row['payload']) if row else None

    def freeze(self,symbol,session,cutoff,primary,benchmark,collection,*,decision=None):
        captured=self.clock()
        frozen_at=stamp(captured)
        observed=stamp(decision or captured)
        if captured>cutoff or (decision and captured<decision) or (parse_stamp(primary['captured']) or '~')>observed:
            return None
        if benchmark and (parse_stamp(benchmark['captured']) or '~')>observed:
            benchmark=None
        with self.store.connect() as db:
            # Serialize the freeze and its immutable input references with other writers.
            db.execute('BEGIN IMMEDIATE')
            releases=select_releases(db,symbol,observed,require_forward=self.aligned)
            inputs={}
            prices=json.loads(primary['bars'])
            modes=('no-ai','verified-ai') if self.aligned else {'no-ai',*(release['mode'] for release in releases.values())}
            latest_observed=not self.aligned or any(item.get('category')=='news' and item.get('status')=='ok' for item in collection)
            for mode in modes:
                material=load_research(db,symbol,prices,mode,as_of=decision or captured,aligned=self.aligned,
                                       latest_observed=latest_observed)
                row=material['matrix'][-1]
                features={key:float(v) if math.isfinite(v) else None for key,v in zip(FEATURES,row)}
                inputs[mode]=dict(fingerprint=material['fingerprint'],manifest=material['manifest'],latest=features)
            freeze=dict(frozen_at=frozen_at,cutoff=stamp(cutoff),version=VERSION,
                        primary=primary['hash'],benchmark=benchmark['hash'] if benchmark else None,
                        collection=collection,inputs=inputs,releases=releases)
            if self.aligned:
                cohort=enroll(db,symbol,self.instrument(symbol),VERSION,session,prices[-1][0],captured)
                freeze.update(alignment=ALIGNMENT,decision_at=observed,anchor=prices[-1][0],cohort=cohort)
                freeze['fingerprint']=digest(freeze)
            if self.clock()>cutoff:
                return None
            db.execute('INSERT OR IGNORE INTO prediction_freezes VALUES(?,?,?,?,?)',
                       (symbol,session,frozen_at,stamp(cutoff),json.dumps(freeze,ensure_ascii=False,sort_keys=True)))
        return self.frozen(symbol,session)

    def snapshot_before(self,symbol,decision):
        with self.store.connect() as db:
            return tuple(db.execute('''SELECT * FROM dataset WHERE symbol=? AND role=? AND julianday(captured)<=julianday(?)
                    ORDER BY json_extract(bars,'$[#-1][0]') DESC,captured DESC,hash LIMIT 1''',
                    (symbol,role,stamp(decision))).fetchone() for role in ('primary','benchmark'))

    def collect_aligned(self,symbol,config,session,anchor_close,decision):
        started=self.clock()
        with self.store.connect() as db:
            prior=db.execute('SELECT 1 FROM premarket_collection WHERE symbol=? AND issued_session=? LIMIT 1',
                             (symbol,session)).fetchone()
        if prior or started>=decision:
            return
        try:
            report=self.collect(symbol,config)['sources']
        except Exception as error:
            report=[{'source':'collection','status':'failed','reason':type(error).__name__}]
        if self.automation and self.clock()<decision:
            try:
                report.append(self.automation(symbol,anchor_close,decision))
            except Exception as error:
                report.append({'source':'automatic-ai','status':'failed','reason':type(error).__name__})
        with self.store.connect() as db:
            db.execute('INSERT INTO premarket_collection(symbol,issued_session,started_at,completed_at,payload) VALUES(?,?,?,?,?)',
                       (symbol,session,stamp(started),stamp(self.clock()),json.dumps(report,ensure_ascii=False)))

    def collected_before(self,symbol,session,decision):
        with self.store.connect() as db:
            row=db.execute('''SELECT payload FROM premarket_collection WHERE symbol=? AND issued_session=? AND completed_at<=?
                ORDER BY id DESC LIMIT 1''',(symbol,session,stamp(decision))).fetchone()
        return json.loads(row['payload']) if row else [{'source':'premarket','status':'missing_before_decision'}]

    def tick(self,symbol,manual=False):
        config=self.instrument(symbol)
        with self.lock:
            return self.run_locked(symbol,config,manual)

    def run_locked(self,symbol,config,manual):
        current=self.clock()
        cal=calendar(config)
        session=current.astimezone(ZoneInfo(config['tz'])).date().isoformat()
        covered=cal.first_session.date().isoformat()<=session<=cal.last_session.date().isoformat()
        start,decision,cutoff=timing(cal,session) if covered and cal.is_session(session) else (None,None,None)
        in_window=cutoff and start<=current<=cutoff
        with self.store.connect() as db:
            issued={row['horizon'] for row in db.execute('SELECT horizon FROM predictions WHERE symbol=? AND issued_session=?',(symbol,session))}
            pending=db.execute('''SELECT p.* FROM predictions p LEFT JOIN prediction_outcomes o ON p.id=o.prediction
                                  WHERE p.symbol=? AND p.target<=? AND o.prediction IS NULL''',(symbol,session)).fetchall()
        waiting=[row for row in pending if cal.first_session.date().isoformat()<=row['target']<=cal.last_session.date().isoformat()
                 and cal.is_session(row['target']) and cal.session_close(row['target']).to_pydatetime()+timedelta(minutes=30)<=current]
        wants_forecast=bool(in_window and set(HORIZONS)-issued)
        if not wants_forecast and not waiting:
            result={'status':'calendar_unavailable' if not covered else 'outside_window' if not in_window else 'already_recorded','created':0,'verified':0}
            return self.log(symbol,result) if manual else result
        primary,benchmark=self.snapshot(symbol)
        anchor=cal.previous_session(session).date().isoformat() if wants_forecast else None
        pinned=self.frozen(symbol,session) if wants_forecast and self.saved_snapshot else None
        last=json.loads(primary['bars'])[-1][0] if primary else None
        benchmark_last=json.loads(benchmark['bars'])[-1][0] if benchmark else None
        desired=max(([anchor] if anchor else [])+[row['target'] for row in waiting])
        sync_error=None
        refresh_benchmark=self.saved_snapshot and wants_forecast and (not benchmark_last or benchmark_last<anchor)
        can_refresh=not self.aligned or not wants_forecast or bool(waiting) or current<decision
        if can_refresh and (not pinned or waiting) and (not last or last<desired or refresh_benchmark):
            last_attempt=self.last_attempt.get(symbol)
            if last_attempt and current-last_attempt<timedelta(minutes=5) and not manual:
                sync_error='retry_pending'
            else:
                self.last_attempt[symbol]=current
                try:
                    self.sync(symbol,config)
                    primary,benchmark=self.snapshot(symbol)
                except Exception as error:
                    sync_error=type(error).__name__
        created=verified=0
        if self.aligned and wants_forecast and not pinned:
            if self.collect and self.clock()<decision:
                self.collect_aligned(symbol,config,session,cal.session_close(anchor).to_pydatetime(),decision)
            if decision<=self.clock()<=cutoff:
                p,b=self.snapshot_before(symbol,decision)
                if p and json.loads(p['bars'])[-1][0]==anchor:
                    pinned=self.freeze(symbol,session,cutoff,p,b,self.collected_before(symbol,session,decision),decision=decision)
            elif not waiting:
                return {'status':'waiting_for_freeze','created':0,'verified':0,'decision_at':stamp(decision)}
        elif self.collect and wants_forecast and not pinned and self.clock()<cutoff:
            previous=self.last_collection.get(symbol)
            if not previous or previous[0]!=session or current-previous[1]>=timedelta(minutes=5):
                try:
                    collection=self.collect(symbol,config)['sources']
                except Exception as error:
                    collection=[{'status':'failed','reason':type(error).__name__}]
                self.last_collection[symbol]=(session,current,collection)
            if primary and json.loads(primary['bars'])[-1][0]==anchor:
                pinned=self.freeze(symbol,session,cutoff,primary,benchmark,self.last_collection[symbol][2])
        if wants_forecast and self.saved_snapshot and pinned and pinned['version']==VERSION:
            with self.store.connect() as db:
                p=self.saved_snapshot(db,symbol,'primary',pinned['primary'])
                b=self.saved_snapshot(db,symbol,'benchmark',pinned['benchmark'])
            if p and json.loads(p['bars'])[-1][0]==anchor:
                created=self.issue(symbol,session,cutoff,json.loads(p['bars']),p,b,issued,pinned)
        if primary:
            prices=json.loads(primary['bars'])
            if not self.saved_snapshot and wants_forecast and prices[-1][0]==anchor and self.clock()<=cutoff:
                created=self.issue(symbol,session,cutoff,prices,primary,benchmark,issued)
            if waiting:
                verified=self.verify(waiting,prices,primary)
        result={'status':'completed' if created or verified else 'waiting_for_data_or_cutoff',
                'created':created,'verified':verified,'sync_error':sync_error,'session':session,
                'required_close':anchor,'market_close':json.loads(primary['bars'])[-1][0] if primary else None,
                'frozen_at':pinned['frozen_at'] if pinned else None}
        return self.log(symbol,result)

    def issue(self,symbol,session,cutoff,prices,primary,benchmark,issued,frozen=None):
        upper=stamp(cutoff)
        observed=stamp(self.clock())
        if not parse_stamp(primary['captured']) or parse_stamp(primary['captured'])>observed:
            return 0
        if benchmark and (not parse_stamp(benchmark['captured']) or parse_stamp(benchmark['captured'])>observed):
            benchmark=None
        matched=json.loads(benchmark['bars']) if benchmark else []
        created=0
        for horizon in HORIZONS:
            if horizon in issued or self.clock()>cutoff:
                continue
            try:
                prediction=self.forecast(symbol,prices,matched,horizon,frozen)
            except ValueError as error:
                self.log(symbol,{'status':'forecast_rejected','session':session,'horizon':horizon,'reason':str(error)})
                continue
            if not prediction or self.clock()>cutoff:
                continue
            payload={**prediction,'version':VERSION,'market_hash':primary['hash'],
                     'benchmark_hash':benchmark['hash'] if benchmark else None,
                     'market_source':primary['source'],'market_basis':primary['basis']}
            identifier=hashlib.sha256(f'{symbol}|{session}|{horizon}'.encode()).hexdigest()
            with self.store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                generated=stamp(self.clock())
                if generated>upper:
                    continue
                created+=db.execute('INSERT OR IGNORE INTO predictions VALUES(?,?,?,?,?,?,?,?)',
                    (identifier,symbol,session,prediction['target'],horizon,generated,upper,json.dumps(payload,ensure_ascii=False))).rowcount
        return created

    def forecast(self,symbol,prices,matched,horizon,frozen):
        if not frozen:
            return study(symbol,prices,matched,horizon)['snapshot']
        if frozen.get('alignment')==ALIGNMENT:
            return self.aligned_forecast(symbol,prices,matched,horizon,frozen)
        release=frozen['releases'].get(str(horizon))
        fallback='no_validated_release'
        if release:
            recipe=frozen['inputs'][release['mode']]
            with self.store.connect() as db:
                material=load_research(db,symbol,prices,release['mode'],as_of=datetime.fromisoformat(frozen['frozen_at']),
                                       peer_fingerprints=recipe['manifest']['peers'])
            material['allowed_models']={release['model']}
            fallback='frozen_inputs_changed'
            if material['fingerprint']==recipe['fingerprint']:
                try:
                    candidate=study(symbol,prices,matched,horizon,material)['snapshot']
                except (ValueError,ImportError,ArithmeticError,RuntimeError):
                    candidate=None
                fallback='release_unavailable_or_retired'
                if candidate and candidate['price_gate'].get(release['model'])=='active' and candidate['model_returns'].get(release['model']) is not None:
                    return self.archive_payload(candidate,frozen,release,None)
        baseline=study(symbol,prices,matched,horizon)['snapshot']
        return self.archive_payload(baseline,frozen,release,fallback) if baseline else None

    def aligned_forecast(self,symbol,prices,matched,horizon,frozen):
        cohort=frozen['cohort']
        training_end=cohort['train_through'] if cohort else None
        baseline=study(symbol,prices,matched,horizon,training_end=training_end)['snapshot']
        if not baseline:
            return None
        release=frozen['releases'].get(str(horizon))
        fallback='no_validated_release'
        used=baseline
        shadows={'m00':{'status':'recorded','forecast':{
            **baseline['m00'],'as_of':baseline['as_of'],'target':baseline['target'],'anchor':baseline['anchor'],
            'weights':{'M00':1.},'training_end':training_end}}}
        materials={}
        for mode,recipe in (cohort['recipes'].items() if cohort else ()):
            result,reason=self.run_recipe(symbol,prices,matched,horizon,frozen,recipe,training_end,materials)
            if result and result.get('candidate_shadow'):
                shadows[mode]={'status':'recorded','forecast':{**result['candidate_shadow'],'training_end':training_end}}
            else:
                shadows[mode]={'status':'unavailable','reason':reason}
            if (release and release['recipe']==recipe and release['training_end']==training_end and
                    result and result.get('candidate_shadow')):
                used=result
        if release:
            if used is baseline:
                result,reason=self.run_recipe(symbol,prices,matched,horizon,frozen,release['recipe'],release['training_end'],materials)
                if result and result.get('candidate_shadow'):
                    used=result
            if used is not baseline and used['price_gate'].get(release['model'])=='active':
                fallback=None
            else:
                fallback='release_unavailable_or_retired'
                used=baseline
        if fallback:
            prediction=self.archive_payload(baseline,frozen,release,fallback)
        else:
            # Release the exact forecast shape and fusion weights that were shadowed.
            selected={**used,**used['candidate_shadow']}
            prediction=self.archive_payload(selected,frozen,release,None)
        if horizon==1:
            prediction['news_direction']=news_direction(frozen)
        return {**prediction,'decision_at':frozen['decision_at'],'freeze_fingerprint':frozen['fingerprint'],
                'cohort':cohort['id'] if cohort else None,'training_end':release['training_end'] if not fallback else training_end,
                'shadows':shadows}

    def run_recipe(self,symbol,prices,matched,horizon,frozen,recipe,training_end,cache):
        mode=recipe['mode']
        if mode=='verified-ai' and frozen['inputs'][mode]['latest']['reviewed_ai_sentiment_7d'] is None:
            return None,'missing_audited_premarket_signal'
        if mode not in cache:
            inputs=frozen['inputs'][mode]
            with self.store.connect() as db:
                cache[mode]=load_research(db,symbol,prices,mode,as_of=datetime.fromisoformat(frozen['decision_at']),aligned=True,
                    latest_observed=inputs['manifest']['latest_observed'],peer_fingerprints=inputs['manifest']['peers'])
        raw=cache[mode]
        if raw['fingerprint']!=frozen['inputs'][mode]['fingerprint']:
            return None,'frozen_inputs_changed'
        material={**raw,'recipe':recipe,'allowed_models':{recipe['model']}}
        try:
            result=study(symbol,prices,matched,horizon,material,training_end=training_end)['snapshot']
        except ValueError as error:
            return None,str(error)
        except (ImportError,ArithmeticError,RuntimeError) as error:
            return None,type(error).__name__
        return result,'candidate_or_calibration_unavailable'

    @staticmethod
    def archive_payload(snapshot,frozen,release,fallback):
        prediction=dict(snapshot)
        component_models={'price':'M00','probability':'M00','interval':'M00'}
        if fallback:
            prediction.update(snapshot['m00'])
            prediction['weights']={'M00':1.}
        else:
            component_models['price']=release['model']
            if release['components']['probability'] and snapshot['probability_gate']['status']=='active':
                component_models['probability']='calibrated_logistic'
            else:
                prediction['probability']=snapshot['m00']['probability']
            if release['components']['interval']:
                component_models['interval']=release['model']
            else:
                prediction.update({key:snapshot['m00'][key] for key in ('lo','hi')})
        return dict(prediction,price_model='M00' if fallback else release['model'],release=release,
                    component_models=component_models,
                    fallback_reason=fallback,freeze_at=frozen['frozen_at'],
                    research_fingerprints={mode:data['fingerprint'] for mode,data in frozen['inputs'].items()},
                    overnight_events=frozen['inputs']['no-ai']['latest']['overnight_event_count'])

    def verify(self,pending,prices,primary):
        by_day={row[0]:row for row in prices}
        count=0
        with self.store.connect() as db:
            for sent in pending:
                forecast=json.loads(sent['payload'])
                anchor=by_day.get(forecast['as_of']); actual=by_day.get(sent['target'])
                if not anchor or not actual:
                    continue
                realized=math.log(actual[6]/anchor[6])
                same_basis=not forecast.get('market_basis') or forecast['market_basis']==primary['basis']
                comparable=same_basis and math.isclose(actual[6]/actual[4],anchor[6]/anchor[4],rel_tol=.0001)
                payload=dict(target=sent['target'],actual_close=actual[4],actual_log_return=realized,
                    return_absolute_error=abs(realized-forecast['return_log']),
                    probability_brier=(forecast['probability']-int(realized>0))**2,
                    price_absolute_error=abs(actual[4]-forecast['price']) if comparable else None,
                    price_interval_covered=forecast['lo']<=actual[4]<=forecast['hi'] if comparable else None,
                    source=primary['source'],basis=primary['basis'],market_hash=primary['hash'],
                    diagnostics=dict(reference_return_absolute_error=abs(realized),
                        excess_return_absolute_error=abs(realized-forecast['return_log'])-abs(realized),
                        price_comparable=comparable,matched_adjustment_basis=same_basis,
                        direction_wrong=(forecast['probability']>=.5)!=(realized>0),
                        price_interval_missed=(not forecast['lo']<=actual[4]<=forecast['hi']) if comparable else None,
                        fallback_reason=forecast.get('fallback_reason')))
                signal=forecast.get('news_direction')
                if signal and same_basis and sent['horizon']==1:
                    payload['news_direction_hit']=(realized>0 if signal['direction']=='up' else realized<0)
                count+=db.execute('INSERT OR IGNORE INTO prediction_outcomes VALUES(?,?,?)',
                                  (sent['id'],stamp(self.clock()),json.dumps(payload,ensure_ascii=False))).rowcount
                if forecast.get('cohort') and same_basis:
                    for mode,arm in forecast.get('shadows',{}).items():
                        if arm['status']!='recorded':
                            continue
                        point=arm['forecast']
                        lower=math.log(point['lo']/point['anchor'])
                        upper=math.log(point['hi']/point['anchor'])
                        score={'return_absolute_error':abs(realized-point['return_log']),
                               'probability_brier':(point['probability']-int(realized>0))**2,
                               'return_interval_covered': lower<=realized<=upper,'return_interval_width':upper-lower,
                               'actual_return':realized,'actual_close':actual[4],'target':sent['target'],
                               'source':primary['source'],'market_hash':primary['hash'],'version':forecast['version'],
                               'prediction_at':sent['generated_at'],'decision_at':forecast['decision_at']}
                        db.execute('INSERT OR IGNORE INTO shadow_outcomes VALUES(?,?,?,?,?,?)',
                            (sent['id'],mode,forecast['cohort'],point.get('recipe'),stamp(self.clock()),json.dumps(score,ensure_ascii=False)))
        return count

    def loop(self,stop):
        while not stop.is_set():
            with self.store.connect() as db:
                symbols=[row['symbol'] for row in db.execute('SELECT symbol FROM prediction_schedule WHERE enabled=1')]
            for symbol in symbols:
                if stop.is_set():
                    break
                try:
                    self.tick(symbol)
                except Exception as exc:
                    self.log(symbol,{'status':'failed','reason':type(exc).__name__,'created':0,'verified':0})
            stop.wait(60)

    def router(self):
        r=APIRouter(prefix='/api/v1/predictions')

        @r.get('')
        def results(symbol:str):
            return self.list(symbol)

        @r.get('/schedule')
        def schedule(symbol:str):
            return self.schedule(symbol)

        @r.post('/schedule')
        def save(schedule:ScheduleInput):
            return self.schedule(schedule.symbol,schedule.enabled)

        @r.post('/check')
        def check(request:CycleInput):
            return self.tick(request.symbol,manual=True)

        @r.get('/freeze')
        def frozen(symbol:str,session:str):
            self.instrument(symbol)
            return self.frozen(symbol,session)

        @r.get('/releases')
        def releases(symbol:str):
            self.instrument(symbol)
            with self.store.connect() as db:
                return [dict(row) for row in db.execute('SELECT * FROM model_releases WHERE symbol=? ORDER BY id DESC',(symbol,))]

        @r.post('/releases')
        def release(request:ReleaseInput):
            self.instrument(request.symbol)
            try:
                with self.store.connect() as db:
                    return decide(db,when=stamp(self.clock()),require_forward=self.aligned,**request.model_dump())
            except ValueError as error:
                raise HTTPException(409,str(error)) from None

        @r.get('/forward')
        def forward(symbol:str):
            config=self.instrument(symbol)
            with self.store.connect() as db:
                items=[public_cohort(row,db) for row in db.execute('SELECT * FROM forward_cohorts WHERE symbol=? ORDER BY first_session DESC LIMIT 10',(symbol,)).fetchall()]
                return {'items':[dict(item,validation={str(h):{mode:evidence(db,item,config,h,mode,self.clock())
                        for mode in item['recipes']} for h in HORIZONS}) for item in items]}

        return r
