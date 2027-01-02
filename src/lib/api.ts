/**
 * SmartPip Unified API Client
 * 
 * Consolidated API client with:
 * - Supabase Edge Function integration
 * - Retry logic with exponential backoff
 * - Timeout handling
 * - All trading and platform endpoints
 * 
 * @version 4.0.0
 */

import { supabase, supabaseConfigured, validServiceOrigin, AUTH_TIMEOUT_MS } from './supabase';
import { VITE_API_URL, VITE_SUPABASE_URL, VITE_SUPABASE_ANON_KEY } from './env';

// ============================================
// Configuration
// ============================================

const EDGE_FUNCTION_URL = supabaseConfigured
  ? `${VITE_SUPABASE_URL}/functions/v1/trading-api`
  : '';
const API_BASE = validServiceOrigin(VITE_API_URL,import.meta.env.DEV) ? new URL(VITE_API_URL).origin : '';
const API_V2_BASE = `${API_BASE}/api/v2`;

/** Canonical backend origin. Empty means same-origin (local development). */
export const API_BASE_URL = API_BASE;

// Retry configuration
const DEFAULT_TIMEOUT = 10000;
const DEFAULT_RETRIES = 3;
const DEFAULT_RETRY_DELAY = 1000;

// ============================================
// Types
// ============================================

export interface ApiResponse<T = unknown> {
  data: T | null;
  error: string | null;
  status: number;
}

export interface RequestConfig {
  timeout?: number;
  retries?: number;
  retryDelay?: number;
  headers?: Record<string, string>;
}

export interface WorkspaceListResponse {
  workspaces: Array<{
    id: string;
    type: string;
    name: string;
    description: string;
    icon: string;
    route: string;
    order: number;
    is_default: boolean;
  }>;
  favorites: string[];
}

// ============================================
// Utilities
// ============================================

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isRetryable(error: { status?: number; message?: string }): boolean {
  if (!error.status) return true;
  if (error.status >= 500 || error.status === 429) return true;
  if (error.message?.includes('timeout')) return true;
  return false;
}

async function fetchWithTimeout(
  url: string,
  options: RequestInit,
  timeout: number
): Promise<Response> {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeout);

  try {
    const response = await fetch(url, {
      ...options,
      signal: controller.signal,
    });
    clearTimeout(timeoutId);
    return response;
  } catch (error) {
    clearTimeout(timeoutId);
    if (error instanceof Error && error.name === 'AbortError') {
      throw new Error(`Request timeout after ${timeout}ms`);
    }
    throw error;
  }
}

// ============================================
// Core Fetch Function
// ============================================

async function apiFetch<T = unknown>(
  url: string,
  options: RequestInit = {},
  config: RequestConfig = {}
): Promise<ApiResponse<T>> {
  const {
    timeout = DEFAULT_TIMEOUT,
    retries = !options.method || options.method === "GET" ? DEFAULT_RETRIES : 0,
    retryDelay = DEFAULT_RETRY_DELAY,
  } = config;

  if (import.meta.env.PROD && !/^https:\/\//i.test(url)) {
    return { data: null, error: 'Service is not configured.', status: 503 };
  }

  // Get auth token
  let token='';
  if(supabaseConfigured){
    let timer:ReturnType<typeof setTimeout>|undefined;
    try {
      const result=await Promise.race([supabase.auth.getSession(),new Promise<never>((_,reject)=>{timer=setTimeout(()=>reject(new Error('Authentication timed out')),AUTH_TIMEOUT_MS)})]);
      if(result.error)throw result.error;
      token=result.data.session?.access_token??VITE_SUPABASE_ANON_KEY;
    } catch {
      return {data:null,error:'Authentication service unavailable.',status:503};
    } finally {clearTimeout(timer)}
  }

  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(token?{Authorization:`Bearer ${token}`}:{}),
    ...options.headers as Record<string, string>,
  };

  let lastError: string | null = null;

  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      const response = await fetchWithTimeout(url, {
        ...options,
        headers,
      }, timeout);

      if (!response.ok) {
        let errorData: { error?: string; detail?: string } = {};
        try {
          errorData = await response.json();
        } catch {
          // Response might not be JSON
        }
        
        const errorMsg = response.status>=500 ? 'Service unavailable.' : typeof errorData.error==='string' ? errorData.error : typeof errorData.detail==='string' ? errorData.detail : `HTTP ${response.status}`;
        
        // Don't retry client errors (except 429)
        if (response.status >= 400 && response.status < 500 && response.status !== 429) {
          return { data: null, error: errorMsg, status: response.status };
        }
        
        lastError = errorMsg;
        if (attempt < retries && isRetryable({ status: response.status })) {
          await sleep(retryDelay * (attempt + 1));
          continue;
        }
        
        return { data: null, error: errorMsg, status: response.status };
      }

      const data = await response.json();
      return { data, error: null, status: response.status };

    } catch (error) {
      lastError = error instanceof Error && error.message.startsWith('Request timeout') ? 'Request timeout' : 'Service unavailable.';
      
      if (attempt < retries && isRetryable({ message: lastError })) {
        await sleep(retryDelay * (attempt + 1));
        continue;
      }
      
      return { data: null, error: lastError, status: 0 };
    }
  }

  return { data: null, error: lastError || 'Max retries exceeded', status: 0 };
}

// ============================================
// Edge Function API (trading-api)
// ============================================

const edgeFunctionFetch = <T = unknown>(
  path: string,
  options: RequestInit = {},
  config: RequestConfig = {}
): Promise<ApiResponse<T>> => {
  const url = `${EDGE_FUNCTION_URL}/${path}`;
  return apiFetch<T>(url, options, config);
};

// ============================================
// V2 API Fetch
// ============================================

const v2Fetch = <T = unknown>(
  path: string,
  options: RequestInit = {},
  config: RequestConfig = {}
): Promise<ApiResponse<T>> => {
  const url = `${API_V2_BASE}${path}`;
  return apiFetch<T>(url, options, config);
};

// ============================================
// API Exports
// ============================================

export interface VerifiedAccount {
  account_id: string;
  account_type: 'demo' | 'real';
  currency: string;
  balance: number;
  status: 'active' | 'inactive';
}

export interface RiskPreferences {
  max_stake: number;
  daily_loss_limit: number;
  max_open_contracts: number;
  max_trades_per_hour: number;
  cooldown_seconds: number;
}

export interface AccountContext {
  mode: 'public_preview' | 'account_preview';
  revision: number;
  accounts: VerifiedAccount[];
  selected_account_id: string | null;
  verified_at: string | null;
  expires_at: string | null;
  broker_session_available: boolean;
  broker_session_connected: boolean;
  broker_session_state: 'connecting' | 'connected' | 'reauthorization_required' | 'disconnected';
  session_balance: number | null;
  session_checked_at: string | null;
  session_expires_at: string | null;
  reconciliation_state: 'waiting' | 'checked' | 'attention_required' | 'unavailable';
  execution_allowed: false;
  automation_state: 'STOPPED' | 'EMERGENCY_STOPPED';
  risk: RiskPreferences | null;
  emergency_stopped_at: string | null;
  reason: string;
}

export interface LedgerOrder {
  order_key: string;
  market: string;
  contract_type: string;
  direction: string;
  order_state: 'requested' | 'submitted' | 'open' | 'settled' | 'rejected' | 'expired' | 'reconciliation_required';
  requested_stake: number;
  quoted_stake: number;
  accepted_stake: number | null;
  potential_payout: number;
  actual_payout: number | null;
  profit: number | null;
  contract_id: string | null;
  requested_at: string;
  submitted_at: string | null;
  opened_at: string | null;
  settled_at: string | null;
}
export interface LedgerSnapshot {
  account_id: string;
  environment: 'demo' | 'real';
  currency: string;
  revision: number;
  scope: 'recorded_orders_only';
  broker_history_certified: false;
  total_orders: number;
  settled_orders: number;
  recorded_realized_pnl: number | null;
  known_open_exposure: number | null;
  unresolved_submissions: number;
  orders: LedgerOrder[];
}

async function accountOrders(accountId: string): Promise<ApiResponse<LedgerSnapshot>> {
  if (!API_BASE && import.meta.env.PROD) return { data:null, error:'Trading backend is not configured.',status:503 };
  const result = await apiFetch<LedgerSnapshot>(`${API_BASE}/api/account-context/orders?account_id=${encodeURIComponent(accountId)}`, { cache:'no-store' }, { retries:0 });
  const data = result.data;
  if (data && (data.account_id !== accountId || data.scope !== 'recorded_orders_only' ||
      data.broker_history_certified !== false || !Array.isArray(data.orders) || !Number.isSafeInteger(data.revision))) {
    return { data:null, error:'Order ledger returned an unverified account context.',status:502 };
  }
  return result;
}

async function accountContextRequest(path = '', body?: Record<string, unknown>): Promise<ApiResponse<AccountContext>> {
  if (!API_BASE && import.meta.env.PROD) return { data: null, error: 'Trading backend is not configured.', status: 503 };
  const result = await apiFetch<AccountContext>(`${API_BASE}/api/account-context${path}`, body ? { method: 'POST', body: JSON.stringify(body), cache: 'no-store' } : { cache: 'no-store' }, { retries: 0, timeout: path==='/session'?30000:10000 });
  const context = result.data;
  if (context && (!Number.isSafeInteger(context.revision) || context.revision < 0 ||
      !Array.isArray(context.accounts) || typeof context.broker_session_connected !== 'boolean' || context.execution_allowed !== false ||
      !['connecting','connected','reauthorization_required','disconnected'].includes(context.broker_session_state) ||
      context.broker_session_connected !== (context.broker_session_state==='connected') ||
      (context.broker_session_state==='connecting' && (!context.session_expires_at || !Number.isFinite(Date.parse(context.session_expires_at)))) ||
      (context.broker_session_connected && (!context.broker_session_available || !Number.isFinite(context.session_balance) ||
        !context.session_checked_at || !Number.isFinite(Date.parse(context.session_checked_at)) ||
        !context.session_expires_at || !Number.isFinite(Date.parse(context.session_expires_at)) || Date.parse(context.session_expires_at)<=Date.now() ||
        (context.session_balance??-1)<0 || Date.parse(context.session_checked_at)>Date.now()+2000 ||
        Date.now()-Date.parse(context.session_checked_at)>45000 ||
        !context.accounts.some(a=>a.account_id===context.selected_account_id&&a.status==='active'))) ||
      !['STOPPED','EMERGENCY_STOPPED'].includes(context.automation_state))) {
    return { data: null, error: 'Account service returned an uncertified context.', status: 502 };
  }
  return result;
}

export const api = {
  accountContext: {
    get: () => accountContextRequest(),
    orders: accountOrders,
    discover: (token: string) => accountContextRequest('/discover', { token }),
    connectSession: (accountId: string, revision: number, token: string) => accountContextRequest('/session', { account_id: accountId, revision, token }),
    revokeSession: (accountId: string, revision: number) => accountContextRequest('/session/revoke', { account_id: accountId, revision }),
    select: (accountId: string) => accountContextRequest('/select', { account_id: accountId }),
    disconnect: () => accountContextRequest('/disconnect', {}),
    saveRisk: (accountId: string, risk: RiskPreferences) => accountContextRequest('/risk', { account_id: accountId, risk }),
    emergencyStop: (accountId: string) => accountContextRequest('/emergency-stop', { account_id: accountId }),
    resetStop: (accountId: string) => accountContextRequest('/reset-stop', { account_id: accountId }),
  },

  // Canonical backend trade operation. The browser never opens a Deriv
  // trading socket; the backend applies AI/risk gates and owns the broker session.
  executeTrade: (data: {
    contract_type: string;
    symbol: string;
    amount: number;
    duration: number;
    duration_unit: 't' | 's' | 'm';
    barrier?: string;
    prediction?: string;
  }) => apiFetch<{
    success: boolean;
    contract_id?: string;
    buy_price?: number;
    payout?: number;
    status?: string;
    error?: string;
  }>(`${API_BASE}/api/trade`, { method: 'POST', body: JSON.stringify(data) }, { timeout: 15000, retries: 0 }),

  // Core trading operations (Edge Function)
  getTrades: () => edgeFunctionFetch('trades'),
  getStatistics: () => edgeFunctionFetch('statistics'),
  getSettings: () => edgeFunctionFetch('settings'),
  updateSettings: (data: Record<string, unknown>) =>
    edgeFunctionFetch('settings', { method: 'PATCH', body: JSON.stringify(data) }),
  getAuditLog: () => edgeFunctionFetch('audit'),
  logAudit: (data: { action: string; actor: string; ip_address?: string; details?: Record<string, unknown> }) =>
    edgeFunctionFetch('audit', { method: 'POST', body: JSON.stringify(data) }),
  health: () => edgeFunctionFetch('health'),

  // Canonical FastAPI market/AI endpoints. These are read-only for the
  // end-user terminal; trading remains behind POST /api/trade.
  market: {
    list: () => apiFetch<{ markets: string[]; current_market: string }>(`${API_BASE}/api/markets`),
  },
  ai: {
    getSignals: () => apiFetch<{
      symbol?: string;
      last_tick_epoch?: number;
      expires_at_epoch?: number;
      execution_qualified?: boolean;
      confidence_definition?: string;
      timestamp: string;
      consensus: Record<string, unknown> | null;
      signals: unknown[];
      analyzer_weights: Record<string, number>;
      market_entropy: number;
      entropy_pct: number;
      pattern_health: Record<string, unknown>;
    }>(`${API_BASE}/api/signals`),
    getPatterns: () => apiFetch<Record<string, unknown>>(`${API_BASE}/api/patterns`),
  },
  // Plugin API (v2)
  plugins: {
    list: () => v2Fetch('/plugins/'),
    load: (pluginId: string, pluginClass: string, config?: object, enabled?: boolean) =>
      v2Fetch('/plugins/load', {
        method: 'POST',
        body: JSON.stringify({ pluginId, pluginClass, config, enabled }),
      }),
    enable: (pluginId: string) =>
      v2Fetch(`/plugins/${pluginId}/enable`, { method: 'POST' }),
    disable: (pluginId: string) =>
      v2Fetch(`/plugins/${pluginId}/disable`, { method: 'POST' }),
    reload: (pluginId: string) =>
      v2Fetch(`/plugins/${pluginId}/reload`, { method: 'POST' }),
    uninstall: (pluginId: string) =>
      v2Fetch(`/plugins/${pluginId}`, { method: 'DELETE' }),
    getConfig: (pluginId: string) =>
      v2Fetch(`/plugins/${pluginId}/config`),
    updateConfig: (pluginId: string, config: object) =>
      v2Fetch(`/plugins/${pluginId}/config`, {
        method: 'PUT',
        body: JSON.stringify(config),
      }),
  },

  // Marketplace API (v2)
  marketplace: {
    list: (params?: { status?: string; tags?: string; search?: string }) => {
      const query = new URLSearchParams(params as Record<string, string>).toString();
      return v2Fetch(`/marketplace/${query ? `?${query}` : ''}`);
    },
    search: (q: string, maxResults?: number) =>
      v2Fetch(`/marketplace/search?q=${encodeURIComponent(q)}${maxResults ? `&max_results=${maxResults}` : ''}`),
    install: (pluginId: string, version?: string) =>
      v2Fetch(`/marketplace/${pluginId}/install`, {
        method: 'POST',
        body: JSON.stringify({ version }),
      }),
    uninstall: (pluginId: string) =>
      v2Fetch(`/marketplace/${pluginId}/uninstall`, { method: 'POST' }),
    update: (pluginId: string, version: string) =>
      v2Fetch(`/marketplace/${pluginId}/update`, {
        method: 'POST',
        body: JSON.stringify({ version }),
      }),
    checkUpdates: () => v2Fetch('/marketplace/updates'),
    getInstalled: () => v2Fetch('/marketplace/installed'),
    getFavorites: () => v2Fetch('/marketplace/favorites'),
    addFavorite: (pluginId: string) =>
      v2Fetch(`/marketplace/${pluginId}/favorite`, { method: 'POST' }),
    removeFavorite: (pluginId: string) =>
      v2Fetch(`/marketplace/${pluginId}/favorite`, { method: 'DELETE' }),
  },

  // Orchestrator API (v2)
  orchestrator: {
    getConfig: () => v2Fetch('/orchestrator/config'),
    updateConfig: (config: object) =>
      v2Fetch('/orchestrator/config', {
        method: 'PUT',
        body: JSON.stringify(config),
      }),
    getSignals: (limit?: number, direction?: string) => {
      const params = new URLSearchParams();
      if (limit) params.set('limit', limit.toString());
      if (direction) params.set('direction', direction);
      const query = params.toString();
      return v2Fetch(`/orchestrator/signals${query ? `?${query}` : ''}`);
    },
    getStatistics: () => v2Fetch('/orchestrator/statistics'),
    reset: () => v2Fetch('/orchestrator/reset', { method: 'POST' }),
  },

  // Account API (v2)
  accounts: {
    getStatus: () => v2Fetch('/accounts/status'),
    login: (apiToken: string) =>
      v2Fetch('/accounts/login', {
        method: 'POST',
        body: JSON.stringify({ api_token: apiToken }),
      }),
    logout: () => v2Fetch('/accounts/logout', { method: 'POST' }),
    listAccounts: () => v2Fetch('/accounts/accounts'),
    getAccount: (accountId: string) =>
      v2Fetch(`/accounts/accounts/${accountId}`),
    switchAccount: (accountId: string) =>
      v2Fetch(`/accounts/accounts/${accountId}/switch`, { method: 'POST' }),
    switchToDemo: () => v2Fetch('/accounts/switch/demo', { method: 'POST' }),
    switchToReal: () => v2Fetch('/accounts/switch/real', { method: 'POST' }),
    getBalances: () => v2Fetch('/accounts/balances'),
  },

  // Workspace API (v2)
  workspaces: {
    list: () => v2Fetch<WorkspaceListResponse>('/workspaces/'),
    get: (workspaceId: string) =>
      v2Fetch(`/workspaces/${workspaceId}`),
    addFavorite: (workspaceId: string) =>
      v2Fetch(`/workspaces/${workspaceId}/favorites`, { method: 'POST' }),
    removeFavorite: (workspaceId: string) =>
      v2Fetch(`/workspaces/${workspaceId}/favorites`, { method: 'DELETE' }),
    getFavorites: () => v2Fetch('/workspaces/favorites'),
    getCurrent: () => v2Fetch('/workspaces/current'),
    activate: (workspaceId: string) =>
      v2Fetch(`/workspaces/${workspaceId}/activate`, { method: 'POST' }),
    getPreferences: (workspaceId: string) =>
      v2Fetch(`/workspaces/${workspaceId}/preferences`),
    updatePreferences: (workspaceId: string, preferences: object) =>
      v2Fetch(`/workspaces/${workspaceId}/preferences`, {
        method: 'PUT',
        body: JSON.stringify(preferences),
      }),
  },

  // Risk API (v2)
  risk: {
    getStatus: () => v2Fetch('/risk/status'),
    getLimits: () => v2Fetch('/risk/limits'),
    updateLimits: (limits: object) =>
      v2Fetch('/risk/limits', {
        method: 'PUT',
        body: JSON.stringify(limits),
      }),
    validateTrade: (params: {
      pluginId: string;
      market: string;
      direction: string;
      amount: number;
      balance: number;
    }) => v2Fetch('/risk/validate', {
      method: 'POST',
      body: JSON.stringify(params),
    }),
    getMetrics: () => v2Fetch('/risk/metrics'),
    getEvents: (params?: { since?: string; level?: string; limit?: number }) => {
      const query = new URLSearchParams(params as Record<string, string>).toString();
      return v2Fetch(`/risk/events${query ? `?${query}` : ''}`);
    },
    reset: () => v2Fetch('/risk/reset', { method: 'POST' }),
    emergencyStop: (reason: string) =>
      v2Fetch('/risk/emergency-stop', {
        method: 'POST',
        body: JSON.stringify({ reason }),
      }),
    getKillSwitchStatus: () => v2Fetch('/risk/kill-switch'),
    resetKillSwitch: () =>
      v2Fetch('/risk/kill-switch/reset', { method: 'POST' }),
  },

  // Cloud Sync API (v2)
  sync: {
    getStatus: () => v2Fetch('/sync/status'),
    sync: () => v2Fetch('/sync/sync', { method: 'POST' }),
    getConflicts: () => v2Fetch('/sync/conflicts'),
    resolveConflict: (key: string, resolution: 'local' | 'remote') =>
      v2Fetch(`/sync/conflicts/${key}/resolve`, {
        method: 'POST',
        body: JSON.stringify({ resolution }),
      }),
    getData: () => v2Fetch('/sync/data'),
    updateData: (key: string, data: object) =>
      v2Fetch(`/sync/data/${key}`, {
        method: 'PUT',
        body: JSON.stringify(data),
      }),
  },

  // Generic request methods for extensibility
  get: <T = unknown>(url: string, config?: RequestConfig) => v2Fetch<T>(url, {}, config),
  post: <T = unknown>(url: string, body: unknown, config?: RequestConfig) =>
    v2Fetch<T>(url, { method: 'POST', body: JSON.stringify(body) }, config),
  put: <T = unknown>(url: string, body: unknown, config?: RequestConfig) =>
    v2Fetch<T>(url, { method: 'PUT', body: JSON.stringify(body) }, config),
  patch: <T = unknown>(url: string, body: unknown, config?: RequestConfig) =>
    v2Fetch<T>(url, { method: 'PATCH', body: JSON.stringify(body) }, config),
  delete: <T = unknown>(url: string, config?: RequestConfig) =>
    v2Fetch<T>(url, { method: 'DELETE' }, config),
};

export default api;
