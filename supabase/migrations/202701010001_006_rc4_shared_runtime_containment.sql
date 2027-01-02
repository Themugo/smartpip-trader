-- Review and apply separately. This is a privilege migration, not data deletion.
-- Legacy trading rows have no customer ownership; only the service role may access
-- them through explicitly authorized operator endpoints. Existing records are retained.
BEGIN;
REVOKE ALL ON TABLE public.trades, public.trade_statistics, public.performance_metrics,
  public.audit_log, public.system_settings FROM anon, authenticated;
DROP POLICY IF EXISTS "anon_select_trades" ON public.trades;
DROP POLICY IF EXISTS "anon_insert_trades" ON public.trades;
DROP POLICY IF EXISTS "anon_update_trades" ON public.trades;
DROP POLICY IF EXISTS "anon_delete_trades" ON public.trades;
DROP POLICY IF EXISTS "anon_select_stats" ON public.trade_statistics;
DROP POLICY IF EXISTS "anon_update_stats" ON public.trade_statistics;
DROP POLICY IF EXISTS "anon_insert_stats" ON public.trade_statistics;
DROP POLICY IF EXISTS "anon_select_metrics" ON public.performance_metrics;
DROP POLICY IF EXISTS "anon_insert_metrics" ON public.performance_metrics;
DROP POLICY IF EXISTS "anon_select_audit" ON public.audit_log;
DROP POLICY IF EXISTS "anon_insert_audit" ON public.audit_log;
DROP POLICY IF EXISTS "anon_select_settings" ON public.system_settings;
DROP POLICY IF EXISTS "anon_update_settings" ON public.system_settings;

-- Broker connection metadata is server-owned and cannot confer authorization.
-- Keep existing customer read RLS. Never convert metadata into a verified session.
DROP POLICY IF EXISTS "broker_connections_insert_own" ON public.broker_connections;
DROP POLICY IF EXISTS "broker_connections_update_own" ON public.broker_connections;
DROP POLICY IF EXISTS "broker_connections_delete_own" ON public.broker_connections;
REVOKE INSERT, UPDATE, DELETE ON public.broker_connections FROM anon, authenticated;
COMMIT;
