import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { EndUserShell } from '../components/EndUserShell';
import { feedState, observedCandles } from '../lib/marketPresentation';
import type { TickData } from '../hooks/useDerivTicks';

const empty:TickData={price:0,lastDigit:0,digitHistory:[],priceHistory:[],symbol:'R_100',connected:true,authorized:false,error:null,tickCount:0,latencyMs:0};
describe('terminal',()=>{
  it('distinguishes waiting, stale and disconnected from live ticks',()=>{
    expect(feedState(empty,100000)).toBe('waiting');
    expect(feedState({...empty,lastTickAt:90000},100000)).toBe('live');
    expect(feedState({...empty,lastTickAt:80000},100000)).toBe('stale');
    expect(feedState({...empty,connected:false,lastTickAt:99000},100000)).toBe('offline');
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
