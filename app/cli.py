from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from .config import ROOT, load_config
from .engine import Engine
from .models import utcnow

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
log = logging.getLogger("bazooka.cli")


def _print_decision(d) -> None:
    print("=" * 72)
    print(f"{d.action}  {d.symbol or '?'}  ({d.mint})")
    print(f"skor: {d.score:.0f}")
    print("alasan:")
    for r in d.reasons:
        print(f"  - {r}")
    print("filter:")
    for f in d.filters:
        mark = "✓" if f.passed else "✗"
        print(f"  {mark} {f.name}: {f.reason}")
    if d.llm:
        print("LLM:", json.dumps(d.llm, ensure_ascii=False))
    s = d.snapshot
    print(f"data: price=${s.price_usd:.8f} liq=${s.liquidity_usd:,.0f} mcap=${s.mcap_usd:,.0f} "
          f"holders={s.holder_count} top10={s.top10_pct} organic={s.organic_score}/{s.organic_label} "
          f"dev_mints={s.dev_mints} age={s.age_minutes} src={s.sources}")


def cmd_scan(args) -> int:
    cfg = load_config(args.config)
    eng = Engine(cfg)
    try:
        mints = args.mint or []
        if args.recent:
            mints = mints + [m for m in eng.discover() if m not in mints]
        if not mints:
            print("Beri minimal satu mint, atau pakai --recent N.", file=sys.stderr)
            return 2
        for mint in mints:
            d = eng.evaluate_mint(mint, use_llm=not args.no_llm)
            _print_decision(d)
        return 0
    finally:
        eng.db.close()


def cmd_run(args) -> int:
    cfg = load_config(args.config)
    if args.live:
        cfg.mode = "live"
    if cfg.mode == "live" and cfg.live_armed() and not cfg.private_key:
        print("BAZOOKA_PRIVATE_KEY belum diset → live tidak bisa jalan. Mode paper tetap aman.",
              file=sys.stderr)
        return 2
    eng = Engine(cfg)
    try:
        if args.live and not cfg.live_armed():
            print(
                "LIVE TRADING BELUM AKTIF → jalan PAPER.\n"
                "Syarat live mode:\n"
                "  1) --live\n"
                f"  2) env {cfg.live_confirm_env}=YES\n"
                "  3) BAZOOKA_PRIVATE_KEY diset (burner wallet)\n"
                "  4) BAZOOKA_RPC_URL (RPC mainnet, disarankan Helius)\n"
                "Pastikan kamu paham risiko rug/honeypot. Tanpa syarat, jalan mode PAPER.",
                file=sys.stderr,
            )
            # lanjut paper
        if args.once:
            s = eng.run_once(use_llm=not args.no_llm)
            print(json.dumps(s, ensure_ascii=False))
            eng.db.close()
            return 0
        eng.run_forever(use_llm=not args.no_llm)
        return 0
    finally:
        pass


def _print_paper_summary(eng: Engine) -> None:
    """Ringkasan akhir sesi paper (dibaca dari DB sesi, bukan dari harga entry)."""
    mode = "paper"
    cash_sol = eng.wallet_sol()
    prices, sol_price = eng._load_prices()
    open_positions = eng.db.open_positions(mode)
    open_value_usd = 0.0
    for p in open_positions:
        price = float((prices.get(p.mint) or {}).get("usdPrice") or 0.0) or p.entry_price_usd
        open_value_usd += p.qty * price
    equity_usd = cash_sol * sol_price + open_value_usd
    stats = eng.db.stats(mode)
    buys = eng.db.conn.execute(
        "SELECT COUNT(*) c FROM trades WHERE side='BUY' AND mode=?", (mode,)
    ).fetchone()["c"]
    sells = eng.db.conn.execute(
        "SELECT COUNT(*) c FROM trades WHERE side='SELL' AND mode=?", (mode,)
    ).fetchone()["c"]
    decisions = eng.db.conn.execute("SELECT COUNT(*) c FROM decisions").fetchone()["c"]

    print("\n=== HASIL PAPER TEST ===")
    print(f"cash            : {cash_sol:.6f} SOL")
    print(f"nilai posisi    : ${open_value_usd:,.2f}")
    print(f"equity          : {equity_usd:,.2f} USD (~{equity_usd / sol_price:.6f} SOL)" if sol_price > 0
          else f"equity          : ${equity_usd:,.2f}")
    print(f"evaluasi        : {decisions} mint")
    print(f"trade           : {buys} BUY / {sells} SELL")
    win_rate = f"{stats['win_rate']}%" if stats["win_rate"] is not None else "-"
    print(f"posisi tertutup : {stats['closed_positions']} (win rate {win_rate}, "
          f"pnl ${stats['total_pnl_usd']:,.2f})")
    if open_positions:
        print("posisi terbuka:")
        for p in open_positions:
            price = float((prices.get(p.mint) or {}).get("usdPrice") or 0.0) or p.entry_price_usd
            upnl = p.qty * price - p.cost_usd
            print(f"  {p.symbol or '?':12s} {p.mint} qty={p.qty:.2f} "
                  f"entry=${p.entry_price_usd:.8f} now=${price:.8f} upnl=${upnl:,.2f}")
    print("Catatan: paper memakai harga real, tetapi eksekusi & fee disimulasikan. "
          "Hasil 1 jam tidak membuktikan profitabilitas.")


def cmd_paper(args) -> int:
    """Paper trading dengan data real + saldo virtual, berhenti otomatis.

    Mode paper dipaksa di sini: command ini tidak boleh menjadi live walau
    config/env kebetulan diset live. DB sesi dipisah supaya saldo virtual
    selalu mulai bersih dan tidak mencampur state paper 24/7.
    """
    cfg = load_config(args.config)
    cfg.mode = "paper"
    cfg.paper_start_sol = max(0.0, float(args.sol))
    if args.db:
        cfg.db_path = args.db
    else:
        stamp = utcnow().strftime("%Y%m%d-%H%M%S")
        cfg.db_path = f"data/paper-{stamp}.db"
    minutes = max(0.1, float(args.minutes))
    eng = Engine(cfg)
    try:
        print("PAPER TEST — data real, saldo virtual, TANPA transaksi on-chain")
        print(f"  mode      : paper (dipaksa; tidak mungkin live dari command ini)")
        print(f"  saldo     : {cfg.paper_start_sol:.4f} SOL")
        print(f"  durasi    : {minutes:.1f} menit")
        print(f"  db sesi   : {cfg.db_full_path()}")
        print(f"  stop file : {cfg.kill_switch_path()}")
        if eng.kill_switch_active():
            print("  PERINGATAN: STOP aktif → loop tidak akan trading.", file=sys.stderr)
        eng.run_forever(use_llm=not args.no_llm, duration_seconds=minutes * 60,
                        close_db=False)
        _print_paper_summary(eng)
        return 0
    finally:
        eng.db.close()


def _mask_url(url: str) -> str:
    import re
    return re.sub(r"(api-key=)[^&]+", r"\1<redacted>", url)


def cmd_wallet(args) -> int:
    cfg = load_config(args.config)
    if not cfg.private_key:
        print("BAZOOKA_PRIVATE_KEY belum diset.", file=sys.stderr)
        return 1
    from .execution.jupiter_swap import JupiterSwap

    sw = JupiterSwap(cfg)
    print("address:", sw.pubkey)
    print("SOL balance:", round(sw.sol_balance(), 9))
    print("RPC:", _mask_url(cfg.rpc_url))
    print("mode:", "live-armed" if cfg.live_armed() else ("live (belum armed→paper)" if cfg.is_live() else "paper"))
    return 0


def cmd_positions(args) -> int:
    cfg = load_config(args.config)
    mode = "live" if cfg.live_armed() else "paper"
    eng = Engine(cfg)
    try:
        rows = eng.db.open_positions(mode)
        if not rows:
            print("(tidak ada posisi terbuka)")
        for p in rows:
            print(f"{p.symbol:12s} {p.mint} entry=${p.entry_price_usd:.8f} qty={p.qty:.2f} "
                  f"cost=${p.cost_usd:.2f} high=${p.high_water_usd:.8f} tp1={p.tp1_done} tp2={p.tp2_done} pnl=${p.pnl_usd or 0:.2f}")
        return 0
    finally:
        eng.db.close()


def cmd_report(args) -> int:
    cfg = load_config(args.config)
    mode = "live" if cfg.live_armed() else "paper"
    eng = Engine(cfg)
    try:
        stats = eng.db.stats(mode)
        cash = eng.wallet_sol()
        sol_price = eng.sol_price_usd()
        today = utcnow().strftime("%Y-%m-%d")
        entries = eng.db.entries_today(mode, today)
        quota = eng.cfg.risk.max_entries_per_day
        streak = eng.db.consecutive_losses_today(mode, today)
        print(f"mode: {mode}")
        print(f"cash: {cash:.6f} SOL (~${cash * sol_price:,.2f})")
        print(f"SOL price: ${sol_price:,.2f}")
        print(f"entry hari ini: {entries}/{quota if quota > 0 else '∞'}")
        print(f"loss beruntun hari ini: {streak}/{eng.cfg.risk.max_consecutive_losses or '∞'}")
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0
    finally:
        eng.db.close()


def cmd_discover(args) -> int:
    from .discovery import discover_lowcap, is_bonded

    cfg = load_config(args.config)
    cands = discover_lowcap(
        cfg,
        min_mcap=args.min_mcap,
        max_mcap=args.max_mcap,
        limit=args.limit,
        sources=tuple(args.sources.split(",")) if args.sources else ("jupiter",),
        include_bonded=args.include_bonded,
    )
    if not cands:
        print("(tidak ada kandidat dalam range; coba longgarkan --min-mcap/--max-mcap atau --sources)")
        return 0
    for c in cands:
        print("-" * 72)
        print(f"{c.symbol or '?'}  {c.mint}")
        print(f"  source={c.source} launchpad={c.launchpad or '-'} dex={c.dex_id or '-'} bonded={c.bonded}")
        print(f"  mcap=${c.mcap_usd:,.0f} liq=${c.liquidity_usd:,.0f} age={c.age_minutes}")
        if c.notes:
            print("  notes:", "; ".join(c.notes))
        print(f"  {c.url}")
    print(f"\n{len(cands)} kandidat. INI BUKAN rekomendasi beli; Bazooka tetap menyaring risiko.")
    return 0


def _recommend_scan(args, profile: str = "general"):
    """Discovery + evaluasi + ranking yang dipakai bersama recommend/quick_scan/micro_scan."""
    from .discovery import discover_lowcap
    from .models import is_mayhem, is_pumpfun, launchpad_excluded
    from .screening.ranking import candidate_pre_score, edge_score

    cfg = load_config(args.config)
    cfg.filters.min_mcap_usd = args.min_mcap
    eng = Engine(cfg)
    try:
        sources = tuple(args.sources.split(",")) if args.sources else ("jupiter", "trending")
        pool = max(1, int(getattr(args, "pool", 15) or 15))
        # Untuk micro, discovery floor diturunkan (mis. $3k) supaya token yang
        # hampir masuk band $5k-$15k tetap dievaluasi; post-filter tetap
        # menegakkan min_mcap/max_mcap yang diminta.
        discovery_min = args.min_mcap
        if profile == "micro":
            discovery_min = max(1000.0, args.min_mcap * 0.6)
        discovery_limit = 500 if profile == "micro" else max(pool * 6, args.n * 10, 60)
        cands = discover_lowcap(
            cfg, min_mcap=discovery_min, max_mcap=args.max_mcap,
            limit=discovery_limit, sources=sources,
            include_bonded=args.include_bonded, require_known_mcap=True,
            pumpfun_only=args.pumpfun_only,
        )
        # Pre-rank murah dari metadata discovery: hanya pool teratas yang
        # di-deep-eval (snapshot + 2 quote), supaya kuota API tidak habis ke
        # token tanpa flow/likuiditas.
        if profile == "micro":
            in_band = [c for c in cands if args.min_mcap <= (c.mcap_usd or 0.0) <= args.max_mcap]
            near_band = [c for c in cands if (c.mcap_usd or 0.0) < args.min_mcap]
            in_band.sort(key=lambda c: candidate_pre_score(c, profile), reverse=True)
            near_band.sort(key=lambda c: candidate_pre_score(c, profile), reverse=True)
            cands = in_band + near_band
        else:
            cands.sort(key=lambda c: candidate_pre_score(c, profile), reverse=True)
        chosen = cands[:pool]
        cand_by_mint = {c.mint: c for c in chosen}
        mints = list(dict.fromkeys([c.mint for c in chosen] + list(args.mint or [])))
        # fallback: kalau discovery kosong, pakai engine discover
        if not mints:
            mints = eng.discover()

        results = []
        for mint in mints:
            if eng.db.has_open(eng.mode, mint):
                continue
            try:
                d = eng.evaluate_mint(mint, use_llm=not args.no_llm)
            except Exception as e:
                log.warning("evaluasi %s gagal: %s", mint, e)
                continue
            # Lengkapi field yang tidak tersedia dari Jupiter/DexScreener dengan
            # metadata discovery (penting untuk token micro yang belum terindeks).
            c = cand_by_mint.get(mint)
            if c is not None:
                from datetime import timedelta
                from .models import utcnow

                s = d.snapshot
                if not s.mcap_usd and c.mcap_usd:
                    s.mcap_usd = c.mcap_usd
                if not s.liquidity_usd and c.liquidity_usd:
                    s.liquidity_usd = c.liquidity_usd
                if not s.launchpad and c.launchpad:
                    s.launchpad = c.launchpad
                if s.total_supply is None and c.total_supply is not None:
                    s.total_supply = c.total_supply
                if s.created_at is None and c.age_minutes is not None:
                    s.created_at = utcnow() - timedelta(minutes=float(c.age_minutes))
            hard_fails = len([f for f in d.filters if not f.passed and f.severity == "hard"])
            edge = edge_score(
                d.snapshot, cfg.risk,
                max_roundtrip_loss_pct=cfg.filters.max_roundtrip_loss_pct,
                max_price_impact_pct=cfg.filters.max_price_impact_pct,
                hard_fail_count=hard_fails,
                profile=profile,
            )
            d.edge = edge.score
            d.edge_notes = ([f"VETO: {v}" for v in edge.vetoes] + edge.notes)[:6]
            results.append(d)

        # exclude launchpad (mis. Dynamic BC / Meteora DBC) — total dikeluarkan, tidak cuma SKIP
        excl = list(getattr(cfg.filters, "excluded_launchpads", []) or [])
        total_evaluated = len(results)
        results = [d for d in results if not launchpad_excluded(d.snapshot.launchpad, excl)]
        results = [d for d in results if (d.snapshot.mcap_usd or 0.0) >= args.min_mcap]
        if getattr(args, "max_mcap", 0) and args.max_mcap > 0:
            results = [d for d in results if (d.snapshot.mcap_usd or 0.0) <= args.max_mcap]
        min_liq = getattr(cfg.filters, "min_liquidity_usd", 0.0) or 0.0
        results = [d for d in results if (d.snapshot.liquidity_usd or 0.0) >= min_liq]
        if args.pumpfun_only:
            results = [d for d in results if is_pumpfun(d.snapshot.launchpad)]
        results = [d for d in results if not is_mayhem(d.snapshot)]

        min_edge = float(getattr(args, "min_edge", 0.0) or 0.0)
        if min_edge > 0:
            results = [d for d in results if (d.edge or 0.0) >= min_edge]

        # ranking: edge dulu (sudah memuat penalti hard-fail/veto), lalu skor
        # risiko sebagai tie-break. Dibuat monoton supaya kolom `skor` di tabel
        # konsisten dengan urutan.
        results.sort(
            key=lambda d: (d.edge if d.edge is not None else -1.0, d.score),
            reverse=True,
        )
        top = results[:args.n]
        stats = {
            "scanned": total_evaluated,
            "matching": len(results),
            "buy_eligible_count": len([d for d in results if d.action == "BUY"]),
            "pool": len(chosen),
            "min_edge": min_edge,
            "profile": profile,
        }
        return top, stats
    finally:
        eng.db.close()


def _print_recommend_table(top) -> None:
    """Tabel markdown kandidat; termasuk contract address (mint).

    Kolom `skor` menampilkan edge score (ranking scan). Kalau edge tidak
    tersedia, fallback ke skor risiko dari evaluate.
    """
    headers = ["#", "skor", "ticker", "contract address (mint)",
               "mcap", "likuiditas", "holders", "top10", "organic", "dev_mints", "umur", "lp_locked"]
    print("| " + " | ".join(headers) + " |")
    print("|" + "|".join(["---"] * len(headers)) + "|")
    for i, d in enumerate(top, 1):
        s = d.snapshot
        shown = d.edge if d.edge is not None else d.score
        row = [
            str(i), f"{shown:.0f}", s.symbol or "?", f"`{d.mint}`",
            f"${s.mcap_usd:,.0f}", f"${s.liquidity_usd:,.0f}", str(s.holder_count),
            f"{s.top10_pct:.1f}%" if s.top10_pct is not None else "-",
            f"{s.organic_score:.0f}/{s.organic_label}" if s.organic_score is not None else "-",
            str(s.dev_mints) if s.dev_mints is not None else "-",
            f"{s.age_minutes:.0f}m" if s.age_minutes is not None else "-",
            f"{s.lp_locked_pct:.0f}%" if s.lp_locked_pct is not None else "-",
        ]
        print("| " + " | ".join(row) + " |")


def cmd_recommend(args) -> int:
    top, stats = _recommend_scan(args)

    if args.json:
        print(json.dumps({
            "scanned": stats["scanned"], "matching": stats["matching"],
            "n_requested": args.n, "pool": stats.get("pool"),
            "buy_eligible_count": stats["buy_eligible_count"],
            "min_edge": stats.get("min_edge"),
            "top": [d.to_dict() for d in top],
            "note": ("BUY-eligible berarti lolos hard filter+skor; skor tabel = edge "
                     "(bukan jaminan profit). Banyak kandidat low-cap akan SKIP."),
        }, ensure_ascii=False, indent=2))
        return 0

    print(f"scanned={stats['scanned']}  |  matching={stats['matching']}  |  "
          f"BUY-eligible={stats['buy_eligible_count']}  |  menampilkan top {len(top)}\n")
    _print_recommend_table(top)
    print()
    # alasan per kandidat
    for i, d in enumerate(top, 1):
        reasons = list(d.edge_notes or []) + list(d.reasons or [])
        if not reasons:
            continue
        edge_txt = f" edge={d.edge:.0f}" if d.edge is not None else ""
        print(f"#{i} {d.symbol or '?'} `{d.mint}`{edge_txt}")
        for r in reasons[:5]:
            print(f"   - {r}")
    print("\nINI BUKAN saran beli. BUY-eligible = lolos filter Bazooka, bukan jaminan. "
          "`skor` = edge ranking scan (flow/momentum/kedalaman likuiditas/risiko), bukan prediksi harga. "
          "`lp_locked` ≠ `bonded`. Paper-test + verifikasi manual.")
    return 0


def cmd_quick_scan(args) -> int:
    """Scan umum (semua mcap): output HANYA markdown table.

    Ranking pakai profil `general` (likuiditas + flow + safety). Tidak
    membeli apa pun. Untuk $5k-$15k pakai `micro_scan`.
    """
    # hanya tabel di stdout; bungkam log INFO/WARNING (ERROR tetap)
    logging.disable(logging.WARNING)
    top, _ = _recommend_scan(args, profile="general")
    _print_recommend_table(top)
    return 0


def cmd_micro_scan(args) -> int:
    """Scan khusus micro-cap $5k-$15k: output HANYA markdown table.

    Ranking profil `micro`: flow/momentum lebih berat, penalti overhang/dev/LP
    lebih keras, dan discovery memakai GeckoTerminal new_pools. Tidak membeli
    apa pun.
    """
    logging.disable(logging.WARNING)
    top, _ = _recommend_scan(args, profile="micro")
    _print_recommend_table(top)
    return 0


def cmd_live(args) -> int:
    """Start live mainnet lewat scripts/run-live.sh (preflight + gate).

    Subcommand ini sengaja hanya membungkus wrapper shell, supaya semua
    pengecekan (key, RPC, saldo, STOP, size minimum) satu sumber kebenaran.
    """
    script = ROOT / "scripts" / "run-live.sh"
    if not script.exists():
        print(f"script live tidak ditemukan: {script}", file=sys.stderr)
        return 2

    cmd = ["/bin/bash", str(script), "--yes"]
    if args.config:
        cmd += ["--config", str(Path(args.config).expanduser().resolve())]
    if args.check:
        cmd.append("--check")
    if args.tests:
        cmd.append("--tests")
    if args.skip_preflight:
        cmd.append("--skip-preflight")

    # exec supaya Ctrl-C/signal sampai ke loop live dan exit code diteruskan.
    os.execv("/bin/bash", cmd)
    return 0  # tidak tercapai


def cmd_kill(args) -> int:
    cfg = load_config(args.config)
    p = cfg.kill_switch_path()
    if args.off:
        if p.exists():
            p.unlink()
        print("kill switch OFF")
    else:
        p.write_text("stop\n")
        print(f"kill switch ON → {p}")
    return 0


def cmd_panic(args) -> int:
    """Jual semua posisi mode aktif sekarang (emergency), tanpa cek kill switch."""
    cfg = load_config(args.config)
    if args.live:
        cfg.mode = "live"
    if cfg.mode == "live" and (not cfg.live_armed() or not cfg.private_key):
        print(
            "panic --live butuh mode live yang armed:\n"
            f"  - env {cfg.live_confirm_env}=YES\n"
            "  - BAZOOKA_PRIVATE_KEY diset\n"
            "Kill switch dulu (app kill) supaya tidak ada dua proses menjual bersamaan.",
            file=sys.stderr,
        )
        return 2
    eng = Engine(cfg)
    try:
        n = eng.close_all(reason="manual_panic")
        print(f"panic: {n} posisi ditutup (mode={eng.mode}).")
        return 0
    finally:
        eng.db.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bazooka", description="AI agent memecoin Solana via Jupiter (paper default).")
    p.add_argument("--config", default=None, help="path config.yaml")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="analisis token tanpa trading")
    s.add_argument("mint", nargs="*", help="mint address token")
    s.add_argument("--recent", type=int, default=0, metavar="N", help="tambah N kandidat baru dari Jupiter")
    s.add_argument("--no-llm", action="store_true", help="matikan LLM analyst")
    s.set_defaults(func=cmd_scan)

    r = sub.add_parser("run", help="jalankan loop trading 24/7")
    r.add_argument("--live", action="store_true", help="mode live (masih butuh env BAZOOKA_LIVE=YES)")
    r.add_argument("--once", action="store_true", help="jalankan satu siklus saja")
    r.add_argument("--no-llm", action="store_true", help="matikan LLM analyst")
    r.set_defaults(func=cmd_run)

    pp = sub.add_parser("paper", help="paper test data real + saldo virtual, durasi terbatas")
    pp.add_argument("--minutes", type=float, default=60.0, help="durasi menit (default 60)")
    pp.add_argument("--sol", type=float, default=1.0, help="saldo virtual SOL (default 1.0)")
    pp.add_argument("--db", default=None, help="path DB sesi (default data/paper-<timestamp>.db)")
    pp.add_argument("--no-llm", action="store_true", help="matikan LLM analyst")
    pp.set_defaults(func=cmd_paper)

    w = sub.add_parser("wallet", help="info wallet + saldo")
    w.set_defaults(func=cmd_wallet)

    pos = sub.add_parser("positions", help="posisi terbuka")
    pos.set_defaults(func=cmd_positions)

    rep = sub.add_parser("report", help="laporan PnL")
    rep.set_defaults(func=cmd_report)

    d = sub.add_parser("discover", help="cari low-cap memecoin potensial (mcap range)")
    d.add_argument("--min-mcap", type=float, default=5000.0)
    d.add_argument("--max-mcap", type=float, default=15000.0)
    d.add_argument("--limit", type=int, default=20)
    d.add_argument("--sources", default="jupiter,trending",
                   help="jupiter,trending,traded,organic,dexscreener,gmgn (comma)")
    d.add_argument("--include-bonded", action="store_true", help="sertakan token yang sudah bonded")
    d.set_defaults(func=cmd_discover)

    rec = sub.add_parser("recommend", help="top-N kandidat per scan (honest, ranked; bukan jaminan beli)")
    rec.add_argument("mint", nargs="*")
    rec.add_argument("--n", type=int, default=5)
    rec.add_argument("--pool", type=int, default=15, help="berapa kandidat di-deep-eval sebelum ranking (makin besar makin lambat)")
    rec.add_argument("--min-mcap", type=float, default=5000.0, help="tolak kalau market cap < ini (default $5k; 0=mati)")
    rec.add_argument("--max-mcap", type=float, default=10**12)
    rec.add_argument("--sources", default="jupiter,trending",
                     help="jupiter,trending,traded,organic,dexscreener,gmgn (comma)")
    rec.add_argument("--include-bonded", action="store_true")
    rec.add_argument("--no-llm", action="store_true")
    rec.add_argument("--pumpfun-only", action="store_true", help="hanya token launchpad pump.fun")
    rec.add_argument("--pumpfun", dest="pumpfun_only", action="store_true", help="alias --pumpfun-only")
    rec.add_argument("--min-edge", type=float, default=0.0,
                     help="sembunyikan kandidat dengan edge < N (0=mati)")

    rec.add_argument("--json", action="store_true")
    rec.set_defaults(func=cmd_recommend)

    qs = sub.add_parser("quick_scan", help="sama seperti recommend tapi output hanya markdown table (tanpa paragraph)")
    qs.add_argument("mint", nargs="*")
    qs.add_argument("--n", type=int, default=5)
    qs.add_argument("--pool", type=int, default=15, help="berapa kandidat di-deep-eval sebelum ranking (makin besar makin lambat)")
    qs.add_argument("--min-mcap", type=float, default=5000.0, help="tolak kalau market cap < ini (default $5k; 0=mati)")
    qs.add_argument("--max-mcap", type=float, default=10**12)
    qs.add_argument("--sources", default="jupiter,trending",
                    help="jupiter,trending,traded,organic,dexscreener,gmgn (comma)")
    qs.add_argument("--include-bonded", action="store_true")
    qs.add_argument("--no-llm", action="store_true")
    qs.add_argument("--pumpfun-only", action="store_true", help="hanya token launchpad pump.fun")
    qs.add_argument("--pumpfun", dest="pumpfun_only", action="store_true", help="alias --pumpfun-only")
    qs.add_argument("--min-edge", type=float, default=0.0,
                    help="sembunyikan kandidat dengan edge < N (0=mati)")
    qs.set_defaults(func=cmd_quick_scan)

    ms = sub.add_parser("micro_scan", help="scan khusus micro-cap $5k-$15k (output hanya markdown table)")
    ms.add_argument("mint", nargs="*")
    ms.add_argument("--n", type=int, default=5)
    ms.add_argument("--pool", type=int, default=20, help="berapa kandidat di-deep-eval sebelum ranking")
    ms.add_argument("--min-mcap", type=float, default=5000.0)
    ms.add_argument("--max-mcap", type=float, default=15000.0)
    ms.add_argument("--sources", default="jupiter,geckoterminal,trending,traded,organic",
                    help="jupiter,geckoterminal,trending,traded,organic,dexscreener (comma)")
    ms.add_argument("--include-bonded", action="store_true")
    ms.add_argument("--no-llm", action="store_true")
    ms.add_argument("--pumpfun-only", action=argparse.BooleanOptionalAction, default=True,
                    help="default aktif; pakai --no-pumpfun-only untuk semua launchpad")
    ms.add_argument("--min-edge", type=float, default=0.0,
                    help="sembunyikan kandidat dengan edge < N (0=mati)")
    ms.set_defaults(func=cmd_micro_scan)

    lv = sub.add_parser("live", help="start live mainnet via wrapper (preflight + gate)")
    lv.add_argument("--check", action="store_true", help="preflight saja, TIDAK trading")
    lv.add_argument("--tests", action="store_true", help="jalankan pytest offline sebelum start")
    lv.add_argument("--skip-preflight", action="store_true", help="lewati cek wallet/RPC (tidak disarankan)")
    lv.set_defaults(func=cmd_live)

    k = sub.add_parser("kill", help="nyalakan/matikan kill switch")
    k.add_argument("--off", action="store_true", help="matikan kill switch")
    k.set_defaults(func=cmd_kill)

    pa = sub.add_parser("panic", help="EMERGENCY: jual semua posisi sekarang (bypass kill switch)")
    pa.add_argument("--live", action="store_true", help="target posisi live (butuh BAZOOKA_LIVE=YES + key)")
    pa.set_defaults(func=cmd_panic)

    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # kill switch file di root proyek
    (ROOT / "data").mkdir(exist_ok=True)
    return args.func(args)
