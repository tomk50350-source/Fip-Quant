import React, {useEffect, useState} from 'react';
import {ArrowUpRight, Network, Radio, RefreshCcw} from 'lucide-react';
import {api} from './api';
import {EventAgents} from './v04';
import './intelligence.css';

type Protocol = 'auto' | 'responses' | 'chat';
export type Profile = {
  id: number;
  name: string;
  base_url: string;
  api_key: string;
  model: string;
  protocol: Protocol;
};
export function newProfile(id: number): Profile {
  return {id, name: `网关 ${id}`, base_url: '', api_key: '', model: '', protocol: 'auto'};
}
function connection({base_url, api_key, model, protocol}: Profile) {
  return {base_url: base_url.trim(), api_key: api_key.trim(), model: model.trim(), protocol};
}

const categories = {news: '新闻', filing: '公告与财报索引', policy: '政策'};
const sourceNames: Record<string, string> = {
  'google-en': 'Google 新闻（英语）', 'google-zh': 'Google 新闻（中文）',
  'google-filings': 'Google 公告索引', 'google-policy-cn': 'Google 政策索引',
  'sec-edgar': 'SEC EDGAR', 'fed': '美联储', 'gdelt': 'GDELT',
  'eastmoney-news': '东方财富新闻索引', 'cninfo': '巨潮资讯公告索引',
  'gov-cn': '中国政府网', 'nppa-cn': '国家新闻出版署', 'sina-news': '新浪财经公开新闻',
};
const timeNames = {
  publisher_reported: '来源标注时间', provider_reported: '索引标注时间',
  provider_seen: '索引发现时间', official_acceptance: '官方受理时间', unknown: '来源时间未知',
};
const directions = {positive: '偏正面', negative: '偏负面', neutral: '中性', uncertain: '不确定'};

type Category = keyof typeof categories;
type EventItem = {
  id: string; source: string; category: Category; title: string; summary: string; url: string;
  published_at: string | null; reported_date?: string; captured_at: string; time_basis: keyof typeof timeNames;
  available_at?: string; source_links?: {source:string;url:string}[];
};
type SourceReport = {source: string; status: 'ok' | 'failed' | 'skipped'; received?: number; inserted?: number; reason?: string};
type Usage = {input_tokens?: number; output_tokens?: number; prompt_tokens?: number; completion_tokens?: number; total_tokens?: number};
type Analysis = {analysis: {direction: keyof typeof directions; horizon_days: number; reasoning: string; evidence: string}; cached: boolean; usage?: Usage};

function localTime(value: string) {
  return new Date(value).toLocaleString('zh-CN', {hour12: false, timeZoneName: 'short'});
}
function errorMessage(error: unknown) {
  if (!(error instanceof Error)) return '无法连接本机服务';
  const messages: Record<string, string> = {
    'Upstream timeout': '上游连接超时', 'Upstream HTTP 401': '供应商拒绝了密钥（HTTP 401）',
    'Upstream HTTP 429': '供应商限制了调用频率（HTTP 429）',
    'Invalid or unavailable upstream response': '上游不可用或响应格式不兼容，请检查地址和协议。',
    'Invalid cutoff': '请选择有效的查询截止时间。',
  };
  return messages[error.message] ?? error.message;
}
function TokenUsage({usage}: {usage?: Usage | null}) {
  if (!usage) return null;
  const input = usage.input_tokens ?? usage.prompt_tokens;
  const output = usage.output_tokens ?? usage.completion_tokens;
  if (input == null && output == null && usage.total_tokens == null) return null;
  return <small>Token 用量 · 输入 {input ?? '—'} · 输出 {output ?? '—'}{usage.total_tokens != null ? ` · 合计 ${usage.total_tokens}` : ''}</small>;
}

export function MarketIntel({symbol, profiles, openSettings}: {symbol: string; profiles: Profile[]; openSettings: () => void}) {
  const [category, setCategory] = useState<Category | ''>('');
  const [cutoff, setCutoff] = useState('');
  const [rows, setRows] = useState<EventItem[] | null>(null);
  const [receipt, setReceipt] = useState<SourceReport[] | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [syncing, setSyncing] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [syncError, setSyncError] = useState('');
  const [analyses, setAnalyses] = useState<Record<string, Analysis>>({});
  const [analyzing, setAnalyzing] = useState('');
  const [analysisError, setAnalysisError] = useState<{id: string; message: string} | null>(null);
  const [consent, setConsent] = useState(false);
  const ready = profiles.filter(profile => profile.base_url.trim() && profile.api_key.trim() && profile.model.trim());
  const [selectedProfile, setSelectedProfile] = useState(ready[0]?.id);
  const profile = ready.find(item => item.id === selectedProfile) ?? ready[0];

  useEffect(() => {
    let active = true;
    setRows(null);
    setLoadError('');
    const params = new URLSearchParams({symbol});
    if (category) params.set('category', category);
    if (cutoff) params.set('cutoff', new Date(cutoff).toISOString());
    api('/intel/events?' + params).then(data => { if (active) setRows(data); })
      .catch(error => { if (active) setLoadError(errorMessage(error)); });
    return () => { active = false; };
  }, [symbol, category, cutoff, refresh]);

  async function sync() {
    setSyncError('');
    setReceipt(null);
    setSyncing(true);
    try {
      const data = await api('/intel/sync', {symbol});
      setReceipt(data.sources);
      setRefresh(value => value + 1);
    } catch (error) {
      setSyncError(errorMessage(error));
    } finally {
      setSyncing(false);
    }
  }

  async function analyze(id: string) {
    if (!profile || !consent || cutoff) return;
    setAnalysisError(null);
    setAnalyzing(id);
    try {
      const result = await api('/ai/analyze', {...connection(profile), event_id: id, consent});
      setAnalyses(previous => ({...previous, [id]: result}));
    } catch (error) {
      setAnalysisError({id, message: errorMessage(error)});
    } finally {
      setAnalyzing('');
    }
  }

  return <section className="panel stand">
    <div className="panelTop">
      <div><h2>已采集情报</h2><small>公开来源的标题、链接和时间</small></div>
      <button className="primary" disabled={syncing} onClick={sync}>
        <RefreshCcw size={15} className={syncing ? 'spin' : ''}/>{syncing ? '同步中' : '同步情报'}
      </button>
    </div>
    {syncError && <div className="intelNotice" role="alert">{syncError}</div>}
    {receipt && <div className="intelReceipts" role="status" aria-label="来源同步结果">
      {receipt.map(item => <div key={item.source}>
        <b>{sourceNames[item.source] ?? item.source}</b>
        <span>{item.status === 'ok' ? `收到 ${item.received} 条 · 新增 ${item.inserted} 条` : item.status === 'skipped' ? '已跳过 · 需配置 SEC 联系邮箱' : `失败 · ${errorMessage(new Error(item.reason))}`}</span>
      </div>)}
    </div>}
    <div className="intelToolbar">
      <div className="seg" aria-label="情报类别">
        {['', ...Object.keys(categories)].map(value => <button key={value} aria-pressed={category === value}
          onClick={() => setCategory(value as Category | '')}>{value ? categories[value as Category] : '全部'}</button>)}
      </div>
      <div className="intelCutoff"><label>查询截止（本地时间）<input type="datetime-local" value={cutoff}
        onChange={event => {setCutoff(event.target.value); setConsent(false);}}/></label>
        {cutoff && <button className="linkBtn" onClick={() => setCutoff('')}>返回当前</button>}
      </div>
    </div>
    {cutoff ? <div className="intelNotice">只显示该时点已经采集的记录。历史视图关闭 AI 分析。</div> :
      <div className="intelToolbar intelAnalysisSettings">
        {profile ? <>
          <label>事件分析网关 <select value={profile.id} disabled={!!analyzing} onChange={event => {
            setSelectedProfile(Number(event.target.value)); setConsent(false); setAnalyses({}); setAnalysisError(null);
          }}>{ready.map(item => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
          <label className="intelConsent"><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)}/>同意发送标题与摘要，供应商可能收费</label>
        </> : <button className="linkBtn" onClick={openSettings}>在系统设置配置 AI 网关</button>}
      </div>}
    {loadError ? <div className="emptySmall" role="alert">{loadError}</div> : !rows ?
      <div className="emptySmall" role="status">读取本地情报…</div> : !rows.length ?
      <div className="emptySmall">所选类别和时点暂无已采集记录。</div> : rows.map(item => {
        const result = cutoff ? undefined : analyses[item.id];
        return <article className="intelEvent" key={item.id}>
          <div className="intelMeta"><span>{categories[item.category]}</span><span>{sourceNames[item.source] ?? item.source}</span>
            <span>{item.reported_date ? `披露日期 · ${item.reported_date}（具体时间未知）` : `${timeNames[item.time_basis]}${item.published_at ? ` · ${localTime(item.published_at)}` : ''}`}</span></div>
          <h3><a href={item.url} target="_blank" rel="noreferrer">{item.title} <ArrowUpRight size={14}/></a></h3>
          {item.summary && <p>{item.summary}</p>}
          {(item.source_links?.length??0)>1&&<details className="v04Agent"><summary>同一事件的 {item.source_links!.length} 个来源</summary>
            {item.source_links!.map(link=><p key={link.source+link.url}><a href={link.url} target="_blank" rel="noreferrer">{sourceNames[link.source]??link.source}</a></p>)}</details>}
          <div className="intelEventFoot"><small>首次采集 · {localTime(item.captured_at)}</small>
            {!cutoff && profile && <button className="ghost" disabled={!consent || !!analyzing} onClick={() => analyze(item.id)}>
              {analyzing === item.id ? '分析中' : 'AI 分析'}</button>}
          </div>
          {!cutoff&&<EventAgents symbol={symbol} id={item.id}/>}
          {!cutoff && analysisError?.id === item.id && <p role="alert">{analysisError.message}</p>}
          {result && <div className="intelResult">
            <strong>{directions[result.analysis.direction]} · {result.analysis.horizon_days} 个交易日 · {result.cached ? '已保存结果' : '本次生成'}</strong>
            <p>{result.analysis.reasoning}</p><p>来源摘录「{result.analysis.evidence}」</p>
            <small>事件假设，仅供查阅，未用于预测或回测。</small><TokenUsage usage={result.usage}/>
          </div>}
        </article>;
    })}
    <div className="panelFoot"><Radio size={14}/> 公开来源可能漏报。公告条目提供索引和链接，财务字段尚未提取。</div>
  </section>;
}

export function GatewaySettings({profiles, update, add, remove}: {
  profiles: Profile[]; update: (profile: Profile) => void; add: () => number; remove: (id: number) => void;
}) {
  const [selected, setSelected] = useState(profiles[0].id);
  const profile = profiles.find(item => item.id === selected) ?? profiles[0];
  return <section className="panel stand">
    <div className="panelTop"><div><h2>AI API 管理</h2><small>OpenAI 兼容网关</small></div><Network size={18}/></div>
    <div className="settingContent">
      <div className="intelToolbar gatewaySwitch">
        <label>服务配置 <select value={profile.id} onChange={event => setSelected(Number(event.target.value))}>
          {profiles.map(item => <option key={item.id} value={item.id}>{item.name || `网关 ${item.id}`}</option>)}
        </select></label>
        <button className="ghost" onClick={() => setSelected(add())}>添加配置</button>
        <button className="ghost" disabled={profiles.length === 1} onClick={() => remove(profile.id)}>移除当前配置</button>
      </div>
      <GatewayForm key={profile.id} profile={profile} update={update}/>
    </div>
  </section>;
}

function GatewayForm({profile, update}: {profile: Profile; update: (item: Profile) => void}) {
  const [models, setModels] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<{protocol: string; exact_ok: boolean; usage?: Usage} | null>(null);

  function change<K extends 'name' | 'base_url' | 'api_key' | 'model' | 'protocol'>(field: K, value: Profile[K]) {
    update({...profile, [field]: value});
    setResult(null);
    setError('');
    if (field === 'base_url' || field === 'api_key') setModels(null);
  }

  async function request(action: 'models' | 'test') {
    setError('');
    setResult(null);
    setBusy(true);
    try {
      const data = await api('/ai/' + action, connection(profile));
      if (action === 'models') setModels(data.models);
      else setResult(data);
    } catch (error) {
      setError(errorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  const connected = !!(profile.base_url.trim() && profile.api_key.trim());
  return <>
    <fieldset className="gatewayFields" disabled={busy}>
      <label>配置名称<input value={profile.name} maxLength={60} onChange={event => change('name', event.target.value)}/></label>
      <label>网关 URL<input type="url" autoComplete="off" placeholder="https://api.example.com/v1" maxLength={1000}
        value={profile.base_url} onChange={event => change('base_url', event.target.value)}/></label>
      <label>API Key<input type="password" autoComplete="off" spellCheck={false} maxLength={4096}
        value={profile.api_key} onChange={event => change('api_key', event.target.value)}/></label>
      <label>调用协议<select value={profile.protocol} onChange={event => change('protocol', event.target.value as Protocol)}>
        <option value="auto">自动</option><option value="responses">Responses</option><option value="chat">Chat Completions</option>
      </select></label>
      <label>模型 ID<input placeholder="手动输入模型 ID" maxLength={250}
        value={profile.model} onChange={event => change('model', event.target.value)}/></label>
      {!!models?.length && <label>已发现模型 <select value="" onChange={event => change('model', event.target.value)}>
        <option value="" disabled>选择并填入模型 ID</option>{models.map(model => <option key={model}>{model}</option>)}
      </select></label>}
    </fieldset>
    <p>配置和密钥保留在当前页面内存中，刷新后清空。公网网关使用 HTTPS。</p>
    <label className="intelConsent"><input type="checkbox" checked={accepted} onChange={event => setAccepted(event.target.checked)}/>我同意测试请求，供应商可能收费</label>
    <div className="actions left">
      <button className="ghost" disabled={!connected || busy} onClick={() => request('models')}>发现模型</button>
      <button className="primary" disabled={!connected || !profile.model.trim() || !accepted || busy} onClick={() => request('test')}>测试连接</button>
      <button className="linkBtn" disabled={!profile.api_key || busy} onClick={() => change('api_key', '')}>清除密钥</button>
    </div>
    {busy && <p role="status">等待网关响应…</p>}
    {error && <div className="intelNotice" role="alert">{error}</div>}
    {models && <p role="status">已发现 {models.length} 个模型，可选用或手动输入。</p>}
    {result && <div className="intelResult" role="status">
      收到文本 · {result.protocol === 'chat' ? 'Chat Completions' : 'Responses'} · {result.exact_ok ? '符合测试预期' : '响应内容与测试预期不同'}
      <TokenUsage usage={result.usage}/>
    </div>}
  </>;
}
