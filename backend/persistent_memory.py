"""Read-only, source-backed research memory. Never stores credentials or raw prompts."""
import json
import re
from datetime import datetime, timezone

SCHEMA = '''
CREATE TABLE IF NOT EXISTS research_memory_v07 (
    id TEXT PRIMARY KEY, symbol TEXT NOT NULL, kind TEXT NOT NULL,
    available_at TEXT NOT NULL, version TEXT, source_id TEXT NOT NULL, summary TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS research_memory_v07_scope ON research_memory_v07(symbol,kind,available_at);
CREATE VIRTUAL TABLE IF NOT EXISTS research_memory_v07_fts USING fts5(id UNINDEXED,symbol UNINDEXED,summary,tokenize='unicode61');
CREATE TABLE IF NOT EXISTS research_memory_refs_v07 (
    agent_result TEXT PRIMARY KEY, cutoff TEXT NOT NULL, memory_ids TEXT NOT NULL, context_digest TEXT NOT NULL
);
'''


def initialize(db):
    # All tables are additive. No existing tables or immutable archives are modified.
    for sql in SCHEMA.split(';'):
        if sql.strip():
            db.execute(sql)


def fields(db, table):
    return {row[1] for row in db.execute('PRAGMA table_info('+table+')')}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def utc(value):
    try:
        t = datetime.fromisoformat(value.replace('Z','+00:00'))
        return t.astimezone(timezone.utc).isoformat(timespec='microseconds') if t.tzinfo else None
    except (AttributeError, TypeError, ValueError):
        return None


def _insert(db, symbol, kind, source, available, version, data):
    available = utc(available)
    if available is None:
        return
    identifier = kind+':'+str(source)
    summary = encode(data)
    if db.execute('INSERT OR IGNORE INTO research_memory_v07 VALUES(?,?,?,?,?,?,?)',
                  (identifier,symbol,kind,available,version,source,summary)).rowcount:
        db.execute('INSERT INTO research_memory_v07_fts VALUES(?,?,?)',(identifier,symbol,summary))


def refresh(db, symbol, cutoff):
    """Index compact projections of immutable source rows, never arbitrary AI prose."""
    cutoff = utc(cutoff)
    if not cutoff:
        raise ValueError('cutoff must include a timezone')
    initialize(db)
    if {'id','symbol','created','result'}.issubset(fields(db,'runs')):
        for row in db.execute('''SELECT id,created,result FROM runs WHERE symbol=? AND julianday(created)<=julianday(?)
            AND NOT EXISTS(SELECT 1 FROM research_memory_v07 m WHERE m.id='model:'||runs.id)''',(symbol,cutoff)):
            item=json.loads(row[2])
            metrics={k:{f:v.get(f) for f in ('n','mae','brier','interval_coverage','interval_width')}
                     for k,v in item.get('metrics',{}).items() if isinstance(v,dict) and k in ('M00','M04-F','fixed_candidate')}
            _insert(db,symbol,'model',row[0],row[1],item.get('version'),{
                'horizon':item.get('horizon'),'mode':item.get('mode','core'),'metrics':metrics,
                'data_hash':item.get('data_hash'),'training_end':item.get('training_end'),
                'research_hash':item.get('research_hash'),'kind':'historical_research_not_forecast'})
    if {'id','symbol','generated_at','target','horizon','payload'}.issubset(fields(db,'predictions')):
        for row in db.execute('''SELECT id,generated_at,target,horizon,payload FROM predictions WHERE symbol=?
            AND julianday(generated_at)<=julianday(?) AND NOT EXISTS(SELECT 1 FROM research_memory_v07 m WHERE m.id='prediction:'||predictions.id)''',(symbol,cutoff)):
            p=json.loads(row[4]); data={k:p.get(k) for k in ('price','anchor','lo','hi','probability','price_model','market_hash','freeze_fingerprint')}
            data.update(target=row[2],horizon=row[3],kind='issued_prediction')
            _insert(db,symbol,'prediction',row[0],row[1],p.get('version'),data)
        if {'prediction','verified_at','payload'}.issubset(fields(db,'prediction_outcomes')):
            for row in db.execute('''SELECT p.id,o.verified_at,p.payload,o.payload,p.horizon FROM prediction_outcomes o
                JOIN predictions p ON p.id=o.prediction WHERE p.symbol=? AND julianday(o.verified_at)<=julianday(?)
                AND julianday(p.generated_at)<=julianday(?) AND NOT EXISTS(SELECT 1 FROM research_memory_v07 m WHERE m.id='error:'||p.id)''',(symbol,cutoff,cutoff)):
                p,o=json.loads(row[2]),json.loads(row[3]); d=o.get('diagnostics',{})
                data={k:o.get(k) for k in ('actual_close','return_absolute_error','price_absolute_error','probability_brier','market_hash','target')}
                data.update(horizon=row[4],direction_wrong=d.get('direction_wrong'),interval_missed=d.get('price_interval_missed'),
                            excess_error=d.get('excess_return_absolute_error'),cause_status='undetermined',kind='verified_error')
                _insert(db,symbol,'error',row[0],row[1],p.get('version'),data)


def search(db, symbol, cutoff, *, query='', kinds=('model','error','prediction'), limit=20, version=None):
    cutoff=utc(cutoff)
    if not cutoff or not 1<=limit<=100 or not kinds or not set(kinds)<= {'model','error','prediction'}:
        raise ValueError('invalid memory scope')
    terms=re.findall(r'\w+',query,flags=re.UNICODE)[:12]
    match=' OR '.join('"'+word+'"' for word in terms)
    params=[symbol,cutoff,*kinds]
    filters='m.symbol=? AND m.available_at<=? AND m.kind IN ('+','.join('?' for _ in kinds)+')'
    if version is not None:
        filters+=' AND m.version=?'; params.append(version)
    sql='SELECT m.* FROM research_memory_v07 m WHERE '+filters
    if match:
        sql+=' AND m.id IN (SELECT id FROM research_memory_v07_fts WHERE research_memory_v07_fts MATCH ?)'; params.append(match)
    sql+=' ORDER BY m.available_at DESC,m.id LIMIT ?'; params.append(limit)
    return [dict(id=r[0],symbol=r[1],kind=r[2],available_at=r[3],version=r[4],source_id=r[5],summary=json.loads(r[6])) for r in db.execute(sql,params)]


def context(db,symbol,cutoff,*,max_bytes=7000):
    refresh(db,symbol,cutoff)
    # Reserve independent quotas per record kind, including an older high-error sample.
    records=[]; seen=set(); used=2
    for kind in ('error','model','prediction'):
        rows=search(db,symbol,cutoff,kinds=(kind,),limit=100)
        selected=rows[:4]
        if len(rows)>4:
            selected.append(rows[-1])
        if kind=='error' and rows:
            selected.append(max(rows,key=lambda r:r['summary'].get('return_absolute_error') or 0))
        for row in selected:
            if row['id'] in seen: continue
            size=len(encode(row).encode('utf-8'))+1
            if used+size>max_bytes: continue
            seen.add(row['id']); records.append(row); used+=size
    return records
