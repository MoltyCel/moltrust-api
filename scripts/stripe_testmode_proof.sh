#!/usr/bin/env bash
# Stripe TEST-mode proof for ops CHECKOUT-API-1216, on a Mac or any shell.
#
#   STRIPE_TEST_SECRET_KEY=sk_test_... scripts/stripe_testmode_proof.sh [report.json]
#
# Without the variable the key is read from STRIPE_TEST_SECRET_KEY in
# ~/.moltrust_secrets. Only a test-mode key is accepted (the Python script
# refuses anything else). Builds a throwaway virtualenv, fires events with the
# Stripe CLI if it is installed (brew install stripe/stripe-cli/stripe), then
# runs scripts/stripe_testmode_proof.py. The report holds test-mode object ids
# and no customer data; nothing is printed that contains the key.
set -euo pipefail
cd "$(dirname "$0")/.."
out="${1:-$HOME/Downloads/stripe-testmode-report.json}"

if [ -z "${STRIPE_TEST_SECRET_KEY:-}" ] && [ -f "$HOME/.moltrust_secrets" ]; then
  STRIPE_TEST_SECRET_KEY="$(sed -n 's/^\(export \)\{0,1\}STRIPE_TEST_SECRET_KEY=//p' "$HOME/.moltrust_secrets" | tail -1 | tr -d "\"'")"
fi
case "${STRIPE_TEST_SECRET_KEY:-}" in
  sk_test_*|rk_test_*) export STRIPE_TEST_SECRET_KEY ;;
  *) echo "refused: no test-mode key (STRIPE_TEST_SECRET_KEY)"; exit 2 ;;
esac

venv="$(mktemp -d)/venv"
python3 -m venv "$venv"
"$venv/bin/pip" install -q -r requirements.txt httpx

since=""
if command -v stripe > /dev/null; then
  since="$(date +%s)"
  for ev in customer.subscription.trial_will_end customer.subscription.paused \
            customer.subscription.resumed customer.subscription.updated \
            customer.subscription.deleted; do
    if stripe trigger "$ev" --api-key "$STRIPE_TEST_SECRET_KEY" > /dev/null 2>&1; then
      echo "stripe trigger $ev: ok"
    else
      echo "stripe trigger $ev: no fixture or failed"
    fi
  done
else
  echo "Stripe CLI not installed: CLI events skipped, test-clock events still run"
fi

set +e
if [ -n "$since" ]; then
  "$venv/bin/python" -m scripts.stripe_testmode_proof --out "$out" --cli-since "$since" > /dev/null
else
  "$venv/bin/python" -m scripts.stripe_testmode_proof --out "$out" > /dev/null
fi
rc=$?
set -e
echo "report: $out (exit $rc)"
exit $rc
