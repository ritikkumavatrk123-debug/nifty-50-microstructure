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

import datetime as dt
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import duckdb
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

import deriv_charts
import stock_opinion
import stock_research

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"

app = FastAPI(title="Kautilya · Market Intelligence Platform", version="1.0.0")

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


@app.get("/api/charts-bundle")
def api_charts_bundle() -> JSONResponse:
    try:
        return JSONResponse(deriv_charts.get_charts_terminal_bundle())
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/deriv-chart")
def api_deriv_chart(identifier: str = Query(..., min_length=5, max_length=60), interval: int = Query(5)) -> JSONResponse:
    return JSONResponse(deriv_charts.get_derivative_candlesticks(identifier, interval_min=interval))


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
<title>Kautilya — Market Intelligence Platform</title>
<style>
  :root{--bg:#040812;--bar:#0b1224;--border:rgba(148,163,184,0.18);--text:#eef2ff;--muted:#94a3b8;--cyan:#22d3ee;--blue:#60a5fa;--green:#34d399;--red:#f87171;--amber:#fbbf24}
  *{box-sizing:border-box} html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font-family:Inter,-apple-system,sans-serif;overflow:hidden}
  .layout{display:flex;height:100vh;width:100vw}
  .side{width:236px;min-width:236px;background:var(--bar);border-right:1px solid var(--border);display:flex;flex-direction:column;padding:14px 12px;gap:6px}
  .brand{padding:6px 8px 12px;border-bottom:1px solid var(--border);margin-bottom:6px}
  .brand h1{margin:0;font-size:1.05rem;background:linear-gradient(90deg,#fff,#93c5fd,#22d3ee);-webkit-background-clip:text;color:transparent}
  .status{font-size:.73rem;color:var(--muted);margin-top:5px;display:flex;align-items:center;gap:6px}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--green);box-shadow:0 0 10px var(--green);animation:p 1.6s infinite}
  @keyframes p{0%,100%{opacity:1}50%{opacity:.4}}
  .nav-btn{display:flex;align-items:center;gap:8px;padding:10px 12px;border-radius:10px;border:none;background:transparent;color:var(--muted);font-weight:600;font-size:.84rem;cursor:pointer;text-align:left;transition:.18s}
  .nav-btn:hover{background:rgba(255,255,255,.06);color:var(--text)}
  .nav-btn.active{background:linear-gradient(135deg,#60a5fa,#22d3ee);color:#06101f;box-shadow:0 4px 16px rgba(56,189,248,.3)}
  .actions{margin-top:auto;padding-top:12px;border-top:1px solid var(--border);display:flex;flex-direction:column;gap:6px}
  .act{padding:8px 10px;border-radius:9px;border:1px solid var(--border);background:#131d35;color:var(--text);font-size:.78rem;font-weight:600;cursor:pointer;transition:.18s}
  .act:hover{border-color:var(--cyan);background:#182647}
  .job{font-size:.7rem;color:var(--muted);padding:6px 8px;background:rgba(0,0,0,.35);border-radius:8px;min-height:36px;white-space:pre-wrap}
  .main{flex:1;display:flex;flex-direction:column;height:100vh;overflow:hidden}
  .topbar{height:44px;min-height:44px;background:rgba(11,18,36,.92);border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between;padding:0 16px;font-size:.8rem}
  .metrics{display:flex;gap:16px;align-items:center;font-variant-numeric:tabular-nums}
  .metrics b{color:var(--cyan)}
  iframe{flex:1;width:100%;border:none;background:#050914}
</style></head><body>
<div class="layout">
  <aside class="side">
    <div class="brand">
      <h1>Kautilya</h1>
      <div style="font-size:.66rem;letter-spacing:.09em;color:var(--cyan);font-weight:700;text-transform:uppercase;margin-top:1px">Market Intelligence</div>
      <div class="status"><span class="dot"></span><span id="srvClock">Connecting...</span></div>
    </div>
    <button class="nav-btn active" data-url="/command-center">⚡ Kautilya Desk</button>
    <button class="nav-btn" data-url="/charts">📈 Charts Terminal</button>
    <button class="nav-btn" data-url="/stock">🔍 Stock &amp; Index Research</button>
    <button class="nav-btn" data-url="/orderbook">📊 Live 5-Depth Order Book</button>
    <button class="nav-btn" data-url="/microstructure">🧬 Greeks, GEX &amp; Futures</button>
    <button class="nav-btn" data-url="/heatmap">🔥 Index &amp; Sector Heatmaps</button>
    <button class="nav-btn" data-url="/sql">🗄️ Market Data Explorer</button>
    <button class="nav-btn" data-url="/downloads">📥 Reports &amp; Exports</button>
    <div class="actions">
      <button class="act" onclick="trigger('quick')">🔄 Quick Market Refresh</button>
      <button class="act" onclick="trigger('live')">🚀 Full Data Refresh</button>
      <button class="act" onclick="trigger('ai')">⚖️ Refresh Kautilya Insights</button>
      <div class="job" id="jobBox">Ready</div>
    </div>
  </aside>
  <main class="main">
    <div class="topbar">
      <div class="metrics">
        <span>Spot: <b id="mSpot">—</b></span>
        <span>GIFT: <b id="mGift">—</b></span>
        <span>Live 5-Depth Levels: <b id="mDepth">—</b></span>
        <span>Live Datasets: <b id="mTbl">—</b></span>
      </div>
      <span style="color:var(--green);font-weight:700;font-size:.74rem">● VERIFIED EXCHANGE DATA</span>
    </div>
    <iframe id="frame" src="/command-center"></iframe>
  </main>
</div>
<script>
  const frame=document.getElementById('frame');
  document.querySelectorAll('.nav-btn').forEach(b=>{
    b.onclick=()=>{
      document.querySelectorAll('.nav-btn').forEach(x=>x.classList.remove('active'));
      b.classList.add('active');
      frame.src=b.dataset.url;
    };
  });
  async function trigger(mode){
    document.getElementById('jobBox').textContent='Starting '+mode+'...';
    const r=await fetch('/api/refresh?mode='+mode,{method:'POST'});
    const j=await r.json();
    document.getElementById('jobBox').textContent=j.started?('Running: '+mode):j.reason;
  }
  let wasRunning=false;
  async function poll(){
    try{
      const s=await (await fetch('/api/status')).json();
      document.getElementById('srvClock').textContent=s.server_time_ist.split(' ').slice(1,3).join(' ');
      document.getElementById('mSpot').textContent=s.spot_last!=null?(s.spot_last.toFixed(2)+' ('+(s.spot_chg>=0?'+':'')+s.spot_chg.toFixed(2)+')'):'—';
      document.getElementById('mGift').textContent=s.gift_ltp||'—';
      document.getElementById('mDepth').textContent=s.live_equity_depth_levels+'/250';
      document.getElementById('mTbl').textContent=s.tables;
      const j=s.job;
      document.getElementById('jobBox').textContent=j.running?('⏳ '+j.task+' ('+j.started_at+')'):(j.last_status==='idle'?'Ready · '+s.tables+' datasets':(j.last_status+': '+(j.finished_at||'')));
      if(wasRunning && !j.running && j.last_status==='OK'){ frame.contentWindow.location.reload(); }
      wasRunning=j.running;
    }catch(e){}
  }
  poll(); setInterval(poll, 4000);
</script></body></html>""")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="warning")
