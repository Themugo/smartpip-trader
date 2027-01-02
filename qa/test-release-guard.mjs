import { spawnSync } from 'node:child_process';
import assert from 'node:assert/strict';

const env = { ...process.env };
for (const key of ['VERCEL','VERCEL_ENV','VERCEL_TARGET_ENV','SMARTPIP_REQUIRE_PRODUCTION_RELEASE','VITE_API_URL','VITE_SUPABASE_URL','VITE_SUPABASE_ANON_KEY']) delete env[key];
const run = overrides => spawnSync(process.execPath, ['scripts/release-guard.mjs'], {env:{...env,...overrides},encoding:'utf8'});
assert.equal(run({VERCEL_ENV:'preview'}).status,0);
assert.equal(run({VERCEL_ENV:'production'}).status,1);
assert.equal(run({VERCEL:'1'}).status,1);
assert.equal(run({VERCEL:'1',VERCEL_ENV:'unexpected'}).status,1);
assert.equal(run({SMARTPIP_REQUIRE_PRODUCTION_RELEASE:'true'}).status,1);
assert.equal(run({VERCEL_ENV:'production',VITE_API_URL:'https://fixture.example',VITE_SUPABASE_URL:'https://fixture.supabase.co',VITE_SUPABASE_ANON_KEY:'public-fixture'}).status,1);
console.log('PASS preview builds; production and unknown Vercel environment fail closed even with fixture configuration');
