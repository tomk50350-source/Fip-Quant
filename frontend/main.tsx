import React, {useCallback, useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ChartNoAxesColumnIncreasing, Check, History, Newspaper, Settings2, TrendingUp} from 'lucide-react';
import './theme.css';
import './style.css';
import {api} from './api';
import {AddInstrumentDialog, Watchlist, type Instrument} from './watchlist';
import {Home} from './home';
import {MarketPage} from './market-page';
import {HistoryPage} from './history-page';
import {SettingsPage} from './settings';

const pages = [
  {id: 'home', label: '预测中心', icon: ChartNoAxesColumnIncreasing},
  {id: 'intel', label: '市场情报', icon: Newspaper},
  {id: 'history', label: '历史验证', icon: History},
  {id: 'settings', label: '系统设置', icon: Settings2},
] as const;
type Page = typeof pages[number]['id'];
const selectionKey = 'fip.selectedInstrument';

function currentRoute(): Page | 'intel/overseas' | 'intel/english' {
  const id = location.hash.slice(1) || (location.pathname === '/intel' ? 'intel' : 'home');
  if (id === 'intel/overseas' || id === 'intel/english') return id;
  return pages.find(page => page.id === id)?.id ?? 'home';
}

function App() {
  const [route, setRoute] = useState(currentRoute);
  const page = route === 'intel/overseas' || route === 'intel/english' ? 'intel' : route;
  const newsScope = route === 'intel/english' ? 'english' : route === 'intel/overseas' ? 'overseas' : 'all';
  const [instruments, setInstruments] = useState<Instrument[]>([]);
  const [selected, setSelected] = useState<string | null>(() => {
    try { return localStorage.getItem(selectionKey); } catch { return null; }
  });
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  const refreshList = useCallback(() => setRevision(value => value + 1), []);
  const stock = instruments.find(item => item.symbol === selected) ?? instruments[0];

  useEffect(() => {
    function changeRoute() { setRoute(currentRoute()); }
    window.addEventListener('hashchange', changeRoute);
    return () => window.removeEventListener('hashchange', changeRoute);
  }, []);
  useEffect(() => {
    let active = true;
    api('/instruments').then(items => {
      if (active) { setInstruments(items); setError(''); }
    }).catch(() => {
      if (active) setError('暂时读不到自选股票，请确认本机服务已启动。');
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [revision]);
  useEffect(() => {
    document.title = (pages.find(item => item.id === page)?.label ?? '股票研究助手') + ' · FIP Quant';
  }, [page]);

  function select(symbol: string) {
    setSelected(symbol);
    try { localStorage.setItem(selectionKey, symbol); } catch { /* The current selection still works in memory. */ }
  }
  function addStock(stock: Instrument) {
    setInstruments(previous => previous.some(item => item.symbol === stock.symbol) ? previous : [...previous, stock]);
    select(stock.symbol);
    setAdding(false);
    refreshList();
  }

  return <div className="app-shell">
    <a className="skip-link" href="#workspace" onClick={event => {event.preventDefault(); document.getElementById('workspace')?.focus();}}>跳到页面内容</a>
    <aside className="sidebar">
      <div className="brand"><span className="brand-icon"><TrendingUp size={30} strokeWidth={2.6}/></span>
        <div><b>FIP Quant</b><span>股票研究助手</span></div></div>
      <nav aria-label="主导航">{pages.map(({id, label, icon: Icon}) =>
        <a href={'#' + id} key={id} aria-current={page === id ? 'page' : undefined}>
          <Icon size={21} strokeWidth={1.9}/><span>{label}</span></a>)}</nav>
      <Watchlist items={instruments} selected={stock?.symbol} select={select} add={() => setAdding(true)} disabled={busy}/>
      <div className="workspace-foot"><span><Check size={13} strokeWidth={2.6}/></span>本机工作空间 · V0.7.1</div>
    </aside>
    <main id="workspace" className="workspace" tabIndex={-1}>
      {error && <div className="toast bad" role="alert">{error}<button className="secondary" onClick={refreshList}>重新读取</button></div>}
      {!stock ? <section className="panel startup"><h1 className="page-title">股票研究助手</h1>
        {loading ? <p role="status">正在读取自选股票…</p> : !error && <><p>先添加一只你想了解的股票。</p><button className="primary" onClick={() => setAdding(true)}>添加股票</button></>}
      </section> : <>
        {(page === 'home' || busy) && <div hidden={page !== 'home'}><Home instrument={stock} items={instruments} onSelect={select}
          onAdd={() => setAdding(true)} onBusyChange={setBusy} onDataChange={refreshList}/></div>}
        {page !== 'home' && <header className="page-heading">
          <div><h1 className="page-title">{pages.find(item => item.id === page)?.label}</h1>{page !== 'settings' && <p>{{
            intel: '看看这家公司最近发生了什么。',
            history: '回头看看，当时的参考和实际股价相差多少。',
          }[page]}</p>}</div>
          {page !== 'settings' && <label className="context-stock"><span>当前股票</span>
            <select aria-label="当前股票" disabled={busy} value={stock.symbol} onChange={event => select(event.target.value)}>
              {instruments.map(item => <option key={item.symbol} value={item.symbol}>{item.name} · {item.symbol}</option>)}
            </select></label>}
        </header>}
        {page === 'intel' && <MarketPage key={stock.symbol + newsScope} instrument={stock} initialNewsScope={newsScope}/>}
        {page === 'history' && <HistoryPage key={stock.symbol} instrument={stock}/>}
        {page === 'settings' && <SettingsPage key={stock.symbol} symbol={stock.symbol}/>}
      </>}
      <footer className="app-footer">研究参考仅供了解市场，不构成投资建议。</footer>
    </main>
    {adding && <AddInstrumentDialog onAdd={addStock} onDismiss={() => setAdding(false)}/>}
  </div>;
}

createRoot(document.getElementById('root')!).render(<App/>);
