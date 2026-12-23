"""Build reconciled Nifty 50 master dataset, CSV, markdown report, and HTML heatmap."""

from __future__ import annotations

import csv
import datetime as dt
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"

FACTSHEET_NAME_TO_SYMBOL = {
    "HDFC Bank Ltd.": "HDFCBANK",
    "ICICI Bank Ltd.": "ICICIBANK",
    "Reliance Industries Ltd.": "RELIANCE",
    "Bharti Airtel Ltd.": "BHARTIARTL",
    "Larsen & Toubro Ltd.": "LT",
    "State Bank of India": "SBIN",
    "Infosys Ltd.": "INFY",
    "Axis Bank Ltd.": "AXISBANK",
    "Kotak Mahindra Bank Ltd.": "KOTAKBANK",
    "Mahindra & Mahindra Ltd.": "M&M",
}


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def to_float(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def build_all() -> dict[str, Any]:
    heatmaps_summary = load_json(DATA_DIR / "heatmaps_summary.json")
    factsheet = load_json(DATA_DIR / "factsheet_parsed.json")
    stockmojo = load_json(DATA_DIR / "stockmojo_weights.json")

    # Load official constituent metadata (Company Name, Industry, ISIN)
    industry_aliases = {
        "Oil Gas & Consumable Fuels": "Oil, Gas & Consumable Fuels",
    }
    meta_by_symbol: dict[str, dict[str, str]] = {}
    with (DATA_DIR / "ind_nifty50list.csv").open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            sym = row["Symbol"].strip()
            ind = row["Industry"].strip()
            meta_by_symbol[sym] = {
                "company_name": row["Company Name"].strip(),
                "industry": industry_aliases.get(ind, ind),
                "series": row["Series"].strip(),
                "isin": row["ISIN Code"].strip(),
            }

    # Load all raw heatmaps
    heatmaps_data: dict[str, list[dict[str, Any]]] = {}
    symbol_memberships: dict[str, list[str]] = defaultdict(list)
    for idx in heatmaps_summary["indices"]:
        key = idx["key"]
        rows = load_json(RAW_DIR / f"{key}.json")
        heatmaps_data[key] = rows
        if key != "nifty_50":
            for r in rows:
                symbol_memberships[r["symbol"]].append(key)

    nifty50_quotes = {r["symbol"]: r for r in heatmaps_data["nifty_50"]}
    factsheet_top10 = {
        FACTSHEET_NAME_TO_SYMBOL.get(c["name"], c["name"]): c["weight_pct"]
        for c in factsheet["top_constituents"]
    }
    factsheet_sector_weights = {s["sector"]: s["weight_pct"] for s in factsheet["sectors"]}

    # Normalize StockMojo raw weights so they sum to exact 100.00%
    raw_sum = sum(c["raw_weight_pct"] for c in stockmojo["constituents"])
    constituents: list[dict[str, Any]] = []
    for c in stockmojo["constituents"]:
        sym = c["symbol"]
        q = nifty50_quotes.get(sym, {})
        meta = meta_by_symbol.get(sym, {})
        raw_wt = c["raw_weight_pct"]
        norm_wt = raw_wt * 100.0 / raw_sum
        p_change = to_float(q.get("pChange"))
        last_price = to_float(q.get("lastPrice"))
        change = to_float(q.get("change"))
        weighted_impact_pct = norm_wt * p_change / 100.0
        fs_wt = factsheet_top10.get(sym)

        rank = c["rank"]
        if rank <= 10:
            tier_4 = "Top Heavyweights (1-10)"
        elif rank <= 20:
            tier_4 = "Core Large-Caps (11-20)"
        elif rank <= 35:
            tier_4 = "Mid-Tier Constituents (21-35)"
        else:
            tier_4 = "Smaller Constituents (36-50)"

        if rank <= 4:
            ff_tier = "Heavyweights (1-4)"
        elif rank <= 14:
            ff_tier = "Upper-Mid Tier (5-14)"
        elif rank <= 30:
            ff_tier = "Core Mid-Weight Tier (15-30)"
        else:
            ff_tier = "Tail Constituents (31-50)"

        constituents.append(
            {
                "rank": rank,
                "symbol": sym,
                "company_name": meta.get("company_name", sym),
                "industry": meta.get("industry", "Unknown"),
                "isin": meta.get("isin", ""),
                "raw_weight_pct": round(raw_wt, 2),
                "weight_pct": round(norm_wt, 4),
                "factsheet_weight_pct": fs_wt,
                "weight_delta_vs_factsheet": round(raw_wt - fs_wt, 2) if fs_wt is not None else None,
                "last_price": last_price,
                "change": change,
                "p_change": p_change,
                "weighted_impact_pct": round(weighted_impact_pct, 4),
                "open_high_low": {
                    "high": to_float(q.get("high")),
                    "low": to_float(q.get("low")),
                    "vwap": to_float(q.get("VWAP")),
                },
                "volume": int(to_float(q.get("totalTradedVolume"))),
                "traded_value_rs": round(to_float(q.get("quantityTraded")), 2),
                "last_updated": q.get("lastUpdatedTime"),
                "tier_4": tier_4,
                "ff_tier": ff_tier,
                "sector_index_memberships": symbol_memberships.get(sym, []),
            }
        )

    # Check exact symbols in nifty_50 vs stockmojo
    n50_syms = set(nifty50_quotes.keys())
    sm_syms = {c["symbol"] for c in constituents}
    csv_syms = set(meta_by_symbol.keys())
    assert n50_syms == sm_syms, f"NSE vs StockMojo mismatch: {n50_syms ^ sm_syms}"
    assert n50_syms == csv_syms, f"NSE vs CSV mismatch: {n50_syms ^ csv_syms}"
    unknown = [r["symbol"] for r in constituents if r["industry"] == "Unknown"]
    assert not unknown, f"Unknown industries for: {unknown}"

    # Sector reconciliation
    sector_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in constituents:
        sector_buckets[row["industry"]].append(row)

    sectors_reconciled: list[dict[str, Any]] = []
    for industry, rows in sector_buckets.items():
        raw_sec = round(sum(r["raw_weight_pct"] for r in rows), 2)
        norm_sec = round(sum(r["weight_pct"] for r in rows), 4)
        fs_sec = factsheet_sector_weights.get(industry)
        w_impact = round(sum(r["weighted_impact_pct"] for r in rows), 4)
        avg_move = round(sum(r["weight_pct"] * r["p_change"] for r in rows) / sum(r["weight_pct"] for r in rows), 3)
        sectors_reconciled.append(
            {
                "industry": industry,
                "stock_count": len(rows),
                "symbols": [r["symbol"] for r in rows],
                "raw_weight_pct": raw_sec,
                "weight_pct": norm_sec,
                "factsheet_weight_pct": fs_sec,
                "delta_vs_factsheet": round(raw_sec - fs_sec, 2) if fs_sec is not None else None,
                "sector_weighted_p_change": avg_move,
                "index_impact_pct": w_impact,
            }
        )
    sectors_reconciled.sort(key=lambda s: s["weight_pct"], reverse=True)

    # Heatmap overlap analysis
    overlap_analysis: list[dict[str, Any]] = []
    for idx in heatmaps_summary["indices"]:
        syms = set(idx["symbols"])
        in_n50 = sorted(syms & n50_syms)
        outside_n50 = sorted(syms - n50_syms)
        in_n50_weight = round(sum(r["weight_pct"] for r in constituents if r["symbol"] in in_n50), 2)
        avg_pchange = (
            round(sum(to_float(x.get("pChange")) for x in heatmaps_data[idx["key"]]) / len(heatmaps_data[idx["key"]]), 2)
            if heatmaps_data[idx["key"]]
            else 0.0
        )
        overlap_analysis.append(
            {
                "key": idx["key"],
                "label": idx["label"],
                "user_note": idx["user_note"],
                "requested": idx["requested"],
                "total_symbols": len(syms),
                "in_nifty50_count": len(in_n50),
                "in_nifty50_symbols": in_n50,
                "in_nifty50_combined_weight_pct": in_n50_weight,
                "outside_nifty50_count": len(outside_n50),
                "avg_p_change": avg_pchange,
                "last_updated": idx["last_updated"],
            }
        )

    # Tier summaries
    def tier_summary(field: str, order: list[str]) -> list[dict[str, Any]]:
        out = []
        for label in order:
            grp = [r for r in constituents if r[field] == label]
            weights = [r["raw_weight_pct"] for r in grp]
            out.append(
                {
                    "tier": label,
                    "count": len(grp),
                    "raw_weight_sum_pct": round(sum(weights), 2),
                    "normalized_weight_sum_pct": round(sum(r["weight_pct"] for r in grp), 2),
                    "min_weight_pct": min(weights) if weights else 0,
                    "max_weight_pct": max(weights) if weights else 0,
                    "top_stocks": [f"{r['symbol']} ({r['raw_weight_pct']:.2f}%)" for r in grp[:3]],
                }
            )
        return out

    tiers_4 = tier_summary(
        "tier_4",
        [
            "Top Heavyweights (1-10)",
            "Core Large-Caps (11-20)",
            "Mid-Tier Constituents (21-35)",
            "Smaller Constituents (36-50)",
        ],
    )
    ff_tiers = tier_summary(
        "ff_tier",
        [
            "Heavyweights (1-4)",
            "Upper-Mid Tier (5-14)",
            "Core Mid-Weight Tier (15-30)",
            "Tail Constituents (31-50)",
        ],
    )

    top6_syms = {"HDFCBANK", "ICICIBANK", "RELIANCE", "BHARTIARTL", "LT", "SBIN"}
    top6_daily = round(sum(r["raw_weight_pct"] for r in constituents if r["symbol"] in top6_syms), 2)
    top6_factsheet = round(sum(factsheet_top10[s] for s in top6_syms if s in factsheet_top10), 2)

    implied_index_move_pct = round(sum(r["weighted_impact_pct"] for r in constituents), 3)
    advancers = sum(1 for r in constituents if r["p_change"] > 0)
    decliners = sum(1 for r in constituents if r["p_change"] < 0)
    unchanged = sum(1 for r in constituents if r["p_change"] == 0)

    master = {
        "generated_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "sources": {
            "nse_heatmap_last_updated": heatmaps_summary["indices"][0]["last_updated"],
            "stockmojo_as_of": stockmojo["as_of_date"],
            "factsheet_as_on": factsheet["as_on_date_detected"],
            "factsheet_url": factsheet["source_url"],
            "factsheet_sha256": factsheet["sha256"],
            "factsheet_http_last_modified": factsheet["http_last_modified"],
        },
        "reconciliation_checks": {
            "nse_vs_stockmojo_match": n50_syms == sm_syms,
            "nse_vs_csv_match": n50_syms == csv_syms,
            "raw_weight_sum_pct": round(raw_sum, 4),
            "normalized_weight_sum_pct": round(sum(r["weight_pct"] for r in constituents), 4),
            "factsheet_sector_sum_pct": factsheet["sector_sum_pct"],
            "factsheet_top10_sum_pct": factsheet["top_constituents_sum_pct"],
            "top6_daily_raw_pct": top6_daily,
            "top6_factsheet_pct": top6_factsheet,
            "lt_daily_pct": next(r["raw_weight_pct"] for r in constituents if r["symbol"] == "LT"),
            "lt_factsheet_pct": factsheet_top10.get("LT"),
            "ntpc_plus_powergrid_daily_pct": round(
                sum(r["raw_weight_pct"] for r in constituents if r["symbol"] in {"NTPC", "POWERGRID"}), 2
            ),
            "ntpc_plus_powergrid_factsheet_pct": factsheet_sector_weights.get("Power"),
            "bel_daily_pct": next(r["raw_weight_pct"] for r in constituents if r["symbol"] == "BEL"),
            "bel_factsheet_pct": factsheet_sector_weights.get("Capital Goods"),
            "bhartiartl_daily_pct": next(r["raw_weight_pct"] for r in constituents if r["symbol"] == "BHARTIARTL"),
            "bhartiartl_factsheet_pct": factsheet_sector_weights.get("Telecommunication"),
        },
        "market_breadth": {
            "advancers": advancers,
            "decliners": decliners,
            "unchanged": unchanged,
            "implied_weighted_index_move_pct": implied_index_move_pct,
        },
        "tiers_4": tiers_4,
        "ff_tiers": ff_tiers,
        "sectors": sectors_reconciled,
        "heatmap_overlap": overlap_analysis,
        "constituents": constituents,
        "heatmaps_raw": heatmaps_data,
    }

    (DATA_DIR / "nifty50_master.json").write_text(json.dumps(master, indent=2), encoding="utf-8")

    # Write flat CSV for Excel/PowerBI/Python workflows
    csv_path = DATA_DIR / "nifty50_master.csv"
    fieldnames = [
        "rank",
        "symbol",
        "company_name",
        "industry",
        "isin",
        "raw_weight_pct",
        "weight_pct",
        "factsheet_weight_pct",
        "weight_delta_vs_factsheet",
        "last_price",
        "change",
        "p_change",
        "weighted_impact_pct",
        "vwap",
        "high",
        "low",
        "volume",
        "traded_value_rs",
        "tier_4",
        "ff_tier",
        "sector_index_memberships",
        "last_updated",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in constituents:
            writer.writerow(
                {
                    **{k: r[k] for k in fieldnames if k not in {"vwap", "high", "low", "sector_index_memberships"}},
                    "vwap": r["open_high_low"]["vwap"],
                    "high": r["open_high_low"]["high"],
                    "low": r["open_high_low"]["low"],
                    "sector_index_memberships": "|".join(r["sector_index_memberships"]),
                }
            )

    # Also write sector reconciliation JSON
    (DATA_DIR / "sector_reconciliation.json").write_text(
        json.dumps(
            {
                "sources": master["sources"],
                "reconciliation_checks": master["reconciliation_checks"],
                "sectors": sectors_reconciled,
                "heatmap_overlap": overlap_analysis,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    write_markdown_report(master)
    write_html_dashboard(master)
    print(
        f"Built master dataset: {len(constituents)} stocks, "
        f"norm_sum={master['reconciliation_checks']['normalized_weight_sum_pct']}%, "
        f"implied_move={implied_index_move_pct:+.3f}%, "
        f"adv/dec={advancers}/{decliners}"
    )
    return master


def write_markdown_report(master: dict[str, Any]) -> None:
    s = master["sources"]
    chk = master["reconciliation_checks"]
    mb = master["market_breadth"]

    lines = [
        "# Nifty 50 Heatmap & Free-Float Weightage Reconciliation",
        "",
        f"- **NSE Heatmap Snapshot:** `{s['nse_heatmap_last_updated']}`",
        f"- **Daily Constituent Weights (StockMojo):** `{s['stockmojo_as_of']}` (raw sum `{chk['raw_weight_sum_pct']}%`, normalized to `{chk['normalized_weight_sum_pct']}%`)",
        f"- **Official Nifty 50 Factsheet (`ind_nifty50.pdf`):** As on `{s['factsheet_as_on']}` (HTTP Last-Modified: `{s['factsheet_http_last_modified']}`)",
        f"- **Market Breadth:** {mb['advancers']} Advancers / {mb['decliners']} Decliners / {mb['unchanged']} Unchanged | **Implied Weighted Move:** `{mb['implied_weighted_index_move_pct']:+.3f}%`",
        "",
        "## Cross-Check of User Figures vs Official Factsheet & Live Weights",
        "",
        "| Metric | User Note | Factsheet (Nov 30, 2026) | Daily Live (23 Dec 2026) |",
        "|---|---:|---:|---:|",
        f"| Top 6 (HDFCBANK, ICICIBANK, RELIANCE, BHARTIARTL, LT, SBIN) | 42.17% | {chk['top6_factsheet_pct']:.2f}% | {chk['top6_daily_raw_pct']:.2f}% |",
        f"| Larsen & Toubro (Construction) | 4.07% | {chk['lt_factsheet_pct']:.2f}% | {chk['lt_daily_pct']:.2f}% |",
        f"| NTPC + Power Grid (Power) | 2.37% | {chk['ntpc_plus_powergrid_factsheet_pct']:.2f}% | {chk['ntpc_plus_powergrid_daily_pct']:.2f}% |",
        f"| Bharat Electronics (Capital Goods) | 1.22% | {chk['bel_factsheet_pct']:.2f}% | {chk['bel_daily_pct']:.2f}% |",
        f"| Bharti Airtel (Telecommunication) | 5.40% | {chk['bhartiartl_factsheet_pct']:.2f}% | {chk['bhartiartl_daily_pct']:.2f}% |",
        "",
        "## Official Sector Representation vs Aggregated Daily Stock Weights",
        "",
        "| Official Industry | # Stocks | Factsheet % | Daily Raw % | Normalized % | Δ vs FS | Weighted Move % | Index Impact % |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sec in master["sectors"]:
        lines.append(
            f"| {sec['industry']} | {sec['stock_count']} | {sec['factsheet_weight_pct']:.2f}% | "
            f"{sec['raw_weight_pct']:.2f}% | {sec['weight_pct']:.2f}% | {sec['delta_vs_factsheet']:+.2f}% | "
            f"{sec['sector_weighted_p_change']:+.2f}% | {sec['index_impact_pct']:+.3f}% |"
        )
    lines.append(
        f"| **Total** | **50** | **{chk['factsheet_sector_sum_pct']:.2f}%** | **{chk['raw_weight_sum_pct']:.2f}%** | "
        f"**{chk['normalized_weight_sum_pct']:.2f}%** | — | — | **{mb['implied_weighted_index_move_pct']:+.3f}%** |"
    )

    lines.extend([
        "",
        "## Requested Heatmap Endpoints Overlap with Nifty 50",
        "",
        "| Index Key | Label | Total Symbols | In Nifty 50 | Combined Nifty 50 Wt | Avg % Move |",
        "|---|---|---:|---:|---:|---:|",
    ])
    for ov in master["heatmap_overlap"]:
        tag = "" if ov["requested"] else " *(extra ref)*"
        lines.append(
            f"| `{ov['key']}` | {ov['label']}{tag} | {ov['total_symbols']} | {ov['in_nifty50_count']} | "
            f"{ov['in_nifty50_combined_weight_pct']:.2f}% | {ov['avg_p_change']:+.2f}% |"
        )

    lines.extend([
        "",
        "## All 50 Nifty 50 Constituents (Reconciled to 100.00%)",
        "",
        "| Rank | Symbol | Official Industry | Raw Wt % | Norm Wt % | FS Nov 30 % | LTP (₹) | % Chg | Impact % |",
        "|---:|---|---|---:|---:|---:|---:|---:|---:|",
    ])
    for r in master["constituents"]:
        fs_s = f"{r['factsheet_weight_pct']:.2f}%" if r["factsheet_weight_pct"] is not None else "—"
        lines.append(
            f"| {r['rank']} | `{r['symbol']}` | {r['industry']} | {r['raw_weight_pct']:.2f}% | "
            f"{r['weight_pct']:.2f}% | {fs_s} | {r['last_price']:.2f} | {r['p_change']:+.2f}% | "
            f"{r['weighted_impact_pct']:+.4f}% |"
        )

    (DATA_DIR / "heatmap_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_html_dashboard(master: dict[str, Any]) -> None:
    # Strip duplicated heatmaps_raw weight bloat only minimally; keep full data embedded
    embedded = json.dumps(master, separators=(",", ":"))
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Nifty 50 Weighted Heatmap &amp; Factsheet Tracker</title>
<style>
  :root {{
    --bg: #0b1020;
    --panel: #121a2f;
    --panel-2: #17213a;
    --border: #253252;
    --text: #e8eefc;
    --muted: #93a3c7;
    --accent: #60a5fa;
    --green: #16a34a;
    --green-soft: rgba(22, 163, 74, 0.22);
    --red: #dc2626;
    --red-soft: rgba(220, 38, 38, 0.22);
    --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }}
  .wrap {{ max-width: 1420px; margin: 0 auto; padding: 20px; }}
  header {{
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 12px;
    border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 18px;
  }}
  h1 {{ margin: 0; font-size: 1.5rem; letter-spacing: -0.02em; }}
  .sub {{ color: var(--muted); font-size: 0.86rem; margin-top: 4px; }}
  .pills {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  .pill {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 999px;
    padding: 5px 11px; font-size: 0.78rem; color: var(--muted);
  }}
  .pill strong {{ color: var(--text); }}
  .kpis {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 12px; margin-bottom: 18px;
  }}
  .kpi {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px;
  }}
  .kpi .lbl {{ color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  .kpi .val {{ font-size: 1.45rem; font-weight: 700; margin-top: 4px; }}
  .kpi .note {{ color: var(--muted); font-size: 0.76rem; margin-top: 2px; }}
  .pos {{ color: #4ade80; }}
  .neg {{ color: #f87171; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; }}
  .tab {{
    background: var(--panel); color: var(--muted); border: 1px solid var(--border);
    padding: 8px 14px; border-radius: 8px; cursor: pointer; font-size: 0.86rem; font-weight: 600;
  }}
  .tab.active {{ background: var(--accent); color: #081226; border-color: var(--accent); }}
  .card {{
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 16px;
  }}
  .card h2 {{ margin: 0 0 12px; font-size: 1.05rem; }}
  .heatmap-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(112px, 1fr));
    gap: 6px;
  }}
  .tile {{
    border-radius: 8px; padding: 9px 10px; border: 1px solid rgba(255,255,255,0.08);
    display: flex; flex-direction: column; justify-content: space-between; min-height: 78px;
    transition: transform 0.12s ease; cursor: default;
  }}
  .tile:hover {{ transform: translateY(-2px); border-color: rgba(255,255,255,0.35); }}
  .tile .sym {{ font-weight: 700; font-size: 0.86rem; }}
  .tile .wt {{ font-size: 0.72rem; opacity: 0.9; }}
  .tile .chg {{ font-size: 0.92rem; font-weight: 700; margin-top: 6px; }}
  .tile .ltp {{ font-size: 0.72rem; opacity: 0.85; }}
  .controls {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; align-items: center; }}
  input, select {{
    background: var(--panel-2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 11px; font-size: 0.86rem;
  }}
  .table-wrap {{ overflow-x: auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.84rem; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
  th {{ color: var(--muted); font-weight: 600; cursor: pointer; user-select: none; position: sticky; top: 0; background: var(--panel); }}
  th:hover {{ color: var(--text); }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  tr:hover td {{ background: rgba(96, 165, 250, 0.06); }}
  .badge {{
    display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 0.7rem; font-weight: 600;
    background: var(--panel-2); border: 1px solid var(--border); color: var(--muted);
  }}
  .badge.in {{ background: var(--green-soft); color: #86efac; border-color: rgba(74,222,128,0.35); }}
  .bar-bg {{ height: 8px; background: var(--panel-2); border-radius: 4px; overflow: hidden; min-width: 110px; }}
  .bar-fill {{ height: 100%; background: var(--accent); }}
  .bar-fill.fs {{ background: var(--amber); }}
  .grid-2 {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px; }}
  .formula {{
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 12px 14px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.82rem; color: #cbd5f5;
  }}
  .hidden {{ display: none; }}
  .note-box {{
    background: rgba(245, 158, 11, 0.1); border: 1px solid rgba(245, 158, 11, 0.35);
    color: #fde68a; border-radius: 10px; padding: 10px 14px; font-size: 0.82rem; margin-bottom: 14px;
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Nifty 50 Weighted Heatmap &amp; Free-Float Reconciliation</h1>
      <div class="sub">Combining NSE India heatmap endpoints, Nifty Indices official CSV &amp; factsheet PDF, and daily 50-stock weights.</div>
    </div>
    <div class="pills" id="metaPills"></div>
  </header>

  <div class="kpis" id="kpis"></div>

  <div class="tabs">
    <button class="tab active" data-tab="heatmap">Weighted Heatmap</button>
    <button class="tab" data-tab="sectors">Sector Reconciliation</button>
    <button class="tab" data-tab="constituents">All 50 Constituents</button>
    <button class="tab" data-tab="sectoral">9 Sectoral Heatmaps</button>
    <button class="tab" data-tab="tiers">Tiers &amp; Free-Float Math</button>
  </div>

  <section id="tab-heatmap" class="card">
    <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
      <h2 style="margin:0;">Nifty 50 Weighted Heatmap (Ordered by Index Weight)</h2>
      <div class="controls" style="margin:0;">
        <select id="hmSectorFilter"><option value="">All 15 Official Sectors</option></select>
        <select id="hmSort">
          <option value="weight">Sort: Weight (Desc)</option>
          <option value="p_change_desc">Sort: Top Gainers</option>
          <option value="p_change_asc">Sort: Top Losers</option>
          <option value="impact_desc">Sort: Highest Index Impact</option>
          <option value="impact_asc">Sort: Lowest Index Impact</option>
        </select>
      </div>
    </div>
    <div class="heatmap-grid" id="weightedGrid"></div>
  </section>

  <section id="tab-sectors" class="card hidden">
    <h2>Official Factsheet Sector Weightage vs Live Aggregated Constituents</h2>
    <div class="note-box">
      <strong>Important API mapping note:</strong> <code>NIFTY MS IT TELCM</code> and <code>NIFTY REITS REALTY</code> contain mid/small IT/telecom and REITs/realty names with <strong>0 overlap</strong> with Nifty 50. In Nifty 50, <strong>Telecommunication (5.40%)</strong> is solely <code>BHARTIARTL</code>, <strong>Construction (4.07%)</strong> is solely <code>LT</code>, <strong>Power (2.37%)</strong> is <code>NTPC + POWERGRID</code>, and <strong>Capital Goods (1.22%)</strong> is solely <code>BEL</code>. <code>NIFTY IT</code> is included as a supplementary reference for the 7.91% IT sector.
    </div>
    <div class="table-wrap"><table id="sectorTable"></table></div>
  </section>

  <section id="tab-constituents" class="card hidden">
    <h2>All 50 Nifty 50 Constituents (Normalized to 100.00%)</h2>
    <div class="controls">
      <input type="text" id="searchBox" placeholder="Filter symbol, company, sector..." />
      <select id="sectorFilter"><option value="">All Sectors</option></select>
      <select id="tierFilter">
        <option value="">All Tiers</option>
        <option value="Top Heavyweights (1-10)">Top Heavyweights (1-10)</option>
        <option value="Core Large-Caps (11-20)">Core Large-Caps (11-20)</option>
        <option value="Mid-Tier Constituents (21-35)">Mid-Tier Constituents (21-35)</option>
        <option value="Smaller Constituents (36-50)">Smaller Constituents (36-50)</option>
      </select>
    </div>
    <div class="table-wrap"><table id="constTable"></table></div>
  </section>

  <section id="tab-sectoral" class="card hidden">
    <div class="controls">
      <label for="idxSelect" style="font-weight:600;">Select NSE Heatmap:</label>
      <select id="idxSelect"></select>
      <span id="idxMeta" class="sub"></span>
    </div>
    <div class="heatmap-grid" id="sectoralGrid" style="margin-bottom:16px;"></div>
    <div class="table-wrap"><table id="overlapTable"></table></div>
  </section>

  <section id="tab-tiers" class="card hidden">
    <div class="grid-2">
      <div>
        <h2>Concentration Tiers (1–10 / 11–20 / 21–35 / 36–50)</h2>
        <div class="table-wrap"><table id="tiers4Table"></table></div>
      </div>
      <div>
        <h2>Free-Float Weightage Tiers (1–4 / 5–14 / 15–30 / 31–50)</h2>
        <div class="table-wrap"><table id="ffTiersTable"></table></div>
      </div>
    </div>
    <div style="margin-top:16px;">
      <h2>Free-Float Market Cap Formula &amp; Interactive Check</h2>
      <div class="formula">
        Full Market Cap = Current Share Price × Total Outstanding Shares<br/>
        Free-Float Market Cap = Full Market Cap × IWF (Investible Weight Factor)<br/>
        Stock Weight (%) = (Stock Free-Float MCap / Sum of all 50 Free-Float MCaps) × 100
      </div>
      <div class="controls" style="margin-top:12px;">
        <input id="calcPrice" type="number" value="1000" step="0.01" placeholder="Share Price" />
        <input id="calcShares" type="number" value="100" step="1" placeholder="Shares (Cr)" />
        <input id="calcIwf" type="number" value="0.50" step="0.01" min="0" max="1" placeholder="IWF (0-1)" />
        <input id="calcTotal" type="number" value="11000000" step="1000" placeholder="Index FF MCap (₹ Cr)" />
        <button class="tab active" id="calcBtn" type="button">Calculate</button>
        <span id="calcOut" style="font-weight:700;"></span>
      </div>
    </div>
  </section>
</div>

<script>
const DATA = {embedded};

function colorForPct(p) {{
  const clamped = Math.max(-4, Math.min(4, p));
  const intensity = 0.18 + Math.abs(clamped) / 4 * 0.62;
  if (p > 0) return `rgba(22, 163, 74, ${{intensity.toFixed(2)}})`;
  if (p < 0) return `rgba(220, 38, 38, ${{intensity.toFixed(2)}})`;
  return 'rgba(100, 116, 139, 0.25)';
}}

function fmt(n, d=2) {{ return n == null ? '—' : Number(n).toFixed(d); }}
function signFmt(n, d=2) {{ return n == null ? '—' : (n > 0 ? '+' : '') + Number(n).toFixed(d); }}

// Header pills & KPIs
const s = DATA.sources, c = DATA.reconciliation_checks, b = DATA.market_breadth;
document.getElementById('metaPills').innerHTML = `
  <span class="pill">NSE Heatmap: <strong>${{s.nse_heatmap_last_updated}}</strong></span>
  <span class="pill">Weights As Of: <strong>${{s.stockmojo_as_of}}</strong></span>
  <span class="pill">Factsheet PDF: <strong>${{s.factsheet_as_on}}</strong></span>
`;

document.getElementById('kpis').innerHTML = `
  <div class="kpi"><div class="lbl">Normalized Weight Sum</div><div class="val">${{fmt(c.normalized_weight_sum_pct)}}%</div><div class="note">Raw sum: ${{fmt(c.raw_weight_sum_pct)}}% (50 stocks)</div></div>
  <div class="kpi"><div class="lbl">Implied Weighted Move</div><div class="val ${{b.implied_weighted_index_move_pct >= 0 ? 'pos' : 'neg'}}">${{signFmt(b.implied_weighted_index_move_pct, 3)}}%</div><div class="note">Σ (weight × pChange)</div></div>
  <div class="kpi"><div class="lbl">Breadth</div><div class="val"><span class="pos">${{b.advancers}}</span> / <span class="neg">${{b.decliners}}</span></div><div class="note">${{b.unchanged}} unchanged</div></div>
  <div class="kpi"><div class="lbl">Top 6 Concentration</div><div class="val">${{fmt(c.top6_daily_raw_pct)}}%</div><div class="note">Factsheet Nov 30: ${{fmt(c.top6_factsheet_pct)}}%</div></div>
  <div class="kpi"><div class="lbl">Top 10 (Factsheet)</div><div class="val">${{fmt(c.factsheet_top10_sum_pct)}}%</div><div class="note">HDFCBANK 11.09% | ICICIBANK 9.99%</div></div>
`;

// Populate sector dropdowns
const sectors = DATA.sectors.map(x => x.industry);
for (const selId of ['hmSectorFilter', 'sectorFilter']) {{
  const sel = document.getElementById(selId);
  sectors.forEach(sec => {{
    const o = document.createElement('option');
    o.value = sec; o.textContent = sec; sel.appendChild(o);
  }});
}}

function renderHeatmap() {{
  const sec = document.getElementById('hmSectorFilter').value;
  const sort = document.getElementById('hmSort').value;
  let rows = [...DATA.constituents];
  if (sec) rows = rows.filter(r => r.industry === sec);
  rows.sort((a, b) => {{
    if (sort === 'p_change_desc') return b.p_change - a.p_change;
    if (sort === 'p_change_asc') return a.p_change - b.p_change;
    if (sort === 'impact_desc') return b.weighted_impact_pct - a.weighted_impact_pct;
    if (sort === 'impact_asc') return a.weighted_impact_pct - b.weighted_impact_pct;
    return b.weight_pct - a.weight_pct;
  }});
  document.getElementById('weightedGrid').innerHTML = rows.map(r => `
    <div class="tile" style="background:${{colorForPct(r.p_change)}}; ${{r.weight_pct >= 5 ? 'grid-column: span 2;' : ''}}"
         title="${{r.company_name}} | Sector: ${{r.industry}} | Norm Wt: ${{fmt(r.weight_pct)}}% | Impact: ${{signFmt(r.weighted_impact_pct, 4)}}%">
      <div style="display:flex;justify-content:space-between;align-items:baseline;gap:4px;">
        <span class="sym">${{r.symbol}}</span>
        <span class="wt">${{fmt(r.raw_weight_pct)}}%</span>
      </div>
      <div class="chg">${{signFmt(r.p_change)}}%</div>
      <div class="ltp">₹${{fmt(r.last_price)}} · ${{signFmt(r.weighted_impact_pct, 3)}}% imp</div>
    </div>
  `).join('');
}}
document.getElementById('hmSectorFilter').addEventListener('change', renderHeatmap);
document.getElementById('hmSort').addEventListener('change', renderHeatmap);
renderHeatmap();

// Sector reconciliation table
document.getElementById('sectorTable').innerHTML = `
  <thead><tr>
    <th>Official Industry</th><th class="num">#</th><th class="num">Factsheet %</th>
    <th class="num">Daily Raw %</th><th class="num">Normalized %</th><th class="num">Δ vs FS</th>
    <th>Comparison</th><th class="num">Sector Move %</th><th class="num">Index Impact %</th><th>Nifty 50 Constituents</th>
  </tr></thead>
  <tbody>
    ${{DATA.sectors.map(s => `
      <tr>
        <td><strong>${{s.industry}}</strong></td>
        <td class="num">${{s.stock_count}}</td>
        <td class="num">${{fmt(s.factsheet_weight_pct)}}%</td>
        <td class="num">${{fmt(s.raw_weight_pct)}}%</td>
        <td class="num"><strong>${{fmt(s.weight_pct)}}%</strong></td>
        <td class="num ${{s.delta_vs_factsheet > 0 ? 'pos' : s.delta_vs_factsheet < 0 ? 'neg' : ''}}">${{signFmt(s.delta_vs_factsheet)}}%</td>
        <td>
          <div class="bar-bg" title="Live ${{fmt(s.weight_pct)}}%"><div class="bar-fill" style="width:${{Math.min(100, s.weight_pct * 2.4)}}%"></div></div>
          <div class="bar-bg" style="margin-top:3px" title="Factsheet ${{fmt(s.factsheet_weight_pct)}}%"><div class="bar-fill fs" style="width:${{Math.min(100, s.factsheet_weight_pct * 2.4)}}%"></div></div>
        </td>
        <td class="num ${{s.sector_weighted_p_change >= 0 ? 'pos' : 'neg'}}">${{signFmt(s.sector_weighted_p_change)}}%</td>
        <td class="num ${{s.index_impact_pct >= 0 ? 'pos' : 'neg'}}">${{signFmt(s.index_impact_pct, 3)}}%</td>
        <td style="white-space:normal;max-width:300px;color:var(--muted);font-size:0.78rem;">${{s.symbols.join(', ')}}</td>
      </tr>
    `).join('')}}
  </tbody>
  <tfoot><tr>
    <td><strong>Total</strong></td><td class="num"><strong>50</strong></td>
    <td class="num"><strong>${{fmt(c.factsheet_sector_sum_pct)}}%</strong></td>
    <td class="num"><strong>${{fmt(c.raw_weight_sum_pct)}}%</strong></td>
    <td class="num"><strong>${{fmt(c.normalized_weight_sum_pct)}}%</strong></td>
    <td class="num">—</td><td></td><td class="num">—</td>
    <td class="num ${{b.implied_weighted_index_move_pct >= 0 ? 'pos' : 'neg'}}"><strong>${{signFmt(b.implied_weighted_index_move_pct, 3)}}%</strong></td><td></td>
  </tr></tfoot>
`;

// Constituents sortable table
let constSortKey = 'rank', constSortAsc = true;
function renderConstTable() {{
  const q = document.getElementById('searchBox').value.trim().toLowerCase();
  const sec = document.getElementById('sectorFilter').value;
  const tier = document.getElementById('tierFilter').value;
  let rows = DATA.constituents.filter(r => {{
    if (sec && r.industry !== sec) return false;
    if (tier && r.tier_4 !== tier) return false;
    if (q && !(r.symbol.toLowerCase().includes(q) || r.company_name.toLowerCase().includes(q) || r.industry.toLowerCase().includes(q))) return false;
    return true;
  }});
  rows.sort((a, b) => {{
    const av = a[constSortKey] ?? -9999, bv = b[constSortKey] ?? -9999;
    return constSortAsc ? (av > bv ? 1 : -1) : (av < bv ? 1 : -1);
  }});
  document.getElementById('constTable').innerHTML = `
    <thead><tr>
      <th data-k="rank">#</th><th data-k="symbol">Symbol</th><th data-k="company_name">Company</th>
      <th data-k="industry">Official Industry</th><th class="num" data-k="raw_weight_pct">Raw Wt %</th>
      <th class="num" data-k="weight_pct">Norm Wt %</th><th class="num" data-k="factsheet_weight_pct">FS Nov 30 %</th>
      <th class="num" data-k="last_price">LTP (₹)</th><th class="num" data-k="p_change">% Chg</th>
      <th class="num" data-k="weighted_impact_pct">Impact %</th><th class="num" data-k="volume">Volume</th>
    </tr></thead>
    <tbody>
      ${{rows.map(r => `
        <tr>
          <td class="num">${{r.rank}}</td>
          <td><strong>${{r.symbol}}</strong></td>
          <td>${{r.company_name}}</td>
          <td style="color:var(--muted)">${{r.industry}}</td>
          <td class="num">${{fmt(r.raw_weight_pct)}}%</td>
          <td class="num"><strong>${{fmt(r.weight_pct)}}%</strong></td>
          <td class="num">${{r.factsheet_weight_pct != null ? fmt(r.factsheet_weight_pct) + '%' : '—'}}</td>
          <td class="num">₹${{fmt(r.last_price)}}</td>
          <td class="num ${{r.p_change >= 0 ? 'pos' : 'neg'}}">${{signFmt(r.p_change)}}%</td>
          <td class="num ${{r.weighted_impact_pct >= 0 ? 'pos' : 'neg'}}">${{signFmt(r.weighted_impact_pct, 4)}}%</td>
          <td class="num">${{Number(r.volume).toLocaleString('en-IN')}}</td>
        </tr>
      `).join('')}}
    </tbody>
  `;
  document.querySelectorAll('#constTable th[data-k]').forEach(th => {{
    th.onclick = () => {{
      const k = th.dataset.k;
      if (constSortKey === k) constSortAsc = !constSortAsc; else {{ constSortKey = k; constSortAsc = k === 'rank' || k === 'symbol'; }}
      renderConstTable();
    }};
  }});
}}
['searchBox', 'sectorFilter', 'tierFilter'].forEach(id => {{
  document.getElementById(id).addEventListener('input', renderConstTable);
  document.getElementById(id).addEventListener('change', renderConstTable);
}});
renderConstTable();

// 9 Sectoral Heatmaps viewer
const n50Set = new Set(DATA.constituents.map(x => x.symbol));
const idxSel = document.getElementById('idxSelect');
DATA.heatmap_overlap.forEach(ov => {{
  const o = document.createElement('option');
  o.value = ov.key;
  o.textContent = `${{ov.label}}${{ov.requested ? '' : ' (Extra Ref)'}} — ${{ov.in_nifty50_count}}/${{ov.total_symbols}} in Nifty 50`;
  idxSel.appendChild(o);
}});
function renderSectoral() {{
  const key = idxSel.value;
  const ov = DATA.heatmap_overlap.find(x => x.key === key);
  const rows = [...(DATA.heatmaps_raw[key] || [])].sort((a, b) => Number(b.pChange) - Number(a.pChange));
  document.getElementById('idxMeta').textContent = `${{ov.total_symbols}} symbols · ${{ov.in_nifty50_count}} in Nifty 50 (${{fmt(ov.in_nifty50_combined_weight_pct)}}% weight) · Avg move ${{signFmt(ov.avg_p_change)}}%`;
  document.getElementById('sectoralGrid').innerHTML = rows.map(r => {{
    const p = Number(r.pChange);
    const inN50 = n50Set.has(r.symbol);
    return `
      <div class="tile" style="background:${{colorForPct(p)}};">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:4px;">
          <span class="sym">${{r.symbol}}</span>
          ${{inN50 ? '<span class="badge in">N50</span>' : ''}}
        </div>
        <div class="chg">${{signFmt(p)}}%</div>
        <div class="ltp">₹${{fmt(r.lastPrice)}}</div>
      </div>
    `;
  }}).join('');
}}
idxSel.addEventListener('change', renderSectoral);
renderSectoral();

document.getElementById('overlapTable').innerHTML = `
  <thead><tr><th>Index</th><th>User Note</th><th class="num">Total</th><th class="num">In N50</th><th class="num">N50 Wt %</th><th class="num">Avg % Chg</th><th>Matched Nifty 50 Symbols</th></tr></thead>
  <tbody>${{DATA.heatmap_overlap.map(ov => `
    <tr>
      <td><strong>${{ov.label}}</strong>${{ov.requested ? '' : ' <span class="badge">extra</span>'}}</td>
      <td style="color:var(--muted)">${{ov.user_note}}</td>
      <td class="num">${{ov.total_symbols}}</td>
      <td class="num">${{ov.in_nifty50_count}}</td>
      <td class="num">${{fmt(ov.in_nifty50_combined_weight_pct)}}%</td>
      <td class="num ${{ov.avg_p_change >= 0 ? 'pos' : 'neg'}}">${{signFmt(ov.avg_p_change)}}%</td>
      <td style="white-space:normal;max-width:300px;color:var(--muted);font-size:0.78rem;">${{ov.in_nifty50_symbols.join(', ') || 'None'}}</td>
    </tr>
  `).join('')}}</tbody>
`;

// Tiers tables
function fillTierTable(id, rows) {{
  document.getElementById(id).innerHTML = `
    <thead><tr><th>Tier</th><th class="num">#</th><th class="num">Raw Wt %</th><th class="num">Norm Wt %</th><th class="num">Range</th><th>Top 3</th></tr></thead>
    <tbody>${{rows.map(t => `
      <tr>
        <td><strong>${{t.tier}}</strong></td><td class="num">${{t.count}}</td>
        <td class="num">${{fmt(t.raw_weight_sum_pct)}}%</td><td class="num">${{fmt(t.normalized_weight_sum_pct)}}%</td>
        <td class="num">${{fmt(t.min_weight_pct)}}%–${{fmt(t.max_weight_pct)}}%</td>
        <td style="color:var(--muted);font-size:0.78rem;">${{t.top_stocks.join(', ')}}</td>
      </tr>
    `).join('')}}</tbody>
  `;
}}
fillTierTable('tiers4Table', DATA.tiers_4);
fillTierTable('ffTiersTable', DATA.ff_tiers);

// Free-float calculator
function runCalc() {{
  const p = Number(document.getElementById('calcPrice').value) || 0;
  const sh = Number(document.getElementById('calcShares').value) || 0;
  const iwf = Number(document.getElementById('calcIwf').value) || 0;
  const tot = Number(document.getElementById('calcTotal').value) || 1;
  const fullMcap = p * sh;
  const ffMcap = fullMcap * iwf;
  const wt = (ffMcap / tot) * 100;
  document.getElementById('calcOut').textContent = `Full: ₹${{fullMcap.toLocaleString('en-IN', {{maximumFractionDigits:0}})}} Cr · FF: ₹${{ffMcap.toLocaleString('en-IN', {{maximumFractionDigits:0}})}} Cr · Weight: ${{wt.toFixed(3)}}%`;
}}
document.getElementById('calcBtn').onclick = runCalc;
runCalc();

// Tabs
document.querySelectorAll('.tab[data-tab]').forEach(btn => {{
  btn.onclick = () => {{
    document.querySelectorAll('.tab[data-tab]').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const target = 'tab-' + btn.dataset.tab;
    document.querySelectorAll('section[id^="tab-"]').forEach(sec => sec.classList.toggle('hidden', sec.id !== target));
  }};
}});
</script>
</body>
</html>
"""
    (BASE_DIR / "nifty50_heatmap.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    build_all()
