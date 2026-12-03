import React, {useEffect, useRef, useState} from 'react';
import {CalendarClock, ChartNoAxesCombined, Check, ChevronDown, History, RefreshCw} from 'lucide-react';
import {api} from './api';
import type {Instrument} from './watchlist';
import './secondary.css';

const horizons=[1,3,5,20];
const timestamp=(date:string)=>new Date(date).toLocaleString('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const format=(value?:number|null,digits=2)=>value!=null&&Number.isFinite(value)?value.toFixed(digits):'—';
const pct=(value?:number|null,digits=1)=>value!=null&&Number.isFinite(value)?(value*100).toFixed(digits)+'%':'—';
const errorText=(error:unknown)=>error instanceof Error?error.message:'本机服务暂时无法连接。';
type Forecast = {price:number; lo:number; hi:number; version:string; probability:number; price_model?:string; decision_at?:string; shadows?:Record<string,{status:string}>};
type Outcome = {actual_close:number; price_absolute_error:number|null; price_interval_covered:boolean|null; market_hash:string};
const priceSources = {
  baseline: '当时沿用最近收盘价，参考价未使用 AI。',
  without_ai: '当时按常规数据测算，参考价未使用 AI。',
  reviewed_input: '当时的价格模型采用了经过 AI 解读和核对的新闻资料。',
  unconfirmed: '这条档案的资料不足，无法确认 AI 是否参与定价。',
};
type ArchiveRow = {id:string; issued_session:string; horizon:number; target:string; generated_at:string; verified_at?:string; forecast:Forecast; price_ai_source?:keyof typeof priceSources; outcome?:Outcome; shadow_outcomes?:Record<string,unknown>};
type Archive = {items:ArchiveRow[];latest_check?:{checked_at:string; status:string}};
type Metrics = {n:number; mae:number; rmse:number; brier?:number; direction_accuracy:number|null; direction_coverage:number; equivalent_price_mae:number; interval_coverage?:number; interval_width?:number};
type Point = {date:string;actual:number;estimate:number};
type Run = {symbol:string;horizon:number;run_id:string;version:string;mode?:string;created:string;points:Point[];names:Record<string,string>;metrics:Record<string,Metrics|null>;weights:Record<string,number>;
  windows:Record<string,[string,string,number]>; benchmark_quality?:{benchmark_last?:string;aligned_missing:number;lookback20_missing:number};risk_candidate?:{status:string;n:number;interval_coverage:number}};
type RunSummary = Pick<Run,'horizon'|'created'|'mode'|'run_id'|'version'>;
const modes:Record<string,string>={core:'基础回放','no-ai':'无 AI 对照','verified-ai':'AI 辅助对照','market-state':'市场状态研究',reconstructed:'历史重建'};
function Plot({points}:{points:Point[]}) {
  const values=points.slice(-100);
  if(!values.length)return <p className="sr-empty">这次回放没有可绘制的结果。</p>;
  const span=Math.max(.01,...values.flatMap(i=>[Math.abs(i.actual),Math.abs(i.estimate)]))*1.05;
  const x=(i:number)=>65+i*660/Math.max(1,values.length-1),y=(n:number)=>81-n*60/span;
  return <figure className="sr-plot"><figcaption><strong>回放走势</strong><span><i/>实际变化 <i/>参考变化</span></figcaption>
    <svg viewBox="0 0 740 177" role="img" aria-label="最近一百次以内历史回放的实际与参考对数涨跌幅">
      {[1,0,-1].map(n=><g key={n}><line x1={65} x2={725} y1={y(n*span)} y2={y(n*span)} stroke="var(--border)" strokeDasharray={n?'4 5':undefined}/><text x={2} y={y(n*span)+4}>{pct(n*span)}</text></g>)}
      <polyline points={values.map((p,i)=>x(i)+','+y(p.actual)).join(' ')} fill="none" stroke="var(--sr-link)" strokeWidth={2}/>
      <polyline points={values.map((p,i)=>x(i)+','+y(p.estimate)).join(' ')} fill="none" stroke="#42745d" strokeWidth={2.3}/>
      <text x={65} y={170}>{values[0].date}</text><text x={725} y={170} textAnchor="end">{values.at(-1)?.date}</text>
    </svg></figure>;
}
function ArchivePanel({instrument}:{instrument:Instrument}) {
  const [revision,setRevision]=useState(0),[rows,setRows]=useState<Archive|null>(null),[enabled,setEnabled]=useState<boolean|null>(null);
  const [error,setError]=useState(''),[loading,setLoading]=useState(false),[limit,setLimit]=useState(8);
  const symbol=instrument.symbol;
  useEffect(()=>{
    let active=true;const query='?symbol='+encodeURIComponent(symbol);
    setError('');setLoading(true);
    api('/predictions'+query).then(data=>{if(active)setRows(data);}).catch(e=>{if(active)setError(errorText(e));}).finally(()=>{if(active)setLoading(false);});
    api('/predictions/schedule'+query).then(timing=>{if(active)setEnabled(timing.enabled);}).catch(()=>{if(active)setEnabled(null);});
    return ()=>{active=false;};
  },[revision,symbol]);
  const items=rows?.items??[],verified=items.filter(r=>r.outcome);
  const currency=instrument.currency==='USD'?'$':'¥';
  return <section className="sr-card">
    <div className="sr-header"><div className="sr-section-title"><History size={23}/><h2>每日盘前记录</h2></div>
      <button className="secondary" disabled={loading} onClick={()=>setRevision(x=>x+1)}><RefreshCw size={15} className={loading?'spin':''}/>刷新记录</button></div>
    {error&&<p className="sr-message warn" role="alert">{error}</p>}
    {!rows&&!error?<p role="status" className="sr-empty">正在读取盘前记录…</p>:rows&&(
      items.length?<><div className="sr-archive-count"><Check size={17}/>最近 {items.length} 条参考中，{verified.length} 条已核对。</div>
        {items.slice(0,limit).map(row=><details key={row.id} className="sr-archive-row">
          <summary><div><span className="sr-meta">{row.issued_session} 盘前 · {row.horizon} 个交易日</span>
            <strong>{row.target} 的收盘参考</strong></div>
            <span className={'sr-status '+(row.outcome?'ok':'')}>{row.outcome?'已核对':'待核对'}</span><ChevronDown size={17}/></summary>
          <div className="sr-archive-values"><div><span>当时的参考价</span><b>{currency}{format(row.forecast.price)}</b></div>
            <div><span>实际收盘价</span><b>{row.outcome?currency+format(row.outcome.actual_close):'待收盘核对'}</b></div>
            <div><span>两者相差</span><b>{row.outcome?.price_absolute_error!=null?currency+format(row.outcome.price_absolute_error):'—'}</b></div></div>
          <div className="sr-detail-content"><p>{priceSources[row.price_ai_source ?? 'unconfirmed']}</p>
            <p>当时给出的上涨概率为 {pct(row.forecast.probability)}，价格区间为 {currency}{format(row.forecast.lo)} 至 {currency}{format(row.forecast.hi)}。</p>
            {row.outcome&&<p>{row.outcome.price_interval_covered==null?'收盘价格的计算口径有变化，本条未比较价差。':row.outcome.price_interval_covered?'实际收盘价落在当时的区间内。':'实际收盘价落在当时的区间外。'}</p>}
            <details className="sr-disclosure"><summary>查看记录明细 <ChevronDown size={15}/></summary><div>
              <p>生成于 {timestamp(row.generated_at)}{row.verified_at?' · 核对于 '+timestamp(row.verified_at):''}</p>
              {row.forecast.decision_at&&<p>资料截止于 {timestamp(row.forecast.decision_at)}</p>}
              <p>版本 {row.forecast.version} · 价格模型 {row.forecast.price_model??'未记录'}</p>
              {row.outcome?.market_hash&&<p>核验行情指纹 <code>{row.outcome.market_hash}</code></p>}
              {row.forecast.shadows&&<p>对照组核验 {Object.keys(row.shadow_outcomes??{}).length} / {Object.values(row.forecast.shadows).filter(a=>a.status==='recorded').length}</p>}
            </div></details></div></details>)}
        {items.length>limit&&<button className="sr-more" onClick={()=>setLimit(limit+8)}>查看更早的记录 <ChevronDown size={15}/></button>}
      </>:<div className="sr-history-empty"><div className="sr-empty-icon"><CalendarClock size={29} strokeWidth={1.65}/></div>
        <div><h3>还没有盘前记录</h3><p>{enabled===false?'可以到系统设置的高级设置开启这只股票的自动记录。':enabled?'这只股票已开启自动记录。下个交易日请在开盘前保持程序运行。':'保持程序运行并开启自动记录后，系统会在盘前保存当时的判断。'}</p></div></div>)}
    {rows&&<p className="sr-card-foot">开盘前保存参考，目标日收盘 30 分钟后开始核对。{rows.latest_check?'上次检查于 '+timestamp(rows.latest_check.checked_at)+'。':''}</p>}
  </section>;
}
function RunDetail({result,currency}:{result:Run;currency:string}) {
  const score=result.metrics['M04-F'],base=result.metrics.M00;
  return <>{score&&<><dl className="sr-history-stats"><div><dt>回放样本</dt><dd>{score.n}<span> 次</span></dd></div>
      <div><dt>平均参考价偏差</dt><dd>{currency}{format(score.equivalent_price_mae)}</dd></div>
      <div><dt>落在区间内的比例</dt><dd>{pct(score.interval_coverage)}</dd></div></dl>
      {result.windows?.test&&<p className="sr-meta sr-test-window">样本日期 {result.windows.test[0]} 至 {result.windows.test[1]}。偏差按同一价格口径换算。</p>}</>}
    <details className="sr-disclosure sr-analysis-details"><summary>查看回放走势与计算明细 <ChevronDown size={16}/></summary>
      <div className="sr-detail-content"><Plot points={result.points??[]}/>
      <p>简单参照采用“收盘价保持不变”，平均参考价偏差为 {currency}{format(base?.equivalent_price_mae)}。</p>
      <div className="sr-table"><table><caption>各模型对照</caption><thead><tr><th>模型</th><th>样本数</th><th>涨跌幅平均误差</th><th>均方根误差</th><th>方向命中</th><th>方向覆盖</th><th>概率误差（Brier）</th><th>区间覆盖</th><th>平均区间宽度</th></tr></thead>
        <tbody>{Object.entries(result.names).map(([id,name])=>{const m=result.metrics[id];return <tr key={id}><th>{id} · {name}</th><td>{m?.n??'—'}</td><td>{pct(m?.mae,2)}</td><td>{pct(m?.rmse,2)}</td><td>{pct(m?.direction_accuracy)}</td><td>{pct(m?.direction_coverage)}</td><td>{format(m?.brier,4)}</td><td>{pct(m?.interval_coverage)}</td><td>{pct(m?.interval_width,2)}</td></tr>;})}</tbody></table></div>
      <dl className="sr-research-meta">{(['train','cal','test'] as const).map((key,i)=>{const item=result.windows?.[key];return item&&<div key={key}><dt>{['训练期','校准期','独立回放期'][i]}</dt><dd>{item[0]} 至 {item[1]} · {item[2]} 个样本</dd></div>;})}
        <div><dt>组合权重</dt><dd>{Object.entries(result.weights??{}).map(([name,weight])=>name+' '+pct(weight)).join(' / ')||'—'}</dd></div>
        <div><dt>版本与生成时间</dt><dd>{result.version} · {timestamp(result.created)}</dd></div></dl>
      {result.benchmark_quality&&<p>对照指数截至 {result.benchmark_quality.benchmark_last??'未知'}；缺少 {result.benchmark_quality.aligned_missing} 个对应交易日，{result.benchmark_quality.lookback20_missing} 个观察无法计算 20 日特征。</p>}
      {result.risk_candidate?.status==='research_only'&&<p>独立区间试验有 {result.risk_candidate.n} 个样本，覆盖 {pct(result.risk_candidate.interval_coverage)}。</p>}
      </div></details>
  </>;
}
function Replay({symbol,currency,horizon}:{symbol:string;currency:string;horizon:number}) {
  const [error,setError]=useState(''),[record,setRecord]=useState<Run|null>(null),[stale,setStale]=useState(false),[ready,setReady]=useState(false);
  const [working,setWorking]=useState(false),[runs,setRuns]=useState<RunSummary[]>([]),[selected,setSelected]=useState('');
  const alive=useRef(true);
  useEffect(()=>{
    alive.current=true;
    api('/research/'+encodeURIComponent(symbol)+'/'+horizon).then(r=>{if(alive.current){setRecord(r.result);setStale(r.stale);}})
      .catch(e=>{if(alive.current)setError(errorText(e));}).finally(()=>{if(alive.current)setReady(true);});
    api('/experiments?symbol='+encodeURIComponent(symbol)).then(data=>{if(alive.current)setRuns(data);}).catch(e=>{if(alive.current)setError(errorText(e));});
    return ()=>{alive.current=false;};
  },[symbol,horizon]);
  async function run(){
    setWorking(true);setError('');
    try{
      const {id}=await api('/backtests',{symbol,horizon});
      for(let i=0;i<300 && alive.current;i++){
        const job=await api('/jobs/'+id);
        if(!alive.current)return;
        if(job.status==='failed')throw new Error(job.error||'本次回放失败');
        if(job.status==='done'){
          const [next,items]=await Promise.all([api('/research/'+encodeURIComponent(symbol)+'/'+horizon),api('/experiments?symbol='+encodeURIComponent(symbol))]);
          if(alive.current){setRecord(next.result);setStale(next.stale);setRuns(items);setSelected('');}return;
        }
        await new Promise(resolve=>setTimeout(resolve,650));
      }
      if(alive.current)throw new Error('回放仍在后台运行。稍后再打开本页即可查看结果。');
    }catch(e){if(alive.current)setError(errorText(e));}finally{if(alive.current)setWorking(false);}
  }
  async function view(id:string) {
    setWorking(true);setError('');
    try{const data=await api(id?'/experiments/'+encodeURIComponent(id):'/research/'+encodeURIComponent(symbol)+'/'+horizon);
      if(alive.current){setRecord(id?data:data.result);setSelected(id);setStale(!id&&data.stale);}
    }catch(e){if(alive.current)setError(errorText(e));}finally{if(alive.current)setWorking(false);}
  }
  const filtered=runs.filter(row=>row.horizon===horizon);
  return <><div className="sr-replay-action"><p>用以前的行情重做一次判断，再与后来实际发生的结果比较。</p>
    <button className="secondary" disabled={working||!ready} onClick={run}><ChartNoAxesCombined size={16}/>{working?'正在读取或计算…':'运行历史回放'}</button></div>
    {error&&<p className="sr-message warn" role="alert">{error}</p>}
    {!ready?<p className="sr-empty" role="status">正在读取历史回放…</p>:record?<>{stale&&<p className="sr-message warn">本地行情或模型版本已更新。可重新运行回放，查看最新数据的结果。</p>}
      {selected&&<p className="sr-message">正在查看 {timestamp(record.created)} 保存的{modes[record.mode??'core']??'历史实验'}。</p>}
      <RunDetail result={record} currency={currency}/></>:!error&&<p className="sr-empty">这个周期还没有回放结果。</p>}
    {filtered.length>0&&<details className="sr-disclosure sr-analysis-details"><summary>查看已保存的回放 <ChevronDown size={16}/></summary>
      <div className="sr-detail-content"><label>选择回放记录 <select disabled={working||!ready} value={selected} onChange={e=>view(e.target.value)}>
        <option value="">最新基础回放</option>{filtered.map(item=><option key={item.run_id} value={item.run_id}>{timestamp(item.created)} · {modes[item.mode??'core']??item.mode} · {item.version} · {item.run_id.slice(0,8)}</option>)}
      </select></label></div>
    </details>}
  </>;
}
export function HistoryPage({instrument}:{instrument:Instrument}) {
  const [horizon,setHorizon]=useState(1);
  const currency=instrument.currency==='USD'?'$':'¥';
  return <div className="sr-page"><ArchivePanel key={instrument.symbol} instrument={instrument}/>
    <section className="sr-card"><div className="sr-header"><div className="sr-section-title"><ChartNoAxesCombined size={23}/><h2>历史回放</h2></div>
      <label className="sr-horizon">参考周期 <select value={horizon} onChange={e=>setHorizon(Number(e.target.value))}>{horizons.map(h=><option key={h} value={h}>{h} 个交易日</option>)}</select></label></div>
      <Replay key={instrument.symbol+horizon} symbol={instrument.symbol} currency={currency} horizon={horizon}/>
    </section></div>;
}
