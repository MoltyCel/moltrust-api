#!/usr/bin/env bash
# Measures one restore of an encrypted dump, never into the running database.
#
#   db_restore_probe.sh [FILE]     default: the newest complete dump of today
#
# It creates a PostgreSQL cluster of its own in a temporary directory (0700),
# without a TCP port, reachable only through a socket in that directory, loads
# the dump there and removes everything on exit. The connection settings of the
# caller are dropped first, so PGHOST or PGSERVICE cannot point it elsewhere.
#
# Output: sizes, seconds, number of tables and rows. Nothing from the rows.
# Exit 0 only when psql reported no error and at least one table holds rows.
set -euo pipefail

PATH="$PATH:/usr/local/bin:${HOME}/bin"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IDENT="${DB_BACKUP_IDENTITY:-${HOME}/.config/age/secrets.key}"

die() { printf 'db_restore_probe: %s\n' "$1" >&2; exit 1; }

unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGUSER PGPASSWORD PGSERVICE PGSERVICEFILE PGOPTIONS DATABASE_URL

FILE="${1:-}"
if [ -z "$FILE" ]; then
  FILE=$("$HERE/backup_db.sh" --today) || die "kein vollstaendiger Dump von heute"
fi
"$HERE/backup_db.sh" --verify "$FILE" || die "$FILE ist kein vollstaendiger verschluesselter Dump"

BIN="${PG_BIN:-}"
if [ -z "$BIN" ]; then
  if command -v initdb >/dev/null; then
    BIN=$(dirname "$(command -v initdb)")
  else
    BIN=$(ls -1d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1) || true
  fi
fi
[ -n "$BIN" ] && [ -x "$BIN/initdb" ] || die "initdb nicht gefunden, PG_BIN setzen"

# Short path: a socket name is limited to about 100 bytes.
T=$(mktemp -d /tmp/dbrestore.XXXXXX)
stop() {
  "$BIN/pg_ctl" -D "$T/data" -m immediate stop >/dev/null 2>&1 || true
  rm -rf -- "$T"
}
trap stop EXIT
trap 'exit 130' INT TERM

# The cluster needs about twice the dump: tables, indexes and WAL.
need=$(( $(stat -c %s "$FILE") * 3 / 1024 ))
free=$(df -Pk "$T" | awk 'NR==2 {print $4}')
[ "$free" -gt "$need" ] || die "zu wenig Platz unter /tmp: $free KiB frei, $need KiB gebraucht"

"$BIN/initdb" -D "$T/data" -U probe -A trust -E UTF8 --locale=C >/dev/null
"$BIN/pg_ctl" -D "$T/data" -w -l "$T/log" \
  -o "-c listen_addresses='' -c unix_socket_directories='$T' -c shared_buffers=64MB -c fsync=off -c autovacuum=off" \
  start >/dev/null

q() { "$BIN/psql" -h "$T" -U probe -d restored -AtXq -v ON_ERROR_STOP=1 -c "$1"; }

# Roles the dump names in OWNER and GRANT lines; they do not exist here.
"$BIN/createdb" -h "$T" -U probe restored
roles=$(age --decrypt --identity "$IDENT" "$FILE" \
  | sed -n -E 's/^ALTER .* OWNER TO "?([A-Za-z0-9_]+)"?;$/\1/p; s/^GRANT .* TO "?([A-Za-z0-9_]+)"?;$/\1/p' \
  | sort -u)
for r in $roles; do
  case "$r" in PUBLIC|probe|pg_*) ;; *) q "CREATE ROLE \"$r\"" ;; esac
done

start=$(date +%s.%N)
rc=0
age --decrypt --identity "$IDENT" "$FILE" \
  | "$BIN/psql" -h "$T" -U probe -d restored -Xq >/dev/null 2>"$T/err" || rc=$?
end=$(date +%s.%N)
errors=$(grep -c 'ERROR:' "$T/err" || true)

q 'ANALYZE'
tables=$(q "select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace where c.relkind='r' and n.nspname not in ('pg_catalog','information_schema')")
rows=$(q "select coalesce(sum(reltuples),0)::bigint from pg_class c join pg_namespace n on n.oid=c.relnamespace where c.relkind='r' and n.nspname not in ('pg_catalog','information_schema')")
size=$(q 'select pg_database_size(current_database())')

printf 'dump=%s bytes=%s restore_seconds=%s errors=%s psql_exit=%s tables=%s rows=%s database_bytes=%s\n' \
  "$(basename "$FILE")" "$(stat -c %s "$FILE")" \
  "$(awk -v a="$start" -v b="$end" 'BEGIN {printf "%.1f", b - a}')" \
  "$errors" "$rc" "$tables" "$rows" "$size"
if [ "$errors" -ne 0 ]; then
  # Only the message class, a detail line could quote a row.
  grep 'ERROR:' "$T/err" | sed -E 's/"[^"]*"/"…"/g' | cut -c1-120 | sort | uniq -c | head -5 >&2
fi
[ "$rc" -eq 0 ] && [ "$errors" -eq 0 ] && [ "$tables" -gt 0 ] && [ "$rows" -gt 0 ]
