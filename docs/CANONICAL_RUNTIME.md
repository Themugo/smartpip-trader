# SmartPip Trader — Canonical Runtime

## RC4 candidate boundary

The Phase 12 candidate deliberately starts the legacy shared runtime read-only. Customer execution is disabled; a verified, expiring Deriv account snapshot is not a trading session. The existing account-context service persists verified ownership, selection revision, risk preferences and emergency-stop state using the account-context migration/RPC. No broker credential is persisted. The account-owned order ledger migration extends the existing trades table and supplies a transactional service-role-only RPC for order state/idempotency and settlement evidence. Customer access is read-only and selected-account scoped. The subsequent account-specific continuation below connects the coordinator to the adapter and ledger in simulated execution and read-only reconciliation; authenticated staging and live execution remain uncertified. The RC4 release policy blocks production builds pending original acceptance criteria. See [Phase 12 evidence](phase12/RELEASE-CANDIDATE.md) for the outstanding release gates.

## Account-specific runtime continuation (2027-01-02)

`AccountRuntime` (trading/account_runtime.py) is the existing system's account-scoped coordinator, not another broker engine. The canonical DerivConnection and DerivExecutionAdapter perform all broker I/O. A verified principal and selected account revision, environment, currency and expiry fence one bounded server-owned read-only session. The account OTP is requested for that account at Deriv's fixed official origin; the returned URL must match the selected demo/real channel. Credentials and OTP are never sent to Supabase or retained for reconnect. Broker balance is checked after handshake and periodically, separately from discovery snapshots. One process owns the socket, but the existing broker_connections row is the durable lease authority. The service-only smartpip_broker_session RPC serializes acquisition under the same settings/account row locks as the ledger. Instance ID, lease ID, revision and DB-clock expiry fence all requests, submission claims and reconciliation queue reads. A 40-second handshake lease becomes a maximum 45-second live lease on a successful broker-verified balance heartbeat (never beyond the five-minute account verification window). Other instances return the durable last-checked observation, not their own socket state. Unconfirmed acquisition, process death, storage outage, revocation or account/risk/stop revision changes cannot renew the old lease. An explicitly authenticated revocation increments the revision and clears the durable observation; stale release cannot clear a successor. Physical socket closure is asynchronous on a remote instance, and live purchase is independently forbidden. Credentials are not persisted; renewal uses a fresh explicitly authorized token and, if the discovery window expired, rediscovery/selection. Per [Deriv OAuth documentation](https://developers.deriv.com/docs/intro/oauth/), third-party refresh tokens are not issued. The manual credential flow is retained; OAuth PKCE onboarding and upstream token revocation via an authorized broker mechanism remain externally uncertified. Do not invent a refresh grant or assume local revocation invalidates the PAT at Deriv.

The production construction is read-only and default-disabled (`SMARTPIP_BROKER_READONLY_SESSIONS_ENABLED=false`). No environment flag can unlock customer purchase/automation. The internal fixture-only runtime exercises TradeApprover -> adapter proposal -> durable reservation -> atomic submission claim -> adapter buy on a fake transport -> durable acknowledgement. The existing ledger RPC requires expected account revision and exact live lease/instance on request/submit and pending reads; each order reservation binds its issuing lease. Uncertain purchase remains submitted/reconciliation-required, including during storage outage; no retry. A bounded server-owned reconciliation task checks durable pending records via the existing ledger, expires stale requests, marks abandoned submissions ambiguous, and uses the existing adapter to check owned contract state plus a matching authenticated statement sale and actual transaction timestamp. Missing, mismatched or older unavailable evidence stays unresolved; unknown purchases are not matched heuristically. Monitoring resumes only when the originating account is selected and a fresh verified session attaches. No authenticated execution route connects to the fixture order path; all real and demo purchases remain disabled. No broker, staging or production certification is claimed.

Deriv protocol references: https://developers.deriv.com/docs/options/websocket/ ; https://developers.deriv.com/comparison/balance/ ; https://developers.deriv.com/comparison/buy/ ; https://developers.deriv.com/comparison/proposal-open-contract/ ; https://developers.deriv.com/comparison/statement/ .

## Target live trading authority

The only permitted live execution architecture (not enabled for this candidate) is:

`Deriv ticks -> AnalysisManager -> ResearchOrchestrator/IntelligenceOrchestrator -> TradeApprover -> DerivExecutionAdapter -> proposal -> buy -> proposal_open_contract -> outcome -> learning/persistence`

The browser may consume public ticks for visualization, but it must not own a broker trading token or open a second trade socket.

## Deprecated compatibility stacks

The repository contains older/experimental modules retained for research and compatibility. They are not live execution authorities:

- `trading/executor.py` — legacy raw WebSocket executor.
- `trading/monitor.py` — legacy time-based portfolio polling monitor.
- `core/deriv_api.py` — legacy Deriv socket implementation.
- `execution/engine.py` — generic/simulation execution abstraction; not the Deriv broker adapter.
- `api/hardened_routes.py` — historical validation layer with a static market list.
- `WorkspaceContainer` / `TradingWorkspace` and related demo workspace components — presentation/research paths only.

Do not route new live-order functionality through these modules.

## Safety invariants

1. RC4 customer execution remains locked even if a deployment sets `LIVE_TRADING_ENABLED=true`; a later certified account-scoped service must enforce this flag as one prerequisite, not sufficient authorization.
2. A current tick is required; stale AI decisions are rejected.
3. The AI must nominate an executable Deriv contract family.
4. A fresh Deriv proposal is required before every order.
5. Expected value is computed from the broker's current payout and ask price.
6. Probability and EV must pass the final `TradeApprover` gate.
7. Account-equity stake caps, cooldown, and open-contract limits apply before buy.
8. Contract settlement is observed through `proposal_open_contract`, not a fixed sleep.
9. Execution and socket response correlation belongs to `DerivConnection`; no other live path may call `recv()`.
10. Any AI/broker uncertainty fails closed.

## Profitability claim boundary

The system is designed to seek positive expected value under changing market conditions and to learn from settled outcomes. It cannot guarantee a win on every trade or profit every day. Validation must therefore rely on out-of-sample walk-forward results, live paper/demo observations, drawdown, and calibrated probability/EV metrics before real-money enablement.
