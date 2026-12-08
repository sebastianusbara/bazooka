# Bazooka

Python 3.13 package: Solana memecoin screening + trading agent on Jupiter. **Paper trading is the default; live mainnet mode is opt-in.** Docs in `README.md` are partly in Indonesian and partly stale — trust code over prose.

**Safety:** this talks to Solana **mainnet** with a real private key (`.env` here has `BAZOOKA_PRIVATE_KEY`/`HELIUS_API_KEY` set). Never print, copy, commit, or log `.env` or any secret (private key / API key); never put keys in `config.yaml`. Don't run `run --live` unless the user explicitly asks. Not financial advice — no claim of profitability.

## Commands

Use the repo venv `.venv`, run from repo root. No Makefile, no lint/format/typecheck config, no CI in repo, and not currently a git repository.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # runtime deps only
.venv/bin/python -m pytest tests -q                                  # full test suite (8 tests; offline, no network/keys)
.venv/bin/python -m pytest tests/test_filters.py::test_roburt_is_rejected -q   # single test
.venv/bin/python -m unittest discover -s tests                       # BROKEN: collects 0 tests (pytest-style functions); pytest is the real runner
```

**pytest is not in `requirements.txt`** (already installed in `.venv` here); README's `unittest` fallback does not work.

Entry point `python -m app` → `bazooka/cli.py:main`. Global `--config PATH` **must come before the subcommand** (`bazooka --config X scan ...`; `scan --config` errors). Default config `config.yaml` at repo root; relative `--config` resolves vs cwd. Subcommands:

- `scan [MINT...] [--recent N] [--no-llm]` — analyze only, never trades; needs network; exits `2` if no mint; `scan` does **not** check the kill switch.
- `recommend` / `quick_scan` — advisory discovery + ranking, **never trades**. `quick_scan` prints only a markdown table. Ranking uses `app/screening/ranking.py` edge score (flow, momentum, tradeability, safety, freshness), not the static risk score; `--pool` sets how many candidates get deep-evaluated (API budget), `--min-edge` gates, default sources `jupiter,trending`.
- `micro_scan` — same table-only output, default band $5k-$15k, profile `micro` (flow/momentum heavier, stricter top10/dev/LP), discovery via `geckoterminal` new pools + Jupiter categories, `--pumpfun-only` default on (use `--no-pumpfun-only` to disable).
- `run [--live] [--once] [--no-llm]` — paper 24/7 loop; `--once` prints JSON `{"scanned","bought","sold","kill_switch"}`; `--live` only *requests* live (see gating below).
- `wallet`, `positions`, `report`, `kill [--off]`.

Engine opens SQLite at `data/bazooka.db` (override `BAZOOKA_DB_PATH`; `CREATE TABLE IF NOT EXISTS`, created on first Engine use); `data/` dir always created on startup; `data/` + `STOP` are gitignored runtime state (`STOP` created by `kill`, not auto). `mode` selection: paper unless `mode=="live"` **and** env `BAZOOKA_LIVE=YES` (case-insensitive; env name `live_confirm_env`) **and** (with `--live` or `BAZOOKA_MODE=live`) — `--live` sets mode but can't arm without the env; armed live **requires `BAZOOKA_PRIVATE_KEY`** (else `ValueError`); RPC precedence `BAZOOKA_RPC_URL` > `HELIUS_API_KEY` (auto Helius RPC) > public mainnet `https://api.mainnet-beta.solana.com`. Without arming, `--live` prints a warning and **falls back to paper**.

## Architecture (7 layers; `ROOT` = repo root, resolved from package path, not cwd)

- `bazooka/config.py` — `AppConfig`/`FilterConfig`/`ScoreConfig`/`RiskConfig`/`LlmConfig` dataclasses; `load_config()` reads `config.yaml`, applies env overrides, **unknown keys silently dropped**; `_env` falls back to legacy **`SOLPILOT_*`** names for `BAZOOKA_*`. `.env` at `ROOT/.env` auto-loaded via python-dotenv at import time; **existing shell env wins over `.env`**; only `.env` is read (`.env.local` in `.gitignore` is NOT loaded). **`config.local.yaml` in README is not auto-loaded** — needs `--config`.
- `bazooka/engine.py` — `Engine`: discovery (watchlist + Jupiter `tokens/v2/recent`, light `liquidity>=100` prefilter, cap `max_candidates_per_loop + len(watchlist)`), `evaluate_mint`, `run_once` (kill switch → `refresh_positions` → daily-loss pause → max-open-positions → discover/evaluate → `_open_position`; `_seen_this_loop` + `db.has_open` prevent double trades), `run_forever` (`loop_seconds`, swallows per-loop errors, `KeyboardInterrupt` safe, closes db). Paper accounting in `state.paper_cash_sol`; paper applies `paper_fee_pct` + `slippage_bps`; **kill switch = file `STOP` at ROOT** (`kill_switch_file`; `kill`/`kill --off`; checked in `run_once`); daily-loss pause uses `daily_loss_limit_pct`.
- `bazooka/models.py` — `TokenSnapshot`, `Decision`(BUY|SKIP), `FilterResult`, `Score`, `Position`, `TradeResult`; `SOL_MINT`, `USDC_MINT`, `TOKEN_PROGRAM`, `TOKEN_2022_PROGRAM`; `parse_ts` (epoch s/ms + ISO8601→UTC), `safe_float`/`safe_int`; `TokenSnapshot.age_minutes`.
- `bazooka/data/` — `jupiter.py` (`lite-api.jup.ag` `jupiter_base`, `JUPITER_API_KEY`→`x-api-key`; Price v3 `/price/v3`, Tokens v2 `/tokens/v2/{search,recent}`, Swap v1 `/swap/v1/{quote,swap}`; **all network errors → `None`/`[]`, no exceptions**), `dexscreener.py`, `rugcheck.py`, `helius.py` (DAS `getAsset` etc.; only when `HELIUS_API_KEY`; adds on-chain authority verify, can't *weaken* a detected risk; `None` = unverified), `snapshot.py` (`build_snapshot` merges Jupiter+DexScreener+RugCheck[+Helius]+probe quote; `sources`; **`check_roundtrip` buy→sell-back honeypot sim; `None` loss = hard filter failure**).
- `bazooka/screening/` — `evaluate.py:evaluate_snapshot` order: **hard filters first** → **score ≥ `score.buy_threshold` (65)** → **LLM veto**. `filters.py` hard filters (mint/freeze authority revoked incl. `None`/`1111...1111`, not rugged, Token-2022 transfer-fee/permanent-delegate/non-transferable rejects, `min_liquidity_usd`, `min_age_minutes`, `max_top10_pct`, `min_holders`, `max_dev_mints`, `min_organic_score`, `max_price_impact_pct`, `max_roundtrip_loss_pct`, blocklist/launchpad); LP-locked `max_lp_unlocked_pct` is **soft**. **`reject_unknown: true` → unknown data FAILS for age/top10 and soft-fails `organic_score`; `mint_authority` `None` counts as revoked (hard `mint_authority_known` only if no data sources); `min_holders`/`dev_mints`/`price_impact`/`lp_locked` are only checked when data is present; roundtrip-unmeasurable always hard-fails.** `scoring.py` 0–100 weighted (`score.weights`), momentum penalty when >150% 1h, safety zeroed if rugged. `hard_failed` only counts `severity=="hard"`.
- `bazooka/llm/analyst.py` — OpenAI-compatible `POST {base_url}/chat/completions`, `response_format=json_object`, **veto-only**: `verdict=="skip"` + `confidence ≥ veto_confidence (0.6)` → SKIP; can never force BUY; `temperature 0`; returns `None` silently when `llm.enabled=false`, no api key, `--no-llm`, or on any error; key from env (**not yaml** convention) `BAZOOKA_LLM_API_KEY`→`DEEPSEEK_API_KEY`→`OPENROUTER_API_KEY`; default DeepSeek `https://api.deepseek.com/v1` `deepseek-chat`.
- `bazooka/risk/portfolio.py` — `position_size_sol`: `min(max_trade_sol, wallet*risk_pct_of_wallet)`, pool cap `max_pool_share * liquidity`, ≤50% cash, `<min_trade_sol`→0; `daily_loss_ok` (equity≤0→False); `check_exit` order: **stop_loss → liquidity_drop → time_stop (`max_hold_minutes`, only if tp1 not done) → tp1/tp2 (+trailing_stop sells rest; trailing after tp1 or in profit)**.
- `bazooka/execution/` — `JupiterSwap` (Jupiter quote→`build_swap` `swapTransaction`→sign→`sendTransaction`→`confirm` 60s; `buy_with_sol`/`sell_for_sol`; priority fee `max_priority_fee_lamports`; `slippage_bps`), `Rpc` (Solana JSON-RPC, `confirmed`, `maxRetries`, `getSignatureStatuses` poll; err→False), `wallet.py` `load_keypair` (base58 64B / base64 / hex / JSON-array, 32 or 64 byte; **lazy `solders` import; secret never logged**); **`solders` required only for LIVE**; `_mask_url` redacts `api-key` in `wallet` output. Paper never sends transactions. Live sell proceeds are estimated from current price; on-chain balance verification is operator's job.
- `bazooka/storage/db.py` — SQLite `DB`, tables `positions`/`trades`/`decisions`/`state`, `CREATE TABLE IF NOT EXISTS`; `positions.mode` separates `paper` vs `live`; `positions` CLI reads same mode key as engine (`live` only if armed); `realized_pnl_today`, `stats`; `close_position` sets `qty=0`.
- `bazooka/http.py` — shared `httpx` `get_json`/`post_json`, timeouts 15s/30s, `raise_for_status`, `follow_redirects` GET.
- `bazooka/__main__.py`/`cli.py` — `sys.exit(main())`; logging INFO→stderr, `httpx`/`httpcore` silenced; **`ROOT/data` mkdir'd on every startup**; `scan` output + CLI messages in **Indonesian**.

## Config notes

`config.yaml` at root: `mode`, `loop_seconds`, `max_candidates_per_loop`, `discovery_recent_limit`, `watchlist`, `probe_sol`, `paper_start_sol`, `paper_fee_pct`, `rpc_url`, `jupiter_base`, `filters.*`, `score.*`, `risk.*`, `llm.*`. All thresholds are examples ("wajib kalibrasi"); **nothing is safe-by-default**. Env overrides beyond above: `BAZOOKA_MODE`, `BAZOOKA_DB_PATH`. External services hit per candidate per loop (rate-limit noted in README): Jupiter search+quote probe+roundtrip+price, DexScreener, RugCheck, optional Helius, optional LLM — keep `max_candidates_per_loop` small. **No network needed for tests.**

## Style

`from __future__ import annotations`, `list[str]`/`X | None`, dataclasses, `Optional`; `logging` (`bazooka.*`) in library modules; `cli.py` prints user output; user output **Indonesian**; docstrings/comments often Indonesian; keep 4-space, match surrounding code; no formatter/linter config. Burner-wallet + mainnet ops convention (`chmod 600 .env`); never log secrets.
