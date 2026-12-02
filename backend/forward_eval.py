"""Preregistered exchange-session cohorts and append-only shadow evaluations."""
import json
from datetime import timedelta

from .intelligence import digest, stamp
from .market import calendar, next_sessions, utcnow
from .model_validation import GATE_RATIO, MIN_REVIEW

ALIGNMENT='premarket_open_minus_25m_v1'
COHORT_SESSIONS=40
SHADOW_MODEL='M05-LGB'


def timing(cal,session):
    opened=cal.session_open(session).to_pydatetime()
    return opened-timedelta(minutes=45),opened-timedelta(minutes=25),opened-timedelta(minutes=15)


def recipe(mode,model=SHADOW_MODEL,market_state=False):
    policy=dict(mode=mode,model=model,market_state=market_state,alignment=ALIGNMENT,
                weights={'M00':.35,model:.65})
    return {**policy,'fingerprint':digest(policy)}


def initialize_forward(db):
    db.executescript('''
        CREATE TABLE IF NOT EXISTS forward_cohorts(id TEXT PRIMARY KEY,symbol TEXT NOT NULL,version TEXT NOT NULL,
            registered_at TEXT NOT NULL,first_session TEXT NOT NULL,last_session TEXT NOT NULL,
            train_through TEXT NOT NULL,recipes TEXT NOT NULL,UNIQUE(symbol,version,first_session));
        CREATE TABLE IF NOT EXISTS shadow_outcomes(prediction TEXT NOT NULL REFERENCES predictions(id),
            mode TEXT NOT NULL,cohort TEXT NOT NULL REFERENCES forward_cohorts(id),recipe TEXT,
            verified_at TEXT NOT NULL, payload TEXT NOT NULL,PRIMARY KEY(prediction,mode));
        CREATE TRIGGER IF NOT EXISTS forward_no_update BEFORE UPDATE ON forward_cohorts
            BEGIN SELECT RAISE(ABORT,'immutable validation cohort'); END;
        CREATE TRIGGER IF NOT EXISTS forward_no_delete BEFORE DELETE ON forward_cohorts
            BEGIN SELECT RAISE(ABORT,'immutable validation cohort'); END;
        CREATE TRIGGER IF NOT EXISTS shadow_no_update BEFORE UPDATE ON shadow_outcomes
            BEGIN SELECT RAISE(ABORT,'immutable shadow outcome'); END;
        CREATE TRIGGER IF NOT EXISTS shadow_no_delete BEFORE DELETE ON shadow_outcomes
            BEGIN SELECT RAISE(ABORT,'immutable shadow outcome'); END;
    ''')


def public_cohort(row):
    if not row:
        return None
    return {**dict(row),'recipes':json.loads(row['recipes'])}


def active_cohort(db,symbol,version,session=None):
    return public_cohort(db.execute('''SELECT * FROM forward_cohorts WHERE symbol=? AND version=?
        AND (? IS NULL OR ? BETWEEN first_session AND last_session) ORDER BY first_session DESC LIMIT 1''',
        (symbol,version,session,session)).fetchone())


def enroll(db,symbol,config,version,session,anchor,captured):
    existing=active_cohort(db,symbol,version,session)
    if existing:
        return existing
    upcoming=next_sessions(config,session,COHORT_SESSIONS-1)
    if len(upcoming)!=COHORT_SESSIONS-1:
        return None
    plans={mode:recipe(mode) for mode in ('no-ai','verified-ai')}
    identifier=digest([symbol,version,session,upcoming[-1],anchor,plans])[:20]
    db.execute('INSERT INTO forward_cohorts VALUES(?,?,?,?,?,?,?,?)',
        (identifier,symbol,version,stamp(captured),session,upcoming[-1],anchor,json.dumps(plans,sort_keys=True)))
    return active_cohort(db,symbol,version,session)


def evidence(db,cohort,config,horizon,mode,when=None):
    # The latest possible target must have reached the exchange's settlement window.
    cal=calendar(config)
    due=next_sessions(config,cohort['last_session'],horizon-1) if horizon>1 else [cohort['last_session']]
    mature=bool(len(due)==max(1,horizon-1) and (when or utcnow())>=
                cal.session_close(due[-1]).to_pydatetime()+timedelta(minutes=30))
    target_recipe=cohort['recipes'][mode]['fingerprint']
    records=db.execute('''SELECT v.payload AS candidate,b.payload AS baseline FROM shadow_outcomes v
        JOIN shadow_outcomes b ON b.prediction=v.prediction AND b.mode='m00' AND b.cohort=v.cohort
        JOIN predictions p ON p.id=v.prediction
        WHERE v.cohort=? AND p.horizon=? AND v.mode=? AND v.recipe=?
        AND p.issued_session BETWEEN ? AND ? AND p.generated_at<=p.cutoff AND v.verified_at<=?
        AND p.generated_at>=? AND json_extract(p.payload,'$.version')=?
        AND json_extract(p.payload,?)=?
        ORDER BY p.issued_session''',(cohort['id'],horizon,mode,target_recipe,cohort['first_session'],cohort['last_session'],
                                      stamp(when),cohort['registered_at'],cohort['version'],
                                      '$.shadows."'+mode+'".forecast.training_end',cohort['train_through'])).fetchall()
    values=[(json.loads(row['candidate']),json.loads(row['baseline'])) for row in records]
    aggregate=[]
    for side in (0,1):
        n=len(values)
        if not n:
            aggregate.append(None)
            continue
        metrics={key:sum(pair[side][key] for pair in values)/n for key in
                 ('return_absolute_error','probability_brier','return_interval_covered','return_interval_width')}
        aggregate.append(metrics)
    candidate,baseline=aggregate
    return {'mature':mature,'paired':len(values),'candidate':candidate,'m00':baseline,'recipe':target_recipe,
            'qualified':bool(mature and len(values)>=MIN_REVIEW and
                             candidate['return_absolute_error']<baseline['return_absolute_error']*GATE_RATIO)}
