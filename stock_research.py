"""All-NSE Moneycontrol-Style Stock Research Backend (100% REAL LIVE DATA).

Covers ALL 2,200+ NSE listed stocks (via official EQUITY_L.csv) with:
  - Instant autocomplete search
  - Official NSE `getSymbolData` (price, FFMC, IWF, delivery %, impact cost, margins, bands, 5-depth book)
  - Official NSE `getSymbolDerivativesData` (futures term structure + option OI walls & PCR for F&O stocks)
  - Yahoo Finance `{SYMBOL}.NS` (fundamentals, ratios, analyst targets, shareholding, quarterly/annual financials, profile)
  - Multi-timeframe price chart (`1mo`, `3mo`, `6mo`, `1y`, `5y`) + SMA 20 / 50 / 200
  - Local DuckDB context (Nifty 50 rank/weight/beta/sensitivity + Bulk/Block/Short/SAST deals + news)
  - Live stock-specific Google News RSS headlines
"""

from __future__ import annotations

import concurrent.futures
import csv
import datetime as dt
import io
import math
import re
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

import stock_opinion
import stock_snowflake

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"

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

_lock = threading.Lock()
_equity_list: list[dict[str, str]] = []
_equity_loaded_at: float = 0.0
_dossier_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 60.0


def _clean_num(val: Any, scale: float = 1.0, digits: int = 2) -> float | None:
    if val is None:
        return None
    try:
        f = float(str(val).replace(",", "").strip())
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f * scale, digits)
    except (TypeError, ValueError):
        return None


def load_nse_equity_list(force: bool = False) -> list[dict[str, str]]:
    global _equity_list, _equity_loaded_at
    with _lock:
        if _equity_list and not force and (time.time() - _equity_loaded_at < 86400):
            return _equity_list
    loaded: list[dict[str, str]] = []
    try:
        r = requests.get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv", headers=HEADERS, timeout=15)
        if r.status_code == 200 and "SYMBOL" in r.text:
            for row in csv.DictReader(io.StringIO(r.text)):
                cl = {k.strip(): (v or "").strip() for k, v in row.items() if k}
                sym = cl.get("SYMBOL", "").upper()
                if sym:
                    loaded.append(
                        {
                            "symbol": sym,
                            "name": cl.get("NAME OF COMPANY", sym),
                            "series": cl.get("SERIES", "EQ"),
                            "listing_date": cl.get("DATE OF LISTING", ""),
                            "isin": cl.get("ISIN NUMBER", ""),
                            "face_value": cl.get("FACE VALUE", ""),
                        }
                    )
    except Exception:
        pass

    # Fallback to local Nifty 50 CSV if archive unreachable
    if not loaded and (DATA_DIR / "ind_nifty50list.csv").exists():
        with (DATA_DIR / "ind_nifty50list.csv").open("r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                loaded.append(
                    {
                        "symbol": row["Symbol"].strip().upper(),
                        "name": row["Company Name"].strip(),
                        "series": row.get("Series", "EQ").strip(),
                        "listing_date": "",
                        "isin": row.get("ISIN Code", "").strip(),
                        "face_value": "",
                    }
                )
    with _lock:
        if loaded:
            _equity_list = loaded
            _equity_loaded_at = time.time()
    return _equity_list


def search_stocks(query: str, limit: int = 15) -> list[dict[str, str]]:
    q = (query or "").strip().upper()
    stocks = load_nse_equity_list()
    if not q:
        defaults = ["RELIANCE", "HDFCBANK", "ICICIBANK", "ETERNAL", "TCS", "INFY", "BHARTIARTL", "LT", "SBIN", "BAJFINANCE"]
        by_sym = {s["symbol"]: s for s in stocks}
        return [by_sym[d] for d in defaults if d in by_sym]

    exact, prefix, contains_sym, contains_name = [], [], [], []
    for s in stocks:
        sym = s["symbol"]
        nm = s["name"].upper()
        if sym == q:
            exact.append(s)
        elif sym.startswith(q):
            prefix.append(s)
        elif q in sym:
            contains_sym.append(s)
        elif q in nm:
            contains_name.append(s)
    hits = (exact + prefix + contains_sym + contains_name)[:limit]
    # Prepend matching NSE Indices so users can search NIFTY 50 / BANKNIFTY / FINNIFTY directly
    if any(k in q for k in ("NIFTY", "BANK", "FIN", "IDX", "INDEX", "IT")):
        idx_entries = [
            {"symbol": "NIFTY50", "name": "NIFTY 50 Benchmark Index · Kautilya Desk", "series": "INDEX"},
            {"symbol": "BANKNIFTY", "name": "NIFTY BANK Index · Live & Desk Context", "series": "INDEX"},
            {"symbol": "FINNIFTY", "name": "NIFTY FINANCIAL SERVICES Index", "series": "INDEX"},
            {"symbol": "NIFTYIT", "name": "NIFTY IT Sector Index", "series": "INDEX"},
        ]
        idx_hits = [e for e in idx_entries if q in e["symbol"] or q in e["name"].upper() or q in ("IDX", "INDEX")]
        hits = (idx_hits + hits)[:limit]
    return hits


def _fetch_nse_quote(symbol: str) -> dict[str, Any]:
    s = requests.Session()
    try:
        s.get("https://www.nseindia.in/", headers=HEADERS, timeout=6)
    except Exception:
        pass
    for series in ("EQ", "BE"):
        url = (
            "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi"
            f"?functionName=getSymbolData&marketType=N&series={series}&symbol={requests.utils.quote(symbol)}"
        )
        r = s.get(url, headers=HEADERS, timeout=12)
        if r.status_code == 200:
            eq_list = r.json().get("equityResponse") or []
            if eq_list:
                eq = eq_list[0]
                ob = eq.get("orderBook") or {}
                md = eq.get("metaData") or {}
                ti = eq.get("tradeInfo") or {}
                pi = eq.get("priceInfo") or {}
                si = eq.get("secInfo") or {}
                tot_mc = _clean_num(ti.get("totalMarketCap"), 1e-7, 2)
                ff_mc = _clean_num(ti.get("ffmc"), 1e-7, 2)
                iwf = round((ff_mc / tot_mc), 4) if (tot_mc and ff_mc and tot_mc > 0) else None

                depth = []
                for lv in range(1, 6):
                    depth.append(
                        {
                            "level": lv,
                            "bid_price": _clean_num(ob.get(f"buyPrice{lv}")),
                            "bid_qty": int(_clean_num(ob.get(f"buyQuantity{lv}"), 1, 0) or 0),
                            "ask_price": _clean_num(ob.get(f"sellPrice{lv}")),
                            "ask_qty": int(_clean_num(ob.get(f"sellQuantity{lv}"), 1, 0) or 0),
                        }
                    )
                b_tot = sum(d["bid_qty"] for d in depth)
                a_tot = sum(d["ask_qty"] for d in depth)
                obi_l5 = round((b_tot - a_tot) / (b_tot + a_tot), 4) if (b_tot + a_tot) > 0 else None

                return {
                    "available": True,
                    "symbol": symbol,
                    "company_name": md.get("companyName") or symbol,
                    "isin": md.get("isinCode"),
                    "series": series,
                    "last_price": _clean_num(ti.get("lastPrice") or md.get("closePrice")),
                    "prev_close": _clean_num(md.get("previousClose")),
                    "open": _clean_num(md.get("open")),
                    "day_high": _clean_num(md.get("dayHigh")),
                    "day_low": _clean_num(md.get("dayLow")),
                    "vwap": _clean_num(md.get("averagePrice")),
                    "change": _clean_num(md.get("change")),
                    "p_change": _clean_num(md.get("pChange")),
                    "issued_shares": int(_clean_num(ti.get("issuedSize"), 1, 0) or 0),
                    "total_mcap_cr": tot_mc,
                    "ffmc_cr": ff_mc,
                    "iwf": iwf,
                    "face_value": _clean_num(ti.get("faceValue")),
                    "volume": int(_clean_num(ti.get("totalTradedVolume"), 1, 0) or 0),
                    "turnover_cr": _clean_num(ti.get("totalTradedValue"), 1e-7, 2),
                    "delivery_qty": int(_clean_num(ti.get("deliveryquantity"), 1, 0) or 0),
                    "delivery_pct": _clean_num(ti.get("deliveryToTradedQuantity")),
                    "impact_cost_pct": _clean_num(ti.get("impactCost")),
                    "var_margin_pct": _clean_num(si.get("varMargin")),
                    "applicable_margin_pct": _clean_num(ti.get("applicableMargin")),
                    "tick_size": _clean_num(pi.get("tickSize")),
                    "price_band": pi.get("priceBand"),
                    "daily_vol_pct": _clean_num(pi.get("cmDailyVolatility")),
                    "annual_vol_pct": _clean_num(pi.get("cmAnnualVolatility")),
                    "year_high": _clean_num(pi.get("yearHigh")),
                    "year_high_dt": (pi.get("yearHightDt") or "").split(" ")[0],
                    "year_low": _clean_num(pi.get("yearLow")),
                    "year_low_dt": (pi.get("yearLowDt") or "").split(" ")[0],
                    "symbol_pe": _clean_num(si.get("pdSymbolPe")),
                    "sector_pe": _clean_num(si.get("pdSectorPe")),
                    "macro": si.get("macro"),
                    "sector": si.get("sector"),
                    "industry": si.get("industryInfo"),
                    "basic_industry": si.get("basicIndustry"),
                    "listing_date": (si.get("listingDate") or "").split(" ")[0],
                    "indices": (si.get("indexList") or [])[:12],
                    "total_buy_qty": int(_clean_num(ob.get("totalBuyQuantity"), 1, 0) or 0),
                    "total_sell_qty": int(_clean_num(ob.get("totalSellQuantity"), 1, 0) or 0),
                    "obi_l5": obi_l5,
                    "depth_5": depth,
                    "last_updated": eq.get("lastUpdateTime"),
                }
    return {"available": False, "symbol": symbol}


def _fetch_nse_fno(symbol: str) -> dict[str, Any]:
    url = (
        "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi"
        f"?functionName=getSymbolDerivativesData&symbol={requests.utils.quote(symbol)}"
    )
    try:
        r = requests.get(url, headers=HEADERS, timeout=12)
        if r.status_code != 200:
            return {"is_fno": False}
        data = r.json().get("data") or []
        if not data:
            return {"is_fno": False}
        futs = []
        for x in data:
            if x.get("instrumentType") == "FUTSTK":
                ltp = _clean_num(x.get("lastPrice"))
                und = _clean_num(x.get("underlyingValue"))
                futs.append(
                    {
                        "identifier": x.get("identifier"),
                        "expiry": x.get("expiryDate"),
                        "last_price": ltp,
                        "change": _clean_num(x.get("change")),
                        "basis": round(ltp - und, 2) if (ltp is not None and und is not None) else None,
                        "oi": int(_clean_num(x.get("openInterest"), 1, 0) or 0),
                        "oi_chg": int(_clean_num(x.get("changeinOpenInterest"), 1, 0) or 0),
                        "volume": int(_clean_num(x.get("numberOfContractsTraded"), 1, 0) or 0),
                    }
                )
        opts = [x for x in data if x.get("instrumentType") == "OPTSTK"]
        top_ce, top_pe, pcr, near_exp = [], [], None, None
        if opts:
            # Pick expiry with highest total OI (most liquid active month)
            oi_by_exp: dict[str, float] = {}
            for o in opts:
                oi_by_exp[o["expiryDate"]] = oi_by_exp.get(o["expiryDate"], 0.0) + float(o.get("openInterest") or 0)
            near_exp = max(oi_by_exp, key=oi_by_exp.get)
            near = [o for o in opts if o["expiryDate"] == near_exp]
            ce_all = [o for o in near if o.get("optionType") == "CE"]
            pe_all = [o for o in near if o.get("optionType") == "PE"]
            tot_ce = sum(float(o.get("openInterest") or 0) for o in ce_all)
            tot_pe = sum(float(o.get("openInterest") or 0) for o in pe_all)
            pcr = round(tot_pe / tot_ce, 3) if tot_ce > 0 else None
            for o in sorted(ce_all, key=lambda z: float(z.get("openInterest") or 0), reverse=True)[:5]:
                top_ce.append({
                    "identifier": o.get("identifier"),
                    "strike": _clean_num(o.get("strikePrice")),
                    "ltp": _clean_num(o.get("lastPrice")),
                    "oi": int(_clean_num(o.get("openInterest"), 1, 0) or 0),
                    "oi_chg": int(_clean_num(o.get("changeinOpenInterest"), 1, 0) or 0),
                })
            for o in sorted(pe_all, key=lambda z: float(z.get("openInterest") or 0), reverse=True)[:5]:
                top_pe.append({
                    "identifier": o.get("identifier"),
                    "strike": _clean_num(o.get("strikePrice")),
                    "ltp": _clean_num(o.get("lastPrice")),
                    "oi": int(_clean_num(o.get("openInterest"), 1, 0) or 0),
                    "oi_chg": int(_clean_num(o.get("changeinOpenInterest"), 1, 0) or 0),
                })
        return {
            "is_fno": True,
            "futures": futs[:3],
            "active_option_expiry": near_exp,
            "pcr_oi": pcr,
            "top_calls": top_ce,
            "top_puts": top_pe,
        }
    except Exception:
        return {"is_fno": False}


def _extract_statement_table(df: pd.DataFrame | None, wanted: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    if df is None or df.empty:
        return {"periods": [], "rows": []}
    if wanted is None:
        wanted = [
            ("Total Revenue", "Revenue (₹ Cr)"),
            ("Operating Revenue", "Operating Rev (₹ Cr)"),
            ("EBITDA", "EBITDA (₹ Cr)"),
            ("Normalized EBITDA", "Norm EBITDA (₹ Cr)"),
            ("EBIT", "EBIT (₹ Cr)"),
            ("Net Income", "Net Profit (₹ Cr)"),
            ("Diluted EPS", "Diluted EPS (₹)"),
        ]
    rows: list[dict[str, Any]] = []
    cols = [str(c.date()) if hasattr(c, "date") else str(c)[:10] for c in list(df.columns)[:5]]
    for raw_key, label in wanted:
        if raw_key in df.index:
            scale = 1.0 if ("EPS" in label or "Shares" in label) else 1e-7  # Rs -> Rs Cr
            vals = {}
            for orig_c, c_str in zip(list(df.columns)[:5], cols):
                vals[c_str] = _clean_num(df.loc[raw_key, orig_c], scale, 2)
            rows.append({"metric": label, "values": vals})
    return {"periods": cols, "rows": rows}


_BS_WANTED = [
    ("Total Assets", "Total Assets (₹ Cr)"),
    ("Current Assets", "Short-Term Assets (₹ Cr)"),
    ("Cash And Cash Equivalents", "Cash & Equivalents (₹ Cr)"),
    ("Current Liabilities", "Short-Term Liab (₹ Cr)"),
    ("Total Debt", "Total Debt (₹ Cr)"),
    ("Net Debt", "Net Debt (₹ Cr)"),
    ("Total Liabilities Net Minority Interest", "Total Liabilities (₹ Cr)"),
    ("Stockholders Equity", "Stockholders Equity (₹ Cr)"),
    ("Retained Earnings", "Retained Earnings (₹ Cr)"),
]

_CF_WANTED = [
    ("Operating Cash Flow", "Operating Cash Flow (₹ Cr)"),
    ("Capital Expenditure", "CapEx (₹ Cr)"),
    ("Free Cash Flow", "Free Cash Flow (₹ Cr)"),
    ("Investing Cash Flow", "Investing Cash Flow (₹ Cr)"),
    ("Financing Cash Flow", "Financing Cash Flow (₹ Cr)"),
    ("Cash Dividends Paid", "Dividends Paid (₹ Cr)"),
]


def _fetch_yf_fundamentals(symbol: str) -> dict[str, Any]:
    tk = yf.Ticker(f"{symbol}.NS")
    try:
        info = tk.info or {}
    except Exception:
        info = {}

    cur_px = _clean_num(info.get("currentPrice") or info.get("regularMarketPrice"))
    t_mean = _clean_num(info.get("targetMeanPrice"))
    upside = round((t_mean - cur_px) / cur_px * 100.0, 2) if (cur_px and t_mean and cur_px > 0) else None
    ins_pct = _clean_num(info.get("heldPercentInsiders"), 100.0, 2)
    inst_pct = _clean_num(info.get("heldPercentInstitutions"), 100.0, 2)
    pub_pct = round(max(0.0, 100.0 - (ins_pct or 0.0) - (inst_pct or 0.0)), 2) if (ins_pct is not None or inst_pct is not None) else None

    q_fin, a_fin, a_bs, q_bs, a_cf, q_cf = {}, {}, {}, {}, {}, {}
    bs_snap: dict[str, Any] = {}
    try:
        q_fin = _extract_statement_table(tk.quarterly_financials)
    except Exception:
        pass
    try:
        a_fin = _extract_statement_table(tk.financials)
    except Exception:
        pass
    try:
        bs_df = tk.balance_sheet
        a_bs = _extract_statement_table(bs_df, _BS_WANTED)
        if bs_df is not None and not bs_df.empty:
            c0 = bs_df.columns[0]
            def _bget(*keys: str) -> float | None:
                for k in keys:
                    if k in bs_df.index:
                        return _clean_num(bs_df.loc[k, c0], 1e-7, 1)
                return None
            bs_snap = {
                "period": str(c0.date()) if hasattr(c0, "date") else str(c0)[:10],
                "total_assets_cr": _bget("Total Assets"),
                "current_assets_cr": _bget("Current Assets"),
                "cash_cr": _bget("Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"),
                "current_liabilities_cr": _bget("Current Liabilities"),
                "total_debt_cr": _bget("Total Debt", "Long Term Debt"),
                "total_liabilities_cr": _bget("Total Liabilities Net Minority Interest"),
                "equity_cr": _bget("Stockholders Equity", "Common Stock Equity"),
            }
    except Exception:
        pass
    try:
        q_bs = _extract_statement_table(tk.quarterly_balance_sheet, _BS_WANTED)
    except Exception:
        pass
    try:
        a_cf = _extract_statement_table(tk.cashflow, _CF_WANTED)
    except Exception:
        pass
    try:
        q_cf = _extract_statement_table(tk.quarterly_cashflow, _CF_WANTED)
    except Exception:
        pass

    # Governance / Officers
    officers = []
    for off in (info.get("companyOfficers") or [])[:8]:
        officers.append({
            "name": off.get("name"),
            "title": off.get("title"),
            "age": off.get("age"),
            "fiscal_year": off.get("fiscalYear"),
            "total_pay_cr": _clean_num(off.get("totalPay"), 1e-7, 2),
        })

    # Real Dividend history (last 8)
    div_hist = []
    try:
        dv = tk.dividends
        if dv is not None and not dv.empty:
            for dt_idx, amt in dv.tail(8).items():
                div_hist.append({
                    "date": str(dt_idx.date()) if hasattr(dt_idx, "date") else str(dt_idx)[:10],
                    "amount": _clean_num(amt, 1.0, 2),
                })
    except Exception:
        pass

    # Upcoming Calendar (Earnings / Ex-Dividend)
    cal_out: dict[str, Any] = {}
    try:
        cal = tk.calendar or {}
        if isinstance(cal, dict):
            ed = cal.get("Earnings Date")
            if isinstance(ed, list) and ed:
                cal_out["earnings_date"] = str(ed[0])
            elif ed:
                cal_out["earnings_date"] = str(ed)
            if cal.get("Ex-Dividend Date"):
                cal_out["ex_dividend_date"] = str(cal["Ex-Dividend Date"])
            cal_out["eps_avg_est"] = _clean_num(cal.get("Earnings Average"))
            cal_out["rev_avg_est_cr"] = _clean_num(cal.get("Revenue Average"), 1e-7, 1)
    except Exception:
        pass

    # Insider transactions (last 8)
    insider_tx = []
    try:
        itx = tk.insider_transactions
        if itx is not None and not itx.empty:
            for _, row in itx.head(8).iterrows():
                sd = row.get("Start Date")
                insider_tx.append({
                    "date": str(sd.date()) if hasattr(sd, "date") else str(sd)[:10],
                    "insider": str(row.get("Insider") or ""),
                    "position": str(row.get("Position") or ""),
                    "shares": int(_clean_num(row.get("Shares"), 1, 0) or 0),
                    "value_cr": _clean_num(row.get("Value"), 1e-7, 2),
                    "text": str(row.get("Text") or ""),
                })
    except Exception:
        pass

    return {
        "available": bool(info),
        "yf_symbol": f"{symbol}.NS",
        "price_yf": cur_px,
        "valuation": {
            "trailing_pe": _clean_num(info.get("trailingPE")),
            "forward_pe": _clean_num(info.get("forwardPE")),
            "peg_ratio": _clean_num(info.get("pegRatio") or info.get("trailingPegRatio")),
            "price_to_book": _clean_num(info.get("priceToBook")),
            "ev_to_ebitda": _clean_num(info.get("enterpriseToEbitda")),
            "ev_to_revenue": _clean_num(info.get("enterpriseToRevenue")),
            "price_to_sales": _clean_num(info.get("priceToSalesTrailing12Months")),
            "dividend_yield_pct": _clean_num(info.get("dividendYield")),
            "trailing_eps": _clean_num(info.get("trailingEps")),
            "forward_eps": _clean_num(info.get("forwardEps")),
            "book_value": _clean_num(info.get("bookValue")),
            "beta_yf": _clean_num(info.get("beta")),
        },
        "profitability": {
            "roe_pct": _clean_num(info.get("returnOnEquity"), 100.0, 2),
            "roa_pct": _clean_num(info.get("returnOnAssets"), 100.0, 2),
            "gross_margin_pct": _clean_num(info.get("grossMargins"), 100.0, 2),
            "operating_margin_pct": _clean_num(info.get("operatingMargins"), 100.0, 2),
            "net_margin_pct": _clean_num(info.get("profitMargins"), 100.0, 2),
            "revenue_growth_pct": _clean_num(info.get("revenueGrowth"), 100.0, 2),
            "earnings_growth_pct": _clean_num(info.get("earningsGrowth"), 100.0, 2),
        },
        "health": {
            "debt_to_equity": _clean_num(info.get("debtToEquity")),
            "current_ratio": _clean_num(info.get("currentRatio")),
            "quick_ratio": _clean_num(info.get("quickRatio")),
            "total_cash_cr": _clean_num(info.get("totalCash"), 1e-7, 1),
            "total_debt_cr": _clean_num(info.get("totalDebt"), 1e-7, 1),
            "free_cashflow_cr": _clean_num(info.get("freeCashflow"), 1e-7, 1),
            "revenue_ttm_cr": _clean_num(info.get("totalRevenue"), 1e-7, 1),
            "ebitda_ttm_cr": _clean_num(info.get("ebitda"), 1e-7, 1),
        },
        "analysts": {
            "recommendation": (info.get("recommendationKey") or "").replace("_", " ").upper() or None,
            "analyst_count": info.get("numberOfAnalystOpinions"),
            "target_low": _clean_num(info.get("targetLowPrice")),
            "target_mean": t_mean,
            "target_high": _clean_num(info.get("targetHighPrice")),
            "upside_pct": upside,
        },
        "shareholding": {
            "promoter_insider_pct": ins_pct,
            "institutions_pct": inst_pct,
            "public_others_pct": pub_pct,
        },
        "profile": {
            "sector": info.get("sector"),
            "industry": info.get("industry"),
            "website": info.get("website"),
            "employees": info.get("fullTimeEmployees"),
            "city": info.get("city"),
            "summary": (info.get("longBusinessSummary") or "")[:950],
        },
        "quarterly_financials": q_fin,
        "annual_financials": a_fin,
        "annual_balance_sheet": a_bs,
        "quarterly_balance_sheet": q_bs,
        "annual_cashflow": a_cf,
        "quarterly_cashflow": q_cf,
        "balance_sheet_snapshot": bs_snap,
        "officers": officers,
        "dividends_history": div_hist,
        "calendar": cal_out,
        "insider_transactions": insider_tx,
    }


_INDEX_YF_MAP = {
    "NIFTY": ("^NSEI", "NIFTY 50"),
    "NIFTY50": ("^NSEI", "NIFTY 50"),
    "^NSEI": ("^NSEI", "NIFTY 50"),
    "BANKNIFTY": ("^NSEBANK", "BANKNIFTY"),
    "NIFTYBANK": ("^NSEBANK", "BANKNIFTY"),
    "^NSEBANK": ("^NSEBANK", "BANKNIFTY"),
    "FINNIFTY": ("NIFTY_FIN_SERVICE.NS", "FINNIFTY"),
    "NIFTYFINANCIALSERVICES": ("NIFTY_FIN_SERVICE.NS", "FINNIFTY"),
    "NIFTYIT": ("^CNXIT", "NIFTY IT"),
    "^CNXIT": ("^CNXIT", "NIFTY IT"),
}


def get_stock_chart(symbol: str, period: str = "1y") -> dict[str, Any]:
    raw = symbol.upper().strip()
    norm = raw.replace(" ", "").replace("-", "")
    if norm in _INDEX_YF_MAP:
        yf_sym, display_sym = _INDEX_YF_MAP[norm]
    else:
        yf_sym = f"{raw}.NS"
        display_sym = raw
    valid = {"1mo": "1mo", "3mo": "3mo", "6mo": "6mo", "1y": "1y", "5y": "5y"}
    p = valid.get(period, "1y")
    try:
        j = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{requests.utils.quote(yf_sym)}?range={p}&interval=1d",
            headers={"User-Agent": HEADERS["User-Agent"]},
            timeout=12,
        ).json()
        res = j["chart"]["result"][0]
        ts = res["timestamp"]
        q = res["indicators"]["quote"][0]
        points = []
        closes = []
        for i in range(len(ts)):
            c = q["close"][i]
            if c is None:
                continue
            cf = round(float(c), 2)
            op = _clean_num(q["open"][i])
            hi = _clean_num(q["high"][i])
            lo = _clean_num(q["low"][i])
            if op is None or hi is None or lo is None:
                continue
            closes.append(cf)
            sma20 = round(float(np.mean(closes[-20:])), 2) if len(closes) >= 20 else None
            sma50 = round(float(np.mean(closes[-50:])), 2) if len(closes) >= 50 else None
            sma200 = round(float(np.mean(closes[-200:])), 2) if len(closes) >= 200 else None
            points.append({
                "date": dt.datetime.fromtimestamp(ts[i]).strftime("%Y-%m-%d"),
                "open": op,
                "high": hi,
                "low": lo,
                "close": cf,
                "volume": int(q["volume"][i] or 0),
                "sma20": sma20,
                "sma50": sma50,
                "sma200": sma200,
            })
        if not points:
            return {"symbol": display_sym, "period": p, "points": []}
        ret_pct = round((points[-1]["close"] / points[0]["close"] - 1.0) * 100.0, 2)
        return {
            "symbol": display_sym,
            "period": p,
            "period_return_pct": ret_pct,
            "last_sma20": points[-1]["sma20"],
            "last_sma50": points[-1]["sma50"],
            "last_sma200": points[-1]["sma200"],
            "points": points,
        }
    except Exception:
        return {"symbol": display_sym, "period": p, "points": []}


def _fetch_stock_news(symbol: str, company_name: str) -> list[dict[str, str]]:
    q = f'"{symbol}" OR "{company_name.split()[0]}" NSE stock when:14d'
    url = f"https://news.google.com/rss/search?q={requests.utils.quote(q)}&hl=en-IN&gl=IN&ceid=IN:en"
    items: list[dict[str, str]] = []
    try:
        r = requests.get(url, headers=HEADERS, timeout=10)
        if r.status_code == 200:
            try:
                root = ET.fromstring(r.content)
                raw = root.findall(".//item")[:10]
                for it in raw:
                    items.append({
                        "title": re.sub(r"<[^>]+>", " ", it.findtext("title") or "").strip(),
                        "date": (it.findtext("pubDate") or "").strip(),
                        "link": (it.findtext("link") or "").strip(),
                        "source": (it.findtext("source") or "Google News").strip(),
                    })
            except Exception:
                soup = BeautifulSoup(r.content, "html.parser")
                for it in soup.find_all("item")[:10]:
                    items.append({
                        "title": it.title.get_text(strip=True) if it.title else "",
                        "date": it.pubdate.get_text(strip=True) if it.pubdate else "",
                        "link": it.link.get_text(strip=True) if it.link else "",
                        "source": "Google News",
                    })
    except Exception:
        pass
    return items


def _fetch_duckdb_context(symbol: str) -> dict[str, Any]:
    out: dict[str, Any] = {"is_nifty50": False, "nifty50_meta": None, "betas_5y": None, "whale_deals": [], "delivery_signal": None, "short_qty": 0}
    if not DB_PATH.exists():
        return out
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tables = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        if "nse_official_50_exact" in tables:
            r = con.execute("SELECT rank, official_weight_pct, official_iwf, pts_per_rs1, pts_per_1pct, pts_contrib_today, amihud_illiquidity FROM nse_official_50_exact WHERE symbol = ?", [symbol]).df()
            if not r.empty:
                out["is_nifty50"] = True
                out["nifty50_meta"] = r.to_dict(orient="records")[0]
        if "stock_betas_5y" in tables:
            b = con.execute("SELECT beta_vs_nifty, ann_vol_pct, cagr_approx_pct, max_drawdown_pct, worst_1d_pct, best_1d_pct, corr_brent, corr_usdinr, corr_us10y, corr_nasdaq FROM stock_betas_5y WHERE symbol = ?", [symbol]).df()
            if not b.empty:
                out["betas_5y"] = b.to_dict(orient="records")[0]
        if "whale_delivery_anomalies" in tables:
            d = con.execute("SELECT deliv_value_cr, deliv_pct_zscore, deliv_val_zscore, whale_abs_ratio, signal FROM whale_delivery_anomalies WHERE symbol = ?", [symbol]).df()
            if not d.empty:
                out["delivery_signal"] = d.to_dict(orient="records")[0]
        deals = []
        for t in ("whale_block_deals", "whale_bulk_deals"):
            if t in tables:
                df = con.execute(f"SELECT date, deal_type, client_name, buy_sell, qty, avg_price, deal_value_cr FROM {t} WHERE symbol = ? ORDER BY deal_value_cr DESC LIMIT 10", [symbol]).df()
                deals.extend(df.to_dict(orient="records"))
        out["whale_deals"] = deals
        if "whale_short_selling" in tables:
            sr = con.execute("SELECT COALESCE(SUM(short_qty), 0) FROM whale_short_selling WHERE symbol = ?", [symbol]).fetchone()
            out["short_qty"] = int(sr[0] or 0)
        # Peer Comparison Matrix from cached real fundamental_screener_50
        out["peers"] = []
        if "fundamental_screener_50" in tables:
            srow = con.execute("SELECT sector FROM fundamental_screener_50 WHERE symbol = ?", [symbol]).fetchone()
            if srow and srow[0]:
                pdf = con.execute(
                    "SELECT symbol, company_name, sector, last_price, mcap_cr, pe, pb, roe_pct, debt_to_equity, "
                    "rev_growth_pct, div_yield_pct, snowflake_total, dcf_status "
                    "FROM fundamental_screener_50 WHERE sector = ? ORDER BY mcap_cr DESC LIMIT 6",
                    [srow[0]],
                ).df()
                out["peers"] = pdf.to_dict(orient="records")
            else:
                pdf = con.execute(
                    "SELECT symbol, company_name, sector, last_price, mcap_cr, pe, pb, roe_pct, debt_to_equity, "
                    "rev_growth_pct, div_yield_pct, snowflake_total, dcf_status "
                    "FROM fundamental_screener_50 ORDER BY snowflake_total DESC LIMIT 5"
                ).df()
                out["peers"] = pdf.to_dict(orient="records")
    finally:
        con.close()
    return out


def get_stock_dossier(symbol: str, force: bool = False) -> dict[str, Any]:
    sym = symbol.upper().strip()
    now = time.time()
    if not force and sym in _dossier_cache:
        ts, cached = _dossier_cache[sym]
        if now - ts < _CACHE_TTL_SEC:
            return cached

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_nse = pool.submit(_fetch_nse_quote, sym)
        f_fno = pool.submit(_fetch_nse_fno, sym)
        f_yf = pool.submit(_fetch_yf_fundamentals, sym)
        f_chart = pool.submit(get_stock_chart, sym, "1y")
        f_db = pool.submit(_fetch_duckdb_context, sym)

        nse = f_nse.result()
        fno = f_fno.result()
        yff = f_yf.result()
        chart = f_chart.result()
        db_ctx = f_db.result()

    cname = nse.get("company_name") or yff.get("profile", {}).get("sector") or sym
    news = _fetch_stock_news(sym, nse.get("company_name") or sym)

    payload = {
        "symbol": sym,
        "fetched_at": dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"),
        "nse": nse,
        "fno": fno,
        "fundamentals": yff,
        "chart_1y": chart,
        "duckdb_context": db_ctx,
        "news": news,
    }
    payload["opinion"] = stock_opinion.compute_stock_opinion(payload)
    payload["snowflake"] = stock_snowflake.compute_snowflake(payload)
    _dossier_cache[sym] = (now, payload)
    return payload
