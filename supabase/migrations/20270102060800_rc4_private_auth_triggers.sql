-- Auth onboarding triggers execute only as triggers, never as exposed RPCs.
-- Preserve existing trigger bodies and ownership; constrain name resolution.
BEGIN;
ALTER FUNCTION public.handle_new_user_profile() SET search_path = pg_catalog, public;
ALTER FUNCTION public.handle_new_user_trading_settings() SET search_path = pg_catalog, public;
REVOKE EXECUTE ON FUNCTION public.handle_new_user_profile() FROM PUBLIC, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.handle_new_user_trading_settings() FROM PUBLIC, anon, authenticated;
COMMIT;
