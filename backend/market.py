
import csv, io, json, math, re
from datetime import date, datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from .network import outbound_client

CONFIG = {
 'BILI': dict(name='哔哩哔哩', market='NASDAQ', region='US', currency='USD', tz='America/New_York', cal='NASDAQ', ticker='BILI', benchmark='QQQ', news='https://ir.bilibili.com/financial-information/quarterly-results'),
 '600487.SH': dict(name='亨通光电', market='上交所', region='CN', currency='CNY', tz='Asia/Shanghai', cal='XSHG', ticker='600487.SS', benchmark='510300.SS', news='https://www.sse.com.cn/assortment/stock/list/info/announcement/index.shtml?productId=600487'),
}
CHINA_MARKETS = {'SH': ('上交所','SS'), 'SZ': ('深交所','SZ'), 'BJ': ('北交所','BJ')}

def normalize_symbol(market,code):
    code=code.strip().upper()
    if market=='US':
        if not re.fullmatch(r'[A-Z][A-Z0-9]{0,9}(?:[.\-][A-Z0-9]{1,4})?',code):
            raise ValueError('请输入有效的美股代码，例如 MSFT 或 BRK.B。')
        return code.replace('.','-')
    number, _, suffix=code.partition('.')
    valid_suffixes=('',market,CHINA_MARKETS[market][1])
    if not re.fullmatch(r'[0-9]{6}',number) or suffix not in valid_suffixes or code.endswith('.'):
        raise ValueError('请输入 6 位 A 股代码，后缀需与所选交易所一致。')
    return f'{number}.{market}'

def instrument_config(symbol,name=None):
    if symbol in CONFIG:
        return CONFIG[symbol]
    ticker, _, suffix=symbol.partition('.')
    if suffix in CHINA_MARKETS:
        market, vendor_suffix=CHINA_MARKETS[suffix]
        return dict(name=name or symbol,market=market,region='CN',currency='CNY',tz='Asia/Shanghai',
                    cal='XSHG',ticker=f'{ticker}.{vendor_suffix}',benchmark='510300.SS',
                    news=f'https://www.cninfo.com.cn/new/fulltextSearch?keyWord={quote(ticker)}')
    return dict(name=name or symbol,market='美股',region='US',currency='USD',tz='America/New_York',
                cal='NASDAQ',ticker=symbol,benchmark='QQQ',
                news=f'https://www.sec.gov/edgar/search/#/q={quote(symbol)}')

def utcnow():
    return datetime.now(timezone.utc)
def fetch_json(url, headers=None):
    headers=headers or {'User-Agent':'Mozilla/5.0'}
    with outbound_client(httpx.Timeout(15,connect=7)) as client, client.stream('GET',url,headers=headers) as response:
        response.raise_for_status()
        content=bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content)>8_000_000:
                raise ValueError('上游行情响应超出大小限制')
    return json.loads(content)
def endpoint(ticker, host=None):
    host=host or ('query1' if ticker=='QQQ' else 'query2')
    query='range=5y&interval=1d'
    if ticker=='QQQ' and host=='query2': query='interval=1d&range=5y'
    if ticker!='QQQ' and '.' not in ticker: query='interval=1d&range=5y&events=div%2Csplits'
    return f'https://{host}.finance.yahoo.com/v8/finance/chart/{quote(ticker,safe="")}?{query}'

def yahoo_market(ticker,c,now):
    url=endpoint(ticker)
    try:
        return url,parse_yahoo(fetch_json(url),ticker,c,now)
    except httpx.HTTPStatusError as err:
        if err.response.status_code not in (403,404,500,502,503,504): raise
    except httpx.RequestError:
        pass
    alternate='query2' if ticker=='QQQ' else 'query1'
    url=endpoint(ticker,alternate)
    return url,parse_yahoo(fetch_json(url),ticker,c,now)

TENCENT_KLINE='https://web.ifzq.gtimg.cn/appstock/app/fqkline/get'

def tencent_etf_urls(as_of,ticker='sh510300'):
    end=date.fromisoformat(as_of)
    def years_ago(years):
        try: return end.replace(year=end.year-years)
        except ValueError: return end.replace(year=end.year-years,day=28)
    day=timedelta(days=1)
    windows=[(years_ago(5),years_ago(3)),(years_ago(3)+day,years_ago(1)),(years_ago(1)+day,end)]
    return [f'{TENCENT_KLINE}?param={ticker},day,{start},{stop},640,{mode}'
            for start,stop in windows for mode in ('','qfq')]

def tencent_etf(c,now,as_of):
    return tencent_china('sh510300',c,now,as_of)


def tencent_china(ticker,c,now,as_of):
    if not re.fullmatch(r'(sh|sz)\d{6}',ticker):
        raise ValueError('腾讯日线标的不支持')

    def read(url):
        headers={'User-Agent':'Mozilla/5.0','Referer':'https://gu.qq.com/'}
        result=fetch_json(url,headers)
        if result.get('code')!=0: raise ValueError('腾讯行情基准查询失败')
        data=result['data'][ticker]
        return data['qfqday' if url.endswith(',qfq') else 'day']

    with ThreadPoolExecutor(max_workers=3) as pool:
        parts=list(pool.map(read,tencent_etf_urls(as_of,ticker)))
    adjusted_close={row[0]:row[2] for part in parts[1::2] for row in part}
    cal=calendar(c)
    rows={}
    for part in parts[::2]:
        for day,o,close,h,low,volume,*_ in part:
            if day not in adjusted_close or not cal.is_session(day) or float(volume)<=0:
                continue
            if cal.session_close(day).to_pydatetime()+timedelta(minutes=30)<=now:
                rows[day]=checked(day,o,h,low,close,float(volume)*100,adjusted_close[day])
    if len(rows)<100:
        raise ValueError('腾讯行情有效基准日线不足 100 条')
    return [rows[day] for day in sorted(rows)]
def calendar(c):
    import exchange_calendars as xc
    return xc.get_calendar(c['cal'], start='2017-01-01')
def next_sessions(c, after, n):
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

