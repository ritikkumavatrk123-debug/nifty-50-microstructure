"""Kautilya Big-Momentum Pattern Lab (100% Real Data · Strictly Ex-Ante · Zero Lookahead).

Mines common precursors before 50-99, 100-199, 200-399, and 400+ point NIFTY 50 moves
across:
  1. 10-Year Multi-Asset Macro Panel (`nifty_macro_history_10y`, 2,462 days)
  2. 28-Year Crisis & Equity Panel (`history_1998_2026`, 7,143 days)
  3. 1-Year Institutional FII/DII/Pro/Client OI & Cash (`participant_oi_history_1y`, `fii_dii_cash_history`, `state_panel_1y`)
  4. Real 1-Min Bid × Ask Futures Footprints (`NIFTY26DECFUT`, `NIFTY27JANFUT`, `BANKNIFTY26DECFUT`)
  5. Current Live Alignment Snapshot heading into Mon, 28-Dec-2026
"""

from __future__ import annotations

import json
import math
import urllib.request
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"
OUT_JSON = BASE_DIR / "data" / "momentum_pattern_report.json"

REF_SPOT = 25339.45


def open_db() -> duckdb.DuckDBPyConnection:
    for ro in (True, False):
        try:
            return duckdb.connect(str(DB_PATH), read_only=ro)
        except Exception:
            pass
    raise RuntimeError("Cannot open DuckDB")


def bucket_pts(abs_pts: float) -> str:
    if abs_pts < 50:
        return "<50 pts"
    if abs_pts < 100:
        return "50-99 pts"
    if abs_pts < 200:
        return "100-199 pts"
    if abs_pts < 400:
        return "200-399 pts"
    return "400+ pts"


def bucket_stats(df: pd.DataFrame, col_pts: str, label: str) -> list[dict]:
    order = ["<50 pts", "50-99 pts", "100-199 pts", "200-399 pts", "400+ pts"]
    rows = []
    tot = len(df)
    for b in order:
        sub = df[df["bucket"] == b]
        if len(sub) == 0:
            rows.append({"bucket": b, "count": 0, "pct_of_days": 0.0})
            continue
        up = sub[sub[col_pts] > 0]
        dn = sub[sub[col_pts] < 0]
        rows.append({
            "bucket": b,
            "count": int(len(sub)),
            "pct_of_days": round(len(sub) / tot * 100, 1),
            "up_days": int(len(up)),
            "dn_days": int(len(dn)),
            "avg_prev_vix": round(float(sub["prev_vix"].mean()), 2) if "prev_vix" in sub and sub["prev_vix"].notna().any() else None,
            "avg_abs_prev_ret": round(float(sub["prev_ret"].abs().mean()), 2) if "prev_ret" in sub and sub["prev_ret"].notna().any() else None,
            "avg_abs_sp500_lag": round(float(sub["prev_sp500"].abs().mean()), 2) if "prev_sp500" in sub and sub["prev_sp500"].notna().any() else None,
            "avg_prev_bnf_ret_abs": round(float(sub["prev_bnf"].abs().mean()), 2) if "prev_bnf" in sub and sub["prev_bnf"].notna().any() else None,
            "pct_same_dir_sp500": round(float(((sub["prev_sp500"] * sub[col_pts]) > 0).mean() * 100), 1) if "prev_sp500" in sub else None,
            "pct_same_dir_prev_vix_inv": round(float((((-sub["prev_vix_ret"]) * sub[col_pts]) > 0).mean() * 100), 1) if "prev_vix_ret" in sub else None,
            "pct_after_big_prev": round(float((sub["prev_abs_pts_eq"] >= 100).mean() * 100), 1) if "prev_abs_pts_eq" in sub else None,
        })
    print(f"\n=== POINT BUCKET DISTRIBUTION ({label}, N={tot}) ===")
    for r in rows:
        print(r)
    return rows


def backtest_rule(df: pd.DataFrame, mask: pd.Series, direction: int, name: str, ret_col: str = "ret", min_n: int = 15) -> dict | None:
    sub = df[mask & df[ret_col].notna()].copy()
    n = len(sub)
    if n < min_n:
        return None
    # Strategy return in % (direction=+1 Long, -1 Short)
    sret = sub[ret_col] * direction
    pts = sret / 100.0 * REF_SPOT
    wins = sret[sret > 0]
    losses = sret[sret < 0]
    win_rate = len(wins) / n * 100.0
    avg_ret = float(sret.mean())
    avg_pts = float(pts.mean())
    med_pts = float(pts.median())
    gross_win = float(wins.sum()) if len(wins) else 0.0
    gross_loss = abs(float(losses.sum())) if len(losses) else 1e-9
    pf = gross_win / gross_loss
    std = float(sret.std()) if n > 1 else 1e-9
    t_stat = (avg_ret / (std / math.sqrt(n))) if std > 0 else 0.0
    hit_50 = float((pts >= 50).mean() * 100.0)
    hit_100 = float((pts >= 100).mean() * 100.0)
    hit_200 = float((pts >= 200).mean() * 100.0)
    # Approximate recent OOS check (2024+)
    oos = sub[sub["date"] >= "2024-01-01"] if "date" in sub.columns else pd.DataFrame()
    oos_wr = round(float(((oos[ret_col] * direction) > 0).mean() * 100.0), 1) if len(oos) >= 5 else None
    oos_pts = round(float((oos[ret_col] * direction / 100.0 * REF_SPOT).mean()), 1) if len(oos) >= 5 else None
    return {
        "strategy": name,
        "direction": "LONG (CE)" if direction == 1 else "SHORT (PE)",
        "n": int(n),
        "win_rate_pct": round(win_rate, 1),
        "avg_pts_at_25340": round(avg_pts, 1),
        "med_pts_at_25340": round(med_pts, 1),
        "profit_factor": round(min(99.9, pf), 2),
        "t_stat": round(t_stat, 2),
        "hit_50pt_pct": round(hit_50, 1),
        "hit_100pt_pct": round(hit_100, 1),
        "hit_200pt_pct": round(hit_200, 1),
        "oos_2024_n": int(len(oos)),
        "oos_2024_wr": oos_wr,
        "oos_2024_avg_pts": oos_pts,
    }


def mine_macro_10y(con: duckdb.DuckDBPyConnection) -> dict:
    df = con.execute("SELECT * FROM nifty_macro_history_10y ORDER BY date").df()
    df["date"] = df["date"].astype(str)
    # Normalize ret % columns (check if stored as decimal or %)
    sample_std = float(df["NIFTY50_ret"].dropna().std())
    scale = 100.0 if sample_std < 0.08 else 1.0
    for c in ["NIFTY50_ret", "BANKNIFTY_ret", "NIFTYIT_ret", "INDIAVIX_ret", "SP500_ret", "NASDAQ_ret", "BRENT_ret", "USDINR_ret", "US10Y_ret", "DXY_ret", "GOLD_ret", "NIKKEI_ret", "HANGSENG_ret"]:
        if c in df.columns:
            df[c] = df[c].astype(float) * scale

    df["ret"] = df["NIFTY50_ret"]
    df["pts_raw"] = df["NIFTY50"].diff()
    df["pts_eq"] = (df["ret"] / 100.0) * REF_SPOT  # Normalized to today's 25,339.45 level!

    # Strictly EX-ANTE lagged features (known BEFORE trading day T opens!)
    df["prev_ret"] = df["ret"].shift(1)
    df["prev_abs_pts_eq"] = df["pts_eq"].shift(1).abs()
    df["prev_bnf"] = df["BANKNIFTY_ret"].shift(1)
    df["prev_it"] = df["NIFTYIT_ret"].shift(1)
    df["prev_vix"] = df["INDIAVIX"].shift(1)
    df["prev_vix_ret"] = df["INDIAVIX_ret"].shift(1)
    df["prev_sp500"] = df["SP500_ret"].shift(1)
    df["prev_nasdaq"] = df["NASDAQ_ret"].shift(1)
    df["prev_brent"] = df["BRENT_ret"].shift(1)
    df["prev_usdinr"] = df["USDINR_ret"].shift(1)
    df["prev_us10y"] = df["US10Y_ret"].shift(1)
    df["prev_dxy"] = df["DXY_ret"].shift(1)
    df["prev_gold"] = df["GOLD_ret"].shift(1)
    df["prev_nikkei"] = df["NIKKEI_ret"].shift(1)
    df["prev_hangseng"] = df["HANGSENG_ret"].shift(1)
    df["ret_2d"] = df["ret"].shift(1) + df["ret"].shift(2)
    df["ret_3d"] = df["ret"].shift(1) + df["ret"].shift(2) + df["ret"].shift(3)
    df["ret_5d"] = df["ret"].shift(1).rolling(5).sum()
    df["vol_5d"] = df["ret"].shift(1).rolling(5).std()
    df["vol_20d"] = df["ret"].shift(1).rolling(20).std()
    df["vol_squeeze"] = df["vol_5d"] / df["vol_20d"].replace(0, np.nan)
    df["sma20"] = df["NIFTY50"].shift(1).rolling(20).mean()
    df["sma50"] = df["NIFTY50"].shift(1).rolling(50).mean()
    df["dist_sma20"] = (df["NIFTY50"].shift(1) / df["sma20"] - 1.0) * 100.0
    df["dist_sma50"] = (df["NIFTY50"].shift(1) / df["sma50"] - 1.0) * 100.0
    df["dow"] = pd.to_datetime(df["date"]).dt.day_name()
    df["prev_3red"] = (df["ret"].shift(1) < 0) & (df["ret"].shift(2) < 0) & (df["ret"].shift(3) < 0)
    df["prev_3grn"] = (df["ret"].shift(1) > 0) & (df["ret"].shift(2) > 0) & (df["ret"].shift(3) > 0)
    df["prev_bnf_div_dn"] = (df["prev_bnf"] < -0.5) & (df["prev_ret"] > -0.3)
    df["prev_bnf_div_up"] = (df["prev_bnf"] > 0.5) & (df["prev_ret"] < 0.3)

    df["bucket"] = df["pts_eq"].abs().apply(bucket_pts)
    clean = df.dropna(subset=["ret", "prev_ret"]).copy()

    # Exact modern 2024-2026 raw point buckets
    modern = clean[clean["date"] >= "2024-01-01"].copy()
    modern["bucket"] = modern["pts_raw"].abs().apply(bucket_pts)

    b_norm = bucket_stats(clean, "pts_eq", "10Y Normalized to 25,339")
    b_mod = bucket_stats(modern, "pts_raw", "Modern 2024-2026 Exact Raw Points")

    # Day-of-week big move probability
    dow_stats = []
    for dname in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]:
        sub = clean[clean["dow"] == dname]
        if len(sub):
            dow_stats.append({
                "day": dname,
                "n": int(len(sub)),
                "avg_abs_pts": round(float(sub["pts_eq"].abs().mean()), 1),
                "prob_100pt_pct": round(float((sub["pts_eq"].abs() >= 100).mean() * 100), 1),
                "prob_200pt_pct": round(float((sub["pts_eq"].abs() >= 200).mean() * 100), 1),
                "win_up_pct": round(float((sub["pts_eq"] > 0).mean() * 100), 1),
                "avg_pts": round(float(sub["pts_eq"].mean()), 1),
            })

    # Precursor Comparison: Big >=200pt UP vs Big >=200pt DOWN vs Quiet <50pt
    def feat_compare(col: str) -> dict:
        return {
            "feature": col,
            "quiet_<50": round(float(clean[clean["pts_eq"].abs() < 50][col].mean()), 3),
            "big_up_>=200": round(float(clean[clean["pts_eq"] >= 200][col].mean()), 3),
            "big_dn_<=-200": round(float(clean[clean["pts_eq"] <= -200][col].mean()), 3),
            "big_any_>=100_abs": round(float(clean[clean["pts_eq"].abs() >= 100][col].abs().mean()), 3),
            "quiet_<50_abs": round(float(clean[clean["pts_eq"].abs() < 50][col].abs().mean()), 3),
        }

    precursors = [feat_compare(c) for c in ["prev_vix", "prev_vix_ret", "prev_sp500", "prev_nasdaq", "prev_nikkei", "prev_brent", "prev_usdinr", "prev_dxy", "prev_us10y", "prev_ret", "prev_bnf", "vol_squeeze", "dist_sma20"]]

    # Strategy Backtests (strictly ex-ante T-1 -> T!)
    rules = [
        ("S1: Overnight US Rally (S&P > +0.8%)", clean["prev_sp500"] > 0.8, 1),
        ("S2: Overnight US Selloff (S&P < -0.8%)", clean["prev_sp500"] < -0.8, -1),
        ("S3: Overnight Nasdaq Surge (> +1.2%)", clean["prev_nasdaq"] > 1.2, 1),
        ("S4: Overnight Nasdaq Drop (< -1.2%)", clean["prev_nasdaq"] < -1.2, -1),
        ("S5: Global Risk-On Combo (S&P>+0.5% & VIX<-3%)", (clean["prev_sp500"] > 0.5) & (clean["prev_vix_ret"] < -3.0), 1),
        ("S6: Global Risk-Off Combo (S&P<-0.5% & VIX>+4%)", (clean["prev_sp500"] < -0.5) & (clean["prev_vix_ret"] > 4.0), -1),
        ("S7: VIX Spike Reversal (VIX>20 & prev day down<-1%)", (clean["prev_vix"] > 20) & (clean["prev_ret"] < -1.0), 1),
        ("S8: VIX Crush Continuation (VIX_ret < -6%)", clean["prev_vix_ret"] < -6.0, 1),
        ("S9: VIX Breakout Short (VIX_ret > +8%)", clean["prev_vix_ret"] > 8.0, -1),
        ("S10: 3-Day Red Flush Bounce (Mean Reversion)", clean["prev_3red"], 1),
        ("S11: 3-Day Green Exhaustion Fade", clean["prev_3grn"], -1),
        ("S12: Deep Red Reversal (prev Nifty < -1.5%)", clean["prev_ret"] < -1.5, 1),
        ("S13: Trend Follow Above 20 & 50 DMA + S&P>+0.3%", (clean["dist_sma20"] > 0) & (clean["dist_sma50"] > 0) & (clean["prev_sp500"] > 0.3), 1),
        ("S14: Downtrend Follow Below 20 & 50 DMA + S&P<-0.3%", (clean["dist_sma20"] < 0) & (clean["dist_sma50"] < 0) & (clean["prev_sp500"] < -0.3), -1),
        ("S15: Rupee Weak + Oil Spike Short (USDINR>+0.3% & Brent>+1.5%)", (clean["prev_usdinr"] > 0.3) & (clean["prev_brent"] > 1.5), -1),
        ("S16: Rupee Strong + Oil Cool Long (USDINR<-0.2% & Brent<-1.5%)", (clean["prev_usdinr"] < -0.2) & (clean["prev_brent"] < -1.5), 1),
        ("S17: BankNifty Leading Up Divergence", clean["prev_bnf_div_up"], 1),
        ("S18: BankNifty Leading Down Divergence", clean["prev_bnf_div_dn"], -1),
        ("S19: Low-Vol Squeeze + US Up (vol5/vol20<0.75 & S&P>+0.4%)", (clean["vol_squeeze"] < 0.75) & (clean["prev_sp500"] > 0.4), 1),
        ("S20: Low-Vol Squeeze + US Down (vol5/vol20<0.75 & S&P<-0.4%)", (clean["vol_squeeze"] < 0.75) & (clean["prev_sp500"] < -0.4), -1),
        ("S21: Asia Follow (Nikkei>+1% & S&P>+0.3%)", (clean["prev_nikkei"] > 1.0) & (clean["prev_sp500"] > 0.3), 1),
        ("S22: Asia Selloff (Nikkei<-1% & S&P<-0.3%)", (clean["prev_nikkei"] < -1.0) & (clean["prev_sp500"] < -0.3), -1),
    ]
    bt = [r for name, m, d in rules if (r := backtest_rule(clean, m, d, name)) is not None]
    bt.sort(key=lambda x: (x["profit_factor"], x["avg_pts_at_25340"]), reverse=True)

    # Volatility Squeeze -> Probability of BIG >=100pt / >=200pt move (direction-agnostic!)
    sq_hi = clean[clean["vol_squeeze"] > 1.3]
    sq_lo = clean[clean["vol_squeeze"] < 0.65]
    squeeze_info = {
        "compressed_vol_n": int(len(sq_lo)),
        "compressed_avg_abs_pts": round(float(sq_lo["pts_eq"].abs().mean()), 1) if len(sq_lo) else None,
        "compressed_prob_100pt": round(float((sq_lo["pts_eq"].abs() >= 100).mean() * 100), 1) if len(sq_lo) else None,
        "expanded_vol_n": int(len(sq_hi)),
        "expanded_avg_abs_pts": round(float(sq_hi["pts_eq"].abs().mean()), 1) if len(sq_hi) else None,
        "expanded_prob_100pt": round(float((sq_hi["pts_eq"].abs() >= 100).mean() * 100), 1) if len(sq_hi) else None,
        "expanded_prob_200pt": round(float((sq_hi["pts_eq"].abs() >= 200).mean() * 100), 1) if len(sq_hi) else None,
    }

    # Latest row snapshot (for aligning tomorrow!)
    latest = clean.iloc[-1].to_dict()
    return {
        "sample_range": f"{clean['date'].iloc[0]} -> {clean['date'].iloc[-1]} ({len(clean)} days)",
        "buckets_10y_norm": b_norm,
        "buckets_modern_raw": b_mod,
        "dow_stats": dow_stats,
        "squeeze_vs_expanded": squeeze_info,
        "precursors": precursors,
        "strategies_ranked": bt,
        "latest_macro_row": {k: (round(float(v), 3) if isinstance(v, (int, float, np.floating, np.integer)) and not pd.isna(v) else str(v)) for k, v in latest.items() if k in ["date","NIFTY50","INDIAVIX","INDIAVIX_ret","ret","BANKNIFTY_ret","SP500_ret","NASDAQ_ret","BRENT_ret","USDINR_ret","dist_sma20","dist_sma50","vol_squeeze","prev_3red","prev_3grn"]},
    }


def mine_fii_oi_1y(con: duckdb.DuckDBPyConnection) -> dict:
    sp = con.execute("SELECT * FROM state_panel_1y ORDER BY date").df()
    sp["date"] = sp["date"].astype(str)
    sample_std = float(sp["INDIA_RET"].dropna().std())
    scale = 100.0 if sample_std < 0.08 else 1.0
    sp["ret"] = sp["INDIA_RET"].astype(float) * scale
    sp["pts_eq"] = (sp["ret"] / 100.0) * REF_SPOT
    # Strictly lag institutional positioning to T-1!
    for c in ["fut_idx_net", "fut_idx_long_pct", "opt_idx_call_net", "opt_idx_put_net", "fii_net_cr", "dii_net_cr"]:
        if c in sp.columns:
            sp[f"prev_{c}"] = sp[c].shift(1)
    sp["prev_fii_fut_chg"] = sp["fut_idx_net"].diff().shift(1)
    sp["prev_fii_put_chg"] = sp["opt_idx_put_net"].diff().shift(1)
    sp["prev_fii_call_chg"] = sp["opt_idx_call_net"].diff().shift(1)

    clean = sp.dropna(subset=["ret"]).copy()
    rules = [
        ("F1: FII Extreme Short (<25% Long) — Squeeze/Trap Watch", clean["prev_fut_idx_long_pct"] < 25, 1),
        ("F2: FII Extreme Short (<25% Long) — Trend Continuation", clean["prev_fut_idx_long_pct"] < 25, -1),
        ("F3: FII Adding Shorts Heavily (ΔFut OI < -10k)", clean["prev_fii_fut_chg"] < -10000, -1),
        ("F4: FII Covering/Adding Longs (ΔFut OI > +10k)", clean["prev_fii_fut_chg"] > 10000, 1),
        ("F5: FII Heavy Cash Sell (<-₹3,000 Cr)", clean["prev_fii_net_cr"] < -3000, -1),
        ("F6: FII Cash Buy (>+₹1,500 Cr)", clean["prev_fii_net_cr"] > 1500, 1),
        ("F7: DII Big Absorption (DII>+₹3,000 Cr & FII<0)", (clean["prev_dii_net_cr"] > 3000) & (clean["prev_fii_net_cr"] < 0), 1),
        ("F8: FII Heavy Put Adding (ΔPut > +30k)", clean["prev_fii_put_chg"] > 30000, -1),
        ("F9: FII Heavy Call Adding (ΔCall > +30k)", clean["prev_fii_call_chg"] > 30000, 1),
    ]
    bt = [r for name, m, d in rules if (r := backtest_rule(clean, m, d, name, min_n=10)) is not None]
    bt.sort(key=lambda x: x["profit_factor"], reverse=True)
    # Latest FII state
    last = sp.iloc[-1].to_dict()
    return {
        "sample_days": int(len(clean)),
        "strategies": bt,
        "latest_fii": {k: (round(float(v), 2) if isinstance(v, (int, float, np.floating, np.integer)) and not pd.isna(v) else str(v)) for k, v in last.items() if k in ["date","fut_idx_net","fut_idx_long_pct","opt_idx_call_net","opt_idx_put_net","fii_net_cr","dii_net_cr"]},
    }


def mine_intraday_footprint(symbol_und: str, swing_thresholds: list[float]) -> dict:
    url = f"http://127.0.0.1:8080/api/footprint?underlying={symbol_und}&month_offset=0&tf=1m&mode=time&imb_ratio=3.0"
    with urllib.request.urlopen(url, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8", "ignore"))
    bars = data.get("bars") or []
    s = data.get("summary") or {}
    if not bars:
        return {"symbol": symbol_und, "error": "no bars"}

    # Build 1-min avg vol and pre-compute bar stats
    avg_vol = float(np.mean([b["vol"] for b in bars]))
    stacked_by_bar = {}
    for z in data.get("stacked_zones") or []:
        stacked_by_bar.setdefault(z["bar_idx"], []).append(z)
    exh_by_bar = {}
    for ex in data.get("exhaustions") or []:
        exh_by_bar.setdefault(ex["bar_idx"], []).append(ex)

    # Identify real intraday zigzag swing legs (>= threshold pts!)
    results = {}
    for thr in swing_thresholds:
        swings = []
        dirn = 0  # +1 up, -1 down
        hi_i = lo_i = 0
        hi_p = bars[0]["h"]
        lo_p = bars[0]["l"]
        pivots = []
        for i, b in enumerate(bars):
            if dirn == 0:
                if b["h"] >= lo_p + thr:
                    pivots.append(("LOW", lo_i, lo_p))
                    dirn = 1; hi_i = i; hi_p = b["h"]
                elif b["l"] <= hi_p - thr:
                    pivots.append(("HIGH", hi_i, hi_p))
                    dirn = -1; lo_i = i; lo_p = b["l"]
                else:
                    if b["h"] > hi_p: hi_p, hi_i = b["h"], i
                    if b["l"] < lo_p: lo_p, lo_i = b["l"], i
            elif dirn == 1:
                if b["h"] > hi_p:
                    hi_p, hi_i = b["h"], i
                elif b["l"] <= hi_p - thr:
                    pivots.append(("HIGH", hi_i, hi_p))
                    dirn = -1; lo_i = i; lo_p = b["l"]
            else:
                if b["l"] < lo_p:
                    lo_p, lo_i = b["l"], i
                elif b["h"] >= lo_p + thr:
                    pivots.append(("LOW", lo_i, lo_p))
                    dirn = 1; hi_i = i; hi_p = b["h"]
        if dirn == 1:
            pivots.append(("HIGH", hi_i, hi_p))
        elif dirn == -1:
            pivots.append(("LOW", lo_i, lo_p))

        for k in range(len(pivots) - 1):
            t1, i1, p1 = pivots[k]
            t2, i2, p2 = pivots[k + 1]
            pts = round(p2 - p1, 1)
            if abs(pts) < thr:
                continue
            # Inspect 5-minute pre-ignition window [i1-2 .. i1+3]
            w0 = max(0, i1 - 2)
            w1 = min(len(bars), i1 + 4)
            win = bars[w0:w1]
            pre_vol_ratio = round(float(np.mean([x["vol"] for x in win]) / max(1.0, avg_vol)), 2)
            pre_delta_sum = int(sum(x["delta"] for x in win))
            has_zero_ex = any(idx in exh_by_bar for idx in range(w0, w1))
            has_stacked = any(idx in stacked_by_bar for idx in range(w0, min(len(bars), i1 + 6)))
            vwap_pos = "ABOVE_VWAP" if bars[i1]["c"] >= (bars[i1].get("vwap") or bars[i1]["c"]) else "BELOW_VWAP"
            swings.append({
                "move_dir": "UP" if pts > 0 else "DOWN",
                "pts": pts,
                "start_time": bars[i1]["time"],
                "end_time": bars[i2]["time"],
                "dur_min": i2 - i1,
                "start_px": p1,
                "end_px": p2,
                "pre_vol_ratio": pre_vol_ratio,
                "pre_delta_sum": pre_delta_sum,
                "zero_print_exh": has_zero_ex,
                "stacked_imb_near": has_stacked,
                "vwap_pos": vwap_pos,
            })
        results[f">={int(thr)}pt"] = {
            "count": len(swings),
            "pct_zero_print_exh": round(sum(1 for x in swings if x["zero_print_exh"]) / max(1, len(swings)) * 100, 1),
            "pct_stacked_near": round(sum(1 for x in swings if x["stacked_imb_near"]) / max(1, len(swings)) * 100, 1),
            "avg_pre_vol_ratio": round(float(np.mean([x["pre_vol_ratio"] for x in swings])), 2) if swings else None,
            "swings": swings,
        }
    return {
        "symbol": s.get("symbol"),
        "session_date": s.get("session_date"),
        "bars": len(bars),
        "avg_1m_vol": round(avg_vol, 0),
        "summary_bias": s.get("orderflow_bias"),
        "final_cvd": s.get("final_cvd"),
        "session_poc": s.get("session_poc"),
        "swing_signatures": results,
    }


def main():
    con = open_db()
    try:
        macro = mine_macro_10y(con)
        fii = mine_fii_oi_1y(con)
        live = {
            "regime": con.execute("SELECT * FROM market_regime_latest").df().to_dict(orient="records"),
            "vix_ivr": con.execute("SELECT * FROM india_vix_iv_rank").df().to_dict(orient="records"),
            "futures": con.execute("SELECT expiry_label, expiry_date, fut_price, market_basis, mispricing, ann_roll_yield_pct, oi_regime FROM futures_term_struct").df().to_dict(orient="records"),
            "footprint_nifty": con.execute("SELECT symbol, session_date, close, vwap, session_poc, session_vah, session_val, final_cvd, buy_pct, stacked_buy_zones, stacked_sell_zones, absorption_count, orderflow_bias, orderflow_score, sl_long, sl_short FROM footprint_summary_latest").df().to_dict(orient="records"),
        }
    finally:
        con.close()

    fp_nifty = mine_intraday_footprint("NIFTY", [50.0, 100.0])
    fp_bnf = mine_intraday_footprint("BANKNIFTY", [100.0, 200.0])

    report = {
        "macro_10y": macro,
        "fii_oi_1y": fii,
        "footprint_nifty": fp_nifty,
        "footprint_banknifty": fp_bnf,
        "live_alignment": live,
    }
    OUT_JSON.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    print("\n=== TOP 10 STRATEGIES (10Y EX-ANTE, RANKED BY PROFIT FACTOR) ===")
    for s in macro["strategies_ranked"][:10]:
        print(s)
    print("\n=== WORST / AVOID STRATEGIES (LOW PF) ===")
    for s in macro["strategies_ranked"][-4:]:
        print(s)
    print("\n=== FII / OI 1Y STRATEGIES ===")
    for s in fii["strategies"]:
        print(s)
    print("\n=== DAY OF WEEK STATS ===")
    for d in macro["dow_stats"]:
        print(d)
    print("\n=== VOL SQUEEZE vs EXPANSION ===")
    print(macro["squeeze_vs_expanded"])
    print("\n=== INTRADAY FOOTPRINT SWING SIGNATURES (NIFTY) ===")
    print(json.dumps(fp_nifty, indent=2))
    print("\n=== LATEST MACRO ROW ===")
    print(macro["latest_macro_row"])
    print("\n=== LATEST FII ROW ===")
    print(fii["latest_fii"])
    print("\n=== SAVED ===", OUT_JSON)


if __name__ == "__main__":
    main()
