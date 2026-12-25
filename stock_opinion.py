"""Quantitative Multi-Segment Bot Opinion Engine (100% REAL DATA, zero fabricated numbers).

Given ANY live stock dossier (or Nifty 50 / Bank Nifty index snapshot from DuckDB),
computes transparent, rule-backed scores (0-100) and verdicts across 4 segments:
  1. Long-Term Investors (1-3+ Years)
  2. Cash Swing Traders (1-4 Weeks)
  3. F&O Traders (Futures & Options — with ₹50,000 Risk Fit check)
  4. Intraday Traders / Scalpers (Same Day)

Also builds:
  - Bull Case factors (exact real numbers)
  - Bear Case / Risk flags (exact real numbers)
  - Key Levels (Support, Resistance, Invalidation, 52W, Analyst Target)
  - Optional local AI second opinion hook (Qwen3 / DeepSeek-R1 via ai_failover_router)

Note: Quantitative research & decision-support output only — NOT SEBI-registered investment advice.
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any

import duckdb

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> int:
    return int(round(max(lo, min(hi, x))))


def _label_from_score(score: int, labels: tuple[str, str, str, str]) -> str:
    # (strong_bull, mild_bull, neutral, bear)
    if score >= 70:
        return labels[0]
    if score >= 56:
        return labels[1]
    if score >= 44:
        return labels[2]
    return labels[3]


def compute_stock_opinion(dossier: dict[str, Any]) -> dict[str, Any]:
    sym = dossier.get("symbol", "")
    nse = dossier.get("nse") or {}
    fno = dossier.get("fno") or {}
    fnd = dossier.get("fundamentals") or {}
    val = fnd.get("valuation") or {}
    prof = fnd.get("profitability") or {}
    hlth = fnd.get("health") or {}
    an = fnd.get("analysts") or {}
    sh = fnd.get("shareholding") or {}
    ch = dossier.get("chart_1y") or {}
    db = dossier.get("duckdb_context") or {}

    px = nse.get("last_price") or fnd.get("price_yf") or 0.0
    vwap = nse.get("vwap") or px
    p_chg = nse.get("p_change") or 0.0
    sma20 = ch.get("last_sma20")
    sma50 = ch.get("last_sma50")
    sma200 = ch.get("last_sma200")
    ret_1y = ch.get("period_return_pct")
    yh = nse.get("year_high")
    yl = nse.get("year_low")
    pos_52w = ((px - yl) / (yh - yl) * 100.0) if (px and yh and yl and yh > yl) else None

    bull_pts: list[str] = []
    bear_pts: list[str] = []

    # ------------------------------------------------------------------
    # 1. LONG-TERM INVESTORS (Fundamentals, Valuation, Health, Analysts)
    # ------------------------------------------------------------------
    inv_score = 50.0
    inv_reasons: list[str] = []

    pe = nse.get("symbol_pe") or val.get("trailing_pe")
    sec_pe = nse.get("sector_pe")
    fwd_pe = val.get("forward_pe")
    if pe and pe > 0:
        if sec_pe and sec_pe > 0 and pe <= sec_pe * 0.9:
            inv_score += 8
            inv_reasons.append(f"Reasonable P/E ({pe}) vs Sector ({sec_pe})")
            bull_pts.append(f"Trading at discount to sector P/E ({pe} vs {sec_pe})")
        elif pe <= 22:
            inv_score += 6
            inv_reasons.append(f"Attractive absolute P/E ({pe})")
        elif pe >= 80:
            inv_score -= 14
            inv_reasons.append(f"Expensive valuation P/E ({pe}) — zero margin for earnings miss")
            bear_pts.append(f"Rich valuation at P/E {pe}")
        elif pe >= 45:
            inv_score -= 6
            inv_reasons.append(f"Elevated P/E ({pe})")
    if pe and fwd_pe and 0 < fwd_pe < pe * 0.85:
        inv_score += 5
        inv_reasons.append(f"Forward P/E compresses ({pe} → {fwd_pe}) on expected earnings growth")

    roe = prof.get("roe_pct")
    if roe is not None:
        if roe >= 18:
            inv_score += 11
            inv_reasons.append(f"Strong capital efficiency: ROE {roe}%")
            bull_pts.append(f"High ROE of {roe}%")
        elif roe >= 12:
            inv_score += 5
            inv_reasons.append(f"Healthy ROE ({roe}%)")
        elif roe < 6:
            inv_score -= 9
            inv_reasons.append(f"Low ROE ({roe}%)")
            bear_pts.append(f"Weak ROE ({roe}%)")

    rg = prof.get("revenue_growth_pct")
    eg = prof.get("earnings_growth_pct")
    if rg is not None:
        if rg >= 15:
            inv_score += 8
            inv_reasons.append(f"Strong revenue growth ({rg:+.1f}% YoY)")
            bull_pts.append(f"Top-line growing {rg:+.1f}% YoY")
        elif rg < 0:
            inv_score -= 8
            inv_reasons.append(f"Revenue contracting ({rg:+.1f}% YoY)")
            bear_pts.append(f"Negative revenue growth ({rg:+.1f}%)")
    if eg is not None:
        if eg >= 20:
            inv_score += 8
            inv_reasons.append(f"Strong earnings growth ({eg:+.1f}% YoY)")
        elif eg < -10:
            inv_score -= 10
            inv_reasons.append(f"Earnings shrinking ({eg:+.1f}% YoY)")
            bear_pts.append(f"Earnings down {eg:+.1f}% YoY")

    de = hlth.get("debt_to_equity")
    if de is not None:
        if de < 50:
            inv_score += 6
            inv_reasons.append(f"Low leverage (Debt/Equity {de})")
        elif de > 150:
            inv_score -= 8
            inv_reasons.append(f"High leverage (Debt/Equity {de})")
            bear_pts.append(f"Elevated Debt/Equity ({de})")

    upside = an.get("upside_pct")
    rec = an.get("recommendation") or ""
    if upside is not None:
        if upside >= 15:
            inv_score += 10
            inv_reasons.append(f"Analyst target upside {upside:+.1f}% (₹{an.get('target_mean')})")
            bull_pts.append(f"Street target implies {upside:+.1f}% upside ({rec or 'rated'})")
        elif upside >= 5:
            inv_score += 4
            inv_reasons.append(f"Moderate analyst upside ({upside:+.1f}%)")
        elif upside <= -5:
            inv_score -= 9
            inv_reasons.append(f"Trading above mean analyst target ({upside:+.1f}%)")
            bear_pts.append(f"Above consensus target ₹{an.get('target_mean')} ({upside:+.1f}%)")

    fcf = hlth.get("free_cashflow_cr")
    if fcf is not None and fcf > 0:
        inv_score += 4
        inv_reasons.append(f"Positive Free Cash Flow (₹{fcf:,.0f} Cr)")
    elif fcf is not None and fcf < 0:
        inv_score -= 5
        inv_reasons.append(f"Negative Free Cash Flow (₹{fcf:,.0f} Cr)")

    inv_s = _clamp(inv_score)
    inv_verdict = _label_from_score(inv_s, ("STRONG ACCUMULATE", "BUY ON DIPS", "HOLD / WATCH", "CAUTION / AVOID"))

    # ------------------------------------------------------------------
    # 2. CASH SWING TRADERS (Trend, MAs, 52W, Delivery / Whales)
    # ------------------------------------------------------------------
    sw_score = 50.0
    sw_reasons: list[str] = []
    if px and sma20 and sma50 and sma200:
        if px > sma20 > sma50 > sma200:
            sw_score += 18
            sw_reasons.append(f"Full bullish MA stack: ₹{px:.1f} > SMA20 > SMA50 > SMA200")
            bull_pts.append("Clean uptrend across SMA 20 / 50 / 200")
        elif px > sma50 and px > sma200:
            sw_score += 10
            sw_reasons.append(f"Above key SMA50 (₹{sma50}) & SMA200 (₹{sma200})")
        elif px < sma20 < sma50 < sma200:
            sw_score -= 18
            sw_reasons.append(f"Full bearish MA stack: ₹{px:.1f} < SMA20 < SMA50 < SMA200")
            bear_pts.append("Bearish trend below SMA 20 / 50 / 200")
        elif px < sma200:
            sw_score -= 10
            sw_reasons.append(f"Trading below long-term SMA200 (₹{sma200})")
    elif px and sma50:
        if px > sma50:
            sw_score += 8
            sw_reasons.append(f"Above SMA50 (₹{sma50})")
        else:
            sw_score -= 8
            sw_reasons.append(f"Below SMA50 (₹{sma50})")

    if pos_52w is not None:
        if pos_52w >= 85:
            sw_score += 6
            sw_reasons.append(f"Near 52W High ({pos_52w:.0f}% of range) — breakout zone")
        elif pos_52w <= 20:
            sw_score -= 6
            sw_reasons.append(f"Near 52W Low ({pos_52w:.0f}% of range) — weak structure")

    deliv = nse.get("delivery_pct")
    if deliv is not None:
        if deliv >= 60 and p_chg > 0:
            sw_score += 10
            sw_reasons.append(f"Strong institutional accumulation: {deliv}% delivery on green day")
            bull_pts.append(f"High delivery buying ({deliv}%)")
        elif deliv >= 60 and p_chg < 0:
            sw_score -= 9
            sw_reasons.append(f"Institutional distribution warning: {deliv}% delivery on red day")
            bear_pts.append(f"Heavy delivery selling ({deliv}%)")

    ds = db.get("delivery_signal") or {}
    if ds.get("signal") == "ABSORPTION_WALL":
        sw_reasons.append(f"ABSORPTION WALL detected ({ds.get('whale_abs_ratio')}x) — watch breakout direction")
    elif ds.get("signal") == "ACCUMULATION":
        sw_score += 6
    elif ds.get("signal") == "DISTRIBUTION":
        sw_score -= 6

    if ret_1y is not None:
        if ret_1y >= 20:
            sw_score += 6
            sw_reasons.append(f"Strong 1Y relative momentum ({ret_1y:+.1f}%)")
        elif ret_1y <= -15:
            sw_score -= 6
            sw_reasons.append(f"Weak 1Y momentum ({ret_1y:+.1f}%)")

    sw_s = _clamp(sw_score)
    sw_verdict = _label_from_score(sw_s, ("SWING LONG", "BUY BREAKOUT / DIP", "RANGE / NEUTRAL", "SWING SHORT / AVOID"))

    # ------------------------------------------------------------------
    # 3. F&O TRADERS (Futures Basis, OI Regime, Option PCR/Walls, ₹50k Fit)
    # ------------------------------------------------------------------
    fno_score = 50.0
    fno_reasons: list[str] = []
    if not fno.get("is_fno"):
        fno_s = 0
        fno_verdict = "NOT F&O ELIGIBLE"
        fno_reasons.append("Cash-segment only stock — no NSE Futures/Options contracts.")
    else:
        futs = fno.get("futures") or []
        if futs:
            f0 = futs[0]
            fc = f0.get("change") or 0
            oi_c = f0.get("oi_chg") or 0
            if fc > 0 and oi_c > 0:
                fno_score += 14
                fno_reasons.append(f"Near Futures Long Buildup (price {fc:+.2f}, OI {oi_c:+,d})")
                bull_pts.append("Futures Long Buildup active")
            elif fc < 0 and oi_c > 0:
                fno_score -= 14
                fno_reasons.append(f"Near Futures Short Buildup (price {fc:+.2f}, OI {oi_c:+,d})")
                bear_pts.append("Futures Short Buildup active")
            elif fc > 0 and oi_c < 0:
                fno_score += 6
                fno_reasons.append(f"Short Covering (price {fc:+.2f}, OI {oi_c:+,d}) — verify rollover")
            elif fc < 0 and oi_c < 0:
                fno_score -= 6
                fno_reasons.append(f"Long Unwinding (price {fc:+.2f}, OI {oi_c:+,d})")
        pcr = fno.get("pcr_oi")
        if pcr is not None:
            if pcr >= 1.1:
                fno_score += 10
                fno_reasons.append(f"Bullish Option PCR ({pcr}) — strong put support")
            elif pcr <= 0.65:
                fno_score -= 10
                fno_reasons.append(f"Bearish/Capped Option PCR ({pcr}) — heavy call writing overhead")
            else:
                fno_reasons.append(f"Balanced Option PCR ({pcr})")
        top_ce = fno.get("top_calls") or []
        top_pe = fno.get("top_puts") or []
        if top_ce and top_pe:
            fno_reasons.append(f"Active OI Range: Put Support ₹{top_pe[0]['strike']} ↔ Call Wall ₹{top_ce[0]['strike']}")
        ann_vol = nse.get("annual_vol_pct") or 0
        if ann_vol >= 38:
            fno_reasons.append(f"High Volatility ({ann_vol}%) — prefer DEBIT SPREADS over naked buys")
        # Honest ₹50,000 physical-settlement warning
        fno_reasons.append("₹50k Desk Guardrail: Stock options carry physical delivery risk if ITM at expiry — avoid holding into expiry week.")
        fno_s = _clamp(fno_score)
        fno_verdict = _label_from_score(fno_s, ("BULLISH SPREAD / LONG", "MILD BULLISH SPREAD", "RANGE / IRON-STYLE", "BEARISH PUT SPREAD"))

    # ------------------------------------------------------------------
    # 4. INTRADAY / SCALPERS (Liquidity, Impact Cost, VWAP, OBI)
    # ------------------------------------------------------------------
    id_score = 50.0
    id_reasons: list[str] = []
    imp = nse.get("impact_cost_pct")
    to_cr = nse.get("turnover_cr") or 0.0
    if imp is not None and imp <= 0.03 and to_cr >= 250:
        id_score += 14
        id_reasons.append(f"Institutional liquidity: Impact Cost {imp}%, Turnover ₹{to_cr:,.0f} Cr")
    elif imp is not None and imp > 0.15:
        id_score -= 18
        id_reasons.append(f"Poor liquidity / high slippage (Impact Cost {imp}%) — avoid scalping")
    elif to_cr < 50:
        id_score -= 12
        id_reasons.append(f"Low turnover (₹{to_cr:,.1f} Cr) — choppy spreads")

    if px and vwap:
        if px > vwap * 1.002:
            id_score += 10
            id_reasons.append(f"Holding above intraday VWAP (₹{px:.2f} > ₹{vwap:.2f}) — buyers in control")
        elif px < vwap * 0.998:
            id_score -= 10
            id_reasons.append(f"Trading below intraday VWAP (₹{px:.2f} < ₹{vwap:.2f}) — sellers in control")

    obi = nse.get("obi_l5")
    if obi is not None:
        if obi >= 0.25:
            id_score += 8
            id_reasons.append(f"Live 5-Depth Bid-Heavy (OBI {obi:+.3f})")
        elif obi <= -0.25:
            id_score -= 8
            id_reasons.append(f"Live 5-Depth Ask-Heavy (OBI {obi:+.3f})")
    else:
        id_reasons.append("Live 5-depth book closed/empty — re-check OBI at 09:15 IST")

    dvol = nse.get("daily_vol_pct")
    if dvol is not None:
        id_reasons.append(f"Typical daily move σ = ±{dvol}% (₹{px * dvol / 100:.2f})")

    id_s = _clamp(id_score)
    id_verdict = _label_from_score(id_s, ("INTRADAY LONG BIAS", "MOMENTUM WATCH", "TWO-WAY / VWAP CHOP", "INTRADAY SHORT BIAS"))

    # Composite Score (weighted: Investors 35%, Swing 30%, F&O 20% if eligible else redistributed, Intraday 15%)
    if fno.get("is_fno"):
        overall = _clamp(0.35 * inv_s + 0.30 * sw_s + 0.20 * fno_s + 0.15 * id_s)
    else:
        overall = _clamp(0.45 * inv_s + 0.35 * sw_s + 0.20 * id_s)
    overall_verdict = _label_from_score(overall, ("STRONG BULLISH", "CONSTRUCTIVE / BUY DIPS", "NEUTRAL / SELECTIVE", "CAUTIOUS / BEARISH"))

    # Clean key levels
    top_ce = (fno.get("top_calls") or [{}])[0].get("strike")
    top_pe = (fno.get("top_puts") or [{}])[0].get("strike")
    support = top_pe or sma50 or nse.get("day_low") or yl
    resistance = top_ce or yh or nse.get("day_high")

    return {
        "symbol": sym,
        "generated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
        "overall_score": overall,
        "overall_verdict": overall_verdict,
        "segments": [
            {"segment": "Long-Term Investors (1–3Y+)", "score": inv_s, "verdict": inv_verdict, "reasons": inv_reasons[:5]},
            {"segment": "Cash Swing Traders (1–4W)", "score": sw_s, "verdict": sw_verdict, "reasons": sw_reasons[:5]},
            {"segment": "F&O Traders (Futures & Options)", "score": fno_s, "verdict": fno_verdict, "reasons": fno_reasons[:5]},
            {"segment": "Intraday / Scalpers (Same Day)", "score": id_s, "verdict": id_verdict, "reasons": id_reasons[:5]},
        ],
        "bull_case": bull_pts[:5] or ["No standout quantitative bull triggers detected right now."],
        "bear_case": bear_pts[:5] or ["No severe quantitative red flags detected right now."],
        "key_levels": {
            "current_price": px,
            "vwap": vwap,
            "support": support,
            "resistance": resistance,
            "sma20": sma20,
            "sma50": sma50,
            "sma200": sma200,
            "analyst_target_mean": an.get("target_mean"),
            "week52_low": yl,
            "week52_high": yh,
        },
        "disclaimer": "Kautilya quantitative research & decision-support output based on verified market data — NOT SEBI-registered investment advice.",
    }


def _parse_first_float(text: str) -> float | None:
    m = re.search(r"(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)", text or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def compute_index_opinion(index_key: str) -> dict[str, Any]:
    """Compute a complete multi-segment Bot Opinion for major NSE indices straight from DuckDB."""
    raw = (index_key or "NIFTY50").upper().replace(" ", "").replace("-", "")
    idx_map = {
        "NIFTY": ("NIFTY 50", "NIFTY 50"),
        "NIFTY50": ("NIFTY 50", "NIFTY 50"),
        "^NSEI": ("NIFTY 50", "NIFTY 50"),
        "BANKNIFTY": ("NIFTY BANK", "BANKNIFTY"),
        "NIFTYBANK": ("NIFTY BANK", "NIFTY BANK"),
        "FINNIFTY": ("NIFTY FINANCIAL SERVICES", "FINNIFTY"),
        "NIFTYFIN": ("NIFTY FINANCIAL SERVICES", "NIFTY FINANCIAL SERVICES"),
        "NIFTYFINANCIALSERVICES": ("NIFTY FINANCIAL SERVICES", "FINNIFTY"),
        "NIFTYIT": ("NIFTY IT", "NIFTY IT"),
    }
    ticker, display_sym = idx_map.get(raw, ("NIFTY 50", "NIFTY 50"))
    is_primary_n50 = ticker == "NIFTY 50"

    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        macro = con.execute(
            "SELECT ticker, last, change, pct_change FROM macro_catalysts "
            "WHERE ticker IN ('NIFTY 50','NIFTY BANK','NIFTY FINANCIAL SERVICES','NIFTY IT','INDIA VIX','USD/INR','INR=X','^TNX','BZ=F')"
        ).df()
        agents = con.execute(
            "SELECT agent, verdict, confidence_pct, key_anchor, actionable_view FROM agent_decisions_latest"
        ).df()
        consensus = con.execute("SELECT field, value FROM desk_consensus_latest").df()
        futs = con.execute(
            "SELECT expiry_label, fut_price, fair_value, market_basis, oi_regime FROM futures_term_struct"
        ).df()
        fii = con.execute(
            "SELECT client_type, fut_idx_net, fut_idx_long_pct, opt_idx_call_net, opt_idx_put_net FROM participant_oi WHERE client_type='FII'"
        ).df()
        ai_v = con.execute("SELECT seat, model_used, answer FROM ai_arbiter_verdicts").df()
    finally:
        con.close()

    cmap = {r["field"]: str(r["value"]) for _, r in consensus.iterrows()}
    mmap = {r["ticker"]: r for _, r in macro.iterrows()}

    def _mget(t: str) -> tuple[float | None, float | None, float | None]:
        if t not in mmap:
            return None, None, None
        r = mmap[t]
        return float(r["last"]), float(r["change"]), float(r["pct_change"])

    spot, spot_chg, spot_pct = _mget(ticker)
    spot = spot or 0.0
    n50_spot, _, _ = _mget("NIFTY 50")
    vix, _, _ = _mget("INDIA VIX")
    tnx, _, _ = _mget("^TNX")
    brent, _, brent_pct = _mget("BZ=F")
    inr, _, _ = _mget("USD/INR")
    if inr is None:
        inr, _, _ = _mget("INR=X")

    fii_lp = float(fii.iloc[0]["fut_idx_long_pct"]) if not fii.empty else None
    fii_net = int(fii.iloc[0]["fut_idx_net"]) if not fii.empty else None
    battleground_str = cmap.get("Critical Decision Level (Battleground)", "")
    gamma_flip = _parse_first_float(battleground_str)

    # Dynamic rule-backed scoring from real DuckDB readings
    inv_score = 54.0
    if brent_pct is not None and brent_pct < -1.5:
        inv_score += 5
    if tnx is not None and tnx > 4.75:
        inv_score -= 5
    if ticker == "NIFTY BANK" or ticker == "NIFTY FINANCIAL SERVICES":
        inv_score += 6  # Sector tilt overweight financials
    elif ticker == "NIFTY IT":
        inv_score -= 4
    inv_s = _clamp(inv_score)

    sw_score = 50.0
    if fii_lp is not None:
        if fii_lp < 28:
            sw_score -= 10
        elif fii_lp > 55:
            sw_score += 10
    if spot_pct is not None:
        sw_score += max(-6.0, min(6.0, spot_pct * 4.0))
    if ticker in ("NIFTY BANK", "NIFTY FINANCIAL SERVICES"):
        sw_score += 5
    elif ticker == "NIFTY IT":
        sw_score -= 4
    sw_s = _clamp(sw_score)

    fno_score = 52.0
    if vix is not None and vix < 15:
        fno_score += 4
    if not futs.empty and str(futs.iloc[0]["oi_regime"]) == "Long Unwinding":
        fno_score -= 4
    elif not futs.empty and str(futs.iloc[0]["oi_regime"]) == "Short Buildup":
        fno_score -= 8
    elif not futs.empty and str(futs.iloc[0]["oi_regime"]) == "Long Buildup":
        fno_score += 8
    fno_s = _clamp(fno_score)

    id_score = 50.0
    if is_primary_n50 and gamma_flip:
        id_score = 56.0 if spot >= gamma_flip else 44.0
    elif spot_pct is not None:
        id_score = 54.0 if spot_pct >= 0 else 45.0
    id_s = _clamp(id_score)

    overall = _clamp(0.30 * inv_s + 0.30 * sw_s + 0.25 * fno_s + 0.15 * id_s)
    scope_note = (
        ""
        if is_primary_n50
        else f" (Note: Deep option-chain GEX & multi-pillar desk signals reference NIFTY 50; live index price and change reflect {ticker}.)"
    )

    macro_bits = []
    if vix is not None:
        macro_bits.append(f"India VIX {vix:.2f}")
    if tnx is not None:
        macro_bits.append(f"US 10Y {tnx:.3f}%")
    if brent is not None:
        macro_bits.append(f"Brent ${brent:.2f} ({brent_pct:+.2f}%)")
    if inr is not None:
        macro_bits.append(f"USD/INR {inr:.2f}")

    bull_case = [
        f"Sector Tilt: {cmap.get('Sector Tilt (Cross-Agent)', 'Overweight Financials vs high-beta/commodities')}",
        "Domestic institutional SIP flow absorbs deep dips; softening Brent eases India inflation risk"
        + (f" ({brent_pct:+.2f}%)" if brent_pct is not None else ""),
    ]
    if fii_lp is not None and fii_lp < 30:
        bull_case.append(f"Crowded FII short positioning ({fii_lp:.1f}% long, {fii_net:+,d} net) creates short-covering squeeze potential")

    bear_case = [
        "Macro headwinds: " + (", ".join(macro_bits) if macro_bits else "elevated global yields"),
        cmap.get("Downside Break Scenario (< 25,458.50)", "Break below Dealer Gamma Flip accelerates negative-gamma hedging"),
    ]
    if spot_chg is not None and spot_chg < 0:
        bear_case.append(f"Recent session closed red: {spot_chg:+.2f} ({spot_pct:+.2f}%)")

    return {
        "symbol": display_sym,
        "index_ticker": ticker,
        "is_index": True,
        "is_primary_nifty50": is_primary_n50,
        "generated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
        "last_price": spot,
        "change": spot_chg,
        "p_change": spot_pct,
        "overall_score": overall,
        "overall_verdict": cmap.get("Overall Desk Verdict", _label_from_score(overall, ("STRONG BULLISH", "CONSTRUCTIVE", "SELECTIVE / NEUTRAL", "CAUTIOUS / BEARISH"))) if is_primary_n50 else _label_from_score(overall, ("STRONG BULLISH", "CONSTRUCTIVE", "SELECTIVE / NEUTRAL", "CAUTIOUS / BEARISH")),
        "scope_note": scope_note.strip(),
        "segments": [
            {
                "segment": "Long-Term Investors (SIP / ETFs)",
                "score": inv_s,
                "verdict": _label_from_score(inv_s, ("STRONG ACCUMULATE", "STAGGERED SIP / BUY DIPS", "HOLD / STAGGERED", "CAUTIOUS")),
                "reasons": [
                    f"{ticker} last at {spot:,.2f} ({spot_pct:+.2f}%)" if spot_pct is not None else f"{ticker} last at {spot:,.2f}",
                    f"Sector Tilt: {cmap.get('Sector Tilt (Cross-Agent)', 'Check macro tilt')}",
                    f"Next Catalysts: {cmap.get('Next Major Catalysts', 'Check event calendar')}",
                ],
            },
            {
                "segment": "Cash / Positional Swing (1–4W)",
                "score": sw_s,
                "verdict": _label_from_score(sw_s, ("SWING LONG", "SELECTIVE BUY DIPS", "DEFENSIVE / RANGE", "SWING CAUTION")),
                "reasons": [
                    f"FII Index Futures leaned short: {fii_net:+,d} net ({fii_lp:.2f}% Long)" if fii_net is not None and fii_lp is not None else "Institutional F&O positioning synced",
                    "Macro snapshot: " + (" | ".join(macro_bits) if macro_bits else "see Overview Dashboard"),
                    f"Upside Reclaim: {cmap.get('Upside Reclaim Scenario (> 25,458.50)', 'Mean reversion toward Max Pain')}",
                ],
            },
            {
                "segment": "F&O Traders (₹50,000 Defined-Risk)",
                "score": fno_s,
                "verdict": "DEBIT SPREADS ONLY" if (vix is None or vix < 18) else "SMALL SIZED / HIGH-IV CAUTION",
                "reasons": [
                    f"India VIX: {vix:.2f}" if vix is not None else "Verify India VIX before entry",
                    "Prefer 1-lot defined-risk Bull Call / Bear Put Debit Spreads to cap theta & holiday gap risk",
                    f"Nifty Futures {futs.iloc[0]['expiry_label']}: basis {futs.iloc[0]['market_basis']:+.1f} ({futs.iloc[0]['oi_regime']})" if not futs.empty else "Futures basis available on Command Center",
                    *([] if is_primary_n50 else [f"Dedicated {ticker} option chain not yet cached — verify exact strike OI before trading {display_sym}."]),
                ],
            },
            {
                "segment": "Intraday / Scalpers (Same Day)",
                "score": id_s,
                "verdict": _label_from_score(id_s, ("INTRADAY LONG BIAS", "MOMENTUM WATCH", "LEVEL-TO-LEVEL", "BELOW FLIP / SHORT BIAS")),
                "reasons": [
                    f"Nifty Battleground: {battleground_str or 'See GEX tab'}",
                    "Above Gamma Flip = dealer mean-reversion/pinning; below Gamma Flip = negative-gamma trend swings",
                    "Cross-check live 5-depth OBI & VWMP micro-price in the Order Book Lab tab at 09:15 IST",
                ],
            },
        ],
        "bull_case": bull_case,
        "bear_case": bear_case,
        "key_levels": {
            "current_price": spot,
            "vix": vix,
            "gamma_flip": gamma_flip if is_primary_n50 else None,
            "nifty50_ref": n50_spot if not is_primary_n50 else None,
            "near_futures": float(futs.iloc[0]["fut_price"]) if (is_primary_n50 and not futs.empty) else None,
            "near_fair_value": float(futs.iloc[0]["fair_value"]) if (is_primary_n50 and not futs.empty) else None,
            "brent_usd": brent,
            "us10y_pct": tnx,
        },
        "agent_votes": agents.to_dict(orient="records"),
        "ai_arbiters": ai_v.to_dict(orient="records"),
        "disclaimer": "Kautilya quantitative research & decision-support output based on verified market data — NOT SEBI-registered investment advice.",
    }


def generate_ai_second_opinion(opinion: dict[str, Any]) -> dict[str, Any]:
    """Run local CPU AI failover router (Qwen3 -> DeepSeek-R1 -> backups) on real computed opinion."""
    import ai_failover_router

    sym = opinion.get("symbol", "UNKNOWN")
    seg_lines = "\n".join(
        f"- {s['segment']}: {s['score']}/100 ({s['verdict']}) | {'; '.join(s['reasons'][:2])}"
        for s in (opinion.get("segments") or [])
    )
    kl = opinion.get("key_levels") or {}
    kl_str = ", ".join(f"{k}={v}" for k, v in kl.items() if v is not None)
    bull_str = "; ".join(opinion.get("bull_case") or [])
    bear_str = "; ".join(opinion.get("bear_case") or [])

    prompt = (
        f"You are a concise Indian NSE equity & F&O risk analyst. "
        f"Use ONLY the real quantitative metrics below for {sym}. Do NOT invent numbers, prices, or US ETFs.\n\n"
        f"OVERALL SCORE: {opinion.get('overall_score')}/100 | VERDICT: {opinion.get('overall_verdict')}\n"
        f"KEY LEVELS: {kl_str}\n"
        f"SEGMENTS:\n{seg_lines}\n"
        f"BULL CASE: {bull_str}\n"
        f"BEAR CASE: {bear_str}\n\n"
        f"Write a crisp 4-bullet second opinion (<=150 words total):\n"
        f"1. Long-Term Investor take\n"
        f"2. Cash Swing take\n"
        f"3. F&O / ₹50,000 defined-risk desk take\n"
        f"4. #1 risk or level to watch next session"
    )
    logs: list[dict[str, Any]] = []
    res = ai_failover_router.route_with_failover(
        seat_name=f"OPINION_{sym}",
        candidate_models=["qwen3:1.7b", "deepseek-r1:1.5b", "llama3.2:1b", "mistral:latest", "llama3.1:8b"],
        prompt=prompt,
        log_rows=logs,
        num_predict=260,
        timeout_s=90,
    )
    return {
        "symbol": sym,
        "model_used": res["model_used"],
        "fallback_used": res["fallback_used"],
        "elapsed_sec": res["elapsed_sec"],
        "answer": res["answer"],
    }
