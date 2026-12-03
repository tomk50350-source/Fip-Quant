import React, {useEffect, useState} from 'react';
import {ArrowUpRight, BookOpen, CalendarDays, ChevronDown, Newspaper, RefreshCw, SlidersHorizontal} from 'lucide-react';
import {api} from './api';
import type {Instrument} from './watchlist';
import './secondary.css';

const sections = [
  {id: 'news', title: '最近新闻'},
  {id: 'filing', title: '财报与公告'},
  {id: 'policy', title: '政策动态'},
] as const;
type Category = typeof sections[number]['id'];
const newsScopes = [
  {id:'all', label:'全部来源'}, {id:'domestic', label:'国内渠道'}, {id:'overseas', label:'海外渠道'},
  {id:'english', label:'英文收录渠道'}, {id:'media', label:'已识别海外媒体'},
] as const;
type Scope = typeof newsScopes[number]['id'];
const sources: Record<string, string> = {
  'google-en': 'Google 新闻 · 英文', 'google-zh': 'Google 新闻 · 中文', 'google-filings': 'Google 公告索引',
  'yahoo-finance-en': 'Yahoo 财经 · 英文',
  'google-policy-cn': 'Google 政策索引', 'sec-edgar': '美国证监会', fed: '美联储', gdelt: 'GDELT',
  'eastmoney-news': '东方财富', cninfo: '巨潮资讯', 'gov-cn': '中国政府网', 'nppa-cn': '国家新闻出版署',
  'sina-news': '新浪财经', 'bilibili-ir': '哔哩哔哩投资者关系', 'bilibili-ir-index': '哔哩哔哩财报目录',
  'cninfo-pdf': '巨潮资讯', 'cninfo-index': '巨潮资讯公告目录', 'sec-edgar-exhibit': '美国证监会附件', 'sec-edgar-index': '美国证监会目录',
};
const fieldNames: Record<string, string> = {
  revenue: '营业收入', gross_profit: '毛利润', gross_margin: '毛利率', net_income: '净利润', net_income_parent: '归母净利润',
  net_income_ex_items: '扣非净利润', operating_cash_flow: '经营现金流', advertising_revenue: '广告收入', games_revenue: '游戏收入',
  vas_revenue: '增值服务收入', daily_active_users: '日活跃用户',
};
type NewsItem = {
  id: string; source: string; title: string; summary: string; url: string; published_at: string | null;
  captured_at: string; time_basis: string; reported_date?: string; source_links?: {source: string; url: string}[];
  origin?: {publisher: string|null; media: string|null; platform:boolean; host: string|null; basis: 'feed'|'link'|'title'|null};
};
type NewsPage = {items:NewsItem[]; counts:Record<Scope,number>; has_more:boolean; cutoff:string};
type Metric = {metric: string; value: number; unit: string; basis: string; evidence: string};
type Filing = {id: string; provider: string; title: string; period: string; reported_date?: string; observed_at: string; metrics: Metric[]; url: string; body: string};
type Receipt = {source: string; status: 'ok' | 'failed' | 'skipped'; reason?: string; http_status?: number; received?:number; relevant?:number; inserted?: number; retry_at?: string};
type SourceStatus = {source:string; category:Category; collected_at:string|null; attempts:Receipt[]};
type Interpretation = {agent: string; id:string; based_on?:string; event_id: string; result: {reasoning?: string; verdict?: string; reason?: string; evidence: string}};
const dayTime = (value: string) => new Date(value).toLocaleString('zh-CN', {year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const errorText = (error: unknown) => error instanceof Error ? error.message : '本机服务暂时无法连接。';
const sourceName = (source: string) => sources[source] ?? source;

function metricValue({value,unit}:Metric) {
  if (unit==='ratio') return (value*100).toFixed(1)+'%';
  if (unit==='CNY' || unit==='USD') {
    const currency=unit==='CNY'?'元':'美元';
    return Math.abs(value)>=1e8 ? (value/1e8).toLocaleString('zh-CN',{maximumFractionDigits:2})+' 亿'+currency
      : value.toLocaleString('zh-CN',{maximumFractionDigits:2})+' '+currency;
  }
  return value.toLocaleString('zh-CN')+' '+(unit==='users'?'人':unit);
}
function dateLabel(item: NewsItem) {
  if (item.reported_date) return '披露于 '+item.reported_date;
  const prefix = ({publisher_reported:'发布于',official_acceptance:'披露于',provider_reported:'来源标注',provider_seen:'索引收录'} as Record<string,string>)[item.time_basis];
  return item.published_at ? (prefix??'来源标注')+' '+dayTime(item.published_at) : '采集于 '+dayTime(item.captured_at);
}
function receiptText(item:Receipt) {
  if (item.status==='ok') {
    if (item.received===0) return '来源返回 0 条记录';
    const counts=[item.received!=null?'读取 '+item.received+' 条':'',item.relevant!=null?'相关 '+item.relevant+' 条':'',item.inserted!=null?'新增 '+item.inserted+' 条':''];
    return counts.filter(Boolean).join('，')||'已读取';
  }
  if (item.http_status===429 || /rate (limit|backoff)/i.test(item.reason??'')) return '来源限流'+(item.http_status?'（HTTP '+item.http_status+'）':'')+(item.retry_at?'，可在 '+dayTime(item.retry_at)+' 后重试':'');
  if (item.reason?.includes('FIP_SEC_CONTACT')) return '缺少 SEC 联系邮箱，已跳过';
  if (item.http_status===200 && item.reason==='Invalid source response format') return 'HTTP 200，返回内容格式无法解析';
  if (item.http_status===200 && item.reason==='Invalid or unavailable upstream response') return 'HTTP 200，未取得可用记录';
  if (item.reason?.toLowerCase().includes('timeout')) return '连接超时';
  if (item.http_status) return '来源暂时无法读取（HTTP '+item.http_status+'）';
  return item.status==='skipped'?'本轮已跳过':'暂时无法读取';
}
function SourceUpdates({symbol,category,cutoff,revision}:{symbol:string;category:Category;cutoff:string;revision:number}) {
  const [records,setRecords]=useState<SourceStatus[]|null>(null),[error,setError]=useState('');
  useEffect(()=>{
    let active=true;setError('');setRecords(null);
    const params=new URLSearchParams({symbol});
    if(cutoff)params.set('cutoff',new Date(cutoff).toISOString());
    api('/intel/source-status?'+params).then(data=>{if(active)setRecords(data);}).catch(e=>{if(active)setError(errorText(e));});
    return ()=>{active=false;};
  },[symbol,cutoff,revision]);
  return <details className="sr-disclosure sr-receipt"><summary>查看各渠道最近更新结果 <ChevronDown size={15}/></summary>
    {error?<p role="alert">{error}</p>:!records?<p role="status">正在读取更新记录…</p>:
      <ul>{records.filter(row=>row.category===category).map(row=><li key={row.source}><strong>{sourceName(row.source)}</strong>
        {row.collected_at&&<time dateTime={row.collected_at}>{dayTime(row.collected_at)}</time>}
        {row.attempts.length?row.attempts.map((attempt,i)=><span key={i}>{receiptText(attempt)}</span>):<span>还没有采集记录</span>}</li>)}</ul>}
  </details>;
}
function EventDetail({item,symbol,historical,saved}:{item:NewsItem;symbol:string;historical:boolean;saved:Interpretation[]}) {
  const [consent,setConsent]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [replies,setReplies]=useState<Interpretation[]>([]);
  const results=[...replies,...saved].filter(row=>row.event_id===item.id);
  const analysis=results.find(row=>row.agent==='intelligence');
  const audit=analysis && results.find(row=>row.agent==='audit' && row.based_on===analysis.id);
  async function request(agent:'intelligence'|'audit'){
    if(!consent||busy||historical) return;
    setBusy(true);setConsent(false);setError('');
    try{
      const result=await api('/agents/run',{symbol,event_id:item.id,agent,consent:true});
      setReplies(old=>[result,...old]);
    }catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  return <details className="sr-disclosure sr-event-detail">
    <summary>来源与解读 <ChevronDown size={15}/></summary>
    <div className="sr-detail-content">
      <p>首次采集于 {dayTime(item.captured_at)}</p>
      {!!item.source_links?.length && <div className="sr-source-links">{item.source_links.map(link=>
        <a href={link.url} target="_blank" rel="noreferrer" key={link.source+link.url}>{sourceName(link.source)} <ArrowUpRight size={14}/></a>)}</div>}
      {!historical && <>
        {analysis && <div className="sr-excerpt"><strong>已保存的解读</strong><p>{analysis.result.reasoning}</p><p>原文摘录「{analysis.result.evidence}」</p></div>}
        {audit && <p>核对结果 · {({supported:'原文支持这条解读',contradicted:'解读与原文不符',unverified:'证据不足'} as Record<string,string>)[audit.result.verdict??'']??'已核对'}。{audit.result.reason}</p>}
        <label className="sr-consent"><input type="checkbox" checked={consent} disabled={busy} onChange={e=>setConsent(e.target.checked)}/>同意将这条资料发给已设置的 AI 服务，本次可能收费</label>
        <div className="sr-inline"><button className="secondary" disabled={!consent||busy} onClick={()=>request('intelligence')}>解读这条资讯</button>
          {analysis&&<button className="secondary" disabled={!consent||busy} onClick={()=>request('audit')}>核对解读</button>}
        </div>
        {busy&&<p role="status">正在等待服务回复…</p>}{error&&<p role="alert">{error}</p>}
      </>}
    </div>
  </details>;
}
function Article({item,symbol,historical,saved}:{item:NewsItem;symbol:string;historical:boolean;saved:Interpretation[]}) {
  const origin=item.origin;
  const credit=origin?.basis==='title'?'标题署名':origin?.basis==='link'?'链接指向':'来源标注';
  const publisher=origin?.media||(origin?.basis==='link'?origin.host:origin?.publisher);
  return <article>
    <div className="sr-meta">{sourceName(item.source)}{publisher&&' · '+credit+' '+publisher+(origin?.platform?'（财经平台）':'')} <span>·</span> {dateLabel(item)}</div>
    <h3><a href={item.url} target="_blank" rel="noreferrer">{item.title} <ArrowUpRight size={16}/></a></h3>
    {item.summary&&item.summary!==item.title&&<p>{item.summary}</p>}
    <EventDetail item={item} symbol={symbol} historical={historical} saved={saved}/>
  </article>;
}
function NewsResults({symbol,cutoff,scope,changeScope,saved}:{symbol:string;cutoff:string;scope:Scope;changeScope:(s:Scope)=>void;saved:Interpretation[]}) {
  const [page,setPage]=useState<NewsPage|null>(null),[more,setMore]=useState(false),[error,setError]=useState('');
  const [retry,setRetry]=useState(0);
  useEffect(()=>{
    const params=new URLSearchParams({symbol,scope,limit:'6'});
    if(cutoff)params.set('cutoff',new Date(cutoff).toISOString());
    let active=true;setError('');
    api('/intel/news?'+params).then(data=>{if(active)setPage(data);}).catch(e=>{if(active)setError(errorText(e));});
    return ()=>{active=false;};
  },[symbol,scope,cutoff,retry]);
  async function loadMore() {
    if(!page||more) return;
    setMore(true);setError('');
    const params=new URLSearchParams({symbol,scope,limit:'12',offset:String(page.items.length),cutoff:page.cutoff});
    try {
      const result:NewsPage=await api('/intel/news?'+params);
      setPage({...result,items:[...page.items,...result.items]});
    }catch(e){setError(errorText(e));}finally{setMore(false);}
  }
  return <><div className="sr-news-scope"><label>新闻来源 <select value={scope} onChange={e=>changeScope(e.target.value as Scope)}>
    {newsScopes.map(({id,label})=><option key={id} value={id}>{label}{page?'（'+page.counts[id]+'）':''}</option>)}</select></label>
    {page&&scope==='all'&&page.counts.overseas>0&&<button className="sr-text-button" onClick={()=>changeScope('overseas')}>查看 {page.counts.overseas} 条海外渠道新闻 <ArrowUpRight size={15}/></button>}
  </div>
    {scope==='overseas'&&<p className="sr-scope-note">来自 Google 新闻、Yahoo 财经和 GDELT 等海外渠道，其中也可能有中文媒体的报道。</p>}
    {scope==='english'&&<p className="sr-scope-note">这里汇集 Google 新闻英文版和 Yahoo 财经英文频道。每条资讯都标出收录渠道，以及可查的署名或链接网站。</p>}
    {scope==='media'&&<p className="sr-scope-note">按报道链接或渠道提供的媒体域名识别发布方。标题署名和转载关系可在原文核对。</p>}
    {error&&<p role="alert" className="sr-message warn">{error} <button className="sr-text-button" onClick={()=>page?loadMore():setRetry(x=>x+1)}>重试</button></p>}
    {page?<>{!page.items.length?<p className="sr-empty">{cutoff?'这个时点还没有已采集的记录。':scope==='media'?'已保存的报道里，暂时没有能据域名识别的海外媒体。':scope==='overseas'?'暂时没有收录到这只股票的海外渠道报道。可展开上方的渠道更新结果查阅原因。':'这个范围暂时没有已采集的新闻。'}</p>:
      <div className="sr-stream">{page.items.map(item=><Article key={item.id} item={item} symbol={symbol} historical={!!cutoff} saved={saved}/>)}
      {page.has_more&&<button className="sr-more" disabled={more} onClick={loadMore}>{more?'正在读取…':'查看更多'} <ChevronDown size={15}/></button>}</div>}</>:!error&&<p role="status" className="sr-empty">正在读取新闻…</p>}
  </>;
}
function FilingList({records}:{records:Filing[]}) {
  const [limit,setLimit]=useState(3);
  return <>{records.slice(0,limit).map(row=><details className="sr-filing" key={row.id}>
    <summary><span><span className="sr-meta">{sourceName(row.provider)}{row.reported_date && ' · '+row.reported_date}</span>
      <strong>{row.provider==='bilibili-ir' && /^\d{4}Q[1-4]$/.test(row.period)?'哔哩哔哩 '+row.period.slice(0,4)+' 年第'+row.period.slice(-1)+'季度业绩':row.title}</strong></span><ChevronDown size={17}/></summary>
    <div className="sr-filing-body"><dl className="sr-metrics">{row.metrics.map(m=><div key={m.metric+m.basis+m.unit}>
      <dt>{fieldNames[m.metric]??m.metric} <span>{({quarter:'单季',annual:'全年',year_to_date:'年内累计'} as Record<string,string>)[m.basis]??m.basis}</span></dt>
      <dd title={m.evidence}>{metricValue(m)}</dd></div>)}</dl>
      <p className="sr-meta">采集于 {dayTime(row.observed_at)}</p><a href={row.url} target="_blank" rel="noreferrer">查看官方原文 <ArrowUpRight size={15}/></a>
      {row.body && <details className="sr-disclosure"><summary>已提取的正文 <ChevronDown size={14}/></summary><pre>{row.body}</pre></details>}
    </div>
  </details>)}{records.length>limit&&<button className="sr-more" onClick={()=>setLimit(limit+5)}>查看更多财报 <ChevronDown size={15}/></button>}</>;
}
type MarketPageProps = {instrument:Instrument; initialNewsScope?:'all'|'overseas'|'english'};
export function MarketPage({instrument,initialNewsScope='all'}:MarketPageProps) {
  return <MarketContent key={instrument.symbol+initialNewsScope} instrument={instrument} initialNewsScope={initialNewsScope}/>;
}
function MarketContent({instrument,initialNewsScope='all'}:MarketPageProps) {
  const {symbol}=instrument;
  const [scope,setScope]=useState<Scope>(initialNewsScope);
  const [category,setCategory]=useState<Category>('news'),[cutoff,setCutoff]=useState(''),[filterOpen,setFilterOpen]=useState(false);
  const [limit,setLimit]=useState(6),[events,setEvents]=useState<NewsItem[]|null>(null),[filings,setFilings]=useState<Filing[]|null>(null);
  const [eventError,setEventError]=useState(''),[filingError,setFilingError]=useState('');
  const [syncError,setSyncError]=useState(''),[receipts,setReceipts]=useState<Receipt[]|null>(null),[busy,setBusy]=useState(false),[revision,setRevision]=useState(0);
  const [saved,setSaved]=useState<Interpretation[]>([]);
  const financials=category==='filing', supportsFilings=['BILI','600487.SH'].includes(symbol);
  const currentSection=sections.find(section=>section.id===category)!;
  useEffect(()=>{
    let current=true;
    setLimit(6);setEvents(null);setFilings(null);setEventError('');setFilingError('');
    const params=new URLSearchParams({symbol});
    if(cutoff && Number.isFinite(Date.parse(cutoff))) params.set('cutoff',new Date(cutoff).toISOString());
    if(financials && supportsFilings) api('/fundamentals?body=true&'+params).then(rows=>{if(current)setFilings(rows);}).catch(e=>{if(current)setFilingError(errorText(e));});
    if(category!=='news'){
      params.set('category',category);params.set('limit','100');
      api('/intel/events?'+params).then(rows=>{if(current)setEvents(rows);}).catch(e=>{if(current)setEventError(errorText(e));});
    }
    return ()=>{current=false;};
  },[symbol,category,cutoff,revision,financials,supportsFilings]);
  useEffect(()=>{
    let current=true;
    if(!cutoff) api('/agents/results?symbol='+encodeURIComponent(symbol)).then(items=>{if(current)setSaved(items);}).catch(()=>{});
    return ()=>{current=false;};
  },[symbol,cutoff,revision]);
  function select(value:Category){setCategory(value);setReceipts(null);setSyncError('');}
  async function update(){
    if(cutoff||busy)return;
    setBusy(true);setSyncError('');setReceipts(null);
    const targets=['/intel/sync',...(financials&&supportsFilings?['/fundamentals/sync']:[])];
    try {
      const results=await Promise.allSettled(targets.map(path=>api(path,{symbol})));
      const reports=results.flatMap((result,index)=>index>0 && result.status==='fulfilled'?result.value.sources:[]);
      setReceipts(reports);
      const failure=results.find(item=>item.status==='rejected');
      if(failure?.status==='rejected')setSyncError(errorText(failure.reason));
      setRevision(value=>value+1);
    }finally{setBusy(false);}
  }
  return <div className="sr-page">
    <section className="sr-card">
      <div className="sr-header"><div className="sr-section-title"><Newspaper size={23}/><h2>公开资讯</h2></div>
        <button className="secondary" onClick={update} disabled={!!cutoff||busy}><RefreshCw size={16} className={busy?'spin':''}/>{busy?'正在更新…':financials?'更新财报与公告':'更新资讯'}</button></div>
      <div className="sr-news-toolbar"><div className="sr-tabs" aria-label="资讯分类">{sections.map(section=><button key={section.id}
        disabled={busy} aria-pressed={section.id===category} onClick={()=>select(section.id)}>{section.title}</button>)}</div>
        <button className="sr-text-button" aria-expanded={filterOpen} disabled={busy} onClick={()=>setFilterOpen(!filterOpen)}><SlidersHorizontal size={15}/>按时间查看</button>
      </div>
      {filterOpen&&<div className="sr-filter"><label>只看这个时间之前已采集的资料 <input type="datetime-local" value={cutoff} onChange={e=>setCutoff(e.target.value)}/></label>
        {cutoff&&<button className="sr-text-button" onClick={()=>setCutoff('')}>返回最新资料</button>}</div>}
      {cutoff&&<p className="sr-message"><CalendarDays size={16}/>当前显示截至 {dayTime(cutoff)} 已采集的资料。</p>}
      {syncError&&<p className="sr-message warn" role="alert">{syncError}</p>}
      <SourceUpdates symbol={symbol} category={category} cutoff={cutoff} revision={revision}/>
      {receipts&&receipts.length>0&&<details className="sr-disclosure sr-receipt"><summary><span role="status">本次已读取 {receipts.filter(r=>r.status==='ok').length}/{receipts.length} 项来源</span><ChevronDown size={15}/></summary>
        <ul>{receipts.map((r,i)=><li key={r.source+i}>{sourceName(r.source)} · {receiptText(r)}</li>)}</ul></details>}
      {financials&&<div className="sr-filings"><h3>官方财报</h3>
        {filingError?<p role="alert">{filingError}</p>:!supportsFilings?<p>这只股票暂未接入财报正文。可以从下方公告或官方入口查看原文。</p>:!filings?<p role="status">正在读取官方财报…</p>
          :filings.length?<FilingList key={cutoff} records={filings}/>:<p>这个时点还没有已保存的官方财报。</p>}</div>}
      {financials&&<h3 className="sr-stream-title">公告索引</h3>}
      {category==='news'?<NewsResults key={[scope,cutoff,revision].join('|')} symbol={symbol} scope={scope} changeScope={setScope} cutoff={cutoff} saved={saved}/>:
      eventError?<p className="sr-empty" role="alert">{eventError} <button className="sr-text-button" onClick={()=>setRevision(x=>x+1)}>重试</button></p>
        :events===null?<p className="sr-empty" role="status">正在读取{currentSection.title}…</p>:!events.length?<p className="sr-empty">{cutoff?'这个时点还没有已采集的记录。':'暂时没有已采集的记录，可以更新后再看。'}</p>
        :<div className="sr-stream">{events.slice(0,limit).map(item=><Article key={item.id+cutoff} item={item} symbol={symbol} historical={!!cutoff} saved={saved}/>)}{events.length>limit&&<button className="sr-more" onClick={()=>setLimit(limit+6)}>查看更多 <ChevronDown size={15}/></button>}</div>}
    </section>
    <section className="sr-card sr-source-panel"><div className="sr-section-title"><BookOpen size={21}/><h2>官方来源</h2></div>
      <div className="sr-source-links"><a href={instrument.news} target="_blank" rel="noreferrer">公司公告与财报 <ArrowUpRight size={15}/></a>
      <a href={instrument.region==='CN'?'https://sousuo.www.gov.cn/zcwjk/':'https://www.federalreserve.gov/newsevents.htm'} target="_blank" rel="noreferrer">{instrument.region==='CN'?'国务院政策文件库':'美联储公开消息'} <ArrowUpRight size={15}/></a>
      {symbol==='BILI'&&<a href="https://www.sec.gov/edgar/browse/?CIK=1723690" target="_blank" rel="noreferrer">美国证监会披露 <ArrowUpRight size={15}/></a>}
      {symbol==='600487.SH'&&<a href="https://www.cninfo.com.cn/" target="_blank" rel="noreferrer">巨潮资讯 <ArrowUpRight size={15}/></a>}</div>
    </section>
  </div>;
}
