-- Disposable DB assertions; run all numbered repository migrations first.
-- Auth onboarding functions must remain trigger-only, not callable client RPCs.
DO $$
BEGIN
  IF has_function_privilege('anon','public.handle_new_user_profile()','EXECUTE')
    OR has_function_privilege('authenticated','public.handle_new_user_profile()','EXECUTE')
    OR has_function_privilege('anon','public.handle_new_user_trading_settings()','EXECUTE')
    OR has_function_privilege('authenticated','public.handle_new_user_trading_settings()','EXECUTE') THEN
    RAISE EXCEPTION 'Authentication trigger RPC exposed';
  END IF;
END $$;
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
    PERFORM public.smartpip_broker_session('10000000-0000-0000-0000-000000000001','owned-demo','status',0);
    RAISE EXCEPTION 'anonymous invoked session RPC';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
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

-- Canonical existing trades table: account isolation, atomic claim, recovery and
-- settlement evidence. These are disposable synthetic rows, not broker trades.
SET ROLE service_role;
DO $$
DECLARE
  a uuid := '10000000-0000-0000-0000-000000000001';
  b uuid := '10000000-0000-0000-0000-000000000002';
  k1 uuid := '20000000-0000-0000-0000-000000000001';
  k2 uuid := '20000000-0000-0000-0000-000000000002';
  k3 uuid := '20000000-0000-0000-0000-000000000003';
  k4 uuid := '20000000-0000-0000-0000-000000000004';
  k5 uuid := '20000000-0000-0000-0000-000000000005';
  g uuid;
  r jsonb;
  q jsonb;
  q2 jsonb;
  ack jsonb;
  settle jsonb;
  rev bigint;
  instance uuid := '30000000-0000-0000-0000-000000000001';
  other uuid := '30000000-0000-0000-0000-000000000002';
  lease uuid;
  stale_lease uuid;
  lease_args jsonb;
  data jsonb := '[{"account_id":"owned-demo","account_type":"demo","currency":"USD","balance":1000.25,"status":"active"},{"account_id":"owned-real","account_type":"real","currency":"USD","balance":7.50,"status":"active"}]';
BEGIN
  g := (public.smartpip_account_context(a,'begin')->>'generation')::uuid;
  PERFORM public.smartpip_account_context(a,'complete',g,data);
  PERFORM public.smartpip_account_context(a,'select',NULL,NULL,'owned-demo');
  PERFORM public.smartpip_account_context(a,'risk',NULL,NULL,'owned-demo',
    '{"max_stake":2,"daily_loss_limit":5,"max_open_contracts":1,"max_trades_per_hour":10,"cooldown_seconds":0}');
  rev := (SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=a);
  stale_lease := gen_random_uuid();
  IF public.smartpip_broker_session(b,'owned-demo','acquire',rev,instance,stale_lease)->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'cross-user lease'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev-1,instance,stale_lease)->>'error_code' IS DISTINCT FROM 'stale_session_revision' THEN RAISE EXCEPTION 'stale acquisition'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,instance,stale_lease)->>'acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease not acquired'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','status',rev)->>'state' IS DISTINCT FROM 'connecting' THEN RAISE EXCEPTION 'unverified handshake advertised as connected'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,other,gen_random_uuid())->>'error_code' IS DISTINCT FROM 'session_owned' THEN RAISE EXCEPTION 'second owner acquired live lease'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,other,stale_lease,1000,'checked')->>'error_code' IS DISTINCT FROM 'session_fenced' THEN RAISE EXCEPTION 'foreign instance heartbeat'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,instance,stale_lease,1000,'checked')->>'owned' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'owner heartbeat failed'; END IF;
  r := public.smartpip_broker_session(a,'owned-demo','status',rev);
  IF r->>'state' IS DISTINCT FROM 'connected' OR (r->>'balance')::numeric IS DISTINCT FROM 1000 OR r ? 'session_lease_id' OR r ? 'session_instance_id' THEN RAISE EXCEPTION 'invalid durable status'; END IF;
  UPDATE public.broker_connections SET session_lease_expires_at=clock_timestamp()-interval '1 second' WHERE user_id=a AND account_id='owned-demo';
  IF public.smartpip_broker_session(a,'owned-demo','status',rev)->>'state' IS DISTINCT FROM 'reauthorization_required' THEN RAISE EXCEPTION 'expired session remained connected'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,instance,stale_lease,1000,'waiting')->>'error_code' IS DISTINCT FROM 'session_fenced' THEN RAISE EXCEPTION 'expired heartbeat resurrected lease'; END IF;
  rev := (SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=a);
  lease := gen_random_uuid();
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,instance,lease)->>'acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease acquisition failed'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,instance,lease,1000,'waiting')->>'owned' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease heartbeat failed'; END IF;
  lease_args := jsonb_build_object('expected_revision',rev,'instance_id',instance,'lease_id',lease);
  IF public.smartpip_broker_session(a,'owned-demo','release',rev,instance,stale_lease)->>'released' IS DISTINCT FROM 'false' THEN RAISE EXCEPTION 'late release removed new lease'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','revoke',rev)->>'released' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'revoke failed'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','check',rev,instance,lease)->>'error_code' IS DISTINCT FROM 'stale_session_revision' THEN RAISE EXCEPTION 'revoked lease retained authority'; END IF;
  rev := (SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=a);
  lease := gen_random_uuid();
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,instance,lease)->>'acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease acquisition failed'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,instance,lease,1000,'waiting')->>'owned' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease heartbeat failed'; END IF;
  lease_args := jsonb_build_object('expected_revision',rev,'instance_id',instance,'lease_id',lease);
  q := jsonb_build_object('market','R_100','contract_type','CALL','direction','RISE','currency','USD',
    'requested_stake',1,'quoted_stake',1,'potential_payout',1.8,'quote_id','fixture-quote-1',
    'quote_expires_at',clock_timestamp()+interval '20 seconds');
  q2 := q || '{"quote_id":"fixture-quote-2"}';
  IF public.smartpip_order_ledger(b,'owned-demo','list')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'cross-user ledger list'; END IF;
  IF public.smartpip_order_ledger(b,'owned-demo','request',k1,q || jsonb_build_object('expected_revision',(SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=b)))->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'cross-user order'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q)->>'error_code' IS DISTINCT FROM 'stale_session_revision' THEN RAISE EXCEPTION 'missing revision accepted'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q || '{"expected_revision":-1}')->>'error_code' IS DISTINCT FROM 'stale_session_revision' THEN RAISE EXCEPTION 'wrong revision accepted'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q || jsonb_build_object('expected_revision',rev))->>'error_code' IS DISTINCT FROM 'session_fenced' THEN RAISE EXCEPTION 'missing lease accepted'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q || lease_args || jsonb_build_object('instance_id',other))->>'error_code' IS DISTINCT FROM 'session_fenced' THEN RAISE EXCEPTION 'foreign lease instance accepted'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q || lease_args)->>'state' IS DISTINCT FROM 'requested' THEN RAISE EXCEPTION 'order reservation'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q || lease_args)->>'duplicate' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'idempotent reserve'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k1,q || '{"market":"R_50"}' || lease_args)->>'error_code' IS DISTINCT FROM 'idempotency_conflict' THEN RAISE EXCEPTION 'idempotency payload mismatch'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','request',k2,q || lease_args)->>'error_code' IS DISTINCT FROM 'duplicate_quote' THEN RAISE EXCEPTION 'duplicate quote'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k1,lease_args)->>'claim_acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'submission claim'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k1,lease_args)->>'error_code' IS DISTINCT FROM 'submission_already_claimed' THEN RAISE EXCEPTION 'duplicate submission'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','ambiguous',k1)->>'state' IS DISTINCT FROM 'reconciliation_required' THEN RAISE EXCEPTION 'uncertain purchase'; END IF;
  PERFORM public.smartpip_order_ledger(a,'owned-demo','request',k2,q2 || lease_args);
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k2,lease_args)->>'error_code' IS DISTINCT FROM 'reconciliation_required' THEN RAISE EXCEPTION 'unresolved order allowed new buy'; END IF;
  r := public.smartpip_order_ledger(a,'owned-demo','list');
  IF (r->>'unresolved_submissions')::int IS DISTINCT FROM 1 OR r->>'recorded_realized_pnl' IS NOT NULL THEN RAISE EXCEPTION 'fabricated P&L or unresolved state hidden'; END IF;
  -- Selected account changes, but already-originated contracts can reconcile.
  PERFORM public.smartpip_account_context(a,'select',NULL,NULL,'owned-real');
  lease_args := jsonb_build_object('expected_revision',(SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=a));
  IF public.smartpip_order_ledger(a,'owned-real','request',k3,q || '{"quote_id":"fixture-real","currency":"USD"}' || lease_args)->>'error_code' IS DISTINCT FROM 'account_execution_blocked' THEN RAISE EXCEPTION 'real reservation allowed'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','list')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'unselected ledger read allowed'; END IF;
  ack := jsonb_build_object('contract_id','fixture-contract','transaction_id','fixture-purchase','accepted_stake',1,'entry_price',100,
     'opened_at',clock_timestamp());
  IF public.smartpip_order_ledger(b,'owned-demo','acknowledge',k1,ack)->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'foreign acknowledgement'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','acknowledge',k1,ack)->>'state' IS DISTINCT FROM 'open' THEN RAISE EXCEPTION 'reconciled acknowledgement not saved'; END IF;
  PERFORM public.smartpip_account_context(a,'select',NULL,NULL,'owned-demo');
  rev := (SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=a);
  lease := gen_random_uuid();
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,instance,lease)->>'acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease acquisition failed'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,instance,lease,1000,'waiting')->>'owned' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease heartbeat failed'; END IF;
  lease_args := jsonb_build_object('expected_revision',rev,'instance_id',instance,'lease_id',lease);
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k2,lease_args)->>'error_code' IS DISTINCT FROM 'stale_order' THEN RAISE EXCEPTION 'old account revision submitted'; END IF;
  q2 := q || jsonb_build_object('quote_id','fixture-quote-3','quote_expires_at',clock_timestamp()+interval '20 seconds');
  PERFORM public.smartpip_order_ledger(a,'owned-demo','request',k3,q2 || lease_args);
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k3,lease_args)->>'error_code' IS DISTINCT FROM 'risk_limit' THEN RAISE EXCEPTION 'open exposure cap ignored'; END IF;
  r := public.smartpip_order_ledger(a,'owned-demo','pending',NULL,lease_args);
  IF jsonb_array_length(r->'orders') IS DISTINCT FROM 1 OR r->'orders'->0->>'contract_id' IS DISTINCT FROM 'fixture-contract' THEN RAISE EXCEPTION 'pending open order missing'; END IF;
  IF public.smartpip_order_ledger(b,'owned-demo','pending',NULL,lease_args)->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'foreign pending read'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','pending',NULL,'{"expected_revision":-1}')->>'error_code' IS DISTINCT FROM 'account_not_verified' THEN RAISE EXCEPTION 'stale pending read'; END IF;
  settle := jsonb_build_object('contract_id','fixture-contract','transaction_id','fixture-settlement','actual_payout',1.8,'settled_at',clock_timestamp());
  IF public.smartpip_order_ledger(a,'owned-demo','settle',k1,settle || '{"contract_id":"foreign"}')->>'error_code' IS DISTINCT FROM 'invalid_broker_evidence' THEN RAISE EXCEPTION 'wrong contract settled'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','settle',k1,settle)->>'state' IS DISTINCT FROM 'settled' THEN RAISE EXCEPTION 'settlement not saved'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','settle',k1,settle)->>'duplicate' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'settlement idempotency'; END IF;
  r := public.smartpip_order_ledger(a,'owned-demo','list');
  IF (r->>'recorded_realized_pnl')::numeric IS DISTINCT FROM 0.8 OR (r->>'settled_orders')::int IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'incorrect settlement totals %',r; END IF;
  IF (r->>'broker_history_certified')::boolean IS DISTINCT FROM false THEN RAISE EXCEPTION 'false broker certification'; END IF;
  PERFORM public.smartpip_account_context(a,'emergency_stop',NULL,NULL,'owned-demo');
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k3,lease_args)->>'error_code' IS DISTINCT FROM 'account_execution_blocked' THEN RAISE EXCEPTION 'emergency stop bypass'; END IF;
  PERFORM public.smartpip_account_context(a,'reset_stop',NULL,NULL,'owned-demo');
  rev := (SELECT account_context_revision FROM public.user_trading_settings WHERE user_id=a);
  lease := gen_random_uuid();
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,instance,lease)->>'acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease acquisition failed'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,instance,lease,1000,'waiting')->>'owned' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'lease heartbeat failed'; END IF;
  lease_args := jsonb_build_object('expected_revision',rev,'instance_id',instance,'lease_id',lease);
  q2 := q || jsonb_build_object('quote_id','fixture-quote-4','quote_expires_at',clock_timestamp()+interval '1 second');
  PERFORM public.smartpip_order_ledger(a,'owned-demo','request',k4,q2 || lease_args);
  PERFORM pg_sleep(1.1);
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k4,lease_args)->>'error_code' IS DISTINCT FROM 'stale_order' THEN RAISE EXCEPTION 'expired quote submitted'; END IF;
  -- Expiry can rotate a lease without changing the account revision. A quote
  -- reserved under its former owner must not be submitted by the successor.
  q2 := q || jsonb_build_object('quote_id','fixture-quote-5','quote_expires_at',clock_timestamp()+interval '20 seconds');
  IF public.smartpip_order_ledger(a,'owned-demo','request',k5,q2 || lease_args)->>'state' IS DISTINCT FROM 'requested' THEN RAISE EXCEPTION 'lease rotation fixture reservation failed'; END IF;
  stale_lease := lease;
  UPDATE public.broker_connections SET session_lease_expires_at=clock_timestamp()-interval '1 second' WHERE user_id=a AND account_id='owned-demo';
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k5,lease_args)->>'error_code' IS DISTINCT FROM 'session_fenced' THEN RAISE EXCEPTION 'expired lease could claim order'; END IF;
  lease := gen_random_uuid();
  IF public.smartpip_broker_session(a,'owned-demo','acquire',rev,other,lease)->>'acquired' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'replacement lease not acquired'; END IF;
  IF public.smartpip_broker_session(a,'owned-demo','heartbeat',rev,other,lease,1000,'waiting')->>'owned' IS DISTINCT FROM 'true' THEN RAISE EXCEPTION 'replacement heartbeat failed'; END IF;
  IF public.smartpip_order_ledger(a,'owned-demo','pending',NULL,lease_args)->>'error_code' IS DISTINCT FROM 'session_fenced' THEN RAISE EXCEPTION 'old lease read pending queue'; END IF;
  lease_args := jsonb_build_object('expected_revision',rev,'instance_id',other,'lease_id',lease);
  IF public.smartpip_order_ledger(a,'owned-demo','submit',k5,lease_args)->>'error_code' IS DISTINCT FROM 'stale_order' THEN RAISE EXCEPTION 'old lease quote submitted by successor'; END IF;
END $$;
INSERT INTO public.trade_journal(user_id,symbol,contract_type,entry_price,amount,confidence,regime,pnl) VALUES
 ('10000000-0000-0000-0000-000000000001','R_100','CALL',100,1,70,'fixture',1),
 ('10000000-0000-0000-0000-000000000002','R_100','CALL',100,1,70,'fixture',9);
RESET ROLE;
SET ROLE authenticated;
SELECT set_config('request.jwt.claim.sub','10000000-0000-0000-0000-000000000001',false);
DO $$
BEGIN
  BEGIN
    PERFORM public.smartpip_broker_session('10000000-0000-0000-0000-000000000001','owned-demo','status',0);
    RAISE EXCEPTION 'direct customer session RPC';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    PERFORM public.smartpip_order_ledger('10000000-0000-0000-0000-000000000001','owned-demo','list');
    RAISE EXCEPTION 'direct customer ledger RPC';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    PERFORM * FROM public.trades;
    RAISE EXCEPTION 'direct customer ledger table access';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  IF (SELECT count(*) FROM public.trade_journal_analytics) IS DISTINCT FROM 1 THEN RAISE EXCEPTION 'journal view RLS bypass'; END IF;
  IF (SELECT total_pnl FROM public.trade_journal_analytics) IS DISTINCT FROM 1::numeric THEN RAISE EXCEPTION 'foreign journal metrics'; END IF;
END $$;
RESET ROLE;
SELECT 'PASS RC4 durable order claims, isolation, risk, reconciliation and settlement evidence' AS certification;
