
import React,{useEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {CandlestickSeries,HistogramSeries,createChart,CrosshairMode} from 'lightweight-charts';
import {Activity,Archive,ArrowDownRight,ArrowUpRight,ChartNoAxesCombined,ChevronDown,ChevronRight,CircleDot,Database,FlaskConical,Globe2,History,Layers,LineChart,Network,Radio,RefreshCcw,Settings2,ShieldCheck,Upload,WifiOff} from 'lucide-react';
import {api} from './api';
import {GatewaySettings, MarketIntel, newProfile, type Profile} from './intelligence';
import './style.css';
import {AddInstrumentDialog, Watchlist, type Instrument} from './watchlist';
import {DailyForecastPanel, FilingPanel, PersistentGatewaySettings, ResearchWorkbench} from './v04';

const pages=[['预测中心',ChartNoAxesCombined],['市场情报',Radio],['历史验证',History],['模型实验室',FlaskConical],['系统设置',Settings2]] as const;
const modes=[1,3,5,20];
const selectionKey='fip.selectedInstrument';
const fixed=(x:any,n=2)=>typeof x==='number'&&Number.isFinite(x)?x.toFixed(n):'—';
const pct=(x:any,n=2)=>typeof x==='number'&&Number.isFinite(x)?(x*100).toFixed(n)+'%':'—';
const signed=(x:number)=> (x>0?'+':'')+pct(x);
const num=(x:any)=>typeof x==='number'?x.toLocaleString('zh-CN'):'—';
const move=(r:any)=>Math.expm1(r?.return_log||0);
const yen=(currency:string,x:any)=>x==null?'—':(currency==='USD'?'$':'¥')+fixed(x);
const sh=(x:string)=>x?.slice(0,12) || '—';
function Candle({bars,region,limit}:{bars:any[],region:string,limit:number}){
 const host=useRef<HTMLDivElement>(null);
 useEffect(()=>{
  if(!host.current||!bars.length)return;
  const up=region==='CN'?'#fe7978':'#2bd3a1',down=region==='CN'?'#26b98b':'#f08188';
  const chart=createChart(host.current,{autoSize:true,layout:{background:{color:'#111721'},textColor:'#91a0b5',fontSize:11},grid:{vertLines:{color:'#1b2432'},horzLines:{color:'#1b2432'}},rightPriceScale:{borderColor:'#252f3e'},timeScale:{borderColor:'#252f3e',rightOffset:3},crosshair:{mode:CrosshairMode.Normal},localization:{locale:'zh-CN'}});
  const vol=chart.addSeries(HistogramSeries,{priceScaleId:'',priceFormat:{type:'volume'},lastValueVisible:false,priceLineVisible:false});
  vol.priceScale().applyOptions({scaleMargins:{top:.82,bottom:0}});
  const series=chart.addSeries(CandlestickSeries,{upColor:up,downColor:down,borderVisible:false,wickUpColor:up,wickDownColor:down,priceLineColor:'#727ffa'});
  const data=bars.slice(-limit);
  series.setData(data.map(([time,open,high,low,close])=>({time,open,high,low,close})));
  vol.setData(data.map(([time,open,,,close,value])=>({time,value,color:(close>=open?up:down)+'56'})));
  chart.timeScale().fitContent();
  return ()=>chart.remove();
 },[bars,region,limit]);
 return bars.length?<div className="candle" ref={host} aria-label="真实历史日线的 K 线和成交量"/>:<div className="emptyChart"><LineChart size={26}/><strong>等待日线数据</strong><span>同步公开行情，或导入自己的 CSV。</span></div>
}
function BackLines({points=[]}:{points:any[]}){
 if(!points.length)return <div className="emptyChart"><History size={26}/><strong>还没有样本外结果</strong><span>运行回测后显示实际收益与模型曲线。</span></div>;
 const ps=points.slice(-100);
 const mx=Math.max(.01,...ps.flatMap(p=>[Math.abs(p.actual),Math.abs(p.estimate)]))*1.09;
 const x=(i:number)=>60+i*(795/Math.max(1,ps.length-1)),y=(v:number)=>126-v*97/mx;
 return <div className="backchart"><svg viewBox="0 0 900 270" role="img" aria-label="留出样本真实与估计复权收益率">
 {[1,.5,0,-.5,-1].map(n=><g key={n}><line x1="60" x2="870" y1={y(n*mx)} y2={y(n*mx)} stroke="#273144" strokeDasharray={n?'3 5':undefined}/><text x="5" y={y(n*mx)+4}>{pct(n*mx,1)}</text></g>)}
 <polyline points={ps.map((p,i)=>x(i)+','+y(p.actual)).join(' ')} fill="none" stroke="#859afb" strokeWidth="1.8"/>
 <polyline points={ps.map((p,i)=>x(i)+','+y(p.estimate)).join(' ')} fill="none" stroke="#54daba" strokeWidth="2"/>
 <text x="60" y="253">{ps[0].date}</text><text x="770" y="253">{ps.at(-1).date}</text></svg></div>
}
const signalStub=[['基本面','缺少点时财报'],['量价因子','动量、波动、成交量'],['事件驱动','缺少历史事件'],['宏观政策','同市场指数对照'],['数学统计','Elastic Net、Logistic'],['机器学习','梯度提升树']];
function App(){
 const [page,setPage]=useState(location.pathname==='/intel'?1:0),[h,setH]=useState(1),[range,setRange]=useState(90);
 const [selected,setSelected]=useState(()=>{try{return localStorage.getItem(selectionKey);}catch{return null;}});
 const [adding,setAdding]=useState(false);
 const [profiles,setProfiles]=useState([newProfile(1)]);
 const nextProfile=useRef(2);
 const [data,setData]=useState<any>(null),[research,setResearch]=useState<any>(null),[list,setList]=useState<Instrument[]>([]),[runs,setRuns]=useState<any[]>([]);
 const [error,setError]=useState(''),[busy,setBusy]=useState(''),[notice,setNotice]=useState(''),[tick,setTick]=useState(0);
 const [view,setView]=useState<any>(null);
 const file=useRef<HTMLInputElement>(null);
 const m=list.find(item=>item.symbol===selected)??list[0];
 const symbol=m?.symbol;
 const r=research&&research.symbol===symbol&&research.horizon===h?research:null;
 const d=data&&data.symbol===symbol?data:null;
 const current=view&&view.symbol===symbol&&view.horizon===h?view:r;
 const s=current?.snapshot;
 const bars=d?.bars||[];
 const last=bars.at(-1), prior=bars.at(-2);
 const delta=last&&prior?last[4]/prior[4]-1:null;
 const f=current?.metrics?.['M04-F'], base=current?.metrics?.M00;
 useEffect(()=>{let active=true;
  api('/instruments').then(x=>active&&setList(x)).catch(e=>active&&setError(e.message));
  return()=>{active=false};
 },[tick]);
 useEffect(()=>{if(!symbol)return;let active=true;
  Promise.all([api('/market/'+symbol),api('/research/'+symbol+'/'+h),api('/experiments?symbol='+symbol)])
   .then(([d,r,a])=>{if(active){setData(d);setResearch(r.result?{...r.result,stale:r.stale}:null);setRuns(a);}})
   .catch(e=>active&&setError(e.message));
  return()=>{active=false};
 },[symbol,h,tick]);
 function select(t:string){
  setError('');setNotice('');
  if(t!==symbol){setView(null);setRuns([]);}
  setSelected(t);
  try{localStorage.setItem(selectionKey,t);}catch{/* Selection still works with browser storage disabled. */}
 }
 function addInstrument(item:Instrument){
  setList(items=>items.some(existing=>existing.symbol===item.symbol)?items:[...items,item]);
  select(item.symbol);setAdding(false);setTick(t=>t+1);setNotice('已添加 '+item.name);
 }
 function updateProfile(profile:Profile){setProfiles(items=>items.map(item=>item.id===profile.id?profile:item));}
 function addProfile(){
  const profile=newProfile(nextProfile.current++);
  setProfiles(items=>[...items,profile]);
  return profile.id;
 }
 function removeProfile(id:number){setProfiles(items=>items.length>1?items.filter(item=>item.id!==id):items);}
 async function action(kind:'sync'|'backtest'){
  setError('');setNotice('');setBusy(kind);
  try{
   const {id}=await api(kind==='sync'?'/jobs/sync':'/backtests',kind==='sync'?{symbol}:{symbol,horizon:h});
   for(let i=0;i<180;i++){
    const v=await api('/jobs/'+id);
    if(v.status==='failed')throw new Error(v.error);
    if(v.status==='done'){setView(null);setNotice(v.summary?.message||'任务已完成');setTick(t=>t+1);return;}
    await new Promise(r=>setTimeout(r,650));
   }
   throw new Error('任务仍在后台，请刷新检查运行结果。');
  }catch(e:any){setError(e.message)}finally{setBusy('')}
 }
 async function ingest(f?:File){
  if(!f)return;
  setError('');setNotice('');setBusy('import');
  try{if(f.size>3_000_000)throw new Error('CSV 最大 3 MB');
   const out=await api('/import',{symbol,content:await f.text()});
   setView(null);setTick(t=>t+1);setNotice('已导入 '+out.rows+' 条日线 · 截至 '+out.last_date);
  }catch(e:any){setError(e.message)}finally{setBusy('');if(file.current)file.current.value=''}
 }
 const buttons=<><button className="ghost" disabled={!!busy} onClick={()=>action('sync')}><RefreshCcw size={15} className={busy==='sync'?'spin':''}/> {busy==='sync'?'同步中':'同步行情'}</button><button className="primary" disabled={!!busy} onClick={()=>action('backtest')}><Activity size={17} className={busy==='backtest'?'pulse':''}/> {busy==='backtest'?'回测中':'运行回测'}</button></>;
 const span=(n:number)=>n+' 日';
 function changeH(n:number){setError('');setNotice('');setView(null);setH(n);}
 function horizon(){return <div className="seg" aria-label="研究周期">{modes.map(n=><button key={n} aria-pressed={n===h} disabled={!!busy} onClick={()=>changeH(n)}>{span(n)}</button>)}</div>}
 if(!m) return <main className="content"><h1>FIP Quant</h1>{error?<><p role="alert">{error}</p><button className="ghost" onClick={()=>{setError('');setTick(t=>t+1)}}>重新读取</button></>:<p role="status">读取关注标的…</p>}</main>;
 const publicLinks=[
  ['公司公告与财报查询',m.news,symbol==='BILI'?'Bilibili 投资者关系':symbol==='600487.SH'?'上海证券交易所':m.region==='CN'?'巨潮资讯':'SEC EDGAR'],
  ...(symbol==='BILI'?[['披露索引','https://www.sec.gov/edgar/browse/?CIK=1723690','SEC EDGAR']]:symbol==='600487.SH'?[['披露索引','https://www.cninfo.com.cn/','巨潮资讯']]:[]),
  m.region==='CN'?['政策与宏观','https://sousuo.www.gov.cn/zcwjk/','国务院政策文件库']:['政策与宏观','https://www.federalreserve.gov/newsevents.htm','美联储'],
 ];
 const feel=delta===null?'':delta>=0?(m.region==='CN'?'riseCN':'gain'):(m.region==='CN'?'gain':'riseCN');
 return <div className="app">
 <aside className="sidebar">
  <div className="brand"><div className="logo"><Activity size={23}/></div><div><b>FIP Quant</b><span>RESEARCH TERMINAL</span></div><em>2.0</em></div>
  <div className="section-label">工作空间</div>
  <nav>{pages.map(([label,Icon],i)=><button key={label} className={page===i?'selected':''} aria-current={page===i?'page':undefined} onClick={()=>{setPage(i);setError('');setNotice('')}}><Icon size={17}/><span>{label}</span>{page===i&&<ChevronRight size={14} className="chev"/>}</button>)}</nav>
  <Watchlist items={list} selected={symbol} select={select} add={()=>setAdding(true)} disabled={!!busy}/>
  <div className="sideFoot"><div className="statusDot"/> <div><b>本地研究模式</b><small>不连接证券账户</small></div><ShieldCheck size={16}/></div>
 </aside>
 <main>
  <header className="top"><div className="crumb"><span>研究工作台</span><ChevronRight size={13}/><strong>{pages[page][0]}</strong></div><div className="topRight"><span className="status"><i/> 本机后端</span><span className="tag">历史数据 · 非实时</span></div></header>
  <div className="content">
   {page===0?<div className="hero"><div><div className="eyebrow"><Globe2 size={15}/> {m.market} <span> / </span> {m.currency} <span> / </span> {symbol}</div><h1>{m.name}<span>{symbol}</span></h1><p>{last?'日线截至 '+last[0]+' · 收盘后数据':'先同步或导入日线，再开始研究。'}</p></div><div className="actions">{buttons}</div></div>:
    <div className="hero"><div><div className="eyebrow"><CircleDot size={14}/> {m.name} <span> / </span> {symbol}</div><h1>{pages[page][0]}</h1><p>{['','按来源追查公告，不把标题自动当成交易信号。','只比较模型没提前见过的交易结果。','看模型为什么被纳入、停用或退回基准。','离线数据、导入和本机服务。'][page]}</p></div><div className="actions">{page===2||page===3?buttons:null}</div></div>}
   {(notice||error)&&<div role={error?'alert':'status'} className={'toast '+(error?'bad':'')}>{error||notice}<button aria-label="关闭提示" onClick={()=>{setError('');setNotice('')}}>×</button></div>}
   {current?.stale&&(page===0||page===2||page===3)&&<div className="toast bad">数据或模型版本已更新。当前展示旧快照，可重新运行回测。</div>}
   {page===0&&<>
    <div className="strip"><div className="label"><span className="dot violet"/> 预测视图 <span className="muted"> / 研究参考</span></div>{horizon()}</div>
    <div className="kpis">
     <Kpi label="最近收盘" val={yen(m.currency,last?.[4])} foot={delta===null?'等待行情':<span className={feel}>{delta>=0?<ArrowUpRight size={12}/>:<ArrowDownRight size={12}/>} {signed(delta)} <span className="muted">较前收</span></span>} icon={CircleDot}/>
     <Kpi label="模型参考价" val={yen(m.currency,s?.price)} foot={s?'目标交易日 '+s.target:'运行回测后计算'} icon={ChartNoAxesCombined} accent/>
     <Kpi label="上涨概率" val={pct(s?.probability,1)} foot={s?.probability_gate&&s.probability_gate.status!=='active'?'已降级至历史基率':s?'训练基率 '+pct(s.baseline_probability,1):'等待回测'} icon={Activity}/>
     <Kpi label="80% 名义区间" val={s?fixed(s.lo)+' – '+fixed(s.hi):'—'} foot={f?'留出实测覆盖 '+pct(f.interval_coverage,1):'基于历史误差校准'} icon={Layers} compact/>
    </div>
    <div className="two">
     <section className="panel price"><div className="panelTop"><div><h2>价格与成交量</h2><small>{last?'原始日线 · '+m.currency:'历史日线'}</small></div><div className="seg mini">{[30,90,180].map(k=><button key={k} aria-pressed={k===range} onClick={()=>setRange(k)}>{k}日</button>)}</div></div><Candle bars={bars} region={m.region} limit={range}/><div className="panelFoot">{d?.row_count?num(d.row_count)+' 条日线 · '+(d.benchmark?'有同市场指数':'没有指数数据'):'未载入数据'} <span>查看并核对来源：<button className="linkBtn" onClick={()=>setPage(4)}>数据设置</button></span></div></section>
     <section className="panel signals"><div className="panelTop"><div><h2>六引擎面板</h2><small>{current?.status||'按数据覆盖显示状态'}</small></div><Network size={18}/></div>
      {(current?.signals||signalStub.map(([name,method],i)=>({id:i,name,state:'未运行',method}))).map((q:any)=><details key={q.id}><summary><span className={'dot '+(q.state==='已计算'?'teal':q.state==='部分覆盖'?'violet':'gray')}/><b>{q.name}</b><small>{q.state}</small><ChevronDown size={13}/></summary><p>{q.method}</p></details>)}
      <button className="panelLink" onClick={()=>setPage(3)}>查看模型与权重 <ChevronRight size={14}/></button>
     </section>
    </div>
    <div className="note"><ShieldCheck size={16}/><span>{s?'依据 '+s.as_of+' 收盘快照。'+current.label+'。':'研究结果不是实时预测或买卖建议。尚未运行的模型不显示分数。'}</span></div>
   </>}
   {page===1&&<>
    <FilingPanel key={symbol} symbol={m.symbol}/>
    <MarketIntel key={symbol} symbol={m.symbol} profiles={profiles} openSettings={()=>setPage(4)}/>
    <section className="panel stand"><div className="panelTop"><div><h2>公开来源入口</h2></div><Radio size={19}/></div>
     {publicLinks.map(([name,url,source])=><a key={name} className="sourceRow" href={url} target="_blank" rel="noreferrer"><Radio size={17}/><b>{name}</b><span>{source}</span><ArrowUpRight size={16}/></a>)}
    </section>
   </>}
   {page===2&&<><div className="strip"><div className="label"><span className="dot violet"/> 样本外回测 {view&&<span className="tag">研究快照 {sh(view.run_id)}</span>}</div>{horizon()}</div>
    <div className="kpis">
     <Kpi label="留出样本" val={num(f?.n)} foot={current?.windows?.test?.slice(0,2).join(' 至 ')||'按时间划分'} icon={Database}/>
     <Kpi label="模型 MAE" val={pct(f?.mae)} foot={'随机游走 '+pct(base?.mae)} icon={Activity} accent/>
     <Kpi label="Brier 分数" val={fixed(f?.brier,4)} foot={'历史基率 '+fixed(base?.brier,4)} icon={CircleDot}/>
     <Kpi label="区间实际覆盖" val={pct(f?.interval_coverage,1)} foot="名义 80% · 以实测为准" icon={Layers}/>
    </div>
    <section className="panel stand"><div className="panelTop"><div><h2>估计 vs. 实际</h2><small>最近 100 个留出观察 · 复权对数收益</small></div><div className="legend"><span>实际</span><span>模型</span></div></div><BackLines points={current?.points}/></section>
    {current&&<section className="panel stand"><div className="panelTop"><div><h2>对照模型</h2><small>{current.status} · 区间宽度按复权对数收益计</small></div></div><div className="tableWrap"><table><thead><tr><th>模型</th><th>观察</th><th>MAE</th><th>RMSE</th><th>方向命中</th><th>方向覆盖</th><th>Brier</th><th>区间覆盖</th><th>平均区间宽度</th></tr></thead><tbody>{Object.entries(current.names).map(([k,v]:any)=>{const q=current.metrics[k];return <tr key={k}><td><code>{k}</code> {v}</td><td>{num(q?.n)}</td><td>{pct(q?.mae)}</td><td>{pct(q?.rmse)}</td><td>{pct(q?.direction_accuracy,1)}</td><td>{pct(q?.direction_coverage,1)}</td><td>{fixed(q?.brier,4)}</td><td>{pct(q?.interval_coverage,1)}</td><td>{pct(q?.interval_width,2)}</td></tr>})}</tbody></table></div></section>}
    {current?.risk_candidate?.status==='research_only'&&<div className="note">GARCH 独立候选区间 · 样本 {current.risk_candidate.n} · 覆盖 {pct(current.risk_candidate.interval_coverage,1)} · 平均宽度 {pct(current.risk_candidate.interval_width,2)}</div>}
    {current?.benchmark_quality&&<div className="note">基准最新 {current.benchmark_quality.benchmark_last??'未取得'} · 对齐日缺口 {current.benchmark_quality.aligned_missing} · 20 日特征不可用 {current.benchmark_quality.lookback20_missing}</div>}
    <DailyForecastPanel key={symbol} symbol={m.symbol}/>
   </>}
   {page===3&&<><div className="strip"><div className="label"><span className="dot violet"/> 可复现研究快照</div>{horizon()}</div>
    <div className="two equal">
     <section className="panel stand"><div className="panelTop"><div><h2>时间切分</h2><small>先训练、再校准、最后留出</small></div><FlaskConical size={18}/></div>
      {(['train','cal','test'] as const).map((k,i)=>{const a=r?.windows?.[k];return <div className="quality" key={k}><span className="sampleIndex">0{i+1}</span><div><b>{['初始训练','权重与概率校准','滚动样本外验证'][i]}</b><small>{a?a[0]+' 至 '+a[1]:'运行后显示日期'}</small></div><span>{num(a?.[2])}</span></div>})}
      <div className="panelFoot">{r?.guard||'不使用未来标签来预测过去。'}</div>
     </section>
     <section className="panel stand"><div className="panelTop"><div><h2>融合权重</h2><small>候选须在校准期比基准好至少 1%</small></div><Layers size={18}/></div>
      {r?Object.entries(r.weights).map(([k,v]:any)=><div className="weight" key={k}><div><span><code>{k}</code> {r.names[k]}</span><b>{pct(v,1)}</b></div><progress value={v} max="1"/></div>):<div className="emptySmall">尚无研究结果</div>}
      <div className="panelFoot">留出改善不等于正式发布；本轮没有自动晋升。</div>
     </section>
    </div>
    <ResearchWorkbench key={symbol} symbol={m.symbol} horizon={h} onCompleted={()=>setTick(t=>t+1)}/>
    <section className="panel stand"><div className="panelTop"><div><h2>运行记录</h2><small>结果与原始快照指纹持久保存；相同输入复用记录</small></div><Archive size={17}/></div>
    {runs.length?<div className="tableWrap"><table><thead><tr><th>快照</th><th>周期</th><th>对照</th><th>结果</th><th>生成时间 UTC</th><th>版本</th></tr></thead><tbody>{runs.map(q=><tr key={q.run_id}><td><button className="linkBtn" onClick={async()=>{try{const item=await api('/experiments/'+q.run_id);setH(q.horizon);setView(item);setPage(2)}catch(e:any){setError(e.message)}}}>{sh(q.run_id)}</button></td><td>{q.horizon} 日</td><td>{q.mode==='verified-ai'?'经审核 AI':q.mode==='no-ai'?'无 AI 候选':'核心'}</td><td>{q.status}</td><td>{q.created.replace('T',' ').slice(0,19)}</td><td>{q.version}</td></tr>)}</tbody></table></div>:<div className="emptySmall">运行后会出现可追溯的记录。</div>}
    </section>
   </>}
   {page===4&&<><div className="two equal"><section className="panel stand"><div className="panelTop"><div><h2>行情与本地导入</h2><small>{m.name} · {symbol}</small></div><Database size={18}/></div>
     <div className="settingContent"><dl><dt>数据来源</dt><dd>{d?.source?.startsWith('https:')?<a href={d.source} target="_blank" rel="noreferrer">Yahoo Finance 日线 <ArrowUpRight size={12}/></a>:d?.source||'未同步'}</dd><dt>截止交易日</dt><dd>{last?.[0]||'—'}</dd><dt>总记录</dt><dd>{num(d?.row_count)}</dd><dt>快照指纹</dt><dd><code>{sh(d?.hash)}</code></dd></dl>
     <input type="file" ref={file} accept=".csv,text/csv" hidden onChange={e=>ingest(e.target.files?.[0])}/>
     <div className="actions left"><button className="ghost" disabled={!!busy} onClick={()=>action('sync')}><RefreshCcw size={15}/>同步行情</button><button className="primary" disabled={!!busy} onClick={()=>file.current?.click()}><Upload size={15}/>导入 CSV</button></div>
     <p>UTF-8 表头：<code>date, open, high, low, close, volume, adj_close</code>。已完成的交易日、来源一致、无重复。同步行动不会覆盖旧研究记录。</p></div>
    </section>
    <section className="panel stand"><div className="panelTop"><div><h2>本机运行边界</h2><small>仅研究，不连接实盘交易账户</small></div><Settings2 size={18}/></div><div className="settingContent">
     <dl><dt>数学计算</dt><dd>本地 CPU · 使用保存的行情</dd><dt>研究数据</dt><dd>SQLite 快照 · 支持离线回测</dd><dt>情报同步</dt><dd>在市场情报页手动同步</dd><dt>后端接口</dt><dd><a href="/api/docs" target="_blank" rel="noreferrer">OpenAPI <ArrowUpRight size={12}/></a></dd></dl><p>源站失败会保留已保存的日线，或可导入自己的可信 CSV。历史模拟不代表真实成交，不校准交易策略收益。</p></div>
    </section></div><DailyForecastPanel key={symbol} symbol={m.symbol} settings/><PersistentGatewaySettings symbol={m.symbol}/>
    <details className="v04Legacy"><summary>使用临时 API 连接</summary><GatewaySettings profiles={profiles} update={updateProfile} add={addProfile} remove={removeProfile}/></details></>}
   <footer><span>FIP QUANT 2.0 / RESEARCH CORE</span><span>历史回放 · 不构成投资建议</span></footer>
  </div>
 </main>
 {adding&&<AddInstrumentDialog onAdd={addInstrument} onDismiss={()=>setAdding(false)}/>}
 </div>
}
function Kpi({label,val,foot,icon:Icon,accent,compact}:any){
 return <section className={'kpi '+(accent?'accent':'')}><div><span>{label}</span><Icon size={16}/></div><strong className={compact?'compact':''}>{val}</strong><small>{foot}</small></section>
}
createRoot(document.getElementById('root')!).render(<App/>);

