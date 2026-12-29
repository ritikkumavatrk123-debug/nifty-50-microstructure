"""Dynamic Institutional Order-Flow Footprint Engine v2 (100% REAL EXCHANGE DATA).

Fetches 1-minute Bid × Ask price-level footprint bars routed through `rate_limiter.LIMITER`
(<=70% safety cap, TTL cache, 403/429 back-off) and adds full institutional footprint analytics:
  - Dynamic futures symbol resolver: NEVER hardcodes month/year!
    Reads active expiry dates from DuckDB `futures_term_struct` (with calendar fallback).
  - Customizable Time Units (`1m`, `3m`, `5m`, `15m`, `30m`, `60m`) aggregated from real 1-min levels.
  - Bar-Based Reversal Mode (`mode=reversal`, `rev_pts=N`) built from real 1-min OHLC + level flow.
  - True Diagonal Imbalance Detection (customizable ratio, default 3.0× = 300%):
      * BUY Imbalance (Green / Ask Lift):  Ask[p] >= max(min_vol, Bid[p - tick] * ratio)
      * SELL Imbalance (Red / Bid Hit):    Bid[p] >= max(min_vol, Ask[p + tick] * ratio)
    (Note: in real exchange order-flow, Bid column = market sells hitting bid, Ask column = market buys lifting ask.)
  - Stacked / Bloc Imbalance Zones (>= 3 consecutive same-side diagonal imbalances inside a bar)
    with live mitigation tracking -> projected forward as horizontal S&R zones.
  - Zero-Print / Exhaustion Detection at bar high/low (`Ask == 0` at high or `Bid == 0` at low)
    and Unfinished Business flags (both Bid & Ask > 0 at extreme).
  - Whale Absorption Bars (high volume + strong opposing delta vs close direction).
  - Session POC, VAH/VAL (70% Value Area), Volume Profile, VWAP, CVD, and Order-Flow Trade Plan
    (nearest unmitigated support/resistance + invalidation SL placed beyond imbalance/POC nodes).
  - Persists latest summary snapshot to DuckDB `footprint_summary_latest` for scalper confluence.
"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

import rate_limiter

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"

VALID_TFS = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "60m": 60}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.niftytrader.in/",
    "Origin": "https://www.niftytrader.in",
}


_EXPIRY_CACHE: dict[str, Any] = {"ts": 0.0, "exps": []}


def resolve_active_expiries() -> list[dt.date]:
    """Read upcoming active monthly expiry dates dynamically from DuckDB (cached + conflict-safe)."""
    import time
    now_ts = time.time()
    if _EXPIRY_CACHE["exps"] and (now_ts - _EXPIRY_CACHE["ts"]) < 900:
        return list(_EXPIRY_CACHE["exps"])

    today = dt.date.today()
    exps: list[dt.date] = []
    if DB_PATH.exists():
        con = None
        for ro in (True, False):
            try:
                con = duckdb.connect(str(DB_PATH), read_only=ro)
                break
            except Exception:
                continue
        if con is not None:
            try:
                tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
                if "futures_term_struct" in tbls:
                    rows = con.execute("SELECT expiry_date FROM futures_term_struct").fetchall()
                    for (ed,) in rows:
                        try:
                            d = dt.datetime.strptime(str(ed), "%d-%b-%Y").date()
                            if d >= today:
                                exps.append(d)
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                try:
                    con.close()
                except Exception:
                    pass
    exps = sorted(set(exps))
    if len(exps) < 3:
        import calendar
        y, m = today.year, today.month
        offset = 0
        while len(exps) < 3 and offset < 8:
            mm = ((m - 1 + offset) % 12) + 1
            yy = y + ((m - 1 + offset) // 12)
            offset += 1
            # Last Tuesday of the month (matches NSE monthly expiry calendar fallback)
            last_day = calendar.monthrange(yy, mm)[1]
            d = dt.date(yy, mm, last_day)
            while d.weekday() != 1:  # 1 = Tuesday
                d -= dt.timedelta(days=1)
            if d >= today and all((x.year, x.month) != (yy, mm) for x in exps):
                exps.append(d)
    final_exps = sorted(exps)[:3]
    _EXPIRY_CACHE["ts"] = now_ts
    _EXPIRY_CACHE["exps"] = final_exps
    return list(final_exps)


def build_futures_symbol(underlying: str = "NIFTY", month_offset: int = 0) -> str:
    """Build dynamic contract symbol, e.g. NIFTY26DECFUT -> auto-rolls to NIFTY27JANFUT!"""
    base = (underlying or "NIFTY").upper().strip().replace(" ", "")
    if base == "NIFTY50":
        base = "NIFTY"
    exps = resolve_active_expiries()
    idx = max(0, min(len(exps) - 1, month_offset))
    d = exps[idx]
    return f"{base}{d.strftime('%y')}{d.strftime('%b').upper()}FUT"


def _compute_value_area(vol_by_px: dict[float, float], poc_px: float, va_pct: float = 0.70) -> tuple[float, float]:
    total = sum(vol_by_px.values())
    if total <= 0:
        return poc_px, poc_px
    target = total * va_pct
    prices = sorted(vol_by_px.keys())
    if poc_px not in vol_by_px:
        return prices[0], prices[-1]
    idx = prices.index(poc_px)
    lo = hi = idx
    acc = vol_by_px[poc_px]
    while acc < target and (lo > 0 or hi < len(prices) - 1):
        v_lo = vol_by_px[prices[lo - 1]] if lo > 0 else -1.0
        v_hi = vol_by_px[prices[hi + 1]] if hi < len(prices) - 1 else -1.0
        if v_hi >= v_lo and hi < len(prices) - 1:
            hi += 1
            acc += v_hi
        elif lo > 0:
            lo -= 1
            acc += v_lo
        else:
            break
    return prices[lo], prices[hi]


def _bucket_price(px: float, step: float) -> float:
    if step <= 0:
        return round(px, 2)
    return round(round(px / step) * step, 2)


def _aggregate_groups(raw_bars: list[dict[str, Any]], tf: str, mode: str, rev_pts: float) -> list[list[dict[str, Any]]]:
    """Group real 1-min bars by timeframe (`1m..60m`) or bar-based reversal (`rev_pts`)."""
    if not raw_bars:
        return []
    if mode == "reversal":
        threshold = max(1.0, float(rev_pts))
        groups: list[list[dict[str, Any]]] = []
        cur: list[dict[str, Any]] = [raw_bars[0]]
        trend = 0  # +1 up, -1 down
        extreme = float(raw_bars[0].get("h") or raw_bars[0].get("c") or 0)
        low_ext = float(raw_bars[0].get("l") or raw_bars[0].get("c") or 0)
        for b in raw_bars[1:]:
            h = float(b.get("h") or b.get("c") or 0)
            l = float(b.get("l") or b.get("c") or 0)
            if trend == 0:
                if h >= low_ext + threshold:
                    trend = 1
                    extreme = h
                    cur.append(b)
                elif l <= extreme - threshold:
                    trend = -1
                    low_ext = l
                    cur.append(b)
                else:
                    extreme = max(extreme, h)
                    low_ext = min(low_ext, l)
                    cur.append(b)
            elif trend == 1:
                if l <= extreme - threshold:
                    groups.append(cur)
                    cur = [b]
                    trend = -1
                    low_ext = l
                    extreme = h
                else:
                    extreme = max(extreme, h)
                    cur.append(b)
            else:
                if h >= low_ext + threshold:
                    groups.append(cur)
                    cur = [b]
                    trend = 1
                    extreme = h
                    low_ext = l
                else:
                    low_ext = min(low_ext, l)
                    cur.append(b)
        if cur:
            groups.append(cur)
        return groups

    mins = VALID_TFS.get(tf, 5)
    if mins <= 1:
        return [[b] for b in raw_bars]

    buckets: dict[int, list[dict[str, Any]]] = {}
    order: list[int] = []
    for b in raw_bars:
        ts_s = str(b.get("ts") or "")
        try:
            hh = int(ts_s[11:13])
            mm = int(ts_s[14:16])
            key = (hh * 60 + mm) // mins
        except Exception:
            key = len(order)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(b)
    return [buckets[k] for k in order]


def _analyze_levels(
    lvls_dict: dict[float, dict[str, float]],
    ratio: float,
    min_vol: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], float]:
    """Compute diagonal imbalances, stacked (>=3 consecutive) zones, exhaustions, and bar POC."""
    if not lvls_dict:
        return [], [], [], 0.0
    pxs = sorted(lvls_dict.keys())  # ascending for diagonal comparison
    rows: list[dict[str, Any]] = []
    poc_px = pxs[0]
    poc_tot = -1.0

    for i, px in enumerate(pxs):
        b = float(lvls_dict[px]["b"])
        a = float(lvls_dict[px]["a"])
        tot = b + a
        if tot > poc_tot:
            poc_tot = tot
            poc_px = px
        diag_b = float(lvls_dict[pxs[i - 1]]["b"]) if i > 0 else 0.0
        diag_a = float(lvls_dict[pxs[i + 1]]["a"]) if i + 1 < len(pxs) else 0.0
        imb: str | None = None
        if a >= min_vol and (diag_b == 0.0 or a >= diag_b * ratio):
            imb = "BUY"
        elif b >= min_vol and (diag_a == 0.0 or b >= diag_a * ratio):
            imb = "SELL"
        rows.append({
            "price": px,
            "b": int(b),
            "a": int(a),
            "total": int(tot),
            "delta": int(a - b),
            "buy_pct": round((a / tot) * 100.0, 1) if tot > 0 else 50.0,
            "imb": imb,
        })

    # Detect Stacked / Bloc Imbalances (>= 3 consecutive same-side diagonal imbalances)
    stacked: list[dict[str, Any]] = []
    for side in ("BUY", "SELL"):
        run: list[dict[str, Any]] = []
        for r in rows:
            if r["imb"] == side:
                run.append(r)
            else:
                if len(run) >= 3:
                    stacked.append({
                        "side": side,
                        "low_px": run[0]["price"],
                        "high_px": run[-1]["price"],
                        "count": len(run),
                        "total_vol": sum(x["total"] for x in run),
                    })
                run = []
        if len(run) >= 3:
            stacked.append({
                "side": side,
                "low_px": run[0]["price"],
                "high_px": run[-1]["price"],
                "count": len(run),
                "total_vol": sum(x["total"] for x in run),
            })

    # Zero-print / exhaustion & unfinished auction at bar extremes
    exhaustions: list[dict[str, Any]] = []
    low_r, high_r = rows[0], rows[-1]
    if high_r["a"] == 0 and high_r["b"] > 0:
        exhaustions.append({"extreme": "HIGH", "price": high_r["price"], "type": "ZERO_PRINT_BUY_EXHAUST", "b": high_r["b"], "a": 0})
    elif high_r["a"] > 0 and high_r["b"] > 0 and len(rows) >= 4:
        exhaustions.append({"extreme": "HIGH", "price": high_r["price"], "type": "UNFINISHED_HIGH", "b": high_r["b"], "a": high_r["a"]})
    if low_r["b"] == 0 and low_r["a"] > 0:
        exhaustions.append({"extreme": "LOW", "price": low_r["price"], "type": "ZERO_PRINT_SELL_EXHAUST", "b": 0, "a": low_r["a"]})
    elif low_r["a"] > 0 and low_r["b"] > 0 and len(rows) >= 4:
        exhaustions.append({"extreme": "LOW", "price": low_r["price"], "type": "UNFINISHED_LOW", "b": low_r["b"], "a": low_r["a"]})

    # Return descending price order for UI ladder rendering
    rows.reverse()
    return rows, stacked, exhaustions, poc_px


def _choose_grid_step(raw_bars: list[dict[str, Any]], tick_size: float, requested_step: float | None = None) -> float:
    if requested_step and requested_step > 0:
        return round(float(requested_step), 2)
    lows = [float(b.get("l") or 0) for b in raw_bars if b.get("l")]
    highs = [float(b.get("h") or 0) for b in raw_bars if b.get("h")]
    if not lows or not highs:
        return max(0.05, tick_size or 0.1)
    rng = max(highs) - min(lows)
    # Target ~40–60 clean price rows across the session for crisp matrix rendering
    raw_step = rng / 48.0
    if raw_step <= 0.25:
        return 0.25
    if raw_step <= 0.5:
        return 0.5
    if raw_step <= 1.0:
        return 1.0
    if raw_step <= 2.5:
        return 2.5
    if raw_step <= 5.0:
        return 5.0
    if raw_step <= 10.0:
        return 10.0
    return float(math.ceil(raw_step / 5.0) * 5.0)


def fetch_footprint(
    underlying: str = "NIFTY",
    month_offset: int = 0,
    exact_symbol: str | None = None,
    tf: str = "5m",
    mode: str = "time",
    rev_pts: float = 15.0,
    imb_ratio: float = 3.0,
    price_step: float | None = None,
    save_db: bool = True,
) -> dict[str, Any]:
    sym = (exact_symbol or build_futures_symbol(underlying, month_offset)).upper().strip()
    tf_norm = tf if tf in VALID_TFS else "5m"
    mode_norm = "reversal" if str(mode).lower() == "reversal" else "time"
    ratio = max(1.5, min(10.0, float(imb_ratio or 3.0)))

    url = f"https://signalr-v2.niftytrader.in/api/v1/footprint/{sym}"
    r = rate_limiter.LIMITER.get("niftytrader", url, headers=HEADERS, timeout=15, endpoint_key="niftytrader_footprint")
    if r.status_code != 200:
        return {"symbol": sym, "available": False, "error": f"HTTP {r.status_code}"}
    j = r.json()
    raw_bars = j.get("bars") or []
    if not raw_bars:
        return {"symbol": sym, "available": False, "error": "No footprint bars returned"}

    tick_size = float(j.get("tickSize") or 0.1)
    # Use clean matrix step for aggregated multi-candle footprint; exact ticks for 1m bar ladder if requested
    grid_step = _choose_grid_step(raw_bars, tick_size, price_step)

    # Session volume profile on raw tick data (accurate POC/VAH/VAL!)
    raw_vol_by_px: dict[float, dict[str, float]] = {}
    tot_buy = tot_sell = 0.0
    for b in raw_bars:
        tot_buy += float(b.get("buy") or 0)
        tot_sell += float(b.get("sell") or 0)
        for px_s, d_lv in (b.get("levels") or {}).items():
            px = round(float(px_s), 2)
            slot = raw_vol_by_px.setdefault(px, {"b": 0.0, "a": 0.0})
            slot["b"] += float(d_lv.get("b") or 0)
            slot["a"] += float(d_lv.get("a") or 0)

    tot_vol_px = {px: (v["b"] + v["a"]) for px, v in raw_vol_by_px.items()}
    poc_px = max(tot_vol_px, key=tot_vol_px.get) if tot_vol_px else 0.0
    val_px, vah_px = _compute_value_area(tot_vol_px, poc_px, 0.70)

    # Bucket volume profile into ~28 crisp bins for chart display
    all_px = sorted(raw_vol_by_px.keys())
    profile: list[dict[str, Any]] = []
    if all_px:
        mn, mx = all_px[0], all_px[-1]
        p_step = max(0.05, (mx - mn) / 28.0)
        pbins: dict[int, dict[str, float]] = {}
        for px, v in raw_vol_by_px.items():
            bi = int((px - mn) / p_step)
            s = pbins.setdefault(bi, {"b": 0.0, "a": 0.0})
            s["b"] += v["b"]
            s["a"] += v["a"]
        for bi in sorted(pbins.keys()):
            profile.append({
                "price": round(mn + (bi + 0.5) * p_step, 2),
                "bid": int(pbins[bi]["b"]),
                "ask": int(pbins[bi]["a"]),
                "total": int(pbins[bi]["b"] + pbins[bi]["a"]),
            })

    # Raw 1-min whale absorptions (highest precision for institutional absorption prints)
    raw_vols = [float(b.get("vol") or 0) for b in raw_bars]
    raw_avg_vol = sum(raw_vols) / max(1, len(raw_vols))
    absorptions: list[dict[str, Any]] = []
    for b in raw_bars:
        buy = float(b.get("buy") or 0)
        sell = float(b.get("sell") or 0)
        delta = float(b.get("delta") or (buy - sell))
        vol = float(b.get("vol") or (buy + sell))
        o, h, l, c = float(b.get("o") or 0), float(b.get("h") or 0), float(b.get("l") or 0), float(b.get("c") or 0)
        rng = max(0.05, h - l)
        body = abs(c - o)
        if vol >= max(1.0, raw_avg_vol * 2.2) and abs(delta) >= vol * 0.18:
            if (delta < 0 and c >= o) or (delta > 0 and c <= o) or (body / rng < 0.25):
                absorptions.append({
                    "ts": str(b.get("ts") or "")[11:16],
                    "price": c,
                    "poc": b.get("poc"),
                    "vol": int(vol),
                    "delta": int(delta),
                    "type": "BUY_ABSORPTION" if (delta < 0 and c >= o) else ("SELL_ABSORPTION" if (delta > 0 and c <= o) else "HIGH_VOL_DOJI"),
                })

    # Aggregate into requested timeframe or reversal bars for multi-candle footprint matrix
    groups = _aggregate_groups(raw_bars, tf_norm, mode_norm, rev_pts)
    group_vols = [sum(float(x.get("vol") or 0) for x in g) for g in groups]
    avg_g_vol = sum(group_vols) / max(1, len(group_vols))
    # Dynamic minimum cell volume filter so thin noise doesn't trigger fake imbalances
    min_cell_vol = max(65.0, avg_g_vol * 0.015)

    # Also build exact 1m CVD series for crisp session CVD line
    cvd_series = [
        {"time": str(b.get("ts") or "")[11:16], "cvd": int(b.get("cvd") or 0), "c": float(b.get("c") or 0), "vwap": float(b.get("vwap") or 0)}
        for b in raw_bars
    ]

    agg_bars: list[dict[str, Any]] = []
    stacked_zones: list[dict[str, Any]] = []
    exhaustion_events: list[dict[str, Any]] = []
    for idx, g in enumerate(groups):
        o = float(g[0].get("o") or 0)
        c = float(g[-1].get("c") or 0)
        h = max(float(x.get("h") or 0) for x in g)
        l = min(float(x.get("l") or 0) for x in g)
        buy = sum(float(x.get("buy") or 0) for x in g)
        sell = sum(float(x.get("sell") or 0) for x in g)
        delta = buy - sell
        vol = buy + sell
        t_lbl = str(g[0].get("ts") or "")[11:16]
        t_end = str(g[-1].get("ts") or "")[11:16]
        vwap = float(g[-1].get("vwap") or 0)
        cvd = int(g[-1].get("cvd") or 0)

        # Bucket levels on clean unified grid step (works seamlessly for side-by-side matrix!)
        grid_lvls: dict[float, dict[str, float]] = {}
        for x in g:
            for px_s, d_lv in (x.get("levels") or {}).items():
                bpx = _bucket_price(float(px_s), grid_step)
                slot = grid_lvls.setdefault(bpx, {"b": 0.0, "a": 0.0})
                slot["b"] += float(d_lv.get("b") or 0)
                slot["a"] += float(d_lv.get("a") or 0)

        rows, stacked, exhaustions, bar_poc = _analyze_levels(grid_lvls, ratio=ratio, min_vol=min_cell_vol)
        for st in stacked:
            stacked_zones.append({
                "bar_idx": idx,
                "time": t_lbl,
                "side": st["side"],
                "low_px": st["low_px"],
                "high_px": st["high_px"],
                "count": st["count"],
                "total_vol": st["total_vol"],
                "mitigated": False,
                "mitigated_at": None,
            })
        for ex in exhaustions:
            if ex["type"].startswith("ZERO_PRINT"):
                exhaustion_events.append({"bar_idx": idx, "time": t_lbl, **ex})

        agg_bars.append({
            "idx": idx,
            "time": t_lbl,
            "end_time": t_end,
            "o": o, "h": h, "l": l, "c": c,
            "buy": int(buy), "sell": int(sell), "delta": int(delta),
            "vol": int(vol), "poc": bar_poc, "vwap": vwap, "cvd": cvd,
            "imb_buy_cnt": sum(1 for r in rows if r["imb"] == "BUY"),
            "imb_sell_cnt": sum(1 for r in rows if r["imb"] == "SELL"),
            "stacked_cnt": len(stacked),
            "exhaustions": exhaustions,
            "levels": rows,
        })

    # Mitigation tracking for Stacked Imbalance S&R Zones (PDF p.12 + p.26!)
    for z in stacked_zones:
        for b in agg_bars[z["bar_idx"] + 1 :]:
            if z["side"] == "BUY" and b["c"] < z["low_px"]:
                z["mitigated"] = True
                z["mitigated_at"] = b["time"]
                break
            if z["side"] == "SELL" and b["c"] > z["high_px"]:
                z["mitigated"] = True
                z["mitigated_at"] = b["time"]
                break

    last_close = agg_bars[-1]["c"]
    last_vwap = agg_bars[-1]["vwap"]
    final_cvd = int(raw_bars[-1].get("cvd") if raw_bars[-1].get("cvd") is not None else (tot_buy - tot_sell))
    buy_pct = round(tot_buy / max(1.0, tot_buy + tot_sell) * 100.0, 2)

    active_buy_z = [z for z in stacked_zones if not z["mitigated"] and z["side"] == "BUY"]
    active_sell_z = [z for z in stacked_zones if not z["mitigated"] and z["side"] == "SELL"]
    # Nearest support below close & resistance above close
    sup_candidates = [z for z in active_buy_z if z["low_px"] <= last_close]
    res_candidates = [z for z in active_sell_z if z["high_px"] >= last_close]
    nearest_sup = max(sup_candidates, key=lambda z: z["high_px"]) if sup_candidates else None
    nearest_res = min(res_candidates, key=lambda z: z["low_px"]) if res_candidates else None

    # Footprint Step-2 Stop-Loss guidance (PDF p.26: few ticks beyond imbalance/volume node)
    sl_pad = max(grid_step, tick_size * 10)
    sl_long = round((nearest_sup["low_px"] if nearest_sup else min(val_px, last_close - sl_pad * 2)) - sl_pad, 2)
    sl_short = round((nearest_res["high_px"] if nearest_res else max(vah_px, last_close + sl_pad * 2)) + sl_pad, 2)

    # Composite Order-Flow Bias (transparent rule-based, zero overfitting)
    of_score = 0
    of_reasons: list[str] = []
    if final_cvd > 0 and buy_pct >= 51.5:
        of_score += 1
        of_reasons.append(f"Positive CVD ({final_cvd:+,}) & Buy {buy_pct}%")
    elif final_cvd < 0 and buy_pct <= 48.5:
        of_score -= 1
        of_reasons.append(f"Negative CVD ({final_cvd:+,}) & Sell {100-buy_pct:.2f}%")
    if last_close > last_vwap and last_close >= poc_px:
        of_score += 1
        of_reasons.append(f"Above VWAP ({last_vwap:,.1f}) & POC ({poc_px:,.1f})")
    elif last_close < last_vwap and last_close <= poc_px:
        of_score -= 1
        of_reasons.append(f"Below VWAP ({last_vwap:,.1f}) & POC ({poc_px:,.1f})")
    if len(active_buy_z) > len(active_sell_z):
        of_score += 1
        of_reasons.append(f"More active Buy Zones ({len(active_buy_z)} vs {len(active_sell_z)})")
    elif len(active_sell_z) > len(active_buy_z):
        of_score -= 1
        of_reasons.append(f"More active Sell Zones ({len(active_sell_z)} vs {len(active_buy_z)})")

    orderflow_bias = "BULLISH" if of_score >= 2 else ("BEARISH" if of_score <= -2 else "NEUTRAL")

    # Last 30m absorption tilt (helps spot late-session whale positioning!)
    top_abs = sorted(absorptions, key=lambda x: x["vol"], reverse=True)[:15]
    sell_abs_cnt = sum(1 for a in absorptions if a["type"] == "SELL_ABSORPTION")
    buy_abs_cnt = sum(1 for a in absorptions if a["type"] == "BUY_ABSORPTION")

    summary = {
        "symbol": sym,
        "available": True,
        "session_date": str(raw_bars[0].get("ts") or "")[:10],
        "bars_count": len(raw_bars),
        "agg_bars_count": len(agg_bars),
        "timeframe": tf_norm,
        "mode": mode_norm,
        "rev_pts": float(rev_pts) if mode_norm == "reversal" else None,
        "grid_step": grid_step,
        "tick_size": tick_size,
        "imb_ratio": ratio,
        "open": float(raw_bars[0].get("o") or 0),
        "high": max(float(x.get("h") or 0) for x in raw_bars),
        "low": min(float(x.get("l") or 0) for x in raw_bars),
        "close": last_close,
        "vwap": last_vwap,
        "session_poc": poc_px,
        "session_vah": vah_px,
        "session_val": val_px,
        "total_buy_vol": int(tot_buy),
        "total_sell_vol": int(tot_sell),
        "final_cvd": final_cvd,
        "buy_pct": buy_pct,
        "absorption_count": len(absorptions),
        "buy_abs_count": buy_abs_cnt,
        "sell_abs_count": sell_abs_cnt,
        "stacked_buy_zones": len(active_buy_z),
        "stacked_sell_zones": len(active_sell_z),
        "exhaustion_count": len(exhaustion_events),
        "orderflow_bias": orderflow_bias,
        "orderflow_score": of_score,
        "orderflow_reasons": "; ".join(of_reasons),
        "nearest_support": nearest_sup["high_px"] if nearest_sup else val_px,
        "nearest_resistance": nearest_res["low_px"] if nearest_res else vah_px,
        "sl_long": sl_long,
        "sl_short": sl_short,
        "updated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
    }

    if save_db and underlying.upper() in ("NIFTY", "NIFTY50") and month_offset == 0 and mode_norm == "time" and tf_norm == "5m":
        try:
            con = duckdb.connect(str(DB_PATH))
            sdf = pd.DataFrame([summary])
            con.register("t_fps", sdf)
            con.execute("CREATE OR REPLACE TABLE footprint_summary_latest AS SELECT * FROM t_fps")
            con.unregister("t_fps")
            con.close()
        except Exception:
            pass

    return {
        "summary": summary,
        "available_contracts": [build_futures_symbol(underlying, i) for i in range(3)],
        "profile": profile,
        "absorptions": top_abs,
        "stacked_zones": sorted(stacked_zones, key=lambda z: (z["mitigated"], -z["bar_idx"]))[:20],
        "exhaustions": exhaustion_events[-20:],
        "cvd_series": cvd_series,
        "trade_plan": {
            "bias": orderflow_bias,
            "score": of_score,
            "reasons": of_reasons,
            "nearest_support_zone": nearest_sup,
            "nearest_resistance_zone": nearest_res,
            "sl_long_ref": sl_long,
            "sl_short_ref": sl_short,
            "convention_note": "True exchange flow: Left (Bid) = Market Sells hitting bid (Red when imbalanced) · Right (Ask) = Market Buys lifting ask (Green when imbalanced).",
        },
        "bars": agg_bars,
    }


if __name__ == "__main__":
    res = fetch_footprint("NIFTY", 0, tf="5m", mode="time", imb_ratio=3.0)
    print("SUMMARY:", res["summary"])
    print("ACTIVE STACKED ZONES:", [z for z in res["stacked_zones"] if not z["mitigated"]][:6])
    print("ZERO-PRINT EXHAUSTIONS:", res["exhaustions"][:6])
    print("TRADE PLAN:", res["trade_plan"])
