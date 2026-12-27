"""Unified Single-Link Web Hub for the Nifty 50 Microstructure & Risk Bot.

Serves EVERY feature from one URL: http://127.0.0.1:8080
  - /                    Unified Portal Shell (persistent animated sidebar + iframe workspace)
  - /command-center      Animated 4-tab Command Center (9 agents, GEX, ₹50k risk, whales, macro)
  - /orderbook           Real-Data Order Book Lab (LIVE 5-depth NSE 50 + GIFT Nifty 5-depth)
  - /microstructure      Layers 3, 4 & 5 (Point Contribution, Futures Basis, Option Chain/GEX)
  - /heatmap             Weighted Nifty 50 + 9 Sectoral Heatmaps
  - /downloads           One-click download hub for all 7 Excel workbooks & Markdown briefs
  - /api/status          Live health, DuckDB table count, Spot, GIFT, and 5-depth level status
  - /api/refresh         Triggers live market-hours refresh in background
  - /api/run-ai          Triggers Seat #7 (DeepSeek-R1) & Seat #8 (Qwen3) local failover router
  - /api/sql             Read-only DuckDB SQL query endpoint
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import duckdb
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

import alerts_notifier
import auto_trader_engine
import cost_and_sizing
import deriv_charts
import footprint_engine
import llm_guard
import option_scalper
import rate_limiter
import stock_opinion
import stock_research
import tick_writer
import upstox_stream_v3

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"

app = FastAPI(title="Kautilya · Market Intelligence Platform", version="1.0.0")


@app.on_event("startup")
def _start_always_on_services() -> None:
    upstox_stream_v3.SUPERVISOR.start()


@app.on_event("shutdown")
def _stop_always_on_services() -> None:
    upstox_stream_v3.SUPERVISOR.stop()


@app.get("/api/health")
def api_health() -> JSONResponse:
    import shutil
    du = shutil.disk_usage(BASE_DIR)
    free_gb = round(du.free / 1e9, 1)
    if free_gb < 10.0:
        alerts_notifier.send_telegram_alert("low_disk", f"Low disk space on {BASE_DIR.drive}: {free_gb} GB free!")
    feed = upstox_stream_v3.SUPERVISOR.health()
    return JSONResponse({
        "status": "STALE" if feed["stale"] else "HEALTHY",
        "server_time_ist": dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"),
        "feed": feed,
        "writer": tick_writer.WRITER.status(),
        "rate_limiter": rate_limiter.LIMITER.metrics(),
        "llm_usage": llm_guard.usage_summary(),
        "disk": {"drive": BASE_DIR.drive, "free_gb": free_gb, "total_gb": round(du.total / 1e9, 1)},
    })

_job_lock = threading.Lock()
_job_state: dict[str, Any] = {
    "running": False,
    "task": None,
    "started_at": None,
    "finished_at": None,
    "last_status": "idle",
    "last_output": "",
}


def _safe_file(path: Path, media_type: str | None = None) -> FileResponse:
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"File not found: {path.name}")
    return FileResponse(path, media_type=media_type)


def _run_sequence_bg(task_name: str, scripts: list[list[str]]) -> None:
    logs: list[str] = []
    ok = True
    try:
        for cmd in scripts:
            res = subprocess.run(
                [sys.executable, *cmd],
                cwd=BASE_DIR,
                capture_output=True,
                text=True,
                timeout=240,
            )
            tail = (res.stdout or "").strip().splitlines()[-3:]
            logs.append(f"$ {' '.join(cmd)} -> exit {res.returncode} | {' / '.join(tail)}")
            if res.returncode != 0:
                ok = False
                logs.append((res.stderr or "").strip()[-300:])
                break
    except Exception as e:
        ok = False
        logs.append(f"ERROR: {e}")
    with _job_lock:
        _job_state["running"] = False
        _job_state["finished_at"] = dt.datetime.now().strftime("%H:%M:%S IST")
        _job_state["last_status"] = "OK" if ok else "ERROR"
        _job_state["last_output"] = "\n".join(logs)


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    info: dict[str, Any] = {
        "server_time_ist": dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"),
        "tables": 0,
        "spot_last": None,
        "spot_chg": None,
        "gift_ltp": None,
        "live_equity_depth_levels": 0,
        "job": _job_state,
    }
    if DB_PATH.exists():
        con = duckdb.connect(str(DB_PATH), read_only=True)
        try:
            tables = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
            info["tables"] = len(tables)
            if "macro_catalysts" in tables:
                row = con.execute("SELECT last, change FROM macro_catalysts WHERE ticker='NIFTY 50'").fetchone()
                if row:
                    info["spot_last"], info["spot_chg"] = row[0], row[1]
            if "gift_nifty_summary" in tables:
                gr = con.execute("SELECT value FROM gift_nifty_summary WHERE metric LIKE '%Live LTP%'").fetchone()
                if gr:
                    info["gift_ltp"] = gr[0]
            if "nse_official_5depth_book" in tables:
                info["live_equity_depth_levels"] = int(
                    con.execute("SELECT COUNT(*) FROM nse_official_5depth_book WHERE bid_qty > 0 OR ask_qty > 0").fetchone()[0]
                )
        finally:
            con.close()
    return info


@app.post("/api/refresh")
def api_refresh(mode: str = Query("live", pattern="^(live|quick|ai|autopush)$")) -> JSONResponse:
    with _job_lock:
        if _job_state["running"]:
            return JSONResponse({"started": False, "reason": "Another task is already running", "job": _job_state}, status_code=409)
        if mode == "quick":
            scripts = [["fetch_official_nse_50.py"], ["fetch_gift_nifty.py"], ["run_orderbook_lab.py"], ["build_command_center.py"]]
        elif mode == "ai":
            scripts = [["ai_failover_router.py"], ["build_command_center.py"]]
        elif mode == "autopush":
            scripts = [["autopush_github.py"]]
        else:
            scripts = [
                ["fetch_nifty_data.py"],
                ["build_dataset.py"],
                ["fetch_official_nse_50.py"],
                ["fetch_gift_nifty.py"],
                ["run_orderbook_lab.py"],
                ["run_microstructure.py"],
                ["build_master_store.py"],
                ["whale_detector.py"],
                ["risk_desk_50k.py"],
                ["build_command_center.py"],
            ]
        _job_state["running"] = True
        _job_state["task"] = mode
        _job_state["started_at"] = dt.datetime.now().strftime("%H:%M:%S IST")
        _job_state["finished_at"] = None
        _job_state["last_status"] = "running"
        _job_state["last_output"] = f"Running {len(scripts)} script(s)..."
    threading.Thread(target=_run_sequence_bg, args=(mode, scripts), daemon=True).start()
    return JSONResponse({"started": True, "mode": mode, "job": _job_state})


@app.get("/api/sql")
def api_sql(q: str = Query(..., min_length=5, max_length=600)) -> JSONResponse:
    cleaned = q.strip().rstrip(";")
    if not cleaned.lower().startswith(("select ", "show ", "describe ")):
        raise HTTPException(status_code=400, detail="Only read-only SELECT / SHOW / DESCRIBE queries are allowed.")
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        df = con.execute(cleaned).df().head(100)
        return JSONResponse({"columns": list(df.columns), "rows": json.loads(df.to_json(orient="records"))})
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        con.close()


@app.get("/command-center", response_class=FileResponse)
def view_command_center() -> FileResponse:
    return _safe_file(BASE_DIR / "nifty_command_center.html", "text/html")


@app.get("/orderbook", response_class=FileResponse)
def view_orderbook() -> FileResponse:
    return _safe_file(BASE_DIR / "orderbook_lab.html", "text/html")


@app.get("/microstructure", response_class=FileResponse)
def view_microstructure() -> FileResponse:
    return _safe_file(BASE_DIR / "microstructure_dashboard.html", "text/html")


@app.get("/heatmap", response_class=FileResponse)
def view_heatmap() -> FileResponse:
    return _safe_file(BASE_DIR / "nifty50_heatmap.html", "text/html")


@app.get("/stock", response_class=FileResponse)
def view_stock_search() -> FileResponse:
    return _safe_file(BASE_DIR / "stock_search.html", "text/html")


@app.get("/api/stock-search")
def api_stock_search(q: str = Query("", max_length=60)) -> JSONResponse:
    return JSONResponse({"query": q, "results": stock_research.search_stocks(q, limit=15)})


@app.get("/api/stock/{symbol}")
def api_stock_dossier(symbol: str, force: bool = Query(False)) -> JSONResponse:
    try:
        return JSONResponse(stock_research.get_stock_dossier(symbol, force=force))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/stock/{symbol}/chart")
def api_stock_chart(symbol: str, period: str = Query("1y", pattern="^(1mo|3mo|6mo|1y|5y)$")) -> JSONResponse:
    return JSONResponse(stock_research.get_stock_chart(symbol, period=period))


@app.get("/api/index-chart/{index_key}")
def api_index_chart(index_key: str, period: str = Query("6mo", pattern="^(1mo|3mo|6mo|1y|5y)$")) -> JSONResponse:
    return JSONResponse(stock_research.get_stock_chart(index_key, period=period))


@app.get("/charts", response_class=FileResponse)
def view_charts_terminal() -> FileResponse:
    return _safe_file(BASE_DIR / "charts_terminal.html", "text/html")


@app.get("/api/footprint")
def api_footprint(
    underlying: str = Query("NIFTY", max_length=25),
    month_offset: int = Query(0, ge=0, le=2),
    tf: str = Query("5m", max_length=6),
    mode: str = Query("time", max_length=12),
    rev_pts: float = Query(15.0, ge=1.0, le=200.0),
    imb_ratio: float = Query(3.0, ge=1.5, le=10.0),
) -> JSONResponse:
    return JSONResponse(
        footprint_engine.fetch_footprint(
            underlying,
            month_offset=month_offset,
            tf=tf,
            mode=mode,
            rev_pts=rev_pts,
            imb_ratio=imb_ratio,
        )
    )


@app.get("/api/charts-bundle")
def api_charts_bundle() -> JSONResponse:
    try:
        return JSONResponse(deriv_charts.get_charts_terminal_bundle())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/deriv-chart")
def api_deriv_chart(identifier: str = Query(..., min_length=5, max_length=60), interval: int = Query(5)) -> JSONResponse:
    return JSONResponse(deriv_charts.get_derivative_candlesticks(identifier, interval_min=interval))


@app.get("/screener", response_class=FileResponse)
def view_screener() -> FileResponse:
    return _safe_file(BASE_DIR / "screener.html", "text/html")


@app.get("/portfolio", response_class=FileResponse)
def view_portfolio() -> FileResponse:
    return _safe_file(BASE_DIR / "portfolio.html", "text/html")


@app.get("/api/screener")
def api_screener() -> JSONResponse:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tables = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        if "fundamental_screener_50" not in tables:
            return JSONResponse({"rows": [], "error": "Screener cache not built yet"})
        df = con.execute("SELECT * FROM fundamental_screener_50 ORDER BY rank").df()
        return JSONResponse({"rows": json.loads(df.to_json(orient="records"))})
    finally:
        con.close()


@app.get("/api/compare")
def api_compare(symbols: str = Query(..., max_length=120)) -> JSONResponse:
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()][:5]
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        placeholders = ",".join("?" for _ in syms)
        df = con.execute(f"SELECT * FROM fundamental_screener_50 WHERE symbol IN ({placeholders})", syms).df()
        return JSONResponse({"rows": json.loads(df.to_json(orient="records"))})
    finally:
        con.close()


@app.get("/api/fx")
def api_fx() -> JSONResponse:
    rate = None
    try:
        import requests as _rq
        j = _rq.get("https://query1.finance.yahoo.com/v8/finance/chart/INR=X?range=1d&interval=1d", headers={"User-Agent": "Mozilla/5.0"}, timeout=6).json()
        rate = float(j["chart"]["result"][0]["meta"]["regularMarketPrice"])
    except Exception:
        con = duckdb.connect(str(DB_PATH), read_only=True)
        try:
            r = con.execute("SELECT last FROM macro_catalysts WHERE ticker IN ('USD/INR','INR=X')").fetchone()
            if r:
                rate = float(r[0])
        finally:
            con.close()
    return JSONResponse({"usdinr": round(rate, 4) if rate else None})


@app.get("/pro-desk", response_class=FileResponse)
def view_pro_desk() -> FileResponse:
    return _safe_file(BASE_DIR / "pro_desk.html", "text/html")


@app.get("/api/cost-calc")
def api_cost_calc(
    capital: float = Query(50000.0, ge=5000.0),
    risk_pct: float = Query(2.0, ge=0.25, le=5.0),
    segment: str = Query("options", pattern="^(delivery|intraday|futures|options)$"),
    buy: float = Query(200.0, gt=0),
    sell: float = Query(220.0, ge=0),
    qty: int = Query(65, ge=1),
    slippage: float = Query(0.5, ge=0.0),
) -> JSONResponse:
    return JSONResponse({
        "rates": cost_and_sizing.load_statutory_rates(),
        "sizing": cost_and_sizing.size_custom_capital(capital, risk_pct, buy, qty),
        "brokers": cost_and_sizing.calculate_all_brokers(segment, buy, sell, qty, slippage),
    })


@app.get("/api/scalper/status")
def api_scalper_status() -> JSONResponse:
    return JSONResponse(option_scalper.get_status())


@app.post("/api/scalper/config")
def api_scalper_config(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"config": option_scalper.save_config(payload)})


@app.post("/api/scalper/scan")
def api_scalper_scan(execute: bool = Query(False)) -> JSONResponse:
    return JSONResponse(option_scalper.scan_and_paper_execute(force_preview_only=not execute))


@app.get("/trader", response_class=FileResponse)
def view_trader_desk() -> FileResponse:
    return _safe_file(BASE_DIR / "trader_desk.html", "text/html")


@app.get("/api/trader/status")
def api_trader_status() -> JSONResponse:
    return JSONResponse(auto_trader_engine.get_dashboard_state())


@app.post("/api/trader/config")
def api_trader_config(payload: dict = Body(...)) -> JSONResponse:
    return JSONResponse(auto_trader_engine.save_config(payload))


@app.post("/api/trader/cycle")
def api_trader_cycle(payload: dict = Body(default={})) -> JSONResponse:
    return JSONResponse(
        auto_trader_engine.run_cycle(
            execute_if_ready=bool(payload.get("execute_if_ready", False)),
            manual_override=bool(payload.get("manual_override", False)),
        )
    )


@app.post("/api/trader/close")
def api_trader_close(payload: dict = Body(...)) -> JSONResponse:
    return JSONResponse(
        auto_trader_engine.manual_close(
            str(payload.get("trade_id", "")),
            str(payload.get("reason", "MANUAL_PROFIT_BOOK")),
        )
    )


@app.get("/api/pro-desk")
def api_pro_desk() -> JSONResponse:
    con = None
    for ro in (True, False):
        try:
            con = duckdb.connect(str(DB_PATH), read_only=ro)
            break
        except Exception:
            pass
    if con is None:
        raise HTTPException(status_code=503, detail="Database temporarily busy")
    try:
        tables = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        def _recs(tbl: str, sql: str | None = None) -> list[dict[str, Any]]:
            if tbl not in tables:
                return []
            df = con.execute(sql or f"SELECT * FROM {tbl}").df()
            return json.loads(df.to_json(orient="records"))

        reg_rows = _recs("market_regime_latest")
        if reg_rows:
            r0 = reg_rows[0]
            regime = {
                "regime": r0.get("regime"),
                "allowed_strategies": [x.strip() for x in str(r0.get("allowed_strategies") or "").split(",") if x.strip()],
                "blocked_strategies": [x.strip() for x in str(r0.get("blocked_strategies") or "").split(",") if x.strip()],
                "diagnostics": {
                    "dist_to_flip_pts": r0.get("dist_to_flip_pts"),
                    "size_multiplier": r0.get("size_multiplier"),
                },
            }
        else:
            regime = {}

        return JSONResponse({
            "regime": regime,
            "iv_rank": (_recs("india_vix_iv_rank") or [{}])[0],
            "preopen": (_recs("nse_preopen_summary") or [{}])[0],
            "multi_index_oc": _recs("multi_index_oc_summary", "SELECT * FROM multi_index_oc_summary ORDER BY symbol, dte"),
            "fo_ban": _recs("fo_secban"),
            "mwpl_top": _recs("fo_mwpl_combineoi", "SELECT * FROM fo_mwpl_combineoi LIMIT 12"),
            "val_percentiles": _recs("nifty50_val_percentiles"),
            "filings": _recs("filings_nlp_signals", "SELECT * FROM filings_nlp_signals LIMIT 30"),
            "governance_filings": _recs("nse_integrated_governance", "SELECT * FROM nse_integrated_governance ORDER BY is_nifty50 DESC, is_revised DESC LIMIT 25"),
            "early_announcements": _recs("nse_early_announcements", "SELECT * FROM nse_early_announcements ORDER BY is_nifty50 DESC LIMIT 20"),
            "data_gov_status": (_recs("data_gov_in_status") or [{}])[0],
            "rebalancing": _recs("index_rebalancing_calendar"),
            "attribution": cost_and_sizing.ensure_attribution_tables(read_only=True),
            "brokers": cost_and_sizing.broker_adapter_status(),
        })
    finally:
        con.close()


@app.get("/api/stock/{symbol}/opinion")
def api_stock_opinion(symbol: str) -> JSONResponse:
    sym = symbol.upper().strip()
    if sym in {"NIFTY", "NIFTY50", "BANKNIFTY", "NIFTYBANK", "FINNIFTY", "NIFTYIT"}:
        return JSONResponse(stock_opinion.compute_index_opinion(sym))
    try:
        dossier = stock_research.get_stock_dossier(sym)
        return JSONResponse(dossier.get("opinion") or stock_opinion.compute_stock_opinion(dossier))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/index-opinion/{index_key}")
def api_index_opinion(index_key: str) -> JSONResponse:
    try:
        return JSONResponse(stock_opinion.compute_index_opinion(index_key))
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/stock/{symbol}/ai-opinion")
def api_stock_ai_opinion(symbol: str) -> JSONResponse:
    sym = symbol.upper().strip()
    try:
        if sym in {"NIFTY", "NIFTY50", "BANKNIFTY", "NIFTYBANK", "FINNIFTY", "NIFTYIT"}:
            op = stock_opinion.compute_index_opinion(sym)
        else:
            dossier = stock_research.get_stock_dossier(sym)
            op = dossier.get("opinion") or stock_opinion.compute_stock_opinion(dossier)
        ai_res = stock_opinion.generate_ai_second_opinion(op)
        return JSONResponse(ai_res)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/live-pulse")
def api_live_pulse() -> JSONResponse:
    p_path = DATA_DIR / "live_pulse.json"
    if p_path.exists():
        return JSONResponse(json.loads(p_path.read_text(encoding="utf-8")))
    import live_free_stream
    return JSONResponse(live_free_stream.poll_once())


@app.get("/constitution", response_class=HTMLResponse)
def view_constitution() -> HTMLResponse:
    import html as _html
    md_path = BASE_DIR / "KAUTILYA_CONSTITUTION.md"
    raw = md_path.read_text(encoding="utf-8") if md_path.exists() else "Constitution file not found."
    # Lightweight clean markdown-to-HTML rendering
    lines = []
    for ln in raw.splitlines():
        s = _html.escape(ln)
        if ln.startswith("# "):
            lines.append(f"<h1>{s[2:]}</h1>")
        elif ln.startswith("## "):
            lines.append(f"<h2>{s[3:]}</h2>")
        elif ln.startswith("### "):
            lines.append(f"<h3>{s[4:]}</h3>")
        elif ln.startswith("> "):
            lines.append(f"<blockquote>{s[2:]}</blockquote>")
        elif ln.strip() == "---":
            lines.append("<hr/>")
        elif ln.startswith("- "):
            lines.append(f"<li>{s[2:]}</li>")
        elif ln.strip().startswith("|"):
            lines.append(f"<div class='trow'>{s}</div>")
        elif ln.strip():
            lines.append(f"<p>{s}</p>")
    body = "\n".join(lines).replace("**", "")
    # Bold markdown labels lightly
    import re as _re
    body = _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", "\n".join(lines))
    body = _re.sub(r"`(.+?)`", r"<code>\1</code>", body)
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8"/><title>Kautilya Constitution</title>
    <style>body{{margin:0;padding:28px 32px;background:#050914;color:#e2e8f0;font-family:Inter,-apple-system,sans-serif;line-height:1.65;max-width:980px}}
    h1{{color:#22d3ee;margin-top:0;border-bottom:2px solid rgba(34,211,238,.35);padding-bottom:8px}}
    h2{{color:#93c5fd;margin-top:26px}} h3{{color:#fbbf24;margin-top:16px}}
    blockquote{{margin:14px 0;padding:14px 18px;border-left:4px solid #34d399;background:rgba(52,211,153,.09);border-radius:0 10px 10px 0;color:#d1fae5;font-size:1.02rem}}
    li{{margin:6px 0 6px 18px}} code{{background:#0f172a;color:#67e8f9;padding:2px 6px;border-radius:5px;font-size:.86em}}
    .trow{{font-family:monospace;font-size:.82rem;color:#cbd5e1;padding:3px 0}} hr{{border:none;border-top:1px solid rgba(148,163,184,.2);margin:22px 0}}
    </style></head><body>{body}</body></html>""")


@app.get("/static/{filename}")
def serve_static(filename: str) -> FileResponse:
    safe = Path(filename).name
    p = BASE_DIR / "static" / safe
    if not p.is_file():
        raise HTTPException(status_code=404, detail="Static asset not found")
    ext_map = {".js": "application/javascript", ".svg": "image/svg+xml", ".css": "text/css"}
    return FileResponse(p, media_type=ext_map.get(p.suffix))


@app.get("/tv", response_class=FileResponse)
def view_tv_studio() -> FileResponse:
    return _safe_file(BASE_DIR / "tv_studio.html", "text/html")


_TV_STATE_PATH = DATA_DIR / "tv_user_state.json"


class TvStatePayload(BaseModel):
    drawings: dict[str, Any] = {}
    alerts: list[dict[str, Any]] = []
    layout: dict[str, Any] = {}


@app.get("/api/tv/state")
def api_tv_get_state() -> JSONResponse:
    if _TV_STATE_PATH.exists():
        return JSONResponse(json.loads(_TV_STATE_PATH.read_text(encoding="utf-8")))
    return JSONResponse({"drawings": {}, "alerts": [], "layout": {}})


@app.post("/api/tv/state")
def api_tv_save_state(payload: TvStatePayload) -> JSONResponse:
    _TV_STATE_PATH.write_text(json.dumps(payload.model_dump(), indent=2), encoding="utf-8")
    return JSONResponse({"saved": True, "updated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST")})


def _fetch_tv_candles_sync(symbol: str, tf: str, kind: str = "auto", identifier: str = "") -> dict[str, Any]:
    """Unified TradingView-format OHLCV loader (epoch seconds) across Stocks, Indices, Futures & Options."""
    sym = (symbol or "NIFTY50").upper().strip().replace(" ", "").replace("-", "")
    candles: list[dict[str, Any]] = []
    levels: dict[str, Any] = {}

    if kind == "deriv" or identifier:
        ident = identifier or sym
        iv_map = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30}
        iv = iv_map.get(tf, 5)
        raw = deriv_charts.get_derivative_candlesticks(ident, interval_min=iv)
        # Convert 'DD Mon HH:MM' back to monotonic epoch seconds using current year
        yr = dt.date.today().year
        for pt in raw.get("points") or []:
            try:
                t_obj = dt.datetime.strptime(f"{pt['date']} {yr}", "%d %b %H:%M %Y")
                ts_s = int(t_obj.replace(tzinfo=dt.timezone.utc).timestamp())
            except Exception:
                continue
            candles.append({
                "time": ts_s,
                "open": pt["open"],
                "high": pt["high"],
                "low": pt["low"],
                "close": pt["close"],
                "value": pt.get("volume", 0),
            })
        if raw.get("prev_close"):
            levels["prev_close"] = raw["prev_close"]
        return {"symbol": ident, "tf": tf, "kind": "deriv", "candles": candles, "levels": levels, "ticks": raw.get("tick_count", 0)}

    # Index / Equity via Yahoo Finance (supports intraday 5m/15m/60m + daily 1D/1Y/5Y)
    yf_sym, display = stock_research._INDEX_YF_MAP.get(sym, (f"{sym}.NS", sym))
    tf_map = {
        "1m": ("1d", "1m"),
        "5m": ("5d", "5m"),
        "15m": ("1mo", "15m"),
        "30m": ("1mo", "30m"),
        "1H": ("3mo", "60m"),
        "1D": ("2y", "1d"),
        "5Y": ("5y", "1d"),
    }
    rng, iv = tf_map.get(tf, ("2y", "1d"))
    try:
        import requests as _rq
        j = _rq.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{_rq.utils.quote(yf_sym)}?range={rng}&interval={iv}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=12,
        ).json()
        res = j["chart"]["result"][0]
        ts_list = res["timestamp"]
        q = res["indicators"]["quote"][0]
        seen_t: set[int] = set()
        for i in range(len(ts_list)):
            o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
            if None in (o, h, l, c):
                continue
            t_sec = int(ts_list[i])
            if iv == "1d":
                # Date-aligned UTC midnight for clean daily axis
                t_sec = int(dt.datetime.fromtimestamp(t_sec, tz=dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            if t_sec in seen_t:
                continue
            seen_t.add(t_sec)
            candles.append({
                "time": t_sec,
                "open": round(float(o), 2),
                "high": round(float(h), 2),
                "low": round(float(l), 2),
                "close": round(float(c), 2),
                "value": int(q["volume"][i] or 0),
            })
    except Exception:
        pass

    # Attach real Nifty 50 options GEX levels for NIFTY 50 chart overlays
    if sym in ("NIFTY", "NIFTY50", "^NSEI"):
        ms_p = DATA_DIR / "microstructure" / "microstructure_summary.json"
        if ms_p.exists():
            l5 = json.loads(ms_p.read_text(encoding="utf-8")).get("layer_5_options_greeks_gex") or {}
            levels = {
                "gamma_flip": l5.get("gamma_flip_level"),
                "call_wall": l5.get("call_wall_strike"),
                "put_wall": l5.get("put_wall_strike"),
                "max_pain": l5.get("max_pain"),
            }
    return {"symbol": display, "tf": tf, "kind": "equity_index", "candles": candles, "levels": levels}


@app.get("/api/tv/candles")
def api_tv_candles(
    symbol: str = Query("NIFTY50"),
    tf: str = Query("1D"),
    kind: str = Query("auto"),
    identifier: str = Query(""),
) -> JSONResponse:
    return JSONResponse(_fetch_tv_candles_sync(symbol, tf, kind=kind, identifier=identifier))


@app.websocket("/ws/chart")
async def ws_chart_stream(ws: WebSocket) -> None:
    await ws.accept()
    try:
        cfg = await ws.receive_json()
        sym = cfg.get("symbol", "NIFTY50")
        tf = cfg.get("tf", "1D")
        kind = cfg.get("kind", "auto")
        ident = cfg.get("identifier", "")
        import live_free_stream
        while True:
            mh = live_free_stream.is_nse_market_hours()
            data = await asyncio.to_thread(_fetch_tv_candles_sync, sym, tf, kind, ident)
            last_bar = data["candles"][-1] if data["candles"] else None
            await ws.send_json({
                "type": "bar_update",
                "symbol": data["symbol"],
                "market_hours": mh,
                "server_time": dt.datetime.now().strftime("%H:%M:%S IST"),
                "last_bar": last_bar,
            })
            await asyncio.sleep(15 if mh else 45)
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await ws.close()
        except Exception:
            pass


@app.get("/files/{filename}")
def download_file(filename: str) -> FileResponse:
    # Restrict strictly to workspace root markdown/csv or data/*.xlsx
    safe_name = Path(filename).name
    for candidate in [DATA_DIR / safe_name, BASE_DIR / safe_name]:
        if candidate.is_file() and candidate.suffix.lower() in {".xlsx", ".csv", ".md", ".pdf"}:
            return FileResponse(candidate, filename=safe_name)
    raise HTTPException(status_code=404, detail="File not found")


@app.get("/downloads", response_class=HTMLResponse)
def view_downloads() -> HTMLResponse:
    files = sorted(
        list(DATA_DIR.glob("*.xlsx")) + [BASE_DIR / "DESK_DECISION_BRIEF.md", DATA_DIR / "heatmap_report.md"],
        key=lambda p: p.name,
    )
    items = "".join(
        f'<tr><td><strong>{p.name}</strong></td><td class="num">{p.stat().st_size/1024:.1f} KB</td>'
        f'<td>{dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%d-%b-%Y %H:%M")}</td>'
        f'<td><a class="btn" href="/files/{p.name}">Download</a></td></tr>'
        for p in files if p.is_file()
    )
    return HTMLResponse(f"""<!DOCTYPE html><html><head><meta charset="utf-8"/><style>
      body{{margin:0;padding:24px;background:#070c1a;color:#eef2ff;font-family:Inter,-apple-system,sans-serif}}
      h2{{margin:0 0 14px}} table{{width:100%;border-collapse:collapse;background:#0f172a;border-radius:12px;overflow:hidden}}
      th,td{{padding:11px 14px;border-bottom:1px solid rgba(148,163,184,0.16);text-align:left;font-size:.88rem}}
      th{{color:#94a3b8}} .num{{text-align:right;font-variant-numeric:tabular-nums}}
      .btn{{background:linear-gradient(135deg,#60a5fa,#22d3ee);color:#06101f;text-decoration:none;padding:6px 12px;border-radius:8px;font-weight:700;font-size:.8rem}}
    </style></head><body><h2>All Excel Master Workbooks &amp; Reports</h2>
    <table><thead><tr><th>File</th><th class="num">Size</th><th>Modified</th><th>Action</th></tr></thead><tbody>{items}</tbody></table></body></html>""")


@app.get("/sql", response_class=HTMLResponse)
def view_sql() -> HTMLResponse:
    return HTMLResponse("""<!DOCTYPE html><html><head><meta charset="utf-8"/><style>
      body{margin:0;padding:24px;background:#070c1a;color:#eef2ff;font-family:Inter,-apple-system,sans-serif}
      textarea{width:100%;height:90px;background:#0f172a;color:#67e8f9;border:1px solid #334155;border-radius:10px;padding:12px;font-family:monospace;font-size:.88rem}
      button{margin-top:8px;background:linear-gradient(135deg,#60a5fa,#22d3ee);color:#06101f;border:none;padding:8px 16px;border-radius:8px;font-weight:700;cursor:pointer}
      .chip{display:inline-block;margin:6px 6px 0 0;padding:5px 10px;background:#17213a;border:1px solid #334155;border-radius:999px;font-size:.76rem;cursor:pointer;color:#cbd5e1}
      table{width:100%;border-collapse:collapse;margin-top:14px;font-size:.79rem;background:#0f172a}
      th,td{padding:6px 8px;border-bottom:1px solid #1e293b;text-align:left;white-space:nowrap} th{color:#94a3b8}
      #out{overflow-x:auto}
    </style></head><body>
    <h2>Kautilya Market Data Explorer (Read-Only)</h2>
    <textarea id="q">SELECT symbol, p_change, delivery_pct, deliv_value_cr, signal FROM whale_delivery_anomalies WHERE signal != 'NORMAL' ORDER BY deliv_value_cr DESC</textarea>
    <div><button onclick="runQ()">Run Query</button>
      <span class="chip" onclick="setQ('SHOW TABLES')">All Datasets</span>
      <span class="chip" onclick="setQ('SELECT * FROM trade_journal_50k')">Trade Journal</span>
      <span class="chip" onclick="setQ('SELECT * FROM gift_nifty_live_book ORDER BY level')">GIFT 5-Depth</span>
      <span class="chip" onclick="setQ('SELECT * FROM whale_block_deals ORDER BY deal_value_cr DESC LIMIT 15')">Block Deals</span>
      <span class="chip" onclick="setQ('SELECT * FROM agent_decisions_latest')">Desk Signals</span>
      <span class="chip" onclick="setQ('SELECT * FROM risk_rules_50k')">Risk Rules</span>
    </div>
    <div id="out"></div>
    <script>
      function setQ(s){document.getElementById('q').value=s;runQ();}
      async function runQ(){
        const res=await fetch('/api/sql?q='+encodeURIComponent(document.getElementById('q').value));
        const j=await res.json();
        if(!res.ok){document.getElementById('out').innerHTML='<p style="color:#f87171">'+j.detail+'</p>';return;}
        const head=j.columns.map(c=>'<th>'+c+'</th>').join('');
        const body=j.rows.map(r=>'<tr>'+j.columns.map(c=>'<td>'+(r[c]??'')+'</td>').join('')+'</tr>').join('');
        document.getElementById('out').innerHTML='<table><thead><tr>'+head+'</tr></thead><tbody>'+body+'</tbody></table>';
      }
      runQ();
    </script></body></html>""")


@app.get("/", response_class=HTMLResponse)
def portal_home() -> HTMLResponse:
    return HTMLResponse("""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Kautilya — Institutional Market Intelligence</title>
<link rel="stylesheet" href="/static/kautilya.css"/>
<style>
  html,body{margin:0;height:100%;background:var(--k-bg);color:var(--k-text);overflow:hidden}
  .layout{display:flex;height:100vh;width:100vw}

  /* Collapsible Pro Left Rail (Linear × Koyfin) */
  .side{width:232px;min-width:232px;background:var(--k-s1);border-right:1px solid var(--k-border);display:flex;flex-direction:column;padding:12px 10px;gap:2px;transition:width .18s ease,min-width .18s ease;overflow-x:hidden;overflow-y:auto}
  .side.mini{width:60px;min-width:60px;padding:12px 8px}
  .brand{display:flex;align-items:center;justify-content:space-between;padding:4px 6px 12px;border-bottom:1px solid var(--k-border);margin-bottom:6px;gap:6px}
  .brand-left{display:flex;align-items:center;gap:9px;min-width:0}
  .logo{width:28px;height:28px;min-width:28px;border-radius:8px;background:linear-gradient(135deg,#4f8cff,#2bd4e8);color:#06101f;font-weight:900;font-size:.92rem;display:flex;align-items:center;justify-content:center;letter-spacing:-.04em}
  .brand h1{margin:0;font-size:.98rem;font-weight:800;letter-spacing:-.01em;color:var(--k-text);white-space:nowrap}
  .brand .tag{font-size:.62rem;letter-spacing:.09em;color:var(--k-cyan);font-weight:700;text-transform:uppercase;white-space:nowrap}
  .side.mini .brand-txt,.side.mini .grp,.side.mini .nlbl,.side.mini .actions{display:none}
  .rail-toggle{background:transparent;border:1px solid var(--k-border);color:var(--k-muted);width:24px;height:24px;border-radius:6px;cursor:pointer;font-size:.72rem;display:flex;align-items:center;justify-content:center;flex-shrink:0}
  .rail-toggle:hover{color:var(--k-text);border-color:var(--k-border-hi)}

  .grp{font-size:.61rem;font-weight:700;letter-spacing:.09em;color:var(--k-muted);text-transform:uppercase;padding:10px 10px 4px;white-space:nowrap}
  .nav-btn{display:flex;align-items:center;gap:9px;padding:7px 10px;border-radius:8px;border:1px solid transparent;background:transparent;color:var(--k-text-2);font-weight:600;font-size:.79rem;cursor:pointer;text-align:left;transition:background .12s,color .12s;white-space:nowrap;width:100%}
  .nav-btn .ico{width:18px;text-align:center;font-size:.92rem;flex-shrink:0}
  .nav-btn:hover{background:var(--k-s2);color:var(--k-text)}
  .nav-btn.active{background:var(--k-s3);color:#fff;border-color:var(--k-border-hi);box-shadow:inset 3px 0 0 var(--k-accent)}
  body.k-light .nav-btn.active{color:var(--k-accent)}

  .actions{margin-top:auto;padding-top:10px;border-top:1px solid var(--k-border);display:flex;flex-direction:column;gap:5px}
  .act{padding:6px 10px;border-radius:7px;border:1px solid var(--k-border);background:var(--k-s2);color:var(--k-text-2);font-size:.73rem;font-weight:600;cursor:pointer;text-align:left;transition:.14s}
  .act:hover{border-color:var(--k-border-hi);color:var(--k-text);background:var(--k-s3)}
  .job{font-size:.67rem;color:var(--k-muted);padding:5px 8px;background:rgba(0,0,0,.22);border-radius:6px;white-space:pre-wrap;min-height:26px}

  /* Main Area + Live Ticker Ribbon */
  .main{flex:1;display:flex;flex-direction:column;height:100vh;overflow:hidden;min-width:0}
  .topbar{height:44px;min-height:44px;background:var(--k-s1);border-bottom:1px solid var(--k-border);display:flex;align-items:center;justify-content:space-between;padding:0 12px;gap:10px}
  .tape{display:flex;align-items:center;gap:6px;overflow-x:auto;min-width:0;scrollbar-width:none}
  .tape::-webkit-scrollbar{display:none}
  .tchip{display:flex;align-items:center;gap:5px;padding:4px 9px;border-radius:7px;background:var(--k-s2);border:1px solid var(--k-border);font-size:.72rem;cursor:pointer;white-space:nowrap;font-variant-numeric:tabular-nums;transition:border-color .14s}
  .tchip:hover{border-color:var(--k-border-hi)}
  .tchip .tn{color:var(--k-muted);font-weight:700;font-size:.66rem;letter-spacing:.03em}
  .tchip .tv{color:var(--k-text);font-weight:700}
  .tchip .tc.up{color:var(--k-pos);font-weight:700}
  .tchip .tc.dn{color:var(--k-neg);font-weight:700}

  .tools{display:flex;align-items:center;gap:6px;flex-shrink:0}
  .tb-btn{background:var(--k-s2);border:1px solid var(--k-border);color:var(--k-text-2);padding:5px 9px;border-radius:7px;font-size:.72rem;font-weight:600;cursor:pointer;display:flex;align-items:center;gap:5px;white-space:nowrap}
  .tb-btn:hover{border-color:var(--k-border-hi);color:var(--k-text)}
  .health-pill{display:flex;align-items:center;gap:5px;padding:4px 9px;border-radius:999px;font-size:.68rem;font-weight:700;cursor:pointer;border:1px solid var(--k-border);background:var(--k-s2);white-space:nowrap}
  .hdot{width:7px;height:7px;border-radius:50%;background:var(--k-pos);box-shadow:0 0 8px var(--k-pos)}
  .hdot.stale{background:var(--k-neg);box-shadow:0 0 8px var(--k-neg)}
  .hdot.closed{background:var(--k-warn);box-shadow:none}
  iframe{flex:1;width:100%;border:none;background:var(--k-bg)}

  /* Modals */
  .overlay{position:fixed;inset:0;background:rgba(4,7,14,.78);backdrop-filter:blur(8px);z-index:9999;display:none;align-items:flex-start;justify-content:center;padding-top:10vh}
  .overlay.open{display:flex}
  .modal-card{width:92vw;max-width:600px;background:var(--k-s1);border:1px solid var(--k-border-hi);border-radius:14px;padding:14px 16px;box-shadow:0 28px 80px rgba(0,0,0,.65);color:var(--k-text)}
  .cmd-inp{width:100%;background:var(--k-bg);border:1px solid var(--k-border);color:var(--k-text);padding:11px 14px;border-radius:9px;font-size:.92rem;font-weight:600;outline:none}
  .cmd-inp:focus{border-color:var(--k-accent)}
  .cmd-row{padding:8px 10px;border-radius:7px;cursor:pointer;display:flex;justify-content:space-between;align-items:center;font-size:.8rem;border-bottom:1px solid var(--k-border)}
  .cmd-row:hover{background:var(--k-s2)}
  .sc-grid{display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:.78rem;margin-top:8px}
  .sc-row{display:flex;justify-content:space-between;padding:5px 8px;background:var(--k-s2);border-radius:6px}
</style></head><body>
<div class="layout">
  <aside class="side" id="rail">
    <div class="brand">
      <div class="brand-left">
        <div class="logo">K</div>
        <div class="brand-txt"><h1>Kautilya</h1><div class="tag">Pro Terminal</div></div>
      </div>
      <button class="rail-toggle" onclick="toggleRail()" title="Collapse / Expand Sidebar (Alt+S)">‹</button>
    </div>

    <div class="grp">Desk</div>
    <button class="nav-btn active" data-url="/command-center" title="Kautilya Desk (Alt+1)"><span class="ico">⚡</span><span class="nlbl">Kautilya Desk</span></button>
    <button class="nav-btn" data-url="/trader" title="Profit Desk (NIFTY 50 Option Buying)"><span class="ico">🎯</span><span class="nlbl">Profit Desk</span></button>
    <button class="nav-btn" data-url="/pro-desk" title="Quant Gate & Filings (Alt+2)"><span class="ico">🛡</span><span class="nlbl">Quant Gate &amp; Filings</span></button>

    <div class="grp">Research</div>
    <button class="nav-btn" data-url="/stock" title="Fundamental Research (Alt+3)"><span class="ico">🔍</span><span class="nlbl">Fundamental Research</span></button>
    <button class="nav-btn" data-url="/screener" title="Screener & Compare (Alt+4)"><span class="ico">▦</span><span class="nlbl">Screener &amp; Compare</span></button>
    <button class="nav-btn" data-url="/portfolio" title="Portfolio Lab & X-Ray (Alt+5)"><span class="ico">💼</span><span class="nlbl">Portfolio Lab &amp; X-Ray</span></button>

    <div class="grp">Derivatives &amp; Charts</div>
    <button class="nav-btn" data-url="/tv" title="TradingView Studio (Alt+6)"><span class="ico">📺</span><span class="nlbl">TradingView Studio</span></button>
    <button class="nav-btn" data-url="/charts" title="Charts Terminal (Alt+7)"><span class="ico">📈</span><span class="nlbl">Charts Terminal</span></button>
    <button class="nav-btn" data-url="/orderbook" title="Live 5-Depth Book (Alt+8)"><span class="ico">📊</span><span class="nlbl">Live 5-Depth Book</span></button>
    <button class="nav-btn" data-url="/microstructure" title="Greeks, GEX & Futures"><span class="ico">🧬</span><span class="nlbl">Greeks, GEX &amp; Futures</span></button>
    <button class="nav-btn" data-url="/heatmap" title="Index & Sector Heatmaps"><span class="ico">🔥</span><span class="nlbl">Index Heatmaps</span></button>

    <div class="grp">System &amp; Rules</div>
    <button class="nav-btn" data-url="/sql" title="Market Data Explorer"><span class="ico">🗄</span><span class="nlbl">Data Explorer</span></button>
    <button class="nav-btn" data-url="/downloads" title="Reports & Exports"><span class="ico">📥</span><span class="nlbl">Reports &amp; Exports</span></button>
    <button class="nav-btn" data-url="/constitution" title="Kautilya Constitution"><span class="ico">📜</span><span class="nlbl">Constitution</span></button>

    <div class="actions">
      <button class="act" onclick="trigger('quick')">↻ Quick Market Refresh</button>
      <button class="act" onclick="trigger('live')">🚀 Full Data Refresh</button>
      <button class="act" onclick="trigger('ai')">⚖ Refresh Insights</button>
      <div class="job" id="jobBox">Ready</div>
    </div>
  </aside>

  <main class="main">
    <div class="topbar">
      <div class="tape" id="liveTape">
        <div class="tchip" onclick="goNav('/tv?symbol=NIFTY50&tf=1D')" title="Click to open in TradingView Studio"><span class="tn">NIFTY 50</span><span class="tv" id="tN50">—</span><span class="tc" id="cN50"></span></div>
        <div class="tchip" onclick="goNav('/tv?symbol=BANKNIFTY&tf=1D')"><span class="tn">BANKNIFTY</span><span class="tv" id="tBN">—</span><span class="tc" id="cBN"></span></div>
        <div class="tchip" onclick="goNav('/tv?symbol=FINNIFTY&tf=1D')"><span class="tn">FINNIFTY</span><span class="tv" id="tFN">—</span><span class="tc" id="cFN"></span></div>
        <div class="tchip" onclick="goNav('/tv?symbol=NIFTYIT&tf=1D')"><span class="tn">NIFTY IT</span><span class="tv" id="tIT">—</span><span class="tc" id="cIT"></span></div>
        <div class="tchip" onclick="goNav('/pro-desk')"><span class="tn">VIX</span><span class="tv" id="tVix">—</span><span class="tc" id="cVix"></span></div>
        <div class="tchip" onclick="goNav('/orderbook')"><span class="tn">GIFT</span><span class="tv" id="tGift">—</span></div>
        <div class="tchip" onclick="goNav('/sql')"><span class="tn">DATASETS</span><span class="tv" id="mTbl">—</span></div>
      </div>
      <div class="tools">
        <button class="tb-btn" onclick="openCmdK()">🔍 Search <kbd class="k-kbd">Ctrl+K</kbd></button>
        <select id="unitSel" onchange="setUnit(this.value)" title="Currency & Units" class="tb-btn" style="padding:4px 7px">
          <option value="INR_CR">₹ Cr</option>
          <option value="INR_L">₹ Lakh</option>
          <option value="USD_M">$ M</option>
        </select>
        <button class="tb-btn" onclick="toggleTheme()" title="Toggle Dark / Light Theme">◐</button>
        <button class="tb-btn" onclick="openShortcuts()" title="Keyboard Shortcuts (?)">?</button>
        <div class="health-pill" id="healthPill" onclick="openHealthModal()" title="Live Feed & System Health">
          <span class="hdot" id="hDot"></span><span id="hTxt">LIVE</span>
        </div>
      </div>
    </div>
    <iframe id="frame" src="/command-center"></iframe>
  </main>
</div>

<!-- UNIVERSAL CTRL+K COMMAND PALETTE -->
<div class="overlay" id="cmdK" onclick="if(event.target===this) closeCmdK()">
  <div class="modal-card">
    <input id="cmdInp" class="cmd-inp" placeholder="Jump to stock, index, or workspace (e.g. RELIANCE, NIFTY50, tv, screener)..." autocomplete="off"/>
    <div id="cmdRes" style="margin-top:8px;max-height:340px;overflow-y:auto"></div>
    <div style="margin-top:8px;font-size:.68rem;color:var(--k-muted);display:flex;justify-content:space-between">
      <span>Enter or click to jump · Prefix <code>tv:</code> to open straight in TradingView Studio</span><span>Esc</span>
    </div>
  </div>
</div>

<!-- SYSTEM HEALTH MODAL -->
<div class="overlay" id="healthModal" onclick="if(event.target===this) this.classList.remove('open')">
  <div class="modal-card" style="max-width:680px">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px">
      <strong>System Health &amp; Feed Diagnostics</strong>
      <button class="tb-btn" onclick="document.getElementById('healthModal').classList.remove('open')">✕</button>
    </div>
    <div id="healthBody" style="font-size:.78rem;line-height:1.55">Loading...</div>
  </div>
</div>

<!-- KEYBOARD SHORTCUTS MODAL -->
<div class="overlay" id="scModal" onclick="if(event.target===this) this.classList.remove('open')">
  <div class="modal-card" style="max-width:500px">
    <div style="display:flex;justify-content:space-between;align-items:center"><strong>Keyboard Shortcuts</strong><button class="tb-btn" onclick="document.getElementById('scModal').classList.remove('open')">✕</button></div>
    <div class="sc-grid">
      <div class="sc-row"><span>Command Palette</span><kbd class="k-kbd">Ctrl+K</kbd></div>
      <div class="sc-row"><span>Toggle Sidebar</span><kbd class="k-kbd">Alt+S</kbd></div>
      <div class="sc-row"><span>Kautilya Desk</span><kbd class="k-kbd">Alt+1</kbd></div>
      <div class="sc-row"><span>Quant Gate</span><kbd class="k-kbd">Alt+2</kbd></div>
      <div class="sc-row"><span>Fundamental</span><kbd class="k-kbd">Alt+3</kbd></div>
      <div class="sc-row"><span>Screener</span><kbd class="k-kbd">Alt+4</kbd></div>
      <div class="sc-row"><span>Portfolio Lab</span><kbd class="k-kbd">Alt+5</kbd></div>
      <div class="sc-row"><span>TradingView Studio</span><kbd class="k-kbd">Alt+6</kbd></div>
      <div class="sc-row"><span>Charts Terminal</span><kbd class="k-kbd">Alt+7</kbd></div>
      <div class="sc-row"><span>5-Depth Book</span><kbd class="k-kbd">Alt+8</kbd></div>
    </div>
  </div>
</div>

<script>
  const frame=document.getElementById('frame');
  const rail=document.getElementById('rail');
  function goNav(url){
    const base=url.split('?')[0];
    document.querySelectorAll('.nav-btn').forEach(x=>x.classList.toggle('active', x.dataset.url===base));
    frame.src=url;
  }
  document.querySelectorAll('.nav-btn').forEach(b=>{ b.onclick=()=>goNav(b.dataset.url); });

  function toggleRail(){
    rail.classList.toggle('mini');
    localStorage.setItem('kautilya_rail_mini', rail.classList.contains('mini')?'1':'0');
  }
  if(localStorage.getItem('kautilya_rail_mini')==='1') rail.classList.add('mini');

  function toggleTheme(){
    document.body.classList.toggle('k-light');
    localStorage.setItem('kautilya_theme', document.body.classList.contains('k-light')?'light':'dark');
  }
  if(localStorage.getItem('kautilya_theme')==='light') document.body.classList.add('k-light');

  window.KAUTILYA_FX=null;
  fetch('/api/fx').then(r=>r.json()).then(j=>{ window.KAUTILYA_FX=j.usdinr; }).catch(()=>{});
  function setUnit(u){
    localStorage.setItem('kautilya_unit', u);
    try{ frame.contentWindow.postMessage({type:'kautilya_unit', unit:u, usdinr:window.KAUTILYA_FX}, '*'); }catch(e){}
  }
  const savedU=localStorage.getItem('kautilya_unit'); if(savedU) document.getElementById('unitSel').value=savedU;

  // Command Palette (stocks + indices + workspaces)
  const QUICK_CMDS=[
    {label:'📺 TradingView Studio', url:'/tv', tag:'WORKSPACE'},
    {label:'⚡ Kautilya Desk', url:'/command-center', tag:'WORKSPACE'},
    {label:'🛡 Quant Gate & Filings', url:'/pro-desk', tag:'WORKSPACE'},
    {label:'▦ Screener & Peer Compare', url:'/screener', tag:'WORKSPACE'},
    {label:'💼 Portfolio Lab & X-Ray', url:'/portfolio', tag:'WORKSPACE'},
    {label:'📜 Kautilya Constitution', url:'/constitution', tag:'DOCS'},
  ];
  const cmdK=document.getElementById('cmdK'), cmdInp=document.getElementById('cmdInp'), cmdRes=document.getElementById('cmdRes');
  let kTimer=null;
  function openCmdK(){ cmdK.classList.add('open'); cmdInp.value=''; cmdInp.focus(); runCmdSearch(''); }
  function closeCmdK(){ cmdK.classList.remove('open'); }
  function openShortcuts(){ document.getElementById('scModal').classList.add('open'); }
  async function runCmdSearch(raw){
    const isTv=raw.toLowerCase().startsWith('tv:');
    const q=isTv?raw.slice(3).trim():raw;
    const r=await (await fetch('/api/stock-search?q='+encodeURIComponent(q))).json();
    const wHits=q?QUICK_CMDS.filter(c=>c.label.toLowerCase().includes(q.toLowerCase())):QUICK_CMDS.slice(0,4);
    const sHits=(r.results||[]).slice(0,8).map(x=>`<div class="cmd-row" onclick="jumpSym('${x.symbol}',${isTv})"><span><strong>${x.symbol}</strong> · <span style="color:var(--k-muted)">${x.name}</span></span><span style="display:flex;gap:6px"><button class="tb-btn" style="padding:2px 6px;font-size:.66rem" onclick="event.stopPropagation();jumpSym('${x.symbol}',true)">📺 TV</button><span style="font-size:.66rem;padding:2px 6px;border-radius:999px;background:var(--k-s3);color:var(--k-cyan)">${x.series}</span></span></div>`).join('');
    const wHtml=wHits.map(c=>`<div class="cmd-row" onclick="closeCmdK();goNav('${c.url}')"><span>${c.label}</span><span style="font-size:.64rem;color:var(--k-muted)">${c.tag}</span></div>`).join('');
    cmdRes.innerHTML=wHtml+sHits;
  }
  function jumpSym(sym, toTv=false){ closeCmdK(); goNav(toTv?`/tv?symbol=${encodeURIComponent(sym)}&tf=1D`:`/stock?sym=${encodeURIComponent(sym)}`); }
  cmdInp.addEventListener('input', ()=>{ clearTimeout(kTimer); kTimer=setTimeout(()=>runCmdSearch(cmdInp.value.trim()), 140); });
  cmdInp.addEventListener('keydown', e=>{ if(e.key==='Enter'&&cmdInp.value.trim()){ const raw=cmdInp.value.trim(); const isTv=raw.toLowerCase().startsWith('tv:'); jumpSym((isTv?raw.slice(3):raw).trim().toUpperCase(), isTv); } });

  const ALT_MAP={'1':'/command-center','2':'/pro-desk','3':'/stock','4':'/screener','5':'/portfolio','6':'/tv','7':'/charts','8':'/orderbook'};
  document.addEventListener('keydown', e=>{
    if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){ e.preventDefault(); openCmdK(); }
    if(e.altKey&&e.key.toLowerCase()==='s'){ e.preventDefault(); toggleRail(); }
    if(e.altKey&&ALT_MAP[e.key]){ e.preventDefault(); goNav(ALT_MAP[e.key]); }
    if(e.key==='?' && document.activeElement.tagName!=='INPUT' && document.activeElement.tagName!=='TEXTAREA') openShortcuts();
    if(e.key==='Escape'){ closeCmdK(); document.getElementById('scModal').classList.remove('open'); document.getElementById('healthModal').classList.remove('open'); }
  });

  async function trigger(mode){
    document.getElementById('jobBox').textContent='Starting '+mode+'...';
    const j=await (await fetch('/api/refresh?mode='+mode,{method:'POST'})).json();
    document.getElementById('jobBox').textContent=j.started?('Running: '+mode):j.reason;
  }

  async function openHealthModal(){
    document.getElementById('healthModal').classList.add('open');
    const h=await (await fetch('/api/health')).json();
    const lim=Object.entries(h.rate_limiter||{}).map(([k,v])=>`<div><strong>${k}</strong>: ${v.used_1m}/${v.cap_1m}/m (${v.pct_1m}%) · 429s=${v.http_429} · cache=${v.cache_hits}</div>`).join('');
    document.getElementById('healthBody').innerHTML=`
      <div><strong>Feed Mode:</strong> ${h.feed?.mode} · <strong>Status:</strong> ${h.feed?.market_status} · <strong>Age:</strong> ${h.feed?.feed_age_sec??'—'}s · <strong>Reconnects:</strong> ${h.feed?.reconnect_count}</div>
      <div style="margin:6px 0"><strong>Single Writer:</strong> flushed=${h.writer?.total_ticks_written} ticks (${h.writer?.total_flushes} batches) · retention=${h.writer?.retention_days_raw_ticks}d · last=${h.writer?.last_write_ist||'—'}</div>
      <div style="margin:6px 0"><strong>Disk Free:</strong> ${h.disk?.free_gb} GB / ${h.disk?.total_gb} GB (${h.disk?.drive}) · <strong>LLM Queue:</strong> ${h.llm_usage?.queued_jobs}</div>
      <div style="margin-top:8px;padding-top:8px;border-top:1px solid var(--k-border)"><strong>Rate Limiter (≤70% Safety Cap):</strong>${lim}</div>`;
  }

  const prevPx={};
  function paintChip(vId, cId, val, pct){
    const ve=document.getElementById(vId), ce=document.getElementById(cId);
    if(!ve||val==null) return;
    const old=prevPx[vId]; prevPx[vId]=val;
    ve.textContent=Number(val).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2});
    if(old!=null && val!==old){
      const chip=ve.parentElement; chip.classList.remove('flash-up','flash-dn'); void chip.offsetWidth;
      chip.classList.add(val>old?'flash-up':'flash-dn');
    }
    if(ce && pct!=null){
      const up=Number(pct)>=0;
      ce.textContent=`${up?'▲':'▼'} ${Math.abs(Number(pct)).toFixed(2)}%`;
      ce.className='tc '+(up?'up':'dn');
    }
  }

  let wasRunning=false;
  async function poll(){
    try{
      const [s, lp, h] = await Promise.all([
        fetch('/api/status').then(r=>r.json()),
        fetch('/api/live-pulse').then(r=>r.json()).catch(()=>({})),
        fetch('/api/health').then(r=>r.json()).catch(()=>({})),
      ]);
      const idx=lp.indices||{};
      paintChip('tN50','cN50', idx['NIFTY 50']?.last ?? s.spot_last, idx['NIFTY 50']?.pct);
      paintChip('tBN','cBN', idx['NIFTY BANK']?.last, idx['NIFTY BANK']?.pct);
      paintChip('tFN','cFN', idx['NIFTY FINANCIAL SERVICES']?.last, idx['NIFTY FINANCIAL SERVICES']?.pct);
      paintChip('tIT','cIT', idx['NIFTY IT']?.last, idx['NIFTY IT']?.pct);
      paintChip('tVix','cVix', idx['INDIA VIX']?.last, idx['INDIA VIX']?.pct);
      document.getElementById('tGift').textContent=s.gift_ltp||'—';
      document.getElementById('mTbl').textContent=s.tables;
      const dot=document.getElementById('hDot'), ht=document.getElementById('hTxt');
      if(h.feed?.stale){ dot.className='hdot stale'; ht.textContent='STALE'; }
      else if(h.feed?.market_status==='NORMAL_OPEN'){ dot.className='hdot'; ht.textContent='LIVE'; }
      else { dot.className='hdot closed'; ht.textContent='CLOSED'; }
      const j=s.job;
      document.getElementById('jobBox').textContent=j.running?('⏳ '+j.task+' ('+j.started_at+')'):(j.last_status==='idle'?'Ready · '+s.tables+' datasets':(j.last_status+': '+(j.finished_at||'')));
      if(wasRunning && !j.running && j.last_status==='OK'){ frame.contentWindow.location.reload(); }
      wasRunning=j.running;
    }catch(e){}
  }
  poll(); setInterval(poll, 6000);
</script></body></html>""")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="warning")
