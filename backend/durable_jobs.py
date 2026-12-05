"""Durable replay metadata for the existing local, non-LLM jobs queue."""
import json
from datetime import datetime, timezone

SAFE_KINDS = {'sync','pool','backtest'}
MAX_ATTEMPTS = 3


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS job_replay_v07(
        job TEXT PRIMARY KEY REFERENCES jobs(id), version TEXT NOT NULL,
        material TEXT, attempts INTEGER NOT NULL DEFAULT 0)''')
    db.execute('''CREATE TABLE IF NOT EXISTS job_events_v07(
        id INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), at TEXT NOT NULL,
        state TEXT NOT NULL, detail TEXT NOT NULL)''')


def now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def record(db, job, state, detail=''):
    db.execute('INSERT INTO job_events_v07(job,at,state,detail) VALUES(?,?,?,?)',(job,now(),state,detail))


def register(db,job,version,material=None):
    db.execute('INSERT INTO job_replay_v07(job,version,material) VALUES(?,?,?)',
               (job,version,json.dumps(material,ensure_ascii=False,allow_nan=False) if material is not None else None))
    record(db,job,'queued','immutable replay inputs registered')


def claim(db,job,version):
    row=db.execute('''SELECT j.kind,j.args,r.material,r.attempts,r.version FROM jobs j
        JOIN job_replay_v07 r ON r.job=j.id WHERE j.id=? AND j.status='queued' ''',(job,)).fetchone()
    if not row or row[0] not in SAFE_KINDS or row[3]>=MAX_ATTEMPTS or row[4]!=version:
        return None
    if not db.execute("UPDATE jobs SET status='running',finished=NULL,error=NULL WHERE id=? AND status='queued'",(job,)).rowcount:
        return None
    db.execute('UPDATE job_replay_v07 SET attempts=attempts+1 WHERE job=?',(job,))
    record(db,job,'running')
    return row[0],json.loads(row[1]),json.loads(row[2]) if row[2] else None


def recover(db,version):
    """Called once at single-worker service startup; no paid or unknown operation is replayed."""
    rows=db.execute('''SELECT j.id,j.kind,r.version,r.attempts FROM jobs j LEFT JOIN job_replay_v07 r
        ON r.job=j.id WHERE j.status IN ('queued','running') ORDER BY j.created,j.id''').fetchall()
    ready=[]
    for job,kind,saved_version,attempts in rows:
        if kind in SAFE_KINDS and saved_version==version and attempts<MAX_ATTEMPTS:
            db.execute("UPDATE jobs SET status='queued',finished=NULL,error=NULL WHERE id=?",(job,))
            record(db,job,'queued','service restart: safe local replay')
            ready.append(job)
        else:
            db.execute("UPDATE jobs SET status='failed',finished=?,error=? WHERE id=?",
                       (now(),'恢复受阻：旧任务缺少可验证快照、版本变化或重试次数已达上限；保留记录。',job))
            record(db,job,'failed','unsafe or exhausted replay blocked')
    return ready


def finish(db,job,summary=None,error=None):
    status='failed' if error is not None else 'done'
    written=db.execute("UPDATE jobs SET status=?,finished=?,summary=?,error=? WHERE id=? AND status='running'",
                       (status,now(),json.dumps(summary,ensure_ascii=False,allow_nan=False) if summary is not None else None,error,job)).rowcount
    if written: record(db,job,status)
    return bool(written)
