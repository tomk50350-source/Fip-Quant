
import csv, io, json, math, re
from datetime import datetime, timezone, timedelta
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

CONFIG = {
 'BILI': dict(name='哔哩哔哩', market='NASDAQ', region='US', currency='USD', tz='America/New_York', cal='NASDAQ', ticker='BILI', benchmark='QQQ', news='https://ir.bilibili.com/financial-information/quarterly-results'),
 '600487.SH': dict(name='亨通光电', market='上交所', region='CN', currency='CNY', tz='Asia/Shanghai', cal='XSHG', ticker='600487.SS', benchmark='510300.SS', news='https://www.sse.com.cn/assortment/stock/list/info/announcement/index.shtml?productId=600487'),
}
def utcnow():
    return datetime.now(timezone.utc)
def fetch_json(url):
    req=Request(url, headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36','Accept':'application/json'})
    with urlopen(req, timeout=12) as f:
        return json.loads(f.read(8_000_000))
def endpoint(ticker):
    return 'https://query2.finance.yahoo.com/v8/finance/chart/'+quote(ticker,safe='')+'?range=5y&interval=1d'
def calendar(c):
    import exchange_calendars as xc
    return xc.get_calendar(c['cal'], start='2017-01-01')
def next_sessions(c, after, n):
    from datetime import date
    try:
        cal=calendar(c)
        return [x.date().isoformat() for x in cal.sessions_in_range(date.fromisoformat(after)+timedelta(days=1),cal.last_session)[:n]]
    except ValueError:
        return []
def parse_yahoo(data,ticker,c,now=None):
    now=now or utcnow()
    d=data['chart']['result'][0]
    if d['meta']['symbol']!=ticker or d['meta']['currency']!=c['currency']: raise ValueError('行情标的或币种不匹配')
    t=d['timestamp']; q=d['indicators']['quote'][0]; a=d['indicators']['adjclose'][0]['adjclose']
    cal=calendar(c)
    out=[]; invalid=0
    for i,s in enumerate(t):
        day=datetime.fromtimestamp(s,ZoneInfo(c['tz'])).date().isoformat()
        if not (str(cal.first_session.date())<=day<=str(cal.last_session.date())) or not cal.is_session(day):
            continue
        close=cal.session_close(day).to_pydatetime()
        # A provider response for the current session can still be intraday.
        if close+timedelta(minutes=30)>now: continue
        v=[q[k][i] for k in ('open','high','low','close','volume')]+[a[i]]
        if any(x is None for x in v) or v[4]<=0: continue
        try: out.append(checked(day,*v))
        except ValueError: invalid+=1
    if invalid>max(3,len(t)//100): raise ValueError("上游 OHLC 异常超过阈值")
    if len(out)<100: raise ValueError('上游返回的合格日线不足 100 条')
    return [v for k,v in sorted({row[0]:row for row in out}.items())]
def checked(day,o,h,l,c,v,a):
    dt=datetime.strptime(day,'%Y-%m-%d').date()
    if dt.isoformat()!=day: raise ValueError('日期必须为 YYYY-MM-DD')
    o,h,l,c,v,a=[float(x) for x in (o,h,l,c,v,a)]
    if not all(math.isfinite(x) for x in (o,h,l,c,v,a)) or min(o,h,l,c,a)<=0 or v<=0 or min(o,c)<l or max(o,c)>h:
        raise ValueError('OHLC、成交量或复权价不合格')
    return [day,o,h,l,c,v,a]
def parse_csv(content,c):
    r=csv.DictReader(io.StringIO(content.lstrip('\ufeff')))
    fields={'date','open','high','low','close','volume','adj_close'}
    if not r.fieldnames or not fields.issubset(r.fieldnames): raise ValueError('CSV 需要 date,open,high,low,close,volume,adj_close 七列')
    cal=calendar(c); out={}
    for line,row in enumerate(r,2):
        if line>15001: raise ValueError('CSV 最多 15000 行')
        try:
            b=checked(*[row[k] for k in ('date','open','high','low','close','volume','adj_close')])
            if b[0] in out: raise ValueError('重复日期')
            if not cal.is_session(b[0]): raise ValueError('不在已安装交易日历内')
            if cal.session_close(b[0]).to_pydatetime()+timedelta(minutes=30)>utcnow(): raise ValueError('未完成的交易日')
            out[b[0]]=b
        except Exception as e: raise ValueError(f'CSV 第 {line} 行：{e}') from e
    if not out: raise ValueError('CSV 没有日线')
    return [out[k] for k in sorted(out)]

