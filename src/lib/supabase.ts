import { createClient, SupabaseClient, User } from '@supabase/supabase-js';
import { VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY } from './env';

export type { User };

const supabaseUrl = VITE_SUPABASE_URL;
const supabaseKey = VITE_SUPABASE_ANON_KEY;

export function validServiceOrigin(value:string, allowLocal=false):boolean {
  try {
    const url=new URL(value);
    const secure=url.protocol==='https:'||(allowLocal&&url.protocol==='http:'&&['localhost','127.0.0.1','[::1]'].includes(url.hostname));
    return secure&&!url.username&&!url.password&&!url.search&&!url.hash&&url.pathname==='/';
  } catch {return false}
}

export const supabaseConfigured = validServiceOrigin(supabaseUrl,import.meta.env.DEV) && Boolean(supabaseKey.trim());

// Real client with sensible auth defaults
export const supabase: SupabaseClient = supabaseConfigured
  ? createClient(supabaseUrl, supabaseKey, {
      auth: {
        persistSession: true,
        autoRefreshToken: true,
        detectSessionInUrl: true,
      },
    })
  : createClient('https://placeholder.supabase.co', 'placeholder', {
      auth: { persistSession: false, autoRefreshToken: false },
    });

// Maximum time (ms) to wait for a Supabase auth response before giving up
export const AUTH_TIMEOUT_MS = 5_000;

export type Trade = {
  id: string;
  market: string;
  type: string;
  direction: string;
  amount: number;
  confidence: number;
  reason: string | null;
  entry_price: number;
  entry_time: string;
  exit_time: string | null;
  profit: number | null;
  contract_id: string | null;
  created_at: string;
};

export type TradeStatistics = {
  id: number;
  total_trades: number;
  wins: number;
  losses: number;
  win_rate: number;
  total_profit: number;
  session_pnl: number;
  best_trade: number;
  worst_trade: number;
  avg_win: number;
  avg_loss: number;
  updated_at: string;
};

export type SystemSettings = {
  id: number;
  base_amount: number;
  auto_trading: boolean;
  max_trades_per_hour: number;
  min_confidence: number;
  stop_loss: number;
  take_profit: number;
  max_consecutive_losses: number;
  enable_even_odd: boolean;
  enable_rise_fall: boolean;
  enable_over_under: boolean;
  enable_match_diff: boolean;
  enable_digit_analysis: boolean;
  updated_at: string;
};

export type AuditLogEntry = {
  id: string;
  action: string;
  actor: string;
  ip_address: string | null;
  details: Record<string, unknown>;
  timestamp: string;
};

export type AuthState = {
  user: User | null;
  loading: boolean;
};
