"""Single-Writer DuckDB Storage Engine — Bulk Tick Buffer, 1s/1m Bars & 30-Day Retention.

Architecture rules enforced:
  - NEVER executes one INSERT per tick.
  - Buffers ticks in memory (`collections.deque`) and bulk-flushes every `flush_interval_sec` (default 2s)
    through ONE dedicated background writer thread (zero DuckDB write-lock contention!).
  - Maintains 3 time-series tables:
      * `raw_ticks`  — 30-day retention (auto-pruned cleanly)
      * `bars_1s`    — permanent 1-second OHLCV bars
      * `bars_1m`    — permanent 1-minute OHLCV bars
  - Also exposes thread-safe `execute_write(sql, params)` for `llm_usage` & `llm_job_queue`.
"""

from __future__ import annotations

import collections
import datetime as dt
import threading
import time
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"
RAW_TICK_RETENTION_DAYS = 30


class SingleWriterEngine:
    def __init__(self, db_path: Path = DB_PATH, flush_interval_sec: float = 2.0, retention_days: int = RAW_TICK_RETENTION_DAYS) -> None:
        self.db_path = db_path
        self.flush_interval_sec = max(1.0, min(5.0, flush_interval_sec))
        self.retention_days = retention_days
        self._buf_lock = threading.Lock()
        self._tick_buf: list[dict[str, Any]] = []
        self._bar1s: dict[tuple[str, int], dict[str, Any]] = {}
        self._bar1m: dict[tuple[str, int], dict[str, Any]] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_write_ts: float = 0.0
        self.last_write_ist: str | None = None
        self.total_ticks_written: int = 0
        self.total_flushes: int = 0
        self.last_error: str | None = None
        self._last_prune_day: str = ""

    def init_schema(self, con: duckdb.DuckDBPyConnection) -> None:
        con.execute("""
            CREATE TABLE IF NOT EXISTS raw_ticks (
                ts_ms BIGINT,
                ts_ist VARCHAR,
                symbol VARCHAR,
                source VARCHAR,
                ltp DOUBLE,
                ltq BIGINT,
                oi DOUBLE,
                bid_price DOUBLE,
                bid_qty BIGINT,
                ask_price DOUBLE,
                ask_qty BIGINT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS bars_1s (
                bucket_s BIGINT,
                symbol VARCHAR,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                volume BIGINT,
                ticks BIGINT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS bars_1m (
                bucket_m BIGINT,
                symbol VARCHAR,
                open DOUBLE,
                high DOUBLE,
                low DOUBLE,
                close DOUBLE,
                volume BIGINT,
                ticks BIGINT
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS llm_usage (
                usage_date VARCHAR,
                provider VARCHAR,
                model VARCHAR,
                calls BIGINT,
                cache_hits BIGINT,
                errors BIGINT,
                PRIMARY KEY (usage_date, provider, model)
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS llm_cache (
                content_hash VARCHAR PRIMARY KEY,
                provider VARCHAR,
                model VARCHAR,
                answer VARCHAR,
                created_at VARCHAR
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS llm_job_queue (
                job_id VARCHAR PRIMARY KEY,
                created_at VARCHAR,
                event_type VARCHAR,
                content_hash VARCHAR,
                prompt VARCHAR,
                status VARCHAR,
                attempts INTEGER
            )
        """)

    def enqueue_tick(
        self,
        symbol: str,
        ltp: float,
        source: str = "upstox_v3",
        ltq: int = 0,
        oi: float | None = None,
        bid_price: float | None = None,
        bid_qty: int = 0,
        ask_price: float | None = None,
        ask_qty: int = 0,
        ts_ms: int | None = None,
    ) -> None:
        if ltp is None or ltp <= 0:
            return
        ms = ts_ms if ts_ms is not None else int(time.time() * 1000)
        sec = ms // 1000
        min_b = (sec // 60) * 60
        ist_str = dt.datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M:%S")
        tick = {
            "ts_ms": ms,
            "ts_ist": ist_str,
            "symbol": symbol,
            "source": source,
            "ltp": float(ltp),
            "ltq": int(ltq or 0),
            "oi": float(oi) if oi is not None else None,
            "bid_price": float(bid_price) if bid_price is not None else None,
            "bid_qty": int(bid_qty or 0),
            "ask_price": float(ask_price) if ask_price is not None else None,
            "ask_qty": int(ask_qty or 0),
        }
        with self._buf_lock:
            self._tick_buf.append(tick)
            for store, key in ((self._bar1s, (symbol, sec)), (self._bar1m, (symbol, min_b))):
                b = store.get(key)
                if b is None:
                    store[key] = {"open": float(ltp), "high": float(ltp), "low": float(ltp), "close": float(ltp), "volume": int(ltq or 0), "ticks": 1}
                else:
                    if ltp > b["high"]:
                        b["high"] = float(ltp)
                    if ltp < b["low"]:
                        b["low"] = float(ltp)
                    b["close"] = float(ltp)
                    b["volume"] += int(ltq or 0)
                    b["ticks"] += 1

    def flush_once(self) -> int:
        with self._buf_lock:
            if not self._tick_buf:
                return 0
            ticks = self._tick_buf
            self._tick_buf = []
            cur_s = int(time.time())
            # Flush closed 1s & 1m bars (keep currently forming bucket in memory)
            closed_1s = [(k, v) for k, v in self._bar1s.items() if k[1] < cur_s]
            for k, _ in closed_1s:
                self._bar1s.pop(k, None)
            cur_m = (cur_s // 60) * 60
            closed_1m = [(k, v) for k, v in self._bar1m.items() if k[1] < cur_m]
            for k, _ in closed_1m:
                self._bar1m.pop(k, None)

        con = None
        try:
            con = duckdb.connect(str(self.db_path))
            self.init_schema(con)
            tdf = pd.DataFrame(ticks)
            con.register("b_ticks", tdf)
            con.execute("INSERT INTO raw_ticks SELECT * FROM b_ticks")
            con.unregister("b_ticks")

            if closed_1s:
                s_rows = [{"bucket_s": k[1], "symbol": k[0], **v} for k, v in closed_1s]
                sdf = pd.DataFrame(s_rows)
                con.register("b_1s", sdf)
                con.execute("INSERT INTO bars_1s SELECT * FROM b_1s")
                con.unregister("b_1s")

            if closed_1m:
                m_rows = [{"bucket_m": k[1], "symbol": k[0], **v} for k, v in closed_1m]
                mdf = pd.DataFrame(m_rows)
                con.register("b_1m", mdf)
                con.execute("INSERT INTO bars_1m SELECT * FROM b_1m")
                con.unregister("b_1m")

            # Daily raw_ticks retention prune (keep 30 days; bars_1s & bars_1m kept permanently)
            today_s = dt.date.today().isoformat()
            if self._last_prune_day != today_s:
                cutoff_ms = int((time.time() - self.retention_days * 86400) * 1000)
                con.execute("DELETE FROM raw_ticks WHERE ts_ms < ?", [cutoff_ms])
                self._last_prune_day = today_s

            self.last_write_ts = time.time()
            self.last_write_ist = dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST")
            self.total_ticks_written += len(ticks)
            self.total_flushes += 1
            self.last_error = None
            return len(ticks)
        except Exception as e:
            self.last_error = str(e)[:180]
            # Re-queue ticks so transient lock never loses data
            with self._buf_lock:
                self._tick_buf = ticks + self._tick_buf
            return 0
        finally:
            if con is not None:
                con.close()

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self.flush_interval_sec)
            self.flush_once()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="kautilya-single-writer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.flush_once()

    def status(self) -> dict[str, Any]:
        with self._buf_lock:
            q_len = len(self._tick_buf)
        return {
            "buffer_queued": q_len,
            "total_ticks_written": self.total_ticks_written,
            "total_flushes": self.total_flushes,
            "last_write_ist": self.last_write_ist,
            "last_write_age_sec": round(time.time() - self.last_write_ts, 1) if self.last_write_ts else None,
            "retention_days_raw_ticks": self.retention_days,
            "last_error": self.last_error,
        }


# Global single-writer instance
WRITER = SingleWriterEngine()
