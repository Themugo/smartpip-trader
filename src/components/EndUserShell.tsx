import { useEffect, useState, type ReactNode } from 'react';
import { Activity, ScanLine, Zap, Briefcase, FlaskConical, Settings, LogOut, Sun, Moon, ChevronDown, TrendingUp } from 'lucide-react';
import type { User } from '../lib/supabase';
import type { AccountContext } from '../lib/api';

export type EndUserView = 'trade' | 'scanner' | 'automation' | 'portfolio' | 'research' | 'settings';

const nav = [
  { id: 'trade', label: 'Trade', icon: Activity },
  { id: 'scanner', label: 'Scanner', icon: ScanLine },
  { id: 'automation', label: 'Automation', icon: Zap },
  { id: 'portfolio', label: 'Portfolio', icon: Briefcase },
  { id: 'research', label: 'Research', icon: FlaskConical },
  { id: 'settings', label: 'Settings', icon: Settings },
] as const;

interface Props {
  user: User | null; view: EndUserView; onViewChange: (view: EndUserView) => void;
  onSignOut: () => void; onSignIn: () => void; authConfigured: boolean;
  feed: 'live' | 'stale' | 'offline' | 'waiting';
  account: AccountContext | null; children: ReactNode;
}

export function EndUserShell({ user, view, onViewChange, onSignOut, onSignIn, authConfigured, feed, account, children }: Props) {
  const [theme, setTheme] = useState<'light' | 'dark'>(() => localStorage.getItem('smartpip:theme') === 'light' ? 'light' : 'dark');
  useEffect(() => { document.documentElement.dataset.theme = theme; localStorage.setItem('smartpip:theme', theme); }, [theme]);
  const selected = account?.accounts.find(a => a.account_id === account.selected_account_id);
  const connected=Boolean(selected&&account?.broker_session_connected&&account.session_checked_at&&account.session_expires_at&&
    Date.now()<Date.parse(account.session_expires_at)&&Date.now()-Date.parse(account.session_checked_at)<=45000);
  const balance=connected?account?.session_balance:selected?.balance;
  return <div className="terminal-shell">
    <header className="terminal-header">
      <button className="brand" onClick={() => onViewChange('trade')} aria-label="SmartPip Trader home">
        <span className="brand-mark"><TrendingUp size={23}/></span><span>SMART<span className="brand-red">PIP</span><small>TRADER</small></span>
      </button>
      <nav className="terminal-nav" aria-label="Trading workspaces">
        {nav.map(({id,label,icon:Icon}) => <button key={id} aria-current={view===id?'page':undefined} onClick={()=>onViewChange(id)}><Icon size={16}/>{label}</button>)}
      </nav>
      <div className="header-actions">
        <button className="account-button" onClick={()=>onViewChange('settings')}>
          <span className={selected?.account_type==='real'?'mode real':'mode'}>{selected ? selected.account_type.toUpperCase() : 'PREVIEW'}</span>
          <span className="account-label">{selected ? `${selected.currency} ${(balance??selected.balance).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2})}` : 'No broker session'}</span><ChevronDown size={14}/>
        </button>
        <button className="icon-button" aria-label={theme==='dark'?'Switch to light mode':'Switch to dark mode'} onClick={()=>setTheme(t=>t==='dark'?'light':'dark')}>{theme==='dark'?<Sun size={17}/>:<Moon size={17}/>}</button>
        {user ? <button className="icon-button" title="Sign out" aria-label="Sign out" onClick={onSignOut}><LogOut size={17}/></button> :
          <button className="primary-button" disabled={!authConfigured} onClick={onSignIn}>Sign in</button>}
      </div>
    </header>
    <div className="context-strip">
      <span><i className={`status-light ${feed==='live'?'positive':''}`}/> Market data: <b>{feed==='live'?'Live':feed==='stale'?'Stale':feed==='waiting'?'Waiting for ticks':'Disconnected'}</b></span>
      <span>Broker session: <b>{connected?'Connected · read only':account?.broker_session_state==='connecting'?'Connecting':account?.broker_session_state==='reauthorization_required'?'Reauthorization required':'Not connected'}</b></span>
      <span>Automation: <b>{account?.automation_state ? account.automation_state.toLowerCase() : 'Unavailable'}</b></span>
      {selected && <span>{connected?'Broker balance checked':'Balance snapshot'} · {connected&&account?.session_checked_at?new Date(account.session_checked_at).toLocaleTimeString():account?.verified_at ? new Date(account.verified_at).toLocaleTimeString() : '—'}</span>}
      {!authConfigured && <span className="warning-text">Authentication not configured · read-only public preview</span>}
    </div>
    <main className="terminal-main">{children}</main>
    <footer className="terminal-footer"><span>SmartPip Trader</span><span>Trading involves risk · No guaranteed outcomes · Execution unavailable in this candidate</span></footer>
  </div>;
}
