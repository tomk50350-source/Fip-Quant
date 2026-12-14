
import contextlib, hashlib, json, math, os, re, sqlite3, threading, uuid
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .market import CONFIG, TENCENT_KLINE, instrument_config, normalize_symbol, parse_csv, tencent_china, tencent_etf, utcnow, yahoo_market
from .network import configure_network, outbound_client
from .quant import study, HORIZONS, VERSION
from .intelligence import build_router, collect_intelligence, Store
from .providers import ProviderStore, build_provider_router
from .fundamentals import FilingStore, build_finance_router
from .research_data import POOLS, load_research
from .predictions import PredictionArchive
from .forward_eval import active_cohort, public_cohort, recipe
from .ai_automation import AgentAutomation
from . import durable_jobs, persistent_memory

ROOT=Path(__file__).resolve().parents[1]
DB=Path(os.environ.get('FIP_DB',ROOT/'data'/'fip.sqlite3'))
DB.parent.mkdir(parents=True,exist_ok=True)

@contextlib.asynccontextmanager
async def lifespan(application):
    recover_pending_jobs()
    stop=threading.Event()
    scheduler=threading.Thread(target=prediction_archive.loop,args=(stop,),name='daily-forecast',daemon=True)
    scheduler.start()
    try:
        yield
    finally:
        stop.set()

APP_VERSION='0.7.1'
app=FastAPI(title='FIP Quant Research API',version=APP_VERSION,docs_url='/api/docs',openapi_url='/api/openapi.json',redoc_url=None,lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost','testserver'])
pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='research')
lock=threading.Lock()
startup_recovered=False
def canonical(v): return json.dumps(v,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)
def now(): return utcnow().isoformat(timespec='seconds')
def digest(v): return hashlib.sha256(canonical(v).encode()).hexdigest()
@contextlib.contextmanager
def db():
    con=sqlite3.connect(DB, timeout=20)
    con.row_factory=sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()
with db() as cx:
    cx.executescript('''
    PRAGMA journal_mode=WAL;
    PRAGMA user_version=1;
    CREATE TABLE IF NOT EXISTS dataset(symbol TEXT NOT NULL, role TEXT NOT NULL, hash TEXT NOT NULL,
      captured TEXT NOT NULL, source TEXT NOT NULL, basis TEXT NOT NULL, bars TEXT NOT NULL,
      PRIMARY KEY(symbol,role,hash));
    CREATE TABLE IF NOT EXISTS active(symbol TEXT NOT NULL, role TEXT NOT NULL, hash TEXT NOT NULL, PRIMARY KEY(symbol,role));
    CREATE TABLE IF NOT EXISTS watchlist(symbol TEXT PRIMARY KEY, name TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, symbol TEXT NOT NULL, horizon INTEGER NOT NULL,
      snapshot TEXT NOT NULL, bm TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT NOT NULL, args TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL,
      finished TEXT, summary TEXT, error TEXT);
    CREATE TABLE IF NOT EXISTS research_tasks(job TEXT PRIMARY KEY,agent_result TEXT NOT NULL,symbol TEXT NOT NULL,
      created TEXT NOT NULL,plan TEXT NOT NULL);
    CREATE TRIGGER IF NOT EXISTS research_task_no_update BEFORE UPDATE ON research_tasks BEGIN SELECT RAISE(ABORT,'immutable research task'); END;
    CREATE TRIGGER IF NOT EXISTS research_task_no_delete BEFORE DELETE ON research_tasks BEGIN SELECT RAISE(ABORT,'immutable research task'); END;
    CREATE TRIGGER IF NOT EXISTS immutable_runs_update BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT,'immutable run'); END;
    CREATE TRIGGER IF NOT EXISTS immutable_runs_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'immutable run'); END;
    ''')
    durable_jobs.initialize(cx)
    persistent_memory.initialize(cx)

@app.middleware('http')
async def same_origin(request: Request, call_next):
    origin=request.headers.get('origin')
    host=request.headers.get('host','')
    if request.method not in ('GET','HEAD','OPTIONS') and (
        request.headers.get('sec-fetch-site')=='cross-site' or
        (origin and origin not in {f'http://{host}',f'https://{host}'})
        or not request.headers.get('content-type','').startswith('application/json')):
        return JSONResponse({'detail':'仅允许同源 JSON 写入'},status_code=403)
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='no-referrer'
    if request.url.path.startswith('/api/'): response.headers['Cache-Control']='no-store'
    return response

@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, error: RequestValidationError):
    # Pydantic's default response can include the original input and field names.
    return JSONResponse({'detail': '请求格式有误，请检查必填项、长度和选项。'}, status_code=422)

class SyncInput(BaseModel):
    symbol: str = Field(min_length=1,max_length=20)
class ResearchInput(SyncInput):
    horizon: Literal[1,3,5,20]
    mode: Literal['core','no-ai','verified-ai','reconstructed','market-state'] = 'core'
    cohort: str | None = None

class ResearchTaskInput(ResearchInput):
    agent_result: str = Field(pattern=r'^[a-f0-9]{32}$')
class CsvInput(SyncInput):
    content: str=Field(min_length=10,max_length=3_000_000)
class InstrumentInput(BaseModel):
    market: Literal['US','SH','SZ','BJ']
    code: str = Field(min_length=1,max_length=20)
    name: str = Field(default='',max_length=80)

def registered_instrument(symbol):
    if symbol in CONFIG:
        return CONFIG[symbol]
    with db() as cx:
        row=cx.execute('SELECT name FROM watchlist WHERE symbol=?',(symbol,)).fetchone()
    if row is None:
        raise HTTPException(404,'请先将股票添加到关注列表。')
    return instrument_config(symbol,row['name'])

def active(cx,symbol,role):
    r=cx.execute('SELECT d.* FROM dataset d JOIN active a USING(symbol,role,hash) WHERE symbol=? AND role=?',(symbol,role)).fetchone()
    return dict(r) if r else None
def snapshot_row(cx,symbol,role,h):
    if not h: return None
    r=cx.execute('SELECT * FROM dataset WHERE symbol=? AND role=? AND hash=?',(symbol,role,h)).fetchone()
    return dict(r) if r else None
def save_data(cx,symbol,role,source,basis,bars):
    h=digest([source,basis,bars])
    cx.execute('INSERT OR IGNORE INTO dataset VALUES (?,?,?,?,?,?,?)',(symbol,role,h,now(),source,basis,canonical(bars)))
    cx.execute('INSERT INTO active VALUES (?,?,?) ON CONFLICT(symbol,role) DO UPDATE SET hash=excluded.hash',(symbol,role,h))
    return h


def free_market(config,captured):
    try:
        url,bars=yahoo_market(config['ticker'],config,captured)
        return url,'vendor_adjusted',bars
    except (httpx.RequestError,httpx.HTTPStatusError,ValueError,KeyError,TypeError,IndexError):
        if config['region']!='CN' or not config['ticker'].endswith(('.SS','.SZ')):
            raise
    code,exchange=config['ticker'].split('.')
    ticker=('sh' if exchange=='SS' else 'sz')+code
    url=TENCENT_KLINE+'?param='+ticker
    as_of=captured.astimezone(ZoneInfo(config['tz'])).date().isoformat()
    return url,'tencent_forward_adjusted',tencent_china(ticker,config,captured,as_of)


def fetch_market(symbol,c):
    captured=utcnow()
    url,basis,main=free_market(c,captured)
    bmu=None; bm=None; benchmark_error=None; bm_basis='vendor_adjusted'
    try: bmu,bm=yahoo_market(c['benchmark'],c,captured)
    except httpx.HTTPStatusError as err: benchmark_error=f'上游 HTTP {err.response.status_code}'
    except (httpx.RequestError, ValueError, KeyError, TypeError, IndexError):
        benchmark_error='连接失败或返回了无法使用的数据'
    if c['region']=='CN' and (not bm or bm[-1][0]<main[-1][0]):
        try:
            other=tencent_etf(c,captured,main[-1][0])
            if not bm or other[-1][0]>bm[-1][0]:
                bm=other
                bmu=TENCENT_KLINE; bm_basis='tencent_forward_adjusted'; benchmark_error=None
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError, KeyError, TypeError, IndexError):
            benchmark_error=(benchmark_error+'；' if benchmark_error else '')+'腾讯行情基准未能同步'
    with db() as cx:
        save_data(cx,symbol,'primary',url,basis,main)
        previous=active(cx,symbol,'benchmark')
        if bm and (not previous or bm[-1][0]>=json.loads(previous['bars'])[-1][0]):
            save_data(cx,symbol,'benchmark',bmu,bm_basis,bm)
    message='已保存日线，历史研究仍须单独运行'
    if benchmark_error:
        message+=f'。基准同步失败（{benchmark_error}），旧基准如有则继续保留。'
    return {'rows':len(main),'last_date':main[-1][0],'benchmark':len(bm or []),
            'source':url,'basis':basis,'benchmark_source':bmu if bm else None,'benchmark_error':benchmark_error,'message':message}
def run_result(symbol,horizon,primary,bm,material=None):
    run_id=digest([symbol,horizon,VERSION,primary['hash'],bm['hash'] if bm else '',
                   material['fingerprint'] if material else 'core',
                   material.get('recipe') if material else None,material.get('cohort') if material else None])[:18]
    with db() as cx:
        old=cx.execute('SELECT id FROM runs WHERE id=?',(run_id,)).fetchone()
    if old: return {'run_id':run_id,'cached':True,'message':'同一数据快照与模型版本，复用原记录'}
    b=json.loads(primary['bars']); bb=json.loads(bm['bars']) if bm else []
    result=study(symbol,b,bb,horizon,material,training_end=material.get('training_end') if material else None)
    result['source']=primary['source']; result['basis']=primary['basis']; result['data_hash']=primary['hash']
    result['benchmark_hash']=bm['hash'] if bm else None
    result['benchmark_source']=bm['source'] if bm else None
    result['data_rows']=len(b)
    result['created']=now(); result['run_id']=run_id
    with db() as cx:
        cx.execute('INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?,?,?)',(run_id,symbol,horizon,primary['hash'],bm['hash'] if bm else '',result['created'],canonical(result)))
    return {'run_id':run_id,'cached':False,'message':result['status']}
def encode_replay_material(material):
    if material is None:
        return None
    # Keep references to immutable datasets, and the exact feature matrix that was submitted.
    saved={k:v for k,v in material.items() if k not in ('matrix','peer_rows','allowed_models')}
    saved['matrix']=[[float(v) if math.isfinite(v) else None for v in row] for row in material['matrix']]
    saved['peer_order']=[stock for stock,_ in material['peer_rows']]
    if material.get('allowed_models') is not None:
        saved['allowed_models']=sorted(material['allowed_models'])
    return saved

def replay(kind,args,saved):
    if kind=='sync':
        symbol=args['symbol']
        return fetch_market(symbol,registered_instrument(symbol))
    if kind=='pool':
        return sync_peers(args['region'])
    if kind!='backtest':
        raise ValueError('任务类型不支持自动恢复')
    symbol=args['symbol']
    registered_instrument(symbol)
    with db() as cx:
        primary=snapshot_row(cx,symbol,'primary',args['snapshot'])
        bm=snapshot_row(cx,symbol,'benchmark',args.get('bm'))
        if not primary or (args.get('bm') and not bm):
            raise ValueError('原始行情快照不可用，不能以新数据替换旧研究任务')
        material=None
        if args.get('research'):
            if not saved or saved.get('fingerprint')!=args['research']:
                raise ValueError('原始研究特征快照不可用')
            material=dict(saved)
            material['matrix']=np.asarray(material['matrix'],dtype=float)
            material['peer_rows']=[]
            for stock in material.pop('peer_order'):
                row=snapshot_row(cx,stock,'peer',material['manifest']['peers'].get(stock))
                if not row:
                    raise ValueError('原始同行快照不可用')
                material['peer_rows'].append((stock,json.loads(row['bars'])))
            if 'allowed_models' in material:
                material['allowed_models']=set(material['allowed_models'])
    return run_result(symbol,args['horizon'],primary,bm,material)

def recover_pending_jobs():
    global startup_recovered
    with lock:
        if startup_recovered:
            return
        with db() as cx:
            cx.execute('BEGIN IMMEDIATE')
            ready=durable_jobs.recover(cx,VERSION)
        startup_recovered=True
        for j in ready:
            pool.submit(worker,j)

def worker(j,fn=None):
    with db() as cx:
        cx.execute('BEGIN IMMEDIATE')
        claimed=durable_jobs.claim(cx,j,VERSION)
    if claimed is None:
        return
    try:
        info=fn() if fn else replay(*claimed)
        with db() as cx: durable_jobs.finish(cx,j,summary=info)
    except ValueError as e:
        with db() as cx: durable_jobs.finish(cx,j,error=str(e)[:300])
    except Exception as e:
        code=e.response.status_code if isinstance(e,httpx.HTTPStatusError) else None
        reason=f'上游 HTTP {code}；旧数据保留，请稍后重试或使用可信 CSV' if code else '数据源连接、格式或计算发生错误；旧数据保留，请检查网络或使用 CSV'
        print(type(e).__name__,j,flush=True)
        with db() as cx: durable_jobs.finish(cx,j,error=reason)
def queue(kind,args,fn,*,material=None):
    raw=canonical(args)
    with lock:
        with db() as cx:
            cx.execute('BEGIN IMMEDIATE')
            row=cx.execute("SELECT id FROM jobs WHERE kind=? AND args=? AND status IN ('queued','running')",(kind,raw)).fetchone()
            if row: return {'id':row['id'],'reused':True}
            queued=cx.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
            if queued>=7: raise HTTPException(429,'任务过多，请等待正在运行的任务结束')
            j=uuid.uuid4().hex
            cx.execute('INSERT INTO jobs(id,kind,args,status,created) VALUES(?,?,?,?,?)',(j,kind,raw,'queued',now()))
            durable_jobs.register(cx,j,VERSION,encode_replay_material(material))
        pool.submit(worker,j,fn)
    return {'id':j,'reused':False}

@app.get('/api/v1/memory')
def research_memory(symbol:str,cutoff:str|None=None,query:str='',kind:Literal['all','model','prediction','error']='all',limit:int=20,version:str|None=None):
    registered_instrument(symbol)
    try:
        until=cutoff or now()
        with db() as cx:
            persistent_memory.refresh(cx,symbol,until)
            options={} if kind=='all' else {'kinds':(kind,)}
            return {'symbol':symbol,'cutoff':persistent_memory.utc(until),'items':persistent_memory.search(cx,symbol,until,query=query[:200],limit=limit,version=version,**options)}
    except ValueError:
        raise HTTPException(422,'无效的记忆查询范围或截止时间') from None

@app.get('/api/v1/memory/references')
def research_memory_references(symbol:str,result_id:str):
    registered_instrument(symbol)
    with db() as cx:
        row=cx.execute('''SELECT m.* FROM research_memory_refs_v07 m JOIN agent_results a ON a.id=m.agent_result
            WHERE a.symbol=? AND a.id=?''',(symbol,result_id)).fetchone()
    if not row:
        raise HTTPException(404,'无该次记忆引用记录')
    item=dict(row); item['memory_ids']=json.loads(item['memory_ids'])
    return item

@app.get('/api/v1/health')
def health():
    return {'ok':True,'version':VERSION,'app_version':APP_VERSION,'mode':'research_only','broker':False}

def instrument_item(cx,symbol,config):
    snapshot=active(cx,symbol,'primary')
    bar=json.loads(snapshot['bars'])[-1] if snapshot else None
    metadata={key:config[key] for key in ('name','market','currency','region','news')}
    return dict(symbol=symbol,**metadata,last=bar[4] if bar else None,date=bar[0] if bar else None)

@app.get('/api/v1/instruments')
def instruments():
    with db() as cx:
        saved=cx.execute('SELECT symbol,name FROM watchlist ORDER BY rowid').fetchall()
        configs={**CONFIG,**{row['symbol']:instrument_config(row['symbol'],row['name']) for row in saved}}
        return [instrument_item(cx,symbol,config) for symbol,config in configs.items()]

@app.post('/api/v1/instruments',status_code=201)
def add_instrument(req:InstrumentInput):
    try: symbol=normalize_symbol(req.market,req.code)
    except ValueError as err: raise HTTPException(422,str(err)) from None
    name=' '.join(req.name.split()) or symbol
    if symbol in CONFIG: raise HTTPException(409,'这只股票已经在关注列表中。')
    with db() as cx:
        created=cx.execute('INSERT OR IGNORE INTO watchlist(symbol,name) VALUES(?,?)',(symbol,name))
        if not created.rowcount: raise HTTPException(409,'这只股票已经在关注列表中。')
        return instrument_item(cx,symbol,instrument_config(symbol,name))

@app.get('/api/v1/market/{symbol}')
def market(symbol:str):
    c=registered_instrument(symbol)
    with db() as cx:
        v=active(cx,symbol,'primary'); bm=active(cx,symbol,'benchmark')
    if not v: return dict(symbol=symbol,bars=[],source=None,benchmark=False,config=c)
    rows=json.loads(v.pop('bars'))
    return dict(**v,bars=rows[-260:],row_count=len(rows),benchmark=bool(bm),config=c)
@app.post('/api/v1/jobs/sync',status_code=202)
def sync(req:SyncInput):
    config=registered_instrument(req.symbol)
    return queue('sync',req.model_dump(),lambda:fetch_market(req.symbol,config))
@app.post('/api/v1/import')
def ingest(req:CsvInput):
    config=registered_instrument(req.symbol)
    try: bars=parse_csv(req.content,config)
    except ValueError as err: raise HTTPException(422,str(err)) from err
    with db() as cx:
        k=save_data(cx,req.symbol,'primary','本地 CSV · 用户提供','user_supplied_adjusted',bars)
    return {'hash':k,'rows':len(bars),'last_date':bars[-1][0]}

def sync_peers(region):
    captured=utcnow(); counts=[]
    for stock in POOLS[region]:
        config=instrument_config(stock)
        try:
            url,basis,bars=free_market(config,captured)
            with db() as cx: fingerprint=save_data(cx,stock,'peer',url,basis,bars)
            counts.append(dict(symbol=stock,status='ok',rows=len(bars),last_date=bars[-1][0],fingerprint=fingerprint,source=url))
        except httpx.HTTPStatusError as error:
            counts.append(dict(symbol=stock,status='failed',http_status=error.response.status_code))
        except (httpx.RequestError,ValueError,KeyError,TypeError,IndexError) as error:
            counts.append(dict(symbol=stock,status='failed',reason=type(error).__name__))
    return {'message':f"训练池同步 {sum(item['status']=='ok' for item in counts)}/{len(counts)}",'sources':counts}

@app.get('/api/v1/research-pool')
def research_pool(symbol:str):
    config=registered_instrument(symbol)
    with db() as cx:
        result=[]
        for stock in POOLS[config['region']]:
            row=active(cx,stock,'peer')
            result.append({'symbol':stock,'fingerprint':row['hash'] if row else None,'source':row['source'] if row else None})
    return {'region':config['region'],'items':result}

@app.post('/api/v1/research-pool/sync',status_code=202)
def sync_pool(req:SyncInput):
    region=registered_instrument(req.symbol)['region']
    return queue('pool',{'region':region},lambda:sync_peers(region))

@app.post('/api/v1/backtests',status_code=202)
def backtest(req:ResearchInput):
    return enqueue_research(req)


def enqueue_research(req,agent_result=None):
    registered_instrument(req.symbol)
    with db() as cx:
        primary=active(cx,req.symbol,'primary'); bm=active(cx,req.symbol,'benchmark')
        if not primary: raise HTTPException(409,'没有历史日线。请先同步行情或导入 CSV。')
        material=None
        if req.mode!='core':
            mode='no-ai' if req.mode=='market-state' else req.mode
            strict=mode!='reconstructed'
            material=load_research(cx,req.symbol,json.loads(primary['bars']),mode,aligned=strict)
            if strict:
                if req.cohort:
                    cohort=public_cohort(cx.execute('SELECT * FROM forward_cohorts WHERE id=? AND symbol=? AND version=?',
                                                    (req.cohort,req.symbol,VERSION)).fetchone(),cx)
                    if not cohort: raise HTTPException(404,'找不到当前版本的前瞻批次。')
                else:
                    cohort=active_cohort(cx,req.symbol,VERSION)
                plan=recipe(mode,market_state=req.mode=='market-state')
                material.update(recipe=plan,allowed_models={plan['model']},cohort=cohort['id'] if cohort else None,
                                training_end=cohort['train_through'] if cohort else None)
    return queue('backtest',dict(**req.model_dump(),snapshot=primary['hash'],bm=bm['hash'] if bm else '',
                                 research=material['fingerprint'] if material else None,agent_result=agent_result),
                 lambda:run_result(req.symbol,req.horizon,primary,bm,material),material=material)


@app.post('/api/v1/experiments/tasks',status_code=202)
def research_task(req:ResearchTaskInput):
    with db() as cx:
        plan=cx.execute("SELECT payload FROM agent_results WHERE id=? AND agent='research' AND symbol=?",
                        (req.agent_result,req.symbol)).fetchone()
    if not plan:
        raise HTTPException(404,'找不到当前标的的研究 Agent 计划。')
    result=enqueue_research(ResearchInput(**req.model_dump(exclude={'agent_result'})),req.agent_result)
    with db() as cx:
        cx.execute('INSERT OR IGNORE INTO research_tasks VALUES(?,?,?,?,?)',
                   (result['id'],req.agent_result,req.symbol,now(),plan['payload']))
    return result


@app.get('/api/v1/experiments/tasks')
def research_tasks(symbol:str):
    registered_instrument(symbol)
    with db() as cx:
        rows=cx.execute('''SELECT t.*,j.status,j.finished,j.summary,j.error FROM research_tasks t
            JOIN jobs j ON t.job=j.id WHERE t.symbol=? ORDER BY t.created DESC LIMIT 20''',(symbol,)).fetchall()
    return [{**dict(row),'plan':json.loads(row['plan']),'summary':json.loads(row['summary']) if row['summary'] else None}
            for row in rows]
@app.get('/api/v1/jobs/{job}')
def job(job:str):
    with db() as cx: r=cx.execute('SELECT * FROM jobs WHERE id=?',(job,)).fetchone()
    if not r: raise HTTPException(404,'任务不存在')
    d=dict(r)
    if d['summary']: d['summary']=json.loads(d['summary'])
    return d
def research_is_stale(row,primary,benchmark,result):
    # Match the same dependency identity that run_result uses for immutable runs.
    return bool(row is not None and (
        primary is None or primary['hash']!=row['snapshot']
        or (benchmark['hash'] if benchmark is not None else '')!=(row['bm'] or '')
        or result is None or result.get('version')!=VERSION))

@app.get('/api/v1/research/{symbol}/{horizon}')
def research(symbol:str,horizon:Literal[1,3,5,20] | int):
    registered_instrument(symbol)
    if horizon not in HORIZONS: raise HTTPException(422,'周期只支持 1、3、5、20')
    with db() as cx:
        r=cx.execute("""SELECT id,snapshot,bm,result FROM runs WHERE symbol=? AND horizon=?
            AND COALESCE(json_extract(result,'$.mode'),'core')='core' ORDER BY rowid DESC LIMIT 1""",(symbol,horizon)).fetchone()
        d=active(cx,symbol,'primary')
        bm=active(cx,symbol,'benchmark')
    result=json.loads(r['result']) if r else None
    return {'result':result,'stale':research_is_stale(r,d,bm,result)}
@app.get('/api/v1/experiments')
def experiments(symbol:str):
    registered_instrument(symbol)
    with db() as cx:
        rows=cx.execute('SELECT * FROM runs WHERE symbol=? ORDER BY rowid DESC LIMIT 40',(symbol,)).fetchall()
    out=[]
    for r in rows:
        x=json.loads(r['result']); out.append(dict(**{k:x[k] for k in ('run_id','created','horizon','version','status','data_hash','windows')},mode=x.get('mode','core')))
    return out
@app.get('/api/v1/experiments/{run_id}')
def experiment(run_id:str):
    with db() as cx: r=cx.execute('SELECT result FROM runs WHERE id=?',(run_id,)).fetchone()
    if not r: raise HTTPException(404,'研究快照不存在')
    return json.loads(r['result'])
if (ROOT/'dist'/'assets').is_dir():
    app.mount('/assets',StaticFiles(directory=ROOT/'dist'/'assets'),name='assets')
@app.get('/intel',include_in_schema=False)
@app.get('/',include_in_schema=False)
def home():
    return FileResponse(ROOT/'dist'/'index.html',headers={'Cache-Control':'no-cache'})

network_settings=configure_network(DB)
provider_store=ProviderStore(DB)
agent_automation=AgentAutomation(provider_store,registered_instrument)
app.include_router(network_settings.router())
app.include_router(agent_automation.router())
app.include_router(build_router(DB,instrument_lookup=registered_instrument))
app.include_router(build_provider_router(DB,registered_instrument,store=provider_store,local_env=ROOT/'.env.local'))
app.include_router(build_finance_router(DB,registered_instrument))
def collect_premarket(symbol,config):
    def client():
        return outbound_client(httpx.Timeout(7,connect=4))

    def filings():
        if symbol not in CONFIG:
            return [{'source':'fundamentals','category':'filing','status':'unsupported_symbol'}]
        with client() as connection:
            report=FilingStore(DB).collect(connection,symbol,premarket=True)
        return [dict(entry,category='filing') for entry in report['sources']]

    with ThreadPoolExecutor(max_workers=2) as workers:
        intel=workers.submit(collect_intelligence,Store(DB),symbol,config,client,premarket=True)
        finance=workers.submit(filings)
        return {'sources':intel.result()['sources']+finance.result()}


prediction_archive=PredictionArchive(DB,registered_instrument,fetch_market,active,
                                     collect=collect_premarket,saved_snapshot=snapshot_row,aligned=True,
                                     automation=agent_automation.run)
app.include_router(prediction_archive.router())
