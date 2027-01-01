-- RC4: extend the existing broker connection / settings records.
-- No credentials, order records, or broker execution permissions are stored.
-- Apply only in a reviewed migration environment; existing metadata remains unverified.
BEGIN;

ALTER TABLE public.broker_connections
  ADD COLUMN IF NOT EXISTS verified_at timestamptz,
  ADD COLUMN IF NOT EXISTS verification_expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS verification_balance numeric,
  ADD COLUMN IF NOT EXISTS verification_status text CHECK (verification_status IN ('active','inactive')),
  ADD COLUMN IF NOT EXISTS is_selected boolean NOT NULL DEFAULT false,
  ADD COLUMN IF NOT EXISTS risk_max_stake numeric CHECK (risk_max_stake > 0 AND risk_max_stake <= 1000000),
  ADD COLUMN IF NOT EXISTS risk_daily_loss_limit numeric CHECK (risk_daily_loss_limit >= 0 AND risk_daily_loss_limit <= 1000000),
  ADD COLUMN IF NOT EXISTS risk_max_open_contracts integer CHECK (risk_max_open_contracts BETWEEN 1 AND 20),
  ADD COLUMN IF NOT EXISTS risk_max_trades_per_hour integer CHECK (risk_max_trades_per_hour BETWEEN 1 AND 100),
  ADD COLUMN IF NOT EXISTS risk_cooldown_seconds integer CHECK (risk_cooldown_seconds BETWEEN 0 AND 86400),
  ADD COLUMN IF NOT EXISTS emergency_stopped_at timestamptz;

-- A verified broker account has one durable SmartPip owner. Legacy self-written
-- metadata has verified_at NULL and cannot establish ownership. Transfers require
-- a separately approved administrative procedure; disconnect does not transfer ownership.
CREATE UNIQUE INDEX IF NOT EXISTS broker_connections_verified_owner
  ON public.broker_connections(broker, account_id) WHERE verified_at IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS broker_connections_one_selected
  ON public.broker_connections(user_id) WHERE is_selected;

ALTER TABLE public.user_trading_settings
  ADD COLUMN IF NOT EXISTS account_context_revision bigint NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS account_verification_generation uuid,
  ADD COLUMN IF NOT EXISTS account_verification_deadline timestamptz;

-- Existing customer risk preferences remain writable under own-row RLS.
-- The verification generation/revision are never writable by the browser.
REVOKE INSERT, UPDATE ON public.user_trading_settings FROM PUBLIC, anon, authenticated;
GRANT INSERT (user_id, auto_trading_enabled, min_confidence, max_stake, max_trades_per_hour,
  daily_loss_limit, max_open_contracts, preferred_markets, updated_at)
  ON public.user_trading_settings TO authenticated;
GRANT UPDATE (user_id, auto_trading_enabled, min_confidence, max_stake, max_trades_per_hour,
  daily_loss_limit, max_open_contracts, preferred_markets, updated_at)
  ON public.user_trading_settings TO authenticated;
-- Snapshots and ownership are exposed exclusively through the verified server API.
-- Retain existing rows and RLS; remove direct access to potentially stale metadata.
REVOKE ALL ON public.broker_connections FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, UPDATE ON public.broker_connections, public.user_trading_settings TO service_role;

CREATE OR REPLACE FUNCTION public.smartpip_account_context(
  p_user_id uuid,
  p_action text,
  p_generation uuid DEFAULT NULL,
  p_accounts jsonb DEFAULT NULL,
  p_account_id text DEFAULT NULL,
  p_risk jsonb DEFAULT NULL
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
  settings public.user_trading_settings%ROWTYPE;
  item record;
  now_at timestamptz;
  new_generation uuid;
  result jsonb;
  risk record;
  active public.broker_connections%ROWTYPE;
BEGIN
  IF p_user_id IS NULL OR p_action IS NULL OR p_action NOT IN ('get','begin','complete','select','disconnect','risk','emergency_stop','reset_stop') THEN
    RETURN jsonb_build_object('error_code','invalid_request');
  END IF;

  -- Serialize state transitions for a user across workers/processes. No lock is
  -- held during the external broker call. A new verification or disconnect
  -- invalidates the previous generation before any late response can commit.
  INSERT INTO public.user_trading_settings(user_id) VALUES (p_user_id) ON CONFLICT (user_id) DO NOTHING;
  SELECT * INTO STRICT settings FROM public.user_trading_settings WHERE user_id=p_user_id FOR UPDATE;
  now_at := clock_timestamp();

  IF p_action IN ('begin','disconnect') THEN
    UPDATE public.broker_connections SET is_selected=false, verification_expires_at=NULL,
      verification_balance=NULL, verification_status=NULL, status='disconnected', updated_at=now_at
      WHERE user_id=p_user_id AND broker='deriv' AND verified_at IS NOT NULL;
    new_generation := CASE WHEN p_action='begin' THEN gen_random_uuid() ELSE NULL END;
    UPDATE public.user_trading_settings SET
      account_context_revision=account_context_revision+1,
      account_verification_generation=new_generation,
      account_verification_deadline=CASE WHEN p_action='begin' THEN now_at+interval '30 seconds' ELSE NULL END
      WHERE user_id=p_user_id;
    IF p_action='begin' THEN RETURN jsonb_build_object('generation',new_generation); END IF;

  ELSIF p_action='complete' THEN
    IF p_generation IS NULL OR settings.account_verification_generation IS DISTINCT FROM p_generation
       OR settings.account_verification_deadline IS NULL OR settings.account_verification_deadline <= now_at THEN
      RETURN jsonb_build_object('error_code','stale_verification');
    END IF;
    IF p_accounts IS NULL OR jsonb_typeof(p_accounts) <> 'array' THEN
      RETURN jsonb_build_object('error_code','invalid_request');
    END IF;
    IF jsonb_array_length(p_accounts)>100 OR EXISTS (
      SELECT 1 FROM jsonb_to_recordset(p_accounts)
        AS a(account_id text, account_type text, currency text, balance numeric, status text)
      WHERE account_id IS NULL OR length(account_id) NOT BETWEEN 1 AND 100
        OR account_type IS NULL OR account_type NOT IN ('demo','real')
        OR currency IS NULL OR currency !~ '^[A-Z0-9]{2,12}$'
        OR balance IS NULL OR balance::text IN ('NaN','Infinity','-Infinity') OR abs(balance)>1000000000000000
        OR status IS NULL OR status NOT IN ('active','inactive')
    ) OR EXISTS (
      SELECT 1 FROM jsonb_to_recordset(p_accounts) AS a(account_id text)
      GROUP BY account_id HAVING count(*)>1
    ) THEN
      RETURN jsonb_build_object('error_code','invalid_request');
    END IF;
    -- Risk amounts and ownership cannot silently move into a different account
    -- environment or currency when the broker identifier was previously verified.
    IF EXISTS (SELECT 1 FROM jsonb_to_recordset(p_accounts)
      AS a(account_id text, account_type text, currency text)
      JOIN public.broker_connections b ON b.user_id=p_user_id AND b.broker='deriv'
        AND b.account_id=a.account_id AND b.verified_at IS NOT NULL
      WHERE b.environment IS DISTINCT FROM a.account_type OR b.currency IS DISTINCT FROM a.currency) THEN
      RETURN jsonb_build_object('error_code','account_identity_changed');
    END IF;
    BEGIN
      -- Deterministic lock order and unique verified ownership handle races
      -- between two SmartPip users presenting the same broker identity.
      FOR item IN SELECT * FROM jsonb_to_recordset(p_accounts)
        AS a(account_id text, account_type text, currency text, balance numeric, status text)
        ORDER BY account_id
      LOOP
        INSERT INTO public.broker_connections(user_id,broker,account_id,environment,currency,status,
          verified_at,verification_expires_at,verification_balance,verification_status,is_selected,updated_at)
        VALUES (p_user_id,'deriv',item.account_id,item.account_type,item.currency,'disconnected',
          now_at,now_at+interval '5 minutes',item.balance,item.status,false,now_at)
        ON CONFLICT (user_id,broker,account_id) DO UPDATE SET
          environment=EXCLUDED.environment,currency=EXCLUDED.currency,status='disconnected',
          verified_at=EXCLUDED.verified_at,verification_expires_at=EXCLUDED.verification_expires_at,
          verification_balance=EXCLUDED.verification_balance,verification_status=EXCLUDED.verification_status,
          is_selected=false,updated_at=EXCLUDED.updated_at;
      END LOOP;
    EXCEPTION WHEN unique_violation THEN
      -- The subtransaction rolls back the whole batch, including any partial inserts.
      UPDATE public.user_trading_settings SET account_verification_generation=NULL,
        account_verification_deadline=NULL, account_context_revision=account_context_revision+1
        WHERE user_id=p_user_id;
      RETURN jsonb_build_object('error_code','account_already_claimed');
    END;
    UPDATE public.user_trading_settings SET account_verification_generation=NULL,
      account_verification_deadline=NULL, account_context_revision=account_context_revision+1
      WHERE user_id=p_user_id;

  ELSIF p_action='select' THEN
    IF settings.account_verification_generation IS NOT NULL
      OR NOT EXISTS(SELECT 1 FROM public.broker_connections
        WHERE user_id=p_user_id AND broker='deriv' AND account_id=p_account_id
          AND verified_at IS NOT NULL AND verification_expires_at>now_at AND verification_status='active') THEN
      RETURN jsonb_build_object('error_code','account_not_verified');
    END IF;
    UPDATE public.broker_connections SET is_selected=false WHERE user_id=p_user_id AND is_selected;
    UPDATE public.broker_connections SET is_selected=true WHERE user_id=p_user_id AND broker='deriv'
      AND account_id=p_account_id;
    UPDATE public.user_trading_settings SET account_context_revision=account_context_revision+1 WHERE user_id=p_user_id;
  ELSIF p_action IN ('risk','emergency_stop','reset_stop') THEN
    -- Require the explicit active account; a stale tab cannot edit another
    -- account after a switch. Stop remains persistent across disconnect/expiry.
    SELECT * INTO active FROM public.broker_connections
      WHERE user_id=p_user_id AND broker='deriv' AND account_id=p_account_id AND is_selected
        AND verified_at IS NOT NULL AND verification_expires_at>now_at AND verification_status='active';
    IF NOT FOUND THEN RETURN jsonb_build_object('error_code','account_not_verified'); END IF;
    IF p_action='risk' THEN
      IF p_risk IS NULL OR jsonb_typeof(p_risk)<>'object' THEN
        RETURN jsonb_build_object('error_code','invalid_request');
      END IF;
      SELECT * INTO risk FROM jsonb_to_record(p_risk) AS r(
        max_stake numeric,daily_loss_limit numeric,max_open_contracts integer,
        max_trades_per_hour integer,cooldown_seconds integer);
      IF risk.max_stake IS NULL OR NOT (risk.max_stake > 0 AND risk.max_stake <= 1000000)
        OR risk.daily_loss_limit IS NULL OR NOT (risk.daily_loss_limit BETWEEN 0 AND 1000000)
        OR risk.max_open_contracts IS NULL OR risk.max_open_contracts NOT BETWEEN 1 AND 20
        OR risk.max_trades_per_hour IS NULL OR risk.max_trades_per_hour NOT BETWEEN 1 AND 100
        OR risk.cooldown_seconds IS NULL OR risk.cooldown_seconds NOT BETWEEN 0 AND 86400 THEN
        RETURN jsonb_build_object('error_code','invalid_request');
      END IF;
      UPDATE public.broker_connections SET risk_max_stake=risk.max_stake,
        risk_daily_loss_limit=risk.daily_loss_limit,risk_max_open_contracts=risk.max_open_contracts,
        risk_max_trades_per_hour=risk.max_trades_per_hour,risk_cooldown_seconds=risk.cooldown_seconds,
        updated_at=now_at WHERE id=active.id;
    ELSIF p_action='emergency_stop' THEN
      UPDATE public.broker_connections SET emergency_stopped_at=COALESCE(emergency_stopped_at,now_at),
        updated_at=now_at WHERE id=active.id;
    ELSE
      -- This only clears the stored stop latch; it cannot start a worker or
      -- grant execution permission in RC4. A future live worker must gate its
      -- reset on reconciled contracts and a separately approved release.
      UPDATE public.broker_connections SET emergency_stopped_at=NULL,updated_at=now_at WHERE id=active.id;
    END IF;
    UPDATE public.user_trading_settings SET account_context_revision=account_context_revision+1 WHERE user_id=p_user_id;
  END IF;

  -- Every result is scoped to the verified server principal. Expired balances
  -- and selected identifiers are omitted even when the persisted row exists.
  SELECT jsonb_build_object(
    'accounts', COALESCE(jsonb_agg(jsonb_build_object('account_id',account_id,'account_type',environment,
      'currency',currency,'balance',verification_balance,'status',verification_status) ORDER BY account_id), '[]'::jsonb),
    'selected_account_id',max(account_id) FILTER (WHERE is_selected),
    'verified_at',min(verified_at),'expires_at',min(verification_expires_at)
  ) INTO result FROM public.broker_connections
    WHERE user_id=p_user_id AND broker='deriv' AND verified_at IS NOT NULL
      AND verification_expires_at>now_at AND verification_status IS NOT NULL;
  SELECT account_context_revision INTO settings.account_context_revision
    FROM public.user_trading_settings WHERE user_id=p_user_id;
  SELECT * INTO active FROM public.broker_connections
    WHERE user_id=p_user_id AND broker='deriv' AND is_selected AND verification_expires_at>now_at;
  RETURN result || jsonb_build_object(
    'revision',settings.account_context_revision,
    'risk',CASE WHEN active.risk_max_stake IS NOT NULL THEN jsonb_build_object(
      'max_stake',active.risk_max_stake,'daily_loss_limit',active.risk_daily_loss_limit,
      'max_open_contracts',active.risk_max_open_contracts,'max_trades_per_hour',active.risk_max_trades_per_hour,
      'cooldown_seconds',active.risk_cooldown_seconds) ELSE NULL END,
    'emergency_stopped_at',active.emergency_stopped_at
  );
END;
$$;
REVOKE ALL ON FUNCTION public.smartpip_account_context(uuid,text,uuid,jsonb,text,jsonb) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.smartpip_account_context(uuid,text,uuid,jsonb,text,jsonb) TO service_role;
COMMIT;
