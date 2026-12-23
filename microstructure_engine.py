"""Institutional Nifty 50 Microstructure Math Engine (Layers 3, 4, and 5).

Layer 3: Exact Intraday Point Contribution & Sector Contribution Velocity
  Points_{i,t} = I_0 * W_{i,0} * ((P_{i,t} - P_{i,0}) / P_{i,0})

Layer 4: Spot <-> Futures Basis, Term Structure, Roll Yield & OI Buildup Regimes
  F_fair = S * (1 + (r - q) * T)   and continuous   F_fair_cont = S * exp((r - q) * T)
  Roll Yield_ann = ((F_1 - F_2) / F_1) * (365 / (DTE_2 - DTE_1)) * 100

Layer 5: European Option Chain Microstructure, 1st/2nd-Order Greeks & Dealer GEX
  - Put-Call Parity & Synthetic Forward: F_syn = K + (C - P) * exp(r * T)
  - Black-Scholes-Merton / Black-76 exact analytical Greeks:
      Delta, Gamma, Vega (per 1% IV), Theta (per day), Vanna (per 1% IV), Charm (per day)
  - Brent root-finding IV solver anchored to market synthetic forward (arbitrage-free Call/Put smile)
  - 25-Delta Risk Reversal (IV_25C - IV_25P) & Butterfly Skew
  - Dealer GEX: (OI_Call * Gamma_Call - OI_Put * Gamma_Put) * Lot_Size * Spot^2 * 0.01
  - Zero Gamma (Gamma Flip) interpolation via spot sweep, Call Wall, Put Wall, Max Pain, PCR
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

import numpy as np
import pandas as pd
from scipy.optimize import brentq
from scipy.stats import norm

# ---------------------------------------------------------------------------
# Layer 3: Exact Intraday Point Contribution & Sector Velocity
# ---------------------------------------------------------------------------


def compute_intraday_point_contributions(
    constituents: list[dict[str, Any]],
    index_prev_close: float,
    index_actual_change: float | None = None,
) -> dict[str, Any]:
    """Compute exact point contribution of all 50 stocks from reference open anchors."""
    rows: list[dict[str, Any]] = []
    for c in constituents:
        p_t = float(c["last_price"])
        p_chg = float(c["p_change"])
        # Back-solve exact P_{i,0} from live LTP and exchange-reported change (exact to tick rounding)
        chg_abs = float(c.get("change", 0.0))
        p_0 = p_t - chg_abs if (p_t - chg_abs) > 0 else (p_t / (1.0 + p_chg / 100.0))
        w_0 = float(c["weight_pct"]) / 100.0
        rel_ret = (p_t - p_0) / p_0 if p_0 > 0 else 0.0
        points = index_prev_close * w_0 * rel_ret

        rows.append(
            {
                "rank": c["rank"],
                "symbol": c["symbol"],
                "company_name": c["company_name"],
                "industry": c["industry"],
                "weight_pct": round(c["weight_pct"], 4),
                "prev_close_p0": round(p_0, 2),
                "ltp_pt": round(p_t, 2),
                "price_chg_rs": round(p_t - p_0, 2),
                "pct_change": round(rel_ret * 100.0, 3),
                "point_contribution": round(points, 3),
                "volume": c.get("volume", 0),
                "traded_value_cr": round(c.get("traded_value_rs", 0.0) / 1e7, 2),
            }
        )

    total_pts = sum(r["point_contribution"] for r in rows)
    top6_syms = {"HDFCBANK", "ICICIBANK", "RELIANCE", "BHARTIARTL", "LT", "SBIN"}
    top6_pts = sum(r["point_contribution"] for r in rows if r["symbol"] in top6_syms)
    top10_pts = sum(r["point_contribution"] for r in rows if r["rank"] <= 10)
    rest40_pts = total_pts - top10_pts

    # Sector aggregation & contribution velocity (points contributed per 1% index weight)
    sec_map: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        sec_map.setdefault(r["industry"], []).append(r)

    sectors: list[dict[str, Any]] = []
    for ind, grp in sec_map.items():
        sec_wt = sum(x["weight_pct"] for x in grp)
        sec_pts = sum(x["point_contribution"] for x in grp)
        sec_wtd_ret = (
            sum(x["weight_pct"] * x["pct_change"] for x in grp) / sec_wt if sec_wt > 0 else 0.0
        )
        # Contribution velocity = points delivered per 1% sector weight
        velocity = sec_pts / sec_wt if sec_wt > 0 else 0.0
        sectors.append(
            {
                "industry": ind,
                "stock_count": len(grp),
                "weight_pct": round(sec_wt, 2),
                "weighted_return_pct": round(sec_wtd_ret, 3),
                "point_contribution": round(sec_pts, 2),
                "pts_per_1pct_weight": round(velocity, 3),
                "symbols": [x["symbol"] for x in grp],
            }
        )
    sectors.sort(key=lambda s: s["point_contribution"], reverse=True)

    sorted_pos = sorted(rows, key=lambda x: x["point_contribution"], reverse=True)
    sorted_neg = sorted(rows, key=lambda x: x["point_contribution"])

    # Weighted advance/decline by index weight
    adv_wt = sum(r["weight_pct"] for r in rows if r["pct_change"] > 0)
    dec_wt = sum(r["weight_pct"] for r in rows if r["pct_change"] < 0)
    unc_wt = sum(r["weight_pct"] for r in rows if r["pct_change"] == 0)

    return {
        "index_prev_close_I0": round(index_prev_close, 2),
        "total_implied_points": round(total_pts, 2),
        "actual_index_change_pts": index_actual_change,
        "residual_pts": round(total_pts - index_actual_change, 2) if index_actual_change is not None else None,
        "top6_contribution_pts": round(top6_pts, 2),
        "top10_contribution_pts": round(top10_pts, 2),
        "rest40_contribution_pts": round(rest40_pts, 2),
        "breadth_by_count": {
            "advancers": sum(1 for r in rows if r["pct_change"] > 0),
            "decliners": sum(1 for r in rows if r["pct_change"] < 0),
            "unchanged": sum(1 for r in rows if r["pct_change"] == 0),
        },
        "breadth_by_weight_pct": {
            "advancing_weight_pct": round(adv_wt, 2),
            "declining_weight_pct": round(dec_wt, 2),
            "unchanged_weight_pct": round(unc_wt, 2),
        },
        "top_gainers_by_pts": sorted_pos[:5],
        "top_draggers_by_pts": sorted_neg[:5],
        "sectors": sectors,
        "constituents": rows,
    }


# ---------------------------------------------------------------------------
# Layer 4: Spot <-> Futures Term Structure & OI Buildup Classification
# ---------------------------------------------------------------------------


def analyze_futures_term_structure(
    spot_price: float,
    r_rate: float,
    div_yield: float,
    contracts_df: pd.DataFrame,
) -> pd.DataFrame:
    """Vectorized term-structure analysis for active monthly Nifty Futures contracts.

    contracts_df requires columns:
      ['expiry_label', 'dte', 'fut_price', 'prev_fut_price', 'oi', 'prev_oi']
    """
    df = contracts_df.copy().sort_values("dte").reset_index(drop=True)
    df["T"] = df["dte"] / 365.0

    # Linear fair value (matches user formula) + institutional continuous compounding
    df["fair_value"] = spot_price * (1.0 + (r_rate - div_yield) * df["T"])
    df["fair_value_cont"] = spot_price * np.exp((r_rate - div_yield) * df["T"])

    df["market_basis"] = df["fut_price"] - spot_price
    df["market_basis_bps"] = (df["market_basis"] / spot_price) * 10000.0
    df["implied_carry_ann_pct"] = np.where(
        df["T"] > 0,
        ((df["fut_price"] / spot_price) - 1.0) / df["T"] * 100.0,
        0.0,
    )
    df["mispricing"] = df["fut_price"] - df["fair_value"]
    df["mispricing_cont"] = df["fut_price"] - df["fair_value_cont"]
    df["mispricing_bps"] = (df["mispricing"] / spot_price) * 10000.0
    df["valuation_flag"] = np.where(
        df["mispricing"] > 0.5,
        "Rich (Above Fair Value)",
        np.where(df["mispricing"] < -0.5, "Cheap (Discount to Fair Value)", "Fairly Priced"),
    )

    # Annualized Roll Yield to next active contract
    df["next_fut"] = df["fut_price"].shift(-1)
    df["next_dte"] = df["dte"].shift(-1)
    dte_diff = df["next_dte"] - df["dte"]
    df["calendar_spread_pts"] = df["next_fut"] - df["fut_price"]
    df["ann_roll_yield_pct"] = np.where(
        dte_diff.notna() & (dte_diff > 0),
        ((df["fut_price"] - df["next_fut"]) / df["fut_price"]) * (365.0 / dte_diff) * 100.0,
        np.nan,
    )

    # 4-Quadrant OI Buildup Classification
    df["price_chg"] = df["fut_price"] - df["prev_fut_price"]
    df["oi_chg"] = np.where(
        df["prev_oi"].notna(),
        df["oi"] - df["prev_oi"],
        np.nan,
    )

    conditions = [
        (df["oi_chg"].notna()) & (df["price_chg"] > 0) & (df["oi_chg"] > 0),
        (df["oi_chg"].notna()) & (df["price_chg"] < 0) & (df["oi_chg"] > 0),
        (df["oi_chg"].notna()) & (df["price_chg"] > 0) & (df["oi_chg"] < 0),
        (df["oi_chg"].notna()) & (df["price_chg"] < 0) & (df["oi_chg"] < 0),
        df["oi_chg"].isna(),
    ]
    choices = [
        "Long Buildup",
        "Short Buildup",
        "Short Covering",
        "Long Unwinding",
        "OI Δ Unavailable (Snapshot)",
    ]
    df["oi_regime"] = np.select(conditions, choices, default="Neutral")

    # Round cleanly for output
    for col in [
        "fair_value",
        "fair_value_cont",
        "market_basis",
        "market_basis_bps",
        "implied_carry_ann_pct",
        "mispricing",
        "mispricing_cont",
        "mispricing_bps",
        "calendar_spread_pts",
        "ann_roll_yield_pct",
        "price_chg",
    ]:
        df[col] = df[col].round(2)
    df["T"] = df["T"].round(6)
    return df


# ---------------------------------------------------------------------------
# Layer 5: Option Chain Microstructure, 1st & 2nd-Order Greeks, Dealer GEX
# ---------------------------------------------------------------------------


def bsm_price_and_greeks(
    spot: float,
    strike: float,
    t_years: float,
    r: float,
    q: float,
    sigma: float,
    option_type: str,
) -> dict[str, float]:
    """Exact European Black-Scholes-Merton price & 1st/2nd-order Greeks.

    Conventions:
      - vega: per +1.00% (0.01) shift in implied volatility
      - theta: per 1 calendar day (annual theta / 365)
      - vanna: dDelta / dSigma per +1.00% (0.01) shift in IV
      - charm: dDelta / dTime per 1 calendar day (decay toward expiry: Delta(t+dt) - Delta(t))
    """
    is_call = option_type.upper().startswith("C")
    if t_years <= 1e-8 or sigma <= 1e-6 or spot <= 0 or strike <= 0:
        intrinsic = max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
        delta = (1.0 if spot > strike else 0.0) if is_call else (-1.0 if spot < strike else 0.0)
        return {
            "price": intrinsic,
            "delta": delta,
            "gamma": 0.0,
            "vega": 0.0,
            "theta": 0.0,
            "vanna": 0.0,
            "charm": 0.0,
        }

    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r - q + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t

    disc_q = math.exp(-q * t_years)
    disc_r = math.exp(-r * t_years)
    pdf_d1 = float(norm.pdf(d1))

    if is_call:
        price = spot * disc_q * float(norm.cdf(d1)) - strike * disc_r * float(norm.cdf(d2))
        delta = disc_q * float(norm.cdf(d1))
        theta_ann = (
            -(spot * disc_q * pdf_d1 * sigma) / (2.0 * sqrt_t)
            - r * strike * disc_r * float(norm.cdf(d2))
            + q * spot * disc_q * float(norm.cdf(d1))
        )
        # Charm = dDelta / dt (calendar time passing: tau decreases) = -dDelta / dtau
        charm_ann = (
            q * disc_q * float(norm.cdf(d1))
            - disc_q * pdf_d1 * ((2.0 * (r - q) * t_years - d2 * sigma * sqrt_t) / (2.0 * t_years * sigma * sqrt_t))
        )
    else:
        price = strike * disc_r * float(norm.cdf(-d2)) - spot * disc_q * float(norm.cdf(-d1))
        delta = -disc_q * float(norm.cdf(-d1))
        theta_ann = (
            -(spot * disc_q * pdf_d1 * sigma) / (2.0 * sqrt_t)
            + r * strike * disc_r * float(norm.cdf(-d2))
            - q * spot * disc_q * float(norm.cdf(-d1))
        )
        charm_ann = (
            -q * disc_q * float(norm.cdf(-d1))
            - disc_q * pdf_d1 * ((2.0 * (r - q) * t_years - d2 * sigma * sqrt_t) / (2.0 * t_years * sigma * sqrt_t))
        )

    gamma = (disc_q * pdf_d1) / (spot * sigma * sqrt_t)
    vega_raw = spot * disc_q * pdf_d1 * sqrt_t
    vanna_raw = -disc_q * pdf_d1 * (d2 / sigma)  # identical for Calls & Puts

    return {
        "price": price,
        "delta": delta,
        "gamma": gamma,
        "vega": vega_raw * 0.01,        # per 1% IV move
        "theta": theta_ann / 365.0,     # per 1 calendar day
        "vanna": vanna_raw * 0.01,      # delta shift per +1% IV move
        "charm": charm_ann / 365.0,     # delta shift as 1 calendar day passes (t -> t - 1/365)
    }


def solve_implied_vol(
    market_price: float,
    spot: float,
    strike: float,
    t_years: float,
    r: float,
    q: float,
    option_type: str,
) -> float | None:
    """Solve BSM implied volatility via Brent's method (robust across deep ITM/OTM)."""
    if market_price <= 0 or t_years <= 1e-8 or spot <= 0 or strike <= 0:
        return None
    is_call = option_type.upper().startswith("C")
    disc_q = math.exp(-q * t_years)
    disc_r = math.exp(-r * t_years)
    lower_bound = max(0.0, spot * disc_q - strike * disc_r) if is_call else max(0.0, strike * disc_r - spot * disc_q)
    if market_price <= lower_bound + 1e-6:
        return None

    def obj(sig: float) -> float:
        return bsm_price_and_greeks(spot, strike, t_years, r, q, sig, option_type)["price"] - market_price

    try:
        lo, hi = 1e-4, 4.0
        if obj(lo) * obj(hi) > 0:
            return None
        return float(brentq(obj, lo, hi, xtol=1e-6, maxiter=100))
    except Exception:
        return None


def compute_max_pain(strikes_rows: list[dict[str, Any]]) -> float | None:
    """Find strike minimizing total intrinsic payout to option buyers at expiry."""
    if not strikes_rows:
        return None
    ks = [r["strike"] for r in strikes_rows]
    best_k = None
    best_pain = math.inf
    for test_k in ks:
        pain = 0.0
        for r in strikes_rows:
            k = r["strike"]
            if test_k > k:
                pain += (test_k - k) * r["ce_oi"]
            if test_k < k:
                pain += (k - test_k) * r["pe_oi"]
        if pain < best_pain:
            best_pain = pain
            best_k = test_k
    return best_k


def _classify_option_buildup(price_chg: float, oi_chg: float) -> str:
    if price_chg > 0 and oi_chg > 0:
        return "Long Buildup"
    if price_chg < 0 and oi_chg > 0:
        return "Short Buildup"
    if price_chg > 0 and oi_chg < 0:
        return "Short Covering"
    if price_chg < 0 and oi_chg < 0:
        return "Long Unwinding"
    return "Neutral"


def analyze_option_chain(
    option_chain_json: dict[str, Any],
    spot_price: float,
    expiry_date_str: str,
    as_of_date: dt.date,
    r_rate: float = 0.065,
    div_yield: float = 0.0134,
    lot_size: int = 65,
    futures_price: float | None = None,
    window_pts: float = 1200.0,
) -> dict[str, Any]:
    """Full Layer 5 analysis: Put-Call Parity, Clean IV Smile, 1st/2nd Greeks, GEX & Gamma Flip."""
    exp_date = dt.datetime.strptime(expiry_date_str, "%d-%b-%Y").date()
    dte_days = max(0.5, float((exp_date - as_of_date).days))
    t_years = dte_days / 365.0
    disc_r = math.exp(-r_rate * t_years)

    raw_rows = option_chain_json.get("data", [])

    # First compute median Synthetic Forward around ATM (within +-250 pts of spot) using active bid/ask mids
    syn_fwd_samples: list[float] = []
    for row in raw_rows:
        k = float(row.get("strikePrice", 0))
        if abs(k - spot_price) > 250:
            continue
        ce = row.get("CE") or {}
        pe = row.get("PE") or {}
        c_mid = 0.5 * (ce.get("buyPrice1", 0) + ce.get("sellPrice1", 0)) if (ce.get("buyPrice1", 0) > 0 and ce.get("sellPrice1", 0) > 0) else ce.get("lastPrice", 0)
        p_mid = 0.5 * (pe.get("buyPrice1", 0) + pe.get("sellPrice1", 0)) if (pe.get("buyPrice1", 0) > 0 and pe.get("sellPrice1", 0) > 0) else pe.get("lastPrice", 0)
        if c_mid > 0 and p_mid > 0:
            # Exact Put-Call Parity: F_syn = K + (C - P) * exp(r * T)
            f_syn = k + (c_mid - p_mid) / disc_r
            syn_fwd_samples.append(f_syn)

    syn_forward = float(np.median(syn_fwd_samples)) if syn_fwd_samples else (futures_price or spot_price)
    # Effective implied carry (r - q_eff) so BSM matches market forward exactly -> arbitrage-free Call/Put IV!
    implied_carry_eff = math.log(syn_forward / spot_price) / t_years if (t_years > 0 and syn_forward > 0 and spot_price > 0) else (r_rate - div_yield)
    q_eff = r_rate - implied_carry_eff

    parsed_rows: list[dict[str, Any]] = []
    all_chain_for_pain: list[dict[str, Any]] = []

    for row in raw_rows:
        k = float(row.get("strikePrice", 0))
        ce = row.get("CE") or {}
        pe = row.get("PE") or {}

        ce_oi = float(ce.get("openInterest") or 0.0)
        pe_oi = float(pe.get("openInterest") or 0.0)
        ce_oi_chg = float(ce.get("changeinOpenInterest") or 0.0)
        pe_oi_chg = float(pe.get("changeinOpenInterest") or 0.0)
        ce_vol = int(ce.get("totalTradedVolume") or 0)
        pe_vol = int(pe.get("totalTradedVolume") or 0)
        ce_ltp = float(ce.get("lastPrice") or 0.0)
        pe_ltp = float(pe.get("lastPrice") or 0.0)
        ce_chg = float(ce.get("change") or 0.0)
        pe_chg = float(pe.get("change") or 0.0)
        ce_iv_nse = float(ce.get("impliedVolatility") or 0.0)
        pe_iv_nse = float(pe.get("impliedVolatility") or 0.0)

        all_chain_for_pain.append({"strike": k, "ce_oi": ce_oi, "pe_oi": pe_oi})

        if abs(k - spot_price) > window_pts:
            continue

        # Clean mid price for IV solving (falls back to LTP)
        ce_px = 0.5 * (ce.get("buyPrice1", 0) + ce.get("sellPrice1", 0)) if (ce.get("buyPrice1", 0) > 0 and ce.get("sellPrice1", 0) > 0) else ce_ltp
        pe_px = 0.5 * (pe.get("buyPrice1", 0) + pe.get("sellPrice1", 0)) if (pe.get("buyPrice1", 0) > 0 and pe.get("sellPrice1", 0) > 0) else pe_ltp

        # Solve arbitrage-free BSM IV using forward-consistent carry (q_eff)
        ce_iv_sol = solve_implied_vol(ce_px, spot_price, k, t_years, r_rate, q_eff, "C")
        pe_iv_sol = solve_implied_vol(pe_px, spot_price, k, t_years, r_rate, q_eff, "P")

        ce_sig = ce_iv_sol if ce_iv_sol is not None else (ce_iv_nse / 100.0 if ce_iv_nse > 0 else 0.0)
        pe_sig = pe_iv_sol if pe_iv_sol is not None else (pe_iv_nse / 100.0 if pe_iv_nse > 0 else 0.0)

        g_ce = bsm_price_and_greeks(spot_price, k, t_years, r_rate, q_eff, ce_sig, "C")
        g_pe = bsm_price_and_greeks(spot_price, k, t_years, r_rate, q_eff, pe_sig, "P")

        # Dealer GEX (in Rs Crores per 1% move in underlying)
        # Note: OI from NSE getOptionChainData is in contracts/lots (multiply by lot_size to get shares/units)
        gex_call_cr = (ce_oi * g_ce["gamma"] * lot_size * (spot_price ** 2) * 0.01) / 1e7
        gex_put_cr = (pe_oi * g_pe["gamma"] * lot_size * (spot_price ** 2) * 0.01) / 1e7
        net_gex_cr = gex_call_cr - gex_put_cr

        # Vanna & Charm exposure (units of Nifty-equivalent delta per 1% IV drop / per 1 day decay)
        net_vanna_lots = ce_oi * g_ce["vanna"] - pe_oi * g_pe["vanna"]
        net_charm_lots = ce_oi * g_ce["charm"] - pe_oi * g_pe["charm"]

        # Put-Call parity check
        syn_spot_raw = (k + ce_px - pe_px) if (ce_px > 0 and pe_px > 0) else None
        syn_fwd_k = (k + (ce_px - pe_px) / disc_r) if (ce_px > 0 and pe_px > 0) else None

        parsed_rows.append(
            {
                "strike": k,
                "ce_ltp": round(ce_ltp, 2),
                "ce_chg": round(ce_chg, 2),
                "ce_oi": round(ce_oi, 0),
                "ce_oi_chg": round(ce_oi_chg, 0),
                "ce_vol": ce_vol,
                "ce_iv_nse": round(ce_iv_nse, 2),
                "ce_iv_clean": round(ce_iv_sol * 100.0, 2) if ce_iv_sol is not None else None,
                "ce_delta": round(g_ce["delta"], 4),
                "ce_gamma": round(g_ce["gamma"], 6),
                "ce_vega": round(g_ce["vega"], 4),
                "ce_theta": round(g_ce["theta"], 4),
                "ce_vanna": round(g_ce["vanna"], 5),
                "ce_charm": round(g_ce["charm"], 5),
                "ce_regime": _classify_option_buildup(ce_chg, ce_oi_chg),
                "pe_ltp": round(pe_ltp, 2),
                "pe_chg": round(pe_chg, 2),
                "pe_oi": round(pe_oi, 0),
                "pe_oi_chg": round(pe_oi_chg, 0),
                "pe_vol": pe_vol,
                "pe_iv_nse": round(pe_iv_nse, 2),
                "pe_iv_clean": round(pe_iv_sol * 100.0, 2) if pe_iv_sol is not None else None,
                "pe_delta": round(g_pe["delta"], 4),
                "pe_gamma": round(g_pe["gamma"], 6),
                "pe_vega": round(g_pe["vega"], 4),
                "pe_theta": round(g_pe["theta"], 4),
                "pe_vanna": round(g_pe["vanna"], 5),
                "pe_charm": round(g_pe["charm"], 5),
                "pe_regime": _classify_option_buildup(pe_chg, pe_oi_chg),
                "gex_call_cr": round(gex_call_cr, 2),
                "gex_put_cr": round(gex_put_cr, 2),
                "net_gex_cr": round(net_gex_cr, 2),
                "net_vanna_lots": round(net_vanna_lots, 1),
                "net_charm_lots": round(net_charm_lots, 1),
                "syn_spot_raw": round(syn_spot_raw, 2) if syn_spot_raw is not None else None,
                "syn_fwd_parity": round(syn_fwd_k, 2) if syn_fwd_k is not None else None,
                "parity_diff_vs_fut": round(syn_fwd_k - futures_price, 2) if (syn_fwd_k is not None and futures_price is not None) else None,
                # Private unrounded sigmas for Gamma Flip spot sweep
                "_ce_sig": ce_sig,
                "_pe_sig": pe_sig,
            }
        )

    parsed_rows.sort(key=lambda x: x["strike"])

    # Aggregate chain-wide metrics (using full chain for OI/PCR/MaxPain)
    total_ce_oi = sum(r["ce_oi"] for r in all_chain_for_pain)
    total_pe_oi = sum(r["pe_oi"] for r in all_chain_for_pain)
    total_ce_vol = sum(r["ce_vol"] for r in parsed_rows)
    total_pe_vol = sum(r["pe_vol"] for r in parsed_rows)
    pcr_oi = total_pe_oi / total_ce_oi if total_ce_oi > 0 else None
    pcr_vol = total_pe_vol / total_ce_vol if total_ce_vol > 0 else None
    max_pain = compute_max_pain(all_chain_for_pain)

    call_wall_row = max(parsed_rows, key=lambda r: r["ce_oi"]) if parsed_rows else None
    put_wall_row = max(parsed_rows, key=lambda r: r["pe_oi"]) if parsed_rows else None
    pin_zone_row = max(parsed_rows, key=lambda r: r["net_gex_cr"]) if parsed_rows else None
    neg_gex_row = min(parsed_rows, key=lambda r: r["net_gex_cr"]) if parsed_rows else None

    total_net_gex_cr = sum(r["net_gex_cr"] for r in parsed_rows)
    atm_row = min(parsed_rows, key=lambda r: abs(r["strike"] - spot_price)) if parsed_rows else None
    atm_straddle = (atm_row["ce_ltp"] + atm_row["pe_ltp"]) if atm_row else None
    atm_iv = (
        round(0.5 * ((atm_row["ce_iv_clean"] or 0) + (atm_row["pe_iv_clean"] or 0)), 2)
        if atm_row and atm_row["ce_iv_clean"] and atm_row["pe_iv_clean"]
        else None
    )

    # 25-Delta Risk Reversal (IV_25C - IV_25P) & Butterfly
    call_25_candidates = [r for r in parsed_rows if r["ce_iv_clean"] is not None and 0.15 <= r["ce_delta"] <= 0.35]
    put_25_candidates = [r for r in parsed_rows if r["pe_iv_clean"] is not None and -0.35 <= r["pe_delta"] <= -0.15]
    c25 = min(call_25_candidates, key=lambda r: abs(r["ce_delta"] - 0.25)) if call_25_candidates else None
    p25 = min(put_25_candidates, key=lambda r: abs(r["pe_delta"] + 0.25)) if put_25_candidates else None
    rr_25d = round(c25["ce_iv_clean"] - p25["pe_iv_clean"], 2) if (c25 and p25) else None
    fly_25d = (
        round(0.5 * (c25["ce_iv_clean"] + p25["pe_iv_clean"]) - atm_iv, 2)
        if (c25 and p25 and atm_iv is not None)
        else None
    )

    # Zero Gamma (Gamma Flip) level by sweeping underlying spot S across [spot - 5%, spot + 5%]
    # Fixed strike IVs (sticky-strike convention) — finds where Net Dealer GEX(S) crosses zero
    def net_gex_at_spot(test_s: float) -> float:
        tot = 0.0
        for r in parsed_rows:
            if r["ce_oi"] > 0 and r["_ce_sig"] > 0:
                gc = bsm_price_and_greeks(test_s, r["strike"], t_years, r_rate, q_eff, r["_ce_sig"], "C")["gamma"]
                tot += r["ce_oi"] * gc * lot_size * (test_s ** 2) * 0.01 / 1e7
            if r["pe_oi"] > 0 and r["_pe_sig"] > 0:
                gp = bsm_price_and_greeks(test_s, r["strike"], t_years, r_rate, q_eff, r["_pe_sig"], "P")["gamma"]
                tot -= r["pe_oi"] * gp * lot_size * (test_s ** 2) * 0.01 / 1e7
        return tot

    sweep_grid = np.linspace(spot_price * 0.96, spot_price * 1.04, 81)
    gex_profile = [{"spot": round(float(s), 1), "net_gex_cr": round(net_gex_at_spot(float(s)), 2)} for s in sweep_grid]
    gamma_flip: float | None = None
    best_dist = math.inf
    for i in range(len(gex_profile) - 1):
        y1, y2 = gex_profile[i]["net_gex_cr"], gex_profile[i + 1]["net_gex_cr"]
        if (y1 <= 0 <= y2) or (y2 <= 0 <= y1):
            x1, x2 = gex_profile[i]["spot"], gex_profile[i + 1]["spot"]
            frac = -y1 / (y2 - y1) if (y2 - y1) != 0 else 0.5
            cross = x1 + frac * (x2 - x1)
            if abs(cross - spot_price) < best_dist:
                best_dist = abs(cross - spot_price)
                gamma_flip = round(cross, 2)

    regime = (
        "Positive Gamma (Mean-Reverting / Pinning)"
        if total_net_gex_cr >= 0
        else "Negative Gamma (Trend-Amplifying / High Vol)"
    )

    # Strip private solver keys before returning
    clean_strikes = [
        {k: v for k, v in r.items() if not k.startswith("_")}
        for r in parsed_rows
    ]

    return {
        "expiry_date": expiry_date_str,
        "as_of_date": as_of_date.isoformat(),
        "dte_days": dte_days,
        "spot_price": spot_price,
        "futures_price": futures_price,
        "synthetic_forward_atm": round(syn_forward, 2),
        "r_rate_pct": round(r_rate * 100.0, 2),
        "div_yield_base_pct": round(div_yield * 100.0, 2),
        "implied_carry_ann_pct": round(implied_carry_eff * 100.0, 2),
        "lot_size": lot_size,
        "total_ce_oi_lots": round(total_ce_oi, 0),
        "total_pe_oi_lots": round(total_pe_oi, 0),
        "pcr_oi": round(pcr_oi, 3) if pcr_oi is not None else None,
        "pcr_volume_window": round(pcr_vol, 3) if pcr_vol is not None else None,
        "max_pain": max_pain,
        "atm_strike": atm_row["strike"] if atm_row else None,
        "atm_straddle_pts": round(atm_straddle, 2) if atm_straddle is not None else None,
        "atm_straddle_pct": round((atm_straddle / spot_price) * 100.0, 2) if atm_straddle is not None else None,
        "atm_iv_clean_pct": atm_iv,
        "iv_25d_call": c25["ce_iv_clean"] if c25 else None,
        "iv_25d_put": p25["pe_iv_clean"] if p25 else None,
        "risk_reversal_25d": rr_25d,
        "butterfly_25d": fly_25d,
        "call_wall_strike": call_wall_row["strike"] if call_wall_row else None,
        "call_wall_oi": call_wall_row["ce_oi"] if call_wall_row else None,
        "put_wall_strike": put_wall_row["strike"] if put_wall_row else None,
        "put_wall_oi": put_wall_row["pe_oi"] if put_wall_row else None,
        "highest_pos_gex_pin": pin_zone_row["strike"] if pin_zone_row else None,
        "highest_pos_gex_cr": pin_zone_row["net_gex_cr"] if pin_zone_row else None,
        "deepest_neg_gex_strike": neg_gex_row["strike"] if neg_gex_row else None,
        "deepest_neg_gex_cr": neg_gex_row["net_gex_cr"] if neg_gex_row else None,
        "total_net_gex_cr": round(total_net_gex_cr, 2),
        "gamma_flip_level": gamma_flip,
        "gamma_regime": regime,
        "gex_sweep_profile": gex_profile,
        "strikes": clean_strikes,
    }
