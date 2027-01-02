-- Extend the authoritative broker connection with a durable, fenced session lease.
-- No passwords, access tokens, OTP URLs, or renewable credentials are persisted.
BEGIN;
ALTER TABLE public.broker_connections
  ADD COLUMN IF NOT EXISTS session_lease_id uuid,
  ADD COLUMN IF NOT EXISTS session_instance_id uuid,
  ADD COLUMN IF NOT EXISTS session_revision bigint,
  ADD COLUMN IF NOT EXISTS session_lease_expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS session_checked_at timestamptz,
  ADD COLUMN IF NOT EXISTS session_balance numeric,
  ADD COLUMN IF NOT EXISTS session_reconciliation text;
ALTER TABLE public.trades ADD COLUMN IF NOT EXISTS account_session_lease_id uuid;

CREATE OR REPLACE FUNCTION public.smartpip_broker_session(
  p_user_id uuid, p_account_id text, p_action text, p_revision bigint,
  p_instance_id uuid DEFAULT NULL, p_lease_id uuid DEFAULT NULL,
  p_balance numeric DEFAULT NULL, p_reconciliation text DEFAULT NULL
) RETURNS jsonb
LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,public AS $$
DECLARE
  settings public.user_trading_settings%ROWTYPE;
  account public.broker_connections%ROWTYPE;
  t timestamptz;
  current_scope boolean;
  live_lease boolean;
  owned_lease boolean;
  connected boolean;
BEGIN
  IF p_user_id IS NULL OR p_account_id IS NULL OR p_revision IS NULL OR p_revision<0
      OR p_action IS NULL OR p_action NOT IN ('acquire','check','heartbeat','status','release','revoke') THEN
    RETURN jsonb_build_object('error_code','invalid_request');
  END IF;
  -- Same ordering as account context and order ledger. DB time, not worker clocks,
  -- decides exclusivity and expiry; ownership is never granted by a browser.
  SELECT * INTO settings FROM public.user_trading_settings WHERE user_id=p_user_id FOR UPDATE;
  SELECT * INTO account FROM public.broker_connections WHERE user_id=p_user_id AND broker='deriv'
    AND account_id=p_account_id AND verified_at IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('error_code','account_not_verified'); END IF;
  t := clock_timestamp();
  current_scope := COALESCE(account.is_selected AND account.verification_status='active'
    AND account.verification_expires_at>t AND settings.account_context_revision=p_revision,false);
  live_lease := COALESCE(current_scope AND account.session_revision=p_revision
    AND account.session_lease_id IS NOT NULL AND account.session_instance_id IS NOT NULL
    AND account.session_lease_expires_at>t,false);
  owned_lease := COALESCE(account.session_lease_id=p_lease_id AND account.session_instance_id=p_instance_id
    AND account.session_revision=p_revision,false);
  IF p_action='release' THEN
    -- A terminated or delayed worker may release only its own generation.
    IF NOT owned_lease THEN RETURN jsonb_build_object('released',false); END IF;
  ELSIF NOT current_scope THEN
    RETURN jsonb_build_object('error_code','stale_session_revision');
  ELSIF p_action='acquire' THEN
    IF p_lease_id IS NULL OR p_instance_id IS NULL THEN RETURN jsonb_build_object('error_code','invalid_request'); END IF;
    IF live_lease THEN RETURN jsonb_build_object('error_code','session_owned'); END IF;
    UPDATE public.broker_connections SET session_lease_id=p_lease_id,session_instance_id=p_instance_id,
      session_revision=p_revision,session_lease_expires_at=LEAST(verification_expires_at,t+interval '40 seconds'),
      session_checked_at=NULL,session_balance=NULL,session_reconciliation=NULL WHERE id=account.id;
    RETURN jsonb_build_object('acquired',true);
  ELSIF p_action='check' THEN
    IF NOT (live_lease AND owned_lease) THEN RETURN jsonb_build_object('error_code','session_fenced'); END IF;
    RETURN jsonb_build_object('owned',true);
  ELSIF p_action='heartbeat' THEN
    IF NOT (live_lease AND owned_lease) THEN RETURN jsonb_build_object('error_code','session_fenced'); END IF;
    IF p_balance IS NULL OR p_balance::text IN ('NaN','Infinity','-Infinity') OR p_balance<0 OR p_balance>1000000000000000
      OR p_reconciliation IS NULL OR p_reconciliation NOT IN ('waiting','checked','attention_required') THEN
      RETURN jsonb_build_object('error_code','invalid_broker_evidence');
    END IF;
    UPDATE public.broker_connections SET session_lease_expires_at=LEAST(verification_expires_at,t+interval '45 seconds'),
      session_checked_at=t,session_balance=p_balance,session_reconciliation=p_reconciliation WHERE id=account.id;
    RETURN jsonb_build_object('owned',true);
  ELSIF p_action='status' THEN
    connected := COALESCE(live_lease AND account.session_checked_at>t-interval '45 seconds'
      AND account.session_balance IS NOT NULL,false);
    RETURN jsonb_build_object('connected',connected,
      'state',CASE WHEN connected THEN 'connected' WHEN live_lease AND account.session_checked_at IS NULL THEN 'connecting'
        WHEN account.session_revision=p_revision AND account.session_lease_id IS NOT NULL THEN 'reauthorization_required' ELSE 'disconnected' END,
      'balance',CASE WHEN connected THEN account.session_balance ELSE NULL END,
      'checked_at',CASE WHEN connected THEN account.session_checked_at ELSE NULL END,
      'expires_at',CASE WHEN live_lease THEN account.session_lease_expires_at ELSE NULL END,
      'reconciliation',CASE WHEN connected THEN account.session_reconciliation ELSE 'unavailable' END);
  END IF;
  -- Explicit customer revocation also increments the account revision to fence
  -- delayed operations and invalidate quotes. No upstream revoke API is assumed.
  IF p_action='revoke' THEN
    UPDATE public.user_trading_settings SET account_context_revision=account_context_revision+1 WHERE user_id=p_user_id;
  END IF;
  UPDATE public.broker_connections SET session_lease_id=NULL,session_instance_id=NULL,session_revision=NULL,
    session_lease_expires_at=NULL,session_checked_at=NULL,session_balance=NULL,session_reconciliation=NULL WHERE id=account.id;
  RETURN jsonb_build_object('released',true);
END;
$$;
REVOKE ALL ON FUNCTION public.smartpip_broker_session(uuid,text,text,bigint,uuid,uuid,numeric,text) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.smartpip_broker_session(uuid,text,text,bigint,uuid,uuid,numeric,text) TO service_role;
-- Existing account-owned rows are never exposed through the Data API to customers.
REVOKE ALL ON public.broker_connections FROM PUBLIC,anon,authenticated;

CREATE OR REPLACE FUNCTION public.smartpip_order_ledger(
  p_user_id uuid, p_account_id text, p_action text,
  p_order_key uuid DEFAULT NULL, p_details jsonb DEFAULT '{}'::jsonb
) RETURNS jsonb
LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog,public AS $$
DECLARE
  account public.broker_connections%ROWTYPE;
  settings public.user_trading_settings%ROWTYPE;
  trade public.trades%ROWTYPE;
  t timestamptz;
  d record;
  rows_json jsonb;
  totals jsonb;
  exposure numeric;
  recent_count integer;
  recent_time timestamptz;
  losses numeric;
  open_count integer;
BEGIN
  IF p_user_id IS NULL OR p_account_id IS NULL OR length(p_account_id) NOT BETWEEN 1 AND 100 OR
     p_action IS NULL OR p_action NOT IN ('list','pending','request','submit','ambiguous','acknowledge','settle','reject','expire') OR
     p_details IS NULL OR jsonb_typeof(p_details) <> 'object' THEN RETURN jsonb_build_object('error_code','invalid_request'); END IF;
  -- Match the account-context lock order. Account switches/risk/stop and all
  -- order transitions serialize across processes; no lock spans a broker call.
  SELECT * INTO settings FROM public.user_trading_settings WHERE user_id=p_user_id FOR UPDATE;
  SELECT * INTO account FROM public.broker_connections WHERE user_id=p_user_id AND broker='deriv'
    AND account_id=p_account_id AND verified_at IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('error_code','account_not_verified'); END IF;
  t := clock_timestamp();

  IF p_action='pending' THEN
    IF NOT account.is_selected OR account.verification_expires_at IS NULL OR account.verification_expires_at<=t
       OR account.verification_status IS DISTINCT FROM 'active'
       OR (p_details->>'expected_revision')::bigint IS DISTINCT FROM settings.account_context_revision THEN
      RETURN jsonb_build_object('error_code','account_not_verified');
    END IF;
    IF account.session_revision IS DISTINCT FROM settings.account_context_revision
       OR account.session_lease_id IS NULL OR account.session_lease_id IS DISTINCT FROM (p_details->>'lease_id')::uuid
       OR account.session_instance_id IS NULL OR account.session_instance_id IS DISTINCT FROM (p_details->>'instance_id')::uuid
       OR account.session_lease_expires_at IS NULL OR account.session_lease_expires_at<=t
       OR account.session_checked_at IS NULL OR account.session_checked_at<=t-interval '45 seconds' THEN
      RETURN jsonb_build_object('error_code','session_fenced');
    END IF;
    SELECT COALESCE(jsonb_agg(to_jsonb(o) ORDER BY CASE WHEN o.order_state='open' THEN 0 ELSE 1 END,o.requested_at),'[]'::jsonb) INTO rows_json FROM (
      SELECT order_key, market, type AS contract_type, direction, order_state, contract_id,
        accepted_stake, purchase_transaction_id, requested_at, submitted_at, entry_time AS opened_at
      FROM public.trades WHERE owner_id=p_user_id AND broker_connection_id=account.id AND
        (order_state='open' OR (order_state='submitted' AND submitted_at<=t-interval '30 seconds')
         OR (order_state='requested' AND quote_expires_at<=t))
      ORDER BY CASE WHEN order_state='open' THEN 0 ELSE 1 END, requested_at, id LIMIT 100
    ) o;
    SELECT jsonb_build_object('unresolved_submissions',count(*) FILTER (WHERE order_state IN ('submitted','reconciliation_required')), 'open_orders',count(*) FILTER (WHERE order_state='open')) INTO totals FROM public.trades WHERE owner_id=p_user_id AND broker_connection_id=account.id;
    RETURN totals || jsonb_build_object('orders',rows_json,'account_id',account.account_id,
      'environment',account.environment,'currency',account.currency,'revision',settings.account_context_revision);
  END IF;

  IF p_action='list' THEN
    -- Current selection must be verified; return only this principal/account.
    IF NOT account.is_selected OR account.verification_expires_at IS NULL OR account.verification_expires_at<=t OR
       account.verification_status IS DISTINCT FROM 'active' THEN RETURN jsonb_build_object('error_code','account_not_verified'); END IF;
    SELECT jsonb_build_object('total_orders',count(*),'settled_orders',count(*) FILTER (WHERE order_state='settled'),
      'recorded_realized_pnl',sum(profit) FILTER (WHERE order_state='settled'),
      'known_open_exposure',sum(accepted_stake) FILTER (WHERE order_state='open'),
      'unresolved_submissions',count(*) FILTER (WHERE order_state IN ('submitted','reconciliation_required')))
      INTO totals FROM public.trades WHERE owner_id=p_user_id AND broker_connection_id=account.id;
    SELECT COALESCE(jsonb_agg(to_jsonb(o) ORDER BY o.requested_at DESC),'[]'::jsonb) INTO rows_json FROM (
        SELECT order_key, market, type AS contract_type, direction, order_state, amount AS requested_stake, quoted_stake,
          accepted_stake, potential_payout, actual_payout, profit, contract_id, requested_at, submitted_at,
          entry_time AS opened_at, exit_time AS settled_at
        FROM public.trades WHERE owner_id=p_user_id AND broker_connection_id=account.id
        ORDER BY requested_at DESC, id DESC LIMIT 100
    ) o;
    RETURN totals || jsonb_build_object('orders',rows_json,'account_id',account.account_id,
      'environment',account.environment,'currency',account.currency,'revision',settings.account_context_revision,
      'scope','recorded_orders_only','broker_history_certified',false);
  END IF;

  IF p_order_key IS NULL THEN RETURN jsonb_build_object('error_code','invalid_request'); END IF;
  -- No real-account order reservation/submission in this milestone. Settling
  -- already-owned records after disconnect is distinct from placing new orders.
  IF p_action IN ('request','submit') AND (account.environment<>'demo' OR NOT account.is_selected
      OR account.verification_expires_at IS NULL OR account.verification_expires_at<=t
      OR account.verification_status IS DISTINCT FROM 'active' OR account.emergency_stopped_at IS NOT NULL
      OR account.risk_max_stake IS NULL OR account.risk_daily_loss_limit IS NULL
      OR account.risk_max_open_contracts IS NULL OR account.risk_max_trades_per_hour IS NULL
      OR account.risk_cooldown_seconds IS NULL) THEN
    RETURN jsonb_build_object('error_code','account_execution_blocked');
  END IF;
  -- Requests and submission claims require the verified session revision.
  IF p_action IN ('request','submit')
     AND (p_details->>'expected_revision')::bigint IS DISTINCT FROM settings.account_context_revision THEN
    RETURN jsonb_build_object('error_code','stale_session_revision');
  END IF;
  IF p_action IN ('request','submit') THEN
    IF account.session_revision IS DISTINCT FROM settings.account_context_revision
       OR account.session_lease_id IS NULL OR account.session_lease_id IS DISTINCT FROM (p_details->>'lease_id')::uuid
       OR account.session_instance_id IS NULL OR account.session_instance_id IS DISTINCT FROM (p_details->>'instance_id')::uuid
       OR account.session_lease_expires_at IS NULL OR account.session_lease_expires_at<=t
       OR account.session_checked_at IS NULL OR account.session_checked_at<=t-interval '45 seconds' THEN
      RETURN jsonb_build_object('error_code','session_fenced');
    END IF;
  END IF;
  SELECT * INTO trade FROM public.trades WHERE owner_id=p_user_id AND broker_connection_id=account.id AND order_key=p_order_key FOR UPDATE;
  IF p_action='request' THEN
    SELECT * INTO d FROM jsonb_to_record(p_details) AS x(market text,contract_type text,direction text,
      currency text,requested_stake numeric,quoted_stake numeric,potential_payout numeric,quote_id text,quote_expires_at timestamptz);
    IF d.market IS NULL OR d.market !~ '^[A-Za-z0-9_./-]{1,64}$' OR d.contract_type IS NULL OR d.contract_type !~ '^[A-Z0-9_]{2,32}$'
      OR d.direction IS NULL OR length(d.direction) NOT BETWEEN 1 AND 32
      OR d.currency IS DISTINCT FROM account.currency OR d.requested_stake IS NULL
      OR d.requested_stake::text IN ('NaN','Infinity','-Infinity') OR d.requested_stake<=0 OR d.requested_stake>account.risk_max_stake
      OR d.quoted_stake IS NULL OR d.quoted_stake::text IN ('NaN','Infinity','-Infinity') OR d.quoted_stake<=0 OR d.quoted_stake>d.requested_stake
      OR d.potential_payout IS NULL OR d.potential_payout::text IN ('NaN','Infinity','-Infinity') OR d.potential_payout<=0 OR d.potential_payout>1000000000000000
      OR d.quote_id IS NULL OR length(d.quote_id) NOT BETWEEN 1 AND 200 OR d.quote_expires_at IS NULL
      OR d.quote_expires_at<=t OR d.quote_expires_at>t+interval '30 seconds' THEN
      RETURN jsonb_build_object('error_code','invalid_quote');
    END IF;
    IF trade.id IS NOT NULL THEN
      IF trade.market IS DISTINCT FROM d.market OR trade.type IS DISTINCT FROM d.contract_type OR trade.direction IS DISTINCT FROM d.direction
         OR trade.amount IS DISTINCT FROM d.requested_stake OR trade.quoted_stake IS DISTINCT FROM d.quoted_stake
         OR trade.potential_payout IS DISTINCT FROM d.potential_payout OR trade.quote_id IS DISTINCT FROM d.quote_id
         OR trade.quote_expires_at IS DISTINCT FROM d.quote_expires_at THEN RETURN jsonb_build_object('error_code','idempotency_conflict'); END IF;
      RETURN jsonb_build_object('order_key',p_order_key,'state',trade.order_state,'duplicate',true);
    END IF;
    IF EXISTS (SELECT 1 FROM public.trades WHERE broker_connection_id=account.id AND quote_id=d.quote_id) THEN
      RETURN jsonb_build_object('error_code','duplicate_quote');
    END IF;
    INSERT INTO public.trades(market,type,direction,amount,owner_id,broker_connection_id,account_environment,account_currency,
       order_key,account_revision,account_session_lease_id,order_state,quote_id,quote_expires_at,quoted_stake,potential_payout,requested_at,updated_at)
      VALUES(d.market,d.contract_type,d.direction,d.requested_stake,p_user_id,account.id,account.environment,account.currency,
       p_order_key,settings.account_context_revision,account.session_lease_id,'requested',d.quote_id,d.quote_expires_at,d.quoted_stake,d.potential_payout,t,t);
    RETURN jsonb_build_object('order_key',p_order_key,'state','requested','duplicate',false);
  END IF;
  IF trade.id IS NULL THEN RETURN jsonb_build_object('error_code','order_not_found'); END IF;

  IF p_action='submit' THEN
    IF trade.order_state<>'requested' THEN RETURN jsonb_build_object('error_code','submission_already_claimed'); END IF;
    IF trade.account_revision IS DISTINCT FROM settings.account_context_revision OR trade.account_session_lease_id IS DISTINCT FROM account.session_lease_id OR trade.quote_expires_at<=t THEN
      UPDATE public.trades SET order_state='expired',updated_at=t WHERE id=trade.id;
      RETURN jsonb_build_object('error_code','stale_order');
    END IF;
    IF EXISTS (SELECT 1 FROM public.trades WHERE broker_connection_id=account.id AND order_state IN ('submitted','reconciliation_required')) THEN
      RETURN jsonb_build_object('error_code','reconciliation_required');
    END IF;
    SELECT count(*) FILTER (WHERE order_state='open'),
      COALESCE(sum(accepted_stake) FILTER (WHERE order_state='open'),0),
      count(*) FILTER (WHERE submitted_at>t-interval '1 hour'),max(submitted_at),
      COALESCE(sum(-profit) FILTER (WHERE order_state='settled' AND profit<0 AND exit_time>=date_trunc('day',t AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),0)
      INTO open_count,exposure,recent_count,recent_time,losses FROM public.trades WHERE broker_connection_id=account.id;
    IF trade.amount>account.risk_max_stake OR open_count>=account.risk_max_open_contracts OR
      exposure+losses+trade.quoted_stake>account.risk_daily_loss_limit OR recent_count>=account.risk_max_trades_per_hour OR
      (recent_time IS NOT NULL AND recent_time+make_interval(secs=>account.risk_cooldown_seconds)>t) THEN
      RETURN jsonb_build_object('error_code','risk_limit');
    END IF;
    UPDATE public.trades SET order_state='submitted',submitted_at=t,updated_at=t WHERE id=trade.id;
    -- This is only an atomic storage claim. The canonical adapter must still
    -- independently validate the session, instrument, balance and risk before
    -- sending anything. Repeated claims can never authorize a second buy.
    RETURN jsonb_build_object('order_key',p_order_key,'state','submitted','claim_acquired',true);
  ELSIF p_action='ambiguous' THEN
    IF trade.order_state NOT IN ('submitted','reconciliation_required') THEN RETURN jsonb_build_object('error_code','invalid_transition'); END IF;
    UPDATE public.trades SET order_state='reconciliation_required',updated_at=t WHERE id=trade.id;
  ELSIF p_action='acknowledge' THEN
    SELECT * INTO d FROM jsonb_to_record(p_details) AS x(contract_id text,transaction_id text,accepted_stake numeric,entry_price numeric,opened_at timestamptz);
    IF d.contract_id IS NULL OR length(d.contract_id) NOT BETWEEN 1 AND 200 OR d.transaction_id IS NULL OR length(d.transaction_id) NOT BETWEEN 1 AND 200
      OR d.accepted_stake IS NULL OR d.accepted_stake::text IN ('NaN','Infinity','-Infinity') OR d.accepted_stake<=0 OR d.accepted_stake>trade.quoted_stake
      OR (d.entry_price IS NOT NULL AND (d.entry_price::text IN ('NaN','Infinity','-Infinity') OR d.entry_price<=0))
      OR d.opened_at IS NULL OR trade.submitted_at IS NULL OR d.opened_at<trade.submitted_at-interval '5 seconds' OR d.opened_at>t+interval '5 seconds' THEN
      RETURN jsonb_build_object('error_code','invalid_broker_evidence');
    END IF;
    IF trade.order_state IN ('open','settled') AND trade.contract_id=d.contract_id AND trade.purchase_transaction_id=d.transaction_id
      AND trade.accepted_stake=d.accepted_stake AND trade.entry_time=d.opened_at AND trade.entry_price IS NOT DISTINCT FROM d.entry_price THEN
      RETURN jsonb_build_object('order_key',p_order_key,'state',trade.order_state,'duplicate',true);
    END IF;
    IF trade.order_state NOT IN ('submitted','reconciliation_required') THEN RETURN jsonb_build_object('error_code','invalid_transition'); END IF;
    UPDATE public.trades SET order_state='open',contract_id=d.contract_id,purchase_transaction_id=d.transaction_id,
      accepted_stake=d.accepted_stake,entry_price=d.entry_price,entry_time=d.opened_at,updated_at=t WHERE id=trade.id;
  ELSIF p_action='settle' THEN
    SELECT * INTO d FROM jsonb_to_record(p_details) AS x(contract_id text,transaction_id text,actual_payout numeric,settled_at timestamptz);
    IF d.contract_id IS NULL OR trade.contract_id IS DISTINCT FROM d.contract_id OR d.transaction_id IS NULL OR length(d.transaction_id) NOT BETWEEN 1 AND 200
      OR d.actual_payout IS NULL OR d.actual_payout::text IN ('NaN','Infinity','-Infinity') OR d.actual_payout<0 OR d.actual_payout>1000000000000000
      OR d.settled_at IS NULL OR trade.entry_time IS NULL OR d.settled_at<trade.entry_time OR d.settled_at>t+interval '5 seconds' THEN
      RETURN jsonb_build_object('error_code','invalid_broker_evidence');
    END IF;
    IF trade.order_state='settled' AND trade.settlement_transaction_id=d.transaction_id AND trade.actual_payout=d.actual_payout AND trade.exit_time=d.settled_at THEN
      RETURN jsonb_build_object('order_key',p_order_key,'state','settled','duplicate',true);
    END IF;
    IF trade.order_state<>'open' OR trade.accepted_stake IS NULL THEN RETURN jsonb_build_object('error_code','invalid_transition'); END IF;
    UPDATE public.trades SET order_state='settled',settlement_transaction_id=d.transaction_id,actual_payout=d.actual_payout,
      profit=d.actual_payout-accepted_stake,exit_time=d.settled_at,updated_at=t WHERE id=trade.id;
  ELSIF p_action='reject' THEN
    IF trade.order_state NOT IN ('submitted','reconciliation_required') OR length(COALESCE(p_details->>'broker_reference','')) NOT BETWEEN 1 AND 200 THEN
      RETURN jsonb_build_object('error_code','invalid_transition'); END IF;
    UPDATE public.trades SET order_state='rejected',resolution_reference=p_details->>'broker_reference',updated_at=t WHERE id=trade.id;
  ELSIF p_action='expire' THEN
    IF trade.order_state<>'requested' OR trade.quote_expires_at>t THEN RETURN jsonb_build_object('error_code','invalid_transition'); END IF;
    UPDATE public.trades SET order_state='expired',updated_at=t WHERE id=trade.id;
  END IF;
  SELECT * INTO trade FROM public.trades WHERE id=trade.id;
  RETURN jsonb_build_object('order_key',p_order_key,'state',trade.order_state);
EXCEPTION
  WHEN unique_violation THEN RETURN jsonb_build_object('error_code','duplicate_broker_evidence');
  WHEN invalid_text_representation OR numeric_value_out_of_range OR datetime_field_overflow OR invalid_datetime_format THEN
    RETURN jsonb_build_object('error_code','invalid_request');
END;
$$;
REVOKE ALL ON FUNCTION public.smartpip_order_ledger(uuid,text,text,uuid,jsonb) FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.smartpip_order_ledger(uuid,text,text,uuid,jsonb) TO service_role;
COMMIT;
