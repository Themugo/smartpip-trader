#!/usr/bin/env bash
# For disposable CI PostgreSQL only. No broker or application credentials.
set -euo pipefail
test "${PGDATABASE:-}" = smartpip_rc4_test
test "${PGHOST:-}" = 127.0.0.1
uid=10000000-0000-0000-0000-000000000001
account=owned-demo
sql() { psql -X -qAt -v ON_ERROR_STOP=1 -c "$1"; }
rev=$(sql "SELECT account_context_revision FROM public.user_trading_settings WHERE user_id='$uid'")
sql "SET ROLE service_role; SELECT public.smartpip_broker_session('$uid','$account','revoke',$rev)" | grep -q '"released": true'
rev=$(sql "SELECT account_context_revision FROM public.user_trading_settings WHERE user_id='$uid'")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# Independent PostgreSQL connections compete while the first transaction holds row locks.
for n in 1 2; do
  (
    instance="30000000-0000-0000-0000-00000000000$n"
    lease="40000000-0000-0000-0000-00000000000$n"
    sql "SET ROLE service_role; BEGIN; SELECT public.smartpip_broker_session('$uid','$account','acquire',$rev,'$instance','$lease'); SELECT pg_sleep(0.5); COMMIT;"
  ) >"$tmp/$n" &
  if [[ $n == 1 ]]; then first=$!; else second=$!; fi
done
wait "$first"
wait "$second"
test "$(grep -l '"acquired": true' "$tmp/"[12] | wc -l)" = 1
test "$(grep -l '"error_code": "session_owned"' "$tmp/"[12] | wc -l)" = 1
echo 'PASS two concurrent independent PostgreSQL sessions; exactly one owner'
