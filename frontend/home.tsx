import React, {useCallback, useEffect, useRef, useState} from 'react';
import {CandlestickSeries, ColorType, createChart, CrosshairMode, HistogramSeries} from 'lightweight-charts';
import {ArrowUpRight, CalendarDays, ChartCandlestick, ListChecks, ChevronDown, CircleAlert,
  CircleCheck, Clock3, FileText, LoaderCircle, Newspaper, RefreshCw, ShieldAlert, Sparkles, TrendingUp} from 'lucide-react';
import {api} from './api';
import type {Instrument} from './watchlist';
import './home.css';

type Bar = [string, number, number, number, number, number, number];
type Market = {bars: Bar[]; hash?: string};
type News = {title: string; url: string; published_at?: string; reported_date?: string; captured_at: string};
type Filing = {title: string; period: string; url: string; reported_date?: string; metrics: {
  metric: string; basis: string; value: number; unit: string;
}[]};
type Reference = {as_of: string; target: string; price: number; probability: number; lo: number; hi: number;
  weights?: Record<string, number>; probability_gate?: {status: string}; component_models?: {price: string; probability: string};
  news_direction?: {direction:'up'|'down'} | null;
  shadows?: Record<string, {status: string; reason?:string}>};
type Research = {stale: boolean; result: {snapshot: Reference | null; data_hash: string} | null};
type PriceSource = 'baseline' | 'without_ai' | 'reviewed_input' | 'unconfirmed' | 'study';
type Archive = {
  items: {horizon: number; forecast: Reference; issued_session: string; price_ai_source?: PriceSource;
    outcome?: {news_direction_hit?:boolean}|null}[];
  latest_automation?: {session:string; status:string; news_ok:boolean; completed:number; detail?:string};
  schedule_enabled:boolean;
};
const roles = {intelligence: ['新闻解读', '整理报道中与公司有关的消息。'], audit: ['证据核对', '对照原文，检查解读有没有依据。'],
  research: ['研究复盘', '根据以往的误差提出实验建议。']} as const;
type Role = keyof typeof roles;
type Activity = {roles: Record<Role, {completed: number; configured_model: string | null; last_completed: string | null;
  last_model: string | null; last_excerpt: string | null}>;
  automatic_permission: 'active' | 'disabled' | 'paused' | 'revoked' | 'outside_scope'; one_day_experiments: Record<string, number>};
type Receipt = {category?: string; status: string};
type Source = 'market' | 'news' | 'filing';
type Status = {label: string; mode: 'waiting' | 'busy' | 'ok' | 'partial'};
type HomeProps = {instrument: Instrument; items: Instrument[]; onSelect: (symbol: string) => void; onAdd: () => void;
  onBusyChange: (busy: boolean) => void; onDataChange: () => void};

const sources: Source[] = ['market', 'news', 'filing'];
const sourceNames = {market: '行情', news: '新闻', filing: '财报'};
const emptyBars: Bar[] = [];
const supportedFilings = (symbol: string) => symbol === 'BILI' || symbol === '600487.SH';
const formatNumber = (value: number) => value.toLocaleString('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const quote = (value: number | undefined, unit: string) => value == null ? '—' : unit + formatNumber(value);
const failureMessage = (error: unknown) => error instanceof Error ? error.message : '连接本机服务失败，请重试。';

async function read<T>(path: string): Promise<{value?: T; error?: string}> {
  try { return {value: await api(path)}; }
  catch (error) { return {error: failureMessage(error)}; }
}

async function loadHome(symbol: string) {
  const stock = encodeURIComponent(symbol);
  const [market, news, filing, research, archive, activity] = await Promise.all([
    read<Market>('/market/' + stock),
    read<{items: News[]}>('/intel/news?scope=all&limit=30&symbol=' + stock),
    read<Filing[]>('/fundamentals?symbol=' + stock),
    read<Research>('/research/' + stock + '/1'),
    read<Archive>('/predictions?symbol=' + stock),
    read<Activity>('/agents/activity?symbol=' + stock),
  ]);
  return {market, news: {value: news.value?.items, error: news.error}, filing, research, archive, activity};
}
type HomeData = Awaited<ReturnType<typeof loadHome>>;

async function runJob(path: string, body: object) {
  const {id} = await api(path, body);
  for (let attempt = 0; attempt < 300; attempt++) {
    const job = await api('/jobs/' + encodeURIComponent(id));
    if (job.status === 'done') return job.summary;
    if (job.status === 'failed') throw new Error(job.error || '处理失败，请重试。');
    await new Promise(resolve => setTimeout(resolve, 850));
  }
  throw new Error('后台仍在处理，请稍后重新打开本页查看。');
}

function currentReference(data: HomeData | null) {
  const market = data?.market.value;
  const lastDate = market?.bars.at(-1)?.[0];
  if (!lastDate) return null;
  const saved = data?.archive.value?.items.find(item => item.horizon === 1 && item.forecast.as_of === lastDate);
  if (saved) return {reference: saved.forecast, archived: true, priceSource: saved.price_ai_source ?? 'unconfirmed' as PriceSource};
  const study = data?.research.value;
  if (!study?.stale && study?.result?.data_hash === market?.hash && study?.result?.snapshot?.as_of === lastDate)
    return {reference: study.result.snapshot, archived: false, priceSource: 'study' as const};
  return null;
}

function localStatus(source: Source, data: HomeData | null, stock: string): Status {
  if (source === 'filing' && !supportedFilings(stock)) return {label: '财报正文暂未接入', mode: 'waiting'};
  if (!data) return {label: '正在读取' + sourceNames[source], mode: 'busy'};
  if (data[source].error) return {label: sourceNames[source] + '读取失败', mode: 'partial'};
  const available = source === 'market' ? data.market.value?.bars.length : data[source].value?.length;
  if (!available) return {label: sourceNames[source] + '待更新', mode: 'waiting'};
  return {label: {market: '已读取收盘行情', news: '已读取本地新闻', filing: '已读取本地财报'}[source], mode: 'ok'};
}

function reportStatus(source: 'news' | 'filing', receipts: Receipt[]): Status {
  const results = source === 'news' ? receipts.filter(row => row.category === 'news') : receipts;
  const ok = results.filter(row => row.status === 'ok').length;
  if (!ok) return {label: sourceNames[source] + '来源未能更新', mode: 'partial'};
  if (ok < results.length) return {label: '已检查部分' + sourceNames[source] + '来源', mode: 'partial'};
  return {label: source === 'news' ? '已检查最近新闻' : '已检查财报与公告', mode: 'ok'};
}

function PriceChart({bars, region, currency}: {bars: Bar[]; region: string; currency: string}) {
  const host = useRef<HTMLDivElement>(null);
  const [months, setMonths] = useState(3);
  useEffect(() => {
    if (!host.current || !bars.length) return;
    const style = getComputedStyle(host.current);
    const color = (token: string) => style.getPropertyValue(token).trim();
    const up = color(region === 'CN' ? '--chart-red' : '--chart-green');
    const down = color(region === 'CN' ? '--chart-green' : '--chart-red');
    const chart = createChart(host.current, {
      autoSize: true,
      layout: {background: {type: ColorType.Solid, color: '#ffffff'}, textColor: '#586573',
        fontFamily: '"Segoe UI", "Microsoft YaHei", sans-serif', fontSize: 13},
      grid: {vertLines: {color: '#f0f3f6'}, horzLines: {color: '#e9eef2'}},
      rightPriceScale: {borderVisible: false, scaleMargins: {top: .12, bottom: .25}},
      timeScale: {borderColor: '#e6eaf0', fixLeftEdge: true, fixRightEdge: true},
      handleScroll: false, handleScale: false, crosshair: {mode: CrosshairMode.Normal},
      localization: {locale: 'zh-CN', dateFormat: 'yyyy-MM-dd'},
    });
    const series = chart.addSeries(CandlestickSeries, {upColor: up, downColor: down, wickUpColor: up,
      wickDownColor: down, borderVisible: false, priceLineColor: color('--chart-marker')});
    const volume = chart.addSeries(HistogramSeries, {priceScaleId: '', priceFormat: {type: 'volume'},
      lastValueVisible: false, priceLineVisible: false});
    volume.priceScale().applyOptions({scaleMargins: {top: .82, bottom: .01}});
    const last = new Date(bars[bars.length - 1][0] + 'T00:00:00Z');
    const since = new Date(Date.UTC(last.getUTCFullYear(), last.getUTCMonth() - months, 1));
    const monthEnd = new Date(Date.UTC(since.getUTCFullYear(), since.getUTCMonth() + 1, 0)).getUTCDate();
    since.setUTCDate(Math.min(last.getUTCDate(), monthEnd));
    const startDate = since.toISOString().slice(0, 10);
    const visible = bars.filter(row => row[0] >= startDate);
    series.setData(visible.map(([time, open, high, low, close]) => ({time, open, high, low, close})));
    volume.setData(visible.map(([time, open, , , close, value]) => ({time, value, color: (close >= open ? up : down) + '68'})));
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [bars, region, months]);
  return <section className="home-chart panel">
    <header><div><h2>股价走势</h2><p>日线与成交量 · {currency === 'USD' ? '美元' : '人民币'}</p></div>
      <div className="home-ranges" aria-label="图表时间范围">{[1, 3, 6].map(n =>
        <button key={n} type="button" aria-pressed={months === n} onClick={() => setMonths(n)}>近{n}月</button>)}</div>
    </header>
    {bars.length ? <div ref={host} className="home-canvas" role="img" aria-label={`近${months}个月的日线和成交量，最新收盘 ${formatNumber(bars[bars.length - 1][4])}`}/> :
      <div className="home-no-chart"><ChartCandlestick size={32}/><p>更新行情后，这里会显示股价走势。</p></div>}
  </section>;
}

function filingSentence(filing: Filing) {
  const period = filing.period?.replace(/^(\d{4})Q([1-4])$/, '$1 年第$2季度').replace(/^(\d{4})H1$/, '$1 年上半年');
  const revenue = filing.metrics.find(row => row.metric === 'revenue' && ['CNY', 'USD'].includes(row.unit));
  if (!revenue) return '公司已披露财报，可查看原文了解经营情况。';
  const amount = (revenue.value / 1e8).toLocaleString('zh-CN', {maximumFractionDigits: 2});
  const basis = {quarter: '单季', year_to_date: '年内累计', annual: '全年'}[revenue.basis] ?? '';
  return `${period}，${basis}营收 ${amount} 亿${revenue.unit === 'USD' ? '美元' : '元'}。`;
}

function headlineMentionsStock(news: News, instrument: Instrument) {
  // Search the headline itself. Market roundups often mention the company only in their summary.
  const headline = news.title.normalize('NFKC').toLowerCase()
    .replace(/(^|[^a-z0-9])hengtong\s+optic(?:\s*[-‐‑‒–—]\s*|\s+)electric(?![a-z0-9])/g, '$1hengtong optic-electric')
    .replace(/\s[-–|]\s[^–|]{1,48}$/, '');
  const code = instrument.symbol.split('.')[0].toLowerCase();
  const aliases: Record<string, string[]> = {BILI: ['bilibili', 'b站'], '600487.SH': ['hengtong optic-electric']};
  const names = [instrument.name, ...(aliases[instrument.symbol] ?? []), code];
  return names.some(raw => {
    const name = raw.normalize('NFKC').trim().toLowerCase();
    if (!name) return false;
    if (/[\u3400-\u9fff]/.test(name)) return headline.includes(name);
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    if (name.length < 3) return new RegExp('(?:[$]|(?:nyse|nasdaq)\\s*:\\s*)' + escaped + '(?![a-z0-9])').test(headline);
    return new RegExp('(?:^|[^a-z0-9])' + escaped + '(?![a-z0-9])').test(headline);
  });
}

function Evidence({data, instrument, bars, baseline, supported, referenceKind}: {
  data: HomeData | null; instrument: Instrument; bars: Bar[]; baseline: boolean; supported: boolean; referenceKind: 'archive' | 'study' | null;
}) {
  const headlines = data?.news.value ?? [];
  const direct = headlines.find(row => headlineMentionsStock(row, instrument));
  const news = direct ?? headlines[0];
  const filing = data?.filing.value?.[0];
  const last = bars.at(-1), prior = bars.at(-6);
  const change = last && prior && prior[6] > 0 ? (last[6] / prior[6] - 1) * 100 : null;
  const trend = change == null ? '行情还不够，暂时无法比较近期走势。' : Math.abs(change) < .005 ?
    '最近 5 个交易日，股价基本持平。' : `最近 5 个交易日，股价${change > 0 ? '上涨' : '下跌'}了 ${Math.abs(change).toFixed(2)}%。`;
  const newsDate = news?.reported_date ?? news?.published_at?.slice(0, 10);
  const foreign = news && !/[\u3400-\u9fff]/u.test(news.title);
  return <section className="home-evidence panel">
    <header><h2>为什么这样判断？</h2>{referenceKind && <p>{referenceKind === 'study' ? '参考价按行情测算，新闻和财报供对照。' :
      '参考已在盘前保存，下面是目前能查到的资料。'}</p>}</header>
    <div className="home-evidence-row"><span className="home-evidence-icon"><Newspaper/></span><div><h3>最近新闻</h3>
      {news ? <><p><a href={news.url} target="_blank" rel="noreferrer">{direct ? '公司报道' : '市场动态'}{newsDate && ' · ' + newsDate}，
        {foreign ? (direct ? '有一篇英文报道提到了这家公司。' : '收录了一篇关于市场的英文报道。') : news.title} <ArrowUpRight/></a></p>
        {foreign && <details className="home-original"><summary>查看外文原标题</summary><p>{news.title}</p></details>}</> :
        <p>{!data ? '正在读取新闻…' : data.news.error ? '新闻暂时读不到，可重试更新。' : '暂无已收录的新闻。'}</p>}
        <div className="home-news-actions"><a className="home-news-link" href="#intel">查看各来源新闻</a>
          <a className="home-news-link" href="#intel/overseas">查看海外新闻 <ArrowUpRight/></a></div></div></div>
    <div className="home-evidence-row"><span className="home-evidence-icon"><FileText/></span><div><h3>最新财报 / 公告</h3>
      {filing ? <p><a href={filing.url} target="_blank" rel="noreferrer">{filingSentence(filing)} <ArrowUpRight/></a></p> :
        <p>{!supported ? '这只股票暂未接入财报正文。' : data?.filing.error ? '财报暂时读不到，可重试更新。' : '还没有收录到官方财报。'}</p>}</div></div>
    <div className="home-evidence-row"><span className="home-evidence-icon"><TrendingUp/></span><div><h3>近期走势</h3><p>{trend}</p></div></div>
    <div className="home-evidence-row"><span className="home-evidence-icon caution"><ShieldAlert/></span><div><h3>风险提醒</h3>
      <p>{baseline ? '目前沿用最近收盘价作为参考，实际价格仍会波动。' : '股价可能走出参考区间，单条新闻也无法确定涨跌。'}</p></div></div>
  </section>;
}

const automationReasons:Record<string,string> = {
  not_authorized:'当时未获本股授权', no_new_events:'没有新增待审核新闻', missing_key:'无法读取本机密钥',
  route_changed:'连接或模型已更改，请重新授权', route_or_evidence_missing:'请核对模型、密钥和新闻原文',
  daily_limit:'当日剩余预算或 Token 不足', deadline:'已到盘前截止时间', already_attempted:'这条新闻已经尝试过',
  unconfirmed_usage:'当天存在未核实用量，暂停后续调用', unknown_usage:'服务商用量待核实，保留预算预留',
  upstream_or_validation_failed:'请求或结果校验失败', settled:'调用已完成', failed:'自动分析失败', not_run:'未运行自动分析',
};

function PremarketActivity({archive}: {archive:Archive}) {
  const latest=archive.latest_automation;
  const recent=archive.items.filter(item=>item.horizon===1).slice(0,5);
  const judged=recent.filter(item=>typeof item.outcome?.news_direction_hit==='boolean');
  const current=recent[0];
  const signal=current?.forecast.news_direction;
  const trial=current?.forecast.shadows?.['verified-ai'];
  const reason=trial?.reason==='missing_audited_premarket_signal'?'缺少可用的审核信号':
    trial?.reason==='candidate_or_calibration_unavailable'?'候选模型或校准数据暂不可用':
    trial?.reason==='frozen_inputs_changed'?'冻结数据不一致':trial?.reason;
  return <>
    <p>每日归档{archive.schedule_enabled?'已开启':'已关闭'}。<a href="#settings">查看盘前授权与预算</a></p>
    {latest && <p>{latest.session} 盘前完成 {latest.completed} 次 AI 调用 · {automationReasons[latest.status]??'请查看运行记录'}
      {latest.detail&&' · '+latest.detail}{!latest.news_ok&&' · 当次新闻采集未成功'}</p>}
    {current && <>
      <p>最近 {recent.length} 份一日档案中，AI 价格对照 {recent.filter(item=>item.forecast.shadows?.['verified-ai']?.status==='recorded').length} 次，
        正式价格采用 AI {recent.filter(item=>item.price_ai_source==='reviewed_input').length} 次。</p>
      {trial?.status==='unavailable'&&<p>{current.issued_session} 未生成 AI 价格对照。{reason}</p>}
      <p>新闻方向实验 · {current.issued_session} {signal?(signal.direction==='up'?'看涨':'看跌'):'无方向信号'}。
        {judged.length?'最近这些档案中已核验 '+judged.length+' 次，命中 '+judged.filter(item=>item.outcome?.news_direction_hit).length+' 次。':'暂无已核验的方向判断。'}
        取近七天审核通过的新闻情绪均值方向，仅用于对照。</p>
    </>}
  </>;
}

function AIContribution({data, result}: {data: HomeData | null; result: ReturnType<typeof currentReference>}) {
  const source = result?.priceSource;
  const activity = data?.activity.value;
  const used = source === 'reviewed_input';
  const verified = !!source && source !== 'unconfirmed';
  const title = !data ? '正在核对 AI 参与记录…' : !result ? '当前尚无参考价，可查看历史 AI 记录' :
    !verified ? '本次参考价的 AI 参与情况待核实' : used ? '本次参考价采用了 AI 审核过的新闻信息' : '本次参考价未使用 AI';
  const reasons: Record<PriceSource, string> = {
    baseline: '这份盘前记录沿用最近收盘价。', without_ai: '盘前记录采用了使用常规数据的模型。',
    reviewed_input: '盘前计算时，价格模型读入了经过解读并核对的新闻信息。',
    unconfirmed: '现有档案无法核对当时采用的全部输入。', study: '这次手动测算使用收盘行情，来自本地计算。',
  };
  const permissions: Record<Activity['automatic_permission'], string> = {active: '本股已授权', disabled: '尚未授权',
    paused: '授权已暂停', revoked: '授权已撤销', outside_scope: '本股不在授权范围内'};
  return <details className="home-ai panel">
    <summary><span><Sparkles size={18}/><strong>{title}</strong></span><span>查看参与记录 <ChevronDown size={15}/></span></summary>
    <div className="home-ai-body">
      {source && <p>{reasons[source]}{!used && result?.reference.shadows?.['verified-ai']?.status === 'recorded' &&
        '当日另存的 AI 对照结果只供盘后比较。'}</p>}
      {data?.archive.value && <PremarketActivity archive={data.archive.value}/>}
      {activity ? <>
        <p>盘前自动解读和核对{permissions[activity.automatic_permission]}。以下为这只股票在本机保存的业务记录。</p>
        <div className="home-ai-roles">{(Object.keys(roles) as Role[]).map(role => {
          const record = activity.roles[role];
          const verdicts: Record<string,string> = {supported:'原文支持这条解读。', contradicted:'原文与这条解读不符。', unverified:'现有证据不足。'};
          const excerpt = role === 'audit' ? verdicts[record.last_excerpt ?? ''] : record.last_excerpt;
          return <div key={role}><h3>{roles[role][0]}</h3><p>{roles[role][1]}</p>
            <p>{record.completed && record.last_completed ? '本股已完成 ' + record.completed + ' 次，最近一次为 ' +
              new Date(record.last_completed).toLocaleString('zh-CN', {hour12: false, timeZoneName: 'short'}) +
              (record.last_model ? '（' + record.last_model + '）' : '') + '。' : '本股暂无已保存的完成记录。'}</p>
            <p>{record.configured_model ? '当前配置为 ' + record.configured_model : '尚未选择模型'} · {role === 'research' ? '不直接计算参考价' :
              used ? '已核对的信息用于本次测算' : verified ? '本次参考价未采用' : '暂无本次采用证据'}</p>
            {excerpt && <blockquote><strong>{role === 'research' ? '最近研究提出了什么' : role === 'audit' ? '上次核对结果' : '上次保存的解读'}</strong>
              <p>{excerpt}</p></blockquote>}</div>;
        })}</div>
        <p>本股的一日历史实验中，常规行情回放 {activity.one_day_experiments.core ?? 0} 次，
          无 AI 对照 {activity.one_day_experiments['no-ai'] ?? 0} 次，AI 辅助对照 {activity.one_day_experiments['verified-ai'] ?? 0} 次。
          接口联调与模拟测试单独记录。</p>
      </> : <p>{data?.activity.error ? '暂时读不到本股的 AI 工作记录。' : '正在读取本股的 AI 工作记录…'}</p>}
      <a className="home-news-link" href="#intel">去市场情报，选择报道解读与核对 <ArrowUpRight size={15}/></a>
    </div>
  </details>;
}

export function Home(props: HomeProps) {
  return <StockHome key={props.instrument.symbol} {...props}/>;
}

function StockHome({instrument, items, onSelect, onAdd, onBusyChange, onDataChange}: HomeProps) {
  const {symbol, region, currency} = instrument;
  const [data, setData] = useState<HomeData | null>(null);
  const [action, setAction] = useState<'' | 'update' | 'generate'>('');
  const [statuses, setStatuses] = useState<Partial<Record<Source, Status>>>({});
  const [message, setMessage] = useState('');
  const [generated, setGenerated] = useState(false);
  const resultsPanel = useRef<HTMLElement>(null);
  const mounted = useRef(false);
  const ownsBusy = useRef(false);
  const notifyBusy = useRef(onBusyChange);
  notifyBusy.current = onBusyChange;
  const version = useRef(0);
  const refresh = useCallback(async () => {
    const id = ++version.current;
    const value = await loadHome(symbol);
    if (mounted.current && id === version.current) setData(value);
    return value;
  }, [symbol]);
  useEffect(() => {
    mounted.current = true;
    void refresh();
    return () => {
      mounted.current = false;
      if (ownsBusy.current) {ownsBusy.current = false; notifyBusy.current(false);}
    };
  }, [refresh]);

  const bars = data?.market.value?.bars ?? emptyBars;
  const last = bars.at(-1);
  const result = currentReference(data);
  const reference = result?.reference;
  const unit = currency === 'USD' ? '$' : '¥';
  const marketToday = new Intl.DateTimeFormat('en-CA', {timeZone: region === 'CN' ? 'Asia/Shanghai' : 'America/New_York',
    year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date());
  const historical = !!reference && reference.target < marketToday;
  const supported = supportedFilings(symbol);
  const baseline = !!reference && (reference.weights?.M00 === 1 || reference.component_models?.price === 'M00');
  const baseChance = !!reference && (reference.component_models ? reference.component_models.probability === 'M00' :
    reference.probability_gate?.status !== 'active');
  const states = sources.map(source => statuses[source] ?? localStatus(source, data, symbol));
  const busy = !!action;

  function begin(kind: 'update' | 'generate') {
    ownsBusy.current = true;
    setAction(kind);
    onBusyChange(true);
    setMessage('');
    setGenerated(false);
  }
  function finish() {
    if (!ownsBusy.current) return;
    ownsBusy.current = false;
    if (mounted.current) setAction('');
    onBusyChange(false);
  }

  async function update() {
    begin('update');
    async function updatePart(source: Source) {
      const set = (value: Status) => {if (mounted.current) setStatuses(old => ({...old, [source]: value}));};
      if (source === 'filing' && !supported) {set(localStatus(source, data, symbol)); return;}
      set({mode: 'busy', label: '正在更新' + sourceNames[source]});
      try {
        if (source === 'market') {
          const summary = await runJob('/jobs/sync', {symbol});
          set(summary.benchmark_error ? {mode: 'partial', label: '行情已更新，指数暂缺'} : {mode: 'ok', label: '已更新收盘行情'});
        } else {
          const report = await api(source === 'news' ? '/intel/sync' : '/fundamentals/sync', {symbol});
          set(reportStatus(source, report.sources));
        }
      } catch {set({mode: 'partial', label: sourceNames[source] + '更新失败'});}
    }
    try {
      await Promise.all(sources.map(updatePart));
      await refresh();
      if (mounted.current) onDataChange();
    } finally {finish();}
  }

  async function generate() {
    begin('generate');
    try {
      const before = await refresh();
      if (!before.market.value?.bars.length) throw new Error('请先在第 2 步更新行情，再生成参考。');
      if (!currentReference(before)?.archived) await runJob('/backtests', {symbol, horizon: 1});
      const next = currentReference(await refresh());
      if (mounted.current) {
        if (!next) setMessage('现有连续行情不足，暂时无法给出下一交易日的参考。');
        else if (next.reference.target < marketToday) setMessage('现有行情只支持 ' + next.reference.target + ' 的历史参考，请在第 2 步更新行情。');
        else {
          setGenerated(true);
          if (window.matchMedia('(max-width: 600px)').matches) {
            resultsPanel.current?.focus({preventScroll: true});
            resultsPanel.current?.scrollIntoView({block: 'start'});
          }
        }
        onDataChange();
      }
    } catch (error) {if (mounted.current) setMessage(failureMessage(error));}
    finally {finish();}
  }
  const dataError = data && (data.market.error || data.research.error || data.archive.error);
  const statusTitle = action === 'update' ? '正在更新资料' : states.some(s => s.mode === 'partial') ? '部分资料待更新' :
    states.every(s => s.mode === 'ok') && Object.keys(statuses).length ? '资料已更新' : '资料状态';
  const titleDate = new Intl.DateTimeFormat('zh-CN', {month: 'long', day: 'numeric', weekday: 'long'}).format(new Date());

  return <div className="research-home">
    <header className="home-intro"><div><h1 className="page-title">今天怎么使用？</h1><p>只需 3 步，就能获得一只股票的最新参考。</p></div>
      <span className="home-date"><CalendarDays size={17}/>{titleDate}</span></header>
    <div className="home-steps">
      <section className="home-step panel"><h2><span>1</span>选择股票</h2><p>从自选股票中，选一只你想了解的股票。</p>
        <div className="home-stock-select"><select aria-label="选择股票" value={symbol} disabled={busy} onChange={e =>
          e.target.value === '__add' ? onAdd() : onSelect(e.target.value)}>
          {items.map(item => <option key={item.symbol} value={item.symbol}>{item.symbol}　{item.name}</option>)}<option value="__add">＋ 添加股票</option>
        </select><ChevronDown size={16}/></div></section>
      <section className="home-step panel"><h2><span>2</span>更新最新信息</h2><p>获取收盘行情、最近新闻和公司公告。</p>
        <button className="secondary home-update" type="button" disabled={busy} onClick={update}>
          <RefreshCw size={18} className={action === 'update' ? 'spin' : ''}/>{action === 'update' ? '正在更新…' : '更新最新信息'}</button></section>
      <section className="home-step panel"><h2><span>3</span>生成今日参考</h2><p>看看下个交易日，股价可能在哪里。</p>
        <button className="primary home-generate" type="button" disabled={busy || !last} onClick={generate}>
          {action === 'generate' ? <LoaderCircle size={18} className="spin"/> : <Sparkles size={18}/>}
          {action === 'generate' ? '正在生成…' : '生成今日参考'}</button></section>
    </div>
    <div className="home-source-strip" role="status"><strong><ListChecks size={21}/>{statusTitle}</strong>
      {states.map((state, i) => {
        const Icon = {ok: CircleCheck, waiting: Clock3, partial: CircleAlert, busy: LoaderCircle}[state.mode];
        return <span key={sources[i]} className={'source-' + state.mode}><Icon size={16} className={state.mode === 'busy' ? 'spin' : ''}/>{state.label}</span>;
      })}</div>
    {(message || dataError) && <div className="home-feedback" role="status">{message || '部分本地资料暂时读不到，请重试。'}
      {dataError && <button type="button" disabled={busy} onClick={refresh}>重新读取</button>}</div>}
    <section ref={resultsPanel} tabIndex={-1} className="home-results" aria-label="四项研究参考">
      <header><h2>{instrument.name}<span>的研究参考</span></h2><p role="status">{reference ?
        `${generated ? (result?.archived ? '已读取 · ' : '已生成 · ') : ''}${historical ? '历史参考' : result?.archived ? '盘前参考' : '按收盘行情测算'} · 目标交易日 ${reference.target}` :
        last ? '点击第 3 步生成参考' : '请先更新行情'}</p></header>
      <div className="home-kpis">
        <article className="panel"><h3>最近收盘价</h3><strong>{quote(last?.[4], unit)}</strong><p>{last ? last[0] + ' 收盘' : '等待行情'}</p></article>
        <article className="panel"><h3>模型参考价</h3><strong>{quote(reference?.price, unit)}</strong><p>{reference ? baseline ? '沿用最近收盘价' : '下一交易日估算' : '生成后显示'}</p></article>
        <article className="panel"><h3>上涨概率</h3><strong>{reference ? (reference.probability * 100).toFixed(1) + '%' : '—'}</strong><p>{reference ? baseChance ? '按历史上涨频率估算' : '按历史走势估算' : '生成后显示'}</p></article>
        <article className="panel"><h3>参考区间</h3><strong className="home-interval">{reference ? formatNumber(reference.lo) + ' – ' + formatNumber(reference.hi) : '—'}</strong>
          <p>{reference ? '按历史误差估算 · ' + (currency === 'USD' ? '美元' : '人民币') : '生成后显示'}</p></article>
      </div>
    </section>
    <AIContribution data={data} result={result}/>
    <div className="home-detail"><PriceChart bars={bars} region={region} currency={currency}/>
      <Evidence data={data} instrument={instrument} bars={bars} baseline={baseline} supported={supported} referenceKind={result ? (result.archived ? 'archive' : 'study') : null}/></div>
  </div>;
}
