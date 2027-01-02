import { useState, useEffect, useRef, useCallback } from 'react';
import { markets } from '../lib/marketPresentation';

export interface TickData {
  price: number;
  lastDigit: number;
  lastDigitKnown?: boolean;
  digitHistory: number[];
  priceHistory: number[];
  symbol: string;
  connected: boolean;
  authorized: boolean;
  error: string | null;
  tickCount: number;
  latencyMs: number;
  tickTimestamps?: number[];
  lastTickAt?: number;
  precision?: number;
}

export type MarketTickMap = Record<string, TickData>;
const DERIV_WS_URL = 'wss://api.derivws.com/trading/v1/options/ws/public';
const MAX_HISTORY = 100;
const symbols = markets.map(([symbol]) => symbol);
const allowedSymbols = new Set<string>(symbols);

function empty(symbol:string, connected=false):TickData {
  return {symbol,connected,authorized:false,error:null,price:0,lastDigit:0,lastDigitKnown:false,
    digitHistory:[],priceHistory:[],tickTimestamps:[],lastTickAt:0,tickCount:0,latencyMs:0};
}
function initial(connected=false):MarketTickMap {
  return Object.fromEntries(symbols.map(symbol=>[symbol,empty(symbol,connected)]));
}

export function acceptPublicTick(previous:TickData, payload:Record<string,unknown>, now:number):TickData {
  if ((payload.symbol??payload.underlying_symbol)!==previous.symbol) return previous;
  if(!['number','string'].includes(typeof payload.quote)||!['number','string'].includes(typeof payload.epoch))return previous;
  const price=Number(payload.quote), epoch=Number(payload.epoch)*1000;
  if (!Number.isFinite(price)||price<=0||!Number.isFinite(epoch)||epoch<=0||epoch>now+2000||
      epoch<(previous.lastTickAt??0)) return previous;
  const precision=typeof payload.pip_size==='number'&&Number.isInteger(payload.pip_size)&&payload.pip_size>=0&&payload.pip_size<=10
    ?payload.pip_size:previous.precision;
  const display=precision!==undefined?price.toFixed(precision):typeof payload.display_value==='string'&&/^\d+(\.\d+)?$/.test(payload.display_value)&&Number(payload.display_value)===price?payload.display_value:null;
  const lastDigitKnown=display!==null;
  const lastDigit=lastDigitKnown?Number(display.slice(-1)):previous.lastDigit;
  return {...previous,price,precision,lastDigit,lastDigitKnown,connected:true,error:null,tickCount:previous.tickCount+1,
    digitHistory:lastDigitKnown?[...previous.digitHistory,lastDigit].slice(-MAX_HISTORY):previous.digitHistory,
    priceHistory:[...previous.priceHistory,price].slice(-MAX_HISTORY),
    tickTimestamps:[...(previous.tickTimestamps??[]),epoch].slice(-MAX_HISTORY),
    lastTickAt:epoch,latencyMs:Math.max(0,now-epoch)};
}

/** One public socket for selected chart plus the configured instrument watchlist.
 * Only tick subscriptions and ping messages are sent; no token or execution path.
 */
export function useDerivTicks(symbol = 'R_100') {
  const [selected,setSelected]=useState(allowedSymbols.has(symbol)?symbol:'R_100');
  const [marketData,setMarketData]=useState<MarketTickMap>(()=>initial());
  const wsRef=useRef<WebSocket|null>(null);
  const retryTimer=useRef<ReturnType<typeof setTimeout>|null>(null);
  const pingTimer=useRef<ReturnType<typeof setInterval>|null>(null);
  const stopped=useRef(false);
  const attempts=useRef(0);
  const requestId=useRef(1);
  const pending=useRef(new Map<number,string>());
  const subscriptions=useRef(new Set<string>());

  const disconnect=useCallback(()=>{
    stopped.current=true;
    if(retryTimer.current) clearTimeout(retryTimer.current);
    if(pingTimer.current) clearInterval(pingTimer.current);
    retryTimer.current=null;pingTimer.current=null;pending.current.clear();
    const ws=wsRef.current;wsRef.current=null;
    if(ws){
      if(ws.readyState===WebSocket.OPEN)for(const id of subscriptions.current)ws.send(JSON.stringify({forget:id}));
      ws.close();
    }
    subscriptions.current.clear();
    setMarketData(prev=>Object.fromEntries(Object.entries(prev).map(([id,value])=>[id,{...value,connected:false}])));
  },[]);

  const connect=useCallback(function open(){
    if(stopped.current||wsRef.current?.readyState===WebSocket.OPEN||wsRef.current?.readyState===WebSocket.CONNECTING)return;
    let ws:WebSocket;
    try {ws=new WebSocket(DERIV_WS_URL)}
    catch {setMarketData(prev=>Object.fromEntries(Object.entries(prev).map(([id,value])=>[id,{...value,connected:false,error:'Market feed unavailable'}])));return}
    wsRef.current=ws;
    const send=(data:object)=>{if(wsRef.current===ws&&ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify(data))};
    ws.onopen=()=>{
      if(wsRef.current!==ws||stopped.current)return;
      attempts.current=0;pending.current.clear();subscriptions.current.clear();setMarketData(initial(true));
      for(const instrument of symbols){const id=requestId.current++;pending.current.set(id,instrument);send({ticks:instrument,subscribe:1,req_id:id})}
      if(pingTimer.current)clearInterval(pingTimer.current);
      pingTimer.current=setInterval(()=>send({ping:1}),30000);
    };
    ws.onmessage=event=>{
      if(wsRef.current!==ws||stopped.current)return;
      try {
        const data=JSON.parse(event.data);
        if(data.error){
          const id=pending.current.get(data.req_id)??data.echo_req?.ticks;
          if(typeof id==='string'&&allowedSymbols.has(id)){
            pending.current.delete(data.req_id);setMarketData(prev=>({...prev,[id]:{...prev[id],connected:false,error:'Instrument feed unavailable'}}));
          }
          return;
        }
        if(!data.tick)return;
        const id=data.tick.symbol??data.tick.underlying_symbol;
        if(typeof id!=='string'||!allowedSymbols.has(id))return;
        const requested=pending.current.get(data.req_id);
        if(requested&&requested!==id)return;
        pending.current.delete(data.req_id);
        if(typeof data.subscription?.id==='string')subscriptions.current.add(data.subscription.id);
        const now=Date.now();
        setMarketData(prev=>{const next=acceptPublicTick(prev[id],data.tick,now);return next===prev[id]?prev:{...prev,[id]:next}});
      } catch { /* invalid market payload is ignored */ }
    };
    ws.onerror=()=>{
      if(wsRef.current!==ws)return;
      setMarketData(prev=>Object.fromEntries(Object.entries(prev).map(([id,value])=>[id,{...value,connected:false,error:'Market feed unavailable'}])));
    };
    ws.onclose=()=>{
      if(wsRef.current!==ws)return;
      wsRef.current=null;pending.current.clear();subscriptions.current.clear();
      if(pingTimer.current)clearInterval(pingTimer.current);
      pingTimer.current=null;
      setMarketData(prev=>Object.fromEntries(Object.entries(prev).map(([id,value])=>[id,{...value,connected:false}])));
      if(!stopped.current){const backoff=Math.min(3000*2**attempts.current++,30000);retryTimer.current=setTimeout(open,backoff)}
    };
  },[]);
  useEffect(()=>{stopped.current=false;attempts.current=0;connect();return disconnect},[connect,disconnect]);
  const switchSymbol=useCallback((next:string)=>{if(allowedSymbols.has(next))setSelected(next)},[]);
  const reconnect=useCallback(()=>{disconnect();stopped.current=false;connect()},[connect,disconnect]);
  return {tickData:marketData[selected]??empty(selected),marketData,switchSymbol,reconnect};
}
