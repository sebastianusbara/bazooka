# Checklist Live Kecil (Mainnet, Burner Wallet)

Dokumen ini untuk mengaktifkan **buy/sell otomatis mode live** dengan modal
sekecil mungkin. Eksekusi live tetap keputusan kamu; jangan jalankan kalau
belum paper trading dan belum paham risikonya.

> Bukan saran investasi. Memecoin bisa rug/honeypot dalam hitungan detik.
> Gunakan **burner wallet** berisi uang yang siap hilang 100%.

---

## 0. Yang sudah otomatis

`run` menjalankan dua irama terpisah:

- **Exit loop** tiap `loop_seconds` (default 20): harga posisi → stop loss,
  liquidity drop, time stop, TP1/TP2, trailing, stale-price exit.
- **Scan/beli** tiap `scan_interval_seconds` (default 60): discovery → hard
  filter → skor → veto LLM → gate risiko → sizing → BUY.

Mode paper tetap default. Live hanya aktif dengan **tiga syarat**:
`--live` + env `BAZOOKA_LIVE=YES` + `BAZOOKA_PRIVATE_KEY` valid.

---

## 1. Prasyarat

1. **Burner wallet baru** (jangan wallet utama). Isi SOL secukupnya untuk
   modal + gas + priority fee. Ambil profit berkala ke wallet dingin.
2. `.env` di root repo berisi `BAZOOKA_PRIVATE_KEY` dan RPC:
   - `BAZOOKA_RPC_URL=...` (disarankan Helius/QuickNode mainnet)
   - atau `HELIUS_API_KEY=...` (otomatis jadi RPC Helius)
   - `chmod 600 .env`; jangan pernah commit/log isi `.env`.
3. LLM opsional: `BAZOOKA_LLM_API_KEY` / `DEEPSEEK_API_KEY` /
   `OPENROUTER_API_KEY`. Tanpa key, LLM otomatis nonaktif (tidak error).
4. Satu proses bot per DB. Jangan menjalankan dua `run` bersamaan.

---

## 2. Config live kecil

`config.local.yaml` **tidak** auto-loaded. Buat `config.live.yaml` dari
template dan pakai `--config` **sebelum** subcommand
(`app --config config.live.yaml ...`):

```bash
cp config.live.example.yaml config.live.yaml
# review risk.* di config.live.yaml sebelum live
```

Template sudah konservatif (contoh, sesuaikan modal):

```yaml
loop_seconds: 15
scan_interval_seconds: 120      # scan lebih jarang, exit tetap 15 detik
max_candidates_per_loop: 5      # hemat kuota API + LLM

risk:
  max_trade_sol: 0.02           # contoh: ~$3-5 per trade, BUKAN 1 SOL
  risk_pct_of_wallet: 0.015     # 1.5% wallet per trade
  min_trade_sol: 0.002          # kalau wallet < ~0.15 SOL, size bisa jadi 0
  max_open_positions: 1         # satu posisi dulu
  max_entries_per_day: 3
  max_consecutive_losses: 2
  daily_loss_limit_pct: 3
  cooldown_after_loss_minutes: 1440
  stale_price_exit_minutes: 30
  slippage_bps: 250             # microcap butuh slippage lebih longgar
```

Catatan ukuran: `max_pool_share: 0.005` membatasi posisi ke 0.5% likuiditas
pool. Di token likuiditas $1k, cap-nya hanya ~$5. Cek hasil `scan` sebelum
live; kalau size selalu 0, longgarkan `min_trade_sol` / `max_pool_share`
secara sadar, jangan asal.

Saldo minimum kasar: `min_trade_sol / risk_pct_of_wallet`. Dengan template
(`0.002 / 0.015`) butuh **~0.133 SOL** hanya supaya size tidak 0, plus gas.
Wrapper `run-live.sh --check` menghitung ini otomatis dan menolak start kalau
saldo kurang. `max_priority_fee_lamports` juga harus kecil untuk trade kecil;
template memakai 500.000 lamports (0.0005 SOL), bukan 2 juta.

---

## 3. Preflight (wajib)

```bash
# 1) test offline
.venv/bin/python -m pytest tests -q

# 2) wallet + RPC + mode
.venv/bin/python -m app --config config.live.yaml wallet

# 3) analisis satu token, tanpa trading
.venv/bin/python -m app --config config.live.yaml scan <MINT> --no-llm

# 4) paper dulu (minimal 1x24 jam, lebih baik 2-4 minggu)
.venv/bin/python -m app --config config.live.yaml run
# cek hasil
.venv/bin/python -m app --config config.live.yaml positions
.venv/bin/python -m app --config config.live.yaml report
```

Jangan lanjut ke live kalau paper masih menghasilkan `LIVE`-style error,
size 0 terus, atau data filter sering `unknown`.

---

## 4. Menyalakan live (foreground dulu)

```bash
# preflight saja: cek key, RPC, saldo, dan size indikatif — TIDAK trading
scripts/run-live.sh --yes --check

# mulai live
scripts/run-live.sh --yes
```

Wrapper akan menolak start kalau: config live tidak ada, key kosong,
`BAZOOKA_LIVE` tidak di-set, file `STOP` aktif, RPC/wallet gagal, atau
`size indikatif < min_trade_sol` (saldo terlalu kecil). Untuk systemd, pakai
`deploy/bazooka-live.service` (sudah memanggil wrapper dengan `--yes`).

Alternatif manual:

```bash
BAZOOKA_LIVE=YES .venv/bin/python -m app --config config.live.yaml run --live
```

Kalau `BAZOOKA_LIVE=YES` tidak ada, bot **jatuh ke paper** dan hanya memberi
peringatan. Saat start mode live, cek log:

- `wallet live <address> saldo ... SOL` → saldo kebaca.
- `REKONSILIASI ...` → ada selisih DB vs on-chain atau token tak tercatat.
  **Stop dan cek manual** sebelum membiarkannya jalan.
- `PERINGATAN: ... posisi LIVE ... mode=paper` → ada posisi live yang tidak
  dikelola karena bot jalan paper. Segera arm live atau tutup manual.

Biarkan foreground 30–60 menit untuk siklus pertama. Setelah yakin, baru
pindah ke systemd/launchd (lihat bagian 7).

---

## 5. Kill switch dan panic

```bash
# FREEZE: loop berhenti, posisi TIDAK dijual
.venv/bin/python -m app kill

# EMERGENCY: jual semua posisi mode aktif sekarang (bypass STOP)
.venv/bin/python -m app panic            # paper
BAZOOKA_LIVE=YES .venv/bin/python -m app --config config.live.yaml panic --live

# lanjut lagi
.venv/bin/python -m app kill --off
```

Urutan aman saat darurat: `kill` dulu (hentikan loop), lalu `panic --live`
supaya tidak ada dua proses menjual posisi yang sama.

`panic` live butuh env yang sama dengan `run --live`. Kalau arming gagal, dia
menolak dan tidak mengirim transaksi.

---

## 6. Yang harus dipantau

- Log `BUY`/`SELL` + signature tx; verifikasi di Solscan.
- `LIVE sell gagal` berulang → cek saldo token on-chain, slippage, RPC.
- Posisi dengan `stale_since` terisi → harga hilang; setelah
  `stale_price_exit_minutes` bot memaksa exit. Di paper, exit stale dibukukan
  konservatif (proceeds 0) supaya tidak menutupi rug.
- `positions` / `report` tiap hari. `report` menampilkan kuota entry, streak
  loss, PnL.
- Selisih saldo wallet vs DB setelah restart = jalankan rekonsiliasi manual
  sebelum membiarkan bot beli lagi.

---

## 7. Host 24/7

Laptop yang tidur bukan 24/7. Pilihan:

- **VPS** + systemd (contoh ada di README). EnvironmentFile `.env`, jalankan
  `run --live`, `Restart=always`.
- **macOS** + `launchd` dengan `KeepAlive`, dan `caffeinate` kalau hanya tidur
  karena idle. Tutup lid tetap menidurkan mesin.

Selalu pasang kill switch dan batas harian. Jangan menambah modal karena
hasil beberapa trade pertama kebetulan hijau.

---

## 8. Batasan yang masih ada

- Exit dicek per `loop_seconds`, bukan real-time tick. Microcap bisa gap
  melewati stop loss.
- Harga dari Jupiter/DexScreener bisa telat/hilang; fallback DexScreener
  dipakai, lalu stale exit.
- Kalau proses mati tepat setelah tx beli confirmed tetapi sebelum DB insert,
  posisi on-chain tidak tercatat. Rekonsiliasi start hanya **melaporkan**,
  tidak memperbaiki otomatis. Cek wallet dan tambahkan/closing manual.
- Paper mengisi harga entry dengan slippage + fee, tetapi eksekusi live tetap
  bisa lebih buruk (MEV, likuiditas tipis, priority fee).
- Tidak ada jaminan profit. Strategi hanya membatasi kerugian dan overtrade.
