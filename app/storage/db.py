from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..models import Decision, Position, TradeResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mint TEXT NOT NULL,
    symbol TEXT,
    mode TEXT NOT NULL,
    entry_price_usd REAL,
    qty REAL,
    orig_qty REAL,
    decimals INTEGER,
    cost_usd REAL,
    cost_sol REAL,
    opened_at TEXT,
    high_water_usd REAL,
    entry_liquidity_usd REAL,
    stale_since TEXT,
    tp1_done INTEGER DEFAULT 0,
    tp2_done INTEGER DEFAULT 0,
    status TEXT DEFAULT 'open',
    closed_at TEXT,
    exit_price_usd REAL,
    pnl_usd REAL,
    close_reason TEXT
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mint TEXT NOT NULL,
    symbol TEXT,
    side TEXT NOT NULL,
    mode TEXT NOT NULL,
    price_usd REAL,
    qty REAL,
    usd_value REAL,
    sol_value REAL,
    fee_usd REAL DEFAULT 0,
    tx_signature TEXT,
    reason TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    mint TEXT NOT NULL,
    symbol TEXT,
    action TEXT NOT NULL,
    score REAL,
    reasons TEXT,
    filters TEXT,
    llm TEXT,
    snapshot TEXT
);

CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS mint_cooldowns (
    mint TEXT NOT NULL,
    mode TEXT NOT NULL,
    until_ts TEXT NOT NULL,
    reason TEXT,
    PRIMARY KEY (mint, mode)
);
"""


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


class DB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self):
        """Tambah kolom baru ke DB lama tanpa menghapus data."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(positions)")}
        if "stale_since" not in cols:
            self.conn.execute("ALTER TABLE positions ADD COLUMN stale_since TEXT")

    def close(self):
        self.conn.close()

    # ---- state kv ----
    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_state(self, key: str, value: str):
        self.conn.execute(
            "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ---- decisions ----
    def record_decision(self, d: Decision):
        self.conn.execute(
            "INSERT INTO decisions(ts,mint,symbol,action,score,reasons,filters,llm,snapshot) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                _iso(datetime.now(timezone.utc)), d.mint, d.symbol, d.action, d.score,
                json.dumps(d.reasons, ensure_ascii=False),
                json.dumps([{"name": f.name, "passed": f.passed, "reason": f.reason, "severity": f.severity} for f in d.filters], ensure_ascii=False),
                json.dumps(d.llm, ensure_ascii=False),
                json.dumps(d.snapshot.to_dict(), ensure_ascii=False),
            ),
        )
        self.conn.commit()

    # ---- positions ----
    def open_positions(self, mode: str) -> list[Position]:
        rows = self.conn.execute("SELECT * FROM positions WHERE status='open' AND mode=?", (mode,)).fetchall()
        return [self._row_to_pos(r) for r in rows]

    def has_open(self, mode: str, mint: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM positions WHERE status='open' AND mode=? AND mint=?", (mode, mint)).fetchone()
        return bool(row)

    def insert_position(self, pos: Position) -> int:
        cur = self.conn.execute(
            """INSERT INTO positions(mint,symbol,mode,entry_price_usd,qty,orig_qty,decimals,cost_usd,cost_sol,
               opened_at,high_water_usd,entry_liquidity_usd,tp1_done,tp2_done,status,pnl_usd)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',0)""",
            (
                pos.mint, pos.symbol, pos.mode, pos.entry_price_usd, pos.qty, pos.orig_qty, pos.decimals,
                pos.cost_usd, pos.cost_sol, _iso(pos.opened_at), pos.high_water_usd, pos.entry_liquidity_usd,
                int(pos.tp1_done), int(pos.tp2_done),
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def update_position(self, pos: Position):
        self.conn.execute(
            """UPDATE positions SET qty=?, high_water_usd=?, tp1_done=?, tp2_done=?, cost_usd=?, cost_sol=?, pnl_usd=?
               WHERE id=?""",
            (pos.qty, pos.high_water_usd, int(pos.tp1_done), int(pos.tp2_done), pos.cost_usd, pos.cost_sol, pos.pnl_usd or 0.0, pos.id),
        )
        self.conn.commit()

    def set_position_stale(self, pos_id: int, since: Optional[datetime]):
        self.conn.execute("UPDATE positions SET stale_since=? WHERE id=?", (_iso(since), pos_id))
        self.conn.commit()

    def close_position(self, pos: Position, exit_price: float, pnl_usd: float, reason: str):
        self.conn.execute(
            """UPDATE positions SET status='closed', closed_at=?, exit_price_usd=?, pnl_usd=?, close_reason=?,
               qty=0 WHERE id=?""",
            (_iso(datetime.now(timezone.utc)), exit_price, pnl_usd, reason, pos.id),
        )
        self.conn.commit()

    def _row_to_pos(self, r: sqlite3.Row) -> Position:
        return Position(
            id=r["id"], mint=r["mint"], symbol=r["symbol"], mode=r["mode"],
            entry_price_usd=r["entry_price_usd"] or 0.0, qty=r["qty"] or 0.0, orig_qty=r["orig_qty"] or 0.0,
            decimals=r["decimals"] or 6, cost_usd=r["cost_usd"] or 0.0, cost_sol=r["cost_sol"] or 0.0,
            opened_at=_parse_iso(r["opened_at"]), high_water_usd=r["high_water_usd"] or 0.0,
            entry_liquidity_usd=r["entry_liquidity_usd"] or 0.0, stale_since=_parse_iso(r["stale_since"]),
            tp1_done=bool(r["tp1_done"]), tp2_done=bool(r["tp2_done"]),
            status=r["status"], closed_at=_parse_iso(r["closed_at"]), exit_price_usd=r["exit_price_usd"],
            pnl_usd=r["pnl_usd"], close_reason=r["close_reason"] or "",
        )

    # ---- trades ----
    def record_trade(self, mode: str, mint: str, symbol: str, side: str, price_usd: float, qty: float,
                     usd_value: float, sol_value: float, fee_usd: float = 0.0,
                     tx_signature: Optional[str] = None, reason: str = ""):
        self.conn.execute(
            "INSERT INTO trades(ts,mint,symbol,side,mode,price_usd,qty,usd_value,sol_value,fee_usd,tx_signature,reason) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (_iso(datetime.now(timezone.utc)), mint, symbol, side, mode, price_usd, qty, usd_value, sol_value, fee_usd, tx_signature, reason),
        )
        self.conn.commit()

    def realized_pnl_today(self, mode: str, day_iso_prefix: str) -> float:
        # pnl realized sederhana dari posisi closed hari ini
        rows = self.conn.execute(
            "SELECT pnl_usd FROM positions WHERE status='closed' AND mode=? AND closed_at LIKE ?",
            (mode, day_iso_prefix + "%"),
        ).fetchall()
        return sum(r["pnl_usd"] or 0.0 for r in rows)

    # ---- gate entry (kuota harian + loss beruntun) ----
    def entries_today(self, mode: str, day_iso_prefix: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) c FROM trades WHERE side='BUY' AND mode=? AND ts LIKE ?",
            (mode, day_iso_prefix + "%"),
        ).fetchone()
        return int(row["c"] or 0)

    def consecutive_losses_today(self, mode: str, day_iso_prefix: str) -> int:
        """Jumlah posisi rugi berturut-turut (urut tutup terbaru) di hari yang sama."""
        rows = self.conn.execute(
            "SELECT pnl_usd FROM positions WHERE status='closed' AND mode=? AND closed_at LIKE ? "
            "ORDER BY closed_at DESC, id DESC",
            (mode, day_iso_prefix + "%"),
        ).fetchall()
        n = 0
        for r in rows:
            if (r["pnl_usd"] or 0.0) < 0:
                n += 1
            else:
                break
        return n

    # ---- cooldown mint setelah stop ----
    def set_cooldown(self, mode: str, mint: str, until: datetime, reason: str = ""):
        self.conn.execute(
            "INSERT INTO mint_cooldowns(mint,mode,until_ts,reason) VALUES(?,?,?,?) "
            "ON CONFLICT(mint,mode) DO UPDATE SET until_ts=excluded.until_ts, reason=excluded.reason",
            (mint, mode, _iso(until), reason),
        )
        self.conn.commit()

    def cooldown_until(self, mode: str, mint: str) -> Optional[datetime]:
        row = self.conn.execute(
            "SELECT until_ts FROM mint_cooldowns WHERE mint=? AND mode=?", (mint, mode)
        ).fetchone()
        return _parse_iso(row["until_ts"]) if row else None

    def in_cooldown(self, mode: str, mint: str) -> bool:
        until = self.cooldown_until(mode, mint)
        return bool(until and until > datetime.now(timezone.utc))

    def clear_cooldown(self, mode: str, mint: str):
        self.conn.execute("DELETE FROM mint_cooldowns WHERE mint=? AND mode=?", (mint, mode))
        self.conn.commit()

    def stats(self, mode: str) -> dict[str, Any]:
        closed = self.conn.execute("SELECT pnl_usd FROM positions WHERE status='closed' AND mode=?", (mode,)).fetchall()
        pnls = [r["pnl_usd"] or 0.0 for r in closed]
        wins = [p for p in pnls if p > 0]
        trades = self.conn.execute("SELECT COUNT(*) c FROM trades WHERE mode=?", (mode,)).fetchone()["c"]
        return {
            "closed_positions": len(pnls),
            "wins": len(wins),
            "win_rate": round(len(wins) / len(pnls) * 100, 1) if pnls else None,
            "total_pnl_usd": round(sum(pnls), 2),
            "avg_pnl_usd": round(sum(pnls) / len(pnls), 2) if pnls else None,
            "trades": trades,
        }
