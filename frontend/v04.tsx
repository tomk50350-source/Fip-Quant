import React, {useEffect, useState} from 'react';
import {api} from './api';
import './v04.css';

export const roles = {intelligence: '情报 Agent', audit: '审核 Agent', research: '研究 Agent'};
const protocolLabels = {auto: '自动', responses: 'Responses', chat: 'Chat Completions'};
const fields: Record<string, string> = {
  hypothesis: '假设', data: '所需数据', method: '检验方法', reject_if: '否决条件',
};
const labels: Record<string, string> = {

  outside_window:'当前在盘前窗口之外，若无到期记录则跳过', already_recorded:'本次预测已保存',
  waiting_for_freeze:'已进入采集窗口，等待盘前冻结',
  completed:'已完成', waiting_for_data_or_cutoff:'等待可用日线，或已超过盘前截止时间'};
export type Role = keyof typeof roles;
export type Protocol = keyof typeof protocolLabels;
export type Provider = {id: string; name: string; base_url: string; model: string; protocol: Protocol; timeout: number; proxy_configured: boolean};
export type Route = {agent: Role; provider: string; model: string; protocol: Protocol | null};
export type ModelCatalog = {models: string[]; loading: boolean; error?: string};
export type LoadModels = (provider: string, refresh?: boolean) => void;

export function formatDate(value?: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—';
}
export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : '本机服务暂时不可用。';
}
export function protocolOptions() {
  return Object.entries(protocolLabels).map(([key,name])=><option value={key} key={key}>{name}</option>);
}
export function roleValues() {
  return Object.keys(roles) as Role[];
}
function renderRecord(record: any) {
  return Object.entries(record).map(([key,value]) => <div key={key}><dt>{fields[key]??key}</dt><dd>{String(value)}</dd></div>);
}

export function ModelPicker({label,provider,catalog,loadModels,value,onChange}: {
  label: string; provider: string; catalog?: ModelCatalog; loadModels: LoadModels; value: string; onChange: (value:string)=>void;
}) {
  const [manual,setManual]=useState(false);
  useEffect(()=>{loadModels(provider);},[provider,loadModels]);
  const models=catalog?.models??[];
  const placeholder=catalog?.error?'模型列表暂不可用':
    catalog?.loading?'正在加载模型…':models.length?'请选择模型':!provider?'测试连接后选择':'暂无可选模型';
  return <div className="v04ModelPicker">
    <label>{label}<select aria-label={label} title={catalog?.error} value={manual?'manual':value?'model:'+value:''} onChange={event=>{
      const next=event.target.value;
      setManual(next==='manual');
      if(next!=='manual') onChange(next.slice(6));
    }}>
      <option value="">{placeholder}</option>
      {value&&!models.includes(value)&&<option value={'model:'+value}>{value}（当前值）</option>}
      {models.map(id=><option key={id} value={'model:'+id}>{id}</option>)}
      <option value="manual">手动输入…</option>
    </select></label>
    {manual&&<label>手动输入模型 ID<input value={value} onChange={event=>onChange(event.target.value)} maxLength={250}/></label>}
  </div>;
}

export function RouteForm({role,providers,saved,catalogs,loadModels,onSaved,onBusy}:{role:Role;providers:Provider[];saved?:Route;
  catalogs:Record<string,ModelCatalog>;loadModels:LoadModels;onSaved:(route:Route)=>void;onBusy:(active:boolean)=>void}) {
  const [provider,setProvider]=useState(saved?.provider??providers[0]?.id??'');
  const [model,setModel]=useState(saved?.model??'');
  const [protocol,setProtocol]=useState(saved?.protocol??'');
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  useEffect(()=>{
    setProvider(saved?.provider??providers[0]?.id??'');
    setModel(saved?.model??'');
    setProtocol(saved?.protocol??'');
  },[saved?.provider,saved?.model,saved?.protocol,providers[0]?.id]);
  async function save() {
    setBusy(true);onBusy(true);setNotice('');
    try{onSaved(await api('/agents/routes/'+role,{provider,model,protocol:protocol||null}));setNotice('已保存');}
    catch(err){setNotice(errorMessage(err));}finally{setBusy(false);onBusy(false);}
  }
  return <div className="v04Route">
    <strong>{roles[role]}</strong>
    <label>服务商<select value={provider} onChange={e=>{setProvider(e.target.value);setModel('');setNotice('');}}>
      {providers.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
    <ModelPicker key={provider} label="模型" provider={provider} catalog={catalogs[provider]} loadModels={loadModels} value={model} onChange={setModel}/>
    <label>协议<select value={protocol} onChange={e=>setProtocol(e.target.value as Protocol|'')}><option value="">服务商默认</option>{protocolOptions()}</select></label>
    <button className="ghost" disabled={busy||!provider||!model.trim()} onClick={save}>保存路由</button>
    {notice&&<small role="status">{notice}</small>}
  </div>;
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

export function ResearchWorkbench({symbol,horizon,onCompleted,onBusy}:{symbol:string;horizon:number;onCompleted:()=>void;onBusy:(active:boolean)=>void}) {
  const [pool,setPool]=useState<any[]>([]);
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState('');
  const [reply,setReply]=useState<any>(null);
  useEffect(()=>{let current=true;api('/research-pool?symbol='+symbol).then(data=>{if(current)setPool(data.items);}).catch(()=>{});return()=>{current=false;};},[symbol]);
  async function run(action:'pool'|'no-ai'|'verified-ai'|'market-state'|'research'|'research-task') {
    setBusy(true);onBusy(true);setNotice('');
    try {
      if(action==='research') {setReply(await api('/agents/run',{symbol,agent:'research',consent}));onCompleted();}
      else {
        const job=action==='pool'?await api('/research-pool/sync',{symbol}):action==='research-task'?
          await api('/experiments/tasks',{symbol,horizon,mode:'no-ai',agent_result:reply.id}):await api('/backtests',{symbol,horizon,mode:action});
        const result=await waitJob(job.id);setNotice(result.message);
        if(action==='pool') setPool((await api('/research-pool?symbol='+symbol)).items);
        else onCompleted();
      }
    }catch(err){setNotice(errorMessage(err));}finally{setBusy(false);onBusy(false);}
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
      <div className="v04Actions"><label className="settings-check"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>同意发送回测摘要给研究模型，可能收费</label>
        <button className="ghost" disabled={busy||!consent} onClick={()=>run('research')}>研究 Agent</button></div>
      {notice&&<p role="status">{notice}</p>}
      {reply&&<div className="settings-feedback"><dl className="v04Record">{renderRecord(reply.result)}</dl>
        {reply.symbol===symbol&&<button className="ghost" disabled={busy} onClick={()=>run('research-task')}>关联并运行无 AI 对照</button>}
      </div>}
    </div>
  </section>;
}

export function DailyForecastPanel({symbol}:{symbol:string}) {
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
      {schedule&&<><p>{schedule.window}</p><button className="ghost" disabled={busy} onClick={change}>{schedule.enabled?'暂停该标的的自动档案':'启用该标的的自动档案'}</button></>}
      {error&&<p role="alert">{error}</p>}
      {payload?.latest_check&&<p>最近检查 {formatDate(payload.latest_check.checked_at)} · {labels[payload.latest_check.status]??payload.latest_check.status}</p>}
    </div>
  </section>;
}
