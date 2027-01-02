import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { EndUserShell } from '../components/EndUserShell';
import { EndUserDashboard, RiskControls } from '../components/EndUserDashboard';
import { api, type AccountContext, type LedgerSnapshot } from '../lib/api';
import type { User } from '../lib/supabase';
import { feedState, observedCandles, marketPrice } from '../lib/marketPresentation';
import { acceptPublicTick, type TickData } from '../hooks/useDerivTicks';

const empty:TickData={price:0,lastDigit:0,digitHistory:[],priceHistory:[],symbol:'R_100',connected:true,authorized:false,error:null,tickCount:0,latencyMs:0};
describe('terminal',()=>{
  it('distinguishes waiting, stale and disconnected from live ticks',()=>{
    expect(feedState(empty,100000)).toBe('waiting');
    expect(feedState({...empty,lastTickAt:90000},100000)).toBe('live');
    expect(feedState({...empty,lastTickAt:80000},100000)).toBe('stale');
    expect(feedState({...empty,connected:false,lastTickAt:99000},100000)).toBe('offline');
  });
  it('preserves broker precision and rejects malformed, wrong-symbol and out-of-order ticks',()=>{
    const now=100000;
    const valid=acceptPublicTick(empty,{symbol:'R_100',quote:100.12,epoch:99,pip_size:3},now);
    expect(marketPrice(valid)).toBe('100.120');
    expect(valid.lastDigitKnown).toBe(true);
    expect(valid.digitHistory).toEqual([0]);
    const noPrecision=acceptPublicTick(empty,{symbol:'R_100',quote:100.12,epoch:99},now);
    expect(noPrecision.lastDigitKnown).toBe(false);
    expect(noPrecision.digitHistory).toEqual([]);
    for(const payload of [{symbol:'R_25',quote:3,epoch:100},{symbol:'R_100',quote:3,epoch:103},{symbol:'R_100',quote:3,epoch:98},{symbol:'R_100',quote:true,epoch:100}]){
      expect(acceptPublicTick(valid,payload,now)).toBe(valid);
    }
  });
  it('aggregates observed ticks without inventing empty candle intervals',()=>{
    expect(observedCandles([{time:1000,price:9},{time:6000,price:11},{time:9000,price:8},{time:61000,price:15}],15)).toEqual([
      {time:0,open:9,high:11,low:8,close:8},{time:60000,open:15,high:15,low:15,close:15}
    ]);
  });
  it('shows six workspaces, no administration, and toggles theme',()=>{
    const change=vi.fn();
    render(<EndUserShell user={null} view="trade" onViewChange={change} onSignOut={()=>{}} onSignIn={()=>{}} authConfigured={false} feed="waiting" account={null}><div>Preview</div></EndUserShell>);
    expect(screen.getByRole('button',{name:'Trade'})).toBeTruthy();
    expect(screen.queryByRole('button',{name:'Administration'})).not.toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Scanner'}));expect(change).toHaveBeenCalledWith('scanner');
    const target=document.documentElement.dataset.theme==='dark'?'light':'dark';
    fireEvent.click(screen.getByRole('button',{name:`Switch to ${target} mode`}));
    expect(document.documentElement.dataset.theme).toBe(target);
    expect(screen.getByText('No broker session')).toBeTruthy();
  });
});

describe('account risk controls',()=>{
  it('requires explicit account preferences and submits only entered values',()=>{
    const save=vi.fn();
    render(<RiskControls account={{account_id:'demo-test',account_type:'demo',currency:'USD',balance:1000,status:'active'}} risk={null} busy={false} onSave={save}/>);
    const button=screen.getByRole('button',{name:'Save account risk preferences'}) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Maximum stake (USD)'),{target:{value:'1'}});
    fireEvent.change(screen.getByLabelText('Maximum daily loss (USD)'),{target:{value:'10'}});
    fireEvent.change(screen.getByLabelText('Concurrent contracts'),{target:{value:'2'}});
    fireEvent.change(screen.getByLabelText('Trades per hour'),{target:{value:'4'}});
    fireEvent.change(screen.getByLabelText('Cooldown (seconds)'),{target:{value:'30'}});
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    expect(save).toHaveBeenCalledWith({max_stake:1,daily_loss_limit:10,max_open_contracts:2,max_trades_per_hour:4,cooldown_seconds:30});
  });
});

describe('broker session status',()=>{
  it('distinguishes checked read-only balance from a discovery snapshot',()=>{
    const checked=new Date().toISOString();
    render(<EndUserShell user={null} view="trade" onViewChange={()=>{}} onSignOut={()=>{}} onSignIn={()=>{}} authConfigured={true} feed="waiting" account={{
      mode:'account_preview',revision:2,accounts:[{account_id:'fixture-demo',account_type:'demo',currency:'USD',balance:100,status:'active'}],
      selected_account_id:'fixture-demo',verified_at:checked,expires_at:new Date(Date.now()+300000).toISOString(),
      broker_session_available:true,broker_session_connected:true,broker_session_state:'connected',session_balance:120,session_checked_at:checked,session_expires_at:new Date(Date.now()+45000).toISOString(),
      reconciliation_state:'checked',execution_allowed:false,automation_state:'STOPPED',risk:null,emergency_stopped_at:null,
      reason:'Read only'
    }}><div>Preview</div></EndUserShell>);
    expect(screen.getByText('Connected · read only')).toBeTruthy();
    expect(screen.getByText('USD 120.00')).toBeTruthy();
    expect(screen.getByText(/Execution unavailable in this candidate/)).toBeTruthy();
  });
});

describe('authenticated workspace fixtures (no broker calls)',()=>{
  const now=Date.now();
  const checked=new Date(now).toISOString();
  const initial:AccountContext={mode:'account_preview',revision:2,
    accounts:[{account_id:'fixture-demo',account_type:'demo',currency:'USD',balance:100,status:'active'},
      {account_id:'fixture-real',account_type:'real',currency:'EUR',balance:9,status:'active'}],
    selected_account_id:'fixture-demo',verified_at:checked,expires_at:new Date(now+300000).toISOString(),
    broker_session_available:true,broker_session_connected:true,broker_session_state:'connected',session_balance:120,
    session_checked_at:checked,session_expires_at:new Date(now+45000).toISOString(),reconciliation_state:'checked',
    execution_allowed:false,automation_state:'STOPPED',risk:null,emergency_stopped_at:null,reason:'Read only'};
  const props={user:{id:'fixture-user',email:'fixture@example.invalid'} as User,ticks:empty,marketData:{},feed:'waiting' as const,
    now,account:initial,onSwitchSymbol:vi.fn(),onReconnect:vi.fn(),onAccounts:vi.fn(),onTrade:vi.fn(),onSignIn:vi.fn(),
    onAccountChange:vi.fn(),onAccountBusyChange:vi.fn(),research:null,accountError:null};
  const recorded:LedgerSnapshot={account_id:'fixture-demo',environment:'demo',currency:'USD',revision:2,scope:'recorded_orders_only',
    broker_history_certified:false,total_orders:1,settled_orders:0,recorded_realized_pnl:null,known_open_exposure:1,unresolved_submissions:0,
    orders:[{order_key:'fixture-order',market:'R_100',contract_type:'CALL',direction:'RISE',order_state:'open',
      requested_stake:1,quoted_stake:1,accepted_stake:1,potential_payout:2,actual_payout:null,profit:null,contract_id:'fixture-contract',
      requested_at:checked,submitted_at:checked,opened_at:checked,settled_at:null}]};
  it('revokes the selected account session with exact revision and accepts a fresh credential',async()=>{
    const revoked:AccountContext={...initial,revision:3,broker_session_connected:false,broker_session_state:'disconnected',
      session_balance:null,session_checked_at:null,session_expires_at:null,reconciliation_state:'unavailable'};
    const revoke=vi.spyOn(api.accountContext,'revokeSession').mockResolvedValue({data:revoked,error:null,status:200});
    const connect=vi.spyOn(api.accountContext,'connectSession').mockResolvedValue({data:{...initial,revision:3},error:null,status:200});
    try{
      const {rerender}=render(<EndUserDashboard {...props} view="settings"/>);
      fireEvent.click(screen.getByRole('button',{name:'Revoke broker session'}));
      await waitFor(()=>expect(revoke).toHaveBeenCalledWith('fixture-demo',2));
      await waitFor(()=>expect(props.onAccountChange).toHaveBeenCalledWith(revoked));
      rerender(<EndUserDashboard {...props} account={revoked} view="settings"/>);
      fireEvent.change(screen.getByLabelText('Deriv personal access token'),{target:{value:'fresh-fixture-token'}});
      fireEvent.click(screen.getByRole('button',{name:'Connect selected demo session (read only)'}));
      await waitFor(()=>expect(connect).toHaveBeenCalledWith('fixture-demo',3,'fresh-fixture-token'));
      expect((screen.getByLabelText('Deriv personal access token') as HTMLInputElement).value).toBe('');
    } finally {revoke.mockRestore();connect.mockRestore()}
  });
  it('shows only selected-account records, hides a prior account immediately, and keeps automation blocked',async()=>{
    const orders=vi.spyOn(api.accountContext,'orders').mockImplementation(async id=>id==='fixture-demo'
      ? {data:recorded,error:null,status:200}:{data:null,error:'Unavailable',status:503});
    const signals=vi.spyOn(api.ai,'getSignals').mockResolvedValue({data:null,error:'Fixture only',status:503});
    try{
      const {rerender}=render(<EndUserDashboard {...props} view="trade"/>);
      await screen.findByText('CALL');
      expect(screen.getByText('Execution locked')).toBeTruthy();
      rerender(<EndUserDashboard {...props} view="automation"/>);
      await screen.findByText('Recorded open contracts');
      expect(screen.getByText('Broker automation unavailable')).toBeTruthy();
      expect(screen.queryByRole('button',{name:/start automation/i})).not.toBeTruthy();
      rerender(<EndUserDashboard {...props} view="portfolio"/>);
      await screen.findByText('CALL');
      const switched:AccountContext={...initial,revision:3,selected_account_id:'fixture-real',broker_session_connected:false,
        broker_session_state:'disconnected',session_balance:null,session_checked_at:null,session_expires_at:null,reconciliation_state:'unavailable'};
      rerender(<EndUserDashboard {...props} account={switched} view="portfolio"/>);
      expect(screen.queryByText('CALL')).toBeNull();
      await waitFor(()=>expect(orders).toHaveBeenCalledWith('fixture-real'));
      expect(screen.getByText(/REAL · fixture-real · EUR/)).toBeTruthy();
    } finally {orders.mockRestore();signals.mockRestore()}
  });
});
