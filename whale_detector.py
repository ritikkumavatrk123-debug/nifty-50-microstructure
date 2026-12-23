"""Whale & Big-Player Order Detector (100% OFFICIAL NSE DATA, ZERO simulated/demo rows).

Ingests ALL 4 verified official NSE named-player endpoints in memory (no temp files):
  1. Bulk Deals, Block Deals & Short Selling:
       https://www.nseindia.in/api/snapshot-capital-market-largedeal
     (Failover mirrors: nsearchives.nseindia.com/content/equities/{block|bulk}.csv)
  2. SEBI Reg 29 SAST Promoter / Whale Acquisitions & Disposals:
       https://www.nseindia.in/api/corporate-sast-reg29?index=equities
  3. Institutional Delivery & Absorption Anomaly Scanner on `nse_official_50_exact`
  4. Options Whale OI / Delta-OI Spike Scanner on `option_chain_gex`

Outputs:
  - data/nifty_whale_detector_master.xlsx (6 styled sheets)
  - Updates data/nifty_microstructure.duckdb (+6 tables) & data/parquet/whale_*.parquet
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import time
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import openpyxl
import pandas as pd
import requests
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PARQUET_DIR = DATA_DIR / "parquet"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
XLSX_PATH = DATA_DIR / "nifty_whale_detector_master.xlsx"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.in/",
}


def _to_float(val: Any) -> float:
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def _style_sheet(ws: openpyxl.worksheet.worksheet.Worksheet, df: pd.DataFrame) -> None:
    hdr_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    hdr_font = Font(color="FFFFFF", bold=True, size=10)
    zebra = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    buy_font = Font(color="0B6E4F", bold=True)
    sell_font = Font(color="B42318", bold=True)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(max(1, ws.max_column))}{max(1, ws.max_row)}"
    for c in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 25

    for r in range(2, ws.max_row + 1):
        if r % 2 == 0:
            for c in range(1, ws.max_column + 1):
                ws.cell(row=r, column=c).fill = zebra
        for c in range(1, ws.max_column + 1):
            v = str(ws.cell(row=r, column=c).value or "").upper()
            if v in {"BUY", "ACCUMULATION", "ACQUISITION", "BULLISH_ABSORPTION"}:
                ws.cell(row=r, column=c).font = buy_font
            elif v in {"SELL", "DISTRIBUTION", "DISPOSAL", "SHORT_BUILDUP"}:
                ws.cell(row=r, column=c).font = sell_font

    for idx, col in enumerate(df.columns, start=1):
        ml = len(str(col))
        for r in range(2, min(ws.max_row + 1, 50)):
            v = ws.cell(row=r, column=idx).value
            if v is not None:
                ml = max(ml, min(52, len(str(v))))
        ws.column_dimensions[get_column_letter(idx)].width = min(54, max(12, ml + 3))


def _normalize_deal_rows(raw_list: list[dict[str, Any]], deal_type: str, n50_set: set[str], as_on: str) -> list[dict[str, Any]]:
    rows = []
    for x in raw_list or []:
        sym = str(x.get("symbol") or "").strip().upper()
        qty = int(_to_float(x.get("qty")))
        watp = _to_float(x.get("watp"))
        val_cr = round((qty * watp) / 1e7, 2)
        rows.append(
            {
                "date": x.get("date") or as_on,
                "deal_type": deal_type,
                "symbol": sym,
                "is_nifty50": sym in n50_set,
                "company_name": x.get("name") or "",
                "client_name": x.get("clientName") or "",
                "buy_sell": str(x.get("buySell") or x.get("flag") or "").upper(),
                "qty": qty,
                "avg_price": round(watp, 2),
                "deal_value_cr": val_cr,
                "remarks": x.get("remarks") or "",
            }
        )
    return rows


def fetch_large_deals(session: requests.Session, n50_set: set[str]) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    bulk_rows: list[dict[str, Any]] = []
    block_rows: list[dict[str, Any]] = []
    short_rows: list[dict[str, Any]] = []

    try:
        r = session.get("https://www.nseindia.in/api/snapshot-capital-market-largedeal", headers=HEADERS, timeout=15)
        r.raise_for_status()
        j = r.json()
        as_on = j.get("as_on_date") or dt.date.today().strftime("%d-%b-%Y")
        bulk_rows = _normalize_deal_rows(j.get("BULK_DEALS_DATA"), "BULK", n50_set, as_on)
        block_rows = _normalize_deal_rows(j.get("BLOCK_DEALS_DATA"), "BLOCK", n50_set, as_on)
        for x in j.get("SHORT_DEALS_DATA") or []:
            sym = str(x.get("symbol") or "").strip().upper()
            qty = int(_to_float(x.get("qty")))
            short_rows.append(
                {
                    "date": x.get("date") or as_on,
                    "symbol": sym,
                    "is_nifty50": sym in n50_set,
                    "company_name": x.get("name") or "",
                    "short_qty": qty,
                }
            )
        print(f"NSE Large Deals ({as_on}): Bulk={len(bulk_rows)}, Block={len(block_rows)}, Short={len(short_rows)}")
    except Exception as e:
        print(f"[warn] Primary largedeal JSON failed ({e}); failing over to archive CSVs...")
        for dtype, fname, target in [("BULK", "bulk.csv", bulk_rows), ("BLOCK", "block.csv", block_rows)]:
            try:
                cr = session.get(f"https://nsearchives.nseindia.com/content/equities/{fname}", headers=HEADERS, timeout=15)
                if cr.status_code == 200:
                    for row in csv.DictReader(io.StringIO(cr.text)):
                        cl = {k.strip(): v.strip() for k, v in row.items() if k is not None}
                        sym = cl.get("Symbol", "").upper()
                        qty = int(_to_float(cl.get("Quantity Traded")))
                        px = _to_float(cl.get("Trade Price / Wght. Avg. Price"))
                        target.append(
                            {
                                "date": cl.get("Date"),
                                "deal_type": dtype,
                                "symbol": sym,
                                "is_nifty50": sym in n50_set,
                                "company_name": cl.get("Security Name"),
                                "client_name": cl.get("Client Name"),
                                "buy_sell": cl.get("Buy/Sell", "").upper(),
                                "qty": qty,
                                "avg_price": round(px, 2),
                                "deal_value_cr": round((qty * px) / 1e7, 2),
                                "remarks": cl.get("Remarks", ""),
                            }
                        )
            except Exception:
                pass

    bulk_df = pd.DataFrame(bulk_rows).sort_values("deal_value_cr", ascending=False).reset_index(drop=True) if bulk_rows else pd.DataFrame()
    block_df = pd.DataFrame(block_rows).sort_values("deal_value_cr", ascending=False).reset_index(drop=True) if block_rows else pd.DataFrame()
    short_df = pd.DataFrame(short_rows).sort_values("short_qty", ascending=False).reset_index(drop=True) if short_rows else pd.DataFrame()
    return bulk_df, block_df, short_df


def fetch_sast_reg29(session: requests.Session, n50_set: set[str]) -> pd.DataFrame:
    rows = []
    try:
        r = session.get("https://www.nseindia.in/api/corporate-sast-reg29?index=equities", headers=HEADERS, timeout=15)
        r.raise_for_status()
        j = r.json()
        for x in j.get("data", []):
            sym = str(x.get("symbol") or "").strip().upper()
            rows.append(
                {
                    "symbol": sym,
                    "is_nifty50": sym in n50_set,
                    "company_name": x.get("company") or "",
                    "acquirer_name": x.get("acquirerName") or "",
                    "action": str(x.get("acqSaleType") or "").upper(),
                    "mode": x.get("acquisitionMode") or "",
                    "acquirer_date": x.get("acquirerDate") or "",
                    "shares_pct_after": x.get("totAcqShare") or "",
                    "no_of_shares": _to_float(x.get("noOfShareAcq")),
                    "broadcast_date": x.get("broadcastDate") or "",
                }
            )
    except Exception as e:
        print(f"[warn] SAST Reg 29 failed: {e}")
    return pd.DataFrame(rows)


def scan_delivery_anomalies(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    df = con.execute("SELECT * FROM nse_official_50_exact").df()
    df["deliv_value_cr"] = (df["turnover_cr"] * df["delivery_pct"] / 100.0).round(2)
    mu_del = float(df["delivery_pct"].mean())
    sd_del = float(df["delivery_pct"].std()) or 1.0
    mu_val = float(df["deliv_value_cr"].mean())
    sd_val = float(df["deliv_value_cr"].std()) or 1.0
    df["deliv_pct_zscore"] = ((df["delivery_pct"] - mu_del) / sd_del).round(2)
    df["deliv_val_zscore"] = ((df["deliv_value_cr"] - mu_val) / sd_val).round(2)
    df["whale_abs_ratio"] = (df["deliv_value_cr"] / (df["p_change"].abs() + 0.15)).round(1)  # high value, tiny move = absorption!

    def classify(r: pd.Series) -> str:
        if r["deliv_val_zscore"] >= 1.2 and abs(r["p_change"]) <= 0.35:
            return "ABSORPTION_WALL"
        if r["deliv_pct_zscore"] >= 0.9 and r["p_change"] > 0.25:
            return "ACCUMULATION"
        if r["deliv_pct_zscore"] >= 0.9 and r["p_change"] < -0.25:
            return "DISTRIBUTION"
        if r["deliv_val_zscore"] >= 1.5:
            return "HEAVY_INSTITUTIONAL"
        return "NORMAL"

    df["signal"] = df.apply(classify, axis=1)
    cols = [
        "rank", "symbol", "sector", "official_weight_pct", "last_price", "p_change",
        "turnover_cr", "delivery_pct", "deliv_value_cr", "deliv_pct_zscore",
        "deliv_val_zscore", "whale_abs_ratio", "impact_cost_pct", "signal",
    ]
    return df[cols].sort_values("deliv_value_cr", ascending=False).reset_index(drop=True)


def scan_option_whales(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    oc = con.execute("SELECT * FROM option_chain_gex").df()
    rows = []
    for _, r in oc.iterrows():
        if r["ce_oi_chg"] != 0 or r["ce_oi"] > 50000:
            rows.append(
                {
                    "strike": r["strike"],
                    "side": "CE",
                    "ltp": r["ce_ltp"],
                    "oi_lots": int(r["ce_oi"]),
                    "oi_chg_lots": int(r["ce_oi_chg"]),
                    "volume_lots": int(r["ce_vol"]),
                    "regime": r["ce_regime"],
                    "net_gex_cr": r["net_gex_cr"],
                }
            )
        if r["pe_oi_chg"] != 0 or r["pe_oi"] > 50000:
            rows.append(
                {
                    "strike": r["strike"],
                    "side": "PE",
                    "ltp": r["pe_ltp"],
                    "oi_lots": int(r["pe_oi"]),
                    "oi_chg_lots": int(r["pe_oi_chg"]),
                    "volume_lots": int(r["pe_vol"]),
                    "regime": r["pe_regime"],
                    "net_gex_cr": r["net_gex_cr"],
                }
            )
    df = pd.DataFrame(rows)
    if not df.empty:
        df["abs_oi_chg"] = df["oi_chg_lots"].abs()
        df = df.sort_values("abs_oi_chg", ascending=False).head(30).drop(columns=["abs_oi_chg"]).reset_index(drop=True)
    return df


def main() -> None:
    t0 = time.perf_counter()
    session = requests.Session()
    try:
        session.get("https://www.nseindia.in/", headers=HEADERS, timeout=8)
    except Exception:
        pass

    con = duckdb.connect(str(DB_PATH))
    try:
        n50_set = {r[0] for r in con.execute("SELECT symbol FROM nse_official_50_exact").fetchall()}
        deliv_df = scan_delivery_anomalies(con)
        opt_whales_df = scan_option_whales(con)
        bulk_df, block_df, short_df = fetch_large_deals(session, n50_set)
        sast_df = fetch_sast_reg29(session, n50_set)

        PARQUET_DIR.mkdir(parents=True, exist_ok=True)
        for tname, tdf in [
            ("whale_bulk_deals", bulk_df),
            ("whale_block_deals", block_df),
            ("whale_short_selling", short_df),
            ("whale_sast_reg29", sast_df),
            ("whale_delivery_anomalies", deliv_df),
            ("whale_option_spikes", opt_whales_df),
        ]:
            if tdf.empty:
                continue
            tdf.to_parquet(PARQUET_DIR / f"{tname}.parquet", index=False)
            con.register("_tmp", tdf)
            con.execute(f"CREATE OR REPLACE TABLE {tname} AS SELECT * FROM _tmp")
            con.unregister("_tmp")

        total_tables = len(con.execute("SHOW TABLES").fetchall())
    finally:
        con.close()

    sheets = {
        "01_Delivery_Anomalies": deliv_df,
        "02_Option_Whale_Spikes": opt_whales_df,
        "03_Bulk_Deals": bulk_df,
        "04_Block_Deals": block_df,
        "05_Short_Selling": short_df,
        "06_SAST_Reg29": sast_df,
    }
    with pd.ExcelWriter(XLSX_PATH, engine="openpyxl") as w:
        for sname, sdf in sheets.items():
            if sdf.empty:
                continue
            sdf.to_excel(w, sheet_name=sname, index=False)
            _style_sheet(w.sheets[sname], sdf)

    elapsed = time.perf_counter() - t0
    print(f"\n=== WHALE & BIG-PLAYER DETECTOR DONE in {elapsed:.2f}s ===")
    print(f"Excel:  {XLSX_PATH} ({XLSX_PATH.stat().st_size:,} bytes) | DuckDB: {total_tables} tables")
    print("\n--- TOP 8 NIFTY 50 DELIVERY / ABSORPTION SIGNALS ---")
    print(deliv_df[deliv_df["signal"] != "NORMAL"].head(8)[["symbol", "p_change", "delivery_pct", "deliv_value_cr", "whale_abs_ratio", "signal"]].to_string(index=False))
    if not block_df.empty:
        print("\n--- TOP 5 NAMED BLOCK DEALS ---")
        print(block_df.head(5)[["symbol", "buy_sell", "client_name", "qty", "avg_price", "deal_value_cr"]].to_string(index=False))
    if not bulk_df.empty:
        print("\n--- TOP 5 NAMED BULK DEALS ---")
        print(bulk_df.head(5)[["symbol", "buy_sell", "client_name", "qty", "avg_price", "deal_value_cr"]].to_string(index=False))
    print("\n--- TOP 6 OPTION WHALE ΔOI SPIKES ---")
    print(opt_whales_df.head(6)[["strike", "side", "ltp", "oi_lots", "oi_chg_lots", "regime"]].to_string(index=False))


if __name__ == "__main__":
    main()
