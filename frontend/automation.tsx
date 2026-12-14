import React, {useEffect, useState} from 'react';
import {Clock3} from 'lucide-react';
import {api} from './api';
import {errorMessage, roles} from './v04';
import type {Protocol, Provider, Route} from './v04';

const tasks = ['intelligence','audit'] as const;
type Task = typeof tasks[number];
type Rates = {input:number; output:number};
type Assignment = {provider:string; revision:string; model:string; protocol:Protocol; problem?:string};
type Budget = {
  state:string; authorization_id:number; tokens:number; microusd:number;
  current_routes:Record<Task,Assignment>;
  policy:null | {symbols:string[]; daily_tokens:number; daily_microusd:number; max_events:number;
    routes:Record<Task,Assignment>; prices:Record<Task,Rates>};
};
type Props = {symbol:string; providers:Provider[]; routes:Route[]; disabled:boolean};
type Stock = {symbol:string; name:string};

export function AutomationPanel({symbol, providers, routes, disabled}:Props) {
  const [budget,setBudget]=useState<Budget|null>(null);
  const [stocks,setStocks]=useState<Stock[]>([]);
  const [editing,setEditing]=useState(false);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const [reload,setReload]=useState(0);
  useEffect(()=>{
    let live=true;
    setEditing(false);
    setBudget(null);
    setError('');
    Promise.all([api('/agents/automation'),api('/instruments')]).then(([status,list])=>{
      if(live){setBudget(status);setStocks(list);}
    }).catch(err=>{if(live)setError(errorMessage(err));});
    return ()=>{live=false;};
  },[providers,routes,reload]);
  async function submit(action:string, body:object={}) {
    setBusy(true);
    setError('');
    try {
      setBudget(await api('/agents/automation'+action,body));
      setEditing(false);
    } catch(err) {setError(errorMessage(err));}
    finally {setBusy(false);}
  }
  const active=budget?.state==='active';
  const paused=budget?.state==='paused';
  const policy=budget?.policy;
  const changed=budget && policy && tasks.some(role=>policy.routes[role].revision!==budget.current_routes[role].revision);
  const missing=budget && tasks.some(role=>budget.current_routes[role].problem);
  const locked=disabled||busy;
  return <section className="panel settings-card">
    <div className="settings-heading"><span className="settings-icon"><Clock3 size={23}/></span>
      <div><h2>盘前 AI 自动分析</h2>
        <p>{!budget?'正在核对设置…':active?'已授权':paused?'已暂停':'未开启'} · 解读新闻并核对证据，需保持本机程序运行。</p>
      </div>
    </div>
    {budget && <>
      <dl className="settings-list">
        {tasks.map(role=>{
          const route=budget.current_routes[role];
          const provider=providers.find(p=>p.id===route.provider);
          return <div key={role}><dt>{roles[role]}</dt><dd>{route.problem==='missing_route'?'尚未分配模型':
            [provider?.name,route.model,route.problem?'无法读取密钥，请在原 Windows 账户核对配置':''].filter(Boolean).join(' · ')}</dd></div>;
        })}
        {(active||paused)&&policy&&<>
          <div><dt>已授权股票</dt><dd>{policy.symbols.join('、')}</dd></div>
          <div><dt>今日已用及预留</dt><dd>{budget.tokens} / {policy.daily_tokens} Token ·
            ${budget.microusd/1e6} / ${policy.daily_microusd/1e6}</dd></div>
        </>}
      </dl>
      {missing?<p className="settings-hint">先保存连接并分配情报和审核模型。可勾选“同时将此模型用于全部分析任务”。</p>:
        changed&&(active||paused)&&<p role="alert">连接或模型已变更，请重新确认预算和授权。</p>}
      {!editing && <div className="settings-actions">
        <button className="primary" disabled={locked||!!missing} onClick={()=>setEditing(true)}>
          {active||paused?'调整授权与预算':'设置预算并开启'}</button>
        {(active||paused)&&<>
          <button className="secondary" disabled={locked||(paused&&!!(changed||missing))}
            onClick={()=>submit(active?'/pause':'/resume')}>{active?'暂停自动分析':'按原授权恢复'}</button>
          <button className="secondary" disabled={locked} onClick={()=>submit('/revoke')}>撤销授权</button>
        </>}
      </div>}
      {editing&&<GrantForm budget={budget} stocks={stocks} symbol={symbol} disabled={locked}
        cancel={()=>{setEditing(false);setError('');}} save={body=>submit('',body)}/>}
    </>}
    {error&&<p className="settings-feedback is-error" role="alert">{error}
      <button className="secondary" disabled={locked} onClick={()=>setReload(n=>n+1)}>重新读取</button></p>}
  </section>;
}

function GrantForm({budget,stocks,symbol,disabled,cancel,save}:{
  budget:Budget; stocks:Stock[]; symbol:string; disabled:boolean; cancel:()=>void; save:(body:object)=>void;
}) {
  const policy=budget.policy;
  const [confirmed,setConfirmed]=useState(false);
  function grant(event:React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if(!confirmed||disabled)return;
    const fields=new FormData(event.currentTarget);
    const micro=(key:string)=>Math.round(Number(fields.get(key))*1e6);
    save({
      confirmed,enable_schedule:true,symbols:fields.getAll('stock'),expected_authorization:budget.authorization_id,
      daily_tokens:Number(fields.get('tokens')),daily_microusd:micro('budget'),max_events:Number(fields.get('events')),
      protocols:Object.fromEntries(tasks.map(role=>[role,fields.get(role)])),
      expected_routes:Object.fromEntries(tasks.map(role=>[role,budget.current_routes[role].revision])),
      prices:Object.fromEntries(tasks.map(role=>[role,{input:micro(role+'In'),output:micro(role+'Out')}]))
    });
    setConfirmed(false);
  }
  return <form onSubmit={grant}>
    <fieldset className="settings-routes" disabled={disabled}>
      <div onChange={()=>setConfirmed(false)}>
        <h3>选择股票并启用每日盘前归档</h3>
        <p className="settings-hint">本次选择会替换原授权名单。取消 AI 授权后，已开启的行情归档仍会运行。</p>
        <div className="settings-actions">{stocks.map(stock=><label className="settings-check" key={stock.symbol}>
          <input type="checkbox" name="stock" value={stock.symbol} defaultChecked={policy?policy.symbols.includes(stock.symbol):symbol===stock.symbol}/>
          {stock.name} · {stock.symbol}</label>)}</div>
        <p>所有选中股票共用每日预算，按北京时间零点重置。每条新闻最多调用两次。</p>
        <div className="settings-fields">
          <label>每日费用上限（美元）<input name="budget" type="number" step="0.000001" min="0.000001" max="10"
            defaultValue={policy?policy.daily_microusd/1e6:''} required/></label>
          <label>每日 Token 上限<input name="tokens" type="number" min="1" max="2000000" defaultValue={policy?.daily_tokens??20000} required/></label>
          <label>每股每天最多分析几条新闻<input name="events" type="number" min="1" max="5" defaultValue={policy?.max_events??1} required/></label>
        </div>
        <p>按服务商报价填写每百万 Token 最高单价。免费本地模型可填 0。费用按填报价格估算。</p>
        {tasks.map(role=>{
          const route=budget.current_routes[role];
          const prior=policy?.routes[role].revision===route.revision?policy:null;
          const price=prior?.prices[role];
          return <div key={role}>
            <p><strong>{roles[role]} · {route.model}</strong></p>
            <div className="settings-fields">
              <label>盘前调用协议<select name={role} required defaultValue={route.protocol==='auto'?prior?.routes[role].protocol??'':route.protocol}>
                {route.protocol==='auto'&&<option value="">请选择已测试的协议</option>}
                {route.protocol!=='chat'&&<option value="responses">Responses</option>}
                {route.protocol!=='responses'&&<option value="chat">Chat Completions</option>}
              </select></label>
              <label>输入单价（美元）<input name={role+'In'} type="number" step="0.000001" min="0" max="1000"
                defaultValue={price?price.input/1e6:''} required/></label>
              <label>输出单价（美元）<input name={role+'Out'} type="number" step="0.000001" min="0" max="1000"
                defaultValue={price?price.output/1e6:''} required/></label>
            </div>
          </div>;
        })}
      </div>
      <label className="settings-check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>
        同意按以上范围自动发送新闻与解读，接受可能产生的 API 费用并启用盘前归档。</label>
      <div className="settings-actions"><button className="primary" disabled={!confirmed}>确认授权并启动</button>
        <button type="button" className="secondary" onClick={cancel}>取消</button></div>
    </fieldset>
  </form>;
}
