# Internal routes for wallet history (2026-12-25, ops DEFEKT-BLOCKSCOUT-403-1225)

`GET /internal/base/transactions/{address}` and `GET /internal/base/tokens/{address}`
(`app/base_history.py`) are internal-only. They are left out of the OpenAPI document,
the agent card and `llms.txt` on purpose (CLAUDE.md, discovery checklist, gate).

- **Consumer:** MoltGuard on the same host. It runs under its own account and does not
  hold the key in `BASE_RPC`.
- **Why not public:** every request costs credits at Ankr (700 per Advanced API call,
  $0.00007, https://www.ankr.com/docs/rpc-service/pricing/, read 2026-12-25). The data
  itself is public chain data.
- **How they are closed:** the peer has to be a loopback address and the request must not
  carry `X-Real-IP`, `X-Forwarded-For` or `Forwarded`, which nginx sets on what it
  forwards. Anything else gets 404. `c-base-history-readable` asks once an hour with such
  a header.
- **Limit:** any process on the host can call them, as it can call every other route on
  port 8000.
