# SmartPip Trader v4.0

> **RC4 Phase 12 draft — read-only containment.** The candidate provides a public market terminal and authenticated, durable account ownership and expiring Deriv account discovery snapshots, account-specific risk preferences and emergency-stop state (migration not applied to production). An account-owned durable order ledger migration and read-only portfolio are included; a database-leased, revision-fenced read-only account runtime and fixture-only adapter/ledger integration are implemented; live execution and full reconciliation are not certified. Broker sessions, orders, real trading and automation are not certified or enabled. Production eligibility is explicitly blocked by deploy/rc4-release.json; previews emit /release-info.json. Do not promote to production until the release blockers in [Phase 12 evidence](docs/phase12/RELEASE-CANDIDATE.md) are resolved. Historical feature lists and API examples below describe the existing codebase, not certified customer access. The authoritative backend and account authorization boundaries are documented in Phase 12.

**AI-powered trading platform for Deriv Volatility Indices** — React frontend, FastAPI backend, Supabase edge functions, ensemble ML, and institutional-grade risk management.

## What's new in v4.0

| Component | Upgrade |
|-----------|---------|
| **Frontend** | React 18 + TypeScript, Vite, Tailwind CSS, SVG tick charts |
| **Architecture** | Modular service-oriented design with plugin support |
| **Intelligence Layer** | Advanced ML with regime detection, shadow mode, trade journaling |
| **Platform** | Multi-workspace support, cloud sync, operational dashboards |
| **Deployment** | Docker, Vercel, Supabase Edge Functions |
| **Security** | JWT auth, input validation, audit logging, secrets management |

## Stack

- **Frontend**: React 18, TypeScript, Vite, Tailwind CSS, SVG charts, Lucide Icons
- **Backend**: Python 3.11+, FastAPI, Uvicorn, WebSockets
- **ML**: scikit-learn, XGBoost, NumPy, Pandas, SciPy
- **Database**: Supabase (PostgreSQL), Redis
- **Exchange**: Deriv WSS API (`wss://ws.binaryws.com/websockets/v3`)

## Deployment architecture

The Vite/React frontend is deployed as a static application (for example on Vercel). The FastAPI trading backend is a separate long-running service (for example Render/Fly.io). Set `VITE_API_URL` in the frontend deployment to the backend origin. No authorized SmartPip Trader backend or Supabase project is currently identified, and external setup is intentionally pending. Keep `DERIV_API_TOKEN` strictly server-side; it must never be a `VITE_*` variable. Customer tokens are not persisted; the shared broker lease is scoped to the verified account and revision and expires on missed broker-verified heartbeats. Revocation is durable across backend instances. Deriv OAuth does not provide third-party refresh tokens; renewal requires fresh authorization. See the Phase 12 evidence for staging and upstream-revocation limitations.

## Quick start

```bash
# Install dependencies
pip install -r requirements.txt

# Start server
uvicorn main:app --host 127.0.0.1 --port 8000 --reload

# Open in browser
open http://localhost:8000
```

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DERIV_API_TOKEN` | — | Server-side Deriv API token (Read + Trade); never expose to Vite |
| `DERIV_APP_ID` | — | Registered Deriv application ID required for account verification and connection |
| `SMARTPIP_BROKER_READONLY_SESSIONS_ENABLED` | false | Enable only in separately authorized read-only staging; cannot enable purchases |
| `BASE_AMOUNT` | 1.0 | Default stake per trade ($) |
| `MIN_CONFIDENCE` | 70 | Minimum ML confidence to trade |
| `STOP_LOSS` | 50.0 | Daily stop loss ($) |
| `TAKE_PROFIT` | 100.0 | Daily take profit ($) |
| `MAX_CONSECUTIVE_LOSSES` | 3 | Kill-switch after N losses |
| `DAILY_LOSS_LIMIT_PERCENT` | 5.0 | Max daily drawdown (%) |
| `CHI_THRESHOLD` | 7.0 | Chi-sq stat for digit skew |
| `MIN_STREAK` | 6 | Min streak for reversal signal |

## API endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/status` | GET | Full system state |
| `/api/health` | GET | Health check |
| `/api/start` | POST | Start auto-trading |
| `/api/stop` | POST | Stop auto-trading |
| `/api/settings` | GET/POST | Read/update settings |
| `/api/market/{m}` | POST | Switch market |
| `/api/signals` | GET | All AI signals + consensus |
| `/api/patterns` | GET | Pattern analysis metrics |
| `/api/ml-status` | GET | Ensemble ML status + feature importance |
| `/api/entropy` | GET | Market entropy & randomness |
| `/api/analyzer-weights` | GET | Adaptive analyzer weights |
| `/api/trade` | POST | Execute manual trade through proposal → approval → buy → monitoring |
| `/api/history` | GET | Trade history |
| `/api/backtest` | POST | Quick backtest on current data |
| `/ws` | WS | Live data + signals stream |

## Architecture

```
main.py
├── core/deriv_api.py          # Deriv WebSocket connection
├── analysis/
│   ├── analysis_manager.py    # 10 analyzers, weighted consensus
│   ├── pattern_recognizer.py  # Chi-sq, runs test, Shannon entropy
│   ├── technical_analyzer.py  # RSI, MACD, BB
│   └── ... (8 more analyzers)
├── ml/
│   ├── ml_predictor.py        # Primary predictor (delegates to ensemble)
│   ├── ensemble_predictor.py  # RF + GBM + LR + ModelTracker
│   └── feature_engineer.py   # 33+ features
├── strategies/
│   ├── unified_strategy.py    # Entropy-gated consensus strategy
│   └── adaptive_strategy_manager.py
├── api/routes.py              # FastAPI routes
└── index.html                 # Sniper UI (dark theme, 3-column)
```

## Sniper UI features

- **Score ring** — weighted 0-100 score; fires only at ≥85
- **6 conditions** — all must align: streak, chi-sq, RSI, momentum, payout, cooldown
- **AI Brain panel** — neural consensus bars, entropy meter, signal strength per analyzer
- **Entropy meter** — Shannon entropy of last 30 digits; green = patterned (edge), amber = random (wait)
- **Kill switch** — auto-stops at daily loss limit
- **Telegram alerts** — shot fired + result notifications
- **Flat stakes** — no martingale, ever

## Risk notice

This software is experimental. Trading binary options carries substantial risk. Never trade more than you can afford to lose. Past performance does not guarantee future results.
