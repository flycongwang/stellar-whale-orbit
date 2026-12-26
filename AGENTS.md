# AGENTS.md — Stellar Whale Orbit Runbook & Agent Contract

This file provides deterministic setup, verification, and tool specifications for human judges and autonomous evaluation agents.

## Quick Verification Commands (Zero Secrets Required)

```bash
# 1. Install dependencies
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Run automated unit & integration tests (offline, <2s, 14 tests)
.venv/bin/pytest -v

# 3. Run full 6-stage live Stellar Testnet E2E demo (~30s)
#    Provisions ephemeral Testnet accounts via Friendbot, submits real Classic + Soroban SAC txs,
#    detects both live via Horizon + Soroban RPC, anchors SHA-256 ManageData attestation,
#    and settles a real x402 HTTP 402 payment + verifies replay rejection.
./scripts/demo.sh

# 4. Run live Stellar Mainnet connectivity & dual-layer one-shot scan
./scripts/run.sh --network mainnet run --send-test
./scripts/run.sh --network mainnet run --once

# 5. Query the guarded natural-language AI Agent CLI
./scripts/run.sh --network mainnet agent "show tracked RWA assets"
./scripts/run.sh --network mainnet agent "check balance of GAHK7EEG2WWHVKDNT4CEQFZGKF2LGDSW2IVM4S5DP42RBW3K6BTODB4A"

# 6. Start Mission Control Web Dashboard + x402 HTTP 402 API
./scripts/run.sh --network mainnet web --host 127.0.0.1 --port 8080
```

## Repository Map

- `src/stellar_orbit/config.py` — Verified Stellar Mainnet/Testnet registries and deterministic SAC Contract ID calculation.
- `src/stellar_orbit/rpc_pool.py` — Multi-endpoint async `HorizonPool` and `SorobanPool` with cooldown failover and URL redaction.
- `src/stellar_orbit/decoders.py` — Horizon Classic/Path-Payment/LP/Clawback decoders + Soroban RPC SAC XDR decoder (`SCV_I128` and CAP-67 `SCV_MAP`).
- `src/stellar_orbit/monitor.py` — Dual-layer `StellarSentinel` with SQLite cursor recovery, `<=5` contract ID filter chunking, and per-tx consolidation.
- `src/stellar_orbit/labels.py` — Verified Stellar entity labels, Stellar Expert Directory lookup cache, deterministic intent engine, and optional Gemini/OpenAI enrichment.
- `src/stellar_orbit/responder.py` — `SpendingPolicy` guardrails + Friendbot, Classic payment, Soroban SAC `transfer`, and `ManageData` SHA-256 alert attestation.
- `src/stellar_orbit/x402.py` — HTTP 402 challenge builder (`x402Version: 1`, `stellar:testnet` / `stellar:pubnet`), Horizon finality verifier, SQLite anti-replay, and `X402BuyerClient`.
- `src/stellar_orbit/web_dashboard.py` — `aiohttp` Mission Control UI + REST API + x402-gated `GET /api/v1/intelligence/report`.
- `src/stellar_orbit/agent.py` — Guarded natural-language Stellar agent (Gemini/OpenAI or deterministic zero-key router).
- `src/stellar_orbit/mcp_server.py` — Pure-Python MCP JSON-RPC 2.0 stdio server.
- `src/stellar_orbit/telegram_bot.py` — Optional Telegram HTML alerting & interactive command bot.
- `src/stellar_orbit/demo.py` — Live Stellar Testnet 6-stage E2E proof generator.

## MCP Server Integration (`./scripts/run.sh mcp`)

Protocol: **MCP `2024-11-05` JSON-RPC 2.0 over stdio**.

Exposed tools:
1. `stellar_get_status` — Live head ledger, tracked assets, alert & x402 counters, spending caps.
2. `stellar_get_balance` — Live Horizon balances for a Stellar `G...` address.
3. `stellar_recent_whales` — Recent Horizon & Soroban SAC alerts from SQLite.
4. `stellar_tracked_assets` — Verified Stellar assets (including BENJI RWA, USDC, EURC, PYUSD) and SAC Contract IDs.
5. `stellar_watchlist_add` — Add a `G...` or `C...` entity to sensitive watchlist tracking.
6. `stellar_guarded_pay_testnet` — Policy-capped Testnet XLM payment (blocked on Mainnet by `SpendingPolicy`).

Smoke test:
```bash
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n' | ./scripts/run.sh --network mainnet mcp
```

## x402 HTTP 402 Contract

- Endpoint: `GET /api/v1/intelligence/report`
- Unpaid response: `HTTP 402 Payment Required` with JSON `accepts[0]` (`scheme: "exact"`, `network: "stellar:testnet"` or `"stellar:pubnet"`, `payTo`, `maxAmountRequired`, `amountXlm`, `memo`, `expiresAtLedger`) and `X-PAYMENT-REQUIRED` base64 header.
- Paid retry: Supply Stellar transaction hash (raw 64-hex or base64 JSON `{"txHash": "...", "memo": "..."}`) in header `X-PAYMENT`.
- Verification: Confirms transaction finality, recipient, native XLM amount, and memo via Stellar Horizon; stores `tx_hash` in SQLite `x402_payments` table to reject replays with `HTTP 402`.

## Safety & Secret Hygiene

- Never commit `.env`, `S...` Stellar secret keys, or `data/`.
- `demo.py` uses ephemeral `Keypair.random()` Testnet accounts funded by Friendbot and never writes secret keys to disk.
- `SpendingPolicy(testnet_only=True)` prevents autonomous sends on Mainnet and caps per-tx and daily XLM spend.
