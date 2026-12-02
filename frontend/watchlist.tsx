import React, {useEffect, useRef, useState} from 'react';
import {Plus} from 'lucide-react';
import {api} from './api';
import './watchlist.css';

export type Instrument = {
  symbol: string;
  name: string;
  market: string;
  currency: string;
  region: 'CN' | 'US';
  news: string;
  last: number | null;
  date: string | null;
};

const markets = [
  {id: 'US', label: '美股', example: '例如 MSFT 或 BRK.B'},
  {id: 'SH', label: 'A 股 · 上交所', example: '例如 600519'},
  {id: 'SZ', label: 'A 股 · 深交所', example: '例如 000001'},
  {id: 'BJ', label: 'A 股 · 北交所', example: '例如 920002'},
];

export function Watchlist({items, selected, select, add, disabled}: {
  items: Instrument[]; selected?: string; select: (symbol: string) => void; add: () => void; disabled: boolean;
}) {
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    list.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView({block: 'nearest', inline: 'nearest'});
  }, [selected]);

  return <section className="watch" aria-label="关注标的">
    <div className="section-label">关注标的 <span>{items.length}</span></div>
    <div className="watchItems" ref={list}>
      {items.map(item => <button className={'ticker ' + (item.symbol === selected ? 'active' : '')}
        key={item.symbol} onClick={() => select(item.symbol)} disabled={disabled} aria-pressed={item.symbol === selected}>
        <span className={'tile ' + (item.region === 'CN' ? 't1' : '')}>{item.symbol[0]}</span>
        <span className="tickerText"><b>{item.symbol}</b><small>{item.name}</small></span>
        <span className="tickerLast">{item.last == null ? '—' : item.last.toFixed(2)}</span>
      </button>)}
    </div>
    <button className="ghost watchAdd" type="button" aria-label="添加股票" onClick={add} disabled={disabled}>
      <Plus size={15}/><span>添加股票</span>
    </button>
  </section>;
}

export function AddInstrumentDialog({onAdd, onDismiss}: {onAdd: (item: Instrument) => void; onDismiss: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [market, setMarket] = useState(markets[0]);
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    const modal = dialog.current;
    modal?.showModal();
    return () => modal?.close();
  }, []);

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    setError('');
    try {
      const item: Instrument = await api('/instruments', {market: market.id, code, name});
      onAdd(item);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '添加股票失败，请重试。');
      setSaving(false);
    }
  }

  return <dialog className="watchDialog panel" ref={dialog} aria-labelledby="watch-dialog-title"
    onCancel={event => {event.preventDefault(); if (!saving) onDismiss();}}>
    <div className="panelTop"><h2 id="watch-dialog-title">添加股票</h2></div>
    <form className="watchForm" onSubmit={save}>
      <fieldset disabled={saving}>
        <label>交易市场<select value={market.id} onChange={event => {
          setMarket(markets.find(item => item.id === event.target.value)!); setError('');
        }}>{markets.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
        <label>股票代码<input required maxLength={20} autoComplete="off" spellCheck={false}
          placeholder={market.example} value={code} onChange={event => {setCode(event.target.value); setError('');}}/></label>
        <label>股票名称（选填）<input maxLength={80} value={name} onChange={event => setName(event.target.value)}/></label>
      </fieldset>
      <p>填写公司名称有助于检索新闻。添加后可同步行情，或导入已有日线。</p>
      {error && <div role="alert" className="toast bad">{error}</div>}
      <div className="actions"><button type="button" className="ghost" onClick={onDismiss} disabled={saving}>取消</button>
        <button type="submit" className="primary" disabled={saving || !code.trim()}>{saving ? '保存中' : '添加并选中'}</button></div>
    </form>
  </dialog>;
}
