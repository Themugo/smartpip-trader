import type { TickData } from "../hooks/useDerivTicks";

export const markets = [
  ['R_10','Volatility 10 Index'], ['R_25','Volatility 25 Index'], ['R_50','Volatility 50 Index'],
  ['R_75','Volatility 75 Index'], ['R_100','Volatility 100 Index'], ['1HZ10V','Volatility 10 (1s)'],
  ['1HZ25V','Volatility 25 (1s)'], ['1HZ50V','Volatility 50 (1s)'], ['1HZ75V','Volatility 75 (1s)'], ['1HZ100V','Volatility 100 (1s)'],
] as const;

export type FeedState = 'live' | 'stale' | 'offline' | 'waiting';
export function feedState(ticks: TickData, now = Date.now()): FeedState {
  if (!ticks.connected) return 'offline';
  if (!ticks.lastTickAt) return 'waiting';
  const age=now-ticks.lastTickAt;
  return age>=-2000 && age<=15000 ? 'live' : 'stale';
}
export function marketPrice(ticks:TickData) { return ticks.tickCount ? (ticks.precision===undefined?String(ticks.price):ticks.price.toFixed(ticks.precision)) : '—'; }
export function marketLabel(symbol: string) { return markets.find(m=>m[0]===symbol)?.[1] ?? symbol; }

type Tick = { time: number; price: number };
export function observedCandles(ticks: Tick[], seconds: number) {
  const candles = new Map<number, { time:number; open:number; high:number; low:number; close:number }>();
  for (const tick of ticks) {
    if (!Number.isFinite(tick.price) || !Number.isFinite(tick.time)) continue;
    const time = Math.floor(tick.time / (seconds*1000))*seconds*1000;
    const previous = candles.get(time);
    if (previous) { previous.high = Math.max(previous.high,tick.price); previous.low = Math.min(previous.low,tick.price); previous.close=tick.price; }
    else candles.set(time,{time,open:tick.price,high:tick.price,low:tick.price,close:tick.price});
  }
  return [...candles.values()];
}
