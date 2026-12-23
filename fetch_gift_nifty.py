"""Live GIFT Nifty (NSE IX) Real-Time 5-Depth Order Book, Trades, Intraday Graph & Official Daily Reports.

100% official, free, in-memory fetch from https://www.nseix.com (zero stray downloaded files):
- Live market watch: /api/streamer-market-watch/ (all active GIFT contracts & tokens)
- Live 5-depth order book + last 5 trades + intraday graph: /api/streamer-market-depth-data/{token}
- Official Combined OI + Delta CSV (auto-fallback for holidays):
    /api/content/daily_report/G_COMBINED_OI_DDMMYYYY.csv
- Official Daily Settlement Prices CSV:
    /api/content/daily_report/G_T_DSP_INDEX_DDMMYYYY.csv

Runs our verified TBTLimitOrderBook math engine (OBI, VWMP, Spread, Market Impact)
on the REAL LIVE GIFT Nifty 5-depth book and stores everything cleanly in:
- data/nifty_gift_live_master.xlsx (5 styled sheets)
- data/nifty_microstructure.duckdb (adds 6 GIFT Nifty tables)
- data/parquet/gift_*.parquet
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import time
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import requests
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from orderbook_engine import TBTLimitOrderBook, TBTMessage

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PARQUET_DIR = DATA_DIR / "parquet"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
XLSX_PATH = DATA_DIR / "nifty_gift_live_master.xlsx"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseix.com/",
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
    pos_font = Font(color="0B6E4F", bold=True)
    neg_font = Font(color="B42318", bold=True)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(max(1, ws.max_column))}{max(1, ws.max_row)}"
    for c in range(1, ws.max_column + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill = hdr_fill
        cell.font = hdr_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 25
    col_names = [str(ws.cell(row=1, column=c).value or "").lower() for c in range(1, ws.max_column + 1)]
    sig_cols = {i + 1 for i, n in enumerate(col_names) if any(k in n for k in ("change", "chg", "gap", "obi", "skew"))}
    for r in range(2, ws.max_row + 1):
        if r % 2 == 0:
            for c in range(1, ws.max_column + 1):
                ws.cell(row=r, column=c).fill = zebra
        for c in sig_cols:
            cell = ws.cell(row=r, column=c)
            if isinstance(cell.value, (int, float)):
                if cell.value > 0:
                    cell.font = pos_font
                elif cell.value < 0:
                    cell.font = neg_font
    for idx, col in enumerate(df.columns, start=1):
        ml = len(str(col))
        for r in range(2, min(ws.max_row + 1, 50)):
            v = ws.cell(row=r, column=idx).value
            if v is not None:
                ml = max(ml, len(str(v)))
        ws.column_dimensions[get_column_letter(idx)].width = min(48, max(12, ml + 3))


def fetch_daily_report_csv(session: requests.Session, prefix: str, ref_date: dt.date | None = None) -> tuple[str | None, str]:
    start = ref_date or dt.date.today()
    for offset in range(7):
        d = start - dt.timedelta(days=offset)
        tag = d.strftime("%d%m%Y")
        url = f"https://www.nseix.com/api/content/daily_report/{prefix}_{tag}.csv"
        try:
            r = session.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 200 and len(r.content) > 500:
                return d.isoformat(), r.text
        except Exception:
            continue
    return None, ""


def parse_combined_oi(csv_text: str, report_date: str) -> pd.DataFrame:
    if not csv_text:
        return pd.DataFrame()
    lines = [ln for ln in csv_text.splitlines() if ln.strip()]
    rows = []
    # Line 0 is summary header; lines 1+ are: INST,SYMBOL,EXPIRY,STRIKE,OPT_TYPE,DELTA,OI,COMBINED_OI
    for ln in lines[1:]:
        parts = [p.strip() for p in ln.split(",")]
        if len(parts) < 8:
            continue
        sym = parts[1]
        if sym not in {"NIFTY", "BANKNIFTY", "FINNIFTY", "NIFTYIT", "MIDCPNIFTY"}:
            continue
        rows.append(
            {
                "report_date": report_date,
                "instrument": parts[0],
                "symbol": sym,
                "expiry": parts[2],
                "strike": _to_float(parts[3]),
                "option_type": parts[4],
                "official_delta": _to_float(parts[5]),
                "open_interest": int(_to_float(parts[6])),
                "combined_oi": int(_to_float(parts[7])),
            }
        )
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values("combined_oi", ascending=False).reset_index(drop=True)
    return df


def parse_settlement_prices(csv_text: str) -> pd.DataFrame:
    if not csv_text:
        return pd.DataFrame()
    reader = csv.DictReader(io.StringIO(csv_text))
    rows = []
    for r in reader:
        sym = (r.get("SYMBOL") or "").strip()
        inst = (r.get("INSTRUMENT TYPE") or "").strip()
        if sym not in {"NIFTY", "BANKNIFTY", "FINNIFTY"} or inst != "FUTIDX":
            continue
        rows.append(
            {
                "date": (r.get("DATE") or "").strip(),
                "instrument": inst,
                "symbol": sym,
                "expiry": (r.get("EXPIRY DATE") or "").strip(),
                "settlement_price": _to_float(r.get("SETTLEMENT PRICE")),
            }
        )
    return pd.DataFrame(rows)


def main() -> None:
    t0 = time.perf_counter()
    session = requests.Session()
    try:
        session.get("https://www.nseix.com/", headers=HEADERS, timeout=10)
    except Exception:
        pass

    # 1. Market status + live market watch
    mkt_status = session.get("https://www.nseix.com/api/derivatives-market-status", headers=HEADERS, timeout=10).json()
    mw = session.get("https://www.nseix.com/api/streamer-market-watch/", headers=HEADERS, timeout=15).json()

    nifty_futs = []
    for item in mw.get("MBP_data_Market_Watch", []):
        td = (item.get("token_data") or [{}])[0]
        if td.get("INSTRUMENTTYPE") == "FUTIDX" and td.get("SYMBOL") == "NIFTY":
            nifty_futs.append({"token": item["token_number"], **td})
    if not nifty_futs:
        raise RuntimeError("No live GIFT NIFTY futures found in NSEIX market watch.")

    near_gift = nifty_futs[0]
    token = near_gift["token"]

    # 2. Fetch LIVE 5-depth order book + last 5 trades + intraday graph!
    dp = session.get(f"https://www.nseix.com/api/streamer-market-depth-data/{token}", headers=HEADERS, timeout=15).json()
    depth_row = (dp.get("market_depth_data", {}).get("token_market_depth_data") or [{}])[0]
    syn_row = (dp.get("contract_synopsis_data", {}).get("token_market_contract_synopsis_data") or [{}])[0]
    trade_row = (dp.get("market_book_data", {}).get("token_trade_data") or [{}])[0]
    graph_pts = dp.get("market_graph_data", {}).get("data", [])

    # Feed REAL LIVE 5-depth order book into our verified TBTLimitOrderBook math engine!
    lob = TBTLimitOrderBook(symbol=f"GIFTNIFTY_{near_gift['EXPIRYDATE']}", lot_size=1)
    book_rows = []
    seq = 1
    ts_now = int(time.time() * 1000)
    for lv in range(1, 6):
        bp = _to_float(depth_row.get(f"BIDPRICE_{lv}"))
        bq = int(_to_float(depth_row.get(f"BQTY_{lv}")))
        bn = int(_to_float(depth_row.get(f"B_BIDS_{lv}")))
        ap = _to_float(depth_row.get(f"ASKPRICE_{lv}"))
        aq = int(_to_float(depth_row.get(f"AQTY_{lv}")))
        an = int(_to_float(depth_row.get(f"A_BIDS_{lv}")))
        if bp > 0 and bq > 0:
            lob.process(TBTMessage(seq, ts_now, "N", "B", bp, bq, f"GB{lv}"))
            seq += 1
        if ap > 0 and aq > 0:
            lob.process(TBTMessage(seq, ts_now, "N", "A", ap, aq, f"GA{lv}"))
            seq += 1
        book_rows.append(
            {
                "level": lv,
                "bid_orders": bn,
                "bid_qty": bq,
                "bid_price": bp,
                "ask_price": ap,
                "ask_qty": aq,
                "ask_orders": an,
            }
        )
    book_df = pd.DataFrame(book_rows)
    snap = lob.snapshot(seq=seq, ts_ms=ts_now)
    imp_buy1 = lob.compute_market_impact(1, "BUY")
    imp_sell1 = lob.compute_market_impact(1, "SELL")

    # Last 5 trades
    trades_rows = []
    for lv in range(1, 6):
        if trade_row.get(f"LTT_{lv}"):
            trades_rows.append(
                {
                    "trade_rank": lv,
                    "timestamp": trade_row.get(f"LTT_{lv}"),
                    "price": _to_float(trade_row.get(f"LTP_{lv}")),
                    "qty": int(_to_float(trade_row.get(f"LTV_{lv}"))),
                }
            )
    trades_df = pd.DataFrame(trades_rows)

    # Intraday graph
    graph_df = pd.DataFrame(
        [
            {
                "ts_ms": p[0],
                "time_ist": dt.datetime.fromtimestamp(p[0] / 1000.0, tz=dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M:%S"),
                "price": p[1],
            }
            for p in graph_pts
        ]
    )

    # Compare vs NSE Domestic Nifty 50 Spot Close from DuckDB
    con_ro = duckdb.connect(str(DB_PATH), read_only=True)
    dom_spot = float(
        con_ro.execute("SELECT last FROM macro_catalysts WHERE ticker='NIFTY 50'").fetchone()[0]
    )
    con_ro.close()
    gift_ltp = _to_float(syn_row.get("PRICE") or near_gift.get("LASTPRICE"))
    implied_gap_pts = round(gift_ltp - dom_spot, 2)
    implied_gap_pct = round((implied_gap_pts / dom_spot) * 100.0, 2) if dom_spot > 0 else 0.0

    # 3. Official daily CSV reports (in memory!)
    oi_date, oi_csv = fetch_daily_report_csv(session, "G_COMBINED_OI")
    oi_df = parse_combined_oi(oi_csv, oi_date or "")

    dsp_date, dsp_csv = fetch_daily_report_csv(session, "G_T_DSP_INDEX")
    dsp_df = parse_settlement_prices(dsp_csv)

    # Also compare yesterday's GIFT Nifty rollover (Dec -> Jan)
    prev_oi_date = None
    roll_note = "N/A"
    if oi_date:
        prev_ref = dt.date.fromisoformat(oi_date) - dt.timedelta(days=1)
        prev_oi_date, prev_oi_csv = fetch_daily_report_csv(session, "G_COMBINED_OI", prev_ref)
        prev_oi_df = parse_combined_oi(prev_oi_csv, prev_oi_date or "")
        if not oi_df.empty and not prev_oi_df.empty:
            cur_f = oi_df[(oi_df["instrument"] == "FUTIDX") & (oi_df["symbol"] == "NIFTY")]
            prv_f = prev_oi_df[(prev_oi_df["instrument"] == "FUTIDX") & (prev_oi_df["symbol"] == "NIFTY")]
            merged_f = cur_f[["expiry", "open_interest"]].merge(
                prv_f[["expiry", "open_interest"]], on="expiry", suffixes=("_cur", "_prev"), how="outer"
            ).fillna(0)
            roll_parts = [
                f"{r['expiry']}: {int(r['open_interest_cur']):,d} ({int(r['open_interest_cur']-r['open_interest_prev']):+,d})"
                for _, r in merged_f.iterrows()
            ]
            roll_note = " | ".join(roll_parts)

    summary_rows = [
        {"metric": "Market Status", "value": mkt_status.get("marketstatus"), "notes": "Live NSE IX GIFT City"},
        {"metric": "Contract / Token", "value": f"GIFT NIFTY {near_gift['EXPIRYDATE']} (token {token})", "notes": "Near-month active futures"},
        {"metric": "GIFT Nifty Live LTP", "value": f"{gift_ltp:.2f}", "notes": f"Time: {syn_row.get('TIME')} | Change: {syn_row.get('CHANGE')} ({syn_row.get('PERCHANGE')}%)"},
        {"metric": "Domestic Nifty 50 Spot Close", "value": f"{dom_spot:.2f}", "notes": "NSE previous cash close"},
        {"metric": "Implied Opening Gap (pts / %)", "value": f"{implied_gap_pts:+.2f} pts ({implied_gap_pct:+.2f}%)", "notes": "GIFT LTP minus domestic Spot close"},
        {"metric": "GIFT Live Best Bid / Ask", "value": f"{snap['best_bid']:.2f} / {snap['best_ask']:.2f}", "notes": f"Spread: {snap['spread_pts']:.2f} pts"},
        {"metric": "GIFT Live Mid / VWMP (Micro-Price)", "value": f"{snap['mid_price']:.2f} / {snap['vwmp']:.4f}", "notes": f"VWMP Skew: {snap['vwmp_skew_pts']:+.4f} pts"},
        {"metric": "GIFT Live OBI (L1 / L5)", "value": f"{snap['obi_l1']:+.4f} / {snap['obi_l5']:+.4f}", "notes": "Real exchange 5-depth imbalance"},
        {"metric": "1-Lot Buy / Sell Impact (bps)", "value": f"BUY {imp_buy1.get('impact_bps')} / SELL {imp_sell1.get('impact_bps')} bps", "notes": "From live 5-depth book"},
        {"metric": "GIFT Session OHLC / VWAP", "value": f"O {syn_row.get('OPEN')} / H {syn_row.get('HIGH')} / L {syn_row.get('LOW')}", "notes": f"Avg: {syn_row.get('AVG')} | Vol: {syn_row.get('VOLUME')}"},
        {"metric": f"GIFT Futures Rollover ({prev_oi_date} -> {oi_date})", "value": roll_note, "notes": "From official G_COMBINED_OI CSV"},
    ]
    summary_df = pd.DataFrame(summary_rows)

    # Save Parquet + DuckDB (and mark GIFT Nifty gap CLOSED in gaps_status_matrix!)
    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB_PATH))
    try:
        for tname, tdf in [
            ("gift_nifty_summary", summary_df),
            ("gift_nifty_live_book", book_df),
            ("gift_nifty_live_trades", trades_df),
            ("gift_nifty_intraday_graph", graph_df),
            ("gift_combined_oi", oi_df),
            ("gift_settlement_prices", dsp_df),
        ]:
            if tdf.empty:
                continue
            tdf.to_parquet(PARQUET_DIR / f"{tname}.parquet", index=False)
            con.register("_tmp", tdf)
            con.execute(f"CREATE OR REPLACE TABLE {tname} AS SELECT * FROM _tmp")
            con.unregister("_tmp")

        # Update gaps_status_matrix cleanly
        con.execute(
            """
            UPDATE gaps_status_matrix
            SET status = 'PARTIAL (GIFT LIVE CLOSED!)',
                detail = 'Live GIFT Nifty + 5-depth book + official OI/Settlement CLOSED via nseix.com; domestic equity L2/TBT still needs broker WS'
            WHERE gap LIKE '%GIFT Nifty%'
            """
        )
        total_tables = len(con.execute("SHOW TABLES").fetchall())
    finally:
        con.close()

    # Save styled Excel workbook
    sheets = {
        "01_GIFT_Live_Summary": summary_df,
        "02_GIFT_Live_5Depth_Book": book_df,
        "03_GIFT_Last5_Trades": trades_df,
        "04_GIFT_Combined_OI": oi_df.head(500),
        "05_GIFT_Settlement_Prices": dsp_df,
    }
    with pd.ExcelWriter(XLSX_PATH, engine="openpyxl") as writer:
        for sname, sdf in sheets.items():
            if sdf.empty:
                continue
            ename = sname[:31]
            sdf.to_excel(writer, sheet_name=ename, index=False)
            _style_sheet(writer.sheets[ename], sdf)

    elapsed = time.perf_counter() - t0
    print(f"=== GIFT NIFTY LIVE + DAILY REPORTS BUILT in {elapsed:.2f}s ===")
    print(f"Excel:  {XLSX_PATH} ({XLSX_PATH.stat().st_size:,} bytes, {len(sheets)} sheets)")
    print(f"DuckDB: {DB_PATH} (now {total_tables} tables total!)")
    for r in summary_rows:
        print(f"  {r['metric']:42} -> {r['value']}  ({r['notes']})")


if __name__ == "__main__":
    main()
