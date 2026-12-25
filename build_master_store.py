"""Build unified DuckDB database, Parquet archive, and styled 11-sheet Excel master workbook.

Combines ALL layers (Layers 1–6) with ZERO stray temporary downloads:
- Institutional flows (NSE FII/DII Cash, Participant-wise OI & Volume, NSDL FPI Cash & Derivatives)
- Domestic & Global Macro Catalysts + Verified Dec 2026 Central Bank Rates
- Layer 1/2: Nifty 50 Weights, Full/FF MCap, Implied IWF, Index Divisor & Point Sensitivity
- Layer 3: Exact Intraday Point Contributions
- Layer 4: Futures Term Structure (Near/Next/Far)
- Layer 5: Option Chain Greeks, IV Skew & Dealer GEX

Outputs:
- data/nifty_microstructure.duckdb   (fast SQL analytics, millisecond queries)
- data/parquet/*.parquet             (compressed columnar archive)
- data/nifty_microstructure_master.xlsx  (styled multi-sheet Excel workbook)
- data/flows_macro_latest.json       (latest Layer 6 snapshot)
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import fetch_flows_macro

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MICRO_DIR = DATA_DIR / "microstructure"
PARQUET_DIR = DATA_DIR / "parquet"

DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
XLSX_PATH = DATA_DIR / "nifty_microstructure_master.xlsx"


def _clean_df(rows: list[dict[str, Any]] | pd.DataFrame) -> pd.DataFrame:
    df = rows.copy() if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    return df


def _style_sheet(ws: openpyxl.worksheet.worksheet.Worksheet, df: pd.DataFrame) -> None:
    header_fill = PatternFill(start_color="102A43", end_color="102A43", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    zebra_fill = PatternFill(start_color="F0F4F8", end_color="F0F4F8", fill_type="solid")
    pos_font = Font(color="0B6E4F", bold=True)
    neg_font = Font(color="B42318", bold=True)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(max(1, ws.max_column))}{max(1, ws.max_row)}"

    # Style header row
    for col_idx in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 26

    # Zebra stripe & subtle sign coloring on net/chg/gex/points columns
    col_names = [str(ws.cell(row=1, column=c).value or "").lower() for c in range(1, ws.max_column + 1)]
    highlight_cols = {
        idx + 1
        for idx, nm in enumerate(col_names)
        if any(k in nm for k in ("net", "chg", "change", "points", "basis", "mispricing", "gex", "roll_yield"))
        and "pct_change" not in nm or nm in {"pct_change", "p_change"}
    }

    for r_idx in range(2, ws.max_row + 1):
        if r_idx % 2 == 0:
            for c_idx in range(1, ws.max_column + 1):
                ws.cell(row=r_idx, column=c_idx).fill = zebra_fill
        for c_idx in highlight_cols:
            cell = ws.cell(row=r_idx, column=c_idx)
            if isinstance(cell.value, (int, float)):
                if cell.value > 0:
                    cell.font = pos_font
                elif cell.value < 0:
                    cell.font = neg_font

    # Auto-fit column widths (bounded cleanly)
    for col_idx, col_name in enumerate(df.columns, start=1):
        max_len = len(str(col_name))
        for r_idx in range(2, min(ws.max_row + 1, 60)):
            val = ws.cell(row=r_idx, column=col_idx).value
            if val is not None:
                max_len = max(max_len, len(str(val)))
        ws.column_dimensions[get_column_letter(col_idx)].width = min(44, max(12, max_len + 3))


def build_executive_summary(
    flows: dict[str, Any],
    micro_summary: dict[str, Any],
    master: dict[str, Any],
) -> pd.DataFrame:
    ds = micro_summary["daily_snapshot"]
    l3 = micro_summary["layer_3_point_contribution"]
    l5 = micro_summary["layer_5_options_greeks_gex"]
    futs = micro_summary["layer_4_futures_term_structure"]
    fii_cash = next((r for r in flows["nse_fii_dii_cash"] if "FII" in r["category"]), {})
    dii_cash = next((r for r in flows["nse_fii_dii_cash"] if "DII" in r["category"]), {})
    fii_oi = next((r for r in flows["participant_oi"] if r["client_type"] == "FII"), {})
    pro_oi = next((r for r in flows["participant_oi"] if r["client_type"] == "Pro"), {})
    client_oi = next((r for r in flows["participant_oi"] if r["client_type"] == "Client"), {})

    macro_map = {r["ticker"]: r for r in flows["macro_indicators"]}

    def mval(ticker: str) -> str:
        r = macro_map.get(ticker)
        if not r or r.get("last") is None:
            return "—"
        chg = f" ({r['pct_change']:+.2f}%)" if r.get("pct_change") is not None else ""
        return f"{r['last']}{chg}"

    rows = [
        {"Horizon": "Meta", "Metric": "Data Snapshot Date", "Value": ds["index_date"], "Context": f"Updated {dt.datetime.now().strftime('%Y-%m-%d %H:%M IST')}"},
        {"Horizon": "Intraday", "Metric": "Nifty 50 Spot Close", "Value": f"{ds['close']:.2f}", "Context": f"{ds['points_change']:+.2f} pts ({ds['pct_change']:+.2f}%) | Turnover ₹{ds['turnover_cr']:,.2f} Cr"},
        {"Horizon": "Intraday", "Metric": "INDIA VIX", "Value": mval("INDIA VIX"), "Context": "Domestic volatility gauge (NSE allIndices)"},
        {"Horizon": "Intraday", "Metric": "NIFTY BANK", "Value": mval("NIFTY BANK"), "Context": "Financial Services heavyweight pull"},
        {"Horizon": "Intraday", "Metric": "Top-6 Point Contribution", "Value": f"{l3['top6_contribution_pts']:+.2f} pts", "Context": f"Top 10: {l3['top10_contribution_pts']:+.2f} | Rest 40: {l3['rest40_contribution_pts']:+.2f}"},
        {"Horizon": "Intraday", "Metric": "Weighted Breadth", "Value": f"{l3['breadth_by_weight_pct']['advancing_weight_pct']}% Adv", "Context": f"{l3['breadth_by_weight_pct']['declining_weight_pct']}% Dec | {l3['breadth_by_weight_pct']['unchanged_weight_pct']}% Flat"},
        {"Horizon": "Intraday", "Metric": "Options Gamma Regime", "Value": l5["gamma_regime"], "Context": f"Net GEX: ₹{l5['total_net_gex_cr']:+,.2f} Cr | Flip: {l5['gamma_flip_level']}"},
        {"Horizon": "Intraday", "Metric": "Call Wall / Put Wall / Max Pain", "Value": f"{int(l5['call_wall_strike'])} / {int(l5['put_wall_strike'])} / {int(l5['max_pain'])}", "Context": f"PCR (OI): {l5['pcr_oi']} | Pin Zone: {int(l5['highest_pos_gex_pin'])}"},
        {"Horizon": "Intraday", "Metric": "ATM Clean IV / Straddle / 25Δ RR", "Value": f"{l5['atm_iv_clean_pct']}% / ±{l5['atm_straddle_pts']} pts", "Context": f"25Δ Risk Reversal: {l5['risk_reversal_25d']:+.2f}% | SynFwd: {l5['synthetic_forward_atm']}"},
        {"Horizon": "Intraday", "Metric": "Near Futures Basis (29-Dec)", "Value": f"{futs[0]['market_basis']:+.2f} pts", "Context": f"F={futs[0]['fut_price']:.2f} | Fair={futs[0]['fair_value']:.2f} | {futs[0]['oi_regime']}"},
        {"Horizon": "Swing", "Metric": "FII Cash Flow (Provisional)", "Value": f"₹{fii_cash.get('net_cr', 0):+.2f} Cr", "Context": f"Buy ₹{fii_cash.get('buy_cr', 0):,.2f} Cr | Sell ₹{fii_cash.get('sell_cr', 0):,.2f} Cr"},
        {"Horizon": "Swing", "Metric": "DII Cash Flow (Provisional)", "Value": f"₹{dii_cash.get('net_cr', 0):+.2f} Cr", "Context": f"Buy ₹{dii_cash.get('buy_cr', 0):,.2f} Cr | Sell ₹{dii_cash.get('sell_cr', 0):,.2f} Cr"},
        {"Horizon": "Swing", "Metric": "FII Index Futures Net OI", "Value": f"{fii_oi.get('fut_idx_net', 0):+,d} contracts", "Context": f"Long Ratio: {fii_oi.get('fut_idx_long_pct')}% | Date: {flows['participant_oi_date']}"},
        {"Horizon": "Swing", "Metric": "FII Index Call / Put Net OI", "Value": f"C: {fii_oi.get('opt_idx_call_net', 0):+,d} | P: {fii_oi.get('opt_idx_put_net', 0):+,d}", "Context": f"Pro Fut Net: {pro_oi.get('fut_idx_net', 0):+,d} | Client Fut Net: {client_oi.get('fut_idx_net', 0):+,d}"},
        {"Horizon": "Swing", "Metric": "Roll Yield (Near→Next Ann.)", "Value": f"{futs[0]['ann_roll_yield_pct']:+.2f}%", "Context": f"Cal Spread: {futs[0]['calendar_spread_pts']:+.2f} pts"},
        {"Horizon": "Positional", "Metric": "Nifty 50 Valuation (P/E · P/B · DivY)", "Value": f"{ds['pe']} / {ds['pb']} / {ds['div_yield_pct']}%", "Context": f"Source: ind_close_all_{ds['date_tag']}.csv"},
        {"Horizon": "Positional", "Metric": "RBI Repo Rate / US Fed Range", "Value": "6.00% / 4.00%–4.25%", "Context": "Dec 4, 2026 (RBI) & Dec 9, 2026 (FOMC)"},
        {"Horizon": "Positional", "Metric": "USD/INR Spot", "Value": mval("INR=X"), "Context": "FX pressure gauge for FII flows & IT/Pharma"},
        {"Horizon": "Positional", "Metric": "US 10Y Treasury Yield (%)", "Value": mval("^TNX"), "Context": "Global discount rate driver"},
        {"Horizon": "Positional", "Metric": "Brent Crude ($/bbl)", "Value": mval("BZ=F"), "Context": "India import / CAD / inflation catalyst"},
        {"Horizon": "Positional", "Metric": "S&P 500 / Nasdaq", "Value": f"{mval('^GSPC')} | {mval('^IXIC')}", "Context": "Overnight US cues / GIFT Nifty driver"},
        {"Horizon": "Positional", "Metric": "DXY / Gold / Nikkei / Hang Seng", "Value": f"DXY {mval('DX-Y.NYB')} | Au {mval('GC=F')}", "Context": f"N225 {mval('^N225')} | HSI {mval('^HSI')}"},
        {"Horizon": "Structural", "Metric": "Index Concentration (Top 10 / 50)", "Value": f"{master['tiers_4'][0]['raw_weight_sum_pct']:.2f}%", "Context": f"Factsheet as on {master['sources']['factsheet_as_on']}"},
    ]
    return pd.DataFrame(rows)


def main() -> None:
    t0 = time.perf_counter()
    PARQUET_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Fetch Layer 6 flows & macro entirely in memory (zero stray downloads)
    flows = fetch_flows_macro.fetch_all_flows_and_macro()
    (DATA_DIR / "flows_macro_latest.json").write_text(json.dumps(flows, indent=2), encoding="utf-8")

    # 2. Load Layers 1–5 existing organized datasets
    master = json.loads((DATA_DIR / "nifty50_master.json").read_text(encoding="utf-8"))
    micro_summary = json.loads((MICRO_DIR / "microstructure_summary.json").read_text(encoding="utf-8"))
    sens_df = pd.read_csv(DATA_DIR / "index_sensitivity_50.csv")
    pts_df = pd.read_csv(MICRO_DIR / "point_contributions.csv")
    fut_df = pd.read_csv(MICRO_DIR / "futures_term_structure.csv")
    opt_df = pd.read_csv(MICRO_DIR / "option_chain_greeks.csv")

    # Combined Point Contribution + Official NSE Sensitivity table
    sens_cols = [c for c in ["symbol", "total_mcap_cr", "official_iwf", "official_ffmc_cr", "pts_per_rs1", "pts_per_1pct", "rs_move_for_1pt", "impact_cost_pct", "delivery_pct"] if c in sens_df.columns]
    pts_sens_df = pts_df.merge(sens_df[sens_cols], on="symbol", how="left")

    weights_df = pd.read_csv(DATA_DIR / "nifty50_master.csv")
    fii_dii_df = _clean_df(flows["nse_fii_dii_cash"])
    part_oi_df = _clean_df(flows["participant_oi"])
    part_vol_df = _clean_df(flows["participant_vol"])
    nsdl_cash_df = _clean_df(flows["nsdl_fpi"]["cash_flows"])
    nsdl_deriv_df = _clean_df(flows["nsdl_fpi"]["derivative_trades"])
    macro_df = _clean_df(flows["macro_indicators"])
    cb_df = _clean_df(flows["central_bank_rates"])
    exec_df = build_executive_summary(flows, micro_summary, master)

    sheets: dict[str, pd.DataFrame] = {
        "01_Executive_Summary": exec_df,
        "02_FII_DII_Cash": fii_dii_df,
        "03_Participant_OI": part_oi_df,
        "04_Participant_Vol": part_vol_df,
        "05_NSDL_FPI_Cash": nsdl_cash_df,
        "06_NSDL_FPI_Deriv": nsdl_deriv_df,
        "07_Macro_Catalysts": macro_df,
        "08_Central_Bank_Rates": cb_df,
        "09_Nifty50_Weights": weights_df,
        "10_Point_Contrib_Sens": pts_sens_df,
        "11_Futures_Term_Struct": fut_df,
        "12_Option_Chain_GEX": opt_df,
    }

    # 3. Write DuckDB database + Parquet archive (CREATE OR REPLACE preserves all other layer tables!)
    con = duckdb.connect(str(DB_PATH))
    try:
        for tbl_name, df in sheets.items():
            sql_name = tbl_name[3:].lower()  # strip "01_" prefix
            if df.empty:
                continue
            con.register("_tmp_df", df)
            con.execute(f"CREATE OR REPLACE TABLE {sql_name} AS SELECT * FROM _tmp_df")
            con.unregister("_tmp_df")
            df.to_parquet(PARQUET_DIR / f"{sql_name}.parquet", index=False)
        # Benchmark one analytical join query in DuckDB
        tq0 = time.perf_counter()
        sample_q = con.execute(
            """
            SELECT p.symbol, p.industry, p.weight_pct, p.point_contribution, p.pts_per_1pct, p.official_iwf
            FROM point_contrib_sens p
            ORDER BY ABS(p.point_contribution) DESC
            LIMIT 5
            """
        ).fetchall()
        query_ms = (time.perf_counter() - tq0) * 1000.0
    finally:
        con.close()

    # 4. Write styled multi-sheet Excel workbook
    with pd.ExcelWriter(XLSX_PATH, engine="openpyxl") as writer:
        for sheet_name, df in sheets.items():
            if df.empty:
                continue
            excel_name = sheet_name[:31]
            df.to_excel(writer, sheet_name=excel_name, index=False)
            _style_sheet(writer.sheets[excel_name], df)

    elapsed = time.perf_counter() - t0
    print(f"\n=== MASTER STORE BUILT in {elapsed:.2f}s ===")
    print(f"DuckDB:  {DB_PATH} ({DB_PATH.stat().st_size:,} bytes) | sample SQL join query: {query_ms:.2f} ms")
    print(f"Excel:   {XLSX_PATH} ({XLSX_PATH.stat().st_size:,} bytes, {len(sheets)} sheets)")
    print(f"Parquet: {PARQUET_DIR} ({len(list(PARQUET_DIR.glob('*.parquet')))} files)")
    print("Top 5 movers by |Index Points| (from DuckDB):")
    for r in sample_q:
        print(f"  {r[0]:11} ({r[1]:28}) wt={r[2]:5.2f}% pts={r[3]:+6.2f} pts/1%={r[4]:5.2f} iwf={r[5]:.3f}")

    # Quick print of key Layer 6 flows
    print("\n=== FII / DII CASH (NSE Provisional) ===")
    for r in flows["nse_fii_dii_cash"]:
        print(f"  {r['date']} | {r['category']:8} | Buy=Rs {r['buy_cr']:,.2f} | Sell=Rs {r['sell_cr']:,.2f} | Net=Rs {r['net_cr']:+,.2f} Cr")
    print(f"\n=== PARTICIPANT OI ({flows['participant_oi_date']}) ===")
    for r in flows["participant_oi"]:
        print(f"  {r['client_type']:7} | FutIdx Net={r['fut_idx_net']:+8,d} ({r['fut_idx_long_pct']}% L) | CallNet={r['opt_idx_call_net']:+9,d} | PutNet={r['opt_idx_put_net']:+9,d}")
    print(f"\n=== NSDL FPI DERIVATIVES ({flows['nsdl_fpi']['report_date']}) ===")
    for r in flows["nsdl_fpi"]["derivative_trades"][:4]:
        print(f"  {r['product']:15} | Buy=Rs {r['buy_cr']:,.2f} | Sell=Rs {r['sell_cr']:,.2f} | Net=Rs {r['net_cr']:+,.2f} Cr | OI=Rs {r['eod_oi_cr']:,.2f} Cr")


if __name__ == "__main__":
    main()
