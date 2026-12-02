"""Append-only live forecasts and outcomes, driven by exchange schedules."""
import hashlib
import json
import math
import threading
from datetime import timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from pydantic import BaseModel

from .intelligence import Store, parse_stamp, stamp
from .market import calendar, utcnow
from .quant import HORIZONS, VERSION, study


class ScheduleInput(BaseModel):
    symbol: str
    enabled: bool


class CycleInput(BaseModel):
    symbol: str


class PredictionArchive:
    def __init__(self,path,instrument,sync,active,clock=utcnow):
        self.store=Store(path)
        self.instrument=instrument
        self.sync=sync
        self.active=active
        self.clock=clock
        self.lock=threading.Lock()
        self.last_attempt={}
        with self.store.connect() as db:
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
                CREATE TRIGGER IF NOT EXISTS predictions_no_update BEFORE UPDATE ON predictions
                    BEGIN SELECT RAISE(ABORT,'immutable prediction'); END;
                CREATE TRIGGER IF NOT EXISTS predictions_no_delete BEFORE DELETE ON predictions
                    BEGIN SELECT RAISE(ABORT,'immutable prediction'); END;
                CREATE TRIGGER IF NOT EXISTS outcomes_no_update BEFORE UPDATE ON prediction_outcomes
                    BEGIN SELECT RAISE(ABORT,'immutable outcome'); END;
                CREATE TRIGGER IF NOT EXISTS outcomes_no_delete BEFORE DELETE ON prediction_outcomes
                    BEGIN SELECT RAISE(ABORT,'immutable outcome'); END;
            ''')

    def schedule(self,symbol,enabled=None):
        self.instrument(symbol)
        with self.store.connect() as db:
            if enabled is not None:
                db.execute('INSERT INTO prediction_schedule VALUES(?,?) ON CONFLICT(symbol) DO UPDATE SET enabled=excluded.enabled',
                           (symbol,enabled))
            row=db.execute('SELECT enabled FROM prediction_schedule WHERE symbol=?',(symbol,)).fetchone()
        return {'symbol':symbol,'enabled':bool(row and row['enabled']),'horizons':list(HORIZONS),
                'window':'交易所开盘前 45 至 15 分钟，进程保持运行；收盘后 30 分钟起核验。'}

    def list(self,symbol):
        self.instrument(symbol)
        with self.store.connect() as db:
            rows=db.execute('''SELECT p.*,o.verified_at,o.payload AS outcome FROM predictions p
                         LEFT JOIN prediction_outcomes o ON p.id=o.prediction WHERE p.symbol=?
                         ORDER BY p.issued_session DESC,p.horizon LIMIT 100''',(symbol,)).fetchall()
            log=db.execute('SELECT checked_at,payload FROM prediction_cycles WHERE symbol=? ORDER BY id DESC LIMIT 1',(symbol,)).fetchone()
        items=[{**{key:row[key] for key in ('id','symbol','issued_session','target','horizon','generated_at','cutoff','verified_at')},
                'forecast':json.loads(row['payload']),'outcome':json.loads(row['outcome']) if row['outcome'] else None} for row in rows]
        return {'items':items,'latest_check':dict(checked_at=log['checked_at'],**json.loads(log['payload'])) if log else None}

    def log(self,symbol,result):
        with self.store.connect() as db:
            db.execute('INSERT INTO prediction_cycles(symbol,checked_at,payload) VALUES(?,?,?)',
                       (symbol,stamp(self.clock()),json.dumps(result,ensure_ascii=False)))
        return result

    def snapshot(self,symbol):
        with self.store.connect() as db:
            return self.active(db,symbol,'primary'), self.active(db,symbol,'benchmark')

    def tick(self,symbol,manual=False):
        config=self.instrument(symbol)
        with self.lock:
            return self.run_locked(symbol,config,manual)

    def run_locked(self,symbol,config,manual):
        current=self.clock()
        cal=calendar(config)
        session=current.astimezone(ZoneInfo(config['tz'])).date().isoformat()
        cutoff=cal.session_open(session).to_pydatetime()-timedelta(minutes=15) if cal.is_session(session) else None
        in_window=cutoff and cutoff-timedelta(minutes=30)<=current<=cutoff
        with self.store.connect() as db:
            issued={row['horizon'] for row in db.execute('SELECT horizon FROM predictions WHERE symbol=? AND issued_session=?',(symbol,session))}
            pending=db.execute('''SELECT p.* FROM predictions p LEFT JOIN prediction_outcomes o ON p.id=o.prediction
                                  WHERE p.symbol=? AND p.target<=? AND o.prediction IS NULL''',(symbol,session)).fetchall()
        waiting=[row for row in pending if cal.session_close(row['target']).to_pydatetime()+timedelta(minutes=30)<=current]
        wants_forecast=bool(in_window and set(HORIZONS)-issued)
        if not wants_forecast and not waiting:
            result={'status':'outside_window' if not in_window else 'already_recorded','created':0,'verified':0}
            return self.log(symbol,result) if manual else result
        primary,benchmark=self.snapshot(symbol)
        anchor=cal.previous_session(session).date().isoformat() if wants_forecast else None
        last=json.loads(primary['bars'])[-1][0] if primary else None
        desired=max(([anchor] if anchor else [])+[row['target'] for row in waiting])
        sync_error=None
        if not last or last<desired:
            last_attempt=self.last_attempt.get(symbol)
            if last_attempt and current-last_attempt<timedelta(minutes=5) and not manual:
                return {'status':'waiting_for_data','created':0,'verified':0}
            self.last_attempt[symbol]=current
            try:
                self.sync(symbol,config)
                primary,benchmark=self.snapshot(symbol)
            except Exception as error:
                sync_error=type(error).__name__
        created=verified=0
        if primary:
            prices=json.loads(primary['bars'])
            if wants_forecast and prices[-1][0]==anchor and self.clock()<=cutoff:
                created=self.issue(symbol,session,cutoff,prices,primary,benchmark,issued)
            if waiting:
                verified=self.verify(waiting,prices,primary)
        result={'status':'completed' if created or verified else 'waiting_for_data_or_cutoff',
                'created':created,'verified':verified,'sync_error':sync_error}
        return self.log(symbol,result)

    def issue(self,symbol,session,cutoff,prices,primary,benchmark,issued):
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
                result=study(symbol,prices,matched,horizon)
            except ValueError:
                continue
            prediction=result['snapshot']
            if not prediction or self.clock()>cutoff:
                continue
            payload={**prediction,'version':VERSION,'market_hash':primary['hash'],
                     'benchmark_hash':benchmark['hash'] if benchmark else None,
                     'market_source':primary['source'],'market_basis':primary['basis']}
            identifier=hashlib.sha256(f'{symbol}|{session}|{horizon}'.encode()).hexdigest()
            generated=stamp(self.clock())
            if generated>upper:
                continue
            with self.store.connect() as db:
                created+=db.execute('INSERT OR IGNORE INTO predictions VALUES(?,?,?,?,?,?,?,?)',
                    (identifier,symbol,session,prediction['target'],horizon,generated,upper,json.dumps(payload,ensure_ascii=False))).rowcount
        return created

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
                same_split=math.isclose(actual[6]/actual[4],anchor[6]/anchor[4],rel_tol=.0001)
                payload=dict(target=sent['target'],actual_close=actual[4],actual_log_return=realized,
                    return_absolute_error=abs(realized-forecast['return_log']),
                    probability_brier=(forecast['probability']-int(realized>0))**2,
                    price_absolute_error=abs(actual[4]-forecast['price']) if same_split else None,
                    price_interval_covered=forecast['lo']<=actual[4]<=forecast['hi'] if same_split else None,
                    source=primary['source'],basis=primary['basis'],market_hash=primary['hash'])
                count+=db.execute('INSERT OR IGNORE INTO prediction_outcomes VALUES(?,?,?)',
                                  (sent['id'],stamp(self.clock()),json.dumps(payload,ensure_ascii=False))).rowcount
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

        return r
