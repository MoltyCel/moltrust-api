#!/bin/sh
# One command for the red-team lab (ops REDTEAM-1, criterion 3).
#
#   scripts/redteam/lab.sh run <handler> <METHOD> <path> [--json ...]   one handler, unchanged
#   scripts/redteam/lab.sh test [file ...] [pytest args]                 the red-team suite, or the
#                                                                        named files, sealed
#
# Uses the CI database if one answers on localhost (as in the CI job). If none
# does and Postgres binaries are on PATH, starts a throwaway cluster in a
# temporary directory, builds the schema with .github/scripts/ci_init_db.sh,
# and removes it on exit. No production host is contacted: the suite seals
# egress itself (tests/redteam/lab.py).
set -eu
cd "$(dirname "$0")/../.."

PY=${PYTHON:-python3}
export PGPASSWORD=${PGPASSWORD:-ci-pw}
export MOLTSTACK_DB_PW=${MOLTSTACK_DB_PW:-$PGPASSWORD}
export DB_NAME=moltstack_sandbox

if ! pg_isready -h localhost -q 2>/dev/null; then
  command -v initdb >/dev/null || { echo "lab: no database on localhost and no initdb on PATH" >&2; exit 2; }
  LAB_PG=$(mktemp -d)
  trap 'pg_ctl -D "$LAB_PG/data" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$LAB_PG"' EXIT
  initdb -D "$LAB_PG/data" -U postgres --auth=trust -E UTF8 >/dev/null
  pg_ctl -D "$LAB_PG/data" -l "$LAB_PG/log" -o "-p 5432 -k $LAB_PG -c listen_addresses=localhost" -w start >/dev/null
  psql -h localhost -U postgres -q -c "create role moltstack login superuser password '$PGPASSWORD'" \
       -c "create database moltstack_sandbox owner moltstack"
  PGUSER=moltstack .github/scripts/ci_init_db.sh >"$LAB_PG/schema.log" 2>&1 \
    || { echo "lab: schema build failed, see $LAB_PG/schema.log" >&2; cat "$LAB_PG/schema.log" >&2; exit 2; }
fi

cmd=${1:-test}; [ $# -gt 0 ] && shift
# No exec: the EXIT trap above has to run after the command to stop the
# throwaway cluster. With exec the shell is gone and the cluster keeps running
# (seen on the first try, 08.12.2026).
case "$cmd" in
  run)  "$PY" -m tests.redteam.run "$@" ;;
  test)
    # Named files run sealed wherever they are (-p tests.redteam.plugin);
    # without a file the whole red-team suite runs.
    has_path=no
    for a in "$@"; do case "$a" in -*) ;; *) [ -e "$a" ] && has_path=yes ;; esac; done
    [ "$has_path" = yes ] || set -- tests/redteam "$@"
    "$PY" -m pytest -q --timeout 120 -p tests.redteam.plugin "$@" ;;
  *)    echo "usage: $0 run <handler> <METHOD> <path> [...] | test [pytest args]" >&2; exit 2 ;;
esac
