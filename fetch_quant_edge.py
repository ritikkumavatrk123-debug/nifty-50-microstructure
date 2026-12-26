"""Live Free Official Quantitative Edge Feeds -> DuckDB (100% REAL DATA + BACKUPS).

Fetches:
  1. Multi-Index Dynamic Option Chains (NIFTY, BANKNIFTY, FINNIFTY — ALL near 3 forward expiries)
     via NSE `option-chain-v3` + `NextApi` dropdown failover -> `multi_index_oc_summary`, `multi_index_oc_gex`
  2. NSE F&O Ban List (`fo_secban.csv`) -> `fo_secban`
  3. NSE Combine OI & MWPL % (`combineoi.zip`, extracted purely in RAM!) -> `fo_mwpl_combineoi`
  4. NSE Pre-Open Market Imbalance (`cmPreOpenApi`) -> `nse_preopen_summary`, `nse_preopen_top`
  5. India VIX 1Y IV Rank & IV Percentile + DXY (`^INDIAVIX`, `DX-Y.NYB`, DuckDB backup) -> `india_vix_iv_rank`
  6. NSE Corporate Shareholding Master (dynamic 1Y rolling dates) -> `nse_shareholding_master`
  7. Index Rebalancing Calendars (Nifty Indices HTML + MSCI `ir_dates.pdf`) -> `index_rebalancing_calendar`
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
import re
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import pymupdf
import requests
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"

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

LOT_SIZES = {"NIFTY": 65, "BANKNIFTY": 30, "FINNIFTY": 60}


def _session() -> requests.Session:
    s = requests.Session()
    try:
        s.get("https://www.nseindia.in/", headers=HEADERS, timeout=6)
    except Exception:
        pass
    return s


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _bs_gamma(S: float, K: float, T: float, r: float, sigma: float) -> float:
    if S <= 0 or K <= 0 or T <= 0 or sigma <= 0:
        return 0.0
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    return _norm_pdf(d1) / (S * sigma * math.sqrt(T))


def _save_df(con: duckdb.DuckDBPyConnection, table: str, df: pd.DataFrame) -> None:
    if df is None or df.empty:
        return
    con.register("t_tmp", df)
    con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM t_tmp")
    con.unregister("t_tmp")


def fetch_multi_index_option_chains(s: requests.Session, con: duckdb.DuckDBPyConnection) -> None:
    """Dynamically fetch ALL top 3 forward expiries for NIFTY, BANKNIFTY & FINNIFTY."""
    now = dt.datetime.now().date()
    summary_rows: list[dict[str, Any]] = []
    gex_rows: list[dict[str, Any]] = []
    r_rate = 0.06

    for sym in ("NIFTY", "BANKNIFTY", "FINNIFTY"):
        lot = LOT_SIZES.get(sym, 65)
        expiries: list[str] = []
        try:
            dr = s.get(
                f"https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi?functionName=getOptionChainDropdown&symbol={sym}",
                headers=HEADERS,
                timeout=10,
            )
            if dr.status_code == 200:
                expiries = (dr.json().get("expiryDates") or [])[:3]
        except Exception:
            pass
        if not expiries:
            continue

        for exp in expiries:
            try:
                url = f"https://www.nseindia.in/api/option-chain-v3?type=Indices&symbol={sym}&expiry={requests.utils.quote(exp)}"
                r = s.get(url, headers=HEADERS, timeout=12)
                if r.status_code != 200:
                    continue
                j = r.json()
                data = (j.get("records") or {}).get("data") or []
                spot = float((j.get("records") or {}).get("underlyingValue") or 0.0)
                if not data or spot <= 0:
                    continue
                exp_dt = dt.datetime.strptime(exp, "%d-%b-%Y").date()
                dte = max(1, (exp_dt - now).days)
                T = dte / 365.0

                tot_ce_oi = tot_pe_oi = 0.0
                net_gex_tot = 0.0
                call_wall_k = put_wall_k = None
                call_wall_oi = put_wall_oi = -1.0
                atm_k = min((float(x.get("strikePrice") or 0) for x in data), key=lambda k: abs(k - spot))
                atm_iv = None
                atm_straddle = None

                strike_recs = []
                for item in data:
                    k = float(item.get("strikePrice") or 0)
                    ce = item.get("CE") or {}
                    pe = item.get("PE") or {}
                    ce_oi = float(ce.get("openInterest") or 0)
                    pe_oi = float(pe.get("openInterest") or 0)
                    ce_iv = float(ce.get("impliedVolatility") or 0)
                    pe_iv = float(pe.get("impliedVolatility") or 0)
                    ce_ltp = float(ce.get("lastPrice") or 0)
                    pe_ltp = float(pe.get("lastPrice") or 0)
                    tot_ce_oi += ce_oi
                    tot_pe_oi += pe_oi
                    if ce_oi > call_wall_oi:
                        call_wall_oi, call_wall_k = ce_oi, k
                    if pe_oi > put_wall_oi:
                        put_wall_oi, put_wall_k = pe_oi, k
                    if k == atm_k:
                        ivs = [v for v in (ce_iv, pe_iv) if v > 0]
                        atm_iv = round(sum(ivs) / len(ivs), 2) if ivs else None
                        atm_straddle = round(ce_ltp + pe_ltp, 2)

                    sig_c = (ce_iv / 100.0) if ce_iv > 1.0 else (atm_iv or 14.0) / 100.0
                    sig_p = (pe_iv / 100.0) if pe_iv > 1.0 else (atm_iv or 14.0) / 100.0
                    gc = _bs_gamma(spot, k, T, r_rate, sig_c)
                    gp = _bs_gamma(spot, k, T, r_rate, sig_p)
                    gex_cr = ((ce_oi * gc) - (pe_oi * gp)) * lot * (spot ** 2) * 0.01 * 1e-7
                    net_gex_tot += gex_cr
                    strike_recs.append({
                        "symbol": sym, "expiry": exp, "strike": k,
                        "ce_oi": ce_oi, "pe_oi": pe_oi, "ce_iv": ce_iv, "pe_iv": pe_iv,
                        "net_gex_cr": round(gex_cr, 2),
                    })

                pcr = round(tot_pe_oi / tot_ce_oi, 3) if tot_ce_oi > 0 else None
                summary_rows.append({
                    "symbol": sym,
                    "expiry": exp,
                    "dte": dte,
                    "spot": round(spot, 2),
                    "lot_size": lot,
                    "pcr_oi": pcr,
                    "total_ce_oi": int(tot_ce_oi),
                    "total_pe_oi": int(tot_pe_oi),
                    "call_wall": call_wall_k,
                    "put_wall": put_wall_k,
                    "atm_strike": atm_k,
                    "atm_iv_pct": atm_iv,
                    "atm_straddle_pts": atm_straddle,
                    "net_gex_cr": round(net_gex_tot, 2),
                    "gamma_regime": "POSITIVE (PINNING)" if net_gex_tot >= 0 else "NEGATIVE (TREND)",
                    "updated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
                })
                # Keep ATM +- 15% strikes for fast storage
                gex_rows.extend([z for z in strike_recs if abs(z["strike"] - spot) <= spot * 0.08])
            except Exception as e:
                print(f"WARN OC {sym} {exp}: {e}")

    _save_df(con, "multi_index_oc_summary", pd.DataFrame(summary_rows))
    _save_df(con, "multi_index_oc_gex", pd.DataFrame(gex_rows))
    print(f"OC v3 MULTI-INDEX: {len(summary_rows)} expiry snapshots across NIFTY/BANKNIFTY/FINNIFTY ({len(gex_rows)} strike rows)")


def fetch_fo_ban_and_mwpl(s: requests.Session, con: duckdb.DuckDBPyConnection) -> None:
    # 1. F&O Ban List
    ban_rows = []
    try:
        r = s.get("https://nsearchives.nseindia.com/content/fo/fo_secban.csv", headers=HEADERS, timeout=10)
        if r.status_code == 200:
            lines = [ln.strip() for ln in r.text.splitlines() if ln.strip()]
            trade_dt = lines[0].split("Date")[-1].strip(" :") if lines else ""
            for ln in lines[1:]:
                parts = [p.strip() for p in ln.split(",")]
                if len(parts) >= 2 and parts[1]:
                    ban_rows.append({"trade_date": trade_dt, "symbol": parts[1].upper(), "status": "IN_BAN"})
    except Exception as e:
        print(f"WARN fo_secban: {e}")
    if ban_rows:
        _save_df(con, "fo_secban", pd.DataFrame(ban_rows))
    else:
        con.execute("CREATE OR REPLACE TABLE fo_secban (trade_date VARCHAR, symbol VARCHAR, status VARCHAR)")
    print(f"FO BAN LIST: {len(ban_rows)} stocks in ban -> {[x['symbol'] for x in ban_rows]}")

    # 2. combineoi.zip (MWPL % & Combined OI — strictly in RAM!)
    try:
        r = s.get("https://nsearchives.nseindia.com/content/nsccl/combineoi.zip", headers=HEADERS, timeout=15)
        if r.status_code == 200:
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                csv_name = next((n for n in zf.namelist() if n.lower().endswith(".csv")), None)
                if csv_name:
                    raw = zf.read(csv_name)
                    df = pd.read_csv(io.BytesIO(raw))
                    df.columns = [re.sub(r"[^a-z0-9]+", "_", c.strip().lower()).strip("_") for c in df.columns]
                    mwpl_col = next((c for c in df.columns if "mwpl" in c), None)
                    oi_col = next((c for c in df.columns if "open_interest" in c or c.endswith("_oi")), None)
                    if mwpl_col and oi_col:
                        mw = pd.to_numeric(df[mwpl_col], errors="coerce")
                        oi = pd.to_numeric(df[oi_col], errors="coerce")
                        df["mwpl_util_pct"] = np.where(mw > 0, (oi / mw * 100.0).round(2), np.nan)
                        df = df.sort_values("mwpl_util_pct", ascending=False)
                    df["source_file"] = csv_name
                    _save_df(con, "fo_mwpl_combineoi", df)
                    print(f"MWPL COMBINEOI: {len(df)} rows from {csv_name}")
    except Exception as e:
        print(f"WARN combineoi.zip: {e}")


def fetch_preopen(s: requests.Session, con: duckdb.DuckDBPyConnection) -> None:
    try:
        r = s.get(
            "https://www.nseindia.in/api/NextApi/apiClient/cmPreOpenApi?functionName=getPreOpenData&category=ALL&symbol=",
            headers=HEADERS,
            timeout=15,
        )
        if r.status_code == 200:
            j = r.json()
            rows = j.get("data") or []
            tot_buy = tot_sell = 0.0
            parsed = []
            for x in rows:
                md = x.get("metadata") or x
                sym = md.get("symbol") or x.get("symbol")
                if not sym:
                    continue
                tb = float(x.get("detail", {}).get("preOpenMarket", {}).get("totalBuyQuantity") or x.get("totalBuyQuantity") or 0)
                ts = float(x.get("detail", {}).get("preOpenMarket", {}).get("totalSellQuantity") or x.get("totalSellQuantity") or 0)
                tot_buy += tb
                tot_sell += ts
                parsed.append({
                    "symbol": str(sym).upper(),
                    "last_price": float(md.get("lastPrice") or md.get("iep") or 0),
                    "p_change": float(md.get("pChange") or 0),
                    "final_qty": float(md.get("finalQuantity") or 0),
                    "total_buy_qty": tb,
                    "total_sell_qty": ts,
                })
            sum_df = pd.DataFrame([{
                "advances": int(j.get("advances") or 0),
                "declines": int(j.get("declines") or 0),
                "unchanged": int(j.get("unchanged") or 0),
                "total_value_cr": round(float(j.get("totalValue") or 0) * 1e-7, 2),
                "total_buy_qty": int(tot_buy),
                "total_sell_qty": int(tot_sell),
                "updated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
            }])
            _save_df(con, "nse_preopen_summary", sum_df)
            if parsed:
                pdf = pd.DataFrame(parsed).sort_values("final_qty", ascending=False).head(100)
                _save_df(con, "nse_preopen_top", pdf)
            print(f"PRE-OPEN: {len(parsed)} stocks | Adv {j.get('advances')} / Dec {j.get('declines')}")
    except Exception as e:
        print(f"WARN pre-open: {e}")


def fetch_iv_rank_and_dxy(con: duckdb.DuckDBPyConnection) -> None:
    """Real 1Y India VIX IV Rank & IV Percentile + US DXY (with DuckDB fallback)."""
    vix_vals: list[float] = []
    dates: list[str] = []
    try:
        j = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/%5EINDIAVIX?range=1y&interval=1d",
            headers={"User-Agent": HEADERS["User-Agent"]},
            timeout=10,
        ).json()
        res = j["chart"]["result"][0]
        ts = res["timestamp"]
        cl = res["indicators"]["quote"][0]["close"]
        for t, c in zip(ts, cl):
            if c is not None:
                dates.append(dt.datetime.fromtimestamp(t).strftime("%Y-%m-%d"))
                vix_vals.append(round(float(c), 2))
    except Exception:
        pass

    # Backup from DuckDB nifty_macro_history_10y if Yahoo offline
    if len(vix_vals) < 30:
        try:
            b = con.execute("SELECT date, india_vix FROM nifty_macro_history_10y WHERE india_vix IS NOT NULL ORDER BY date DESC LIMIT 252").df()
            if not b.empty:
                b = b.iloc[::-1]
                dates = b["date"].astype(str).tolist()
                vix_vals = b["india_vix"].astype(float).tolist()
        except Exception:
            pass

    dxy_last = None
    try:
        j = requests.get(
            "https://query1.finance.yahoo.com/v8/finance/chart/DX-Y.NYB?range=5d&interval=1d",
            headers={"User-Agent": HEADERS["User-Agent"]},
            timeout=10,
        ).json()
        dxy_last = round(float(j["chart"]["result"][0]["meta"]["regularMarketPrice"]), 2)
    except Exception:
        pass

    if vix_vals:
        arr = np.array(vix_vals, dtype=float)
        cur = float(arr[-1])
        mn, mx = float(arr.min()), float(arr.max())
        ivr = round((cur - mn) / max(0.01, mx - mn) * 100.0, 1)
        ivp = round(float((arr <= cur).mean() * 100.0), 1)
        sig = "CHEAP_IV (BUYING OK)" if ivr < 30 else ("MODERATE_IV (SPREADS)" if ivr < 65 else "EXPENSIVE_IV (AVOID NAKED BUYS)")
        df_iv = pd.DataFrame([{
            "as_of_date": dates[-1] if dates else "",
            "current_vix": round(cur, 2),
            "vix_1y_low": round(mn, 2),
            "vix_1y_high": round(mx, 2),
            "vix_1y_median": round(float(np.median(arr)), 2),
            "iv_rank_pct": ivr,
            "iv_percentile_pct": ivp,
            "option_buyer_signal": sig,
            "dxy_last": dxy_last,
            "samples": len(vix_vals),
            "updated_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M IST"),
        }])
        _save_df(con, "india_vix_iv_rank", df_iv)
        print(f"IV RANK: VIX={cur:.2f} | IVR={ivr}% | IVP={ivp}% | DXY={dxy_last} | {sig}")


def fetch_shareholding_master(s: requests.Session, con: duckdb.DuckDBPyConnection) -> None:
    """Dynamic 1-year rolling NSE Shareholding Master (Promoter, Public, Trust)."""
    to_d = dt.date.today()
    fr_d = to_d - dt.timedelta(days=365)
    url = (
        "https://www.nseindia.in/api/corporate-share-holdings-master"
        f"?index=equities&from_date={fr_d.strftime('%d-%m-%Y')}&to_date={to_d.strftime('%d-%m-%Y')}"
    )
    try:
        r = s.get(url, headers=HEADERS, timeout=20)
        if r.status_code == 200:
            raw = r.json() or []
            if raw:
                df = pd.DataFrame(raw)
                keep = [c for c in ("symbol", "name", "date", "broadcastDate", "pr_and_prgrp", "public_val", "employeeTrusts", "revisedDate", "xbrl") if c in df.columns]
                df = df[keep].copy()
                # Keep latest filing per symbol
                df = df.drop_duplicates(subset=["symbol"], keep="first").reset_index(drop=True)
                _save_df(con, "nse_shareholding_master", df)
                print(f"SHAREHOLDING MASTER: {len(df)} unique NSE companies cached (rolling 1Y)")
    except Exception as e:
        print(f"WARN shareholding-master: {e}")


def fetch_rebalancing_calendar(s: requests.Session, con: duckdb.DuckDBPyConnection) -> None:
    rows: list[dict[str, Any]] = []
    # 1. Nifty Indices HTML schedule
    try:
        r = s.get("https://www.niftyindices.com/resources/index-rebalancing-schedule", headers={"User-Agent": HEADERS["User-Agent"]}, timeout=12)
        if r.status_code == 200:
            soup = BeautifulSoup(r.content, "html.parser")
            for tr in soup.find_all("tr")[:30]:
                cols = [td.get_text(" ", strip=True) for td in tr.find_all(["th", "td"])]
                if len(cols) >= 2 and any(k in " ".join(cols).lower() for k in ("nifty", "march", "september", "june", "december", "semi", "quarter")):
                    rows.append({"source": "NIFTY_INDICES", "item": " | ".join(cols)[:220]})
    except Exception as e:
        print(f"WARN nifty rebal: {e}")

    # 2. MSCI Index Review dates PDF via PyMuPDF
    try:
        r = s.get("https://www.msci.com/eqb/pressreleases/archive/ir_dates.pdf", headers={"User-Agent": HEADERS["User-Agent"]}, timeout=12)
        if r.status_code == 200 and r.content.startswith(b"%PDF"):
            doc = pymupdf.open(stream=r.content, filetype="pdf")
            txt = "\n".join(pg.get_text("text") for pg in doc)
            doc.close()
            for ln in txt.splitlines():
                ls = ln.strip()
                if any(m in ls for m in ("February", "May", "August", "November", "2026", "2027")) and len(ls) > 12:
                    rows.append({"source": "MSCI_REVIEW_PDF", "item": ls[:220]})
    except Exception as e:
        print(f"WARN msci pdf: {e}")

    if rows:
        _save_df(con, "index_rebalancing_calendar", pd.DataFrame(rows[:60]))
        print(f"REBALANCING CALENDAR: {min(len(rows), 60)} rows saved")


def main() -> None:
    s = _session()
    con = duckdb.connect(str(DB_PATH))
    try:
        fetch_multi_index_option_chains(s, con)
        fetch_fo_ban_and_mwpl(s, con)
        fetch_preopen(s, con)
        fetch_iv_rank_and_dxy(con)
        fetch_shareholding_master(s, con)
        fetch_rebalancing_calendar(s, con)
    finally:
        con.close()
    print("FETCH_QUANT_EDGE COMPLETE.")


if __name__ == "__main__":
    main()
