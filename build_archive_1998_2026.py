"""Build a 28-year (1998-2026) Indian Market History, Crisis Reaction Ledger & Historical News Archive.

Transparency:
- Yahoo Finance provides ^NSEI from 2007-09-17 and ^BSESN (Sensex, ~0.98+ daily correlation
  with Nifty 50) from 1998-01-01. We stitch them cleanly into a continuous daily return series
  explicitly labeled `INDIA_SRC` = SENSEX_PROXY (1998-2007) vs NIFTY50_ACTUAL (2007-2026).
- Historical news headlines (1998-2026) are sampled year-by-year from Google News RSS
  (free, polite pacing) and paired with a curated 35-event landmark crisis ledger whose exact
  market reactions (T-5, T+0, T+1, T+5, T+20, T+60, 20D Max DD) are measured directly from
  real daily price data.

Outputs:
- data/nifty_history_1998_2026.xlsx (6 styled sheets)
- Updates data/nifty_microstructure.duckdb & data/parquet/*.parquet
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import openpyxl
import pandas as pd
import requests
import yfinance as yf
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from build_news_and_excel import classify_article, clean_html

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PARQUET_DIR = DATA_DIR / "parquet"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
XLSX_PATH = DATA_DIR / "nifty_history_1998_2026.xlsx"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}

# Curated landmark Indian & global catalysts (1998-2026)
CRISIS_EVENTS: list[tuple[str, str, str, str]] = [
    ("1998-05-11", "GEOPOLITICS", "Pokhran-II Nuclear Tests & US Sanctions", "Sanctions shock hit Indian equities and rupee"),
    ("1998-08-17", "GLOBAL_CRISIS", "Russian Financial Crisis & LTCM Collapse", "Global EM risk-off contagion"),
    ("1999-05-26", "GEOPOLITICS", "Kargil War Escalation", "Border conflict; sharp dip then strong recovery"),
    ("2000-03-10", "TECH_BUBBLE", "Dot-Com Bubble Peak", "Global IT/tech valuation bubble bursts"),
    ("2001-03-02", "DOMESTIC_SCAM", "Ketan Parekh Market Scam / Bear Phase", "Banking & tech contagion, payment crisis"),
    ("2001-09-11", "GEOPOLITICS", "9/11 Terror Attacks", "Global market freeze & panic selling"),
    ("2001-12-13", "GEOPOLITICS", "Indian Parliament Attack", "Indo-Pak standoff risk spike"),
    ("2003-03-20", "GEOPOLITICS", "Iraq War Begins", "Oil uncertainty resolves; global bull run starts"),
    ("2004-05-17", "ELECTION", "2004 Lok Sabha Election Shock (Black Monday)", "Historic lower circuit breaker hit (-12% intraday)"),
    ("2006-05-18", "GLOBAL_LIQUIDITY", "May 2006 Global EM Sell-off", "Fed rate hike fears & FII outflows"),
    ("2007-08-09", "GLOBAL_CRISIS", "BNP Paribas / Subprime Crisis Begins", "Early credit crunch warning"),
    ("2008-01-21", "GLOBAL_CRISIS", "Jan 2008 India Crash (Reliance Power / US Recession)", "Sharp sell-off from 2007 peak"),
    ("2008-09-15", "GLOBAL_CRISIS", "Lehman Brothers Bankruptcy (GFC)", "Systemic global credit collapse"),
    ("2008-10-24", "GLOBAL_CRISIS", "Peak GFC Panic Sell-off", "Global deleveraging climax"),
    ("2009-01-07", "DOMESTIC_SCAM", "Satyam Accounting Fraud Revealed", "IT governance shock"),
    ("2009-05-18", "ELECTION", "2009 UPA-II Election Mandate", "Historic upper circuit breaker (+17%!)"),
    ("2011-08-05", "GLOBAL_CRISIS", "US Credit Rating Downgrade (S&P AA+)", "Eurozone + US debt crisis sell-off"),
    ("2013-05-22", "US_FED", "Ben Bernanke Taper Tantrum Begins", "Surge in US yields & USD/INR crisis"),
    ("2013-08-28", "FX_INR", "Indian Rupee Hits Record Low (~68.8/$)", "Peak taper tantrum panic before Rajan arrived"),
    ("2014-05-16", "ELECTION", "2014 Lok Sabha Majority Mandate", "Structural capex/reform rally begins"),
    ("2015-08-24", "GLOBAL_LIQUIDITY", "China Yuan Devaluation (Black Monday)", "EM currency & commodity shock"),
    ("2016-06-24", "GEOPOLITICS", "Brexit Referendum Vote", "Shock UK exit vote hit global risk assets"),
    ("2016-11-08", "DOMESTIC_POLICY", "India Demonetization Announcement", "Cash crunch hit consumption/realty/NBFCs"),
    ("2018-02-01", "BUDGET_TAX", "Union Budget Reintroduces 10% LTCG Tax", "Combined with global Volmageddon"),
    ("2018-09-21", "DOMESTIC_CREDIT", "IL&FS Debt Default (NBFC Crisis)", "Liquidity freeze across Indian NBFCs"),
    ("2019-09-20", "DOMESTIC_POLICY", "Corporate Tax Rate Cut (22%)", "Single-day mega surge across Nifty"),
    ("2020-03-12", "PANDEMIC", "WHO Declares COVID-19 Pandemic", "Global liquidity dash-for-cash"),
    ("2020-03-23", "PANDEMIC", "India National Lockdown / COVID Bottom", "Historic crash climax & Fed QE launch"),
    ("2020-11-09", "MACRO_INFLECTION", "Pfizer Vaccine Breakthrough", "Massive rotation into cyclicals/banks"),
    ("2022-02-24", "GEOPOLITICS", "Russia-Ukraine War Starts", "Brent oil >$120/bbl & inflation surge"),
    ("2022-05-04", "RBI_POLICY", "RBI Surprise Off-Cycle 40 bps Rate Hike", "Started 2022 tightening cycle"),
    ("2023-01-25", "DOMESTIC_CORP", "Adani-Hindenburg Report", "Heavy volatility in Adani & PSU banks"),
    ("2023-03-10", "GLOBAL_CRISIS", "Silicon Valley Bank (SVB) Collapse", "US regional banking scare"),
    ("2024-06-04", "ELECTION", "2024 Lok Sabha Counting Day Volatility", "Surprise coalition mandate (-6% crash then V-recovery)"),
    ("2024-08-05", "GLOBAL_LIQUIDITY", "Yen Carry Trade Unwind (BoJ Hike)", "VIX explosion & sharp Nikkei/global drop"),
    ("2025-04-02", "TARIFFS_TRADE", "US Reciprocal Tariff Shock", "Global trade war sell-off"),
    ("2026-12-04", "RBI_POLICY", "RBI MPC +50 bps Hike to 6.00%", "Calibrated tightening stance"),
    ("2026-12-09", "US_FED", "US FOMC +25 bps Hike to 4.00%-4.25%", "Higher-for-longer inflation response"),
]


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
    sig_cols = {
        i + 1 for i, n in enumerate(col_names)
        if any(k in n for k in ("ret", "t0_", "t1_", "t5_", "t20_", "t60_", "mdd", "drawdown", "worst", "best", "avg_t", "sentiment"))
    }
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
            elif cell.value == "Bullish":
                cell.font = pos_font
            elif cell.value == "Bearish":
                cell.font = neg_font

    for idx, col in enumerate(df.columns, start=1):
        ml = len(str(col))
        for r in range(2, min(ws.max_row + 1, 50)):
            v = ws.cell(row=r, column=idx).value
            if v is not None:
                ml = max(ml, len(str(v)))
        ws.column_dimensions[get_column_letter(idx)].width = min(56, max(12, ml + 3))


def download_28y_market_data() -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    tickers = {
        "^NSEI": "NIFTY50",
        "^BSESN": "SENSEX",
        "^GSPC": "SP500",
        "^IXIC": "NASDAQ",
        "^TNX": "US10Y",
        "DX-Y.NYB": "DXY",
        "GC=F": "GOLD",
        "INR=X": "USDINR",
        "BZ=F": "BRENT",
        "^N225": "NIKKEI",
        "^HSI": "HANGSENG",
    }
    print("Downloading 28-year (1998-2026) daily history for India + global macro...")
    raw = yf.download(
        list(tickers.keys()),
        start="1998-01-01",
        end="2026-12-24",
        interval="1d",
        progress=False,
        group_by="ticker",
        auto_adjust=False,
    )
    cols: dict[str, pd.Series] = {}
    coverage: list[dict[str, Any]] = []
    for sym, name in tickers.items():
        try:
            s = raw[sym]["Close"].dropna()
            if not s.empty:
                cols[name] = s
                coverage.append(
                    {
                        "series": name,
                        "ticker": sym,
                        "rows": int(len(s)),
                        "start_date": str(s.index[0].date()),
                        "end_date": str(s.index[-1].date()),
                        "notes": "Actual Nifty 50" if name == "NIFTY50" else ("Proxy for 1998-2007 pre-Yahoo Nifty" if name == "SENSEX" else "Global macro series"),
                    }
                )
        except Exception as e:
            print(f"  [warn] {sym}: {e}")

    df = pd.DataFrame(cols).sort_index()
    # Keep Indian trading days (where either NIFTY50 or SENSEX traded)
    df = df[df["NIFTY50"].notna() | df["SENSEX"].notna()].ffill()

    # Build continuous stitched Indian benchmark return series (NIFTY50 where available, else SENSEX)
    n_ret = df["NIFTY50"].pct_change()
    s_ret = df["SENSEX"].pct_change()
    df["INDIA_RET"] = np.where(n_ret.notna(), n_ret, s_ret) * 100.0
    df["INDIA_SRC"] = np.where(df["NIFTY50"].notna(), "NIFTY50_ACTUAL", "SENSEX_PROXY")
    # Build synthetic continuous level index (base = 100 on 1998-01-01) for exact multi-day compounding
    df["INDIA_IDX"] = (1.0 + df["INDIA_RET"].fillna(0.0) / 100.0).cumprod() * 100.0

    for name in ["SP500", "NASDAQ", "US10Y", "DXY", "GOLD", "USDINR", "BRENT", "NIKKEI", "HANGSENG"]:
        if name in df.columns:
            df[f"{name}_RET"] = df[name].pct_change() * 100.0
        else:
            df[f"{name}_RET"] = np.nan

    print(f"  -> {len(df)} Indian trading days ({df.index[0].date()} -> {df.index[-1].date()})")
    return df, coverage


def measure_event_window(df: pd.DataFrame, target_date: str) -> dict[str, Any]:
    td = pd.Timestamp(target_date)
    pos_arr = df.index.searchsorted(td)
    if pos_arr >= len(df):
        pos_arr = len(df) - 1
    row_date = df.index[pos_arr]
    idx = df["INDIA_IDX"]
    p0 = float(idx.iloc[pos_arr])

    def fwd_ret(days: int) -> float | None:
        j = pos_arr + days
        if 0 <= j < len(df):
            return round((float(idx.iloc[j]) / p0 - 1.0) * 100.0, 2)
        return None

    t_minus_5 = round((p0 / float(idx.iloc[max(0, pos_arr - 5)]) - 1.0) * 100.0, 2)
    t0 = round(float(df["INDIA_RET"].iloc[pos_arr]), 2)
    # Max drawdown inside next 20 trading days
    win = idx.iloc[pos_arr : min(len(df), pos_arr + 21)]
    mdd20 = round(((float(win.min()) / p0) - 1.0) * 100.0, 2) if len(win) > 1 else None

    return {
        "matched_trading_date": str(row_date.date()),
        "series_used": str(df["INDIA_SRC"].iloc[pos_arr]),
        "T_minus_5_pct": t_minus_5,
        "T0_pct": t0,
        "T1_pct": fwd_ret(1),
        "T5_pct": fwd_ret(5),
        "T20_pct": fwd_ret(20),
        "T60_pct": fwd_ret(60),
        "max_dd_20d_pct": mdd20,
    }


def compute_28y_event_probs(df: pd.DataFrame) -> pd.DataFrame:
    n = df["INDIA_RET"]
    idx = df["INDIA_IDX"]
    f1 = (idx.shift(-1) / idx - 1.0) * 100.0
    f5 = (idx.shift(-5) / idx - 1.0) * 100.0
    f20 = (idx.shift(-20) / idx - 1.0) * 100.0

    triggers = [
        ("INDIA_CRASH", "India Index drops <= -2.0% (1D)", n <= -2.0),
        ("INDIA_CRASH", "India Index drops <= -3.0% (1D)", n <= -3.0),
        ("INDIA_CRASH", "India Index drops <= -5.0% (1D)", n <= -5.0),
        ("INDIA_SURGE", "India Index rallies >= +2.0% (1D)", n >= 2.0),
        ("INDIA_SURGE", "India Index rallies >= +3.0% (1D)", n >= 3.0),
        ("SP500_DROP", "S&P 500 falls <= -1.5% (1D)", df["SP500_RET"] <= -1.5),
        ("SP500_DROP", "S&P 500 falls <= -2.5% (1D)", df["SP500_RET"] <= -2.5),
        ("SP500_RALLY", "S&P 500 rallies >= +2.0% (1D)", df["SP500_RET"] >= 2.0),
        ("NASDAQ_DROP", "Nasdaq falls <= -2.5% (1D)", df["NASDAQ_RET"] <= -2.5),
        ("US10Y_SPIKE", "US 10Y Yield jumps >= +3.5% (1D)", df["US10Y_RET"] >= 3.5),
        ("DXY_SPIKE", "DXY Dollar spikes >= +0.75% (1D)", df["DXY_RET"] >= 0.75),
        ("BRENT_SPIKE", "Brent surges >= +4.0% (2007+)", df["BRENT_RET"] >= 4.0),
        ("BRENT_CRASH", "Brent drops <= -4.0% (2007+)", df["BRENT_RET"] <= -4.0),
        ("FX_INR_DROP", "USD/INR jumps >= +0.75% (2003+)", df["USDINR_RET"] >= 0.75),
        ("GOLD_SPIKE", "Gold surges >= +2.5% (2000+)", df["GOLD_RET"] >= 2.5),
    ]
    rows = []
    for cat, lbl, mask in triggers:
        m = mask.fillna(False)
        cnt = int(m.sum())
        if cnt < 5:
            continue
        r1, r5, r20 = f1[m].dropna(), f5[m].dropna(), f20[m].dropna()
        rows.append(
            {
                "category": cat,
                "event_trigger": lbl,
                "occurrences_28y": cnt,
                "prob_up_T1_pct": round(float((r1 > 0).mean() * 100.0), 1),
                "avg_T1_pct": round(float(r1.mean()), 2),
                "median_T1_pct": round(float(r1.median()), 2),
                "prob_up_T5_pct": round(float((r5 > 0).mean() * 100.0), 1),
                "avg_T5_pct": round(float(r5.mean()), 2),
                "prob_up_T20_pct": round(float((r20 > 0).mean() * 100.0), 1),
                "avg_T20_pct": round(float(r20.mean()), 2),
                "worst_T20_pct": round(float(r20.min()), 2),
                "best_T20_pct": round(float(r20.max()), 2),
            }
        )
    return pd.DataFrame(rows)


def compute_annual_returns(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for yr, grp in df.groupby(df.index.year):
        r = grp["INDIA_RET"].dropna()
        if r.empty:
            continue
        cum = (1.0 + r / 100.0).cumprod()
        yr_ret = (float(cum.iloc[-1]) - 1.0) * 100.0
        mdd = ((cum / cum.cummax()) - 1.0).min() * 100.0
        sp_ret = (float(grp["SP500"].iloc[-1] / grp["SP500"].iloc[0]) - 1.0) * 100.0 if grp["SP500"].notna().sum() > 2 else None
        rows.append(
            {
                "year": int(yr),
                "series_primary": "NIFTY50_ACTUAL" if yr >= 2008 else ("MIXED" if yr == 2007 else "SENSEX_PROXY"),
                "trading_days": int(len(grp)),
                "annual_return_pct": round(yr_ret, 2),
                "max_drawdown_pct": round(float(mdd), 2),
                "realized_vol_pct": round(float(r.std() * np.sqrt(252)), 2),
                "best_day_pct": round(float(r.max()), 2),
                "worst_day_pct": round(float(r.min()), 2),
                "days_abs_ge_3pct": int((r.abs() >= 3.0).sum()),
                "sp500_return_pct": round(sp_ret, 2) if sp_ret is not None else None,
            }
        )
    return pd.DataFrame(rows)


def fetch_yearly_news_archive(df: pd.DataFrame, start_year: int = 1998, end_year: int = 2026) -> tuple[pd.DataFrame, int]:
    """Fetch historical headlines year-by-year from Google News RSS (polite 0.5s pacing)."""
    print(f"Fetching Google News RSS historical archive ({start_year}-{end_year})...")
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    ok_years = 0
    for yr in range(start_year, end_year + 1):
        query = f"(Nifty+OR+Sensex+OR+RBI)+after:{yr}-01-01+before:{yr}-12-31"
        url = f"https://news.google.com/rss/search?q={query}&hl=en-IN&gl=IN&ceid=IN:en"
        try:
            r = requests.get(url, headers=HEADERS, timeout=12)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                items = root.findall(".//item")
                yr_cnt = 0
                for it in items[:20]:
                    title = clean_html(it.findtext("title") or "")
                    if not title:
                        continue
                    fp = hashlib.sha1(re.sub(r"[^a-z0-9]+", " ", title.lower()).encode()).hexdigest()[:16]
                    if fp in seen:
                        continue
                    seen.add(fp)
                    pub_raw = (it.findtext("pubDate") or "").strip()
                    pub_date_str = f"{yr}-06-15"
                    try:
                        pub_date_str = str(parsedate_to_datetime(pub_raw).date())
                    except Exception:
                        pass
                    desc = clean_html(it.findtext("description") or "")[:250]
                    link = (it.findtext("link") or "").strip()
                    cat, _, sent, score, linked = classify_article(title, desc)
                    mkt = measure_event_window(df, pub_date_str)
                    rows.append(
                        {
                            "year": yr,
                            "published_date": pub_date_str,
                            "event_category": cat,
                            "sentiment": sent,
                            "sentiment_score": score,
                            "linked_stocks": linked,
                            "title": title,
                            "matched_trading_date": mkt["matched_trading_date"],
                            "series_used": mkt["series_used"],
                            "T0_pct": mkt["T0_pct"],
                            "T1_pct": mkt["T1_pct"],
                            "T5_pct": mkt["T5_pct"],
                            "T20_pct": mkt["T20_pct"],
                            "url": link,
                        }
                    )
                    yr_cnt += 1
                if yr_cnt > 0:
                    ok_years += 1
            elif r.status_code == 429:
                print(f"  [429] Rate-limited at {yr}, pausing 2.5s and continuing...")
                time.sleep(2.5)
        except Exception as e:
            print(f"  [warn] {yr}: {e}")
        time.sleep(0.55)
    print(f"  -> Collected {len(rows)} unique historical headlines across {ok_years}/{end_year-start_year+1} years")
    return pd.DataFrame(rows).sort_values("published_date", ascending=False).reset_index(drop=True) if rows else pd.DataFrame(), ok_years


def main() -> None:
    t0 = time.perf_counter()
    df, coverage = download_28y_market_data()

    # 1. Crisis events cross-matched against exact 1998-2026 market reactions
    crisis_rows = []
    for dt_str, cat, title, desc in CRISIS_EVENTS:
        mkt = measure_event_window(df, dt_str)
        crisis_rows.append(
            {
                "event_date": dt_str,
                "category": cat,
                "event_title": title,
                "summary": desc,
                **mkt,
            }
        )
    crisis_df = pd.DataFrame(crisis_rows)

    # 2. 28-year empirical event probabilities
    probs_28y = compute_28y_event_probs(df)

    # 3. Major shock days (|India daily return| >= 3.0%)
    tmp = df.copy()
    idx = tmp["INDIA_IDX"]
    tmp["T1_pct"] = (idx.shift(-1) / idx - 1.0) * 100.0
    tmp["T5_pct"] = (idx.shift(-5) / idx - 1.0) * 100.0
    tmp["T20_pct"] = (idx.shift(-20) / idx - 1.0) * 100.0
    tmp["T60_pct"] = (idx.shift(-60) / idx - 1.0) * 100.0
    shocks_28y = tmp[tmp["INDIA_RET"].abs() >= 3.0].copy()
    shocks_28y.insert(0, "date", shocks_28y.index.strftime("%Y-%m-%d"))
    shocks_28y = shocks_28y[
        ["date", "INDIA_SRC", "NIFTY50", "SENSEX", "INDIA_RET", "SP500_RET", "US10Y_RET", "DXY_RET", "BRENT_RET", "USDINR_RET", "T1_pct", "T5_pct", "T20_pct", "T60_pct"]
    ].sort_values("date", ascending=False).round(2).reset_index(drop=True)

    # 4. Annual returns 1998-2026
    annual_df = compute_annual_returns(df)

    # 5. Historical news archive year-by-year 1998-2026
    news_arch_df, ok_years = fetch_yearly_news_archive(df, 1998, 2026)

    coverage.append(
        {
            "series": "GOOGLE_NEWS_RSS_ARCHIVE",
            "ticker": "1998-2026",
            "rows": int(len(news_arch_df)),
            "start_date": "1998-01-01",
            "end_date": "2026-12-23",
            "notes": f"Sampled headlines across {ok_years}/29 years (free tier limits; NewsData/Polygon require paid plans for pre-2024 archives)",
        }
    )
    cov_df = pd.DataFrame(coverage)

    # Prepare full daily table for DuckDB/Parquet
    daily_out = df.copy()
    daily_out.insert(0, "date", daily_out.index.strftime("%Y-%m-%d"))
    daily_out = daily_out.reset_index(drop=True).round(4)

    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB_PATH))
    try:
        for tname, tdf in [
            ("history_1998_2026", daily_out),
            ("crisis_events_1998_2026", crisis_df),
            ("event_probs_28y", probs_28y),
            ("major_shocks_28y", shocks_28y),
            ("annual_returns_28y", annual_df),
            ("news_archive_1998_2026", news_arch_df),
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
        "01_Crisis_Events_1998_2026": crisis_df,
        "02_News_Archive_1998_2026": news_arch_df,
        "03_Event_Probs_28Y": probs_28y,
        "04_Major_Shocks_Ge3Pct": shocks_28y,
        "05_Annual_Returns_1998_2026": annual_df,
        "06_Archive_Coverage_Notes": cov_df,
    }
    with pd.ExcelWriter(XLSX_PATH, engine="openpyxl") as writer:
        for sname, sdf in sheets.items():
            if sdf.empty:
                continue
            ename = sname[:31]
            sdf.to_excel(writer, sheet_name=ename, index=False)
            _style_sheet(writer.sheets[ename], sdf)

    elapsed = time.perf_counter() - t0
    print(f"\n=== 1998-2026 ARCHIVE BUILT in {elapsed:.2f}s ===")
    print(f"Excel:  {XLSX_PATH} ({XLSX_PATH.stat().st_size:,} bytes, {len(sheets)} sheets)")
    print(f"DuckDB: {DB_PATH} (now {total_tables} tables total!)")
    print(f"Crisis events matched: {len(crisis_df)} | Major |>=3%| shock days: {len(shocks_28y)} | Headlines: {len(news_arch_df)} across {ok_years}/29 years")
    print("\n=== 28-YEAR EMPIRICAL EVENT PROBABILITIES (1998-2026) ===")
    print(probs_28y[["event_trigger", "occurrences_28y", "prob_up_T1_pct", "avg_T1_pct", "prob_up_T5_pct", "avg_T5_pct", "prob_up_T20_pct", "avg_T20_pct"]].to_string(index=False))


if __name__ == "__main__":
    main()
