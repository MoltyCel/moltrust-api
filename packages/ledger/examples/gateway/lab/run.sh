#!/usr/bin/env bash
# The lab run for one gateway: three calls, three rows, `status` filled from the
# gateway's log, then the same gateway with the ledger frozen and stopped.
#
#   lab/run.sh nginx|envoy|kong
#
# Needs docker compose 2.20, node, jq, curl. Uses the lab's own key set
# (lab/agent.js); nothing here calls api.moltrust.ch.
set -euo pipefail

gateway=${1:?usage: lab/run.sh nginx, envoy or kong}
here=$(cd "$(dirname "$0")" && pwd)
cd "$here/../$gateway"
tmp=$(mktemp -d)
chmod 755 "$tmp"
export MOLTRUST_JWKS="$tmp/jwks.json"
node "$here/agent.js" jwks > "$MOLTRUST_JWKS"

finish() {
  rc=$?
  [ "$rc" = 0 ] || docker compose logs --tail 60
  docker compose down -v --timeout 2 >/dev/null 2>&1
  rm -rf "$tmp"
  exit "$rc"
}
trap finish EXIT

fail() { echo "FAILED: $*"; exit 1; }

seconds=0
call() { # name, expected status, path, further curl arguments
  local name=$1 want=$2 path=$3 got
  shift 3
  got=$(curl -sS -o /dev/null -w '%{http_code} %{time_total}' -A 'lab-agent/1.0' "$@" \
    "http://127.0.0.1:8080$path")
  seconds=${got#* }
  echo "  $name: GET $path -> ${got% *} in $seconds s"
  [ "${got% *}" = "$want" ] || fail "$name: expected $want"
}
quick() { # the last call: the limit is 50 ms, the rest is a busy runner
  awk -v s="$seconds" 'BEGIN { exit !(s < 0.5) }' || fail "took $seconds s"
}

echo "== $gateway: start"
docker compose up -d --build --quiet-pull --wait
docker compose images

echo "== three calls"
call anonymous 200 '/api/orders?customer=42'
call claimed 404 /missing/item -H 'X-Agent-DID: did:moltrust:0000000000000000'
proof=()
while IFS= read -r line; do proof+=("$line"); done < <(node "$here/agent.js" headers GET /api/orders)
call registered 200 /api/orders "${proof[@]}"

log=/tmp/ledger-status.log
[ "$gateway" != nginx ] || log=/var/log/nginx/ledger-status.log
gateway_log() { # number of lines to wait for; Envoy writes its log out every ten seconds
  for _ in $(seq 40); do
    docker compose exec -T gateway cat "$log" > "$tmp/gateway.log" || true
    [ "$(wc -l < "$tmp/gateway.log")" -lt "$1" ] || return 0
    sleep 0.5
  done
  fail "fewer than $1 lines in the gateway log"
}
gateway_log 3
docker compose exec -T ledger cat /data/ledger.ndjson > "$tmp/ledger.ndjson"

echo "== rows in the ledger"
cat "$tmp/ledger.ndjson"
echo "== lines in the gateway log"
cat "$tmp/gateway.log"
echo "== rows with status and ms from the gateway log (fill-status.sh, selected fields)"
sh "$here/../fill-status.sh" "$tmp/ledger.ndjson" "$tmp/gateway.log" > "$tmp/filled.ndjson"
jq -c '{path, status, ms, ip_net, id_level, decision, reason}' "$tmp/filled.ndjson"
echo "== counters of the service"
docker compose exec -T ledger wget -qO- http://127.0.0.1:8790/stats

jq -es 'length == 3
  and ([.[].id_level] == ["anonymous", "claimed", "moltrust"])
  and ([.[].path] == ["/api/orders", "/missing/item", "/api/orders"])
  and all(.[]; .method == "GET" and .decision == "pass" and .status == null
    and .ip_net != null and .ua == "lab-agent/1.0")
  and .[0].query_sha256 != null' "$tmp/ledger.ndjson" >/dev/null || fail 'the rows are not as expected'
jq -es '([.[].status] == [200, 404, 200]) and all(.[]; .ms != null)' \
  "$tmp/filled.ndjson" >/dev/null || fail 'status and ms were not filled'

echo "== ledger frozen: connections are accepted, nothing answers"
docker compose pause ledger
call frozen 200 /api/orders
quick
docker compose unpause ledger

echo "== ledger stopped"
docker compose stop --timeout 5 ledger
call stopped 200 /api/orders
quick

echo "== the two calls in the gateway log: no ledger_id"
gateway_log 5
tail -n 2 "$tmp/gateway.log"
tail -n 2 "$tmp/gateway.log" | jq -es 'length == 2 and all(.[]; (.ledger_id // "") == "")' \
  >/dev/null || fail 'expected two lines without ledger_id'
sh "$here/../fill-status.sh" "$tmp/ledger.ndjson" "$tmp/gateway.log" >/dev/null

if [ "$gateway" = envoy ]; then
  echo "== Envoy's own counter of calls it let through"
  docker compose exec -T gateway bash -c 'exec 3<>/dev/tcp/127.0.0.1/9901
    printf "GET /stats?filter=ext_authz.failure_mode_allowed HTTP/1.1\r\nHost: admin\r\nConnection: close\r\n\r\n" >&3
    cat <&3' > "$tmp/envoy-stats"
  grep -a 'failure_mode_allowed: 2' "$tmp/envoy-stats" || fail "Envoy's counter is not 2"
fi

echo "== $gateway: ok"
