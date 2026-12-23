"""Rigorous unit tests verifying Layer 3, Layer 4 & Layer 5 microstructure math."""

from __future__ import annotations

import math

import pandas as pd

from microstructure_engine import (
    analyze_futures_term_structure,
    bsm_price_and_greeks,
    compute_intraday_point_contributions,
    compute_max_pain,
    solve_implied_vol,
)


def test_put_call_parity_and_iv_round_trip() -> None:
    s, k, t, r, q, sig = 25526.0, 25500.0, 6 / 365.0, 0.065, 0.0134, 0.125
    c = bsm_price_and_greeks(s, k, t, r, q, sig, "C")["price"]
    p = bsm_price_and_greeks(s, k, t, r, q, sig, "P")["price"]
    # Exact European Put-Call parity: C - P = S * e^(-qT) - K * e^(-rT)
    assert math.isclose(c - p, s * math.exp(-q * t) - k * math.exp(-r * t), abs_tol=1e-6)
    # IV solver round-trip for both Call and Put
    assert math.isclose(solve_implied_vol(c, s, k, t, r, q, "C"), sig, abs_tol=1e-5)
    assert math.isclose(solve_implied_vol(p, s, k, t, r, q, "P"), sig, abs_tol=1e-5)


def test_greeks_against_finite_differences() -> None:
    s, k, t, r, q, sig = 25526.0, 25800.0, 14 / 365.0, 0.065, 0.0134, 0.15
    g_c = bsm_price_and_greeks(s, k, t, r, q, sig, "C")
    g_p = bsm_price_and_greeks(s, k, t, r, q, sig, "P")

    ds = 0.5
    dv = 1e-4
    dt_day = 1.0 / 365.0

    # Delta & Gamma
    c_up = bsm_price_and_greeks(s + ds, k, t, r, q, sig, "C")
    c_dn = bsm_price_and_greeks(s - ds, k, t, r, q, sig, "C")
    fd_delta = (c_up["price"] - c_dn["price"]) / (2 * ds)
    fd_gamma = (c_up["price"] - 2 * g_c["price"] + c_dn["price"]) / (ds ** 2)
    assert math.isclose(g_c["delta"], fd_delta, abs_tol=1e-5)
    assert math.isclose(g_c["gamma"], fd_gamma, abs_tol=1e-7)

    # Vega (per 1% IV)
    c_vu = bsm_price_and_greeks(s, k, t, r, q, sig + dv, "C")
    c_vd = bsm_price_and_greeks(s, k, t, r, q, sig - dv, "C")
    fd_vega = (c_vu["price"] - c_vd["price"]) / (2 * dv) * 0.01
    assert math.isclose(g_c["vega"], fd_vega, abs_tol=1e-3)

    # Theta (per calendar day)
    c_t_next = bsm_price_and_greeks(s, k, t - dt_day, r, q, sig, "C")
    fd_theta = c_t_next["price"] - g_c["price"]
    assert math.isclose(g_c["theta"], fd_theta, rel_tol=0.05)

    # Vanna (dDelta / dSigma per +1% IV)
    fd_vanna_c = (c_vu["delta"] - c_vd["delta"]) / (2 * dv) * 0.01
    p_vu = bsm_price_and_greeks(s, k, t, r, q, sig + dv, "P")
    p_vd = bsm_price_and_greeks(s, k, t, r, q, sig - dv, "P")
    fd_vanna_p = (p_vu["delta"] - p_vd["delta"]) / (2 * dv) * 0.01
    assert math.isclose(g_c["vanna"], fd_vanna_c, abs_tol=1e-5)
    assert math.isclose(g_p["vanna"], fd_vanna_p, abs_tol=1e-5)

    # Charm (dDelta as 1 day passes: Delta(t - dt) - Delta(t)) for both Call and Put
    fd_charm_c = c_t_next["delta"] - g_c["delta"]
    p_t_next = bsm_price_and_greeks(s, k, t - dt_day, r, q, sig, "P")
    fd_charm_p = p_t_next["delta"] - g_p["delta"]
    assert math.isclose(g_c["charm"], fd_charm_c, abs_tol=5e-4)
    assert math.isclose(g_p["charm"], fd_charm_p, abs_tol=5e-4)


def test_futures_term_structure_and_oi_quadrants() -> None:
    df = pd.DataFrame([
        {"expiry_label": "Near", "dte": 6, "fut_price": 25517.0, "prev_fut_price": 25500.0, "oi": 170000, "prev_oi": 165000},
        {"expiry_label": "Next", "dte": 33, "fut_price": 25680.2, "prev_fut_price": 25690.0, "oi": 58000, "prev_oi": 55000},
        {"expiry_label": "Far", "dte": 62, "fut_price": 25850.0, "prev_fut_price": 25840.0, "oi": 7000, "prev_oi": 7200},
    ])
    out = analyze_futures_term_structure(25526.0, r_rate=0.065, div_yield=0.0134, contracts_df=df)
    assert out.loc[0, "oi_regime"] == "Long Buildup"
    assert out.loc[1, "oi_regime"] == "Short Buildup"
    assert out.loc[2, "oi_regime"] == "Short Covering"
    # Linear fair value check for Near contract (6 days)
    expected_fv = 25526.0 * (1.0 + (0.065 - 0.0134) * (6 / 365.0))
    assert math.isclose(out.loc[0, "fair_value"], round(expected_fv, 2), abs_tol=0.01)
    # Contango -> negative roll yield
    assert out.loc[0, "ann_roll_yield_pct"] < 0


def test_layer3_point_contribution_exact_sum() -> None:
    constituents = [
        {"rank": 1, "symbol": "A", "company_name": "A", "industry": "Bank", "weight_pct": 60.0, "last_price": 1010.0, "change": 10.0, "p_change": 1.0},
        {"rank": 2, "symbol": "B", "company_name": "B", "industry": "IT", "weight_pct": 40.0, "last_price": 495.0, "change": -5.0, "p_change": -1.0},
    ]
    res = compute_intraday_point_contributions(constituents, index_prev_close=25000.0, index_actual_change=50.0)
    # A: 25000 * 0.6 * (+1%) = +150 pts; B: 25000 * 0.4 * (-1%) = -100 pts; net +50 pts
    assert math.isclose(res["total_implied_points"], 50.0, abs_tol=1e-6)
    assert math.isclose(res["residual_pts"], 0.0, abs_tol=1e-6)
    assert res["breadth_by_weight_pct"]["advancing_weight_pct"] == 60.0


def test_max_pain() -> None:
    rows = [
        {"strike": 25400, "ce_oi": 100, "pe_oi": 500},
        {"strike": 25500, "ce_oi": 300, "pe_oi": 300},
        {"strike": 25600, "ce_oi": 500, "pe_oi": 100},
    ]
    assert compute_max_pain(rows) == 25500
