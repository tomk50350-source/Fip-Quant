"""Preregistered exchange-session cohorts and append-only shadow evaluations."""
import json
from datetime import timedelta

from .intelligence import digest, stamp
from .market import calendar, instrument_config, next_sessions, utcnow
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
        CREATE TABLE IF NOT EXISTS forward_cohort_bounds_v07(cohort TEXT PRIMARY KEY REFERENCES forward_cohorts(id),
            last_session TEXT NOT NULL,resolved_at TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS forward_bound_no_update_v07 BEFORE UPDATE ON forward_cohort_bounds_v07
            BEGIN SELECT RAISE(ABORT,'immutable cohort end'); END;
        CREATE TRIGGER IF NOT EXISTS forward_bound_no_delete_v07 BEFORE DELETE ON forward_cohort_bounds_v07
            BEGIN SELECT RAISE(ABORT,'immutable cohort end'); END;
    ''')


def public_cohort(row,db=None):
    if not row:
        return None
    item={**dict(row),'recipes':json.loads(row['recipes'])}
    # Legacy NOT NULL schema: empty string means the end date is not yet known, never a guessed date.
    if not item['last_session'] and db is not None:
        bound=db.execute('SELECT last_session FROM forward_cohort_bounds_v07 WHERE cohort=?',(item['id'],)).fetchone()
        if not bound:
            upcoming=next_sessions(instrument_config(item['symbol']),item['first_session'],COHORT_SESSIONS-1)
            if len(upcoming)==COHORT_SESSIONS-1:
                db.execute('INSERT OR IGNORE INTO forward_cohort_bounds_v07 VALUES(?,?,?)',(item['id'],upcoming[-1],stamp()))
                bound=db.execute('SELECT last_session FROM forward_cohort_bounds_v07 WHERE cohort=?',(item['id'],)).fetchone()
        if bound:
            item['last_session']=bound[0]
    item['last_session']=item['last_session'] or None
    item['calendar_pending']=item['last_session'] is None
    item['planned_sessions']=COHORT_SESSIONS
    return item


def active_cohort(db,symbol,version,session=None):
    rows=db.execute('''SELECT * FROM forward_cohorts WHERE symbol=? AND version=?
        AND (? IS NULL OR first_session<=?) ORDER BY first_session DESC''',(symbol,version,session,session)).fetchall()
    for row in rows:
        item=public_cohort(row,db)
        if session is None or item['last_session'] is None or session<=item['last_session']:
            return item
    return None


def enroll(db,symbol,config,version,session,anchor,captured):
    existing=active_cohort(db,symbol,version,session)
    if existing:
        return existing
    # Only register on an actual confirmed exchange session, never on an inferred future weekday.
    if not calendar(config).is_session(session):
        return None
    upcoming=next_sessions(config,session,COHORT_SESSIONS-1)
    last=upcoming[-1] if len(upcoming)==COHORT_SESSIONS-1 else ''
    plans={mode:recipe(mode) for mode in ('no-ai','verified-ai')}
    identifier=digest([symbol,version,session,last or 'pending_40_sessions',anchor,plans])[:20]
    db.execute('INSERT INTO forward_cohorts VALUES(?,?,?,?,?,?,?,?)',
        (identifier,symbol,version,stamp(captured),session,last,anchor,json.dumps(plans,sort_keys=True)))
    return active_cohort(db,symbol,version,session)


def evidence(db,cohort,config,horizon,mode,when=None):
    # Count calendar sessions, not successful predictions. Missed sessions never extend the cohort.
    cal=calendar(config)
    reference=when or utcnow()
    known_end=cal.last_session.date().isoformat()
    final=cohort['last_session']
    confirmed_end=min(final,known_end) if final else known_end
    span=cal.sessions_in_range(cohort['first_session'],cal.last_session)[:COHORT_SESSIONS+horizon-1]
    cohort_days=span[:COHORT_SESSIONS]
    confirmed=[day for day in cohort_days if day.date().isoformat()<=confirmed_end]
    calendar_mismatch=bool(final and known_end>=final and (len(confirmed)!=COHORT_SESSIONS or confirmed[-1].date().isoformat()!=final))
    due=next_sessions(config,final,horizon-1) if final and horizon>1 else [final] if final else []
    mature=bool(final and known_end>=final and not calendar_mismatch and len(due)==max(1,horizon-1) and reference>=
                cal.session_close(due[-1]).to_pydatetime()+timedelta(minutes=30))
    elapsed=sum(reference>=cal.session_open(day).to_pydatetime()-timedelta(minutes=15) for day in confirmed)
    due_count=sum(i+horizon-1<len(span) and reference>=cal.session_close(span[i+horizon-1]).to_pydatetime()+timedelta(minutes=30)
                  for i in range(len(confirmed)))
    target_recipe=cohort['recipes'][mode]['fingerprint']
    records=db.execute('''SELECT v.payload AS candidate,b.payload AS baseline FROM shadow_outcomes v
        JOIN shadow_outcomes b ON b.prediction=v.prediction AND b.mode='m00' AND b.cohort=v.cohort
        JOIN predictions p ON p.id=v.prediction
        WHERE v.cohort=? AND p.horizon=? AND v.mode=? AND v.recipe=?
        AND p.issued_session BETWEEN ? AND ? AND p.generated_at<=p.cutoff AND v.verified_at<=? AND b.verified_at<=?
        AND p.generated_at>=? AND json_extract(p.payload,'$.version')=?
        AND json_extract(p.payload,?)=?
        ORDER BY p.issued_session''',(cohort['id'],horizon,mode,target_recipe,cohort['first_session'],confirmed_end,
                                      stamp(reference),stamp(reference),cohort['registered_at'],cohort['version'],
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
            'calendar_pending':final is None,'calendar_mismatch':calendar_mismatch,'planned_sessions':COHORT_SESSIONS,
            'elapsed_sessions':elapsed,'due_sessions':due_count,'unpaired_due_sessions':max(0,due_count-len(values)),
            'qualified':bool(mature and len(values)>=MIN_REVIEW and
                             candidate['return_absolute_error']<baseline['return_absolute_error']*GATE_RATIO)}
