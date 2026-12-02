import React, {useCallback, useEffect, useRef, useState} from 'react';
import {Cable, ChevronDown, SlidersHorizontal} from 'lucide-react';
import {api} from './api';
import {DailyForecastPanel, ModelPicker, ResearchWorkbench, RouteForm, errorMessage, formatDate,
  protocolOptions, roles, roleValues} from './v04';
import type {LoadModels, ModelCatalog, Protocol, Provider, Route} from './v04';
import './settings.css';

type Catalogs = Record<string, ModelCatalog>;
type Note = {text:string; error?:boolean};
type FormFields = {name:string; url:string; key:string; model:string; protocol:Protocol; timeout:number; proxy:string; clearProxy:boolean};

function origin(value:string) {
  try {return new URL(value.trim()).origin;} catch {return '';}
}
function Flash({note}: {note:Note|null}) {
  return note && <p className={'settings-feedback'+(note.error?' is-error':'')} role={note.error?'alert':'status'}>{note.text}</p>;
}
function Section({title, children}: {title:string; children:React.ReactNode}) {
  const [visited,setVisited]=useState(false);
  return <details className="settings-section" onToggle={e=>{if(e.currentTarget.open)setVisited(true);}}>
    <summary>{title}<ChevronDown size={18} aria-hidden="true"/></summary>
    {visited&&<div className="settings-section-body">{children}</div>}
  </details>;
}

export function SettingsPage({symbol}: {symbol:string}) {
  const [providers,setProviders]=useState<Provider[]>([]);
  const [routes,setRoutes]=useState<Route[]>([]);
  const [selected,setSelected]=useState('');
  const [supported,setSupported]=useState<boolean|null>(null);
  const [advanced,setAdvanced]=useState(false);
  const [note,setNote]=useState<Note|null>(null);
  const [catalogs,setCatalogs]=useState<Catalogs>({});
  const [refresh,setRefresh]=useState(0);
  const [revision,setRevision]=useState(0);
  const requests=useRef(new Map<string,symbol>());
  const loadModels=useCallback<LoadModels>((provider,force=false)=>{
    if(!provider||(!force&&requests.current.has(provider))) return;
    const token=Symbol();
    requests.current.set(provider,token);
    setCatalogs(prev=>({...prev,[provider]:{models:prev[provider]?.models??[],loading:true}}));
    api('/providers/models',{provider}).then(({models})=>{
      if(requests.current.get(provider)===token) setCatalogs(prev=>({...prev,[provider]:{models,loading:false}}));
    }).catch(err=>{
      if(requests.current.get(provider)===token) setCatalogs(prev=>({...prev,[provider]:{
        models:prev[provider]?.models??[],loading:false,error:errorMessage(err),
      }}));
    });
  },[]);
  useEffect(()=>{
    let active=true;
    Promise.all([api('/providers'),api('/agents/routes')]).then(([data,routes])=>{
      if(!active) return;
      setProviders(data.items);setRoutes(routes);setSupported(data.windows_vault);
      setSelected(data.items[0]?.id??'');
    }).catch(err=>{if(active)setNote({text:errorMessage(err),error:true});});
    return ()=>{active=false;};
  },[refresh]);
  function rememberProvider(item:Provider) {
    setProviders(items=>items.some(p=>p.id===item.id)?items.map(p=>p.id===item.id?item:p):[...items,item]);
    setSelected(item.id);
    loadModels(item.id,true);
  }
  function rememberRoute(item:Route) {setRoutes(prev=>[...prev.filter(r=>r.agent!==item.agent),item]);}
  function rememberCatalog(id:string,models:string[]) {
    requests.current.set(id,Symbol());
    setCatalogs(prev=>({...prev,[id]:{models,loading:false}}));
  }
  const changeProvider=(id:string)=>{setSelected(id);setNote(null);};
  const item=providers.find(p=>p.id===selected);
  if(supported===null) return <div className="panel settings-card">{note?<><Flash note={note}/><button className="secondary" onClick={()=>{setNote(null);setRefresh(v=>v+1);}}>重新加载设置</button></>:<p role="status">正在读取连接设置…</p>}</div>;
  return <ConnectionEditor key={selected+'-'+revision} item={item} supported={supported} note={note} setNote={setNote}
    routes={routes} saveProvider={rememberProvider} saveRoute={rememberRoute} catalogs={catalogs} loadModels={loadModels} saveCatalog={rememberCatalog}
    advanced={advanced} setAdvanced={setAdvanced} providers={providers} switchProvider={changeProvider}
    onImport={p=>{rememberProvider(p);setRevision(v=>v+1);}} symbol={symbol}/>;
}

type EditorProps = {
  item?:Provider; supported:boolean; note:Note|null; setNote:(note:Note|null)=>void; routes:Route[];
  saveProvider:(p:Provider)=>void; saveRoute:(route:Route)=>void; catalogs:Catalogs; loadModels:LoadModels;
  saveCatalog:(id:string,models:string[])=>void;
  advanced:boolean; setAdvanced:(open:boolean)=>void; providers:Provider[]; switchProvider:(id:string)=>void;
  onImport:(p:Provider)=>void; symbol:string;
};
function ConnectionEditor({item,supported,note,setNote,routes,saveProvider,saveRoute,catalogs,loadModels,saveCatalog,
  advanced,setAdvanced,providers,switchProvider,onImport,symbol}:EditorProps) {
  const [form,setForm]=useState<FormFields>({name:item?.name??'',url:item?.base_url??'',key:'',model:item?.model??'',
    protocol:item?.protocol??'auto',timeout:item?.timeout??25,proxy:'',clearProxy:false});
  const [busy,setBusy]=useState('');
  const [draftCatalog,setDraftCatalog]=useState<ModelCatalog|undefined>();
  const [applyAll,setApplyAll]=useState(routes.length===0);
  const [consent,setConsent]=useState(false);
  const [importNote,setImportNote]=useState<Note|null>(null);
  const [visitedAdvanced,setVisitedAdvanced]=useState(advanced);
  const url=form.url.trim().replace(/\/+$/,'');
  const oldUrl=item?.base_url.replace(/\/+$/,'');
  const sameAddress=!!item&&url===oldUrl;
  const savedConnection=sameAddress&&!form.key;
  const savedSettings=savedConnection&&form.model.trim()===item?.model&&form.protocol===item?.protocol&&
    !form.proxy&&!form.clearProxy&&form.timeout===item?.timeout;
  const newHost=!!item&&origin(url)!==origin(item.base_url);
  const canSave=supported&&!!origin(url)&&((!!item&&!newHost)||!!form.key.trim())&&form.timeout>=3&&form.timeout<=120;
  const canCheck=(savedConnection||!!(origin(url)&&form.key.trim()))&&!form.proxy&&!form.clearProxy&&
    !(item?.proxy_configured&&!savedConnection);
  const catalog=savedConnection?catalogs[item!.id]:draftCatalog;
  function change<K extends keyof FormFields>(key:K,value:FormFields[K]) {
    setForm(prev=>{
      const next={...prev,[key]:value};
      if(key==='url'&&origin(next.url)!==origin(prev.url)) next.key='';
      return next;
    });
    setNote(null);setConsent(false);
    if(key==='url'||key==='key') setDraftCatalog(undefined);
  }
  async function testConnection() {
    setBusy('models');setNote(null);
    try {
      const {models}=savedConnection?await api('/providers/models',{provider:item!.id}):
        await api('/ai/models',{base_url:url,api_key:form.key.trim()});
      if(savedConnection) saveCatalog(item!.id,models);
      else setDraftCatalog({models,loading:false});
      setNote({text:models.length?'连接成功，已读取 '+models.length+' 个可选模型。':'已连接，服务商返回了空模型列表。可手动输入模型名称。'});
    }catch(err){setNote({text:errorMessage(err),error:true});}
    finally{setBusy('');}
  }
  async function save() {
    setBusy('save');setNote(null);
    try{
      const saved=await api(item?'/providers/'+item.id:'/providers',{
        name:form.name.trim()||new URL(url).hostname,base_url:url,api_key:form.key.trim()||null,
        model:form.model.trim(),protocol:form.protocol,timeout:form.timeout,proxy_url:form.proxy.trim()||null,clear_proxy:form.clearProxy,
      });
      let message=saved.warning??'连接设置已保存。';
      let partial=false;
      if(saved.model&&applyAll) {
        const targets=roleValues();
        const results=await Promise.allSettled(targets.map(async agent=>{
          saveRoute(await api('/agents/routes/'+agent,{provider:saved.id,model:saved.model,protocol:null}));
        }));
        const failed=targets.filter((_,i)=>results[i].status==='rejected');
        partial=failed.length>0;
        if(failed.length) message+=' '+failed.map(r=>roles[r]).join('、')+'未能保存，请在高级设置中重试。';
        else message+=' 全部分析任务已使用此模型。';
      }
      setForm(prev=>({...prev,name:saved.name,url:saved.base_url,model:saved.model,key:'',proxy:'',clearProxy:false}));
      setApplyAll(false);setConsent(false);setDraftCatalog(undefined);
      saveProvider(saved);setNote({text:message,error:partial});
    }catch(err){setNote({text:errorMessage(err),error:true});}
    finally{setBusy('');}
  }
  async function testModel() {
    if(!consent||!savedSettings||!item||!form.model.trim())return;
    setBusy('generation');setImportNote(null);
    try{const result=await api('/providers/test',{provider:item.id,model:form.model,protocol:form.protocol,consent:true});
      setImportNote({text:result.exact_ok?'服务商已返回预期的 OK。':'服务商返回了文本，与测试要求的 OK 有差异。'});
    }catch(err){setImportNote({text:errorMessage(err),error:true});}finally{setBusy('');setConsent(false);}
  }
  async function importLocal() {
    setBusy('import');setNote(null);
    try{onImport(await api('/providers/import-local',{}));setNote({text:'已读取并保存本机连接设置。'});}
    catch(err){setImportNote({text:errorMessage(err),error:true});}finally{setBusy('');}
  }
  return <div className="assistant-settings">
    <section className="panel settings-card">
      <div className="settings-heading"><span className="settings-icon"><Cable size={24}/></span><div>
        <h2>基础设置</h2><p>{supported?'密钥保存在本机的 Windows 凭据管理器。':'填写服务商提供的地址和密钥。'}</p>
      </div></div>
      <fieldset className="settings-fields" disabled={!!busy}>
        <label>API 地址<input value={form.url} onChange={e=>change('url',e.target.value)} type="url" maxLength={1000} autoComplete="off" placeholder="https://api.example.com/v1"/></label>
        <label>API Key<input value={form.key} onChange={e=>change('key',e.target.value)} type="password" maxLength={4096} autoComplete="new-password"
          placeholder={item?'已安全保存，留空即可保留':'填写服务商提供的密钥'}/></label>
        <ModelPicker label="模型名称" provider={savedConnection?item!.id:''} catalog={catalog}
          loadModels={loadModels} value={form.model} onChange={v=>change('model',v)}/>
      </fieldset>
      {newHost&&!form.key&&<p className="settings-hint">更换服务商后，请填写新地址对应的 API Key。</p>}
      {!supported&&<p className="settings-hint">此设备无法使用 Windows 凭据管理器。你仍可填写地址和密钥测试连接。</p>}
      {form.model.trim()&&supported&&<label className="settings-check"><input type="checkbox" checked={applyAll} disabled={!!busy} onChange={e=>setApplyAll(e.target.checked)}/>
        同时将此模型用于全部分析任务</label>}
      {form.model.trim()&&supported&&routes.length>0&&<p className="settings-hint">{applyAll?'保存后，各项分析任务将统一使用所选模型。':'保留已有分配。各项任务使用的模型可在高级设置中查看。'}</p>}
      <div className="settings-actions"><button className="primary" disabled={!!busy||!canSave} onClick={save}>{busy==='save'?'正在保存…':'保存设置'}</button>
        <button className="secondary" disabled={!!busy||!canCheck} onClick={testConnection}>{busy==='models'?'连接中…':'测试连接'}</button></div>
      <Flash note={note}/>
    </section>
    <details className="panel settings-advanced" open={advanced} onToggle={e=>{
      setAdvanced(e.currentTarget.open);if(e.currentTarget.open)setVisitedAdvanced(true);
    }}>
      <summary><span className="settings-icon"><SlidersHorizontal size={22}/></span><h2>高级设置</h2><ChevronDown size={20}/></summary>
      {visitedAdvanced&&<div className="settings-advanced-body">
        {supported&&<>
          <Section title="服务商与连接选项">
            <fieldset className="settings-fields" disabled={!!busy}>
              <label>编辑的服务商<select value={item?.id??''} onChange={e=>switchProvider(e.target.value)}><option value="">新增服务商</option>
                {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
              <label>配置名称<input value={form.name} maxLength={80} onChange={e=>change('name',e.target.value)} placeholder="默认使用地址中的域名"/></label>
              <label>协议<select value={form.protocol} onChange={e=>change('protocol',e.target.value as Protocol)}>{protocolOptions()}</select></label>
              <label>等待时间（秒）<input type="number" min="3" max="120" value={form.timeout||''} onChange={e=>change('timeout',Number(e.target.value))}/></label>
              <label>此服务商的专用代理<input type="password" autoComplete="new-password" value={form.proxy} disabled={form.clearProxy} onChange={e=>change('proxy',e.target.value)} placeholder={item?.proxy_configured?'已保存，留空保留':'可选，HTTP 或 HTTPS 代理地址'}/></label>
            </fieldset>
            {item?.proxy_configured&&<label className="settings-check"><input type="checkbox" checked={form.clearProxy} disabled={!!busy} onChange={e=>change('clearProxy',e.target.checked)}/>清除此服务商的代理</label>}
            <div className="settings-actions"><button className="secondary" disabled={!!busy||!canSave} onClick={save}>保存连接选项</button>
              <button className="secondary" disabled={!!busy} onClick={importLocal}>导入本机 .env.local</button></div>
            <label className="settings-check"><input type="checkbox" checked={consent} disabled={!!busy||!savedSettings||!form.model.trim()} onChange={e=>setConsent(e.target.checked)}/>允许发送一条测试消息，服务商可能收费</label>
            <button className="secondary" disabled={!!busy||!consent||!savedSettings||!form.model.trim()} onClick={testModel}>{busy==='generation'?'等待模型回复…':'测试已保存模型的回复'}</button>
            <Flash note={importNote}/>
          </Section>
          <Section title="多模型分配与 Agent 路由">{providers.length?<fieldset className="settings-routes" disabled={!!busy}>{roleValues().map(role=>{
            const route=routes.find(r=>r.agent===role);
            return <RouteForm key={role} role={role}
              providers={providers} saved={route} catalogs={catalogs} loadModels={loadModels} onSaved={saveRoute}
              onBusy={active=>setBusy(active?'route':'')}/>;
          })}</fieldset>:<p>请先保存一个连接。</p>}</Section>
        </>}
        <Section title="自动分析与预算限制"><BudgetPanel/></Section>
        <Section title="网络与代理"><NetworkPanel/></Section>
        <Section title={'行情导入与每日归档 · '+symbol}><DataPanel key={symbol} symbol={symbol}/><DailyForecastPanel key={symbol} symbol={symbol}/></Section>
        <Section title={'研究工具与高级日志 · '+symbol}><ResearchTools key={symbol} symbol={symbol}
          onBusy={active=>setBusy(active?'research':'')} disabled={!!busy}/></Section>
      </div>}
    </details>
  </div>;
}

type Budget = {state:string; day:string; tokens:number; microusd:number; policy:{daily_tokens:number; daily_microusd:number}|null};
function BudgetPanel() {
  const [budget,setBudget]=useState<Budget|null>(null);
  const [note,setNote]=useState<Note|null>(null);
  const [busy,setBusy]=useState(false);
  useEffect(()=>{
    let active=true;
    api('/agents/automation').then(data=>{if(active)setBudget(data);}).catch(err=>{if(active)setNote({text:errorMessage(err),error:true});});
    return ()=>{active=false;};
  },[]);
  async function transition(action:'resume'|'pause'|'revoke') {
    setBusy(true);setNote(null);
    try{setBudget(await api('/agents/automation/'+action,{}));}
    catch(err){setNote({text:errorMessage(err),error:true});}finally{setBusy(false);}
  }
  const active=budget?.state==='active';
  const paused=budget?.state==='paused';
  return <><Flash note={note}/>{budget?<><p>{active?'已授权盘前自动分析。':paused?'自动分析已暂停。':'自动分析授权已关闭。'}</p>
    {(active||paused)&&budget.policy&&<>
      <dl className="settings-list"><div><dt>每日费用上限</dt><dd>{budget.policy.daily_microusd/1000000} 美元</dd></div>
        <div><dt>每日 Token 上限</dt><dd>{budget.policy.daily_tokens.toLocaleString()}</dd></div>
        <div><dt>今天已使用或预留</dt><dd>{budget.tokens.toLocaleString()} Token · {budget.microusd/1000000} 美元</dd></div></dl>
      <div className="settings-actions"><button className="secondary" disabled={busy} onClick={()=>transition(active?'pause':'resume')}>{active?'暂停自动分析':'按原授权恢复'}</button>
        <button className="secondary" disabled={busy} onClick={()=>transition('revoke')}>撤销授权</button></div>
    </>}</>:!note&&<p role="status">读取授权状态…</p>}</>;
}

function NetworkPanel() {
  const [network,setNetwork]=useState<{mode:string;custom_configured:boolean}|null>(null);
  const [proxy,setProxy]=useState('');
  const [busy,setBusy]=useState(false);
  const [note,setNote]=useState<Note|null>(null);
  useEffect(()=>{
    let active=true;
    api('/network').then(data=>{if(active)setNetwork(data);}).catch(err=>{if(active)setNote({text:errorMessage(err),error:true});});
    return ()=>{active=false;};
  },[]);
  async function save(event:React.FormEvent) {
    event.preventDefault();
    if(!network)return;
    setBusy(true);setNote(null);
    try{setNetwork(await api('/network',{mode:network.mode,proxy:network.mode==='custom'?proxy.trim()||null:null}));
      setProxy('');setNote({text:'网络设置已保存。'});}
    catch(err){setNote({text:errorMessage(err),error:true});}finally{setBusy(false);}
  }
  return <form onSubmit={save}>{network&&<>
    <fieldset className="settings-fields" disabled={busy}><label>境外流量<select value={network.mode} onChange={e=>{setNetwork({...network,mode:e.target.value});setNote(null);}}>
      <option value="system">跟随 Windows 系统代理</option><option value="direct">直接连接</option><option value="custom">使用专用代理</option>
    </select></label>
    {network.mode==='custom'&&<label>代理地址<input type="password" autoComplete="new-password" value={proxy} onChange={e=>setProxy(e.target.value)}
      placeholder={network.custom_configured?'已保存，留空保留':'填写 HTTP 或 HTTPS 代理地址'}/></label>}</fieldset>
    <p className="settings-hint">境内来源与本机服务直接连接。</p>
    <button className="secondary" disabled={busy||(network.mode==='custom'&&!network.custom_configured&&!proxy.trim())}>保存网络设置</button>
  </>}<Flash note={note}/></form>;
}

type MarketInfo = {source?:string;hash?:string;row_count?:number;bars:Array<[string,...number[]]>};
function DataPanel({symbol}:{symbol:string}) {
  const [market,setMarket]=useState<MarketInfo|null>(null);
  const [reload,setReload]=useState(0);
  const [note,setNote]=useState<Note|null>(null);
  const [busy,setBusy]=useState(false);
  const file=useRef<HTMLInputElement>(null);
  useEffect(()=>{
    let active=true;
    api('/market/'+encodeURIComponent(symbol)).then(data=>{if(active)setMarket(data);}).catch(err=>{if(active)setNote({text:errorMessage(err),error:true});});
    return ()=>{active=false;};
  },[symbol,reload]);
  async function ingest(event:React.ChangeEvent<HTMLInputElement>) {
    const csv=event.target.files?.[0];
    if(!csv)return;
    setBusy(true);setNote(null);
    try{
      if(csv.size>3_000_000) throw new Error('请选择 3 MB 以内的 CSV 文件。');
      const data=await api('/import',{symbol,content:await csv.text()});
      setNote({text:'已导入 '+data.rows+' 条日线，截至 '+data.last_date+'。'});setReload(v=>v+1);
    }catch(err){setNote({text:errorMessage(err),error:true});}finally{setBusy(false);if(file.current)file.current.value='';}
  }
  return <><h3>本地行情</h3>{market&&<dl className="settings-list"><div><dt>行情来源</dt><dd>{market.source?.startsWith('https://')?<a href={market.source} target="_blank" rel="noreferrer">查看原始来源</a>:market.source||'暂无'}</dd></div>
    <div><dt>日线记录</dt><dd>{(market.row_count??0).toLocaleString()} 条{market.bars?.length?' · 截至 '+market.bars.at(-1)![0]:''}</dd></div>
    {market.hash&&<div><dt>数据指纹</dt><dd><code>{market.hash}</code></dd></div>}</dl>}
    <p className="settings-hint">CSV 使用 UTF-8 编码，表头为 <code>date, open, high, low, close, volume, adj_close</code>。</p>
    <input type="file" ref={file} hidden accept=".csv,text/csv" onChange={ingest}/>
    <button className="secondary" disabled={busy} onClick={()=>file.current?.click()}>{busy?'正在导入…':'选择 CSV 并导入'}</button><Flash note={note}/>
  </>;
}
type LogEntry={id:string;time:string;task:string;status:string};
function ResearchTools({symbol,onBusy,disabled}:{symbol:string;onBusy:(active:boolean)=>void;disabled:boolean}) {
  const [horizon,setHorizon]=useState(1);
  const [reload,setReload]=useState(0);
  const [logs,setLogs]=useState<LogEntry[]|null>(null);
  const [error,setError]=useState('');
  useEffect(()=>{
    let active=true;
    const query='?symbol='+encodeURIComponent(symbol);
    setError('');
    Promise.all([api('/experiments/tasks'+query),api('/agents/results'+query)]).then(([tasks,results])=>{
      const entries:LogEntry[]=[...tasks.map((t:any)=>({id:t.job,time:t.created,task:'研究实验',status:t.error||
        ({queued:'排队中',running:'执行中',done:'已完成',failed:'失败'} as Record<string,string>)[t.status]||t.status})),
        ...results.map((r:any)=>({id:r.id,time:r.created_at,task:roles[r.agent as keyof typeof roles]||'分析',status:r.model}))];
      if(active)setLogs(entries.sort((a,b)=>b.time.localeCompare(a.time)));
    }).catch(err=>{if(active)setError(errorMessage(err));});
    return ()=>{active=false;};
  },[symbol,reload]);
  return <><label className="settings-field">实验周期<select value={horizon} disabled={disabled} onChange={e=>setHorizon(Number(e.target.value))}>
    {[1,3,5,20].map(n=><option key={n} value={n}>{n} 个交易日</option>)}</select></label>
    <fieldset className="settings-routes" disabled={disabled}><ResearchWorkbench key={symbol+horizon} symbol={symbol}
      horizon={horizon} onBusy={onBusy} onCompleted={()=>setReload(v=>v+1)}/></fieldset>
    <div className="settings-log-title"><h3>最近运行记录</h3><button className="secondary" onClick={()=>setReload(v=>v+1)}>刷新记录</button></div>
    {error?<p role="alert">{error}</p>:logs===null?<p role="status">读取运行记录…</p>:!logs.length?<p>这只股票还没有研究或分析记录。</p>:
    <ul className="settings-log">{logs.map(row=><li key={row.id}><strong>{row.task}</strong><span>{row.status}</span><time>{formatDate(row.time)}</time></li>)}</ul>}
  </>;
}
