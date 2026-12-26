# Stellar Whale Orbit

**Autonomous AI Whale Intelligence, Dual-Layer Horizon + Soroban SAC Sentinel, Verifiable On-Chain Attestation Agent & x402 Pay-Per-Insight API for Stellar**

Built for **Stellar Hacks: Full Orbit** — zero API keys required to clone and run live against **Stellar Testnet** and **Stellar Mainnet**.

---

## Live On-Chain Evidence (Stellar Testnet)

Every transaction below was executed live by `./scripts/demo.sh` on **Stellar Testnet (`stellar:testnet`)** using public Horizon (`https://horizon-testnet.stellar.org`) and Soroban RPC (`https://soroban-testnet.stellar.org`):

| Stage | On-Chain Action | Ledger | Contract / Key | Verified Stellar Expert Proof |
| :--- | :--- | :---: | :--- | :--- |
| **1. Classic Whale Payment** | 1,500 XLM transfer (detected live by Horizon Sentinel) | `#6448769` | Native XLM | [`3d12d1f9...466f1057`](https://stellar.expert/explorer/testnet/tx/3d12d1f912362ef1e3b5e689b0bda5e229e184c575789a9108ac8687466f1057) |
| **2. Soroban SAC Transfer** | 750 XLM invoked via Soroban `transfer(from, to, i128)` (detected live via Soroban RPC `getEvents` XDR) | `#6448770` | [`CDLZFC3S...HHGCYSC`](https://stellar.expert/explorer/testnet/contract/CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC) | [`57a86bd3...24fc7ffb2`](https://stellar.expert/explorer/testnet/tx/57a86bd387d5327f7356a660b91de7826cc78876b37986a6b610ef724fc7ffb2) |
| **3. On-Chain Alert Attestation** | Tamper-evident SHA-256 alert digest anchored via `ManageData` (`orbit_dbd4f2b79390`) | `#6448772` | `dbd4f2b793906eec...` | [`56941b9b...17b69ae`](https://stellar.expert/explorer/testnet/tx/56941b9bb54034607ffc36ed848894493bbc88000757f68cd61fe4bce17b69ae) |
| **4. x402 HTTP 402 Settlement** | 1.0 XLM machine-to-machine payment (`memo: x402-01bb832c80af`) unlocking `/api/v1/intelligence/report` (replay rejected with HTTP 402) | `#6448773` | `stellar:testnet` x402 | [`316a1e72...20b0928`](https://stellar.expert/explorer/testnet/tx/316a1e727d7187f9c99ca89224f94b8b08191db6c9720d68780df5d9520b0928) |

**Active Stellar Asset Contract (SAC) IDs Indexed:**
- Testnet Native XLM SAC: `CDLZFC3SYJYDZT7K67VZ75HPJVIEUVNIXF47ZG2FB2RMQQVU2HHGCYSC`
- Testnet Circle USDC SAC: `CBIELTK6YBZJU5UP2WWQEUCYKLPU6AUNZ2BQ4WWFEIE3USCIHMXQDAMA`
- Mainnet Native XLM SAC: `CAS3J7GYLGXMF6TDJBBYYSE3HQ6BBSMLNUQ34T6TZMYMW2EVH34XOWMA`
- Mainnet Circle USDC SAC: `CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75`
- Mainnet Franklin Templeton BENJI (RWA) SAC: `CCDSDPD7FXB74PFB2SYCHGQRWLXQRYRTQSPCVSRJ7FAOLOUGWEYAXQ7A`
- Mainnet Circle EURC SAC: `CDTKPWPLOURQA2SGTKTUQOWRCBZEORB4BWBOMJ3D3ZTQQSGE5F6JBQLV`
- Mainnet Paxos PYUSD SAC: `CCCRWH6Q3FNP3I2I57BDLM5AFAT7O6OF6GKQOC6SSJNDAVRZ57SPHGU2`

---

## Why Stellar Whale Orbit?

Stellar's 2026 ecosystem spans **Classic Horizon payments, regulated Real-World Assets (RWAs like Franklin Templeton's $1B+ BENJI fund), Soroban smart contracts (Protocol 22/23 SAC events), and autonomous AI agent payments (x402 + MCP)**. Monitoring only Classic payments misses Soroban DeFi flows; monitoring asset codes without strict issuer validation falls prey to spoofed Stellar assets.

**Stellar Whale Orbit** brings all of these together in one open-source, production-engineered Python service:

1. **Dual-Layer Stellar Sentinel (Horizon + Soroban RPC)**
   - **Horizon Ledger Indexer**: Tracks Classic `payment`, `create_account`, DEX `path_payment_strict_send/receive`, native AMM `liquidity_pool_deposit/withdraw`, and regulated-asset `clawback` risk operations. Strictly verifies `(asset_code, asset_issuer)` to ignore spoofed tokens.
   - **Soroban RPC `getEvents` XDR Decoder**: Indexes SEP-41 / Stellar Asset Contract (SAC) `transfer`, `mint`, `burn`, and `clawback` events across verified SAC Contract IDs (auto-chunking into `<=5` contract IDs per RPC filter), decoding both `SCV_I128` and CAP-67 muxed `SCV_MAP({amount: i128, to_muxed_id: u64})` payloads.
   - **Production Reliability**: SQLite WAL crash-safe ledger cursors, `MAX_CATCHUP_LEDGERS` protection, per-transaction cross-layer consolidation, idempotent alert deduplication, and multi-endpoint Horizon/Soroban RPC failover pools.
2. **Stellar-Native Entity Labeling & AI Flow-Intent Engine**
   - Built-in verified directory (Circle USDC/EURC/CCTP, Franklin Templeton BENJI, Paxos PYUSD, Binance, Coinbase, Kraken, Bitstamp, Bybit, Upbit, SoroSwap, Blend, Aquarius, AllBridge) + cached live lookups via the **Stellar Expert Public Directory API**.
   - Deterministic flow-intent & severity classification (`CRITICAL` / `HIGH` / `MEDIUM` / `INFO`) runs free with zero keys, with optional **Google Gemini** (`GEMINI_API_KEY`) or **OpenAI-compatible** LLM enrichment.
3. **Autonomous On-Chain Alert Attestations (`ManageData`)**
   - Anchors a canonical SHA-256 digest of high-severity whale alerts onto Stellar using `ManageData` (`orbit_<prefix> -> 32-byte SHA-256`), giving institutional users and downstream agents an immutable, independently verifiable audit trail.
4. **x402 HTTP 402 Pay-Per-Insight API (`GET /api/v1/intelligence/report`)**
   - Turns real-time whale intelligence into a machine-payable **x402** endpoint: unpaid requests receive `HTTP 402 Payment Required` with a CAIP-2 Stellar challenge (`stellar:testnet` / `stellar:pubnet`, recipient, exact stroops, memo, ledger expiry).
   - Verifies finality, recipient, amount, and memo live on Horizon, enforces **SQLite anti-replay** so a transaction hash can never be redeemed twice, and returns the structured risk report (`HTTP 200 OK`).
5. **Guarded AI Agent CLI, MCP Stdio Server & Mission Control Web UI + Optional Telegram Bot**
   - **Spending Guardrail Policy** (`SpendingPolicy`) enforces per-tx XLM caps, UTC daily spend caps, destination allowlists, and `testnet_only=True` safety for autonomous payments.
   - Built-in **Orbital Mission Control Web Dashboard** (`http://127.0.0.1:8080`), **MCP JSON-RPC 2.0 stdio server** (`stellar-orbit mcp`), and full interactive **Telegram Bot** (`/status`, `/add`, `/del`, `/list`, `/threshold`, `/balance`, `/recent`, `/pause`, `/resume`, `/test`).

---

## Architecture

```mermaid
flowchart LR
    H["Stellar Horizon\n(Classic Payments, Path Swaps,\nAMM LPs, Issuer Clawbacks)"] --> S["Dual-Layer Stellar Sentinel\n(Failover RPC Pools + Consolidation)"]
    SR["Soroban RPC getEvents\n(CAP-46 / CAP-67 SAC XDR:\nUSDC, EURC, PYUSD, BENJI, XLM)"] --> S
    S --> I["Entity Directory + AI Analyzer\n(Stellar Expert Cache + Rules + Optional Gemini/LLM)"]
    I --> DB[("SQLite WAL Store\nCursors · Dedup · Watchlist\nAttestations · x402 Anti-Replay")]
    I --> WEB["Mission Control Web UI\n& x402 HTTP 402 API"]
    I --> TG["Optional Telegram Bot\n(HTML Alerts & Commands)"]
    I --> ATT["Autonomous Responder\n(ManageData SHA-256 Attestation\n+ Guarded SpendingPolicy)"]
    DB --> AGENT["Natural-Language AI Agent\n& MCP JSON-RPC Stdio Server"]
    AGENT -->|"Settles x402 / Guarded Testnet Tx"| H
    ATT -->|"Anchors Proof / SAC Transfer"| SR
```

---

## How to Run

**Zero API keys or pre-funded wallets are required.** Python 3.10+ is the only prerequisite.

### 1. Clone & Install

```bash
git clone https://github.com/flycongwang/stellar-whale-orbit.git
cd stellar-whale-orbit

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

*(On minimal Debian/Ubuntu hosts without `python3-venv` ensurepip, run `python3 -m venv --without-pip .venv && pip3 --python .venv/bin/python install -r requirements.txt`.)*

### 2. One-Command Live Stellar Testnet End-to-End Demo (Recommended for Judges)

Automatically provisions ephemeral Testnet accounts via Friendbot, executes a real Classic whale payment + real Soroban Native XLM SAC smart contract `transfer`, detects both live via Horizon + Soroban RPC, anchors a SHA-256 `ManageData` attestation on Testnet, and completes a live **x402 HTTP 402 -> paid HTTP 200 -> replay rejected** cycle (~30 seconds):

```bash
./scripts/demo.sh
```

A full JSON proof artifact with all generated Testnet transaction hashes and Stellar Expert links is written to `data/testnet_proof.json` (git-ignored).

### 3. Live Stellar Mainnet Dual-Layer Scan (Zero Config)

Inspect real live Stellar Mainnet Horizon ledgers and Soroban RPC SAC contract events (XLM, Circle USDC/EURC, Paxos PYUSD, Franklin Templeton BENJI RWA, yXLM, AQUA):

```bash
# Verify Horizon + Soroban RPC Mainnet connectivity
./scripts/run.sh --network mainnet run --send-test

# Run a single live dual-layer Mainnet scan
./scripts/run.sh --network mainnet run --once
```

### 4. Launch Orbital Mission Control Web Dashboard + x402 API

Starts the continuous dual-layer monitor alongside the dark-mode Mission Control UI and live `GET /api/v1/intelligence/report` x402 endpoint:

```bash
./scripts/run.sh --network mainnet web --host 127.0.0.1 --port 8080
# Open http://127.0.0.1:8080 in your browser
```

Test the live x402 HTTP 402 challenge directly from curl:

```bash
curl -i http://127.0.0.1:8080/api/v1/intelligence/report
# Returns HTTP/1.1 402 Payment Required + X-PAYMENT-REQUIRED header & Stellar JSON challenge
```

### 5. Natural-Language AI Agent & MCP Server

```bash
# Query live Stellar Mainnet account balances via natural language (zero API keys required)
./scripts/run.sh --network mainnet agent "check balance of GAHK7EEG2WWHVKDNT4CEQFZGKF2LGDSW2IVM4S5DP42RBW3K6BTODB4A"

# List verified RWA / stablecoin assets and their Soroban SAC contract IDs
./scripts/run.sh --network mainnet agent "show tracked RWA assets"

# Start the Model Context Protocol (MCP) JSON-RPC 2.0 stdio server
./scripts/run.sh --network mainnet mcp
```

### 6. Run the Automated Test Suite

```bash
.venv/bin/pytest -v
```

All 14 unit and integration tests cover spoofed-issuer rejection, BENJI RWA sensitivity, DEX path payments, issuer clawbacks, Soroban SAC XDR (`SCV_I128` + CAP-67 `SCV_MAP`), SQLite WAL dedup & anti-replay, `SpendingPolicy` guardrails, live aiohttp x402 HTTP 402 -> 200 -> replay rejection, Telegram commands, and MCP JSON-RPC handling.

### 7. Optional: Enable Gemini / OpenAI AI Enrichment & Telegram Bot

```bash
cp .env.example .env
# Edit .env to add optional GEMINI_API_KEY (or LLM_API_BASE + LLM_API_KEY) and/or TG_BOT_TOKEN + TG_CHAT_ID
./scripts/start.sh web    # Background daemon with PID + log file
./scripts/stop.sh         # Graceful shutdown
```

> **Security Note:** Never commit `.env`, private keys (`S...`), or `data/*.db` to version control. All of them are excluded in `.gitignore`.

---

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

---

## Project Status & Transparency

- **100% Live on Stellar Testnet & Mainnet (No Mocked Chain Data):** Horizon ledger indexing, Soroban RPC `getEvents` SAC XDR decoding, Friendbot provisioning, Classic & Soroban SAC Testnet transactions, `ManageData` SHA-256 attestations, Stellar Expert directory enrichment, and x402 on-chain payment verification all execute live against Stellar networks.
- **Zero-Key Fallbacks:** When `GEMINI_API_KEY` / `LLM_API_KEY` are omitted, the deterministic Stellar flow-intent engine and natural-language tool router handle analysis and agent commands locally with zero external API keys. When `TG_BOT_TOKEN` is omitted, alerts flow to console, SQLite, and the Web Mission Control UI seamlessly.
- **Safety Boundaries:** Autonomous agent spending (`pay_xlm_testnet`, `buy_x402_report`) is strictly gated to `testnet` by `SpendingPolicy(testnet_only=True)` with per-transaction and daily XLM caps.

See [`AGENTS.md`](AGENTS.md) for a concise command and tool contract reference for human judges and automated evaluation agents.

---

## License

MIT License — see [`LICENSE`](LICENSE).
