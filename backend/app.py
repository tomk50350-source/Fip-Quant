
import contextlib, hashlib, json, os, re, sqlite3, threading, uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Literal
import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from .market import CONFIG, TENCENT_KLINE, parse_csv, tencent_etf, utcnow, yahoo_market
from .quant import study, HORIZONS, VERSION
from .intelligence import build_router

ROOT=Path(__file__).resolve().parents[1]
DB=Path(os.environ.get('FIP_DB',ROOT/'data'/'fip.sqlite3'))
DB.parent.mkdir(parents=True,exist_ok=True)
app=FastAPI(title='FIP Quant Research API',version=VERSION,docs_url='/api/docs',openapi_url='/api/openapi.json',redoc_url=None)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost','testserver'])
pool=ThreadPoolExecutor(max_workers=2,thread_name_prefix='research')
lock=threading.Lock()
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
    CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, symbol TEXT NOT NULL, horizon INTEGER NOT NULL,
      snapshot TEXT NOT NULL, bm TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, kind TEXT NOT NULL, args TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL,
      finished TEXT, summary TEXT, error TEXT);
    CREATE TRIGGER IF NOT EXISTS immutable_runs_update BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT,'immutable run'); END;
    CREATE TRIGGER IF NOT EXISTS immutable_runs_delete BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT,'immutable run'); END;
    ''')
    cx.execute("UPDATE jobs SET status='failed',finished=?,error='服务重启，原任务未完成，请重新运行' WHERE status IN ('queued','running')",(now(),))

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

Symbol=Literal['BILI','600487.SH']
class SyncInput(BaseModel):
    symbol: Symbol
class ResearchInput(SyncInput):
    horizon: Literal[1,3,5,20]
class CsvInput(SyncInput):
    content: str=Field(min_length=10,max_length=3_000_000)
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
def fetch_market(symbol):
    c=CONFIG[symbol]; captured=utcnow()
    url,main=yahoo_market(c['ticker'],c,captured)
    bmu=None; bm=None; benchmark_error=None; bm_basis='vendor_adjusted'
    try: bmu,bm=yahoo_market(c['benchmark'],c,captured)
    except httpx.HTTPStatusError as err: benchmark_error=f'上游 HTTP {err.response.status_code}'
    except (httpx.RequestError, ValueError, KeyError, TypeError, IndexError):
        benchmark_error='连接失败或返回了无法使用的数据'
    if bm is None and symbol=='600487.SH':
        try:
            bm=tencent_etf(c,captured,main[-1][0])
            bmu=TENCENT_KLINE; bm_basis='tencent_forward_adjusted'; benchmark_error=None
        except (httpx.RequestError, httpx.HTTPStatusError, ValueError, KeyError, TypeError, IndexError):
            benchmark_error+='；腾讯行情基准也未能同步'
    with db() as cx:
        save_data(cx,symbol,'primary',url,'vendor_adjusted',main)
        if bm: save_data(cx,symbol,'benchmark',bmu,bm_basis,bm)
    message='已保存日线，历史研究仍须单独运行'
    if benchmark_error:
        message+=f'。基准同步失败（{benchmark_error}），旧基准如有则继续保留。'
    return {'rows':len(main),'last_date':main[-1][0],'benchmark':len(bm or []),
            'benchmark_source':bmu if bm else None,'benchmark_error':benchmark_error,'message':message}
def run_result(symbol,horizon,primary,bm):
    run_id=digest([symbol,horizon,VERSION,primary['hash'],bm['hash'] if bm else ''])[:18]
    with db() as cx:
        old=cx.execute('SELECT id FROM runs WHERE id=?',(run_id,)).fetchone()
    if old: return {'run_id':run_id,'cached':True,'message':'同一数据快照与模型版本，复用原记录'}
    b=json.loads(primary['bars']); bb=json.loads(bm['bars']) if bm else []
    result=study(symbol,b,bb,horizon)
    result['source']=primary['source']; result['basis']=primary['basis']; result['data_hash']=primary['hash']
    result['benchmark_hash']=bm['hash'] if bm else None
    result['benchmark_source']=bm['source'] if bm else None
    result['data_rows']=len(b)
    result['created']=now(); result['run_id']=run_id
    with db() as cx:
        cx.execute('INSERT OR IGNORE INTO runs VALUES(?,?,?,?,?,?,?)',(run_id,symbol,horizon,primary['hash'],bm['hash'] if bm else '',result['created'],canonical(result)))
    return {'run_id':run_id,'cached':False,'message':result['status']}
def worker(j,fn):
    with db() as cx: cx.execute("UPDATE jobs SET status='running' WHERE id=?",(j,))
    try:
        info=fn()
        with db() as cx: cx.execute("UPDATE jobs SET status='done', finished=?, summary=? WHERE id=?",(now(),canonical(info),j))
    except ValueError as e:
        with db() as cx: cx.execute("UPDATE jobs SET status='failed', finished=?, error=? WHERE id=?",(now(),str(e)[:300],j))
    except Exception as e:
        code=e.response.status_code if isinstance(e,httpx.HTTPStatusError) else None
        reason=f'上游 HTTP {code}；旧数据保留，请稍后重试或使用可信 CSV' if code else '数据源连接、格式或计算发生错误；旧数据保留，请检查网络或使用 CSV'
        print(type(e).__name__,j,flush=True)
        with db() as cx: cx.execute("UPDATE jobs SET status='failed', finished=?, error=? WHERE id=?",(now(),reason,j))
def queue(kind,args,fn):
    raw=canonical(args)
    with lock:
        with db() as cx:
            row=cx.execute("SELECT id FROM jobs WHERE kind=? AND args=? AND status IN ('queued','running')",(kind,raw)).fetchone()
            if row: return {'id':row['id'],'reused':True}
            queued=cx.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
            if queued>=7: raise HTTPException(429,'任务过多，请等待正在运行的任务结束')
            j=uuid.uuid4().hex
            cx.execute('INSERT INTO jobs(id,kind,args,status,created) VALUES(?,?,?,?,?)',(j,kind,raw,'queued',now()))
        pool.submit(worker,j,fn)
    return {'id':j,'reused':False}
@app.get('/api/v1/health')
def health():
    return {'ok':True,'version':VERSION,'mode':'research_only','broker':False}
@app.get('/api/v1/instruments')
def instruments():
    with db() as cx:
        out=[]
        for k,c in CONFIG.items():
            v=active(cx,k,'primary'); bar=json.loads(v['bars'])[-1] if v else None
            out.append(dict(symbol=k,name=c['name'],market=c['market'],currency=c['currency'],region=c['region'],last=bar[4] if bar else None,date=bar[0] if bar else None))
        return out
@app.get('/api/v1/market/{symbol}')
def market(symbol:Symbol):
    with db() as cx:
        v=active(cx,symbol,'primary'); bm=active(cx,symbol,'benchmark')
    c=CONFIG[symbol]
    if not v: return dict(symbol=symbol,bars=[],source=None,benchmark=False,config=c)
    rows=json.loads(v.pop('bars'))
    return dict(**v,bars=rows[-260:],row_count=len(rows),benchmark=bool(bm),config=c)
@app.post('/api/v1/jobs/sync',status_code=202)
def sync(req:SyncInput): return queue('sync',req.model_dump(),lambda:fetch_market(req.symbol))
@app.post('/api/v1/import')
def ingest(req:CsvInput):
    try: bars=parse_csv(req.content,CONFIG[req.symbol])
    except ValueError as err: raise HTTPException(422,str(err)) from err
    with db() as cx:
        k=save_data(cx,req.symbol,'primary','本地 CSV · 用户提供','user_supplied_adjusted',bars)
    return {'hash':k,'rows':len(bars),'last_date':bars[-1][0]}
@app.post('/api/v1/backtests',status_code=202)
def backtest(req:ResearchInput):
    with db() as cx:
        primary=active(cx,req.symbol,'primary'); bm=active(cx,req.symbol,'benchmark')
    if not primary: raise HTTPException(409,'没有历史日线。请先同步行情或导入 CSV。')
    return queue('backtest',dict(**req.model_dump(),snapshot=primary['hash'],bm=bm['hash'] if bm else ''),lambda:run_result(req.symbol,req.horizon,primary,bm))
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
def research(symbol:Symbol,horizon:Literal[1,3,5,20] | int): 
    if horizon not in HORIZONS: raise HTTPException(422,'周期只支持 1、3、5、20')
    with db() as cx:
        r=cx.execute('SELECT id,snapshot,bm,result FROM runs WHERE symbol=? AND horizon=? ORDER BY rowid DESC LIMIT 1',(symbol,horizon)).fetchone()
        d=active(cx,symbol,'primary')
        bm=active(cx,symbol,'benchmark')
    result=json.loads(r['result']) if r else None
    return {'result':result,'stale':research_is_stale(r,d,bm,result)}
@app.get('/api/v1/experiments')
def experiments(symbol:Symbol):
    with db() as cx:
        rows=cx.execute('SELECT * FROM runs WHERE symbol=? ORDER BY rowid DESC LIMIT 40',(symbol,)).fetchall()
    out=[]
    for r in rows:
        x=json.loads(r['result']); out.append({k:x[k] for k in ('run_id','created','horizon','version','status','data_hash','windows')})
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

app.include_router(build_router(DB))
