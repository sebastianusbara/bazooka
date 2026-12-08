# Bazooka — AI Agent Memecoin Solana via Jupiter

Agent 24/7 yang **men-screening token memecoin Solana**, menilai risiko, dan
mengeksekusi beli/jual lewat **Jupiter** (aggregator DEX Solana) ke **wallet
mainnet**. Mode **paper trading default**; live mode butuh pengaman ganda.

> ⚠️ **Ini bukan saran investasi.** Trading memecoin sangat berisiko; sebagian
> besar bot rugi karena rug pull, honeypot, slippage, MEV, dan dump dev. **Tidak
> ada AI yang bisa memprediksi harga dengan konsisten.** Bazooka adalah *mesin
> penyaring risiko + eksekusi disiplin*, bukan peramal. Pakai hanya uang yang
> siap hilang 100%, dan pakai **burner wallet**. Kamu bertanggung jawab penuh
> atas keputusan & dana.

---

## Konsep

7 lapisan (lihat diagram di chat / `engine.py`):

1. **Discovery** — Jupiter `tokens/v2/recent` + watchlist.
2. **Hard risk filter** — mint/freeze authority, LP locked, Token-2022 risks,
   konsentrasi holder, riwayat dev (serial spammer), umur, likuiditas,
   organic score, price impact, **simulasi jual balik (anti-honeypot)**.
3. **Scoring 0–100** — likuiditas, organic, holders, buy pressure, momentum,
   safety, age.
4. **LLM Analyst** (opsional, DeepSeek/OpenRouter) — **hanya boleh veto**,
   tidak bisa memaksa beli. Tidak pernah mengarang data.
5. **Risk manager** — position sizing, max posisi, cap likuiditas, daily loss
   limit, kill switch.
6. **Execution** — Jupiter quote → swap tx → sign (solders) → send → confirm →
   verifikasi.
7. **State + monitoring** — SQLite, log, laporan PnL.

**Exit**: stop loss, TP berlapis, trailing stop, time stop, invalidation
(likuiditas turun), daily loss limit.

---

## Setup

```bash
cd bazooka
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # isi secret di .env, JANGAN commit
cp config.yaml config.local.yaml   # opsional, kalau mau (atau edit langsung)
```

### LLM (opsional)
Set `BAZOOKA_LLM_API_KEY` (atau `DEEPSEEK_API_KEY` / `OPENROUTER_API_KEY`).
Default provider DeepSeek (`https://api.deepseek.com/v1`, `deepseek-chat`).
Bisa pakai OpenRouter dengan `llm.base_url`. Tanpa key, LLM otomatis nonaktif.

### Wallet (hanya untuk LIVE)
1. **Bikin wallet BURNER baru** (Phantom → tambah wallet baru), JANGAN wallet utama.
2. Export private key (base58) atau gunakan keypair solana-keygen (JSON array).
3. `BAZOOKA_PRIVATE_KEY=...` di `.env`, `chmod 600 .env`.
4. Isi sedikit SOL untuk modal + gas. Ambil profit berkala ke wallet dingin.
5. `BAZOOKA_RPC_URL=...` — pakai RPC Helius/QuickNode mainnet (RPC publik sering
   lambat/rate-limit), contoh `https://mainnet.helius-rpc.com/?api-key=...`.

Jupiter **bukan wallet**; agent menandatangani transaksi pakai keypair kamu.

---

## Pemakaian

```bash
# 1) Analisis satu token (tidak trading). Contoh token kamu:
.venv/bin/python -m app scan 9Z1w63pzoHGo3jys5qxGYCQHiqvAcdQsCTFyhP2wpump

# scan + N kandidat baru, tanpa LLM
.venv/bin/python -m app scan --recent 10 --no-llm

# ranking scan umum (advisory, TIDAK membeli) — output markdown table
.venv/bin/python -m app quick_scan --n 5 --pumpfun-only

# khusus micro-cap $5k-$15k (pump.fun + GeckoTerminal new pools)
.venv/bin/python -m app micro_scan --n 5

# 2) PAPER TRADING 24/7 (aman, tanpa uang)
.venv/bin/python -m app run

# satu siklus saja
.venv/bin/python -m app run --once

# paper test dengan durasi: data real, saldo virtual, DB sesi terpisah
.venv/bin/python -m app paper --minutes 60 --sol 1
# output akhir: cash/equity, BUY/SELL, win rate, posisi terbuka
# (tidak pernah live; saldo virtual selalu mulai dari --sol)

# 3) LIVE MAINNET (production) — pakai wrapper dengan gate
cp config.live.example.yaml config.live.yaml   # review risk.* dulu
scripts/run-live.sh --yes --check              # preflight, TIDAK trading
scripts/run-live.sh --yes                      # MULAI LIVE
# VPS: sudo cp deploy/bazooka-live.service /etc/systemd/system/

# alternatif manual (setelah config.live.yaml & env siap):
BAZOOKA_LIVE=YES .venv/bin/python -m app --config config.live.yaml run --live
# alias CLI (wrapper yang sama): .venv/bin/python -m app --config config.live.yaml live
# preflight saja               : .venv/bin/python -m app --config config.live.yaml live --check
# (tanpa BAZOOKA_LIVE=YES, --live otomatis jatuh ke PAPER)

# info wallet
.venv/bin/python -m app wallet
# posisi terbuka
.venv/bin/python -m app positions
# laporan PnL
.venv/bin/python -m app report

# KILL SWITCH
.venv/bin/python -m app kill        # bikin file STOP → bot berhenti (posisi TIDAK dijual)
.venv/bin/python -m app kill --off  # aktifkan lagi
# atau manual:  touch STOP

# EMERGENCY: jual semua posisi sekarang (bypass STOP)
.venv/bin/python -m app panic
BAZOOKA_LIVE=YES .venv/bin/python -m app --config config.live.yaml panic --live
```

`run` memisahkan dua irama: **exit posisi** tiap `loop_seconds` (stop loss,
TP, trailing, stale price) dan **scan/beli** tiap `scan_interval_seconds`
(di `config.yaml`: 60 detik; `0` = tiap loop). Jadi scan yang lambat/LLM
tidak menunda stop loss.

Untuk menyalakan live dengan modal kecil, ikuti
[`docs/live-checklist.md`](docs/live-checklist.md) — termasuk rekonsiliasi
wallet saat start, batas ukuran trade, dan prosedur panic.

### 24/7 di VPS
Jalankan dengan `systemd`, `pm2`, atau `docker`. **Laptop yang tidur ≠ 24/7.**
Contoh systemd minimal:

```ini
[Service]
WorkingDirectory=/opt/bazooka
ExecStart=/opt/bazooka/.venv/bin/python -m app run --live
EnvironmentFile=/opt/bazooka/.env
Restart=always
RestartSec=5
```

---

## Kalibrasi

Ambang di `config.yaml`. **Jangan langsung live.** Urutan disarankan
(checklist lengkap: [`docs/live-checklist.md`](docs/live-checklist.md)):

1. **Paper trading 2–4 minggu**, nilai win-rate & expectancy.
2. **Simulasi roundtrip/honeypot** (`check_roundtrip`).
3. **Mainnet modal kecil** (`max_trade_sol` kecil, `max_open_positions` kecil).
4. Pantau: slippage nyata vs estimasi, priority fee, latency, RPC failure.

---

## Playbook disiplin (built-in)

Ambang di `config.yaml` mengikuti audit on-chain 1.016 round trip (63 hari):
trade yang ditutup **<5 menit** profit, yang ditahan **>5 menit** menghabiskan
80% kerugian. Karena itu aturan exit sekarang dipaksa oleh kode, bukan mood:

| Aturan | Config | Efek |
|---|---|---|
| Stop loss keras | `stop_loss_pct: 20` | audit: SL −25% mengubah −41,7 SOL jadi +6,3 SOL |
| Time stop 5 menit | `max_hold_minutes: 5` + `time_stop_min_profit_pct: 10` | keluar kalau belum +10% dalam 5 menit |
| Jangan potong winner | `tp1_pct: 100`, `tp2_pct: 300`, `trailing_pct: 30` | TP fixed (+30/50%) justru memperburuk −22 SOL |
| Fokus | `max_open_positions: 2` | hindari spray & pray |
| Kuota harian | `max_entries_per_day: 12` | batasi overtrade (sekarang 18,8 trade/hari) |
| Rem loss beruntun | `max_consecutive_losses: 3` | 3x rugi sehari → berhenti beli hari itu |
| Anti revenge trade | `cooldown_after_loss_minutes: 1440` | beli ulang token yang kena stop cuma menang 12% |

Detail mekanisme:

- `check_exit()` urut: **stop loss → likuiditas turun → time stop → TP1/TP2 → trailing**.
  Time stop hanya menembak kalau `pnl < time_stop_min_profit_pct`, jadi posisi
  yang sudah hijau dibiarkan jalan sampai kena trailing.
- Gate entry (`can_open_new`) dicek **sebelum** discovery dan **sebelum tiap buy**,
  pakai hitungan dari DB: posisi terbuka, BUY hari ini, dan streak loss hari ini.
- Mint yang kena `stop_loss` / `time_stop` / `liquidity_drop` masuk tabel
  `mint_cooldowns` dan di-skip sampai cooldown habis. Exit karena TP tidak
  memicu cooldown.
- Semua ambang `0` = tidak dibatasi, jadi config lama tetap kompatibel.

---

## Test

```bash
.venv/bin/python -m pytest tests -q
# atau tanpa pytest:
.venv/bin/python -m unittest discover -s tests
```

---

## Struktur

```
bazooka/
  bazooka/
    config.py            # AppConfig + load config.yaml + env
    models.py            # TokenSnapshot, Decision, Position, ...
    engine.py            # loop 24/7, discovery, open/close, daily loss
    cli.py               # scan/run/wallet/positions/report/kill
    data/                # jupiter.py, dexscreener.py, rugcheck.py, snapshot.py
    screening/           # filters.py, scoring.py, evaluate.py
    llm/                 # analyst.py (DeepSeek/OpenRouter, veto-only)
    risk/                # portfolio.py (sizing + exit logic)
    execution/           # wallet.py, rpc.py, jupiter_swap.py
    storage/             # db.py (SQLite)
  tests/
  docs/live-checklist.md
  scripts/run-live.sh
  deploy/bazooka-live.service
  config.yaml
  config.live.example.yaml
  .env.example
```

---

## Catatan API (bisa berubah)

- Jupiter Swap v1: `GET /swap/v1/quote`, `POST /swap/v1/swap`
- Jupiter Price v3: `GET /price/v3?ids=...`
- Jupiter Tokens v2: `GET /tokens/v2/search`, `/tokens/v2/recent`, `/tokens/v2/tag`
- Jupiter API key opsional (`x-api-key`), pakai `lite-api` kalau kosong
- DexScreener: `GET /latest/dex/tokens/{mint}`
- RugCheck: `GET /api... /v1/tokens/{mint}/report`
- Solana RPC JSON-RPC: `getBalance`, `getTokenAccountsByOwner`, `sendTransaction`, `getSignatureStatuses`
- Signing `VersionedTransaction` pakai `solders`

Cek dokumen resmi karena versi API berubah. Rate-limit: 1 probe + 1 roundtrip +
1 price per kandidat per loop; tambah `max_candidates_per_loop` supaya tidak
habis kuota.

---

## Disclaimer ulang

Bukan saran finansial. Keuntungan tidak dijamin. Rug pull & honeypot nyata.
Tidak ada LLM yang menjamin keamanan on-chain. Selalu verifikasi di Solscan
(`https://solscan.io/token/<mint>`) dan simulasi. Jaga private key, pakai
burner, set limit, punya kill switch.
# bazooka
# bazooka
# bazooka
