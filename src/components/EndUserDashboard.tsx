import { useCallback, useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { Activity, ArrowDownRight, ArrowUpRight, ChevronRight, LockKeyhole, RefreshCw, Search, ShieldAlert, WifiOff } from 'lucide-react';
import { api, type AccountContext, type VerifiedAccount, type RiskPreferences } from '../lib/api';
import type { TickData } from '../hooks/useDerivTicks';
import type { EndUserView } from './EndUserShell';
import type { User } from '../lib/supabase';

import { markets, marketLabel, observedCandles, type FeedState } from "../lib/marketPresentation";

function Panel({title,action,children,className=''}:{title:string;action?:ReactNode;children:ReactNode;className?:string}) {
  return <section className={`panel ${className}`}><div className="panel-heading"><h2>{title}</h2>{action}</div>{children}</section>;
}
function AccountBalance({account}: {account:VerifiedAccount|undefined}) {
  return account ? <span className="number">{account.currency} {account.balance.toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2})}</span>:<>—</>;
}

function MarketChart({ticks,feed,reconnect}:{ticks:TickData;feed:FeedState;reconnect:()=>void}) {
  const [interval,setInterval]=useState<'ticks'|'15s'|'1m'>('ticks');
  const [limit,setLimit]=useState(100);
  const [hover,setHover]=useState<number|null>(null);
  const sample = useMemo(()=>ticks.priceHistory.map((price,i)=>({price,time:ticks.tickTimestamps?.[i]??0})).filter(t=>t.time>0).slice(-limit),[ticks.priceHistory,ticks.tickTimestamps,limit]);
  const candles=useMemo(()=>observedCandles(sample,interval==='15s'?15:60),[sample,interval]);
  const values=sample.map(s=>s.price);
  const max=values.length?Math.max(...values):0,min=values.length?Math.min(...values):0;
  const pad=(max-min)*.13||Math.max(Math.abs(max)*.00002,.0001);
  const low=min-pad, high=max+pad;
  const left=12,right=590,top=15,bottom=260;
  const x=(i:number,n:number)=>left+i/Math.max(1,n-1)*(right-left);
  const y=(p:number)=>bottom-(p-low)/(high-low)*(bottom-top);
  const price=(p:number)=>p.toFixed(ticks.precision??4);
  const change=values.length>1?values[values.length-1]-values[0]:null;
  const positive=change!==null&&change>=0;
  const hoverTick=hover!==null?sample[hover]:undefined;
  const line=sample.map((s,i)=>`${x(i,sample.length)},${y(s.price)}`).join(' ');
  return <Panel title={marketLabel(ticks.symbol)} className="market-chart" action={<span className={feed==='live'?'positive-text':'warning-text'}>● {feed==='live'?'LIVE':feed.toUpperCase()}</span>}>
    <div className="chart-summary">
      <div><span className="eyebrow">{ticks.symbol} · Public ticks</span><div className="large-price">{ticks.tickCount?price(ticks.price):'—'}</div></div>
      <div className="chart-change"><b className={positive?'positive-text':'negative-text'}>{change!==null?<>{positive?<ArrowUpRight size={17}/>:<ArrowDownRight size={17}/>} {change>0?'+':''}{price(change)}</>:'—'}</b><span>Observed window</span></div>
      <button className="icon-button" onClick={reconnect} aria-label="Reconnect market feed" title="Reconnect"><RefreshCw size={16}/></button>
    </div>
    <div className="chart-tools"><div className="segmented">{(['ticks','15s','1m'] as const).map(t=><button key={t} aria-pressed={interval===t} onClick={()=>{setInterval(t);setHover(null)}}>{t==='ticks'?'Ticks':t}</button>)}</div><label>Window <select value={limit} onChange={e=>{setLimit(Number(e.target.value));setHover(null)}}><option value={25}>25 ticks</option><option value={50}>50 ticks</option><option value={100}>100 ticks</option></select></label></div>
    {sample.length<2?<div className="chart-empty"><Activity size={28}/><b>{feed==='offline'?'Market feed disconnected':'Waiting for market ticks'}</b><span>No synthetic chart data.</span></div>:<div className="chart-svg">
      <svg viewBox="0 0 690 295" role="img" aria-label={`${marketLabel(ticks.symbol)} ${interval} price chart from ${sample.length} observed ticks`} onPointerMove={e=>{const r=e.currentTarget.getBoundingClientRect();const i=Math.round(((e.clientX-r.left)/r.width*690-left)/(right-left)*(sample.length-1));setHover(Math.max(0,Math.min(sample.length-1,i)))}} onPointerLeave={()=>setHover(null)}>
        {[0,1,2,3,4].map(i=>{const p=low+(high-low)*i/4;return <g key={i}><line x1={left} x2={right} y1={y(p)} y2={y(p)} className="chart-grid"/><text x={right+9} y={y(p)+4} className="chart-label">{price(p)}</text></g>})}
        {interval==='ticks'?<><polygon points={`${left},${bottom} ${line} ${x(sample.length-1,sample.length)},${bottom}`} fill="var(--brand)" opacity=".075"/><polyline points={line} fill="none" stroke="var(--brand)" strokeWidth="2" vectorEffect="non-scaling-stroke"/></>:candles.map((c,i)=>{const cx=x(i,candles.length),color=c.close>=c.open?'var(--positive)':'var(--negative)',width=Math.min(22,400/Math.max(1,candles.length));return <g key={c.time}><line x1={cx} x2={cx} y1={y(c.high)} y2={y(c.low)} stroke={color}/><rect x={cx-width/2} y={Math.min(y(c.open),y(c.close))} width={width} height={Math.max(1,Math.abs(y(c.open)-y(c.close)))} fill={color}/></g>})}
        {hoverTick&&hover!==null&&interval==='ticks'&&<g><line x1={x(hover,sample.length)} x2={x(hover,sample.length)} y1={top} y2={bottom} className="chart-crosshair"/><line x1={left} x2={right} y1={y(hoverTick.price)} y2={y(hoverTick.price)} className="chart-crosshair"/><circle cx={x(hover,sample.length)} cy={y(hoverTick.price)} r="4" fill="var(--brand)"/></g>}
        {[0,.5,1].map(f=>{const i=Math.round(f*(sample.length-1));return <text key={f} x={x(i,sample.length)} y="285" textAnchor={f===1?'end':f===0?'start':'middle'} className="chart-label">{new Date(sample[i].time).toLocaleTimeString()}</text>})}
      </svg>
    </div>}
    <div className="chart-foot"><span>{hoverTick?`${new Date(hoverTick.time).toLocaleTimeString()} · ${price(hoverTick.price)}`:interval==='ticks'?`${sample.length} observed ticks`:'Candles aggregated from received ticks only; incomplete intervals possible.'}</span><span>{ticks.lastTickAt?`Last: ${new Date(ticks.lastTickAt).toLocaleTimeString()}`:'No tick received'}</span></div>
  </Panel>;
}
function DigitFlow({ticks}:{ticks:TickData}) {
  const digits=ticks.digitHistory.slice(-100),even=digits.filter(d=>d%2===0).length;
  const over=digits.filter(d=>d>5).length,under=digits.filter(d=>d<5).length;
  return <Panel title="Digit statistics" action={<span className="muted">Last {digits.length} ticks</span>}>
    <div className="digit-flow">{digits.slice(-20).map((d,i)=><span key={i} className={i===Math.min(digits.length,20)-1?'latest':''}>{d}</span>)}</div>
    <div className="digit-bars">{Array.from({length:10},(_,d)=>{const count=digits.filter(v=>v===d).length;return <div key={d}><span>{count}</span><div><i style={{height:`${digits.length?count/Math.max(1,...Array.from({length:10},(_,n)=>digits.filter(v=>v===n).length))*100:0}%`}}/></div><b>{d}</b></div>})}</div>
    <div className="digit-summary"><span>Even / Odd <b>{digits.length?`${even} / ${digits.length-even}`:'—'}</b></span><span>Over / under 5 <b>{digits.length?`${over} / ${under}`:'—'}</b></span><span>Equal 5 <b>{digits.length?digits.length-over-under:'—'}</b></span></div>
    <p className="muted panel-note">Observed frequencies are descriptive, not a prediction of the next tick.</p>
  </Panel>;
}
function Watchlist({ticks,feed,select}:{ticks:TickData;feed:FeedState;select:(s:string)=>void}) {
  const [query,setQuery]=useState('');
  return <Panel title="Markets" className="watchlist"><div className="search-wrap"><Search size={15}/><input aria-label="Search market" value={query} placeholder="Search markets" onChange={e=>setQuery(e.target.value)}/></div>
    <div className="watch-label">Synthetic indices</div><label className="mobile-market-picker"><span>Selected market</span><select aria-label="Selected market" value={ticks.symbol} onChange={e=>select(e.target.value)}>{markets.map(([s,n])=><option key={s} value={s}>{n}</option>)}</select></label>
    {markets.filter(([s,n])=>(s+' '+n).toLowerCase().includes(query.toLowerCase())).map(([s,n])=><button key={s} className={`watch-row ${ticks.symbol===s?'selected':''}`} onClick={()=>select(s)} aria-pressed={ticks.symbol===s}><div><b>{n}</b><small>{s}</small></div><div className="watch-price">{ticks.symbol===s&&ticks.tickCount?ticks.price.toFixed(ticks.precision??4):'—'}<small>{ticks.symbol===s?feed:'Select'}</small></div></button>)}
  </Panel>;
}

interface SignalSnapshot { symbol?:string; expires_at_epoch?:number; confidence_definition?:string; consensus?:Record<string,unknown>|null; execution_qualified?:boolean; }
function Intelligence({signal,ticks,feed,error,now}:{signal:SignalSnapshot|null;ticks:TickData;feed:FeedState;error:string|null;now:number}) {
  const matched=signal?.symbol===ticks.symbol && Number(signal?.expires_at_epoch??0)*1000>now && feed==='live';
  const score=matched&&typeof signal?.consensus?.confidence==='number'?signal.consensus.confidence:null;
  return <Panel title="Market intelligence" action={<span className="state-pill">READ ONLY</span>}><div className="insight-body">
    <div className="no-signal"><ShieldAlert size={20}/><div><b>No qualified execution</b><span>{error?'Analysis service unavailable':!matched?'Waiting for fresh, instrument-matched evidence':'Model score is not execution certification'}</span></div></div>
    <dl className="definition-list"><div><dt>Instrument</dt><dd>{ticks.symbol}</dd></div><div><dt>Model score</dt><dd>{score===null?'—':`${score.toFixed(1)}%`}</dd></div><div><dt>Data</dt><dd>{feed}</dd></div><div><dt>Execution</dt><dd>Locked</dd></div></dl><p className="muted panel-note">{matched?signal?.confidence_definition:'No cross-market or expired signal is treated as valid.'}</p>
  </div></Panel>;
}

function OrderTicket({account,onAccounts}:{account:VerifiedAccount|undefined;onAccounts:()=>void}) {
  return <Panel title="Order ticket"><div className="panel-body"><div className="no-signal"><LockKeyhole size={19}/><div><b>Execution locked</b><span>Account-specific order and settlement certification is required.</span></div></div><dl className="definition-list"><div><dt>Account</dt><dd>{account?account.account_type.toUpperCase():'Not selected'}</dd></div><div><dt>Stake</dt><dd>—</dd></div><div><dt>Broker quote</dt><dd>Unavailable</dd></div><div><dt>Potential loss</dt><dd>—</dd></div></dl><button className="primary-button full" onClick={onAccounts}>Manage Deriv accounts <ChevronRight size={15}/></button><p className="muted panel-note">No order will be submitted.</p></div></Panel>;
}
const riskFields: {key:keyof RiskPreferences; label:string; min:number; max:number; step:string}[] = [
  {key:'max_stake',label:'Maximum stake',min:0.00000001,max:1000000,step:'any'},
  {key:'daily_loss_limit',label:'Maximum daily loss',min:0,max:1000000,step:'any'},
  {key:'max_open_contracts',label:'Concurrent contracts',min:1,max:20,step:'1'},
  {key:'max_trades_per_hour',label:'Trades per hour',min:1,max:100,step:'1'},
  {key:'cooldown_seconds',label:'Cooldown (seconds)',min:0,max:86400,step:'1'},
];

export function RiskControls({account,risk,busy,onSave}:{account:VerifiedAccount;risk:RiskPreferences|null;busy:boolean;onSave:(risk:RiskPreferences)=>void}) {
  const [values,setValues]=useState<Record<string,string>>(()=>Object.fromEntries(riskFields.map(f=>[f.key,risk?String(risk[f.key]):''])));
  const valid=riskFields.every(f=>values[f.key]?.trim()!==''&&Number.isFinite(Number(values[f.key]))&&Number(values[f.key])>=f.min&&Number(values[f.key])<=f.max&&(f.step!=='1'||Number.isInteger(Number(values[f.key]))));
  return <Panel title="Account risk preferences" action={<span className="state-pill">{risk?'SAVED':'NOT SET'}</span>}>
    <div className="panel-body"><p className="muted panel-note">{account.account_type.toUpperCase()} · {account.account_id} · {account.currency}. Preferences are stored for this account only; saving cannot enable execution.</p>
      <form className="account-form" onSubmit={e=>{e.preventDefault();if(valid)onSave(Object.fromEntries(riskFields.map(f=>[f.key,Number(values[f.key])])) as unknown as RiskPreferences)}}>
        {riskFields.map(f=><label key={f.key}>{f.label}{f.key==='max_stake'||f.key==='daily_loss_limit'?` (${account.currency})`:''}<input type="number" min={f.min} max={f.max} step={f.step} required value={values[f.key]??''} onChange={e=>setValues(v=>({...v,[f.key]:e.target.value}))}/></label>)}
        <button type="submit" className="primary-button" disabled={!valid||busy}>Save account risk preferences</button>
      </form>
    </div>
  </Panel>;
}

interface Props {
  view:EndUserView;user:User|null;ticks:TickData;feed:FeedState;now:number;account:AccountContext|null;
  onSwitchSymbol:(s:string)=>void;onReconnect:()=>void;onAccounts:()=>void;onTrade:()=>void;onSignIn:()=>void;
  onAccountChange:(a:AccountContext|null)=>void;onAccountBusyChange:(a:boolean)=>void;research:ReactNode;accountError:string|null;
}
export function EndUserDashboard({view,user,ticks,feed,now,account,onSwitchSymbol,onReconnect,onAccounts,onTrade,onSignIn,onAccountChange,onAccountBusyChange,research,accountError}:Props) {
  const [signal,setSignal]=useState<SignalSnapshot|null>(null);
  const [signalError,setSignalError]=useState<string|null>(null);
  const [token,setToken]=useState('');
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState<string|null>(null);
  const [scannerQuery,setScannerQuery]=useState('');
  const selected=account?.accounts.find(a=>a.account_id===account.selected_account_id);
  useEffect(()=>{
    if(!['trade','scanner','automation'].includes(view)) return;
    let active=true;
    const load=async()=>{const result=await api.ai.getSignals();if(active){setSignal(result.data);setSignalError(result.error)}};
    void load(); const timer=window.setInterval(()=>void load(),5000);
    return()=>{active=false;window.clearInterval(timer)};
  },[view]);
  const accountAction=useCallback(async (call:()=>ReturnType<typeof api.accountContext.get>)=>{
    setBusy(true);setError(null);onAccountBusyChange(true);
    try{const result=await call();if(result.data)onAccountChange(result.data);else{onAccountChange(null);setError(result.error||'Account verification failed.')}}
    catch{onAccountChange(null);setError('Account verification unavailable.');}
    finally{setBusy(false);onAccountBusyChange(false);}
  },[onAccountChange,onAccountBusyChange]);
  const discover=(e:FormEvent)=>{e.preventDefault();const value=token.trim();setToken('');if(value)void accountAction(()=>api.accountContext.discover(value));};

  if(view==='trade') return <div className="trade-layout">
    <Watchlist ticks={ticks} feed={feed} select={onSwitchSymbol}/>
    <div className="chart-column"><MarketChart ticks={ticks} feed={feed} reconnect={onReconnect}/><DigitFlow ticks={ticks}/></div>
    <div className="order-column"><Intelligence signal={signal} ticks={ticks} feed={feed} error={signalError} now={now}/><OrderTicket account={selected} onAccounts={onAccounts}/></div>
    <Panel title="Positions & orders" className="positions-panel" action={<span className="muted">{selected?selected.account_type.toUpperCase():'PREVIEW'}</span>}><div className="table-wrap"><table><thead><tr><th>Contract</th><th>Market</th><th>Stake</th><th>Status</th><th>Settlement</th></tr></thead><tbody><tr><td colSpan={5} className="empty-row">No certified broker ledger available for this workspace.</td></tr></tbody></table></div></Panel>
  </div>;
  if(view==='scanner') return <div className="workspace"><div className="workspace-title"><div><h1>Market scanner</h1><p>Public feed & instrument-matched intelligence</p></div><button className="secondary-button" onClick={onReconnect}><RefreshCw size={15}/>Reconnect feed</button></div><Panel title="Instrument watch" action={<span className="state-pill">READ ONLY</span>}><div className="search-wrap"><Search size={16}/><input aria-label="Filter scanner" placeholder="Filter instruments" value={scannerQuery} onChange={e=>setScannerQuery(e.target.value)}/></div><div className="table-wrap"><table><thead><tr><th>Instrument</th><th>Price</th><th>Market data</th><th>Qualification</th><th/></tr></thead><tbody>{markets.filter(([s,n])=>(s+' '+n).toLowerCase().includes(scannerQuery.toLowerCase())).map(([s,n])=><tr key={s}><td><b>{n}</b><small>{s}</small></td><td className="number">{s===ticks.symbol&&ticks.tickCount?ticks.price.toFixed(ticks.precision??4):'—'}</td><td>{s===ticks.symbol?feed:'Not subscribed'}</td><td className="warning-text">Not certified</td><td><button className="secondary-button" onClick={()=>{onSwitchSymbol(s);onTrade()}}>Open chart <ChevronRight size={14}/></button></td></tr>)}</tbody></table></div></Panel><Intelligence signal={signal} ticks={ticks} feed={feed} error={signalError} now={now}/></div>;
  if(view==='automation') return <div className="workspace">
    <div className="workspace-title"><div><h1>Automation</h1><p>Operations and execution eligibility</p></div><span className="state-pill">{account?.automation_state?.replace(/_/g,' ')||'UNAVAILABLE'}</span></div>
    {(error||accountError)&&<p role="alert" className="warning-text">{error||accountError}</p>}
    <div className="two-panel"><Panel title="Execution status"><div className="panel-body">
      <div className="no-signal"><LockKeyhole size={20}/><div><b>Broker automation unavailable</b><span>Customer order lifecycle and worker certification are pending.</span></div></div>
      <dl className="definition-list"><div><dt>Selected account</dt><dd>{selected?.account_type.toUpperCase()??'None'}</dd></div>
        <div><dt>Server state</dt><dd>{account?.automation_state?.replace(/_/g,' ')??'Unavailable'}</dd></div>
        <div><dt>Broker connection</dt><dd>Not connected</dd></div><div><dt>Order execution</dt><dd>Blocked</dd></div></dl>
      {selected&&account?<div className="account-form">
        {account.emergency_stopped_at?<><p className="negative-text">Emergency stop saved · {new Date(account.emergency_stopped_at).toLocaleString()}</p><button className="secondary-button" disabled={busy} onClick={()=>void accountAction(()=>api.accountContext.resetStop(selected.account_id))}>Clear stop latch</button></>:<button className="primary-button" disabled={busy} onClick={()=>void accountAction(()=>api.accountContext.emergencyStop(selected.account_id))}>Emergency stop</button>}
        <p className="muted panel-note">The stop latch persists across account verification. Clearing it does not start automation or grant broker access.</p>
      </div>:null}
      <button className="secondary-button" onClick={onAccounts}>Manage accounts</button>
    </div></Panel>
    {selected&&account?<RiskControls key={`${selected.account_id}:${account.revision}`} account={selected} risk={account.risk} busy={busy} onSave={risk=>void accountAction(()=>api.accountContext.saveRisk(selected.account_id,risk))}/>:<Panel title="Account risk preferences"><div className="panel-body"><p className="muted">Verify and select a Deriv account to manage its own risk preferences.</p><button className="secondary-button" onClick={onAccounts}>Manage accounts</button></div></Panel>}
    </div><Intelligence signal={signal} ticks={ticks} feed={feed} error={signalError} now={now}/></div>;
  if(view==='portfolio') return <div className="workspace"><div className="workspace-title"><div><h1>Portfolio</h1><p>{selected?selected.account_type.toUpperCase()+' · '+selected.currency:'No verified account selected'}</p></div><button className="secondary-button" onClick={onAccounts}>Account selection</button></div><div className="metric-strip"><div><small>Verified balance snapshot</small><b><AccountBalance account={selected}/></b></div><div><small>Realized P&amp;L</small><b>—</b></div><div><small>Open exposure</small><b>—</b></div><div><small>Drawdown</small><b>—</b></div></div><Panel title="Account performance"><div className="chart-empty"><Activity size={28}/><b>Reconciled broker history unavailable</b><span>Legacy journal and paper results will not be aggregated as real trading performance.</span></div></Panel></div>;
  if(view==='research') return <div className="workspace"><div className="workspace-title"><div><h1>Research</h1><p>Experimental analysis, evidence and historical research</p></div></div>{user?research:<Panel title="Private research"><div className="panel-body"><p>Sign in to access account-scoped research records.</p><button className="primary-button" onClick={onSignIn}>Sign in</button></div></Panel>}</div>;
  return <div className="workspace"><div className="workspace-title"><div><h1>Settings</h1><p>Broker account verification and profile</p></div></div><div className="two-panel"><Panel title="SmartPip account"><div className="panel-body"><dl className="definition-list"><div><dt>Profile</dt><dd>{user?.email??'Signed out'}</dd></div><div><dt>Environment</dt><dd>{selected?selected.account_type.toUpperCase()+' preview':'Public preview'}</dd></div><div><dt>Session</dt><dd>Read only</dd></div></dl>{!user&&<button className="primary-button" onClick={onSignIn}>Sign in to verify accounts</button>}</div></Panel><Panel title="Deriv accounts"><div className="panel-body">
    <p className="muted">Verify ownership and balance using Deriv's account discovery endpoint. The token is not stored. Verified account ownership is saved securely; balance snapshots expire in five minutes. No trade permissions are enabled by SmartPip.</p>
    {user&&<form onSubmit={discover} className="account-form"><label htmlFor="deriv-token">Deriv personal access token</label><input id="deriv-token" type="password" autoComplete="off" value={token} onChange={e=>setToken(e.target.value)} placeholder="Enter token for verification" required/><button type="submit" className="primary-button" disabled={busy||!token.trim()}>{busy?'Verifying…':'Verify Deriv accounts'}</button></form>}
    {(error||accountError)&&<p role="alert" className="warning-text">{error||accountError}</p>}
    {account?.accounts.map(a=><button key={a.account_id} className={`account-choice ${selected?.account_id===a.account_id?'selected':''}`} disabled={busy||a.status!=='active'} onClick={()=>void accountAction(()=>api.accountContext.select(a.account_id))}><span className={a.account_type==='real'?'mode real':'mode'}>{a.account_type.toUpperCase()}</span><span className="grow"><b>{a.account_id}</b><small>{a.status} · verified snapshot</small></span><AccountBalance account={a}/></button>)}
    {account?.accounts.length?<button className="secondary-button" disabled={busy} onClick={()=>void accountAction(()=>api.accountContext.disconnect())}>Clear verified accounts</button>:<div className="no-signal"><WifiOff size={18}/><span>No verified broker accounts</span></div>}
  </div></Panel></div></div>;
}
