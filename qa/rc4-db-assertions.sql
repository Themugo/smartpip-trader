-- Disposable DB assertions; run all numbered repository migrations first.
INSERT INTO auth.users(id) VALUES
  ('10000000-0000-0000-0000-000000000001'),
  ('10000000-0000-0000-0000-000000000002');
-- A legacy client-written metadata row must confer no ownership or connection.
INSERT INTO public.broker_connections(user_id,account_id,environment,currency,status)
 VALUES ('10000000-0000-0000-0000-000000000002','owned-demo','demo','USD','connected');

SET ROLE service_role;
DO $$
DECLARE
  a uuid := '10000000-0000-0000-0000-000000000001';
  b uuid := '10000000-0000-0000-0000-000000000002';
  g uuid;
  g2 uuid;
  r jsonb;
  last_revision bigint;
  data jsonb := '[{"account_id":"owned-demo","account_type":"demo","currency":"USD","balance":1000.25,"status":"active"},{"account_id":"owned-real","account_type":"real","currency":"USD","balance":7.50,"status":"inactive"}]';
BEGIN
  r := public.smartpip_account_context(b,'get');
  IF r->'accounts' IS DISTINCT FROM '[]'::jsonb THEN RAISE EXCEPTION 'legacy metadata was trusted'; END IF;
  g := (public.smartpip_account_context(a,'begin')->>'generation')::uuid;
  r := public.smartpip_account_context(a,'complete',g,data);
  IF jsonb_array_length(r->'accounts') IS DISTINCT FROM 2 THEN RAISE EXCEPTION 'discovery failed: %',r; END IF;
  IF r->'accounts'->0->>'account_id' IS DISTINCT FROM 'owned-demo' OR (r->'accounts'->0->>'balance')::numeric IS DISTINCT FROM 1000.25 THEN
    RAISE EXCEPTION 'account context corrupted';
  END IF;
  IF (r->>'revision')::bigint IS DISTINCT FROM 2 OR r->>'selected_account_id' IS NOT NULL THEN RAISE EXCEPTION 'unexpected initial state'; END IF;
  last_revision := (r->>'revision')::bigint;
  IF public.smartpip_account_context(b,'select',NULL,NULL,'owned-demo')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN
    RAISE EXCEPTION 'cross-user selection allowed';
  END IF;
  IF public.smartpip_account_context(a,'select',NULL,NULL,'owned-real')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN
    RAISE EXCEPTION 'inactive account selection allowed';
  END IF;
  r := public.smartpip_account_context(a,'select',NULL,NULL,'owned-demo');
  IF r->>'selected_account_id' IS DISTINCT FROM 'owned-demo' OR (r->>'revision')::bigint<=last_revision THEN RAISE EXCEPTION 'selection failed'; END IF;
  IF public.smartpip_account_context(a,'get')->>'selected_account_id' IS DISTINCT FROM 'owned-demo' THEN RAISE EXCEPTION 'selection not durable'; END IF;
  r := public.smartpip_account_context(a,'risk',NULL,NULL,'owned-demo',
    '{"max_stake":1,"daily_loss_limit":5,"max_open_contracts":1,"max_trades_per_hour":3,"cooldown_seconds":30}');
  IF (r->'risk'->>'max_stake')::numeric IS DISTINCT FROM 1::numeric THEN RAISE EXCEPTION 'risk not persisted'; END IF;
  IF public.smartpip_account_context(b,'emergency_stop',NULL,NULL,'owned-demo')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN
    RAISE EXCEPTION 'cross-user stop allowed';
  END IF;
  IF public.smartpip_account_context(a,'risk',NULL,NULL,'owned-real','{}')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN
    RAISE EXCEPTION 'risk update to unselected account allowed';
  END IF;
  r := public.smartpip_account_context(a,'emergency_stop',NULL,NULL,'owned-demo');
  IF r->>'emergency_stopped_at' IS NULL THEN RAISE EXCEPTION 'emergency stop not persisted'; END IF;


  g := (public.smartpip_account_context(b,'begin')->>'generation')::uuid;
  IF public.smartpip_account_context(b,'complete',g,data)->>'error_code' IS DISTINCT FROM 'account_already_claimed' THEN
    RAISE EXCEPTION 'duplicate verified owner allowed';
  END IF;
  IF public.smartpip_account_context(b,'get')->'accounts' IS DISTINCT FROM '[]'::jsonb THEN
    RAISE EXCEPTION 'duplicate binding leaked partial rows';
  END IF;

  -- In-flight verification superseded by another verification, then disconnect.
  g := (public.smartpip_account_context(a,'begin')->>'generation')::uuid;
  g2 := (public.smartpip_account_context(a,'begin')->>'generation')::uuid;
  IF g=g2 OR public.smartpip_account_context(a,'complete',g,data)->>'error_code' IS DISTINCT FROM 'stale_verification' THEN
    RAISE EXCEPTION 'late broker response accepted';
  END IF;
  PERFORM public.smartpip_account_context(a,'disconnect');
  IF public.smartpip_account_context(a,'complete',g2,data)->>'error_code' IS DISTINCT FROM 'stale_verification' THEN
    RAISE EXCEPTION 'late response revived a disconnected account';
  END IF;
  IF public.smartpip_account_context(a,'get')->'accounts' IS DISTINCT FROM '[]'::jsonb THEN RAISE EXCEPTION 'disconnect failed'; END IF;

  g := (public.smartpip_account_context(a,'begin')->>'generation')::uuid;
  PERFORM public.smartpip_account_context(a,'complete',g,data);
  r := public.smartpip_account_context(a,'select',NULL,NULL,'owned-demo');
  IF r->>'emergency_stopped_at' IS NULL OR (r->'risk'->>'max_stake')::numeric IS DISTINCT FROM 1::numeric THEN
    RAISE EXCEPTION 'account stop/risk not retained across rediscovery';
  END IF;
  r := public.smartpip_account_context(a,'reset_stop',NULL,NULL,'owned-demo');
  IF r->>'emergency_stopped_at' IS NOT NULL THEN RAISE EXCEPTION 'stop latch not cleared'; END IF;
  UPDATE public.broker_connections SET verification_expires_at=clock_timestamp()-interval '1 second' WHERE user_id=a;
  r := public.smartpip_account_context(a,'get');
  IF r->'accounts' IS DISTINCT FROM '[]'::jsonb OR r->>'selected_account_id' IS NOT NULL THEN RAISE EXCEPTION 'expired balance leaked'; END IF;
  IF public.smartpip_account_context(a,'select',NULL,NULL,'owned-demo')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN
    RAISE EXCEPTION 'expired account selected';
  END IF;
END $$;
RESET ROLE;

SET ROLE authenticated;
SELECT set_config('request.jwt.claim.sub','10000000-0000-0000-0000-000000000001', false);
DO $$
BEGIN
  BEGIN
    PERFORM public.smartpip_account_context('10000000-0000-0000-0000-000000000002','get');
    RAISE EXCEPTION 'customer invoked privileged RPC';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    UPDATE public.user_trading_settings SET account_context_revision=999;
    RAISE EXCEPTION 'customer modified verification revision';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    UPDATE public.broker_connections SET status='connected';
    RAISE EXCEPTION 'customer forged broker status';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    PERFORM * FROM public.broker_connections;
    RAISE EXCEPTION 'customer read stale raw broker records';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  IF (SELECT count(*) FROM public.user_trading_settings) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'settings RLS leaked rows'; END IF;
  UPDATE public.user_trading_settings SET max_stake=2 WHERE user_id=auth.uid();
  IF NOT FOUND THEN RAISE EXCEPTION 'valid settings preference was broken'; END IF;
END $$;
RESET ROLE;

SET ROLE anon;
DO $$
BEGIN
  BEGIN
    PERFORM public.smartpip_account_context('10000000-0000-0000-0000-000000000001','get');
    RAISE EXCEPTION 'anonymous invoked privileged RPC';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    PERFORM * FROM public.trades;
    RAISE EXCEPTION 'anonymous read legacy shared trades';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
SELECT 'PASS RC4 account ownership, expiry, disconnect races, legacy isolation and role privileges' AS certification;
