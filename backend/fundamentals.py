"""Official filing observation, document parsing and revision tracking."""
import hashlib
import json
import os
import re
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Literal
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .intelligence import CNINFO_COMPANY, CNINFO_QUERY, Store, cninfo_form, parse_feed, parse_stamp, stamp
from .network import outbound_client

IR_INDEX = 'https://ir.bilibili.com/en/financial-information/'
SEC_SUBMISSIONS = 'https://data.sec.gov/submissions/CIK0001723690.json'
SEC_FACTS = 'https://data.sec.gov/api/xbrl/companyfacts/CIK0001723690.json'
HEADERS = {'User-Agent': 'Mozilla/5.0'}
ALLOWED = {'ir.bilibili.com', 'static.cninfo.com.cn', 'www.cninfo.com.cn', 'data.sec.gov', 'www.sec.gov'}
MONEY = r'(-?[\d,]+(?:\.\d+)?)\s*(billion|million|thousand)'
CN_AMOUNT = r'-?[\d,]+\.\d{2}'
QUARTERS = {'first': 1, 'second': 2, 'third': 3, 'fourth': 4}
PARSER_VERSION = '1.2'


def transfer(client, url, *, form=None, headers=None):
    address = urlsplit(url)
    if address.scheme != 'https' or address.hostname not in ALLOWED or address.username or address.password or address.port:
        raise ValueError('Unsupported official source')
    with client.stream('POST' if form is not None else 'GET', url, data=form,
                       headers=headers or HEADERS, follow_redirects=False) as response:
        response.raise_for_status()
        content = bytearray()
        for part in response.iter_bytes():
            content.extend(part)
            if len(content) > 12_000_000:
                raise ValueError('Official document exceeded the size limit')
        return bytes(content)


def document_text(content):
    if not content.startswith(b'%PDF'):
        raise ValueError('Official file did not contain a PDF')
    reader = PdfReader(BytesIO(content), strict=False)
    if reader.is_encrypted:
        raise ValueError('The official PDF is encrypted')
    return '\n'.join(page.extract_text() for page in reader.pages[:16]).strip()


def value(key, amount, period, evidence, unit='CNY'):
    return {'metric': key, 'value': amount, 'unit': unit, 'basis': period, 'evidence': evidence[:220]}


def parse_bili(text):
    period = re.search(r'(first|second|third|fourth)\s+quarter(?:\s+and\s+fiscal\s+year)?\s+(20\d\d)\s+financial results',text,re.I)
    if not period or not re.search(r'Bilibili\s+Inc\.', text[:2000], re.I):
        raise ValueError('Unrecognized Bilibili quarterly release')
    identifier = f'{period[2]}Q{QUARTERS[period[1].casefold()]}'
    head = re.sub(r'\s+', ' ', text[:11500])
    report_date = re.search(r'Shanghai,\s*(?:China,\s*)?([A-Za-z]+\.?\s+\d{1,2},\s+20\d\d)', head[:1000],re.I)
    reported = None
    if report_date:
        for fmt in ('%B %d, %Y', '%b %d, %Y'):
            try:
                normalized = re.sub(r'^Sept\b','Sep',report_date[1].replace('.', ''),flags=re.I)
                reported = datetime.strptime(normalized, fmt).date().isoformat()
                break
            except ValueError:
                continue
    patterns = {
        'revenue': r'Total net revenues (?:were|reached)\s+RMB',
        'gross_profit': r'Gross profit was\s+RMB',
        'net_income': r'(?<!Adjusted )Net (?:profit|loss) was\s+RMB',
        'advertising_revenue': r'(?:Revenues from advertising|Advertising revenues)\s*(?:, a key driver of total net revenues,)?\s+were\s+RMB',
        'games_revenue': r'Revenues from mobile games were\s+RMB',
        'vas_revenue': r'Revenues from VAS were\s+RMB',
        'operating_cash_flow': r'(?:Net cash provided by operating activities|Operating cash flow)\s+was\s+RMB',
    }
    metrics = []
    for key, pattern in patterns.items():
        match = re.search(pattern + r'\s*' + MONEY, head, re.I)
        if match:
            amount = float(match[1].replace(',', '')) * {'billion':1e9,'million':1e6,'thousand':1e3}[match[2].lower()]
            if key == 'net_income' and 'loss' in match[0].casefold():
                amount = -abs(amount)
            metrics.append(value(key, round(amount, 2), 'quarter', match[0]))
    margin = re.search(r'Gross profit margin (?:reached|was) (\d+(?:\.\d+)?)%',head,re.I)
    if margin:
        metrics.append(value('gross_margin',float(margin[1]) / 100,'quarter',margin[0],'ratio'))
    active = re.search(r'(?:Daily active users \(DAUs\)|DAUs)\s+(?:reached|were)\s+([\d.]+) million',head,re.I)
    if active:
        metrics.append(value('daily_active_users',float(active[1])*1e6,'quarter',active[0],'users'))
    if not any(row['metric']=='revenue' for row in metrics):
        raise ValueError('Quarterly revenue was not found')
    return identifier, f'Bilibili {identifier} financial results', reported, metrics


def parse_hengtong(text):
    first = text[:8200]
    period = re.search(r'(20\d\d)\s*年\s*(第[一三]季度|半年度|年度)报告',first)
    if not period or not re.search(r'(?:证券代码\s*[:：]\s*600487|江苏亨通光电股份有限公司)',first[:650]):
        raise ValueError('Official report did not match 600487')
    unit=re.search(r'单位\s*[:：]\s*元\s*币种\s*[:：]\s*人民币',first)
    if not unit:
        raise ValueError('The report unit or currency could not be confirmed')
    suffix = {'第一季度':'Q1','第三季度':'Q3','半年度':'H1','年度':'FY'}[period[2]]
    identifier = period[1]+suffix
    # Header and pagination lines can interrupt a wrapped metric label.
    table=re.sub(r'^.*亨通光电股份有限公司.*报告\s*\n|^\s*\d+\s*/\s*\d+\s*$','',first[unit.end():unit.end()+2500],flags=re.M)
    metrics = []
    labels={'revenue':'营业收入','net_income_parent':'归属于上市公司股东的净利润',
            'net_income_ex_items':'归属于上市公司股东的扣除非经常性损益的净利润',
            'operating_cash_flow':'经营活动产生的现金流量净额'}
    for key,label in labels.items():
        expression=r'\s*'.join(label)
        match=re.search(expression+r'\s*((?:(?:不适用|'+CN_AMOUNT+r')\s*){1,4})',table)
        if not match:
            continue
        tokens=re.findall(r'不适用|'+CN_AMOUNT,match[1])
        snippet=' '.join(match[0].split())
        if suffix=='Q3':
            columns=((0,'quarter'),(2,'year_to_date'))
        elif suffix=='Q1':
            columns=((0,'quarter'),)
        else:
            columns=((0,'annual' if suffix=='FY' else 'year_to_date'),)
        for column,basis in columns:
            if column<len(tokens) and tokens[column]!='不适用':
                metrics.append(value(key,float(tokens[column].replace(',','')),basis,snippet))
    if not any(row['metric']=='revenue' for row in metrics):
        raise ValueError('Official revenue table did not match')
    return identifier, f'亨通光电 {period[1]} 年{period[2]}报告', None, metrics


def ir_documents(index_content, limit=3):
    documents = {}
    html = BeautifulSoup(index_content, 'html.parser')
    for anchor in html.find_all('a', href=True):
        target = urlsplit(urljoin(IR_INDEX, anchor['href']))
        if target.hostname != 'ir.bilibili.com' or not target.path.startswith('/media/'):
            continue
        match = re.search(r'bilibili-inc-announces-(first|second|third|fourth)-quarter(?:-and-fiscal-year)?-(20\d\d)-financial-results\.pdf$', target.path)
        if match:
            documents[(int(match[2]),QUARTERS[match[1]])] = target.geturl()
    if not documents:
        raise ValueError('Issuer quarterly results index was not recognized')
    return [documents[key] for key in sorted(documents,reverse=True)[:limit]]


def sec_observations(submissions, companyfacts):
    if str(submissions.get('cik','')).lstrip('0')!='1723690' or int(companyfacts.get('cik',0))!=1723690:
        raise ValueError('SEC CIK mismatch')
    recent=submissions['filings']['recent']
    accepted={acc:parse_stamp(when) for acc,when in zip(recent['accessionNumber'],recent['acceptanceDateTime'])}
    tax=companyfacts['facts'].get('us-gaap',{})
    filings={}
    tags={'Revenues':'revenue','RevenueFromContractWithCustomerExcludingAssessedTax':'revenue',
          'GrossProfit':'gross_profit','NetIncomeLoss':'net_income','NetCashProvidedByUsedInOperatingActivities':'operating_cash_flow'}
    for tag,key in tags.items():
        for unit,items in tax.get(tag,{}).get('units',{}).items():
            if unit not in ('CNY','USD'):
                continue
            for item in items:
                acc=item.get('accn',''); end=item.get('end'); start=item.get('start')
                if not accepted.get(acc) or not re.fullmatch(r'\d{10}-\d{2}-\d{6}',acc) or not end or not start:
                    continue
                duration=(date.fromisoformat(end)-date.fromisoformat(start)).days
                if not 330<=duration<=380 or item.get('form') not in ('20-F','20-F/A'):
                    continue
                group=filings.setdefault((acc,end,unit),{})
                group.setdefault(key,value(key,item['val'],'annual',f'SEC us-gaap:{tag} · {acc}',unit))
    return filings,accepted


def edgar_releases(client,submissions,headers):
    if str(submissions.get('cik','')).lstrip('0')!='1723690':
        raise ValueError('SEC CIK mismatch')
    recent=submissions['filings']['recent']
    statements=[]
    for row in zip(recent['form'],recent['accessionNumber'],recent['primaryDocument'],recent['acceptanceDateTime']):
        if row[0]=='6-K' and re.fullmatch(r'\d{10}-\d{2}-\d{6}',row[1]) and re.fullmatch(r'[\w.\-]+\.html?',row[2]):
            statements.append(row)
        if len(statements)==5:
            break
    releases=[]
    for _,accession,primary,accepted in statements:
        prefix=f'https://www.sec.gov/Archives/edgar/data/1723690/{accession.replace("-", "")}/'
        form=BeautifulSoup(transfer(client,prefix+primary,headers=headers),'html.parser')
        for anchor in form.find_all('a',href=True):
            target=urljoin(prefix,anchor['href'])
            context=anchor.find_parent('tr') or anchor
            if not target.startswith(prefix) or not re.search(r'\bdex99[._]?1\.html?$|dex991\.html?$',target,re.I):
                continue
            if not re.search(r'financial results|press release|earnings',context.get_text(' ',strip=True),re.I):
                continue
            content=transfer(client,target,headers=headers)
            text=BeautifulSoup(content,'html.parser').get_text(' ',strip=True)
            try:
                data=parse_bili(text)
            except ValueError:
                continue
            releases.append((target,content,text,data,parse_stamp(accepted)))
            break
        if len(releases)>=2:
            break
    return releases


class FilingStore:
    def __init__(self,path):
        self.store=Store(path)
        with self.store.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS filing_observations(
                    id TEXT PRIMARY KEY, symbol TEXT NOT NULL, provider TEXT NOT NULL, url TEXT NOT NULL,
                    observed_at TEXT NOT NULL, published_at TEXT, payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS filing_available ON filing_observations(symbol,observed_at);
                CREATE TRIGGER IF NOT EXISTS filing_no_update BEFORE UPDATE ON filing_observations
                    BEGIN SELECT RAISE(ABORT, 'immutable filing'); END;
                CREATE TRIGGER IF NOT EXISTS filing_no_delete BEFORE DELETE ON filing_observations
                    BEGIN SELECT RAISE(ABORT, 'immutable filing'); END;
                CREATE TABLE IF NOT EXISTS filing_sync_log(
                    id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, collected_at TEXT NOT NULL, result TEXT NOT NULL);
            ''')

    def add(self,symbol,source,url,content,parsed,body,published=None):
        period,title,reported,metrics=parsed
        code=hashlib.sha256(content).hexdigest()
        identifier=hashlib.sha256(f'{symbol}|{source}|{url}|{period}|{code}|{PARSER_VERSION}'.encode()).hexdigest()
        payload=dict(period=period,title=title,reported_date=reported,metrics=metrics,source_hash=code,
                     parser_version=PARSER_VERSION,body=body[:16000])
        with self.store.connect() as db:
            inserted=db.execute('INSERT OR IGNORE INTO filing_observations VALUES(?,?,?,?,?,?,?)',
                                (identifier,symbol,source,url,stamp(),published,json.dumps(payload,ensure_ascii=False))).rowcount
        return {'id':identifier,'period':period,'url':url,'metrics':len(metrics),'inserted':bool(inserted),'sha256':code}

    def collect(self,client,symbol,*,history=False,premarket=False):
        limit=1 if premarket else 20 if history else 3
        report=[]

        def attempt(source,url,action):
            try:
                report.append({'source':source,'url':url,'status':'ok','items':action()})
            except httpx.HTTPStatusError as error:
                report.append({'source':source,'url':url,'status':'failed','http_status':error.response.status_code})
            except (httpx.RequestError,ValueError,KeyError,TypeError,IndexError,PdfReadError) as error:
                report.append({'source':source,'url':url,'status':'failed','reason':type(error).__name__})

        def pdf(source,url,parser,reported=None):
            raw=transfer(client,url)
            text=document_text(raw)
            period,title,release,metrics=parser(text)
            return self.add(symbol,source,url,raw,(period,title,release or reported,metrics),text)

        if symbol=='BILI':
            docs=[]
            def issuer_index():
                docs.extend(ir_documents(transfer(client,IR_INDEX),limit))
                return docs
            attempt('bilibili-ir-index',IR_INDEX,issuer_index)
            for url in docs:
                attempt('bilibili-ir',url,lambda: [pdf('bilibili-ir',url,parse_bili)])
            contact=os.getenv('FIP_SEC_CONTACT','').strip()
            if not premarket and re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',contact,flags=re.ASCII):
                headers={'User-Agent':'FIP Quant Research '+contact}
                issuer={}
                def sec_index():
                    issuer.update(json.loads(transfer(client,SEC_SUBMISSIONS,headers=headers)))
                    return SEC_SUBMISSIONS
                attempt('sec-edgar-index',SEC_SUBMISSIONS,sec_index)
                def sec():
                    raw=transfer(client,SEC_FACTS,headers=headers)
                    grouped,accepted=sec_observations(issuer,json.loads(raw))
                    items=[]
                    for (acc,end,unit),metrics in sorted(grouped.items(),key=lambda item:item[0][1],reverse=True)[:8]:
                        url=f'https://www.sec.gov/Archives/edgar/data/1723690/{acc.replace("-", "")}/{acc}-index.htm'
                        record=(end+' '+unit,'SEC 20-F XBRL '+acc,accepted[acc][:10],list(metrics.values()))
                        excerpt='\n'.join(f"{row['evidence']} = {row['value']} {row['unit']}" for row in metrics.values())
                        evidence=json.dumps(record,ensure_ascii=False,sort_keys=True).encode()
                        items.append(self.add(symbol,'sec-edgar',url,evidence,record,excerpt,accepted[acc]))
                    return items
                def editions():
                    return [self.add(symbol,'sec-edgar-exhibit',url,raw,parsed,text,published)
                            for url,raw,text,parsed,published in edgar_releases(client,issuer,headers)]
                if issuer:
                    attempt('sec-edgar',SEC_FACTS,sec)
                    attempt('sec-edgar-exhibit',SEC_SUBMISSIONS,editions)
            elif not premarket:
                report.append({'source':'sec-edgar','status':'skipped','reason':'FIP_SEC_CONTACT is not configured'})
        else:
            latest=[]
            def cn_index():
                form=cninfo_form()
                today=date.fromisoformat(form['seDate'].split('~')[1])
                form.update(pageSize=70 if history else 30,seDate=f'{today-timedelta(days=1900 if history else 520)}~{today}',
                            category='category_sjdbg_szsh;category_bndbg_szsh;category_ndbg_szsh;category_yjdbg_szsh;')
                headers={**HEADERS,'Origin':'https://www.cninfo.com.cn','Referer':CNINFO_COMPANY,
                         'X-Requested-With':'XMLHttpRequest'}
                raw=transfer(client,CNINFO_QUERY,form=form,headers=headers)
                filings=parse_feed(raw,symbol,'cninfo','filing','cninfo')
                latest.extend(row for row in filings if re.search(r'20\d\d年(?:第[一三]季度|半年度|年度)报告$',row.title))
                return [row.url for row in latest[:limit]]
            attempt('cninfo-index',CNINFO_QUERY,cn_index)
            for row in latest[:limit]:
                attempt('cninfo-pdf',row.url,lambda: [pdf('cninfo-pdf',row.url,parse_hengtong,
                        row.reported_date.isoformat() if row.reported_date else None)])
        with self.store.connect() as db:
            db.execute('INSERT INTO filing_sync_log(symbol,collected_at,result) VALUES(?,?,?)',
                       (symbol,stamp(),json.dumps(report,ensure_ascii=False)))
        return {'symbol':symbol,'sources':report}

    def list(self,symbol,cutoff,include_body=False):
        with self.store.connect() as db:
            rows=db.execute('''WITH visible AS (SELECT *,ROW_NUMBER() OVER (
                    PARTITION BY provider,url,json_extract(payload,'$.period') ORDER BY observed_at DESC,id DESC) AS rank
                    FROM filing_observations WHERE symbol=? AND observed_at<=? AND (published_at IS NULL OR published_at<=?))
                SELECT * FROM visible WHERE rank=1 ORDER BY json_extract(payload,'$.reported_date') DESC,observed_at DESC LIMIT 50''',
                (symbol,cutoff,cutoff)).fetchall()
        records=[]
        for item in rows:
            payload=json.loads(item['payload'])
            if not include_body:
                payload.pop('body')
            records.append({**{key:item[key] for key in item.keys() if key not in ('payload','rank')},**payload})
        return records


class FilingSync(BaseModel):
    history: bool = False
    symbol: Literal['BILI','600487.SH']


def build_finance_router(path,find_instrument,client_factory=None):
    store=FilingStore(path)
    router=APIRouter(prefix='/api/v1')

    @router.get('/fundamentals')
    def filings(symbol: str, cutoff: str | None=None, body: bool=False):
        find_instrument(symbol)
        until=parse_stamp(cutoff) if cutoff is not None else stamp()
        if not until:
            raise HTTPException(422,'截止时间须包含时区。')
        return store.list(symbol,until,body)

    @router.post('/fundamentals/sync')
    def collect(request: FilingSync):
        with (client_factory() if client_factory else outbound_client(httpx.Timeout(16,connect=7))) as client:
            return store.collect(client,request.symbol,history=request.history)

    return router
