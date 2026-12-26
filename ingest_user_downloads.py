"""Ingest user-supplied official NSE CSVs and Macro Liquidity PDFs into DuckDB.

Uses `pymupdf` directly (no deprecated fitz warning). Idempotent (`CREATE OR REPLACE TABLE`).
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import duckdb
import pandas as pd
import pymupdf

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"
DL_DIR = Path(r"c:\Users\user\Downloads")


def _clean_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [
        re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_")
        for c in df.columns
    ]
    return df


def _load_csv_safe(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_csv(path, low_memory=False)
    return _clean_cols(df)


def _extract_pdf_summary(path: Path, max_chars: int = 8000) -> dict:
    if not path.exists():
        return {"file": path.name, "pages": 0, "text": "", "highlights": ""}
    doc = pymupdf.open(str(path))
    pages = len(doc)
    full = "\n".join(pg.get_text("text") for pg in doc)
    doc.close()
    # Grab key numeric/macro lines (yields, DXY, LAF, RBI, CPI, GDP, Fed, dates)
    kw = re.compile(r"(yield|g-sec|10y|10-year|laf|liquidity|repo|crr|dxy|inr|cpi|iip|pmi|gdp|rbi|fomc|fed|t-bill|calendar|budget|bp|bps|%)", re.I)
    hi = [ln.strip() for ln in full.splitlines() if ln.strip() and kw.search(ln) and len(ln.strip()) > 20][:40]
    return {
        "file": path.name,
        "pages": pages,
        "chars": len(full),
        "highlights": "\n".join(hi)[:3500],
        "text_excerpt": full[:max_chars],
        "ingested_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
    }


def main() -> None:
    con = duckdb.connect(str(DB_PATH))
    ingested = []

    csv_map = [
        ("nse_board_meetings_hist", "CF-BM-equities-26-12-2025-to-26-12-2026.csv"),
        ("nse_corporate_actions_hist", "CF-CA-equities-26-12-2025-to-26-12-2026.csv"),
        ("nse_event_calendar_hist", "CF-Event-equities-26-12-2025-to-26-12-2026.csv"),
        ("nifty500_history", "NIFTY 500_Historical_PR_01012026to26122026.csv"),
        ("nifty1000_history", "NIFTY 1000_Historical_PR_26122025to26122026.csv"),
        ("nifty50_valuation_history", "NIFTY 50_Historical_PE_PB_DIV_Data_26122025to26122026.csv"),
        ("nse_equity_master", "EQUITY_L.csv"),
    ]
    for tbl, fname in csv_map:
        df = _load_csv_safe(DL_DIR / fname)
        if df.empty:
            print(f"SKIP {fname} (missing/empty)")
            continue
        con.register("tmp_df", df)
        con.execute(f"CREATE OR REPLACE TABLE {tbl} AS SELECT * FROM tmp_df")
        con.unregister("tmp_df")
        ingested.append((tbl, len(df)))
        print(f"INGESTED {tbl:30s} -> {len(df):>6,d} rows | cols={list(df.columns)[:6]}")

    # Compute exact Nifty 50 1Y Valuation Percentile summary table
    try:
        vdf = con.execute("SELECT * FROM nifty50_valuation_history").df()
        if not vdf.empty:
            pe_col = next((c for c in vdf.columns if c in ("p_e", "pe")), None)
            pb_col = next((c for c in vdf.columns if c in ("p_b", "pb")), None)
            dv_col = next((c for c in vdf.columns if "div" in c), None)
            summary_rows = []
            for label, col in [("P/E Ratio", pe_col), ("P/B Ratio", pb_col), ("Dividend Yield %", dv_col)]:
                if col:
                    s = pd.to_numeric(vdf[col], errors="coerce").dropna()
                    if not s.empty:
                        cur = float(s.iloc[0])
                        pct_rank = round(float((s <= cur).mean() * 100.0), 1)
                        summary_rows.append({
                            "metric": label,
                            "current": round(cur, 2),
                            "min_1y": round(float(s.min()), 2),
                            "median_1y": round(float(s.median()), 2),
                            "max_1y": round(float(s.max()), 2),
                            "percentile_1y": pct_rank,
                            "samples": len(s),
                        })
            if summary_rows:
                sdf = pd.DataFrame(summary_rows)
                con.register("tmp_sdf", sdf)
                con.execute("CREATE OR REPLACE TABLE nifty50_val_percentiles AS SELECT * FROM tmp_sdf")
                con.unregister("tmp_sdf")
                print("VALUATION PERCENTILES:\n", sdf.to_string(index=False))
    except Exception as e:
        print(f"WARN valuation percentiles: {e}")

    # Ingest both Macro/Liquidity PDF reports via PyMuPDF
    pdf_rows = [
        _extract_pdf_summary(DL_DIR / "India_Domestic_Liquidity_and_Yield_Curve_Report.pdf"),
        _extract_pdf_summary(DL_DIR / "India_Macro_Liquidity_DXY_Calendar_Report.pdf"),
    ]
    pdf_df = pd.DataFrame([r for r in pdf_rows if r["pages"] > 0])
    if not pdf_df.empty:
        con.register("tmp_pdf", pdf_df)
        con.execute("CREATE OR REPLACE TABLE macro_liquidity_reports AS SELECT * FROM tmp_pdf")
        con.unregister("tmp_pdf")
        print(f"INGESTED macro_liquidity_reports -> {len(pdf_df)} PDFs ({int(pdf_df['pages'].sum())} pages)")

    con.close()
    print(f"DONE: {len(ingested)} CSV tables + {len(pdf_df)} PDF reports ingested into DuckDB.")


if __name__ == "__main__":
    main()
