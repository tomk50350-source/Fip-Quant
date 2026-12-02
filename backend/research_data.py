"""Prepare a reproducible, observable-as-of feature matrix for research runs."""
import hashlib
import json
from bisect import bisect_right
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from .event_quality import collapse_events
from .forward_eval import ALIGNMENT
from .intelligence import parse_stamp, stamp
from .market import calendar, instrument_config

POOLS = {
    'US': ('BABA','BIDU','JD','NTES','PDD','TME','WB','IQ'),
    'CN': ('600522.SH','600498.SH','601869.SH','002281.SZ','300308.SZ','300394.SZ','600487.SH'),
}
FEATURES = ('net_margin','gross_margin','cash_flow_to_revenue','observed_event_count_7d',
            'official_policy_count_14d','overnight_event_count','reviewed_ai_sentiment_7d')
OFFICIAL_POLICY={'gov-cn','nppa-cn','fed'}
ARCHIVED_FILINGS={'sec-edgar','sec-edgar-exhibit','cninfo-pdf','bilibili-ir'}


def fiscal_end(period):
    calendar_end={'Q1':'03-31','Q2':'06-30','H1':'06-30','Q3':'09-30','Q4':'12-31','FY':'12-31'}
    return period[:4]+'-'+calendar_end[period[4:]] if period[4:] in calendar_end else period[:10]


def date_only_close(value,zone):
    """The published date does not establish availability during that date."""
    return stamp(datetime.combine(date.fromisoformat(value)+timedelta(days=1),time.min,ZoneInfo(zone)))


def content_time(event,zone):
    if event['published_at']:
        return event['published_at']
    if event.get('reported_date'):
        source_zone={'fed':'America/New_York','gov-cn':'Asia/Shanghai','nppa-cn':'Asia/Shanghai'}.get(event['source'],zone)
        midnight=date_only_close(event['reported_date'],source_zone)
        return stamp(datetime.fromisoformat(midnight)-timedelta(microseconds=1))
    return event['available_at']


def point_in_time_features(symbol,bars,filings,events,reviewed,include_ai,last_cutoff=None):
    matrix=np.full((len(bars),len(FEATURES)),np.nan)
    config=instrument_config(symbol)
    cal=calendar(config)
    ordered_filings=sorted(filings,key=lambda item:(fiscal_end(item['period']),item['observed_at']))
    availability={event['id']:max(event['captured_at'],event['published_at'] or event['captured_at']) for event in events}
    groups=collapse_events(sorted(events,key=lambda event:(availability[event['id']],event['id'])))
    times=[event['available_at'] for event in groups]
    content_times={event['id']:content_time(event,config['tz']) for event in groups}
    first_news=next((event['available_at'] for event in groups if event['category']=='news'),None)
    policies=sorted((when,content_times[event['id']]) for event in groups if event['category']=='policy' and
                        (when:=min((link['available_at'] for link in event['source_links']
                                   if link['source'] in OFFICIAL_POLICY),default=None)))
    policy_times=[when for when,_ in policies]
    aliases={event_id:event['id'] for event in groups for event_id in event['event_ids']}
    reviewed=sorted(reviewed,key=lambda audit:audit['available_at'])
    review_times=[audit['available_at'] for audit in reviewed]
    for i,bar in enumerate(bars):
        close=cal.session_close(bar[0]).to_pydatetime()
        decision=last_cutoff if last_cutoff is not None and i==len(bars)-1 else close
        cutoff=stamp(decision)
        week=stamp(decision-timedelta(days=7))
        fortnight=stamp(decision-timedelta(days=14))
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
        right=bisect_right(times,cutoff)
        if first_news and first_news<=cutoff:
            matrix[i,3]=sum(event['category']=='news' and content_times[event['id']]>week
                            for event in groups[bisect_right(times,week):right])
        if policy_times and policy_times[0]<=cutoff:
            matrix[i,4]=sum(content>fortnight for _,content in
                            policies[bisect_right(policy_times,fortnight):bisect_right(policy_times,cutoff)])
        if include_ai:
            seen={}
            visible_ids={event['id'] for event in groups[bisect_right(times,fortnight):right]}
            for audit in reviewed[bisect_right(review_times,week):bisect_right(review_times,cutoff)]:
                event_id=audit['event_id']
                key=aliases.get(event_id)
                if key in visible_ids and availability[event_id]<=cutoff:
                    seen[key]=audit['score']
            if seen:
                matrix[i,-1]=np.mean(list(seen.values()))
        if decision>close:
            prior=stamp(close)
            matrix[i,5]=sum(content_times[event['id']]>prior for event in groups[bisect_right(times,prior):right])
    return matrix


def load_research(connection,symbol,bars,mode,*,as_of=None,peer_fingerprints=None,aligned=False,latest_observed=True):
    now=stamp(as_of)
    peer_rows=[]; inputs={}
    for stock in POOLS[instrument_config(symbol)['region']]:
        if peer_fingerprints is None:
            if aligned and as_of:
                row=connection.execute("SELECT * FROM dataset WHERE symbol=? AND role='peer' AND julianday(captured)<=julianday(?) ORDER BY captured DESC,hash LIMIT 1",(stock,now)).fetchone()
            else:
                row=connection.execute('''SELECT d.* FROM dataset d JOIN active a USING(symbol,role,hash)
                                      WHERE symbol=? AND role='peer' ''',(stock,)).fetchone()
        else:
            row=connection.execute("SELECT * FROM dataset WHERE symbol=? AND role='peer' AND hash=?",
                                   (stock,peer_fingerprints.get(stock))).fetchone()
        if row and stock!=symbol and (not as_of or (parse_stamp(row['captured']) or '~')<=now):
            peer_rows.append((stock,json.loads(row['bars'])))
            inputs[stock]=row['hash']
    filings=[]; seen_filings=set()
    for row in connection.execute('''SELECT * FROM filing_observations WHERE symbol=? AND observed_at<=?
                    AND (published_at IS NULL OR published_at<=?) ORDER BY observed_at,id''',(symbol,now,now)):
        values=json.loads(row['payload'])
        observed=row['observed_at']
        if mode=='reconstructed':
            identity=(row['provider'],row['url'],values['period'])
            if row['provider'] not in ARCHIVED_FILINGS or not values.get('reported_date') or identity in seen_filings:
                continue
            observed=row['published_at'] or date_only_close(values['reported_date'],instrument_config(symbol)['tz'])
            seen_filings.add(identity)
        filings.append({'id':row['id'],'period':values['period'],'observed_at':observed,
                        'published_at':row['published_at'],'metrics':values['metrics']})
    # Select only observations available by any historical anchor. Raw revisions are grouped
    # before feature extraction so syndicated articles do not inflate event counts.
    events_raw=connection.execute('''SELECT * FROM intel_events WHERE symbol=? AND captured_at<=?
                                     AND (published_at IS NULL OR published_at<=?) ORDER BY captured_at,id''',(symbol,now,now))
    events=[dict(id=row['id'],captured_at=row['captured_at'],**json.loads(row['payload'])) for row in events_raw]
    if mode=='reconstructed':
        # Archived policy publications can be dated; current RSS/search metadata alone cannot reconstruct news.
        dated=[]
        for event in events:
            if event['category']!='policy' or event['source'] not in OFFICIAL_POLICY:
                continue
            zone='America/New_York' if event['source']=='fed' else 'Asia/Shanghai'
            observed=event['published_at'] or (date_only_close(event['reported_date'],zone) if event.get('reported_date') else None)
            if observed and observed<=now:
                dated.append({**event,'captured_at':observed})
        events=dated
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
    if aligned:
        matrix=np.full((len(bars),len(FEATURES)),np.nan)
        if as_of and latest_observed:
            matrix[-1]=point_in_time_features(symbol,bars[-1:],filings,events,reviewed,mode=='verified-ai',as_of)[0]
    else:
        matrix=point_in_time_features(symbol,bars,filings,events,reviewed,mode=='verified-ai',as_of)
    material={'mode':mode,'basis':'official_reconstruction' if mode=='reconstructed' else 'strict_observed',
              'peers':inputs,'filings':[x['id'] for x in filings],
              'events':[row['id'] for row in events],'reviews':[x['id'] for x in reviewed]}
    if as_of:
        material['freeze_at']=now
    if aligned:
        rows={bar[0]:index for index,bar in enumerate(bars)}
        manifest=[]
        candidates=connection.execute("""SELECT issued_session,frozen_at,payload FROM prediction_freezes
            WHERE symbol=? AND frozen_at<=? AND json_extract(payload,'$.alignment')=? ORDER BY issued_session""",(symbol,now,ALIGNMENT))
        for previous in candidates:
            freeze=json.loads(previous['payload'])
            index=rows.get(freeze['anchor'])
            if index is None or (as_of and index==len(bars)-1):
                continue
            row=freeze['inputs'][mode]['latest']
            matrix[index]=[row[key] if row[key] is not None else np.nan for key in FEATURES]
            manifest.append([previous['issued_session'],previous['frozen_at'],freeze['inputs'][mode]['fingerprint']])
        material.update(alignment=ALIGNMENT,prior_freezes=manifest,latest_observed=latest_observed)
    fingerprint=hashlib.sha256(json.dumps(material,sort_keys=True).encode()).hexdigest()
    return {'matrix':matrix,'peer_rows':peer_rows,'manifest':material,'fingerprint':fingerprint,
            'coverage':{key:int(np.isfinite(matrix[:,i]).sum()) for i,key in enumerate(FEATURES)}}
