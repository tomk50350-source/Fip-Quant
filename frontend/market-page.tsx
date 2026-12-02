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
const sources: Record<string, string> = {
  'google-en': 'Google 新闻 · 英文', 'google-zh': 'Google 新闻 · 中文', 'google-filings': 'Google 公告索引',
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
};
type Metric = {metric: string; value: number; unit: string; basis: string; evidence: string};
type Filing = {id: string; provider: string; title: string; period: string; reported_date?: string; observed_at: string; metrics: Metric[]; url: string; body: string};
type Receipt = {source: string; status: 'ok' | 'failed' | 'skipped'; reason?: string; http_status?: number; inserted?: number; retry_at?: string};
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
  if (item.status==='ok') return typeof item.inserted==='number'?'已更新，新增 '+item.inserted+' 条':'已读取';
  if (item.retry_at) return '来源暂时限流，可在 '+dayTime(item.retry_at)+' 后重试';
  if (item.reason?.includes('FIP_SEC_CONTACT')) return '缺少 SEC 联系邮箱，已跳过';
  if (item.http_status) return '来源暂时无法读取（HTTP '+item.http_status+'）';
  if (item.reason?.toLowerCase().includes('timeout')) return '连接超时';
  return item.status==='skipped'?'本轮已跳过':'暂时无法读取';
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
export function MarketPage({instrument}:{instrument:Instrument}) {
  return <MarketContent key={instrument.symbol} instrument={instrument}/>;
}
function MarketContent({instrument}:{instrument:Instrument}) {
  const {symbol}=instrument;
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
    params.set('category',category);params.set('limit','100');
    api('/intel/events?'+params).then(rows=>{if(current)setEvents(rows);}).catch(e=>{if(current)setEventError(errorText(e));});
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
      const reports=results.flatMap(result=>result.status==='fulfilled'?result.value.sources:[]);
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
      {receipts&&receipts.length>0&&<details className="sr-disclosure sr-receipt"><summary><span role="status">本次已读取 {receipts.filter(r=>r.status==='ok').length}/{receipts.length} 项来源</span><ChevronDown size={15}/></summary>
        <ul>{receipts.map((r,i)=><li key={r.source+i}>{sourceName(r.source)} · {receiptText(r)}</li>)}</ul></details>}
      {financials&&<div className="sr-filings"><h3>官方财报</h3>
        {filingError?<p role="alert">{filingError}</p>:!supportsFilings?<p>这只股票暂未接入财报正文。可以从下方公告或官方入口查看原文。</p>:!filings?<p role="status">正在读取官方财报…</p>
          :filings.length?<FilingList key={cutoff} records={filings}/>:<p>这个时点还没有已保存的官方财报。</p>}</div>}
      {financials&&<h3 className="sr-stream-title">公告索引</h3>}
      {eventError?<p className="sr-empty" role="alert">{eventError} <button className="sr-text-button" onClick={()=>setRevision(x=>x+1)}>重试</button></p>
        :events===null?<p className="sr-empty" role="status">正在读取{currentSection.title}…</p>:!events.length?<p className="sr-empty">{cutoff?'这个时点还没有已采集的记录。':'暂时没有已采集的记录，可以更新后再看。'}</p>
        :<div className="sr-stream">{events.slice(0,limit).map(item=><article key={item.id}>
          <div className="sr-meta">{sourceName(item.source)} <span>·</span> {dateLabel(item)}</div>
          <h3><a href={item.url} target="_blank" rel="noreferrer">{item.title} <ArrowUpRight size={16}/></a></h3>
          {item.summary&&item.summary!==item.title&&<p>{item.summary}</p>}
          <EventDetail key={item.id+cutoff} item={item} symbol={symbol} historical={!!cutoff} saved={saved}/>
        </article>)}{events.length>limit&&<button className="sr-more" onClick={()=>setLimit(limit+6)}>查看更多 <ChevronDown size={15}/></button>}</div>}
    </section>
    <section className="sr-card sr-source-panel"><div className="sr-section-title"><BookOpen size={21}/><h2>官方来源</h2></div>
      <div className="sr-source-links"><a href={instrument.news} target="_blank" rel="noreferrer">公司公告与财报 <ArrowUpRight size={15}/></a>
      <a href={instrument.region==='CN'?'https://sousuo.www.gov.cn/zcwjk/':'https://www.federalreserve.gov/newsevents.htm'} target="_blank" rel="noreferrer">{instrument.region==='CN'?'国务院政策文件库':'美联储公开消息'} <ArrowUpRight size={15}/></a>
      {symbol==='BILI'&&<a href="https://www.sec.gov/edgar/browse/?CIK=1723690" target="_blank" rel="noreferrer">美国证监会披露 <ArrowUpRight size={15}/></a>}
      {symbol==='600487.SH'&&<a href="https://www.cninfo.com.cn/" target="_blank" rel="noreferrer">巨潮资讯 <ArrowUpRight size={15}/></a>}</div>
    </section>
  </div>;
}
