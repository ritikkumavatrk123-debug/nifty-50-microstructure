"""Run Layers 3, 4, and 5 microstructure pipeline on live NSE & Nifty Indices data.

Outputs:
- data/microstructure/point_contributions.csv
- data/microstructure/futures_term_structure.csv
- data/microstructure/option_chain_greeks.csv
- data/microstructure/microstructure_summary.json
- microstructure_dashboard.html
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
from pathlib import Path
from typing import Any

import pandas as pd

import fetch_microstructure
from microstructure_engine import (
    analyze_futures_term_structure,
    analyze_option_chain,
    compute_intraday_point_contributions,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MICRO_DIR = DATA_DIR / "microstructure"


def run_pipeline(r_rate: float = 0.065, lot_size: int = 65, skip_fetch: bool = False) -> dict[str, Any]:
    if skip_fetch and (MICRO_DIR / "latest_raw_bundle.json").exists():
        bundle = json.loads((MICRO_DIR / "latest_raw_bundle.json").read_text(encoding="utf-8"))
    else:
        bundle = fetch_microstructure.fetch_all()

    master = json.loads((DATA_DIR / "nifty50_master.json").read_text(encoding="utf-8"))
    daily = bundle["daily_snapshot"]
    spot_close = daily["close"]
    pts_chg = daily["points_change"]
    prev_close = round(spot_close - pts_chg, 2)
    div_yield = daily["div_yield_pct"] / 100.0
    as_of_date = dt.datetime.strptime(daily["index_date"], "%d-%m-%Y").date()

    # ------------------------------------------------------------------
    # Layer 3: Exact Intraday Point Contribution & Sector Velocity
    # ------------------------------------------------------------------
    layer3 = compute_intraday_point_contributions(
        constituents=master["constituents"],
        index_prev_close=prev_close,
        index_actual_change=pts_chg,
    )
    pd.DataFrame(layer3["constituents"]).to_csv(MICRO_DIR / "point_contributions.csv", index=False)

    # ------------------------------------------------------------------
    # Layer 4: Futures Term Structure, Basis, Roll Yield & OI Regime
    # ------------------------------------------------------------------
    fut_rows: list[dict[str, Any]] = []
    labels = ["Near (T1)", "Next (T2)", "Far (T3)"]
    extra_map = bundle.get("derivatives_extra_by_id", {})
    for idx, f in enumerate(bundle["futures_raw"]["data"]):
        exp_date = dt.datetime.strptime(f["expiryDate"], "%d-%b-%Y").date()
        dte = max(0, (exp_date - as_of_date).days)
        extra = extra_map.get(f["identifier"], {})
        oi = float(f["openInterest"])
        oi_chg = extra.get("changeinOpenInterest")
        prev_oi = (oi - float(oi_chg)) if oi_chg is not None else None
        prev_fut = float(f["lastPrice"]) - float(f["change"])
        fut_rows.append(
            {
                "expiry_label": f"{labels[idx] if idx < 3 else f'T{idx+1}'} · {f['expiryDate']}",
                "identifier": f["identifier"],
                "expiry_date": f["expiryDate"],
                "dte": dte,
                "fut_price": float(f["lastPrice"]),
                "prev_fut_price": round(prev_fut, 2),
                "volume": int(f.get("volume") or 0),
                "oi": oi,
                "prev_oi": prev_oi,
            }
        )

    fut_df = analyze_futures_term_structure(
        spot_price=spot_close,
        r_rate=r_rate,
        div_yield=div_yield,
        contracts_df=pd.DataFrame(fut_rows),
    )
    fut_df.to_csv(MICRO_DIR / "futures_term_structure.csv", index=False)
    fut_records = json.loads(fut_df.to_json(orient="records"))
    near_fut_price = float(fut_df.iloc[0]["fut_price"])

    # ------------------------------------------------------------------
    # Layer 5: Option Chain Microstructure, 1st/2nd Greeks, Dealer GEX
    # ------------------------------------------------------------------
    layer5 = analyze_option_chain(
        option_chain_json=bundle["option_chain"],
        spot_price=spot_close,
        expiry_date_str=bundle["nearest_expiry"],
        as_of_date=as_of_date,
        r_rate=r_rate,
        div_yield=div_yield,
        lot_size=lot_size,
        futures_price=near_fut_price,
        window_pts=1200.0,
    )
    pd.DataFrame(layer5["strikes"]).to_csv(MICRO_DIR / "option_chain_greeks.csv", index=False)

    summary = {
        "generated_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "daily_snapshot": daily,
        "parameters": {
            "risk_free_rate_pct": round(r_rate * 100.0, 2),
            "dividend_yield_pct": daily["div_yield_pct"],
            "lot_size": lot_size,
            "nearest_expiry": bundle["nearest_expiry"],
            "next_expiry": bundle["next_expiry"],
        },
        "layer_3_point_contribution": layer3,
        "layer_4_futures_term_structure": fut_records,
        "layer_5_options_greeks_gex": layer5,
        "most_active_calls": bundle.get("most_active_calls", []),
        "most_active_puts": bundle.get("most_active_puts", []),
    }
    (MICRO_DIR / "microstructure_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    write_dashboard_html(summary)

    print("\n=== LAYER 3: EXACT POINT CONTRIBUTION ===")
    print(f"I0={prev_close:.2f} -> Close={spot_close:.2f} | Actual={pts_chg:+.2f} pts | Sum(Points_i)={layer3['total_implied_points']:+.2f} pts (res={layer3['residual_pts']:+.2f})")
    print(f"Top 6={layer3['top6_contribution_pts']:+.2f} pts | Top 10={layer3['top10_contribution_pts']:+.2f} pts | Rest 40={layer3['rest40_contribution_pts']:+.2f} pts")
    print(f"Weighted Breadth: {layer3['breadth_by_weight_pct']['advancing_weight_pct']}% adv / {layer3['breadth_by_weight_pct']['declining_weight_pct']}% dec")

    print("\n=== LAYER 4: FUTURES TERM STRUCTURE ===")
    for row in fut_records:
        print(f"  {row['expiry_label']} (DTE={row['dte']}): F={row['fut_price']:.2f} | Fair={row['fair_value']:.2f} | Basis={row['market_basis']:+.2f} | Mispr={row['mispricing']:+.2f} | RollAnn={row['ann_roll_yield_pct']} | Regime={row['oi_regime']}")

    print("\n=== LAYER 5: OPTIONS GREEKS & DEALER GEX ===")
    print(f"Expiry={layer5['expiry_date']} (DTE={layer5['dte_days']}) | Spot={spot_close:.2f} | NearFut={near_fut_price:.2f} | SynFwd={layer5['synthetic_forward_atm']:.2f}")
    print(f"PCR(OI)={layer5['pcr_oi']} | MaxPain={layer5['max_pain']} | ATM Straddle={layer5['atm_straddle_pts']} pts (±{layer5['atm_straddle_pct']}%) | ATM Clean IV={layer5['atm_iv_clean_pct']}%")
    print(f"25Δ Risk Reversal (C-P)={layer5['risk_reversal_25d']}% (25ΔC={layer5['iv_25d_call']}%, 25ΔP={layer5['iv_25d_put']}%) | Butterfly={layer5['butterfly_25d']}%")
    print(f"Call Wall={layer5['call_wall_strike']} (OI {layer5['call_wall_oi']:.0f}) | Put Wall={layer5['put_wall_strike']} (OI {layer5['put_wall_oi']:.0f})")
    print(f"Net GEX=₹{layer5['total_net_gex_cr']:+,.2f} Cr | Gamma Flip={layer5['gamma_flip_level']} | Pin Zone={layer5['highest_pos_gex_pin']} (₹{layer5['highest_pos_gex_cr']:+,.2f} Cr)")
    print(f"Regime: {layer5['gamma_regime']}")
    return summary


def write_dashboard_html(summary: dict[str, Any]) -> None:
    embedded = json.dumps(summary, separators=(",", ":"))
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Nifty 50 Microstructure Research Dashboard (Layers 3, 4 &amp; 5)</title>
<style>
  :root {{
    --bg: #0b1020; --panel: #121a2f; --panel-2: #17213a; --border: #253252;
    --text: #e8eefc; --muted: #93a3c7; --accent: #60a5fa;
    --green: #4ade80; --green-bg: rgba(22,163,74,0.2);
    --red: #f87171; --red-bg: rgba(220,38,38,0.2);
    --amber: #fbbf24; --amber-bg: rgba(245,158,11,0.16);
    --purple: #c084fc;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif; background: var(--bg); color: var(--text); line-height: 1.45; }}
  .wrap {{ max-width: 1460px; margin: 0 auto; padding: 20px; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px; border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 16px; }}
  h1 {{ margin: 0; font-size: 1.48rem; letter-spacing: -0.02em; }}
  h2 {{ margin: 0 0 10px; font-size: 1.05rem; }}
  h3 {{ margin: 12px 0 8px; font-size: 0.94rem; color: var(--muted); }}
  .sub {{ color: var(--muted); font-size: 0.84rem; }}
  .pill {{ background: var(--panel); border: 1px solid var(--border); border-radius: 999px; padding: 4px 11px; font-size: 0.77rem; color: var(--muted); }}
  .pill strong {{ color: var(--text); }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 11px; margin-bottom: 16px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 11px; padding: 12px 14px; }}
  .kpi .lbl {{ color: var(--muted); font-size: 0.73rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  .kpi .val {{ font-size: 1.32rem; font-weight: 700; margin-top: 3px; }}
  .kpi .note {{ color: var(--muted); font-size: 0.74rem; margin-top: 2px; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }}
  .tab {{ background: var(--panel); color: var(--muted); border: 1px solid var(--border); padding: 8px 14px; border-radius: 8px; cursor: pointer; font-weight: 600; font-size: 0.85rem; }}
  .tab.active {{ background: var(--accent); color: #081226; border-color: var(--accent); }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 16px; }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 16px; }}
  .table-wrap {{ overflow-x: auto; max-height: 560px; overflow-y: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.8rem; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
  th {{ color: var(--muted); position: sticky; top: 0; background: var(--panel); z-index: 2; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  tr.atm td {{ background: rgba(96,165,250,0.12); font-weight: 600; }}
  .pos {{ color: var(--green); }} .neg {{ color: var(--red); }} .warn {{ color: var(--amber); }}
  .regime-banner {{ padding: 11px 15px; border-radius: 10px; font-weight: 600; margin-bottom: 14px; font-size: 0.9rem; }}
  .regime-pos {{ background: var(--green-bg); border: 1px solid rgba(74,222,128,0.35); color: #bbf7d0; }}
  .regime-neg {{ background: var(--red-bg); border: 1px solid rgba(248,113,113,0.35); color: #fecaca; }}
  .hidden {{ display: none; }}
  svg {{ width: 100%; height: auto; display: block; background: var(--panel-2); border: 1px solid var(--border); border-radius: 10px; }}
  .badge {{ display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 0.7rem; font-weight: 600; background: var(--panel-2); border: 1px solid var(--border); color: var(--muted); }}
  .badge.bull {{ background: var(--green-bg); color: var(--green); border-color: rgba(74,222,128,0.35); }}
  .badge.bear {{ background: var(--red-bg); color: var(--red); border-color: rgba(248,113,113,0.35); }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Nifty 50 Microstructure Research Platform</h1>
      <div class="sub">Layer 3 (Point Contribution &amp; Sector Velocity) · Layer 4 (Spot ↔ Futures Basis) · Layer 5 (Option Chain, 1st/2nd Greeks &amp; GEX)</div>
    </div>
    <div style="display:flex;flex-wrap:wrap;gap:7px;" id="metaPills"></div>
  </header>

  <div id="regimeBanner"></div>
  <div class="kpis" id="topKpis"></div>

  <div class="tabs">
    <button class="tab active" data-tab="overview">Overview &amp; GEX Profile</button>
    <button class="tab" data-tab="l3">Layer 3 · Point Contribution</button>
    <button class="tab" data-tab="l4">Layer 4 · Futures Term Structure</button>
    <button class="tab" data-tab="l5">Layer 5 · Option Chain, Greeks &amp; Skew</button>
  </div>

  <section id="tab-overview" class="card">
    <div class="grid-2">
      <div>
        <h2>Dealer Net GEX by Strike (₹ Cr per 1% move)</h2>
        <div id="gexChart"></div>
      </div>
      <div>
        <h2>Clean Forward IV Smile / Skew (%)</h2>
        <div id="ivChart"></div>
      </div>
    </div>
    <div class="grid-2" style="margin-top:16px;">
      <div>
        <h2>Open Interest Walls (Call vs Put OI)</h2>
        <div id="oiChart"></div>
      </div>
      <div>
        <h2>Most Active Contracts (NSE Live)</h2>
        <div class="table-wrap"><table id="mostActiveTable"></table></div>
      </div>
    </div>
  </section>

  <section id="tab-l3" class="card hidden">
    <h2>Layer 3 · Sector Contribution Velocity &amp; Exact Index Points</h2>
    <div class="sub" id="l3Note" style="margin-bottom:10px;"></div>
    <div class="grid-2" style="margin-bottom:16px;">
      <div class="table-wrap"><table id="secPtsTable"></table></div>
      <div id="secBarChart"></div>
    </div>
    <h3>All 50 Constituents (Pointsᵢ,ₜ = I₀ × Wᵢ,₀ × (Pᵢ,ₜ − Pᵢ,₀) / Pᵢ,₀)</h3>
    <div class="table-wrap"><table id="pts50Table"></table></div>
  </section>

  <section id="tab-l4" class="card hidden">
    <h2>Layer 4 · Spot ↔ Futures Term Structure, Basis &amp; Roll Yield</h2>
    <div class="sub" id="l4Note" style="margin-bottom:12px;"></div>
    <div class="table-wrap"><table id="futTable"></table></div>
    <div style="margin-top:14px;" class="sub">
      <strong>Fair Value (Linear):</strong> F<sub>fair</sub> = S × (1 + (r − q) × T) &nbsp;|&nbsp;
      <strong>Continuous:</strong> S × e<sup>(r − q)T</sup> &nbsp;|&nbsp;
      <strong>Roll Yield (Ann.):</strong> ((F₁ − F₂) / F₁) × (365 / (DTE₂ − DTE₁)) × 100
    </div>
  </section>

  <section id="tab-l5" class="card hidden">
    <h2>Layer 5 · Option Chain, Put-Call Parity, 1st/2nd-Order Greeks &amp; GEX</h2>
    <div class="sub" id="l5Note" style="margin-bottom:12px;"></div>
    <div class="table-wrap"><table id="optTable"></table></div>
  </section>
</div>

<script>
const S = {embedded};
const D = S.daily_snapshot, P = S.parameters, L3 = S.layer_3_point_contribution, L4 = S.layer_4_futures_term_structure, L5 = S.layer_5_options_greeks_gex;
const fmt = (n, d=2) => n == null || isNaN(n) ? '—' : Number(n).toLocaleString('en-IN', {{minimumFractionDigits:d, maximumFractionDigits:d}});
const sfmt = (n, d=2) => n == null || isNaN(n) ? '—' : (n > 0 ? '+' : '') + Number(n).toFixed(d);

document.getElementById('metaPills').innerHTML = `
  <span class="pill">Date: <strong>${{D.index_date}}</strong></span>
  <span class="pill">Expiry: <strong>${{L5.expiry_date}} (${{L5.dte_days}} DTE)</strong></span>
  <span class="pill">r = <strong>${{P.risk_free_rate_pct}}%</strong> · q = <strong>${{P.dividend_yield_pct}}%</strong></span>
  <span class="pill">Lot = <strong>${{P.lot_size}}</strong></span>
`;

const isPosG = L5.total_net_gex_cr >= 0;
document.getElementById('regimeBanner').innerHTML = `
  <div class="regime-banner ${{isPosG ? 'regime-pos' : 'regime-neg'}}">
    ${{L5.gamma_regime}} &nbsp;·&nbsp; Net GEX: ₹${{sfmt(L5.total_net_gex_cr, 2)}} Cr &nbsp;·&nbsp;
    Gamma Flip: ${{fmt(L5.gamma_flip_level)}} &nbsp;·&nbsp;
    Call Wall: ${{fmt(L5.call_wall_strike,0)}} &nbsp;·&nbsp; Put Wall: ${{fmt(L5.put_wall_strike,0)}} &nbsp;·&nbsp; Max Pain: ${{fmt(L5.max_pain,0)}}
  </div>
`;

document.getElementById('topKpis').innerHTML = `
  <div class="kpi"><div class="lbl">Nifty 50 Spot</div><div class="val">${{fmt(D.close)}}</div><div class="note">${{sfmt(D.points_change)}} pts (${{sfmt(D.pct_change)}}%) · TO ₹${{fmt(D.turnover_cr,0)}} Cr</div></div>
  <div class="kpi"><div class="lbl">Syn Forward / Near Fut</div><div class="val">${{fmt(L5.synthetic_forward_atm)}}</div><div class="note">Near Fut: ${{fmt(L5.futures_price)}} (diff ${{sfmt(L5.synthetic_forward_atm - L5.futures_price)}})</div></div>
  <div class="kpi"><div class="lbl">ATM Straddle Implied</div><div class="val">±${{fmt(L5.atm_straddle_pts)}} pts</div><div class="note">±${{fmt(L5.atm_straddle_pct)}}% · ATM IV: ${{fmt(L5.atm_iv_clean_pct)}}%</div></div>
  <div class="kpi"><div class="lbl">25Δ Risk Reversal</div><div class="val ${{L5.risk_reversal_25d < 0 ? 'neg' : 'pos'}}">${{sfmt(L5.risk_reversal_25d)}}%</div><div class="note">25ΔC: ${{fmt(L5.iv_25d_call)}}% · 25ΔP: ${{fmt(L5.iv_25d_put)}}%</div></div>
  <div class="kpi"><div class="lbl">PCR (OI) / Max Pain</div><div class="val">${{fmt(L5.pcr_oi, 3)}}</div><div class="note">Max Pain: ${{fmt(L5.max_pain, 0)}}</div></div>
  <div class="kpi"><div class="lbl">Pin Zone (Max +GEX)</div><div class="val">${{fmt(L5.highest_pos_gex_pin,0)}}</div><div class="note">₹${{sfmt(L5.highest_pos_gex_cr, 2)}} Cr GEX</div></div>
`;

// Focus strikes for charts: spot +- 650 pts
const chartRows = L5.strikes.filter(r => Math.abs(r.strike - D.close) <= 650);

// SVG GEX Bar Chart
(function() {{
  const W = 620, H = 260, pad = 42;
  const maxAbs = Math.max(...chartRows.map(r => Math.abs(r.net_gex_cr)), 1);
  const bw = (W - 2*pad) / chartRows.length;
  const midY = H / 2;
  let bars = chartRows.map((r, i) => {{
    const x = pad + i * bw + 1;
    const h = (Math.abs(r.net_gex_cr) / maxAbs) * (H/2 - 26);
    const y = r.net_gex_cr >= 0 ? midY - h : midY;
    const col = r.net_gex_cr >= 0 ? '#4ade80' : '#f87171';
    const lbl = i % 3 === 0 ? `<text x="${{x+bw/2}}" y="${{H-8}}" fill="#93a3c7" font-size="9" text-anchor="middle">${{r.strike}}</text>` : '';
    return `<rect x="${{x}}" y="${{y}}" width="${{Math.max(2, bw-2)}}" height="${{h}}" fill="${{col}}" opacity="0.82"><title>${{r.strike}}: ₹${{sfmt(r.net_gex_cr,2)}} Cr</title></rect>${{lbl}}`;
  }}).join('');
  // Spot vertical line
  const minK = chartRows[0].strike, maxK = chartRows[chartRows.length-1].strike;
  const spotX = pad + ((D.close - minK) / (maxK - minK)) * (W - 2*pad);
  const flipLine = L5.gamma_flip_level && L5.gamma_flip_level >= minK && L5.gamma_flip_level <= maxK
    ? `<line x1="${{pad + ((L5.gamma_flip_level-minK)/(maxK-minK))*(W-2*pad)}}" y1="18" x2="${{pad + ((L5.gamma_flip_level-minK)/(maxK-minK))*(W-2*pad)}}" y2="${{H-22}}" stroke="#fbbf24" stroke-dasharray="4,3" stroke-width="1.5"/>` : '';
  document.getElementById('gexChart').innerHTML = `<svg viewBox="0 0 ${{W}} ${{H}}">
    <line x1="${{pad}}" y1="${{midY}}" x2="${{W-pad}}" y2="${{midY}}" stroke="#334155" stroke-width="1"/>
    ${{bars}}
    <line x1="${{spotX}}" y1="18" x2="${{spotX}}" y2="${{H-22}}" stroke="#60a5fa" stroke-width="1.8"/>
    <text x="${{spotX}}" y="13" fill="#60a5fa" font-size="10" text-anchor="middle">Spot ${{fmt(D.close,0)}}</text>
    ${{flipLine}}
    <text x="${{W-pad}}" y="13" fill="#fbbf24" font-size="10" text-anchor="end">Flip: ${{fmt(L5.gamma_flip_level,0)}}</text>
  </svg>`;
}})();

// SVG IV Smile / Skew Chart
(function() {{
  const W = 620, H = 260, pad = 44;
  const ivPts = chartRows.filter(r => (r.ce_iv_clean || r.pe_iv_clean));
  const vals = ivPts.flatMap(r => [r.ce_iv_clean, r.pe_iv_clean]).filter(v => v != null && v > 0 && v < 60);
  const minV = Math.max(0, Math.min(...vals) - 1), maxV = Math.max(...vals) + 1;
  const minK = ivPts[0].strike, maxK = ivPts[ivPts.length-1].strike;
  const sx = k => pad + ((k - minK)/(maxK - minK))*(W - 2*pad);
  const sy = v => H - 28 - ((v - minV)/(maxV - minV))*(H - 52);
  const pathFor = key => ivPts.filter(r => r[key] != null && r[key] < 60).map((r,i) => `${{i===0?'M':'L'}}${{sx(r.strike).toFixed(1)}},${{sy(r[key]).toFixed(1)}}`).join(' ');
  const ticks = [minV, (minV+maxV)/2, maxV].map(v => `<text x="${{pad-6}}" y="${{sy(v)+3}}" fill="#93a3c7" font-size="9" text-anchor="end">${{v.toFixed(1)}}%</text>`).join('');
  document.getElementById('ivChart').innerHTML = `<svg viewBox="0 0 ${{W}} ${{H}}">
    ${{ticks}}
    <line x1="${{sx(D.close)}}" y1="20" x2="${{sx(D.close)}}" y2="${{H-28}}" stroke="#60a5fa" stroke-dasharray="3,3"/>
    <path d="${{pathFor('ce_iv_clean')}}" fill="none" stroke="#4ade80" stroke-width="2.2"/>
    <path d="${{pathFor('pe_iv_clean')}}" fill="none" stroke="#f87171" stroke-width="2.2"/>
    <text x="${{pad+8}}" y="16" fill="#4ade80" font-size="10">● Call Clean IV</text>
    <text x="${{pad+115}}" y="16" fill="#f87171" font-size="10">● Put Clean IV</text>
    <text x="${{W-pad}}" y="16" fill="#93a3c7" font-size="10" text-anchor="end">25Δ RR: ${{sfmt(L5.risk_reversal_25d)}}%</text>
    <text x="${{sx(minK)}}" y="${{H-8}}" fill="#93a3c7" font-size="9">${{minK}}</text>
    <text x="${{sx(D.close)}}" y="${{H-8}}" fill="#60a5fa" font-size="9" text-anchor="middle">${{fmt(D.close,0)}}</text>
    <text x="${{sx(maxK)}}" y="${{H-8}}" fill="#93a3c7" font-size="9" text-anchor="end">${{maxK}}</text>
  </svg>`;
}})();

// SVG OI Walls Chart
(function() {{
  const W = 620, H = 260, pad = 42;
  const maxOI = Math.max(...chartRows.map(r => Math.max(r.ce_oi, r.pe_oi)), 1);
  const bw = (W - 2*pad) / chartRows.length;
  const bars = chartRows.map((r, i) => {{
    const x = pad + i * bw;
    const ch = (r.ce_oi / maxOI) * (H - 54);
    const ph = (r.pe_oi / maxOI) * (H - 54);
    const lbl = i % 3 === 0 ? `<text x="${{x+bw/2}}" y="${{H-8}}" fill="#93a3c7" font-size="9" text-anchor="middle">${{r.strike}}</text>` : '';
    return `<rect x="${{x+1}}" y="${{H-28-ph}}" width="${{Math.max(1.5, bw/2-1)}}" height="${{ph}}" fill="#4ade80" opacity="0.82"><title>${{r.strike}} PE OI: ${{r.pe_oi}}</title></rect>
            <rect x="${{x+bw/2}}" y="${{H-28-ch}}" width="${{Math.max(1.5, bw/2-1)}}" height="${{ch}}" fill="#f87171" opacity="0.82"><title>${{r.strike}} CE OI: ${{r.ce_oi}}</title></rect>${{lbl}}`;
  }}).join('');
  document.getElementById('oiChart').innerHTML = `<svg viewBox="0 0 ${{W}} ${{H}}">
    ${{bars}}
    <text x="${{pad+8}}" y="16" fill="#4ade80" font-size="10">■ Put OI (Support)</text>
    <text x="${{pad+130}}" y="16" fill="#f87171" font-size="10">■ Call OI (Resistance)</text>
  </svg>`;
}})();

// Most Active table
document.getElementById('mostActiveTable').innerHTML = `
  <thead><tr><th>Type</th><th>Contract</th><th class="num">LTP</th><th class="num">Chg</th><th class="num">% Chg</th></tr></thead>
  <tbody>
    ${{S.most_active_calls.map(c => `<tr><td><span class="badge bear">CALL</span></td><td>${{c.contract}}</td><td class="num">${{fmt(c.lastPrice)}}</td><td class="num ${{c.change>=0?'pos':'neg'}}">${{sfmt(c.change)}}</td><td class="num ${{c.perChange>=0?'pos':'neg'}}">${{sfmt(c.perChange)}}%</td></tr>`).join('')}}
    ${{S.most_active_puts.map(p => `<tr><td><span class="badge bull">PUT</span></td><td>${{p.contract}}</td><td class="num">${{fmt(p.lastPrice)}}</td><td class="num ${{p.change>=0?'pos':'neg'}}">${{sfmt(p.change)}}</td><td class="num ${{p.perChange>=0?'pos':'neg'}}">${{sfmt(p.perChange)}}%</td></tr>`).join('')}}
  </tbody>
`;

// Layer 3
document.getElementById('l3Note').textContent = `I₀ = ${{fmt(L3.index_prev_close_I0)}} · Actual Move = ${{sfmt(L3.actual_index_change_pts)}} pts · Σ Points = ${{sfmt(L3.total_implied_points)}} pts (residual ${{sfmt(L3.residual_pts)}} pts) · Top 6 = ${{sfmt(L3.top6_contribution_pts)}} pts · Top 10 = ${{sfmt(L3.top10_contribution_pts)}} pts · Rest 40 = ${{sfmt(L3.rest40_contribution_pts)}} pts · Weighted Breadth = ${{L3.breadth_by_weight_pct.advancing_weight_pct}}% adv / ${{L3.breadth_by_weight_pct.declining_weight_pct}}% dec`;
document.getElementById('secPtsTable').innerHTML = `
  <thead><tr><th>Official Industry</th><th class="num">#</th><th class="num">Wt %</th><th class="num">Ret %</th><th class="num">Pts</th><th class="num">Pts / 1% Wt</th></tr></thead>
  <tbody>${{L3.sectors.map(x => `<tr><td><strong>${{x.industry}}</strong></td><td class="num">${{x.stock_count}}</td><td class="num">${{fmt(x.weight_pct)}}%</td><td class="num ${{x.weighted_return_pct>=0?'pos':'neg'}}">${{sfmt(x.weighted_return_pct,2)}}%</td><td class="num ${{x.point_contribution>=0?'pos':'neg'}}"><strong>${{sfmt(x.point_contribution)}}</strong></td><td class="num">${{sfmt(x.pts_per_1pct_weight,2)}}</td></tr>`).join('')}}</tbody>
`;
(function() {{
  const maxAbs = Math.max(...L3.sectors.map(x => Math.abs(x.point_contribution)), 1);
  document.getElementById('secBarChart').innerHTML = L3.sectors.map(x => `
    <div style="display:grid;grid-template-columns:180px 1fr 64px;gap:8px;align-items:center;margin-bottom:5px;font-size:0.78rem;">
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${{x.industry}}</span>
      <div style="background:var(--panel-2);height:14px;border-radius:3px;position:relative;">
        <div style="position:absolute;top:0;height:14px;border-radius:3px;background:${{x.point_contribution>=0?'#4ade80':'#f87171'}};${{x.point_contribution>=0?'left:50%':'right:50%'}};width:${{Math.abs(x.point_contribution)/maxAbs*50}}%"></div>
      </div>
      <span class="${{x.point_contribution>=0?'pos':'neg'}}" style="text-align:right;font-variant-numeric:tabular-nums;">${{sfmt(x.point_contribution)}}</span>
    </div>
  `).join('');
}})();
document.getElementById('pts50Table').innerHTML = `
  <thead><tr><th>#</th><th>Symbol</th><th>Sector</th><th class="num">Wt %</th><th class="num">P₀ (₹)</th><th class="num">Pₜ (₹)</th><th class="num">% Chg</th><th class="num">Index Pts</th><th class="num">TO (₹ Cr)</th></tr></thead>
  <tbody>${{L3.constituents.slice().sort((a,b)=>b.point_contribution-a.point_contribution).map(r => `
    <tr><td class="num">${{r.rank}}</td><td><strong>${{r.symbol}}</strong></td><td style="color:var(--muted)">${{r.industry}}</td><td class="num">${{fmt(r.weight_pct)}}%</td><td class="num">${{fmt(r.prev_close_p0)}}</td><td class="num">${{fmt(r.ltp_pt)}}</td><td class="num ${{r.pct_change>=0?'pos':'neg'}}">${{sfmt(r.pct_change,2)}}%</td><td class="num ${{r.point_contribution>=0?'pos':'neg'}}"><strong>${{sfmt(r.point_contribution,2)}}</strong></td><td class="num">${{fmt(r.traded_value_cr,0)}}</td></tr>
  `).join('')}}</tbody>
`;

// Layer 4
document.getElementById('l4Note').textContent = `Spot = ${{fmt(D.close)}} · r = ${{P.risk_free_rate_pct}}% (configurable 91-day T-Bill / Repo proxy) · q = ${{P.dividend_yield_pct}}% (live from ind_close_all_${{D.date_tag}}.csv) · Note: NSE liveEquity-derivatives returns EOD OI snapshot without previous-day OI; ΔOI will classify automatically when daily snapshots accumulate or via broker feed.`;
document.getElementById('futTable').innerHTML = `
  <thead><tr>
    <th>Contract</th><th class="num">DTE</th><th class="num">Fut LTP</th><th class="num">Fair (Lin)</th><th class="num">Fair (Cont)</th>
    <th class="num">Basis (pts)</th><th class="num">Implied Carry %</th><th class="num">Mispricing (pts)</th>
    <th class="num">Cal Spread</th><th class="num">Ann Roll Yield</th><th class="num">OI (Lots)</th><th>Valuation / OI Regime</th>
  </tr></thead>
  <tbody>${{L4.map(r => `
    <tr>
      <td><strong>${{r.expiry_label}}</strong></td>
      <td class="num">${{r.dte}}</td>
      <td class="num"><strong>${{fmt(r.fut_price)}}</strong></td>
      <td class="num">${{fmt(r.fair_value)}}</td>
      <td class="num">${{fmt(r.fair_value_cont)}}</td>
      <td class="num ${{r.market_basis>=0?'pos':'neg'}}">${{sfmt(r.market_basis)}}</td>
      <td class="num">${{fmt(r.implied_carry_ann_pct)}}%</td>
      <td class="num ${{r.mispricing>=0?'pos':'neg'}}"><strong>${{sfmt(r.mispricing)}}</strong></td>
      <td class="num">${{sfmt(r.calendar_spread_pts)}}</td>
      <td class="num">${{r.ann_roll_yield_pct != null ? sfmt(r.ann_roll_yield_pct)+'%' : '—'}}</td>
      <td class="num">${{fmt(r.oi,0)}}</td>
      <td><span class="badge ${{r.mispricing<0?'bull':'warn'}}">${{r.valuation_flag}}</span></td>
    </tr>
  `).join('')}}</tbody>
`;

// Layer 5 full chain table
document.getElementById('l5Note').textContent = `Expiry: ${{L5.expiry_date}} (${{L5.dte_days}} DTE) · Clean Forward IV anchored to Put-Call Parity ATM Synthetic Forward = ${{fmt(L5.synthetic_forward_atm)}} (implied carry ${{fmt(L5.implied_carry_ann_pct)}}% ann.) so Call & Put IV smiles reconcile without NSE's static-rate skew artifact. Showing strikes within ±800 pts of Spot.`;
const tblStrikes = L5.strikes.filter(r => Math.abs(r.strike - D.close) <= 800);
document.getElementById('optTable').innerHTML = `
  <thead><tr>
    <th class="num">CE OI</th><th class="num">CE ΔOI</th><th class="num">CE IV%</th><th class="num">CE Δ</th><th class="num">CE LTP</th>
    <th class="num">Strike</th>
    <th class="num">PE LTP</th><th class="num">PE Δ</th><th class="num">PE IV%</th><th class="num">PE ΔOI</th><th class="num">PE OI</th>
    <th class="num">Γ (x10⁴)</th><th class="num">Vanna</th><th class="num">Charm</th><th class="num">Net GEX (Cr)</th><th class="num">Syn Fwd</th>
  </tr></thead>
  <tbody>${{tblStrikes.map(r => `
    <tr class="${{r.strike===L5.atm_strike?'atm':''}}">
      <td class="num">${{fmt(r.ce_oi,0)}}</td>
      <td class="num ${{r.ce_oi_chg>=0?'pos':'neg'}}">${{sfmt(r.ce_oi_chg,0)}}</td>
      <td class="num">${{fmt(r.ce_iv_clean)}}</td>
      <td class="num">${{fmt(r.ce_delta,3)}}</td>
      <td class="num"><strong>${{fmt(r.ce_ltp)}}</strong></td>
      <td class="num"><strong>${{fmt(r.strike,0)}}</strong></td>
      <td class="num"><strong>${{fmt(r.pe_ltp)}}</strong></td>
      <td class="num">${{fmt(r.pe_delta,3)}}</td>
      <td class="num">${{fmt(r.pe_iv_clean)}}</td>
      <td class="num ${{r.pe_oi_chg>=0?'pos':'neg'}}">${{sfmt(r.pe_oi_chg,0)}}</td>
      <td class="num">${{fmt(r.pe_oi,0)}}</td>
      <td class="num">${{(r.ce_gamma*10000).toFixed(2)}}</td>
      <td class="num">${{r.ce_vanna.toFixed(4)}}</td>
      <td class="num">${{r.ce_charm.toFixed(4)}}</td>
      <td class="num ${{r.net_gex_cr>=0?'pos':'neg'}}"><strong>${{sfmt(r.net_gex_cr)}}</strong></td>
      <td class="num">${{fmt(r.syn_fwd_parity)}}</td>
    </tr>
  `).join('')}}</tbody>
`;

document.querySelectorAll('.tab[data-tab]').forEach(btn => {{
  btn.onclick = () => {{
    document.querySelectorAll('.tab[data-tab]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const t = 'tab-' + btn.dataset.tab;
    document.querySelectorAll('section[id^="tab-"]').forEach(sec => sec.classList.toggle('hidden', sec.id !== t));
  }};
}});
</script>
</body>
</html>
"""
    (BASE_DIR / "microstructure_dashboard.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Nifty 50 Layers 3, 4 & 5 microstructure pipeline.")
    parser.add_argument("--r-rate", type=float, default=0.065, help="Annual risk-free rate (default 0.065 = 6.5%)")
    parser.add_argument("--lot-size", type=int, default=65, help="Nifty 50 F&O lot size (default 65)")
    parser.add_argument("--skip-fetch", action="store_true", help="Reuse latest_raw_bundle.json")
    args = parser.parse_args()
    run_pipeline(r_rate=args.r_rate, lot_size=args.lot_size, skip_fetch=args.skip_fetch)
