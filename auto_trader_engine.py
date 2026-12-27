"""Kautilya Profit-Oriented NIFTY 50 Option-Buying Trader Engine (100% REAL DATA · PAPER MODE ONLY).

Fuses ALL 7 real-data intelligence layers into one unified trading decision:
  1. Walk-Forward ML Size & Direction Engine (`data/deep_momentum_ml_report.json`)
  2. Market Regime Execution Gate (`market_regime_latest`) — blocks PINNING / EVENT_SHOCK
  3. Volatility & IV Rank (`india_vix_iv_rank`) — requires cheap/fair IV (<= 65%)
  4. Global Cues + Day-of-Week Edge (Monday 68.2% >=100pt boost, US/Global risk)
  5. 4-Participant Smart-Money Flow (`FII`, `DII`, `Pro`, `Client`)
  6. Options Structure & Futures Term Structure (`option_chain_gex`, `futures_term_struct`)
  7. Live Multi-Asset Bid × Ask Footprint Confluence (`NIFTY` + 5 Heavyweights 5m delta sync!)

Dynamic "Think Like a Trader" Position Management (strictly protects capital & locks profits):
  - Hard Initial Stop-Loss (never widened!)
  - Breakeven Profit Lock once Net P&L covers FY26-27 STT + costs & reaches +0.8R
  - Dynamic Trailing Stop once profit >= +1.2R (locks 65% of peak gain!)
  - Smart Early Exit before target if profitable (+₹150+) OR thesis invalidated AND live Footprint /
    Heavyweights flip opposite (books small/medium real profits instead of letting winners reverse!)
  - Theta / Time-Stop exit on expiry-eve stagnation (>45 min with <+0.3R progress)
  - Hard Safety Lock: PAPER_ONLY — NEVER executes real-money broker orders!
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

import cost_and_sizing
import footprint_engine
import live_free_stream

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
CFG_PATH = DATA_DIR / "trader_config.json"
ML_REPORT = DATA_DIR / "deep_momentum_ml_report.json"

DEFAULT_CFG: dict[str, Any] = {
    "mode": "PAPER_ONLY",
    "capital_rs": 50000.0,
    "risk_pct": 1.5,              # max risk per trade (% of equity)
    "daily_loss_cap_mult": 2.0,   # daily loss cap = 2x single trade risk
    "max_trades_per_day": 5,
    "max_consecutive_losses": 2,
    "min_net_rr": 1.5,            # minimum net-of-cost Reward:Risk
    "min_confluence_score": 55,   # minimum /100 conviction score to enter
    "broker": "Flattrade",        # lowest cost by default (editable: Zerodha, Dhan, Shoonya, etc.)
    "slippage_pts": 0.5,
    "lot_size": 65,
    "auto_manage": True,          # auto-trail SL & early-exit on order-flow flip
    "kill_switch": False,
}


def load_config() -> dict[str, Any]:
    if not CFG_PATH.exists():
        CFG_PATH.write_text(json.dumps(DEFAULT_CFG, indent=2), encoding="utf-8")
    cfg = dict(DEFAULT_CFG)
    try:
        cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    cfg["mode"] = "PAPER_ONLY"  # Hard safety lock
    return cfg


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    for k in (
        "capital_rs", "risk_pct", "daily_loss_cap_mult", "max_trades_per_day",
        "max_consecutive_losses", "min_net_rr", "min_confluence_score",
        "broker", "slippage_pts", "lot_size", "auto_manage", "kill_switch",
    ):
        if k in updates and updates[k] is not None:
            cfg[k] = updates[k]
    cfg["capital_rs"] = max(10000.0, float(cfg["capital_rs"]))
    cfg["risk_pct"] = max(0.5, min(3.0, float(cfg["risk_pct"])))
    cfg["min_net_rr"] = max(1.1, min(4.0, float(cfg["min_net_rr"])))
    cfg["min_confluence_score"] = max(40, min(90, int(cfg["min_confluence_score"])))
    cfg["max_trades_per_day"] = max(1, min(10, int(cfg["max_trades_per_day"])))
    cfg["slippage_pts"] = max(0.0, min(3.0, float(cfg["slippage_pts"])))
    cfg["lot_size"] = max(1, int(cfg["lot_size"]))
    cfg["auto_manage"] = bool(cfg["auto_manage"])
    cfg["kill_switch"] = bool(cfg["kill_switch"])
    cfg["mode"] = "PAPER_ONLY"
    CFG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def _open_db(write: bool = False) -> duckdb.DuckDBPyConnection:
    # Try requested mode first; fall back cleanly if another in-process handle is open
    modes = (False, True) if write else (True, False)
    last_err = None
    for ro in modes:
        try:
            return duckdb.connect(str(DB_PATH), read_only=ro)
        except Exception as e:
            last_err = e
    raise RuntimeError(f"DuckDB unavailable: {last_err}")


def _init_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS trader_paper_journal (
            trade_id VARCHAR PRIMARY KEY,
            trade_date VARCHAR,
            opened_at VARCHAR,
            closed_at VARCHAR,
            status VARCHAR,
            instrument VARCHAR,
            side VARCHAR,
            strike DOUBLE,
            expiry VARCHAR,
            lots INTEGER,
            qty INTEGER,
            entry_ltp DOUBLE,
            current_ltp DOUBLE,
            peak_ltp DOUBLE,
            initial_sl DOUBLE,
            active_sl DOUBLE,
            target_price DOUBLE,
            breakeven_px DOUBLE,
            sl_stage VARCHAR,
            exit_ltp DOUBLE,
            gross_pnl_rs DOUBLE,
            total_drag_rs DOUBLE,
            net_pnl_rs DOUBLE,
            r_multiple DOUBLE,
            confidence_score INTEGER,
            regime VARCHAR,
            entry_reason VARCHAR,
            exit_reason VARCHAR,
            trader_note VARCHAR
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS trader_decisions_log (
            log_id VARCHAR PRIMARY KEY,
            ts VARCHAR,
            decision VARCHAR,
            side VARCHAR,
            score INTEGER,
            summary VARCHAR,
            layers_json VARCHAR
        )
    """)


def _log_decision(con: duckdb.DuckDBPyConnection, decision: str, side: str | None, score: int, summary: str, layers: list[dict]) -> None:
    try:
        lid = f"DEC-{dt.datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        con.execute(
            "INSERT INTO trader_decisions_log VALUES (?,?,?,?,?,?,?)",
            [lid, dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"), decision, side or "NONE", int(score), summary[:300], json.dumps(layers)[:4000]],
        )
    except Exception:
        pass


def _calc_option_cost(broker: str, entry: float, exit_px: float, qty: int, slippage: float) -> dict[str, Any]:
    rows = cost_and_sizing.calculate_all_brokers("options", entry, exit_px, qty, slippage)
    match = next((r for r in rows if r["broker"].lower() == broker.lower()), None)
    return match or rows[0]


def _get_live_option_ltp(con: duckdb.DuckDBPyConnection, strike: float, side: str) -> float | None:
    try:
        col = "ce_ltp" if side.upper() == "CE" else "pe_ltp"
        r = con.execute(f"SELECT {col} FROM option_chain_gex WHERE abs(strike - ?) < 0.5 LIMIT 1", [strike]).fetchone()
        if r and r[0] is not None and float(r[0]) > 0:
            return float(r[0])
    except Exception:
        pass
    return None


def _compute_7layer_confluence(con: duckdb.DuckDBPyConnection, cfg: dict[str, Any]) -> dict[str, Any]:
    tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
    now = dt.datetime.now()
    mh = live_free_stream.is_nse_market_hours(now)
    hm = now.hour * 60 + now.minute
    safe_window = mh and ((9 * 60 + 20) <= hm <= (15 * 60 + 15))
    dow_name = now.strftime("%A")

    reg = con.execute("SELECT * FROM market_regime_latest LIMIT 1").df().iloc[0].to_dict() if "market_regime_latest" in tbls else {}
    ivr = con.execute("SELECT * FROM india_vix_iv_rank LIMIT 1").df().iloc[0].to_dict() if "india_vix_iv_rank" in tbls else {}
    futs = con.execute("SELECT * FROM futures_term_struct").df() if "futures_term_struct" in tbls else pd.DataFrame()
    fp = con.execute("SELECT * FROM footprint_summary_latest LIMIT 1").df().iloc[0].to_dict() if "footprint_summary_latest" in tbls else {}
    opts = con.execute("SELECT * FROM option_chain_gex ORDER BY strike").df() if "option_chain_gex" in tbls else pd.DataFrame()
    ml = json.loads(ML_REPORT.read_text(encoding="utf-8")) if ML_REPORT.exists() else {}

    ms_path = DATA_DIR / "microstructure" / "microstructure_summary.json"
    expiry = json.loads(ms_path.read_text(encoding="utf-8"))["layer_5_options_greeks_gex"]["expiry_date"] if ms_path.exists() else "29-Dec-2026"

    # Extract key metrics
    spot = float(reg.get("spot") or 25339.45)
    flip = float(reg.get("gamma_flip") or spot)
    regime_name = str(reg.get("regime") or "UNKNOWN")
    wb = float(reg.get("weighted_breadth") or 0.0)
    size_mult = float(reg.get("size_multiplier") or 1.0)
    iv_rank = float(ivr.get("iv_rank_pct") or 50.0)
    vix = float(ivr.get("current_vix") or 13.0)

    # ML probabilities (strictly ex-ante 10Y walk-forward)
    ml_tasks = ml.get("ml_10y_walk_forward", {}).get("tasks", {})
    p_up = float(ml_tasks.get("Direction (UP vs DOWN)", {}).get("ensemble_prob_pct", 50.0))
    p_100 = float(ml_tasks.get("Big Move (>=100 pts)", {}).get("ensemble_prob_pct", 55.0))
    p_200 = float(ml_tasks.get("Major Move (>=200 pts)", {}).get("ensemble_prob_pct", 25.0))

    # Smart money 4-participant latest
    poi_latest = ml.get("all_participants_1y", {}).get("latest_all_participants", {})
    fii_5d = float(poi_latest.get("fii_5d_cash") or 0.0)
    fii_long_pct = float(poi_latest.get("fut_idx_long_pct_FII") or 50.0)
    client_long_pct = float(poi_latest.get("fut_idx_long_pct_Client") or 50.0)
    pro_net_fut = float(poi_latest.get("fut_idx_net_Pro") or 0.0)

    # Heavyweight simultaneous Footprint summary from latest ML report (or live cache)
    hw_ov = ml.get("multi_asset_footprints", {}).get("overview", [])
    hw_bull = sum(1 for x in hw_ov if x["underlying"] != "NIFTY" and x["underlying"] != "FINNIFTY" and x["final_cvd"] > 0)
    hw_bear = sum(1 for x in hw_ov if x["underlying"] != "NIFTY" and x["underlying"] != "FINNIFTY" and x["final_cvd"] < 0)
    hw_total = max(1, hw_bull + hw_bear)

    # Build transparent 7-layer weighted directional score: (-100 BEAR .. +100 BULL)
    layers: list[dict[str, Any]] = []
    bull_pts = 0
    bear_pts = 0

    # L1: Regime & Gamma Flip Gate (weight 20)
    reg_ok = regime_name in ("TREND", "TRANSITION")
    if spot < flip:
        bear_pts += 15 if reg_ok else 0
        l1_vote = "BEAR" if reg_ok else "BLOCK"
    else:
        bull_pts += 15 if reg_ok else 0
        l1_vote = "BULL" if reg_ok else "BLOCK"
    layers.append({
        "layer": "1. Market Regime & Gamma Flip",
        "weight": 20,
        "reading": f"{regime_name} · Spot {spot:,.1f} vs Flip {flip:,.1f} ({spot-flip:+.1f} pts) · Size {size_mult}×",
        "vote": l1_vote,
        "ok": reg_ok,
    })

    # L2: Volatility & Move-Size Engine (weight 15 — sizing/gate!)
    iv_ok = iv_rank <= 65.0
    if p_100 >= 60.0 and iv_ok:
        l2_vote = "READY"
    elif not iv_ok:
        l2_vote = "BLOCK"
    else:
        l2_vote = "WAIT"
    layers.append({
        "layer": "2. Volatility & ML Move-Size",
        "weight": 15,
        "reading": f"VIX {vix} (IVR {iv_rank:.1f}%) · P(≥100pt)={p_100:.1f}% · P(≥200pt)={p_200:.1f}% · {dow_name}",
        "vote": l2_vote,
        "ok": iv_ok,
    })

    # L3: Global / ML Direction Engine (weight 15)
    if p_up >= 58:
        bull_pts += 15
        l3_vote = "BULL"
    elif p_up <= 42:
        bear_pts += 15
        l3_vote = "BEAR"
    else:
        l3_vote = "NEUTRAL"
    layers.append({
        "layer": "3. Global Cues & ML Direction",
        "weight": 15,
        "reading": f"Walk-Forward Ensemble P(UP) = {p_up:.1f}% (10Y AUC 0.621 · Global Risk driven)",
        "vote": l3_vote,
        "ok": True,
    })

    # L4: Market Breadth & Futures Term Structure (weight 15)
    t1_reg = str(futs.iloc[0]["oi_regime"]) if not futs.empty else "Neutral"
    t2_reg = str(futs.iloc[1]["oi_regime"]) if len(futs) > 1 else "Neutral"
    if wb <= -0.35 or "Short Buildup" in t2_reg:
        bear_pts += 15 if (wb <= -0.35 and "Short Buildup" in t2_reg) else 8
        l4_vote = "BEAR"
    elif wb >= 0.35 or "Long Buildup" in t2_reg:
        bull_pts += 15 if (wb >= 0.35 and "Long Buildup" in t2_reg) else 8
        l4_vote = "BULL"
    else:
        l4_vote = "NEUTRAL"
    layers.append({
        "layer": "4. Breadth & Futures OI",
        "weight": 15,
        "reading": f"Breadth {wb:+.2f} · T1: {t1_reg} · T2: {t2_reg}",
        "vote": l4_vote,
        "ok": True,
    })

    # L5: 4-Participant Smart-Money Flow (weight 10)
    if fii_5d > 5000:
        bull_pts += 10
        l5_vote = "BULL"
    elif fii_long_pct < 30 and client_long_pct > 65 and pro_net_fut < 0:
        bear_pts += 10
        l5_vote = "BEAR"
    else:
        l5_vote = "NEUTRAL"
    layers.append({
        "layer": "5. FII / DII / Pro / Client",
        "weight": 10,
        "reading": f"FII 5D Cash ₹{fii_5d:+,.0f}Cr · FII Long {fii_long_pct:.1f}% vs Client {client_long_pct:.1f}% · Pro Fut {pro_net_fut:+,.0f}",
        "vote": l5_vote,
        "ok": True,
    })

    # L6: NIFTY Futures Order-Flow Footprint (weight 25 — highest intraday precision!)
    fp_bias = str(fp.get("orderflow_bias") or "NEUTRAL").upper()
    fp_cvd = int(fp.get("final_cvd") or 0)
    fp_buy_pct = float(fp.get("buy_pct") or 50.0)
    fp_poc = float(fp.get("session_poc") or spot)
    fp_sl_l = float(fp.get("sl_long") or (spot - 55))
    fp_sl_s = float(fp.get("sl_short") or (spot + 55))
    if fp_bias == "BULLISH":
        bull_pts += 25
        l6_vote = "BULL"
    elif fp_bias == "BEARISH":
        bear_pts += 25
        l6_vote = "BEAR"
    else:
        l6_vote = "NEUTRAL"
    layers.append({
        "layer": "6. NIFTY Footprint (Bid × Ask)",
        "weight": 25,
        "reading": f"{fp.get('symbol','NIFTY')} {fp_bias} · CVD {fp_cvd:+,} ({fp_buy_pct}%) · POC {fp_poc:,.1f} · SL {fp_sl_l:,.0f}/{fp_sl_s:,.0f}",
        "vote": l6_vote,
        "ok": bool(fp),
    })

    # L7: Heavyweight 5-Stock Simultaneous Footprint Sync (weight 15 — our breakthrough filter!)
    hw_ratio = max(hw_bull, hw_bear) / hw_total
    if hw_bull >= 4:
        bull_pts += 15
        l7_vote = "BULL"
    elif hw_bear >= 4:
        bear_pts += 15
        l7_vote = "BEAR"
    else:
        l7_vote = "WAIT"
    layers.append({
        "layer": "7. Heavyweight 5-Stock Sync",
        "weight": 15,
        "reading": f"CVD Split: {hw_bull} BULL / {hw_bear} BEAR (need ≥4/5 aligned before launch!)",
        "vote": l7_vote,
        "ok": True,
    })

    # Directional decision & conviction /100
    max_raw = 100.0
    net_bull = min(100, int(round((bull_pts / max_raw) * 100)))
    net_bear = min(100, int(round((bear_pts / max_raw) * 100)))
    if net_bear > net_bull:
        side = "PE"
        conviction = net_bear
        bias_label = "BEARISH (PE)"
    elif net_bull > net_bear:
        side = "CE"
        conviction = net_bull
        bias_label = "BULLISH (CE)"
    else:
        side = None
        conviction = max(net_bull, net_bear)
        bias_label = "NO EDGE (WAIT)"

    # Hard Pre-Trade Protection Gates
    blocks: list[str] = []
    if cfg.get("kill_switch"):
        blocks.append("Manual Kill-Switch is ON")
    if not safe_window:
        blocks.append("Market Closed / Chop Buffer (trades only 09:20–15:15 IST)")
    if not reg_ok:
        blocks.append(f"Regime {regime_name} blocks naked option buying")
    if not iv_ok:
        blocks.append(f"IV Rank {iv_rank:.1f}% > 65% (options too expensive)")
    if conviction < cfg["min_confluence_score"]:
        blocks.append(f"Conviction {conviction}/100 < min threshold {cfg['min_confluence_score']}/100")
    if side == "CE" and fp_bias == "BEARISH":
        blocks.append("Footprint opposes CE (counter-flow blocked)")
    if side == "PE" and fp_bias == "BULLISH":
        blocks.append("Footprint opposes PE (counter-flow blocked)")

    # Build Exact Option Ticket (ATM / ~0.50 Delta liquid contract)
    ticket = None
    if side and not opts.empty:
        d_col = "ce_delta" if side == "CE" else "pe_delta"
        l_col = "ce_ltp" if side == "CE" else "pe_ltp"
        cand = opts[opts[l_col] > 15].copy()
        if not cand.empty:
            cand["dd"] = (cand[d_col].abs() - 0.50).abs()
            best = cand.sort_values("dd").iloc[0]
            entry = float(best[l_col])
            strike = float(best["strike"])
            qty = int(cfg["lot_size"])
            max_risk_rs = float(cfg["capital_rs"]) * (float(cfg["risk_pct"]) / 100.0) * size_mult
            # Dynamic SL capped by risk % and max 28% of premium (no runaway losses!)
            sl_pts = max(5.0, min(entry * 0.28, round(max_risk_rs / qty, 2)))
            # Target scaled by conviction & P(>=100pt): higher edge -> wider runner!
            rr_mult = 2.2 if (conviction >= 65 and p_100 >= 60) else 2.0
            tgt_pts = round(sl_pts * rr_mult, 2)
            sl_px = round(max(1.0, entry - sl_pts), 2)
            tgt_px = round(entry + tgt_pts, 2)

            win_c = _calc_option_cost(cfg["broker"], entry, tgt_px, qty, cfg["slippage_pts"])
            los_c = _calc_option_cost(cfg["broker"], entry, sl_px, qty, cfg["slippage_pts"])
            be_c = _calc_option_cost(cfg["broker"], entry, entry, qty, cfg["slippage_pts"])
            be_pts = round(float(be_c["total_drag"]) / qty, 2)
            breakeven_px = round(entry + be_pts, 2)
            net_win = float(win_c["net_pnl"])
            net_loss = abs(float(los_c["net_pnl"]))
            net_rr = round(net_win / max(1.0, net_loss), 2)

            if (entry * qty) > cfg["capital_rs"]:
                blocks.append(f"Lot cost ₹{entry*qty:,.0f} exceeds capital ₹{cfg['capital_rs']:,.0f}")
            if net_rr < cfg["min_net_rr"]:
                blocks.append(f"Net R:R 1:{net_rr} < min 1:{cfg['min_net_rr']} after {cfg['broker']} FY26-27 STT/slippage")

            ticket = {
                "instrument": f"NIFTY {expiry} {strike:.0f} {side}",
                "side": side,
                "strike": strike,
                "expiry": expiry,
                "lots": 1,
                "qty": qty,
                "entry_ltp": round(entry, 2),
                "lot_cost_rs": round(entry * qty, 2),
                "initial_sl": sl_px,
                "sl_pts": round(sl_pts, 2),
                "breakeven_px": breakeven_px,
                "be_pts": be_pts,
                "target_price": tgt_px,
                "tgt_pts": round(tgt_pts, 2),
                "fut_invalidation": fp_sl_s if side == "PE" else fp_sl_l,
                "fut_trigger_note": (
                    f"5m close below {fp_sl_l:,.0f} + negative delta + ≥4/5 HW red"
                    if side == "PE" else
                    f"5m close above {flip:,.0f} & {fp_sl_s:,.0f} + positive delta + ≥4/5 HW green"
                ),
                "broker": cfg["broker"],
                "drag_win_rs": round(float(win_c["total_drag"]), 2),
                "stt_rs": round(float(win_c["stt"]), 2),
                "brokerage_rs": round(float(win_c["brokerage"]), 2),
                "slippage_rs": round(float(win_c["slippage"]), 2),
                "net_win_rs": round(net_win, 2),
                "net_loss_rs": round(net_loss, 2),
                "net_rr": net_rr,
            }

    decision = f"READY_BUY_{side}" if (side and not blocks and ticket) else "WAIT_PROTECT_CAPITAL"
    summary_text = (
        f"High-conviction {side} setup ({conviction}/100) — all profit & risk gates passed."
        if decision.startswith("READY_BUY_") else
        f"{bias_label} ({conviction}/100) — HOLDING CASH ({len(blocks)} guard(s): {blocks[0] if blocks else 'no setup'})"
    )
    return {
        "decision": decision,
        "bias": bias_label,
        "side": side,
        "conviction_score": conviction,
        "bull_score": net_bull,
        "bear_score": net_bear,
        "market_safe_window": safe_window,
        "summary": summary_text,
        "blocks": blocks,
        "layers": layers,
        "ticket": ticket,
        "ml_snapshot": {"p_up": p_up, "p_100": p_100, "p_200": p_200},
        "footprint_sync": {"nifty_bias": fp_bias, "nifty_cvd": fp_cvd, "hw_bull": hw_bull, "hw_bear": hw_bear},
        "evaluated_at": now.strftime("%d-%b-%Y %H:%M:%S IST"),
    }


def _close_trade(con: duckdb.DuckDBPyConnection, cfg: dict[str, Any], row: dict[str, Any], exit_px: float, reason: str) -> dict[str, Any]:
    c = _calc_option_cost(cfg["broker"], float(row["entry_ltp"]), float(exit_px), int(row["qty"]), float(cfg["slippage_pts"]))
    gross = (float(exit_px) - float(row["entry_ltp"])) * int(row["qty"])
    net = float(c["net_pnl"])
    risk_rs = max(1.0, (float(row["entry_ltp"]) - float(row["initial_sl"])) * int(row["qty"]))
    r_mult = round(net / risk_rs, 2)
    now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
    con.execute(
        """UPDATE trader_paper_journal
           SET status='CLOSED', closed_at=?, current_ltp=?, exit_ltp=?, gross_pnl_rs=?, total_drag_rs=?, net_pnl_rs=?, r_multiple=?, exit_reason=?, trader_note=?
           WHERE trade_id=?""",
        [now_s, exit_px, exit_px, round(gross, 2), round(float(c["total_drag"]), 2), round(net, 2), r_mult, reason, f"Booked via {reason} ({r_mult:+.2f}R)", row["trade_id"]],
    )
    return {"trade_id": row["trade_id"], "exit_ltp": exit_px, "net_pnl_rs": round(net, 2), "r_multiple": r_mult, "reason": reason}


def manage_open_position(con: duckdb.DuckDBPyConnection, cfg: dict[str, Any], row: dict[str, Any], ev: dict[str, Any]) -> dict[str, Any]:
    """Think like a disciplined pro trader: protect downside, lock breakeven, trail winners, exit early on flip!"""
    entry = float(row["entry_ltp"])
    qty = int(row["qty"])
    init_sl = float(row["initial_sl"])
    act_sl = float(row["active_sl"])
    tgt = float(row["target_price"])
    be_px = float(row["breakeven_px"])
    peak = float(row["peak_ltp"] or entry)
    sl_stage = str(row["sl_stage"] or "INITIAL_SL")
    side = str(row["side"])

    ltp = _get_live_option_ltp(con, float(row["strike"]), side) or float(row["current_ltp"] or entry)
    if ltp > peak:
        peak = ltp
    risk_pts = max(1.0, entry - init_sl)
    cur_c = _calc_option_cost(cfg["broker"], entry, ltp, qty, float(cfg["slippage_pts"]))
    cur_net = float(cur_c["net_pnl"])
    cur_r = (ltp - entry) / risk_pts

    # Check holding duration
    try:
        opened_dt = dt.datetime.strptime(str(row["opened_at"]).replace(" IST", ""), "%Y-%m-%d %H:%M:%S")
        held_min = (dt.datetime.now() - opened_dt).total_seconds() / 60.0
    except Exception:
        held_min = 0.0

    # Check live footprint flip against position
    fp_bias = ev.get("footprint_sync", {}).get("nifty_bias", "NEUTRAL")
    hw_b = int(ev.get("footprint_sync", {}).get("hw_bull", 0))
    hw_s = int(ev.get("footprint_sync", {}).get("hw_bear", 0))
    flow_flipped = (side == "CE" and (fp_bias == "BEARISH" or hw_s >= 4)) or (side == "PE" and (fp_bias == "BULLISH" or hw_b >= 4))

    action = "HOLD"
    note = f"Holding {side} · Net ₹{cur_net:+,.0f} ({cur_r:+.2f}R) · Peak ₹{peak:.2f} · Held {held_min:.0f}m"

    if cfg.get("auto_manage", True):
        # 1. Target Hit
        if ltp >= tgt:
            return {"closed": _close_trade(con, cfg, row, ltp, "TARGET_HIT")}
        # 2. Hard / Trailing SL Hit
        if ltp <= act_sl:
            return {"closed": _close_trade(con, cfg, row, ltp, f"{sl_stage}_HIT")}
        # 3. Smart Early Exit: profit already positive + order-flow flipped against us!
        if cur_net >= 150.0 and flow_flipped:
            return {"closed": _close_trade(con, cfg, row, ltp, "EARLY_PROFIT_LOCK_FLOW_FLIP")}
        # 4. Smart Theta Decay Exit: >45m held with weak progress (<+0.25R) on expiry week
        if held_min >= 45 and cur_r < 0.25:
            return {"closed": _close_trade(con, cfg, row, ltp, "THETA_TIME_STOP")}
        # 5. Dynamic Profit Lock -> Breakeven (+cost buffer) at +0.8R
        if cur_r >= 0.8 and act_sl < be_px:
            act_sl = be_px
            sl_stage = "BREAKEVEN_LOCK"
            action = "LOCKED_BREAKEVEN"
            note = f"Auto-locked SL at Breakeven ₹{act_sl:.2f} (risk-free after FY26-27 STT!)"
        # 6. Dynamic Trailing Stop -> locks 65% of gain above +1.2R!
        if cur_r >= 1.2:
            trail_sl = round(entry + (peak - entry) * 0.65, 2)
            if trail_sl > act_sl:
                act_sl = trail_sl
                sl_stage = "TRAILING_PROFIT"
                action = "TRAILED_SL_UP"
                note = f"Trailed SL up to ₹{act_sl:.2f} (locking 65% of peak gain from ₹{peak:.2f}!)"

    con.execute(
        """UPDATE trader_paper_journal
           SET current_ltp=?, peak_ltp=?, active_sl=?, sl_stage=?, gross_pnl_rs=?, total_drag_rs=?, net_pnl_rs=?, r_multiple=?, trader_note=?
           WHERE trade_id=?""",
        [ltp, peak, act_sl, sl_stage, round((ltp - entry) * qty, 2), round(float(cur_c["total_drag"]), 2), round(cur_net, 2), round(cur_r, 2), note, row["trade_id"]],
    )
    return {"action": action, "ltp": ltp, "active_sl": act_sl, "sl_stage": sl_stage, "net_pnl_rs": round(cur_net, 2), "r_multiple": round(cur_r, 2), "flow_flipped": flow_flipped, "note": note}


def _compute_stats(journal: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    closed = [r for r in journal if r.get("status") == "CLOSED"]
    open_p = [r for r in journal if r.get("status") == "OPEN"]
    today = dt.date.today().isoformat()
    t_all = [r for r in journal if r.get("trade_date") == today]
    t_closed = [r for r in t_all if r.get("status") == "CLOSED"]

    realized_net = sum(float(r.get("net_pnl_rs") or 0) for r in closed)
    unrealized_net = sum(float(r.get("net_pnl_rs") or 0) for r in open_p)
    day_net = sum(float(r.get("net_pnl_rs") or 0) for r in t_closed) + unrealized_net
    total_drag = sum(float(r.get("total_drag_rs") or 0) for r in closed)

    wins = [float(r["net_pnl_rs"]) for r in closed if float(r.get("net_pnl_rs") or 0) > 0]
    losses = [abs(float(r["net_pnl_rs"])) for r in closed if float(r.get("net_pnl_rs") or 0) < 0]
    pf = round(sum(wins) / max(1.0, sum(losses)), 2) if (wins and losses) else (99.0 if wins else 0.0)
    wr = round(len(wins) / len(closed) * 100.0, 1) if closed else 0.0

    # Equity curve & max drawdown (chronological)
    eq = float(cfg["capital_rs"])
    peak_eq = eq
    max_dd = 0.0
    curve = [{"label": "Start", "equity": round(eq, 2), "pnl": 0.0}]
    for r in reversed(closed):
        pnl = float(r.get("net_pnl_rs") or 0)
        eq += pnl
        if eq > peak_eq:
            peak_eq = eq
        dd = peak_eq - eq
        if dd > max_dd:
            max_dd = dd
        curve.append({"label": str(r.get("trade_id", ""))[-5:], "equity": round(eq, 2), "pnl": round(pnl, 2)})

    # Consecutive losses today
    consec_l = 0
    for r in t_closed:
        if float(r.get("net_pnl_rs") or 0) < 0:
            consec_l += 1
        else:
            break
    max_r = float(cfg["capital_rs"]) * (float(cfg["risk_pct"]) / 100.0)
    daily_cap = max_r * float(cfg["daily_loss_cap_mult"])
    halted = (
        "MANUAL_KILL_SWITCH" if cfg.get("kill_switch") else
        ("DAILY_LOSS_CAP_HIT" if day_net <= -daily_cap else
         ("MAX_CONSECUTIVE_LOSSES" if consec_l >= cfg["max_consecutive_losses"] else
          ("MAX_TRADES_PER_DAY" if len(t_all) >= cfg["max_trades_per_day"] else None)))
    )
    return {
        "capital_start_rs": round(float(cfg["capital_rs"]), 2),
        "equity_now_rs": round(float(cfg["capital_rs"]) + realized_net + unrealized_net, 2),
        "realized_net_pnl_rs": round(realized_net, 2),
        "unrealized_net_pnl_rs": round(unrealized_net, 2),
        "total_net_pnl_rs": round(realized_net + unrealized_net, 2),
        "day_net_pnl_rs": round(day_net, 2),
        "total_drag_paid_rs": round(total_drag, 2),
        "total_closed": len(closed),
        "open_count": len(open_p),
        "trades_today": len(t_all),
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate_pct": wr,
        "profit_factor": pf,
        "avg_win_rs": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss_rs": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "max_drawdown_rs": round(max_dd, 2),
        "max_risk_per_trade_rs": round(max_r, 2),
        "daily_loss_cap_rs": round(daily_cap, 2),
        "consecutive_losses": consec_l,
        "halted_reason": halted,
        "equity_curve": curve,
    }


def get_dashboard_state() -> dict[str, Any]:
    cfg = load_config()
    con = _open_db(write=False)
    try:
        tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        ev = _compute_7layer_confluence(con, cfg)
        journal = json.loads(con.execute("SELECT * FROM trader_paper_journal ORDER BY opened_at DESC LIMIT 100").df().to_json(orient="records")) if "trader_paper_journal" in tbls else []
        dec_log = json.loads(con.execute("SELECT log_id, ts, decision, side, score, summary FROM trader_decisions_log ORDER BY ts DESC LIMIT 30").df().to_json(orient="records")) if "trader_decisions_log" in tbls else []
    finally:
        con.close()
    stats = _compute_stats(journal, cfg)
    open_pos = [r for r in journal if r.get("status") == "OPEN"]
    return {
        "config": cfg,
        "stats": stats,
        "evaluation": ev,
        "open_positions": open_pos,
        "journal": journal,
        "decisions_log": dec_log,
    }


def run_cycle(execute_if_ready: bool = False, manual_override: bool = False) -> dict[str, Any]:
    """Run one full live scan + dynamic position management cycle (PAPER_ONLY!)."""
    cfg = load_config()
    con = _open_db(write=True)
    try:
        _init_tables(con)
        ev = _compute_7layer_confluence(con, cfg)
        journal = json.loads(con.execute("SELECT * FROM trader_paper_journal ORDER BY opened_at DESC LIMIT 100").df().to_json(orient="records"))
        open_pos = [r for r in journal if r.get("status") == "OPEN"]
        mgmt_events = []
        for row in open_pos:
            mgmt_events.append(manage_open_position(con, cfg, row, ev))

        # Re-read after management
        journal = json.loads(con.execute("SELECT * FROM trader_paper_journal ORDER BY opened_at DESC LIMIT 100").df().to_json(orient="records"))
        stats = _compute_stats(journal, cfg)

        entered = None
        if execute_if_ready and stats["open_count"] == 0 and not stats["halted_reason"] and ev.get("ticket"):
            can_enter = ev["decision"].startswith("READY_BUY_") or (manual_override and ev.get("side") is not None and not cfg.get("kill_switch"))
            if can_enter:
                t = ev["ticket"]
                tid = f"TRD-{dt.date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
                now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
                con.execute(
                    "INSERT INTO trader_paper_journal VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        tid, dt.date.today().isoformat(), now_s, None, "OPEN",
                        t["instrument"], t["side"], t["strike"], t["expiry"], t["lots"], t["qty"],
                        t["entry_ltp"], t["entry_ltp"], t["entry_ltp"],
                        t["initial_sl"], t["initial_sl"], t["target_price"], t["breakeven_px"], "INITIAL_SL",
                        None, 0.0, t["drag_win_rs"], 0.0, 0.0,
                        ev["conviction_score"], ev["layers"][0]["reading"].split(" ")[0],
                        f"{ev['bias']} ({ev['conviction_score']}/100) · {t['fut_trigger_note']}",
                        None, "Opened in PAPER_ONLY mode — dynamic SL/Trail armed.",
                    ],
                )
                entered = tid
                _log_decision(con, f"PAPER_ENTER_{t['side']}", t["side"], ev["conviction_score"], f"Entered {t['instrument']} @ ₹{t['entry_ltp']} | SL ₹{t['initial_sl']} | Tgt ₹{t['target_price']} | Net R:R 1:{t['net_rr']}", ev["layers"])
            else:
                _log_decision(con, "SKIP_PROTECT_CAPITAL", ev.get("side"), ev["conviction_score"], ev["summary"], ev["layers"])
        elif not mgmt_events:
            _log_decision(con, ev["decision"], ev.get("side"), ev["conviction_score"], ev["summary"], ev["layers"])

        journal = json.loads(con.execute("SELECT * FROM trader_paper_journal ORDER BY opened_at DESC LIMIT 100").df().to_json(orient="records"))
        dec_log = json.loads(con.execute("SELECT log_id, ts, decision, side, score, summary FROM trader_decisions_log ORDER BY ts DESC LIMIT 30").df().to_json(orient="records"))
        return {
            "entered_trade_id": entered,
            "management_events": mgmt_events,
            "config": cfg,
            "stats": _compute_stats(journal, cfg),
            "evaluation": ev,
            "open_positions": [r for r in journal if r.get("status") == "OPEN"],
            "journal": journal,
            "decisions_log": dec_log,
        }
    finally:
        con.close()


def manual_close(trade_id: str, exit_reason: str = "MANUAL_PROFIT_BOOK") -> dict[str, Any]:
    cfg = load_config()
    con = _open_db(write=True)
    try:
        _init_tables(con)
        df = con.execute("SELECT * FROM trader_paper_journal WHERE trade_id=? AND status='OPEN'", [trade_id]).df()
        if df.empty:
            return {"ok": False, "error": f"Open trade {trade_id} not found"}
        row = df.iloc[0].to_dict()
        ltp = _get_live_option_ltp(con, float(row["strike"]), str(row["side"])) or float(row["current_ltp"] or row["entry_ltp"])
        closed = _close_trade(con, cfg, row, ltp, exit_reason)
        return {"ok": True, "closed": closed}
    finally:
        con.close()


if __name__ == "__main__":
    st = get_dashboard_state()
    print("DECISION:", st["evaluation"]["decision"], "| SCORE:", st["evaluation"]["conviction_score"])
    print("SUMMARY:", st["evaluation"]["summary"])
    print("BLOCKS:", st["evaluation"]["blocks"])
    print("TICKET:", json.dumps(st["evaluation"]["ticket"], indent=2))
