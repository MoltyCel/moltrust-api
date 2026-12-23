#!/bin/sh
# Fill `status` and `ms` of gateway rows from the gateway's own log.
#
#   fill-status.sh ledger.ndjson ledger-status.log > filled.ndjson
#
# Joins on the row's id: `id` in the ledger, `ledger_id` in the gateway log.
# Writes a new file and leaves the ledger as it is. Rows without a line in the
# log keep null. A summary goes to standard error. Needs jq 1.6 or newer and
# holds the gateway log in memory: join day by day, not a year at once.
set -eu
[ $# = 2 ] || { echo "usage: $0 <ledger.ndjson> <gateway log>" >&2; exit 2; }

jq -cn --slurpfile log "$2" '
  def number: if . == null or . == "" then null else tonumber end;
  def times(n): if . == null then null else . * n end;
  INDEX($log[] | select((.ledger_id // "") != ""); .ledger_id) as $by
  | inputs
  | $by[.id] as $call
  | if $call == null then .
    else .status = ($call.status | number)
      | .ms = (($call.ms | number) // ($call.seconds | number | times(1000) | if . == null then . else round end))
    end
' "$1"

jq -rn --slurpfile log "$2" --slurpfile rows "$1" '
  INDEX($log[] | select((.ledger_id // "") != ""); .ledger_id) as $by
  | ([$rows[] | select($by[.id] != null)] | length) as $matched
  | ([$log[] | select((.ledger_id // "") == "")] | length) as $unasked
  | "\($rows | length) rows, \($matched) with a line in the gateway log; "
    + "\($unasked) calls passed the gateway without an answer from the ledger"
' >&2
