# Phase 12A–C implementation evidence and release blockers

**Status: draft, incomplete, read-only containment; NOT RC4 trading-certified.**
The authoritative baseline is 56daf9f63a1327f2d3a8e67cd671540e4e51b406. See BASELINE.md and its inventories. Do not deploy or merge this candidate until the outstanding acceptance criteria are met.

## Runtime and security changes

The shared legacy runtime remains the existing research/market-data source, not a customer execution engine. The FastAPI entry point starts it with read-only execution; start, buy/sell and shared mutation paths are locked. The low-level broker request boundary denies non-read-only requests. No real or demo orders are submitted. Existing risk/strategy/research modules are retained, not certified. The containment is deliberate rather than pretending that a shared broker credential can be securely used by customers.

- Public GET: /api/health (liveness only), /api/markets, /api/signals. Public signal output is explicitly unqualified and includes symbol/expiration context. All other API routes and backend sockets default to authenticated operator-only unless explicitly allowed. Operator identity is a verified Supabase user ID in the server allowlist, not profile metadata.
- Customer: GET /api/account-context; POST /api/account-context/discover, /select, /disconnect. Authenticated Supabase principal verified through Auth user endpoint. Deriv read-only account list discovery uses the official Options REST accounts endpoint with server-configured Deriv-App-ID. See https://developers.deriv.com/data/production-openapi.json. Verified demo/real identity and balance are five-minute snapshots scoped by principal; no secret persisted. These are not connected broker sessions. Switching only changes selection, because no execution is permitted. No durable account store or authorization to trade is established.
- Legacy Edge Function: read-only, verified operator identity for shared information; no manufactured trading records. Migration 202701010001_006_rc4_shared_runtime_containment.sql restricts shared legacy tables and metadata writes. Migration is NOT applied; review dependent clients and test on isolated Supabase before promotion.
- Missing config, auth and exception handling fail closed. Account responses avoid caching. Broker-specific credentials must not be included in VITE variables or telemetry.

## Product design and route map

One existing customer shell (EndUserShell/EndUserDashboard) replaces the old parallel app shell. Home is the Trade terminal even signed out. Six in-shell views: Trade, Scanner, Automation, Portfolio, Research, Settings. No marketing page. Research continues to use existing TabContent and its panels. Administration is absent from customer navigation; backend default-deny applies. Full operator command centre is deferred.

Carbon & Crimson: semantic CSS variables for carbon/graphite surfaces, crimson brand, green/red market semantics and amber warnings, light/dark themes; Inter/Manrope/IBM Plex Mono font stacks, system fallbacks. Chart uses actual observed public ticks, tick windows, 15-second and 1-minute aggregations with time and price axes; not historical OHLC from a broker, incomplete periods possible. No fake candlesticks, market depth, balances, performance, signals or order states. Scanner is selected-market live feed + descriptive digit data and qualified-context display, not a certified all-market scanning worker. No account means no balance. Automation/portfolio explicitly report unavailable execution/settlement data. Customer order ticket is intentionally locked. Existing research panels need further light-mode and interaction certification.

## Consolidation and cleanup

Removed AppShell.tsx, BrokerConnectPanel.tsx, useDerivToken.ts after reference search found no remaining consumers and the frontend checks passed. Replacement is the existing EndUserShell/Dashboard with verified read-only account discovery. Removed unreachable legacy Edge Function simulated order/journal write code. The old static HTML is no longer served by the canonical backend, but retained pending external dependency verification. Legacy execution components, hooks, strategy packages, migrations, experimental services and reference documents are retained pending unique-function migration, runtime tracing and regression coverage. No branches, migrations or audit records deleted.

## Local test evidence

- Baseline: frontend 7 tests; backend 940 passed, 4 skipped.
- Candidate: npm lint, typecheck, Vitest 10 passed, Vite build passed. Backend full regression 956 passed, 4 skipped before final small private-cache/input handling adjustment. Added explicit simulated identity/account discovery denial, locked execution and socket tests. No actual broker credentials provided.
- Browser: local Chromium executable missing; download failed. Added fixture-only browser test for desktop/tablet/mobile widths 1920/1440/1024/768/390/360, both themes, all six public views and chart controls, output screenshots via CI. Not yet passed; not a substitute for authenticated browser/accessibility certification.
- Bandit scan: 6 high, 9 medium findings (not necessarily reachable exploitable vulnerabilities; must investigate before release): MD5 use in enterprise/models/tenant.py, enterprise/organization/org_manager.py, research_platform/datasets.py, research_platform/models.py and utils/cache.py; shell subprocess in validation/continuous.py; query construction in database/security_hardening.py and trading/trade_journal.py; dynamic exec in phase8/sandbox_cluster.py; eval in reliability/recovery.py; all-interface binding in main.py and phase10/api_server.py. No security scan bypass. Several of these are disconnected or compatibility code but have not been certified safe.
- CI: lockfile install/lint/type/tests/build, browser check, backend pytest/flake8/Bandit, container build. No successful production promotion claim; Vercel's independent Git integration must be verified. Correct SmartPip Trader URL/image identity, no Sniper deployment. Main deploy only if approved; verify actual backend hosting and preview/production configuration separately.

## Remaining mandatory Phase 12 acceptance requirements

1. Durable, broker-verified account ownership and session/token lifecycle with secure secret management; PAPER and full DERIV DEMO/REAL modes, strict cross-account session, quote, contract and history isolation. Durable ledger plus migrations and RLS verification in an isolated database.
2. Canonical account-scoped manual and automated order authorization, fresh owned quote, risk and qualification, idempotency, ambiguous submission recovery, broker settlement and journal reconciliation, worker state and emergency-stop persistence; demo integration test only with separate credentials/approval. Real automation remains locked.
3. Complete operational scanner, automation, portfolio and settings with backend account-scoped operations; preserve/port unique legacy trading and research UI capabilities and test authenticated research journeys. Validate chart data and supported instruments, indicators, markers, zoom/pan. Complete deep linking, accessibility and responsive certification.
4. Resolve static scan issues by tracing actual use; verify every alternate runtime, legacy deployment target, Edge Function and RLS; audit other CI workflows, branch protection and actual deployment integration. Establish readiness for DB/data/worker/locks/reconciliation. Resolve all high/critical findings.
5. Test browser evidence, full regression, container, security gates and isolated migrations, then only consider squash merge with exact validated head. No real-money order, irreversible live migration or real-account automation authorized. Production remains unchanged. Rollback draft by abandoning branch; if later deployed, follow an approved rollback and migration recovery plan rather than blindly undoing data changes.

Phase 13 Operations Command Centre is not started; finish Phase 12 first.
