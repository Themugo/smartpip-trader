# RC4 baseline and release boundary

- Repository: `Themugo/smartpip-trader`; public frontend: https://smartpip-trader.vercel.app/
- Baseline commit: 56daf9f63a1327f2d3a8e67cd671540e4e51b406 (RC3 stabilization).
- 766 tracked files. See the file and registered API inventories in this directory.
- Local source baseline 2027-01-01: npm ci, lint, typecheck, build and 7 Vitest tests succeeded. Python 3.12 venv with pinned requirements: 940 passed, 4 skipped (actual broker certification not performed). CI uses Python 3.11.
- Tests mutated tracked research fixtures; these were restored from baseline after execution, not deleted.
- Existing architecture: canonical live path is described in ../CANONICAL_RUNTIME.md. ../RUNTIME_PATH.md reflects older compatibility paths.
- Current live public interface was observed in read-only market mode, with ambiguous offline/demo labeling. No account was authenticated, no broker order submitted.
- Five previous open PRs reviewed during audit: #3 enterprise, #4 explainability, #5 data, #6 reliability, #8 frontend. They diverge from main; do not merge wholesale or delete branches.
- Implemented source: analyzers, calibration, research, paper/shadow, replay, strategy registry, risk, monitoring, governance. Their presence is not independent live certification.
- Security-sensitive: global TradingSystem/DerivConnection, mutable global settings, inconsistent manual versus automatic execution, global v2 services and sockets, legacy shared PostgREST tables with broad RLS, Edge service-role reads/writes.
- Partial: end-user profiles and journal, broker metadata (not verified identity), front-end bot toggle (not authoritative worker state), operational health.
- Legacy compatibility: AppShell, workspace demo components, historical static UI, legacy executors, API wrappers. Retain until dependency and route coverage prove removal safe.
- Workflow previously referenced the SmartPip Sniper Vercel project and masked test failures. Vercel Git integration deploys independently of CI; production must be independently verified, not marked deployed by echo.
