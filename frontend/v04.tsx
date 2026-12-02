import React, {useEffect, useState} from 'react';
import {api} from './api';
import './v04.css';

const roles = {intelligence: '情报 Agent', audit: '审核 Agent', research: '研究 Agent'};
const protocolLabels = {auto: '自动', responses: 'Responses', chat: 'Chat Completions'};
const fields: Record<string, string> = {
  revenue: '营业收入', gross_profit: '毛利润', gross_margin: '毛利率', net_income: '净利润',
  net_income_parent: '归母净利润', net_income_ex_items: '扣非净利润', operating_cash_flow: '经营现金流',
  advertising_revenue: '广告收入', games_revenue: '游戏收入', vas_revenue: '增值服务收入', daily_active_users: '日活跃用户',
  hypothesis: '假设', data: '所需数据', method: '检验方法', reject_if: '否决条件', verdict: '审核判断',
  evidence: '证据', reasoning: '分析', reason: '原因', direction: '方向', relevance: '相关性', magnitude: '影响程度', horizon_days: '观察周期',
};
const labels: Record<string, string> = {positive:'偏正面', negative:'偏负面', neutral:'中性', uncertain:'不确定',
  supported:'给定摘录支持', contradicted:'给定摘录不支持', unverified:'证据不足',
  outside_window:'当前在盘前窗口之外，若无到期记录则跳过', already_recorded:'本次预测已保存',
  waiting_for_freeze:'已进入采集窗口，等待盘前冻结',
  completed:'已完成', waiting_for_data_or_cutoff:'等待可用日线，或已超过盘前截止时间'};
type Role = keyof typeof roles;
type Protocol = keyof typeof protocolLabels;
type Provider = {id: string; name: string; base_url: string; model: string; protocol: Protocol; timeout: number; proxy_configured: boolean};
type Route = {agent: Role; provider: string; model: string; protocol: Protocol | null};

function formatDate(value?: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';
}
function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : '本机服务暂时不可用。';
}
function protocolOptions() {
  return Object.entries(protocolLabels).map(([key,name])=><option value={key} key={key}>{name}</option>);
}
function roleValues() {
  return Object.keys(roles) as Role[];
}
function renderRecord(record: any) {
  return Object.entries(record).map(([key,value]) => <div key={key}><dt>{fields[key]??key}</dt><dd>{labels[String(value)]??String(value)}</dd></div>);
}

export function PersistentGatewaySettings({symbol}:{symbol:string}) {
  const [providers,setProviders]=useState<Provider[]>([]);
  const [routes,setRoutes]=useState<Route[]>([]);
  const [selected,setSelected]=useState('');
  const [supported,setSupported]=useState<boolean|null>(null);
  const [error,setError]=useState('');
  const [importing,setImporting]=useState(false);
  useEffect(() => {
    let active=true;
    Promise.all([api('/providers'),api('/agents/routes')]).then(([profiles,saved])=>{
      if(active){setProviders(profiles.items);setSupported(profiles.windows_vault);setRoutes(saved);
        setSelected(previous=>previous||(profiles.items[0]?.id??''));}
    }).catch(err=>{if(active)setError(errorMessage(err));});
    return ()=>{active=false;};
  },[]);
  function saved(item: Provider) {
    setProviders(items=>items.some(p=>p.id===item.id)?items.map(p=>p.id===item.id?item:p):[...items,item]);
    setSelected(item.id);
  }
  async function importLocal() {
    setImporting(true);setError('');
    try {saved(await api('/providers/import-local',{}));}
    catch(err) {setError(errorMessage(err));}
    finally {setImporting(false);}
  }
  return <section className="panel stand">
    <div className="panelTop"><div><h2>服务商与 Agent 路由</h2><small>Windows 凭据管理器保存 API Key 及代理配置</small></div></div>
    <div className="settingContent">
      {error&&<p role="alert">{error}</p>}
      {supported===false&&<p role="status">当前系统无法使用 Windows 凭据管理器，可使用下方临时连接。</p>}
      {supported&&<>
        <button className="ghost" disabled={importing} onClick={importLocal}>{importing?'导入中':'导入本地 .env.local'}</button>
        <label className="v04Picker">服务商配置<select value={selected} onChange={e=>setSelected(e.target.value)}><option value="">新增服务商</option>
          {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
        <ProviderForm key={selected} item={providers.find(p=>p.id===selected)} saved={saved}/>
        <div className="v04Divider"><h3>独立模型路由</h3>
          {providers.length?roleValues().map(role=><RouteForm key={role} role={role} providers={providers} saved={routes.find(r=>r.agent===role)}/>):<p>保存服务商后可分别指定三个 Agent。</p>}
        </div>
      </>}
      <AutomationAndNetwork key={symbol} symbol={symbol}/>
    </div>
  </section>;
}

function AutomationAndNetwork({symbol}:{symbol:string}) {
  const [authority,setAuthority]=useState<any>(null);
  const [mode,setMode]=useState('system');
  const [proxyConfigured,setProxyConfigured]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  useEffect(()=>{
    let active=true;
    Promise.all([api('/agents/automation'),api('/network')]).then(([a,n])=>{
      if(active){setAuthority(a);setMode(n.mode);setProxyConfigured(n.custom_configured);}
    }).catch(err=>{if(active)setNotice(errorMessage(err));});
    return()=>{active=false;};
  },[]);
  async function grant(event:React.FormEvent<HTMLFormElement>) {
    event.preventDefault();const form=event.currentTarget;const fields=new FormData(form);
    const rate=(key:string)=>Math.round(Number(fields.get(key))*1e6);
    setBusy(true);setNotice('');
    try {
      const next=await api('/agents/automation',{confirmed:fields.get('confirm')==='on',
        symbols:String(fields.get('symbols')).split(/[,，]/).map(s=>s.trim().toUpperCase()).filter(Boolean),
        daily_tokens:Number(fields.get('tokens')),daily_microusd:rate('budget'),max_events:1,
        prices:{intelligence:{input:rate('intel_in'),output:rate('intel_out')},audit:{input:rate('audit_in'),output:rate('audit_out')}}});
      setAuthority(next);const checkbox=form.elements.namedItem('confirm') as HTMLInputElement;checkbox.checked=false;
    } catch(err) {setNotice(errorMessage(err));} finally {setBusy(false);}
  }
  async function transition(action:'pause'|'resume'|'revoke') {
    setBusy(true);setNotice('');
    try {setAuthority(await api('/agents/automation/'+action,{}));}
    catch(err) {setNotice(errorMessage(err));} finally {setBusy(false);}
  }
  async function network(event:React.FormEvent<HTMLFormElement>) {
    event.preventDefault();const form=event.currentTarget;const proxy=new FormData(form).get('proxy');
    setBusy(true);setNotice('');
    try {const next=await api('/network',{mode,proxy:proxy||null});setMode(next.mode);setProxyConfigured(next.custom_configured);
      const secret=form.elements.namedItem('proxy') as HTMLInputElement|null;if(secret) secret.value='';setNotice('网络设置已保存。');}
    catch(err) {setNotice(errorMessage(err));} finally {setBusy(false);}
  }
  const state=authority?.state;
  return <details className="v04Divider"><summary>自动 AI 授权与网络</summary>
    <p>自动 AI 默认关闭。启用后，每个标的每场最多处理一条新闻，先分析再审核。单价填写服务商报价，日额度按新加坡时间重置。</p>
    {authority&&<p>{({active:'已授权',paused:'已暂停',revoked:'已撤销',disabled:'未授权'} as Record<string,string>)[state]} · 今日 {authority.tokens} Token · 预留及估算 ${Number(authority.microusd/1e6).toFixed(6)}</p>}
    <div className="actions left">
      {state==='active'&&<button className="ghost" disabled={busy} onClick={()=>transition('pause')}>暂停</button>}
      {state==='paused'&&<button className="ghost" disabled={busy} onClick={()=>transition('resume')}>恢复</button>}
      {(state==='active'||state==='paused')&&<button className="ghost" disabled={busy} onClick={()=>transition('revoke')}>撤销授权</button>}
    </div>
    {(state==='disabled'||state==='revoked')&&<form className="v04Divider" onSubmit={grant}>
      <div className="gatewayFields">
        <label>标的（逗号分隔）<input name="symbols" defaultValue={symbol} required/></label>
        <label>每日预算（美元）<input type="number" name="budget" min="0.000001" max="10" step="0.000001" required/></label>
        <label>每日 Token 上限<input type="number" name="tokens" min="1" max="2000000" required/></label>
        <label>情报输入（美元／百万 Token）<input type="number" name="intel_in" min="0" step="0.000001" required/></label>
        <label>情报输出（美元／百万 Token）<input type="number" name="intel_out" min="0" step="0.000001" required/></label>
        <label>审核输入（美元／百万 Token）<input type="number" name="audit_in" min="0" step="0.000001" required/></label>
        <label>审核输出（美元／百万 Token）<input type="number" name="audit_out" min="0" step="0.000001" required/></label>
      </div>
      <label className="intelConsent"><input type="checkbox" name="confirm" required/>我同意在以上上限内自动发送情报给服务商</label>
      <button className="ghost" disabled={busy}>授权自动 AI</button>
    </form>}
    <form className="v04Divider" onSubmit={network}>
      <label className="v04Picker">境外连接<select value={mode} onChange={e=>setMode(e.target.value)}>
        <option value="system">Windows 系统代理</option><option value="direct">直连</option><option value="custom">专用代理</option>
      </select></label>
      {mode==='custom'&&<div className="gatewayFields"><label>专用代理<input name="proxy" type="password" autoComplete="off" placeholder={proxyConfigured?'已保存，留空保留':'HTTP 或 HTTPS 代理地址'}/></label></div>}
      <button className="ghost" disabled={busy}>保存网络设置</button>
    </form>
    {notice&&<p role="status">{notice}</p>}
  </details>;
}

function ProviderForm({item,saved}:{item?:Provider; saved:(p:Provider)=>void}) {
  const [name,setName]=useState(item?.name??'');
  const [url,setUrl]=useState(item?.base_url??'');
  const [model,setModel]=useState(item?.model??'');
  const [protocol,setProtocol]=useState<Protocol>(item?.protocol??'auto');
  const [timeout,setTimeout]=useState(item?.timeout??25);
  const [key,setKey]=useState('');
  const [proxy,setProxy]=useState('');
  const [clearProxy,setClearProxy]=useState(false);
  const [models,setModels]=useState<string[]>([]);
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  const [error,setError]=useState('');
  async function call(action:'save'|'models'|'test') {
    setBusy(true);setNotice('');setError('');
    try {
      if(action==='save') {
        const result=await api(item?'/providers/'+item.id:'/providers',{
          name,base_url:url,model,protocol,timeout,api_key:key||null,proxy_url:proxy||null,clear_proxy:clearProxy,
        });
        setKey('');setProxy('');setClearProxy(false);saved(result);setNotice(result.warning??'服务商配置已保存。');
      } else if(action==='models') {
        const result=await api('/providers/models',{provider:item?.id});
        setModels(result.models);setNotice(`发现 ${result.models.length} 个模型。`);
      } else {
        const result=await api('/providers/test',{provider:item?.id,model,protocol,consent});
        setNotice(`${result.protocol} · 收到文本${result.exact_ok?' OK':''}${result.usage?.total_tokens!=null?' · '+result.usage.total_tokens+' tokens':''}`);
      }
    } catch(err) {setError(errorMessage(err));}
    finally{setBusy(false);}
  }
  return <>
    <fieldset className="gatewayFields v04Form" disabled={busy}>
      <label>配置名称<input value={name} maxLength={80} onChange={e=>setName(e.target.value)}/></label>
      <label>网关地址<input value={url} type="url" placeholder="https://api.example.com/v1" onChange={e=>setUrl(e.target.value)}/></label>
      <label>保存到 Windows 的 API Key<input type="password" autoComplete="off" value={key} placeholder={item?'留空保留已存密钥':'填写服务商密钥'} onChange={e=>setKey(e.target.value)}/></label>
      <label>自定义代理<input type="password" autoComplete="off" value={proxy} disabled={clearProxy} placeholder={item?.proxy_configured?'已设置，留空保留':'可选，HTTP 或 HTTPS 地址'} onChange={e=>setProxy(e.target.value)}/></label>
      <label>默认模型 ID<input value={model} onChange={e=>setModel(e.target.value)} maxLength={250}/></label>
      <label>默认协议<select value={protocol} onChange={e=>setProtocol(e.target.value as Protocol)}>{protocolOptions()}</select></label>
      <label>超时（秒）<input type="number" min="3" max="120" value={timeout} onChange={e=>setTimeout(Number(e.target.value))}/></label>
      {models.length>0&&<label>已发现模型<select value="" onChange={e=>setModel(e.target.value)}><option value="" disabled>选择并填入模型</option>{models.map(id=><option key={id}>{id}</option>)}</select></label>}
    </fieldset>
    {item?.proxy_configured&&<label className="intelConsent"><input type="checkbox" checked={clearProxy} onChange={e=>setClearProxy(e.target.checked)}/>保存时移除代理</label>}
    <div className="actions left v04Actions">
      <button className="primary" disabled={busy||!name.trim()||!url.trim()||(!item&&!key.trim())} onClick={()=>call('save')}>保存服务商</button>
      <button className="ghost" disabled={busy||!item} onClick={()=>call('models')}>发现已保存网关的模型</button>
      <button className="ghost" disabled={busy||!item||!consent||!model.trim()} onClick={()=>call('test')}>测试已保存网关</button>
    </div>
    <label className="intelConsent"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>同意测试请求，服务商可能收费</label>
    {notice&&<div role="status" className="intelNotice">{notice}</div>}{error&&<div role="alert" className="intelNotice">{error}</div>}
  </>;
}

function RouteForm({role,providers,saved}:{role:Role;providers:Provider[];saved?:Route}) {
  const [provider,setProvider]=useState(saved?.provider??providers[0]?.id??'');
  const [model,setModel]=useState(saved?.model??providers[0]?.model??'');
  const [protocol,setProtocol]=useState(saved?.protocol??'');
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  async function save() {
    setBusy(true);setNotice('');
    try{await api('/agents/routes/'+role,{provider,model,protocol:protocol||null});setNotice('已保存');}
    catch(err){setNotice(errorMessage(err));}finally{setBusy(false);}
  }
  return <div className="v04Route">
    <strong>{roles[role]}</strong>
    <label>服务商<select value={provider} onChange={e=>{setProvider(e.target.value);setModel(providers.find(p=>p.id===e.target.value)?.model??'');}}>
      {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
    <label>模型 ID<input value={model} onChange={e=>setModel(e.target.value)} maxLength={250}/></label>
    <label>协议<select value={protocol} onChange={e=>setProtocol(e.target.value as Protocol|'')}><option value="">服务商默认</option>{protocolOptions()}</select></label>
    <button className="ghost" disabled={busy||!provider||!model.trim()} onClick={save}>保存路由</button>
    {notice&&<small role="status">{notice}</small>}
  </div>;
}

export function EventAgents({symbol,id}:{symbol:string;id:string}) {
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  const [reply,setReply]=useState<any>(null);
  async function execute(role:'intelligence'|'audit') {
    setBusy(true);setNotice('');
    try{setReply(await api('/agents/run',{symbol,event_id:id,agent:role,consent}));}
    catch(err){setNotice(errorMessage(err));}finally{setBusy(false);}
  }
  return <details className="v04Agent"><summary>情报分析与审核</summary>
    <label className="intelConsent"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>同意将当前证据发给已配置模型，可能收费</label>
    <div className="actions left">{(['intelligence','audit'] as const).map(role=><button key={role} className="ghost" disabled={busy||!consent} onClick={()=>execute(role)}>{roles[role]}</button>)}</div>
    {notice&&<div role="alert" className="intelNotice">{notice}</div>}
    {reply&&<div className="intelResult"><small>{reply.model} · {reply.protocol} · {formatDate(reply.created_at)}</small><dl className="v04Record">{renderRecord(reply.result)}</dl></div>}
  </details>;
}

export function FilingPanel({symbol}:{symbol:string}) {
  const [records,setRecords]=useState<any[]>([]);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const [status,setStatus]=useState<any[]>([]);
  const supported=['BILI','600487.SH'].includes(symbol);
  const url='/fundamentals?body=true&symbol='+encodeURIComponent(symbol);
  useEffect(()=>{let current=true;api(url).then(items=>{if(current)setRecords(items);}).catch(err=>{if(current)setError(errorMessage(err));});return()=>{current=false;};},[url]);
  async function sync() {
    setBusy(true);setError('');
    try{const result=await api('/fundamentals/sync',{symbol});setStatus(result.sources);setRecords(await api(url));}
    catch(err){setError(errorMessage(err));}finally{setBusy(false);}
  }
  return <section className="panel stand"><div className="panelTop"><div><h2>官方财报与指标</h2><small>保留原文、报告期与实际采集时间</small></div>
    {supported&&<button className="ghost" disabled={busy} onClick={sync}>{busy?'同步中…':'同步官方财报'}</button>}</div>
    <div className="settingContent">
      {status.length>0&&<p role="status">{status.map(s=>`${s.source} ${s.status==='ok'?'成功':s.status==='skipped'?'跳过':'失败'}`).join(' · ')}</p>}
      {error&&<p role="alert">{error}</p>}
      {!records.length&&<p>{supported?'尚未采集官方财报。':'此标的尚未接入财报正文解析。'}</p>}
      {records.map(row=><details className="v04Filing" key={row.id}><summary>{row.title} · {row.reported_date??'披露日期未知'}</summary>
        <small>采集 {formatDate(row.observed_at)} · {row.provider}</small>
        <dl className="v04Record">{row.metrics.map((m:any)=><div key={m.metric+m.basis+m.unit}><dt>{fields[m.metric]??m.metric} · {m.basis==='quarter'?'单季':m.basis==='year_to_date'?'年内累计':'年度'}</dt>
          <dd title={m.evidence}>{m.unit==='ratio'?(m.value*100).toFixed(1)+'%':new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2}).format(m.value)+' '+m.unit}</dd></div>)}</dl>
        <a href={row.url} target="_blank" rel="noreferrer">打开官方原文</a>
        <details><summary>已提取正文</summary><pre className="v04Text">{row.body}</pre></details>
      </details>)}
    </div>
  </section>;
}

async function waitJob(id:string) {
  for(let attempt=0;attempt<300;attempt++) {
    const r=await api('/jobs/'+id);
    if(r.status==='failed') throw new Error(r.error);
    if(r.status==='done') return r.summary;
    await new Promise(resolve=>setTimeout(resolve,650));
  }
  throw new Error('任务仍在后台运行，可稍后刷新。');
}

export function ResearchWorkbench({symbol,horizon,onCompleted}:{symbol:string;horizon:number;onCompleted:()=>void}) {
  const [pool,setPool]=useState<any[]>([]);
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  const [reply,setReply]=useState<any>(null);
  useEffect(()=>{let current=true;api('/research-pool?symbol='+symbol).then(data=>{if(current)setPool(data.items);}).catch(()=>{});return()=>{current=false;};},[symbol]);
  async function run(action:'pool'|'no-ai'|'verified-ai'|'market-state'|'research'|'research-task') {
    setBusy(true);setNotice('');
    try {
      if(action==='research') setReply(await api('/agents/run',{symbol,agent:'research',consent}));
      else {
        const job=action==='pool'?await api('/research-pool/sync',{symbol}):action==='research-task'?
          await api('/experiments/tasks',{symbol,horizon,mode:'no-ai',agent_result:reply.id}):await api('/backtests',{symbol,horizon,mode:action});
        const result=await waitJob(job.id);setNotice(result.message);
        if(action==='pool') setPool((await api('/research-pool?symbol='+symbol)).items);
        else onCompleted();
      }
    }catch(err){setNotice(errorMessage(err));}finally{setBusy(false);}
  }
  return <section className="panel stand"><div className="panelTop"><div><h2>候选模型研究</h2><small>在 {horizon} 日周期单独保存对照实验</small></div></div>
    <div className="settingContent">
      {pool.length>0&&<p>训练池已采集 {pool.filter(item=>item.fingerprint).length}/{pool.length} · {pool.map(item=>item.symbol).join('、')}</p>}
      <div className="actions left">
        <button className="ghost" disabled={busy} onClick={()=>run('pool')}>同步训练池</button>
        <button className="ghost" disabled={busy} onClick={()=>run('no-ai')}>运行无 AI 候选对照</button>
        <button className="ghost" disabled={busy} onClick={()=>run('verified-ai')}>运行经审核 AI 对照</button>
        <button className="ghost" disabled={busy} onClick={()=>run('market-state')}>回测市场状态组合</button>
      </div>
      <div className="v04Actions"><label className="intelConsent"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>同意发送回测摘要给研究模型，可能收费</label>
        <button className="ghost" disabled={busy||!consent} onClick={()=>run('research')}>研究 Agent</button></div>
      {notice&&<p role="status">{notice}</p>}
      {reply&&<div className="intelResult"><dl className="v04Record">{renderRecord(reply.result)}</dl>
        {reply.symbol===symbol&&<button className="ghost" disabled={busy} onClick={()=>run('research-task')}>关联并运行无 AI 对照</button>}
      </div>}
    </div>
  </section>;
}

export function DailyForecastPanel({symbol,settings=false}:{symbol:string;settings?:boolean}) {
  const [payload,setPayload]=useState<any>(null);
  const [schedule,setSchedule]=useState<any>(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  useEffect(()=>{let current=true;Promise.all([api('/predictions?symbol='+symbol),api('/predictions/schedule?symbol='+symbol)])
    .then(([next,timing])=>{if(current){setPayload(next);setSchedule(timing);}}).catch(err=>{if(current)setError(errorMessage(err));});return()=>{current=false;};},[symbol]);
  async function change() {
    setBusy(true);setError('');
    try{setSchedule(await api('/predictions/schedule',{symbol,enabled:!schedule.enabled}));}
    catch(err){setError(errorMessage(err));}finally{setBusy(false);}
  }
  return <section className="panel stand"><div className="panelTop"><div><h2>每日事前预测档案</h2><small>盘前保存预测，盘后独立追加核验结果</small></div></div>
    <div className="settingContent">
      {settings&&schedule&&<><p>{schedule.window}</p><button className="ghost" disabled={busy} onClick={change}>{schedule.enabled?'暂停该标的的自动档案':'启用该标的的自动档案'}</button></>}
      {error&&<p role="alert">{error}</p>}
      {payload?.latest_check&&<p>最近检查 {formatDate(payload.latest_check.checked_at)} · {labels[payload.latest_check.status]??payload.latest_check.status}</p>}
      {!settings&&payload&&(!payload.items.length?<p>暂无在真实盘前时段生成的记录。</p>:<div className="tableWrap"><table>
        <thead><tr><th>生成时间</th><th>目标日</th><th>周期</th><th>模型</th><th>参考价</th><th>真实收盘</th><th>收益绝对误差</th><th>影子核验</th></tr></thead>
        <tbody>{payload.items.map((p:any)=><tr key={p.id}><td>{formatDate(p.generated_at)}</td><td>{p.target}</td><td>{p.horizon} 日</td>
          <td>{p.forecast.price_model??'—'} · {p.forecast.version}</td><td>{p.forecast.price.toFixed(2)}</td>
          <td>{p.outcome?.actual_close.toFixed(2)??'待核验'}</td><td>{p.outcome?(p.outcome.return_absolute_error*100).toFixed(2)+'%':'—'}</td>
          <td>{p.forecast.shadows?`${Object.keys(p.shadow_outcomes??{}).length} / ${Object.values(p.forecast.shadows).filter((arm:any)=>arm.status==='recorded').length}`:'—'}</td></tr>)}</tbody>
      </table></div>)}
    </div>
  </section>;
}
