// One release policy for GitHub and Vercel. Preview builds stay non-executing.
import { readFileSync, writeFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';

const policy = JSON.parse(readFileSync(new URL('../deploy/rc4-release.json', import.meta.url), 'utf8'));
const required = [
  'authorized_backend_and_database',
  'staging_account_and_rls_certification',
  'secure_broker_sessions_and_environment_isolation',
  'durable_authorization_and_reconciliation',
  'server_worker_and_emergency_stop_certification',
  'complete_authenticated_workspace_certification',
  'production_readiness_and_deployment_approval',
];
if (policy.milestone !== 'RC4' || !['public-preview', 'certified'].includes(policy.scope) ||
    Object.keys(policy.gates ?? {}).length !== required.length ||
    required.some(key => typeof policy.gates[key] !== 'boolean')) throw new Error('Invalid RC4 release policy');
const blocked = required.filter(key => policy.gates[key] !== true);
const certified = policy.scope === 'certified' && blocked.length === 0;
function httpsOrigin(value) {
  try { const url = new URL(value); return url.protocol === 'https:' && !url.username && !url.password && url.pathname === '/' && !url.search && !url.hash; }
  catch { return false; }
}
const authConfigured = httpsOrigin(process.env.VITE_SUPABASE_URL) && Boolean(process.env.VITE_SUPABASE_ANON_KEY);
const backendConfigured = httpsOrigin(process.env.VITE_API_URL);
const production = process.env.VERCEL_ENV === 'production' || process.env.VERCEL_TARGET_ENV === 'production' ||
  (process.env.VERCEL === '1' && !['preview','development'].includes(process.env.VERCEL_ENV || process.env.VERCEL_TARGET_ENV)) ||
  process.env.SMARTPIP_REQUIRE_PRODUCTION_RELEASE === 'true';
if (production && (!certified || !authConfigured || !backendConfigured)) {
  console.error('RC4 production release blocked. Unmet acceptance gates:', blocked.join(', ') || 'release scope/configuration');
  if (!authConfigured || !backendConfigured) console.error('Verified HTTPS backend and Supabase client configuration required.');
  process.exit(1);
}
function validSha(value) { return typeof value === 'string' && /^[a-f0-9]{40}$/.test(value); }
let sha = [process.env.VERCEL_GIT_COMMIT_SHA, process.env.GITHUB_SHA].find(validSha);
if (!sha) {
  try { const local = execFileSync('git', ['rev-parse', 'HEAD'], {encoding:'utf8', stdio:['ignore','pipe','ignore']}).trim(); if (validSha(local)) sha=local; } catch { /* source archives may omit git */ }
}
const evidence = {
  product: 'SmartPip Trader', milestone: policy.milestone, scope: policy.scope,
  commit: sha ?? null, certified, execution_enabled: false,
  backend_configured: backendConfigured, authentication_configured: authConfigured,
  environment: process.env.VERCEL_ENV === 'production' ? 'production' : process.env.VERCEL_ENV === 'preview' ? 'preview' : 'build'
};
if (process.argv.includes('--write-manifest')) {
  writeFileSync(new URL('../dist/release-info.json', import.meta.url), JSON.stringify(evidence, null, 2) + '\n');
}
console.log('RC4 release scope:', policy.scope, 'production eligible:', certified && authConfigured && backendConfigured);
