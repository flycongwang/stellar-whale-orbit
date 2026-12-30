# Stellar Whale Orbit

## Short description

Stellar Whale Orbit monitors large asset transfers across Stellar Classic and Soroban, anchors alerts in a verifiable Soroban contract, and lets treasury-funded agents buy risk reports through an x402-style API with on-chain spending limits.

## Project description

A risk team investigating a large Stellar asset transfer needs to see the Classic and Soroban activity, find the source transfer and verify the alert it received. An automated buyer also needs a way to pay for the report without the treasury's signing key.

Stellar Whale Orbit monitors both layers and identifies tracked stablecoins and real-world assets by issuer or contract ID. It links findings to the original transaction. The new Orbit Sentinel contract stores a reporter-scoped digest that reviewers can verify against the saved alert. A separate agent can pay for the report from a treasury-approved Stellar Asset Contract allowance. The contract checks the merchant, per-payment and ledger-window caps, quote expiry and nonce uniqueness before moving funds.

**Risk teams and agent operators can** investigate Classic and Soroban flows, verify the exact saved alert against the contract, and purchase structured findings through an x402-style API with an Orbit-specific Stellar settlement extension.

Mainnet monitoring works through the CLI and local dashboard. The on-chain attestation and guarded checkout are demonstrated end to end on Stellar Testnet.

**Stack** · Python, aiohttp, SQLite, Stellar SDK, Horizon, Soroban RPC, Rust and the Soroban SDK. AI enrichment and Telegram are optional.

## Reproduce on Stellar Testnet

[Public repository](https://github.com/flycongwang/stellar-whale-orbit) · [Run instructions](https://github.com/flycongwang/stellar-whale-orbit#run-the-live-judge-demo) · [Test instructions](https://github.com/flycongwang/stellar-whale-orbit#build-the-contract-and-run-tests) · [Public proof and verifier instructions](https://github.com/flycongwang/stellar-whale-orbit#verify-the-published-testnet-run)

1. Run `./scripts/demo.sh` after installing the Python dependencies. The demo uses temporary Friendbot-funded accounts.
2. Observe real Classic and Soroban transfers, an attestation and a **402 → 200** report unlock. A reused HTTP receipt returns **402**.
3. Review the additional live contract simulations. They reject a duplicate nonce, an amount above the per-payment cap, a payment beyond the ledger-window budget, an expired quote and an unexpected merchant.
4. Run `./scripts/run.sh verify evidence/testnet.json` to check the published alert attestation and guarded payment receipt against the contract.

[Orbit Sentinel contract](https://stellar.expert/explorer/testnet/contract/CDFPSVBB377PAXWHI2I4LHAIIXCG7PU6GYPABVGRKZEMM3YDY4K47EOE)

| Live Testnet evidence | Ledger | Transaction |
| --- | ---: | --- |
| Classic whale payment | 6469665 | [`b1578ce995b5…`](https://stellar.expert/explorer/testnet/tx/b1578ce995b5b0f26e2db180a4fc2d1e75ff42cc6c3f76267749d4688c14328e) |
| Soroban SAC transfer | 6469666 | [`879dbd2193ad…`](https://stellar.expert/explorer/testnet/tx/879dbd2193ad54d91653dd489b7d24853b3e5e6d3c9d0a255fda81d47403de36) |
| Orbit Sentinel deployment | 6469668 | [`ebb6497d59e5…`](https://stellar.expert/explorer/testnet/tx/ebb6497d59e5f3a60a6810481510ec9fa5e86c5ae89c0baf3762e37ba2c0002c) |
| Orbit alert attestation | 6469671 | [`8698d4560c65…`](https://stellar.expert/explorer/testnet/tx/8698d4560c6556e7d44a691cfcc27a8fbe8eb8a478c9ab31b99004d22df4cf32) |
| Guarded payment for the report | 6469672 | [`03b9c954cb6a…`](https://stellar.expert/explorer/testnet/tx/03b9c954cb6ab780026e62db6bcc4579d97712ee4229d7186d63b90710de81b1) |
