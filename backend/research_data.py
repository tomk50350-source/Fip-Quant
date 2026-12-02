"""Prepare a reproducible, observable-as-of feature matrix for research runs."""
import hashlib
import json
from datetime import timedelta

import numpy as np

from .event_quality import collapse_events
from .intelligence import stamp
from .market import calendar, instrument_config

POOLS = {
    'US': ('BABA','BIDU','JD','NTES','PDD','TME','WB','IQ'),
    'CN': ('600522.SH','600498.SH','601869.SH','002281.SZ','300308.SZ','300394.SZ','600487.SH'),
}
FEATURES = ('net_margin','gross_margin','cash_flow_to_revenue','observed_event_count_7d',
            'official_policy_count_14d','reviewed_ai_sentiment_7d')


def fiscal_end(period):
    calendar_end={'Q1':'03-31','Q2':'06-30','H1':'06-30','Q3':'09-30','Q4':'12-31','FY':'12-31'}
    return period[:4]+'-'+calendar_end[period[4:]] if period[4:] in calendar_end else period[:10]


def point_in_time_features(symbol,bars,filings,events,reviewed,include_ai):
    matrix=np.full((len(bars),len(FEATURES)),np.nan)
    cal=calendar(instrument_config(symbol))
    ordered_filings=sorted(filings,key=lambda item:(fiscal_end(item['period']),item['observed_at']))
    previous_ids=None; visible=[]
    for i,bar in enumerate(bars):
        close=cal.session_close(bar[0]).to_pydatetime()
        cutoff=stamp(close)
        week=stamp(close-timedelta(days=7))
        fortnight=stamp(close-timedelta(days=14))
        candidates=[item for item in ordered_filings if item['observed_at']<=cutoff and
                    (not item['published_at'] or item['published_at']<=cutoff)]
        if candidates:
            metrics=candidates[-1]['metrics']
            for basis in ('quarter','year_to_date','annual'):
                values={m['metric']:m['value'] for m in metrics if m['basis']==basis and m['unit']=='CNY'}
                rev=values.get('revenue',0)
                if rev>0:
                    net=values.get('net_income_parent',values.get('net_income',np.nan))
                    margin=next((m['value'] for m in metrics if m['metric']=='gross_margin' and m['basis']==basis),np.nan)
                    if 'gross_profit' in values and not np.isfinite(margin):
                        margin=values['gross_profit']/rev
                    matrix[i,:3]=[net/rev,margin,values.get('operating_cash_flow',np.nan)/rev]
                    break
        observed=[e for e in events if e['captured_at']<=cutoff and (not e['published_at'] or e['published_at']<=cutoff)]
        observed_ids=tuple(e['id'] for e in observed)
        if observed_ids!=previous_ids:
            visible=collapse_events(observed)
            previous_ids=observed_ids
        if any(e['category']=='news' for e in visible):
            matrix[i,3]=sum(e['category']=='news' and week<e['available_at'] for e in visible)
        if any(e['category']=='policy' for e in visible):
            matrix[i,4]=sum(e['category']=='policy' and fortnight<e['available_at'] for e in visible)
        if include_ai:
            seen={}
            aliases={event_id:e['id'] for e in visible for event_id in e['event_ids']}
            for audit in reviewed:
                key=aliases.get(audit['event_id'])
                if key and week<audit['available_at']<=cutoff:
                    seen[key]=audit['score']
            if seen:
                matrix[i,5]=np.mean(list(seen.values()))
    return matrix


def load_research(connection,symbol,bars,mode):
    now=stamp()
    peer_rows=[]; inputs={}
    for stock in POOLS[instrument_config(symbol)['region']]:
        row=connection.execute('''SELECT d.* FROM dataset d JOIN active a USING(symbol,role,hash)
                                  WHERE symbol=? AND role='peer' ''',(stock,)).fetchone()
        if row and stock!=symbol:
            peer_rows.append((stock,json.loads(row['bars'])))
            inputs[stock]=row['hash']
    filings=[]
    for row in connection.execute('SELECT * FROM filing_observations WHERE symbol=? AND observed_at<=? ORDER BY observed_at',(symbol,now)):
        values=json.loads(row['payload'])
        filings.append({'id':row['id'],'period':values['period'],'observed_at':row['observed_at'],
                        'published_at':row['published_at'],'metrics':values['metrics']})
    # Select only observations available by any historical anchor. Raw revisions are grouped
    # before feature extraction so syndicated articles do not inflate event counts.
    events_raw=connection.execute('''SELECT * FROM intel_events WHERE symbol=? AND captured_at<=?
                                     ORDER BY captured_at LIMIT 1200''',(symbol,now)).fetchall()
    events=[dict(id=row['id'],captured_at=row['captured_at'],**json.loads(row['payload'])) for row in events_raw]
    reviewed=[]
    if mode=='verified-ai':
        rows=connection.execute('''SELECT a.id,a.event_id,a.created_at AS audited,i.created_at AS inferred,
            a.payload AS audit,i.payload AS analysis FROM agent_results a JOIN agent_results i ON a.based_on=i.id
            WHERE a.symbol=? AND i.symbol=a.symbol AND a.event_id=i.event_id AND a.agent='audit'
            AND i.agent='intelligence' AND a.created_at<=? AND i.created_at<=? ORDER BY a.created_at,a.id''',(symbol,now,now)).fetchall()
        for record in rows:
            if json.loads(record['audit'])['verdict']!='supported':
                continue
            analysis=json.loads(record['analysis'])
            if analysis['relevance']<.7 or analysis['direction']=='uncertain':
                continue
            score={'positive':1,'negative':-1,'neutral':0}[analysis['direction']]*analysis['magnitude']
            reviewed.append(dict(id=record['id'],event_id=record['event_id'],available_at=max(record['audited'],record['inferred']),score=score))
    matrix=point_in_time_features(symbol,bars,filings,events,reviewed,mode=='verified-ai')
    material={'mode':mode,'peers':inputs,'filings':[x['id'] for x in filings],
              'events':[row['id'] for row in events_raw],'reviews':[x['id'] for x in reviewed]}
    fingerprint=hashlib.sha256(json.dumps(material,sort_keys=True).encode()).hexdigest()
    return {'matrix':matrix,'peer_rows':peer_rows,'manifest':material,'fingerprint':fingerprint,
            'coverage':{key:int(np.isfinite(matrix[:,i]).sum()) for i,key in enumerate(FEATURES)}}
