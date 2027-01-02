-- Extend the existing trades ledger. Historical global trades are not customer
-- orders; client-authored research journal entries are not broker evidence.
-- No broker calls, credentials or execution enablement are introduced here.
BEGIN;
ALTER TABLE public.broker_connections ADD CONSTRAINT broker_connection_identity UNIQUE (id,user_id);
ALTER TABLE public.trades
  ADD COLUMN owner_id uuid REFERENCES auth.users(id) ON DELETE RESTRICT,
  ADD COLUMN broker_connection_id uuid,
  ADD COLUMN account_environment text CHECK (account_environment IN ('demo','real')),
  ADD COLUMN account_currency text,
  ADD COLUMN order_key uuid,
  ADD COLUMN account_revision bigint,
  ADD COLUMN order_state text CHECK (order_state IN ('requested','submitted','open','settled','rejected','expired','reconciliation_required')),
  ADD COLUMN quote_id text,
  ADD COLUMN quote_expires_at timestamptz,
  ADD COLUMN quoted_stake numeric,
  ADD COLUMN potential_payout numeric,
  ADD COLUMN requested_at timestamptz,
  ADD COLUMN submitted_at timestamptz,
  ADD COLUMN accepted_stake numeric,
  ADD COLUMN purchase_transaction_id text,
  ADD COLUMN settlement_transaction_id text,
  ADD COLUMN actual_payout numeric,
  ADD COLUMN resolution_reference text,
  ADD COLUMN updated_at timestamptz,
  ADD CONSTRAINT trades_broker_owner_fk FOREIGN KEY (broker_connection_id,owner_id)
    REFERENCES public.broker_connections(id,user_id) ON DELETE RESTRICT;

-- A request is not an executed trade, and absent broker entry data is NULL.
ALTER TABLE public.trades ALTER COLUMN confidence DROP NOT NULL,
  ALTER COLUMN entry_price DROP NOT NULL, ALTER COLUMN entry_time DROP NOT NULL;
ALTER TABLE public.trades ADD CONSTRAINT trades_order_context CHECK (
  (owner_id IS NULL AND broker_connection_id IS NULL AND order_key IS NULL AND order_state IS NULL
    AND confidence IS NOT NULL AND entry_price IS NOT NULL AND entry_time IS NOT NULL)
  OR (owner_id IS NOT NULL AND broker_connection_id IS NOT NULL AND order_key IS NOT NULL
    AND order_state IS NOT NULL AND account_environment IS NOT NULL AND account_currency IS NOT NULL
    AND account_revision IS NOT NULL AND quote_id IS NOT NULL AND quote_expires_at IS NOT NULL
    AND quoted_stake IS NOT NULL AND potential_payout IS NOT NULL AND requested_at IS NOT NULL AND updated_at IS NOT NULL)
);
CREATE UNIQUE INDEX trades_customer_order_key ON public.trades(owner_id,broker_connection_id,order_key) WHERE owner_id IS NOT NULL;
CREATE UNIQUE INDEX trades_customer_quote_key ON public.trades(broker_connection_id,quote_id) WHERE owner_id IS NOT NULL;
CREATE UNIQUE INDEX trades_customer_contract_key ON public.trades(broker_connection_id,contract_id) WHERE owner_id IS NOT NULL AND contract_id IS NOT NULL;
CREATE UNIQUE INDEX trades_customer_purchase_key ON public.trades(broker_connection_id,purchase_transaction_id) WHERE owner_id IS NOT NULL AND purchase_transaction_id IS NOT NULL;
CREATE UNIQUE INDEX trades_customer_settlement_key ON public.trades(broker_connection_id,settlement_transaction_id) WHERE owner_id IS NOT NULL AND settlement_transaction_id IS NOT NULL;
CREATE INDEX trades_customer_status ON public.trades(broker_connection_id,order_state,requested_at DESC) WHERE owner_id IS NOT NULL;
REVOKE ALL ON public.trades FROM PUBLIC,anon,authenticated;
GRANT SELECT, INSERT, UPDATE ON public.trades TO service_role;

-- Research journal remains user-editable (paper/research), never broker proof.
-- Prior view used definer privileges and could bypass base-table RLS.
ALTER VIEW public.trade_journal_analytics SET (security_invoker=true);
REVOKE ALL ON public.trade_journal_analytics FROM PUBLIC,anon;
GRANT SELECT ON public.trade_journal_analytics TO authenticated,service_role;
COMMENT ON TABLE public.trade_journal IS 'User-authored research and historical journal, not authoritative broker execution or settlement.';
COMMENT ON VIEW public.trade_journal_analytics IS 'User-scoped research journal metrics, not verified broker performance.';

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
     p_action IS NULL OR p_action NOT IN ('list','request','submit','ambiguous','acknowledge','settle','reject','expire') OR
     p_details IS NULL OR jsonb_typeof(p_details) <> 'object' THEN RETURN jsonb_build_object('error_code','invalid_request'); END IF;
  -- Match the account-context lock order. Account switches/risk/stop and all
  -- order transitions serialize across processes; no lock spans a broker call.
  SELECT * INTO settings FROM public.user_trading_settings WHERE user_id=p_user_id FOR UPDATE;
  SELECT * INTO account FROM public.broker_connections WHERE user_id=p_user_id AND broker='deriv'
    AND account_id=p_account_id AND verified_at IS NOT NULL FOR UPDATE;
  IF NOT FOUND THEN RETURN jsonb_build_object('error_code','account_not_verified'); END IF;
  t := clock_timestamp();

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
       order_key,account_revision,order_state,quote_id,quote_expires_at,quoted_stake,potential_payout,requested_at,updated_at)
      VALUES(d.market,d.contract_type,d.direction,d.requested_stake,p_user_id,account.id,account.environment,account.currency,
       p_order_key,settings.account_context_revision,'requested',d.quote_id,d.quote_expires_at,d.quoted_stake,d.potential_payout,t,t);
    RETURN jsonb_build_object('order_key',p_order_key,'state','requested','duplicate',false);
  END IF;
  IF trade.id IS NULL THEN RETURN jsonb_build_object('error_code','order_not_found'); END IF;

  IF p_action='submit' THEN
    IF trade.order_state<>'requested' THEN RETURN jsonb_build_object('error_code','submission_already_claimed'); END IF;
    IF trade.account_revision IS DISTINCT FROM settings.account_context_revision OR trade.quote_expires_at<=t THEN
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
