# Stellar Whale Orbit

Stellar Whale Orbit helps treasury and risk teams investigate large stablecoin and real-world asset movements across Stellar Classic and Soroban. Every alert links to the original transfer. Investigators can verify a selected alert against a Soroban attestation, and automated buyers can purchase a risk report using a treasury allowance with on-chain spending limits.

Built for [Stellar Hacks: Full Orbit](https://dorahacks.io/hackathon/stellar-hacks-full-orbit/detail).

[Submission overview](SUBMISSION.md) · [Live Testnet demo](#run-the-live-judge-demo) · [On-chain proof](#verify-the-published-testnet-run)

The submission adds two on-chain features to the dual-layer monitor. Orbit Sentinel stores reporter-scoped alert attestations that reviewers can verify from the saved alert payload. The same contract lets a delegated agent buy a report on Testnet using a treasury-approved Stellar Asset Contract (SAC) allowance with merchant and spending limits.

## Run the live judge demo

Use Python 3.10 or later and an internet connection. The demo needs no API keys or prefunded wallet.

```bash
git clone https://github.com/flycongwang/stellar-whale-orbit.git
cd stellar-whale-orbit
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./scripts/demo.sh
```

On minimal Debian or Ubuntu systems, install `python3-venv`. If `pip3` is already available, use `python3 -m venv --without-pip .venv` followed by `pip3 --python .venv/bin/python install -r requirements.txt`.

The demo creates temporary Stellar Testnet accounts with Friendbot, makes a **1,500 XLM Classic payment** and a **750 XLM Soroban SAC transfer**, and detects them through Horizon and Soroban RPC respectively. It then writes the Soroban alert digest to the Orbit Sentinel contract. A separate agent pays **1 test XLM** from a treasury allowance to unlock the report (`402 → 200`). A second HTTP request with the same receipt receives `402`.

The demo uses live RPC simulation to check that the contract rejects a duplicate nonce, an amount above the per-payment cap, a payment beyond the ledger-window budget, an expired quote, and an unexpected merchant. It exits with an error if either detector misses its transfer or any required check fails. Fresh hashes and simulation results are saved to `data/testnet_proof.json`. Allow roughly one minute, depending on Friendbot and network latency.

## Verify the published Testnet run

The public proof records the December 27, 2026 Testnet run. [Orbit Sentinel contract](https://stellar.expert/explorer/testnet/contract/CDFPSVBB377PAXWHI2I4LHAIIXCG7PU6GYPABVGRKZEMM3YDY4K47EOE) · [Public proof JSON](evidence/testnet.json)

| Proof | Ledger | Testnet transaction |
| --- | ---: | --- |
| Classic whale payment | 6469665 | [`b1578ce995b5…`](https://stellar.expert/explorer/testnet/tx/b1578ce995b5b0f26e2db180a4fc2d1e75ff42cc6c3f76267749d4688c14328e) |
| Soroban SAC transfer | 6469666 | [`879dbd2193ad…`](https://stellar.expert/explorer/testnet/tx/879dbd2193ad54d91653dd489b7d24853b3e5e6d3c9d0a255fda81d47403de36) |
| Orbit Sentinel deployment | 6469668 | [`ebb6497d59e5…`](https://stellar.expert/explorer/testnet/tx/ebb6497d59e5f3a60a6810481510ec9fa5e86c5ae89c0baf3762e37ba2c0002c) |
| Orbit alert attestation | 6469671 | [`8698d4560c65…`](https://stellar.expert/explorer/testnet/tx/8698d4560c6556e7d44a691cfcc27a8fbe8eb8a478c9ab31b99004d22df4cf32) |
| Guarded payment for the report | 6469672 | [`03b9c954cb6a…`](https://stellar.expert/explorer/testnet/tx/03b9c954cb6ab780026e62db6bcc4579d97712ee4229d7186d63b90710de81b1) |

```bash
./scripts/run.sh verify evidence/testnet.json
# Verify a fresh run instead
./scripts/run.sh verify data/testnet_proof.json
```

The verifier recomputes the SHA-256 digest from the exact alert payload and compares the attestation and payment receipt to records read from the contract. A successful run lists `alert attestation` and `guarded payment receipt` under `verified`. The public proof includes the source transaction, reporter, ledger, and payment nonce, plus links to the policy and allowance transactions. Testnet resets can remove older records. Build and redeploy using the instructions below to regenerate proof if needed.

## How it works

1. **Detect and explain.** Horizon indexes Classic payments, path payments, liquidity pool activity and issuer clawbacks. Soroban RPC indexes events for tracked Stellar Asset Contracts. Asset codes are bound to issuers or SAC IDs. Rules classify flows and work without AI credentials. Gemini or an OpenAI-compatible endpoint can add context.
2. **Anchor the alert.** An authorized reporter writes a digest, asset, amount, severity, and source ledger to Soroban. Records are scoped by reporter and digest. The digest lets a reviewer detect changes to the exact saved payload. The source transfer remains separately inspectable on Stellar.
3. **Delegate budget and buy a report.** A treasury owner registers a distinct agent and authorizes the contract with a Stellar Asset Contract allowance. The contract enforces a fixed merchant, a per-payment cap, a ledger-window cap, quote expiry and nonce uniqueness. Only the owner can revoke the policy. The gateway binds the quote to a nonce and verifies the finalized transaction against the configured contract and exact quote before releasing a report once.

The paid report uses an **x402-style HTTP 402 flow with an Orbit-specific Stellar settlement extension**. The guarded flow is demonstrated on Testnet. It uses an ephemeral server quote key and SQLite redemption state, so evaluators should request and redeem a quote in the same running instance. The visible market use case is a risk analyst checking a treasury transfer and an automated buyer that can pay for the report without the treasury signing key.

## Mainnet monitor and dashboard

```bash
./scripts/run.sh --network mainnet run --once
./scripts/run.sh --network mainnet web --host 127.0.0.1 --port 8080
./scripts/run.sh --network mainnet agent "show tracked RWA assets"
./scripts/run.sh --network mainnet mcp
```

Open the dashboard at `http://127.0.0.1:8080`. Mainnet monitoring works without credentials. Set a wallet you control in `X402_PAY_TO` to enable the dashboard's Classic payment endpoint. Optional Telegram and AI settings are documented in [.env.example](.env.example). The zero-key judge demo only uses Testnet accounts. Pass `./scripts/demo.sh --classic` to try the Classic and ManageData workflow.

## Build the contract and run tests

```bash
.venv/bin/pytest -q
cargo test --locked --manifest-path contracts/orbit_sentinel/Cargo.toml

# Requires Stellar CLI 30.1+ and Rust with wasm32v1-none
rustup target add wasm32v1-none
(cd contracts/orbit_sentinel && stellar contract build --locked)
./scripts/demo.sh --wasm contracts/orbit_sentinel/target/wasm32v1-none/release/orbit_sentinel.wasm
```

The Rust SDK and dependency resolution are pinned in [Cargo.lock](contracts/orbit_sentinel/Cargo.lock). Contract tests cover delegated allowance, authorization, revocation, nonce replay, budget windows, and failed-transfer atomicity.

## Tracked Verified Stellar Assets (Mainnet)

Every issuer below is verified against `https://horizon.stellar.org/assets` and its official `stellar.toml`. Spoofed tokens sharing the same asset code from unverified issuers are automatically rejected.

| Asset | Issuer / Protocol | Category | Verified Issuer Address | Default Threshold |
| :--- | :--- | :--- | :--- | :---: |
| **XLM** | Native Stellar Lumens | Native | `native` | `250,000 XLM` |
| **USDC** | Circle (`circle.com`) | Stablecoin | `GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN` | `100,000 USDC` |
| **EURC** | Circle (`circle.com`) | Stablecoin | `GDHU6WRG4IEQXM5NZ4BMPKOXHW76MZM4Y2IEMFDVXBSDP6SJY4ITNPP2` | `100,000 EURC` |
| **PYUSD** | Paxos / PayPal (`paxos.com`) | Stablecoin | `GDQE7IXJ4HUHV6RQHIUPRJSEZE4DRS5WY577O2FY6YQ5LVWZ7JZTU2V5` | `100,000 PYUSD` |
| **BENJI** | Franklin Templeton (`franklintempleton.com`) | **RWA (US Treasury Fund)** | `GBHNGLLIE3KWGKCHIKMHJ5HVZHYIK7WTBE4QF5PLAKL4CJGSEU7HZIW5` | `100,000 BENJI` |
| **yXLM** | Ultra Capital (`ultracapital.xyz`) | Yield | `GARDNV3Q7YGT4AKSDF25LT32YSCCW4EV22Y2TV3I2PU2MMXJTEDL5T55` | `250,000 yXLM` |
| **AQUA** | Aquarius (`aqua.network`) | DeFi | `GBNZILSTVQZ4R7IKQDGHYGY2QXL5QOFJYQMXPKWRRM5PAV7Y4M67AQUA` | `5,000,000 AQUA` |

## License

[MIT](LICENSE)
