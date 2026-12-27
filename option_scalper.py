"""Kautilya Disciplined Option-Buying Paper Scalper (100% REAL DATA · PAPER MODE ONLY).

Strictly enforces KAUTILYA_CONSTITUTION.md v1.0:
  - OPTION BUYING ONLY (Long CE / Long PE — zero naked selling, zero real-money execution).
  - Accepts ANY custom capital (default ₹50,000) and broker (default Zerodha / Flattrade / etc.).
  - Hard Risk Caps:
      * Max risk/trade: 1.0% - 2.0% of active capital (default 1.5%)
      * Max daily loss cap: 1.5× single-trade risk (auto-halt for session)
      * Max consecutive losses: 2 (auto-halt for session)
      * Max scalps per day: 3 (prevents STT/slippage overtrading bleed)
      * Time filter: blocks first 5 min (09:15-09:20) and last 15 min (15:15-15:30)
  - Hard Pre-Trade Gates:
      * Regime Gate (`market_regime_latest`): BLOCKS naked buys in `PINNING` or `EVENT_SHOCK`!
      * IV Rank Gate (`india_vix_iv_rank`): BLOCKS naked buys when IVR > 65%
      * Net-of-Cost Gate (`cost_and_sizing`): deducts EXACT FY 2026-27 STT (0.15% sell),
        NSE txn + IPFT, GST, Stamp Duty, Brokerage & slippage; requires Net R:R >= 1 : 1.5!
  - Full persistence in DuckDB:
      * `scalper_paper_journal` (every entry, exit, taxes, slippage, Net P&L, reason)
      * `scalper_config` (custom capital, risk %, broker, kill-switch)
      * Logs every trade signal into `prediction_telemetry` for closed-loop attribution!
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

import cost_and_sizing
import live_free_stream

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
CFG_PATH = DATA_DIR / "scalper_config.json"

DEFAULT_CFG = {
    "mode": "PAPER_ONLY",
    "capital_rs": 50000.0,
    "risk_pct": 1.5,
    "max_trades_per_day": 3,
    "max_consecutive_losses": 2,
    "min_net_rr": 1.5,
    "broker": "Zerodha",
    "slippage_pts": 0.5,
    "lot_size": 65,
    "kill_switch": False,
}


def load_config() -> dict[str, Any]:
    if not CFG_PATH.exists():
        CFG_PATH.write_text(json.dumps(DEFAULT_CFG, indent=2), encoding="utf-8")
    cfg = dict(DEFAULT_CFG)
    cfg.update(json.loads(CFG_PATH.read_text(encoding="utf-8")))
    cfg["mode"] = "PAPER_ONLY"  # Hard safety lock — never places real-money orders
    return cfg


def save_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    for k in ("capital_rs", "risk_pct", "max_trades_per_day", "max_consecutive_losses", "min_net_rr", "broker", "slippage_pts", "kill_switch"):
        if k in updates and updates[k] is not None:
            cfg[k] = updates[k]
    cfg["capital_rs"] = max(10000.0, float(cfg["capital_rs"]))
    cfg["risk_pct"] = max(0.5, min(2.0, float(cfg["risk_pct"])))
    cfg["max_trades_per_day"] = max(1, min(6, int(cfg["max_trades_per_day"])))
    cfg["mode"] = "PAPER_ONLY"
    CFG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def _init_journal(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS scalper_paper_journal (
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
            sl_price DOUBLE,
            target_price DOUBLE,
            exit_ltp DOUBLE,
            gross_pnl_rs DOUBLE,
            total_drag_rs DOUBLE,
            net_pnl_rs DOUBLE,
            net_rr DOUBLE,
            regime VARCHAR,
            signal_reason VARCHAR,
            exit_reason VARCHAR
        )
    """)


def _today_stats(con: duckdb.DuckDBPyConnection, cfg: dict[str, Any]) -> dict[str, Any]:
    today = dt.date.today().isoformat()
    _init_journal(con)
    df = con.execute("SELECT * FROM scalper_paper_journal WHERE trade_date = ? ORDER BY opened_at", [today]).df()
    closed = df[df["status"] == "CLOSED"] if not df.empty else pd.DataFrame()
    open_pos = df[df["status"] == "OPEN"] if not df.empty else pd.DataFrame()
    day_net = float(closed["net_pnl_rs"].sum()) if not closed.empty else 0.0
    max_risk_rs = cfg["capital_rs"] * (cfg["risk_pct"] / 100.0)
    daily_cap_rs = max_risk_rs * 1.5
    consec_losses = 0
    if not closed.empty:
        for val in reversed(closed["net_pnl_rs"].tolist()):
            if val < 0:
                consec_losses += 1
            else:
                break
    return {
        "trade_date": today,
        "trades_today": len(df),
        "open_count": len(open_pos),
        "day_net_pnl_rs": round(day_net, 2),
        "max_risk_per_trade_rs": round(max_risk_rs, 2),
        "daily_loss_cap_rs": round(daily_cap_rs, 2),
        "consecutive_losses": consec_losses,
        "halted_reason": (
            "MANUAL_KILL_SWITCH" if cfg.get("kill_switch") else
            ("DAILY_LOSS_CAP_HIT" if day_net <= -daily_cap_rs else
             ("MAX_CONSECUTIVE_LOSSES" if consec_losses >= cfg["max_consecutive_losses"] else
              ("MAX_TRADES_PER_DAY" if len(df) >= cfg["max_trades_per_day"] else None)))
        ),
    }


def _evaluate_signal_and_pick_contract(con: duckdb.DuckDBPyConnection, cfg: dict[str, Any]) -> dict[str, Any]:
    """Read REAL market state from DuckDB & live pulse to check every Constitution gate."""
    now = dt.datetime.now()
    mh = live_free_stream.is_nse_market_hours(now)
    hm = now.hour * 60 + now.minute
    in_safe_window = mh and ((9 * 60 + 20) <= hm <= (15 * 60 + 15))

    tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
    reg = con.execute("SELECT * FROM market_regime_latest").df().iloc[0].to_dict() if "market_regime_latest" in tbls else {}
    ivr = con.execute("SELECT * FROM india_vix_iv_rank").df().iloc[0].to_dict() if "india_vix_iv_rank" in tbls else {}
    futs = con.execute("SELECT * FROM futures_term_struct LIMIT 1").df().iloc[0].to_dict() if "futures_term_struct" in tbls else {}
    fp = con.execute("SELECT * FROM footprint_summary_latest LIMIT 1").df().iloc[0].to_dict() if "footprint_summary_latest" in tbls else {}
    opts = con.execute("SELECT strike, ce_ltp, pe_ltp, ce_oi, pe_oi, ce_delta, pe_delta FROM option_chain_gex ORDER BY strike").df() if "option_chain_gex" in tbls else pd.DataFrame()
    ms = json.loads((DATA_DIR / "microstructure" / "microstructure_summary.json").read_text(encoding="utf-8"))
    expiry = ms["layer_5_options_greeks_gex"]["expiry_date"]

    gates: list[dict[str, Any]] = []
    # Gate 1: Market Hours & No-Chop Window
    gates.append({
        "gate": "Market Safe Window (09:20–15:15 IST)",
        "passed": in_safe_window,
        "detail": "OPEN" if in_safe_window else "MARKET_CLOSED_OR_BUFFER",
    })
    # Gate 2: Regime Gate
    regime_name = str(reg.get("regime") or "UNKNOWN")
    reg_ok = regime_name in ("TREND", "TRANSITION")
    gates.append({
        "gate": "Regime Gate (Blocks PINNING / EVENT_SHOCK)",
        "passed": reg_ok,
        "detail": f"{regime_name} (size {reg.get('size_multiplier', 1.0)}x)",
    })
    # Gate 3: IV Rank Gate
    iv_rank = float(ivr.get("iv_rank_pct") or 50.0)
    iv_ok = iv_rank <= 65.0
    gates.append({
        "gate": "IV Rank Gate (≤65% for Option Buying)",
        "passed": iv_ok,
        "detail": f"IVR {iv_rank:.1f}% (VIX {ivr.get('current_vix')})",
    })

    # Direction bias from real Spot vs Gamma Flip + Weighted Breadth + Futures OI
    spot = float(reg.get("spot") or 0.0)
    flip = float(reg.get("gamma_flip") or spot)
    wb = float(reg.get("weighted_breadth") or 0.0)
    fut_reg = str(futs.get("oi_regime") or "")
    score = 0
    reasons = []
    if spot < flip:
        score -= 1
        reasons.append(f"Spot {spot:.1f} < Flip {flip:.1f}")
    elif spot > flip:
        score += 1
        reasons.append(f"Spot {spot:.1f} > Flip {flip:.1f}")
    if wb <= -0.35:
        score -= 1
        reasons.append(f"Breadth {wb:+.2f}")
    elif wb >= 0.35:
        score += 1
        reasons.append(f"Breadth {wb:+.2f}")
    if "Short" in fut_reg:
        score -= 1
        reasons.append(f"Fut {fut_reg}")
    elif "Long Buildup" in fut_reg:
        score += 1
        reasons.append(f"Fut {fut_reg}")

    side = "PE" if score <= -2 else ("CE" if score >= 2 else None)
    gates.append({
        "gate": "Multi-Factor Confluence (≥2 of 3 aligned)",
        "passed": side is not None,
        "detail": f"Score {score:+d} → {side or 'NO_EDGE'} ({'; '.join(reasons)})",
    })

    # Gate 5: Order-Flow Footprint Confluence (CVD + Stacked Imbalance Zones + Absorption)
    fp_bias = str(fp.get("orderflow_bias") or "UNAVAILABLE").upper()
    if fp and side:
        fp_conflict = (side == "CE" and fp_bias == "BEARISH") or (side == "PE" and fp_bias == "BULLISH")
        fp_ok = not fp_conflict
        fp_sl = fp.get("sl_long") if side == "CE" else fp.get("sl_short")
        fp_detail = (
            f"{fp.get('symbol')} bias={fp_bias} · CVD {int(fp.get('final_cvd') or 0):+,} · "
            f"Zones +{int(fp.get('stacked_buy_zones') or 0)}/-{int(fp.get('stacked_sell_zones') or 0)} · "
            f"Fut SL {fp_sl}"
        )
    elif fp:
        fp_ok = True
        fp_detail = f"{fp.get('symbol')} bias={fp_bias} · CVD {int(fp.get('final_cvd') or 0):+,} (waiting for direction)"
    else:
        fp_ok = True
        fp_detail = "Footprint snapshot pending (pick Footprint candle in /tv to refresh)"
    gates.append({
        "gate": "Footprint Order-Flow Gate (Blocks counter-flow buys)",
        "passed": fp_ok,
        "detail": fp_detail,
    })

    proposal = None
    if side and not opts.empty:
        # Pick liquid ATM / 1-strike ITM-near option with delta ~0.45-0.60
        delta_col = "ce_delta" if side == "CE" else "pe_delta"
        ltp_col = "ce_ltp" if side == "CE" else "pe_ltp"
        cand_df = opts[opts[ltp_col] > 15].copy()
        if not cand_df.empty:
            cand_df["d_dist"] = (cand_df[delta_col].abs() - 0.50).abs()
            best = cand_df.sort_values("d_dist").iloc[0]
            entry = float(best[ltp_col])
            strike = float(best["strike"])
            lot = int(cfg["lot_size"])
            max_risk_rs = cfg["capital_rs"] * (cfg["risk_pct"] / 100.0) * float(reg.get("size_multiplier") or 1.0)
            sl_pts = max(4.0, min(entry * 0.30, round(max_risk_rs / lot, 2)))
            tgt_pts = round(sl_pts * 2.0, 2)  # Target 2:1 gross before checking net R:R
            sl_px = round(max(1.0, entry - sl_pts), 2)
            tgt_px = round(entry + tgt_pts, 2)
            # Check exact FY 2026-27 net-of-cost via cost_and_sizing!
            win_b = next(b for b in cost_and_sizing.calculate_all_brokers("options", entry, tgt_px, lot, cfg["slippage_pts"]) if b["broker"] == cfg["broker"])
            los_b = next(b for b in cost_and_sizing.calculate_all_brokers("options", entry, sl_px, lot, cfg["slippage_pts"]) if b["broker"] == cfg["broker"])
            net_win = float(win_b["net_pnl"])
            net_loss = abs(float(los_b["net_pnl"]))
            net_rr = round(net_win / max(1.0, net_loss), 2)
            rr_ok = (entry * lot) <= cfg["capital_rs"] and net_rr >= cfg["min_net_rr"]
            gates.append({
                "gate": f"Net-of-Cost R:R ≥ 1:{cfg['min_net_rr']} ({cfg['broker']}, FY26-27 STT)",
                "passed": rr_ok,
                "detail": f"Lot ₹{entry*lot:,.0f} | Net Win ₹{net_win:,.0f} / Net Loss ₹{net_loss:,.0f} (1:{net_rr})",
            })
            proposal = {
                "instrument": f"NIFTY {expiry} {strike:.0f} {side}",
                "side": side,
                "strike": strike,
                "expiry": expiry,
                "lots": 1,
                "qty": lot,
                "entry_ltp": round(entry, 2),
                "lot_cost_rs": round(entry * lot, 2),
                "sl_price": sl_px,
                "target_price": tgt_px,
                "net_win_rs": round(net_win, 2),
                "net_loss_rs": round(net_loss, 2),
                "drag_rs": round(float(win_b["total_drag"]), 2),
                "net_rr": net_rr,
                "regime": regime_name,
                "reason": "; ".join(reasons),
            }

    all_passed = all(g["passed"] for g in gates)
    return {"gates": gates, "all_gates_passed": all_passed, "proposal": proposal, "market_open_safe": in_safe_window}


def get_status() -> dict[str, Any]:
    cfg = load_config()
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        if "scalper_paper_journal" in tbls:
            jdf = con.execute("SELECT * FROM scalper_paper_journal ORDER BY opened_at DESC LIMIT 30").df()
            journal = json.loads(jdf.to_json(orient="records"))
            open_pos = [r for r in journal if r["status"] == "OPEN"]
            closed = [r for r in journal if r["status"] == "CLOSED"]
            wins = sum(1 for r in closed if (r.get("net_pnl_rs") or 0) > 0)
            today_str = dt.date.today().isoformat()
            t_df = [r for r in journal if r["trade_date"] == today_str]
            t_closed = [r for r in t_df if r["status"] == "CLOSED"]
            day_net = sum(float(r.get("net_pnl_rs") or 0) for r in t_closed)
            consec_l = 0
            for r in t_closed:
                if (r.get("net_pnl_rs") or 0) < 0:
                    consec_l += 1
                else:
                    break
        else:
            journal, open_pos, closed, wins, t_df, day_net, consec_l = [], [], [], 0, [], 0.0, 0
        max_r = cfg["capital_rs"] * (cfg["risk_pct"] / 100.0)
        stats = {
            "trades_today": len(t_df),
            "open_count": len(open_pos),
            "day_net_pnl_rs": round(day_net, 2),
            "max_risk_per_trade_rs": round(max_r, 2),
            "daily_loss_cap_rs": round(max_r * 1.5, 2),
            "consecutive_losses": consec_l,
            "total_closed": len(closed),
            "win_rate_pct": round(wins / len(closed) * 100.0, 1) if closed else None,
            "halted_reason": (
                "MANUAL_KILL_SWITCH" if cfg.get("kill_switch") else
                ("DAILY_LOSS_CAP_HIT" if day_net <= -(max_r * 1.5) else
                 ("MAX_CONSECUTIVE_LOSSES" if consec_l >= cfg["max_consecutive_losses"] else
                  ("MAX_TRADES_PER_DAY" if len(t_df) >= cfg["max_trades_per_day"] else None)))
            ),
        }
        ev = _evaluate_signal_and_pick_contract(con, cfg)
    finally:
        con.close()
    return {"config": cfg, "stats": stats, "evaluation": ev, "open_positions": open_pos, "journal": journal}


def scan_and_paper_execute(force_preview_only: bool = True) -> dict[str, Any]:
    """Scan live gates; opens a PAPER trade ONLY if ALL gates pass AND not halted."""
    cfg = load_config()
    con = duckdb.connect(str(DB_PATH))
    try:
        _init_journal(con)
        stats = _today_stats(con, cfg)
        ev = _evaluate_signal_and_pick_contract(con, cfg)
        if stats["halted_reason"]:
            return {"action": "HALTED", "reason": stats["halted_reason"], "stats": stats, "evaluation": ev}
        if stats["open_count"] >= 1:
            return {"action": "SKIPPED_POSITION_OPEN", "reason": "Max 1 open scalp at a time", "stats": stats, "evaluation": ev}
        if force_preview_only or not ev["all_gates_passed"] or not ev["proposal"]:
            return {"action": "NO_TRADE_GATES_BLOCKED" if not ev["all_gates_passed"] else "PREVIEW_READY", "stats": stats, "evaluation": ev}

        p = ev["proposal"]
        tid = f"SCP-{dt.date.today().strftime('%Y%m%d')}-{uuid.uuid4().hex[:5].upper()}"
        now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S IST")
        con.execute(
            "INSERT INTO scalper_paper_journal VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [tid, dt.date.today().isoformat(), now_s, None, "OPEN", p["instrument"], p["side"],
             p["strike"], p["expiry"], p["lots"], p["qty"], p["entry_ltp"], p["sl_price"], p["target_price"],
             None, None, p["drag_rs"], None, p["net_rr"], p["regime"], p["reason"], None],
        )
        # Log into closed-loop telemetry!
        con.execute(
            "CREATE TABLE IF NOT EXISTS prediction_telemetry (prediction_id VARCHAR, timestamp VARCHAR, symbol VARCHAR, regime_tag VARCHAR, predicted_dir VARCHAR, predicted_prob DOUBLE, entry_price DOUBLE, realized_price DOUBLE, outcome_hit INTEGER, horizon VARCHAR, factor_json VARCHAR)"
        )
        con.execute(
            "INSERT INTO prediction_telemetry VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [tid, now_s, p["instrument"], p["regime"], "UP" if p["side"] == "CE" else "DOWN", 0.58, p["entry_ltp"], None, None, "INTRADAY_SCALP", json.dumps(p)],
        )
        return {"action": "PAPER_OPENED", "trade_id": tid, "proposal": p, "stats": _today_stats(con, cfg), "evaluation": ev}
    finally:
        con.close()


if __name__ == "__main__":
    st = get_status()
    print(json.dumps({"stats": st["stats"], "gates": st["evaluation"]["gates"], "proposal": st["evaluation"]["proposal"]}, indent=2))
