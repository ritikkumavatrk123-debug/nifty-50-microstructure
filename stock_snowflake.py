"""5-Axis Snowflake / Radar Fundamental Engine & Intrinsic DCF Model (100% REAL DATA).

Computes Simply Wall St-style quantitative analysis from audited fundamentals & live NSE prices:
  - 5 Pillars (each scored 0-6, total /30) with exact 6-item Pass/Fail checklists:
      1. Valuation
      2. Future Growth
      3. Past Performance
      4. Financial Health
      5. Dividends
  - Intrinsic Fair Value Estimate (2-stage DCF from real Free Cash Flow & shares outstanding;
    honest fallback to Forward EPS × Sector P/E or Street Target when FCF is negative/financial)
  - Plain-English Rewards (green) & Risks (red) narrative callouts
  - Live DCF Sandbox seed parameters (fcf_per_share, growth_pct, wacc_pct, terminal_pct)
"""

from __future__ import annotations

from typing import Any


def _safe_float(x: Any) -> float | None:
    try:
        if x is None:
            return None
        v = float(x)
        return None if (v != v) else v
    except (TypeError, ValueError):
        return None


def compute_dcf_estimate(
    price: float | None,
    fcf_cr: float | None,
    issued_shares: int | None,
    rev_growth_pct: float | None,
    fwd_eps: float | None,
    sector_pe: float | None,
    analyst_target: float | None,
    sector: str = "",
) -> dict[str, Any]:
    """Transparent 2-stage 5Y+Terminal DCF using real FCF & shares; honest fallback for banks/neg FCF."""
    is_bank = any(k in (sector or "").lower() for k in ("financial", "bank", "insurance"))
    base_growth = max(4.0, min(20.0, (rev_growth_pct if rev_growth_pct is not None else 10.0) * 0.75))
    wacc = 11.5 if not is_bank else 12.0
    term_g = 5.0  # long-term nominal India GDP proxy conservative floor

    fcf_ps = None
    fair_value = None
    method = "Unavailable"
    if (not is_bank) and fcf_cr and fcf_cr > 0 and issued_shares and issued_shares > 0:
        fcf_ps = (fcf_cr * 1e7) / float(issued_shares)
        g = base_growth / 100.0
        r = wacc / 100.0
        tg = term_g / 100.0
        pv = 0.0
        cf = fcf_ps
        for yr in range(1, 6):
            cf *= (1.0 + g)
            pv += cf / ((1.0 + r) ** yr)
        tv = (cf * (1.0 + tg)) / max(0.01, (r - tg))
        pv_tv = tv / ((1.0 + r) ** 5)
        fair_value = round(pv + pv_tv, 2)
        method = "2-Stage FCF DCF (5Y + Terminal)"
    elif fwd_eps and fwd_eps > 0 and sector_pe and 5 < sector_pe < 60:
        fair_value = round(fwd_eps * min(sector_pe, 35.0), 2)
        method = "Forward EPS × Sector P/E (Financial/Bank Model)"
    elif analyst_target and analyst_target > 0:
        fair_value = round(analyst_target, 2)
        method = "Consensus Street Target (Fallback)"

    diff_pct = None
    status = "N/A"
    if fair_value and price and price > 0:
        diff_pct = round((fair_value - price) / price * 100.0, 1)
        if diff_pct >= 20:
            status = "UNDERVALUED"
        elif diff_pct >= -10:
            status = "ABOUT RIGHT"
        else:
            status = "OVERVALUED"

    return {
        "fair_value": fair_value,
        "current_price": price,
        "discount_pct": diff_pct,  # positive = undervalued vs fair value
        "status": status,
        "method": method,
        "sandbox_defaults": {
            "fcf_per_share": round(fcf_ps, 2) if fcf_ps else None,
            "fwd_eps": round(fwd_eps, 2) if fwd_eps else None,
            "growth_pct": round(base_growth, 1),
            "wacc_pct": wacc,
            "terminal_pct": term_g,
            "is_fcf_mode": bool(fcf_ps),
        },
    }


def _check(passed: bool | None, label: str, detail: str) -> dict[str, Any]:
    return {"passed": bool(passed) if passed is not None else None, "label": label, "detail": detail}


def compute_snowflake(dossier: dict[str, Any]) -> dict[str, Any]:
    """Compute 5-axis Snowflake (each pillar 0-6, total /30), checklists, DCF & Rewards/Risks."""
    nse = dossier.get("nse") or {}
    fnd = dossier.get("fundamentals") or {}
    val = fnd.get("valuation") or {}
    prof = fnd.get("profitability") or {}
    hlth = fnd.get("health") or {}
    an = fnd.get("analysts") or {}
    ch = dossier.get("chart_1y") or {}
    db = dossier.get("duckdb_context") or {}
    div_hist = fnd.get("dividends_history") or []
    bs_snap = fnd.get("balance_sheet_snapshot") or {}

    px = _safe_float(nse.get("last_price") or fnd.get("price_yf"))
    pe = _safe_float(nse.get("symbol_pe") or val.get("trailing_pe"))
    fwd_pe = _safe_float(val.get("forward_pe"))
    sec_pe = _safe_float(nse.get("sector_pe"))
    pb = _safe_float(val.get("price_to_book"))
    ev_ebitda = _safe_float(val.get("ev_to_ebitda"))
    peg = _safe_float(val.get("peg_ratio"))
    roe = _safe_float(prof.get("roe_pct"))
    roa = _safe_float(prof.get("roa_pct"))
    op_m = _safe_float(prof.get("operating_margin_pct"))
    net_m = _safe_float(prof.get("net_margin_pct"))
    rg = _safe_float(prof.get("revenue_growth_pct"))
    eg = _safe_float(prof.get("earnings_growth_pct"))
    de = _safe_float(hlth.get("debt_to_equity"))
    cr = _safe_float(hlth.get("current_ratio"))
    qr = _safe_float(hlth.get("quick_ratio"))
    cash = _safe_float(bs_snap.get("cash_cr") if bs_snap.get("cash_cr") is not None else hlth.get("total_cash_cr"))
    debt = _safe_float(bs_snap.get("total_debt_cr") if bs_snap.get("total_debt_cr") is not None else hlth.get("total_debt_cr"))
    st_assets = _safe_float(bs_snap.get("current_assets_cr"))
    st_liab = _safe_float(bs_snap.get("current_liabilities_cr"))
    fcf = _safe_float(hlth.get("free_cashflow_cr"))
    div_y = _safe_float(val.get("dividend_yield_pct"))
    ret_1y = _safe_float(ch.get("period_return_pct"))
    b5 = db.get("betas_5y") or {}
    cagr_5y = _safe_float(b5.get("cagr_approx_pct"))
    upside = _safe_float(an.get("upside_pct"))
    issued = nse.get("issued_shares") or 0
    sector = nse.get("sector") or fnd.get("profile", {}).get("sector") or ""

    # Intrinsic DCF
    dcf = compute_dcf_estimate(
        price=px,
        fcf_cr=fcf,
        issued_shares=issued,
        rev_growth_pct=rg,
        fwd_eps=_safe_float(val.get("forward_eps")),
        sector_pe=sec_pe,
        analyst_target=_safe_float(an.get("target_mean")),
        sector=sector,
    )

    # 1. VALUATION (6 checks)
    v_checks = [
        _check(dcf["discount_pct"] is not None and dcf["discount_pct"] >= 15, "Below Fair Value (>15% discount)",
               f"Fair ₹{dcf['fair_value']:,.1f} ({dcf['discount_pct']:+.1f}%)" if dcf["discount_pct"] is not None else "Insufficient data"),
        _check(pe is not None and sec_pe is not None and pe > 0 and pe <= sec_pe, "P/E Below Sector Median",
               f"P/E {pe:.1f} vs Sector {sec_pe:.1f}" if (pe and sec_pe) else f"P/E {pe if pe else '—'}"),
        _check(pe is not None and 0 < pe <= 25, "Absolute P/E Reasonable (≤25x)",
               f"Trailing P/E {pe:.1f}x" if pe else "—"),
        _check(pb is not None and pb <= 4.5, "P/B Below 4.5x",
               f"P/B {pb:.2f}x" if pb else "—"),
        _check(ev_ebitda is not None and ev_ebitda <= 16, "EV/EBITDA Attractive (≤16x)",
               f"EV/EBITDA {ev_ebitda:.1f}x" if ev_ebitda else "—"),
        _check((peg is not None and 0 < peg <= 1.5) or (pe is not None and fwd_pe is not None and fwd_pe < pe * 0.9),
               "Valuation Compresses Forward",
               f"Fwd P/E {fwd_pe:.1f} vs Trail {pe:.1f}" if (fwd_pe and pe) else (f"PEG {peg:.2f}" if peg else "—")),
    ]

    # 2. FUTURE GROWTH (6 checks)
    g_checks = [
        _check(rg is not None and rg >= 10, "Strong Revenue Growth (≥10%)", f"{rg:+.1f}% YoY" if rg is not None else "—"),
        _check(eg is not None and eg >= 12, "Strong Earnings Growth (≥12%)", f"{eg:+.1f}% YoY" if eg is not None else "—"),
        _check(upside is not None and upside >= 10, "Analyst Target Upside (≥10%)",
               f"{upside:+.1f}% to ₹{an.get('target_mean')}" if upside is not None else "—"),
        _check(pe is not None and fwd_pe is not None and fwd_pe < pe, "Higher Forward EPS Expected",
               f"Fwd EPS ₹{val.get('forward_eps')} vs Trail ₹{val.get('trailing_eps')}" if val.get("forward_eps") else "—"),
        _check(an.get("recommendation") in ("BUY", "STRONG BUY", "OUTPERFORM"), "Street Rating Bullish",
               an.get("recommendation") or "Not rated"),
        _check(rg is not None and rg > 0 and eg is not None and eg > rg, "Profit Growing Faster Than Sales",
               f"EPS {eg:+.1f}% vs Rev {rg:+.1f}%" if (eg is not None and rg is not None) else "—"),
    ]

    # 3. PAST PERFORMANCE (6 checks)
    p_checks = [
        _check(roe is not None and roe >= 15, "High ROE (≥15%)", f"ROE {roe:.1f}%" if roe is not None else "—"),
        _check(roa is not None and roa >= 6, "Efficient ROA (≥6%)", f"ROA {roa:.1f}%" if roa is not None else "—"),
        _check(net_m is not None and net_m >= 10, "Healthy Net Margin (≥10%)", f"{net_m:.1f}%" if net_m is not None else "—"),
        _check(op_m is not None and op_m >= 14, "Strong Operating Margin (≥14%)", f"{op_m:.1f}%" if op_m is not None else "—"),
        _check(ret_1y is not None and ret_1y >= 8, "Positive 1Y Share Return (≥8%)", f"{ret_1y:+.1f}%" if ret_1y is not None else "—"),
        _check(cagr_5y is not None and cagr_5y >= 12, "Solid 5Y Compounding (≥12% CAGR)",
               f"{cagr_5y:+.1f}% CAGR" if cagr_5y is not None else "Available for Nifty 50"),
    ]

    # 4. FINANCIAL HEALTH (6 checks)
    h_checks = [
        _check(de is not None and de <= 60, "Low Leverage (D/E ≤60%)", f"Debt/Equity {de:.1f}%" if de is not None else "—"),
        _check(cr is not None and cr >= 1.2, "Current Ratio Healthy (≥1.2x)", f"{cr:.2f}x" if cr is not None else "—"),
        _check(qr is not None and qr >= 0.9, "Quick Ratio Adequate (≥0.9x)", f"{qr:.2f}x" if qr is not None else "—"),
        _check(st_assets is not None and st_liab is not None and st_assets > st_liab, "Short-Term Assets > Liabilities",
               f"₹{st_assets:,.0f} vs ₹{st_liab:,.0f} Cr" if (st_assets is not None and st_liab is not None) else "—"),
        _check(cash is not None and debt is not None and cash >= debt * 0.5, "Strong Cash Cushion vs Debt",
               f"Cash ₹{cash:,.0f} vs Debt ₹{debt:,.0f} Cr" if (cash is not None and debt is not None) else "—"),
        _check(fcf is not None and fcf > 0, "Positive Free Cash Flow",
               f"FCF ₹{fcf:,.0f} Cr" if fcf is not None else "—"),
    ]

    # 5. DIVIDENDS (6 checks)
    has_div = bool(div_y and div_y > 0)
    div_growing = False
    if len(div_hist) >= 2:
        div_growing = float(div_hist[-1]["amount"]) >= float(div_hist[0]["amount"])
    d_checks = [
        _check(has_div, "Pays a Cash Dividend", f"Yield {div_y:.2f}%" if div_y is not None else "0% / None"),
        _check(div_y is not None and div_y >= 1.0, "Meaningful Yield (≥1.0%)", f"{div_y:.2f}%" if div_y is not None else "—"),
        _check(div_y is not None and div_y >= 2.0, "Income-Grade Yield (≥2.0%)", f"{div_y:.2f}%" if div_y is not None else "—"),
        _check(len(div_hist) >= 4, "Consistent Payout History (4+ yrs)", f"{len(div_hist)} recorded payouts"),
        _check(div_growing, "Dividend Trend Stable / Growing",
               f"₹{div_hist[0]['amount']} → ₹{div_hist[-1]['amount']}" if len(div_hist) >= 2 else "—"),
        _check(fcf is not None and fcf > 0 and has_div, "Dividend Backed by Free Cash Flow",
               "Positive FCF covers payout" if (fcf and fcf > 0 and has_div) else "—"),
    ]

    def _score(chk_list: list[dict[str, Any]]) -> int:
        return sum(1 for c in chk_list if c["passed"] is True)

    pillars = {
        "valuation": {"name": "Valuation", "score": _score(v_checks), "max": 6, "checks": v_checks},
        "growth": {"name": "Future Growth", "score": _score(g_checks), "max": 6, "checks": g_checks},
        "performance": {"name": "Past Performance", "score": _score(p_checks), "max": 6, "checks": p_checks},
        "health": {"name": "Financial Health", "score": _score(h_checks), "max": 6, "checks": h_checks},
        "dividends": {"name": "Dividends", "score": _score(d_checks), "max": 6, "checks": d_checks},
    }
    total = sum(p["score"] for p in pillars.values())

    # Plain-English Rewards vs Risks (top 3–4 each!)
    rewards: list[str] = []
    risks: list[str] = []
    if dcf["discount_pct"] is not None and dcf["discount_pct"] >= 15:
        rewards.append(f"Trading {dcf['discount_pct']:+.1f}% below estimated fair value (₹{dcf['fair_value']:,.1f})")
    elif dcf["discount_pct"] is not None and dcf["discount_pct"] <= -15:
        risks.append(f"Trading {abs(dcf['discount_pct']):.1f}% above estimated fair value (₹{dcf['fair_value']:,.1f})")
    if pe and sec_pe and pe < sec_pe * 0.9:
        rewards.append(f"Cheaper than sector average P/E ({pe:.1f}x vs {sec_pe:.1f}x)")
    elif pe and pe >= 60:
        risks.append(f"Rich valuation multiple: trailing P/E at {pe:.1f}x")
    if roe is not None and roe >= 18:
        rewards.append(f"High capital efficiency with Return on Equity of {roe:.1f}%")
    elif roe is not None and roe < 8:
        risks.append(f"Low Return on Equity ({roe:.1f}%) trails large-cap benchmark")
    if rg is not None and rg >= 15:
        rewards.append(f"Strong top-line momentum: revenue growing {rg:+.1f}% YoY")
    elif rg is not None and rg < 0:
        risks.append(f"Revenue contracted {rg:+.1f}% YoY in latest period")
    if eg is not None and eg >= 20:
        rewards.append(f"Earnings accelerating sharply ({eg:+.1f}% YoY)")
    elif eg is not None and eg < -10:
        risks.append(f"Earnings declined {eg:+.1f}% YoY — monitor margin pressure")
    if de is not None and de < 35:
        rewards.append(f"Clean balance sheet with low Debt-to-Equity ({de:.1f}%)")
    elif de is not None and de > 120:
        risks.append(f"Elevated leverage: Debt-to-Equity at {de:.1f}%")
    if upside is not None and upside >= 15:
        rewards.append(f"Street consensus target implies {upside:+.1f}% upside (₹{an.get('target_mean')})")
    elif upside is not None and upside < -5:
        risks.append(f"Price exceeds mean analyst target ₹{an.get('target_mean')} ({upside:+.1f}%)")
    if fcf is not None and fcf > 0:
        rewards.append(f"Generating positive Free Cash Flow (₹{fcf:,.0f} Cr)")
    elif fcf is not None and fcf < 0:
        risks.append(f"Negative Free Cash Flow (₹{fcf:,.0f} Cr)")
    if div_y and div_y >= 2.0:
        rewards.append(f"Attractive income dividend yield of {div_y:.2f}%")

    return {
        "total_score": total,
        "max_score": 30,
        "pct": round(total / 30.0 * 100.0, 1),
        "pillars": pillars,
        "dcf": dcf,
        "rewards": rewards[:4] or ["Balanced large-cap profile; inspect pillar checklists below."],
        "risks": risks[:4] or ["No severe balance-sheet or valuation anomalies flagged."],
    }
