#!/usr/bin/env bash
# Trigger Bazooka LIVE (Solana mainnet).
#
# Pemakaian:
#   scripts/run-live.sh --yes
#   scripts/run-live.sh --yes --config config.live.yaml
#   scripts/run-live.sh --yes --tests
#   BAZOOKA_LIVE_CONFIRM=YES scripts/run-live.sh   # dipakai systemd
#
# Script ini tidak mencetak private key/API key. Secret tetap di .env.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CONFIG="${BAZOOKA_CONFIG:-config.live.yaml}"
CONFIRM="${BAZOOKA_LIVE_CONFIRM:-NO}"
SKIP_PREFLIGHT=0
RUN_TESTS=0
CHECK_ONLY=0

usage() {
  cat <<'EOF'
Usage: scripts/run-live.sh --yes [opsi]

Wajib:
  --yes, -y            konfirmasi eksplisit LIVE MAINNET

Opsi:
  --config PATH        config live (default: config.live.yaml / $BAZOOKA_CONFIG)
  --skip-preflight     lewati cek wallet/RPC (tidak disarankan)
  --tests              jalankan pytest offline sebelum start
  --check              jalankan semua preflight, tapi JANGAN start live
  --help, -h           tampilkan bantuan

Contoh:
  cp config.live.example.yaml config.live.yaml   # review risk.* dulu
  scripts/run-live.sh --yes --check
  scripts/run-live.sh --yes

Kill switch : .venv/bin/python -m app kill
Emergency   : .venv/bin/python -m app panic --live
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes|-y) CONFIRM="YES"; shift ;;
    --config)
      CONFIG="${2:-}"
      if [[ -z "$CONFIG" ]]; then
        echo "--config butuh path" >&2
        exit 2
      fi
      shift 2
      ;;
    --skip-preflight) SKIP_PREFLIGHT=1; shift ;;
    --tests) RUN_TESTS=1; shift ;;
    --check) CHECK_ONLY=1; shift ;;
    --help|-h) usage; exit 0 ;;
    *)
      echo "argumen tidak dikenal: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ "$CONFIRM" != "YES" ]]; then
  echo "LIVE MAINNET butuh konfirmasi eksplisit." >&2
  echo "Jalankan: scripts/run-live.sh --yes" >&2
  exit 2
fi

PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  echo "venv tidak ditemukan: $PY" >&2
  echo "Buat dulu: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 2
fi

if [[ ! -f "$CONFIG" ]]; then
  echo "config live tidak ditemukan: $CONFIG" >&2
  echo "Buat dulu dari template, lalu review risk.* (lihat docs/live-checklist.md):" >&2
  echo "  cp config.live.example.yaml config.live.yaml" >&2
  exit 2
fi

if [[ -f "$ROOT/STOP" ]]; then
  echo "Kill switch aktif (file STOP ada) → live tidak dinyalakan." >&2
  echo "Matikan dulu: .venv/bin/python -m app kill --off" >&2
  exit 0
fi

# Arm live hanya setelah konfirmasi. --live tetap wajib di command akhir.
export BAZOOKA_MODE=live
export BAZOOKA_LIVE=YES
export PYTHONUNBUFFERED=1

echo "== preflight =="
"$PY" - "$CONFIG" "$SKIP_PREFLIGHT" <<'PY'
import sys
from app.config import load_config

cfg = load_config(sys.argv[1])
cfg.mode = "live"  # sama dengan efek --live
skip_wallet = sys.argv[2] == "1"

errors = []
if not cfg.private_key:
    errors.append("BAZOOKA_PRIVATE_KEY kosong (isi .env; jangan commit)")
if not cfg.live_armed():
    errors.append(f"env {cfg.live_confirm_env} != YES")

rpc_label = "custom/Helius" if "api.mainnet-beta.solana.com" not in cfg.rpc_url else "PUBLIK (disarankan ganti)"
print(f"config         : {sys.argv[1]}")
print(f"rpc            : {rpc_label}")
print(f"max_trade_sol  : {cfg.risk.max_trade_sol}")
print(f"risk_pct       : {cfg.risk.risk_pct_of_wallet}")
print(f"max_open/entry : {cfg.risk.max_open_positions} / {cfg.risk.max_entries_per_day} per hari")
print(f"daily loss     : {cfg.risk.daily_loss_limit_pct}%")
print(f"stop/TP1/TP2   : {cfg.risk.stop_loss_pct}% / {cfg.risk.tp1_pct}% / {cfg.risk.tp2_pct}%")
print(f"stale exit     : {cfg.risk.stale_price_exit_minutes} menit")
print(f"loop/scan      : {cfg.loop_seconds}s / {cfg.scan_interval_seconds}s")
print(f"LLM enabled    : {cfg.llm.enabled and bool(cfg.llm.api_key)}")

if not skip_wallet and cfg.private_key:
    try:
        from app.execution.jupiter_swap import JupiterSwap

        sw = JupiterSwap(cfg)
        balance = sw.sol_balance()
        size = min(cfg.risk.max_trade_sol, balance * cfg.risk.risk_pct_of_wallet)
        print(f"wallet         : {sw.pubkey}")
        print(f"saldo SOL      : {balance:.9f}")
        print(f"size indikatif : {size:.6f} SOL (min_trade_sol {cfg.risk.min_trade_sol})")
        if size < cfg.risk.min_trade_sol:
            errors.append(
                f"size {size:.6f} SOL < min_trade_sol {cfg.risk.min_trade_sol}: "
                "saldo terlalu kecil atau risk_pct terlalu rendah. "
                "Isi wallet atau sesuaikan risk.* sebelum live."
            )
        if balance <= 0.001:
            errors.append("saldo SOL terlalu kecil untuk gas/priority fee")
    except Exception as e:
        errors.append(f"gagal cek wallet/RPC: {e}")

if errors:
    for err in errors:
        print("ERROR:", err, file=sys.stderr)
    raise SystemExit(2)
print("preflight: OK")
PY

"$PY" -m compileall -q app

if [[ "$RUN_TESTS" -eq 1 ]]; then
  echo "== test offline =="
  "$PY" -m pytest tests -q
fi

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  echo "== CHECK OK (live TIDAK dijalankan) =="
  exit 0
fi

echo "== MULAI LIVE MAINNET =="
echo "kill switch : .venv/bin/python -m app kill"
echo "emergency   : .venv/bin/python -m app panic --live"
exec "$PY" -m app --config "$CONFIG" run --live
