# Stellar Whale Orbit evaluation runbook

## Verify the entry

Python 3.10+ is required. The offline tests need no credentials. The live demo uses public Stellar Testnet RPC and Friendbot.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pytest -q
./scripts/demo.sh
./scripts/run.sh verify evidence/testnet.json
```

The demo uses the deployed Orbit Sentinel contract in `evidence/testnet.json`. It saves fresh proof to `data/testnet_proof.json`, which is ignored by Git. Pass `--classic` for the Classic transfer and ManageData path or `--wasm PATH` to deploy a fresh contract. See the README for Rust build and test instructions.

## Entry points

- `src/stellar_orbit/monitor.py` indexes Classic Horizon operations and Soroban SAC events and persists checkpoints in SQLite.
- `src/stellar_orbit/x402.py` handles the Classic and Orbit-specific HTTP 402 payment flows. Guarded settlement verifies a finalized `pay_x402_guarded` invocation and binds the returned receipt to the exact quote before redeeming its transaction hash.
- `contracts/orbit_sentinel/src/lib.rs` stores reporter-scoped attestations and executes payments from an owner-granted SAC allowance.
- `src/stellar_orbit/evidence.py` recomputes the published alert digest and verifies the contract's attestation and receipt.
- `./scripts/run.sh --network mainnet run --once` scans the live Mainnet.
- `./scripts/run.sh --network mainnet web --host 127.0.0.1 --port 8080` serves the local dashboard.
- `./scripts/run.sh --network mainnet mcp` serves status, balances, tracked assets, recent alerts, watchlist updates, on-chain Testnet proof verification, and a guarded Testnet-only payment tool over MCP stdio.

## Secret hygiene

Publish contract IDs, public account addresses and transaction hashes as evidence. Keep `.env`, wallet seeds and runtime databases out of Git. The demo holds ephemeral Testnet signing keys in memory only.

## MCP and HTTP verification

MCP uses JSON-RPC 2.0 over stdio. Inspect the available tool schemas with:

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' | ./scripts/run.sh --network mainnet mcp
```

`GET /api/v1/intelligence/report` returns an HTTP 402 quote when the server has a recipient configured. The guarded quote includes `settlementContract`, `nonce` and `expiresAtLedger`. Present the finalized transaction hash in `X-PAYMENT`, the original memo in `X-PAYMENT-MEMO`, and the quote deadline in `X-ORBIT-EXPIRES`. The Classic endpoint verifies a native XLM payment through Horizon.
