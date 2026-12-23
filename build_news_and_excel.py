"""Real-Time News Aggregator + Event Probability Mapper -> Excel & DuckDB (zero stray files).

Fetches live & recent news purely in memory from:
- NewsData.io (NEWSDATA_API_KEY from .env)
- Polygon.io / Massive (NEWS_KEY_3 from .env)
- 5 Free Unlimited RSS Feeds (ET Markets, LiveMint Markets, Business Standard, RBI Press, Google News Global)

Joins every headline against the 10-year empirical Nifty 50 event-reaction probability
table, maps affected Nifty 50 tickers, scores financial sentiment, and saves to:
- data/nifty_news_events_master.xlsx (8 styled sheets)
- data/nifty_microstructure.duckdb (adds news & event-study tables alongside Layers 1-6)
- data/parquet/news_live_tagged.parquet
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import duckdb
import openpyxl
import pandas as pd
import requests
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PARQUET_DIR = DATA_DIR / "parquet"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"
XLSX_PATH = DATA_DIR / "nifty_news_events_master.xlsx"
ENV_PATH = BASE_DIR / ".env"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

FREE_RSS_FEEDS = [
    ("ET_Markets", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("LiveMint_Markets", "https://www.livemint.com/rss/markets"),
    ("BS_Markets", "https://www.business-standard.com/rss/markets-106.rss"),
    ("RBI_Press_Releases", "https://www.rbi.org.in/pressreleases_rss.xml"),
    ("GoogleNews_Global_Macro", "https://news.google.com/rss/search?q=FOMC+OR+Brent+crude+OR+USD+INR+OR+FII+India+when:7d&hl=en-IN&gl=IN&ceid=IN:en"),
]

# Event categorization rules mapped to empirical 10Y event triggers when applicable
CATEGORY_RULES: list[tuple[str, str, str | None]] = [
    ("RBI_POLICY", r"\b(rbi|reserve bank|repo rate|mpc|monetary policy|crr|sdf|msf|liquidity)\b", "FX_INR_DROP"),
    ("US_FED", r"\b(fed|fomc|powell|federal reserve|rate cut|rate hike|treasury yield|us 10.?y|bond yield)\b", "US10Y_SPIKE"),
    ("BRENT_CRUDE", r"\b(brent|crude|oil price|opec|petroleum|omc|ongc)\b", "BRENT_SPIKE"),
    ("FX_INR", r"\b(rupee|usd.?inr|dollar index|dxy|forex|currency|depreciat)\b", "FX_INR_DROP"),
    ("FII_DII_FLOW", r"\b(fii|fpi|dii|foreign investor|inflow|outflow|sip|mutual fund)\b", None),
    ("INDIA_VIX_VOL", r"\b(india vix|vix|volatility|fear gauge|sell.?off|crash|plunge|tank)\b", "VIX_SPIKE"),
    ("US_GLOBAL_CUES", r"\b(s&p|nasdaq|dow jones|wall street|nikkei|hang seng|gift nifty|asian market)\b", "US_EQUITY_DROP"),
    ("GEOPOLITICS_WAR", r"\b(war|tariff|sanction|middle east|iran|israel|ukraine|russia|trump|trade war|geopolit)\b", "BRENT_SPIKE"),
    ("BUDGET_GOVT", r"\b(budget|finance minister|nirmala|stt|capex|fiscal|gst|election|sebi)\b", None),
    ("EARNINGS_RESULTS", r"\b(q[1-4]|earnings|net profit|revenue|guidance|nim|margin|dividend|buyback|result)\b", None),
    ("TECH_IT", r"\b(infosys|tcs|hcl tech|tech mahindra|wipro|it sector|ai deal|software)\b", "NASDAQ_DROP"),
    ("BANKING_FIN", r"\b(hdfc bank|icici bank|sbi|axis bank|kotak|bank nifty|npa|credit growth|lender)\b", "BANK_DIVERGE"),
    ("AUTO_METAL_ENERGY", r"\b(tata motors|maruti|mahindra|bajaj auto|steel|hindalco|metal|coal india|ntpc|power grid)\b", None),
    ("INDEX_REBALANCE", r"\b(rebalanc|nifty inclusion|exclusion|msci|ftse|free float|weightage)\b", None),
]

BULL_WORDS = {
    "surge", "rally", "jump", "gain", "rise", "soar", "beat", "record high", "bullish",
    "inflow", "upgrade", "strong", "boost", "rebound", "recovery", "buy", "outperform", "cool", "ease",
}
BEAR_WORDS = {
    "fall", "drop", "plunge", "crash", "slide", "slump", "sink", "selloff", "sell-off", "bearish",
    "outflow", "downgrade", "weak", "cut", "miss", "tariff", "war", "fear", "spike", "hike", "pressure", "loss",
}

STOCK_ALIASES: dict[str, list[str]] = {
    "HDFCBANK": ["hdfc bank", "hdfcbank"],
    "ICICIBANK": ["icici bank", "icicibank"],
    "RELIANCE": ["reliance", "ril", "jio"],
    "BHARTIARTL": ["bharti airtel", "airtel"],
    "LT": ["larsen", "l&t"],
    "SBIN": ["sbi", "state bank"],
    "AXISBANK": ["axis bank"],
    "INFY": ["infosys", "infy"],
    "KOTAKBANK": ["kotak"],
    "M&M": ["mahindra", "m&m"],
    "BAJFINANCE": ["bajaj finance"],
    "ETERNAL": ["eternal", "zomato"],
    "ITC": ["itc"],
    "TCS": ["tcs", "tata consultancy"],
    "SUNPHARMA": ["sun pharma"],
    "TITAN": ["titan"],
    "HINDUNILVR": ["hindustan unilever", "hul"],
    "BSE": ["bse ltd", "bse share"],
    "MARUTI": ["maruti"],
    "BEL": ["bharat electronics"],
    "NTPC": ["ntpc"],
    "HCLTECH": ["hcl tech", "hcltech"],
    "ADANIPORTS": ["adani ports"],
    "ULTRACEMCO": ["ultratech"],
    "HINDALCO": ["hindalco"],
    "TATASTEEL": ["tata steel"],
    "JSWSTEEL": ["jsw steel"],
    "INDIGO": ["indigo", "interglobe"],
    "SHRIRAMFIN": ["shriram finance"],
    "POWERGRID": ["power grid", "powergrid"],
    "TECHM": ["tech mahindra"],
    "GRASIM": ["grasim"],
    "EICHERMOT": ["eicher"],
    "ASIANPAINT": ["asian paints"],
    "BAJAJ-AUTO": ["bajaj auto"],
    "TRENT": ["trent"],
    "BAJAJFINSV": ["bajaj finserv"],
    "APOLLOHOSP": ["apollo hospital"],
    "NESTLEIND": ["nestle"],
    "COALINDIA": ["coal india"],
    "CIPLA": ["cipla"],
    "ONGC": ["ongc"],
    "MAXHEALTH": ["max health"],
    "DRREDDY": ["dr reddy", "dr. reddy"],
    "SBILIFE": ["sbi life"],
    "ADANIENT": ["adani enterprises"],
    "TATACONSUM": ["tata consumer"],
    "JIOFIN": ["jio financial"],
    "HDFCLIFE": ["hdfc life"],
    "TMPV": ["tata motors"],
}


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    if ENV_PATH.exists():
        for ln in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if "=" in ln and not ln.strip().startswith("#"):
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def clean_html(text: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", txt).strip()


def classify_article(title: str, desc: str) -> tuple[str, str | None, str, int, str]:
    blob = f"{title} {desc}".lower()
    event_cat = "GENERAL_MARKET"
    analog_key: str | None = None
    for cat, pat, analog in CATEGORY_RULES:
        if re.search(pat, blob):
            event_cat = cat
            analog_key = analog
            break

    # Map linked Nifty 50 symbols
    hits = [sym for sym, aliases in STOCK_ALIASES.items() if any(a in blob for a in aliases)]
    linked = ", ".join(hits[:6]) if hits else "NIFTY50"

    # Financial polarity score (invert for Nifty-inverse macro shocks: crude oil, VIX, weak INR, yields)
    b_cnt = sum(1 for w in BULL_WORDS if w in blob)
    s_cnt = sum(1 for w in BEAR_WORDS if w in blob)
    score = b_cnt - s_cnt
    if event_cat in {"BRENT_CRUDE", "INDIA_VIX_VOL", "FX_INR"}:
        score = -score
    if event_cat == "GEOPOLITICS_WAR" and score == 0:
        score = -1
    sent = "Bullish" if score > 0 else ("Bearish" if score < 0 else "Neutral")
    return event_cat, analog_key, sent, score, linked


def fetch_newsdata(api_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    items: list[dict[str, Any]] = []
    queries = [
        {"q": "Nifty 50 OR Sensex OR NSE", "country": "in", "language": "en"},
        {"q": "RBI OR FII OR rupee OR Brent crude", "country": "in", "language": "en"},
    ]
    status = "OK"
    err_msg = ""
    for q in queries:
        try:
            r = requests.get("https://newsdata.io/api/1/latest", params={"apikey": api_key, **q}, timeout=15)
            if r.status_code == 200:
                for a in r.json().get("results", []):
                    items.append(
                        {
                            "source": f"NewsData:{a.get('source_name') or a.get('source_id') or 'web'}",
                            "published_at": a.get("pubDate") or "",
                            "title": clean_html(a.get("title") or ""),
                            "description": clean_html(a.get("description") or "")[:300],
                            "url": a.get("link") or "",
                        }
                    )
            else:
                status = f"HTTP {r.status_code}"
                err_msg = r.text[:120]
        except Exception as e:
            status = "ERR"
            err_msg = str(e)[:120]
    return items, {"provider": "NewsData.io", "key_env": "NEWSDATA_API_KEY", "status": status, "articles": len(items), "notes": err_msg or "Active India market feed"}


def fetch_polygon(api_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    items: list[dict[str, Any]] = []
    status = "OK"
    err_msg = ""
    try:
        r = requests.get(
            "https://api.polygon.io/v2/reference/news",
            params={"apiKey": api_key, "limit": 35, "order": "desc", "sort": "published_utc"},
            timeout=15,
        )
        if r.status_code == 200:
            for a in r.json().get("results", []):
                pub = (a.get("publisher") or {}).get("name") or "Polygon"
                items.append(
                    {
                        "source": f"Polygon:{pub}",
                        "published_at": a.get("published_utc") or "",
                        "title": clean_html(a.get("title") or ""),
                        "description": clean_html(a.get("description") or "")[:300],
                        "url": a.get("article_url") or "",
                    }
                )
        else:
            status = f"HTTP {r.status_code}"
            err_msg = r.text[:120]
    except Exception as e:
        status = "ERR"
        err_msg = str(e)[:120]
    return items, {"provider": "Polygon.io / Massive", "key_env": "NEWS_KEY_3", "status": status, "articles": len(items), "notes": err_msg or "Active global equity/macro news feed"}


def fetch_rss_all() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    items: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    for name, url in FREE_RSS_FEEDS:
        cnt = 0
        st = "OK"
        note = "Free unlimited RSS"
        try:
            r = requests.get(url, headers=HEADERS, timeout=12)
            if r.status_code == 200:
                root = ET.fromstring(r.content)
                for it in root.findall(".//item"):
                    title = clean_html(it.findtext("title") or "")
                    desc = clean_html(it.findtext("description") or "")[:300]
                    link = (it.findtext("link") or "").strip()
                    pub = (it.findtext("pubDate") or "").strip()
                    if title:
                        items.append(
                            {
                                "source": name,
                                "published_at": pub,
                                "title": title,
                                "description": desc,
                                "url": link,
                            }
                        )
                        cnt += 1
            else:
                st = f"HTTP {r.status_code}"
                note = "Skipped / rate-limited"
        except Exception as e:
            st = "ERR"
            note = str(e)[:100]
        statuses.append({"provider": name, "key_env": "FREE_RSS", "status": st, "articles": cnt, "notes": note})
    return items, statuses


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
        if any(k in n for k in ("avg_t", "median_t", "fwd_t", "ret", "sentiment_score", "sentiment", "best_t", "worst_t"))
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


def main() -> None:
    t0 = time.perf_counter()
    env = load_env()

    # Load precomputed 10Y event study & stock betas
    prob_df = pd.read_parquet(PARQUET_DIR / "event_probabilities_10y.parquet")
    shocks_df = pd.read_parquet(PARQUET_DIR / "shock_days_10y.parquet")
    corr_df = pd.read_parquet(PARQUET_DIR / "macro_correlations.parquet")
    beta_df = pd.read_parquet(PARQUET_DIR / "stock_betas_5y.parquet")
    hist_df = pd.read_parquet(PARQUET_DIR / "nifty_macro_history_10y.parquet")

    prob_lookup = {
        r["category"]: r
        for r in prob_df.drop_duplicates(subset=["category"]).to_dict(orient="records")
    }

    # Gather live news from APIs + free RSS
    all_items: list[dict[str, Any]] = []
    source_statuses: list[dict[str, Any]] = []

    if env.get("NEWSDATA_API_KEY"):
        nd_items, nd_st = fetch_newsdata(env["NEWSDATA_API_KEY"])
        all_items.extend(nd_items)
        source_statuses.append(nd_st)

    if env.get("NEWS_KEY_3"):
        pg_items, pg_st = fetch_polygon(env["NEWS_KEY_3"])
        all_items.extend(pg_items)
        source_statuses.append(pg_st)

    # Record KEY2 cleanly as unidentified pending user confirmation
    if env.get("NEWS_KEY_2"):
        source_statuses.append(
            {
                "provider": "Unidentified API (NEWS_KEY_2)",
                "key_env": "NEWS_KEY_2",
                "status": "PENDING_NAME",
                "articles": 0,
                "notes": "Saved in .env; tell me provider name to wire it in",
            }
        )

    rss_items, rss_statuses = fetch_rss_all()
    all_items.extend(rss_items)
    source_statuses.extend(rss_statuses)

    # Deduplicate & tag every article with category, tickers, sentiment, and 10Y historical probability!
    seen: set[str] = set()
    tagged_rows: list[dict[str, Any]] = []
    now_iso = dt.datetime.now(dt.timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M IST")
    for art in all_items:
        norm_title = re.sub(r"[^a-z0-9]+", " ", art["title"].lower()).strip()
        if not norm_title:
            continue
        fp = hashlib.sha1(norm_title.encode("utf-8")).hexdigest()[:16]
        if fp in seen:
            continue
        seen.add(fp)

        cat, analog, sent, score, linked = classify_article(art["title"], art["description"])
        prob_row = prob_lookup.get(analog) if analog else None
        tagged_rows.append(
            {
                "fetched_at": now_iso,
                "source": art["source"],
                "published_at": art["published_at"],
                "event_category": cat,
                "sentiment": sent,
                "sentiment_score": score,
                "linked_stocks": linked,
                "title": art["title"],
                "hist_analog_event": prob_row["event_trigger"] if prob_row else "No direct 10Y quantitative trigger",
                "hist_prob_up_T1_pct": prob_row["prob_up_T1_pct"] if prob_row else None,
                "hist_avg_T1_pct": prob_row["avg_T1_pct"] if prob_row else None,
                "hist_prob_up_T5_pct": prob_row["prob_up_T5_pct"] if prob_row else None,
                "hist_avg_T5_pct": prob_row["avg_T5_pct"] if prob_row else None,
                "url": art["url"],
            }
        )

    news_df = pd.DataFrame(tagged_rows)
    cat_summary_df = (
        news_df.groupby(["event_category", "sentiment"]).size().unstack(fill_value=0).reset_index()
        if not news_df.empty
        else pd.DataFrame()
    )
    if not cat_summary_df.empty:
        num_cols = [c for c in cat_summary_df.columns if c != "event_category"]
        cat_summary_df["total"] = cat_summary_df[num_cols].sum(axis=1)
        cat_summary_df = cat_summary_df.sort_values("total", ascending=False).reset_index(drop=True)

    status_df = pd.DataFrame(source_statuses)
    # Keep last 500 trading days in Excel for snappy opening (full 2,462 days stay in Parquet + DuckDB!)
    hist_recent_df = hist_df.sort_values("date", ascending=False).head(500).reset_index(drop=True)

    # Save Parquet + DuckDB tables
    news_df.to_parquet(PARQUET_DIR / "news_live_tagged.parquet", index=False)
    con = duckdb.connect(str(DB_PATH))
    try:
        for tbl_name, df in [
            ("news_live_tagged", news_df),
            ("news_sources_status", status_df),
            ("event_probabilities_10y", prob_df),
            ("shock_days_10y", shocks_df),
            ("macro_correlations", corr_df),
            ("stock_betas_5y", beta_df),
            ("nifty_macro_history_10y", hist_df),
        ]:
            if df.empty:
                continue
            con.register("_tmp", df)
            con.execute(f"CREATE OR REPLACE TABLE {tbl_name} AS SELECT * FROM _tmp")
            con.unregister("_tmp")
        total_tables = len(con.execute("SHOW TABLES").fetchall())
    finally:
        con.close()

    # Save styled Excel workbook
    sheets = {
        "01_Live_News_Signals": news_df,
        "02_Event_Probabilities_10Y": prob_df,
        "03_Shock_Days_10Y": shocks_df,
        "04_Macro_Correlations": corr_df,
        "05_Stock_Betas_5Y": beta_df,
        "06_History_10Y_Recent": hist_recent_df,
        "07_News_Category_Summary": cat_summary_df,
        "08_API_Sources_Status": status_df,
    }
    with pd.ExcelWriter(XLSX_PATH, engine="openpyxl") as writer:
        for sname, df in sheets.items():
            if df.empty:
                continue
            ename = sname[:31]
            df.to_excel(writer, sheet_name=ename, index=False)
            _style_sheet(writer.sheets[ename], df)

    elapsed = time.perf_counter() - t0
    print(f"\n=== NEWS & EVENT-PROBABILITY STORE BUILT in {elapsed:.2f}s ===")
    print(f"Unique live news articles fetched & tagged: {len(news_df)} (from {len(all_items)} raw)")
    print(f"Excel:  {XLSX_PATH} ({XLSX_PATH.stat().st_size:,} bytes, {len(sheets)} sheets)")
    print(f"DuckDB: {DB_PATH} (now {total_tables} tables total!)")
    print("\nSources Status:")
    print(status_df[["provider", "status", "articles", "notes"]].to_string(index=False))
    if not cat_summary_df.empty:
        print("\nTop News Categories:")
        print(cat_summary_df.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
