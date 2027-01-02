"""Generate secure, atomic SQL for a *new, empty* SmartPip staging database.

Historical migrations remain untouched. Never apply the old anonymous policies.
The numbered migrations are the schema source; this is not a second schema.
No network calls, credentials, or live database operations are performed here.
"""
from pathlib import Path
import hashlib
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "supabase" / "migrations"
LEGACY_FILE = "20260619082801_001_trading_system_schema.sql"
LEGACY_MARKER = "-- Single-tenant policies (shared data, no auth required)"
SHARED = "public.trades, public.trade_statistics, public.performance_metrics, public.audit_log, public.system_settings"


def build() -> str:
    files = sorted(MIGRATIONS.glob("*.sql"))
    if not files or files[0].name != LEGACY_FILE:
        raise ValueError("Unexpected migration baseline")
    parts = ["-- EMPTY DEDICATED STAGING ONLY: atomic RC4 bootstrap.\nBEGIN;\nSET LOCAL search_path = public, pg_catalog;",
             "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname='public' AND tablename IN ('trades','broker_connections','profiles','user_trading_settings','trade_journal')) THEN RAISE EXCEPTION 'Staging database is not empty'; END IF; END $$;"]
    for path in files:
        original = path.read_text(encoding="utf-8")
        sql = original
        if path.name == LEGACY_FILE:
            prefix, marker, tail = original.partition(LEGACY_MARKER)
            if not marker or len(re.findall(r'CREATE POLICY "anon_', tail)) != 13 or not tail.rstrip().endswith("WITH CHECK (true);"):
                raise ValueError("Legacy policy section changed; review bootstrap")
            # Keep all schema/index/seed/RLS DDL, omit only unsafe old policies.
            sql = prefix + f"\nREVOKE ALL ON TABLE {SHARED} FROM PUBLIC, anon, authenticated;\nGRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {SHARED} TO service_role;\n"
        # Flatten top-level transaction wrappers only. PL/pgSQL blocks use BEGIN
        # without semicolon and are untouched. One transaction publishes all RLS.
        sql = re.sub(r"(?im)^\s*(BEGIN;|COMMIT;)\s*$", "", sql)
        if re.search(r"(?is)CREATE\s+POLICY\s+[^;]*(?:TO\s+anon\b|USING\s*\(\s*true\s*\)|WITH\s+CHECK\s*\(\s*true\s*\))", sql):
            raise ValueError(f"Broad policy requires review: {path.name}")
        parts.append(f"-- {path.name} SHA256={hashlib.sha256(original.encode()).hexdigest()}\n{sql}")
    # Explicit final assertions before commit, no transient browser access.
    parts.append("""
DO $$
DECLARE t text; p text;
BEGIN
  FOREACH t IN ARRAY ARRAY['trades','trade_statistics','performance_metrics','audit_log','system_settings','broker_connections'] LOOP
    FOREACH p IN ARRAY ARRAY['SELECT','INSERT','UPDATE','DELETE'] LOOP
      IF has_table_privilege('anon','public.'||t,p) OR has_table_privilege('authenticated','public.'||t,p) THEN
        RAISE EXCEPTION 'Unsafe shared table privilege: % %',t,p;
      END IF;
    END LOOP;
  END LOOP;
  IF EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='public' AND ('anon'=ANY(roles) OR 'public'=ANY(roles))) THEN
    RAISE EXCEPTION 'Unexpected anonymous/public RLS policy';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_proc f JOIN pg_namespace n ON n.oid=f.pronamespace WHERE n.nspname='public' AND f.proname IN ('smartpip_account_context','smartpip_order_ledger','smartpip_broker_session') AND (has_function_privilege('anon',f.oid,'EXECUTE') OR has_function_privilege('authenticated',f.oid,'EXECUTE') OR NOT has_function_privilege('service_role',f.oid,'EXECUTE'))) THEN
    RAISE EXCEPTION 'Unsafe account runtime RPC privilege';
  END IF;
END $$;
COMMIT;
""")
    return "\n".join(parts)


if __name__ == "__main__":
    sys.stdout.write(build())
