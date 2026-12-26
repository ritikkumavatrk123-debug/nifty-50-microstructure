"""Event-Only LLM Usage Guard, Content-Hash Cache & Job Queue.

Rules enforced:
  - LLM is NEVER called in the tick path — strictly event-driven (filing, news batch, brief, error).
  - Content-hash deduplication (`llm_cache`) prevents redundant API/CPU spend.
  - Persists daily usage counts per provider/model in DuckDB table `llm_usage`.
  - Automatically skips to next provider at >=80% of daily cap; ends at local CPU Ollama.
  - If EVERY model fails, queues the job in `llm_job_queue` and returns `queued=True` with no crash.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

import duckdb

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"
RATES_CFG = BASE_DIR / "data" / "rate_limits.json"


def _ensure_tables(con: duckdb.DuckDBPyConnection) -> None:
    import tick_writer
    tick_writer.SingleWriterEngine(DB_PATH).init_schema(con)


def _daily_caps() -> dict[str, int]:
    if RATES_CFG.exists():
        return (json.loads(RATES_CFG.read_text(encoding="utf-8")).get("llm_daily_caps") or {})
    return {"newsdata": 200, "polygon": 500, "deepseek_api": 200, "ollama": 999999}


def content_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8", errors="ignore")).hexdigest()[:24]


def get_cached(h: str) -> dict[str, Any] | None:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        if "llm_cache" not in tbls:
            return None
        r = con.execute("SELECT provider, model, answer, created_at FROM llm_cache WHERE content_hash = ?", [h]).fetchone()
        if r:
            return {"provider": r[0], "model": r[1], "answer": r[2], "created_at": r[3], "cached": True}
        return None
    finally:
        con.close()


def record_usage(provider: str, model: str, cache_hit: bool = False, error: bool = False) -> None:
    today = dt.date.today().isoformat()
    con = duckdb.connect(str(DB_PATH))
    try:
        _ensure_tables(con)
        row = con.execute(
            "SELECT calls, cache_hits, errors FROM llm_usage WHERE usage_date=? AND provider=? AND model=?",
            [today, provider, model],
        ).fetchone()
        if row:
            con.execute(
                "UPDATE llm_usage SET calls=?, cache_hits=?, errors=? WHERE usage_date=? AND provider=? AND model=?",
                [row[0] + (0 if cache_hit else 1), row[1] + (1 if cache_hit else 0), row[2] + (1 if error else 0), today, provider, model],
            )
        else:
            con.execute(
                "INSERT INTO llm_usage VALUES (?,?,?,?,?,?)",
                [today, provider, model, 0 if cache_hit else 1, 1 if cache_hit else 0, 1 if error else 0],
            )
    finally:
        con.close()


def save_cache(h: str, provider: str, model: str, answer: str) -> None:
    con = duckdb.connect(str(DB_PATH))
    try:
        _ensure_tables(con)
        con.execute(
            "INSERT OR REPLACE INTO llm_cache VALUES (?,?,?,?,?)",
            [h, provider, model, answer, dt.datetime.now().strftime("%d-%b-%Y %H:%M IST")],
        )
    finally:
        con.close()


def is_provider_at_80pct(provider: str) -> bool:
    cap = _daily_caps().get(provider, 999999)
    if provider == "ollama" or cap >= 99999:
        return False
    today = dt.date.today().isoformat()
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        if "llm_usage" not in tbls:
            return False
        s = con.execute("SELECT COALESCE(SUM(calls), 0) FROM llm_usage WHERE usage_date=? AND provider=?", [today, provider]).fetchone()[0]
        return float(s) >= 0.80 * float(cap)
    finally:
        con.close()


def queue_failed_job(event_type: str, prompt: str, h: str) -> str:
    jid = f"LLM-{uuid.uuid4().hex[:10]}"
    con = duckdb.connect(str(DB_PATH))
    try:
        _ensure_tables(con)
        con.execute(
            "INSERT OR IGNORE INTO llm_job_queue VALUES (?,?,?,?,?,?,?)",
            [jid, dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"), event_type, h, prompt[:4000], "QUEUED", 0],
        )
    finally:
        con.close()
    return jid


def usage_summary() -> dict[str, Any]:
    today = dt.date.today().isoformat()
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        rows = con.execute("SELECT provider, model, calls, cache_hits, errors FROM llm_usage WHERE usage_date=?", [today]).df().to_dict(orient="records") if "llm_usage" in tbls else []
        queued = int(con.execute("SELECT COUNT(*) FROM llm_job_queue WHERE status='QUEUED'").fetchone()[0]) if "llm_job_queue" in tbls else 0
        return {"date": today, "usage": rows, "queued_jobs": queued, "caps": _daily_caps()}
    finally:
        con.close()
