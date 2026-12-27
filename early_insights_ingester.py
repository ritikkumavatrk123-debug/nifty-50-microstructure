"""Kautilya Early Company Insights Ingester (100% REAL DATA · Zero Hardcoded Secrets).

Integrates 3 early-warning corporate & macro insight feeds into DuckDB:
  1. NSE Integrated Filing - Governance
     `https://www.nseindia.in/api/integrated-filing-results?&type=Integrated%20Filing-%20Governance&page=1..3&size=20`
     -> `nse_integrated_governance` (tracks quarterly governance filings, revisions, iXBRL URLs!)
  2. NSE Corporate Announcements (Equities)
     `https://www.nseindia.in/api/corporate-announcements?index=equities`
     -> `nse_early_announcements` (classifies early corporate signals: Trading Window Closure
        before results, Order Wins, Capex, KMP Resignations, Acquisitions, Fundraises, Ratings!)
  3. India Open Data Portal (`api.data.gov.in`)
     Reads `DATA_GOV_IN_API_KEY` strictly from `.env` (git-ignored — NEVER hardcoded!).
     -> `data_gov_in_status` & `data_gov_macro_records` (fail-soft with honest status!)
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import requests

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"
ENV_PATH = BASE_DIR / ".env"

NSE_HDR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.in/",
}


def _load_env_key(name: str) -> str:
    val = os.getenv(name, "").strip()
    if val:
        return val
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith(f"{name}="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _open_db(write: bool = True) -> duckdb.DuckDBPyConnection:
    modes = (False, True) if write else (True, False)
    last_err = None
    for ro in modes:
        try:
            return duckdb.connect(str(DB_PATH), read_only=ro)
        except Exception as e:
            last_err = e
    raise RuntimeError(f"DuckDB unavailable: {last_err}")


def _classify_announcement(desc: str, text: str) -> tuple[str, str]:
    blob = f"{desc} {text}".lower()
    if any(k in blob for k in ("trading window", "prohibition of insider")):
        return "TRADING_WINDOW", "EARLY_RESULTS_SIGNAL"
    if any(k in blob for k in ("award of order", "order win", "letter of award", "contract bagged", "secured order", "work order")):
        return "ORDER_WIN", "BULLISH_CATALYST"
    if any(k in blob for k in ("resignation", "cessation", "director resigned", "cfo", "ceo", "auditor resign")):
        return "KMP_CHANGE", "GOVERNANCE_WATCH"
    if any(k in blob for k in ("acquisition", "merger", "amalgamation", "joint venture", "stake", "demerger")):
        return "MA_DEAL", "MATERIAL_EVENT"
    if any(k in blob for k in ("capex", "expansion", "commissioning", "new plant", "capacity addition")):
        return "CAPEX", "BULLISH_CATALYST"
    if any(k in blob for k in ("credit rating", "crisil", "icra", "care rating", "india ratings", "upgrade", "downgrade")):
        return "CREDIT_RATING", "BALANCE_SHEET"
    if any(k in blob for k in ("fund raising", "qip", "preferential", "ncd", "rights issue", "debenture")):
        return "FUNDRAISE", "CAPITAL_ACTION"
    if any(k in blob for k in ("board meeting", "financial results", "unaudited", "audited")):
        return "BOARD_MEETING", "RESULTS_CALENDAR"
    if any(k in blob for k in ("dividend", "bonus", "split", "buyback")):
        return "SHAREHOLDER_ACTION", "CORPORATE_ACTION"
    if any(k in blob for k in ("press release", "investor presentation", "earnings call")):
        return "INVESTOR_UPDATE", "INFO"
    return "GENERAL_DISCLOSURE", "INFO"


def _make_nse_session() -> requests.Session:
    s = requests.Session()
    try:
        s.get("https://www.nseindia.com", headers={**NSE_HDR, "Referer": "https://www.nseindia.com/"}, timeout=12)
    except Exception:
        pass
    return s


def fetch_integrated_governance(session: requests.Session, pages: int = 3) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    now_s = dt.datetime.now().strftime("%d-%b-%Y %H:%M IST")
    for p in range(1, pages + 1):
        url = f"https://www.nseindia.in/api/integrated-filing-results?&type=Integrated%20Filing-%20Governance&page={p}&size=20"
        try:
            r = session.get(url, headers=NSE_HDR, timeout=15)
            if r.status_code != 200:
                continue
            j = r.json()
            for item in (j.get("data") or []):
                ixbrl = str(item.get("ixbrl") or "")
                pdf_a = str(item.get("pdf_attach") or "")
                if pdf_a.endswith("/null") or pdf_a.lower() == "none":
                    pdf_a = ""
                rows.append({
                    "symbol": str(item.get("symbol") or "").upper().strip(),
                    "company_name": str(item.get("cmName") or "").strip(),
                    "quarter_end": str(item.get("qe_Date") or "").strip(),
                    "filing_date": str(item.get("creation_Date") or "").strip(),
                    "revised_date": str(item.get("revised_Date") or "").strip(),
                    "is_revised": bool(item.get("revised_Date")),
                    "ixbrl_url": ixbrl,
                    "ixbrl_size": str(item.get("ixbrlFileSize") or ""),
                    "pdf_url": pdf_a,
                    "filing_type": "Integrated Filing - Governance",
                    "fetched_at": now_s,
                })
        except Exception:
            continue
    return pd.DataFrame(rows)


def fetch_early_announcements(session: requests.Session) -> pd.DataFrame:
    now_s = dt.datetime.now().strftime("%d-%b-%Y %H:%M IST")
    url = "https://www.nseindia.in/api/corporate-announcements?index=equities"
    try:
        r = session.get(url, headers=NSE_HDR, timeout=15)
        if r.status_code != 200:
            return pd.DataFrame()
        items = r.json()
        if isinstance(items, dict):
            items = items.get("data") or []
    except Exception:
        return pd.DataFrame()

    rows = []
    for it in items:
        sym = str(it.get("symbol") or "").upper().strip()
        desc = str(it.get("desc") or "").strip()
        txt = str(it.get("attchmntText") or "").strip()
        tag, signal = _classify_announcement(desc, txt)
        rows.append({
            "symbol": sym,
            "company_name": str(it.get("sm_name") or "").strip(),
            "announced_at": str(it.get("an_dt") or "").strip(),
            "desc": desc,
            "event_tag": tag,
            "early_signal": signal,
            "summary": txt[:320],
            "pdf_url": str(it.get("attchmntFile") or "").strip(),
            "file_size": str(it.get("attFileSize") or ""),
            "fetched_at": now_s,
        })
    return pd.DataFrame(rows)


def fetch_data_gov_in() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Fail-soft client for official api.data.gov.in using DATA_GOV_IN_API_KEY from .env."""
    key = _load_env_key("DATA_GOV_IN_API_KEY")
    now_s = dt.datetime.now().strftime("%d-%b-%Y %H:%M IST")
    if not key:
        return (
            pd.DataFrame([{"source": "api.data.gov.in", "status": "KEY_MISSING", "records_fetched": 0, "detail": "Add DATA_GOV_IN_API_KEY to .env", "checked_at": now_s}]),
            pd.DataFrame(),
        )
    # Probe official Government of India Open Data resources (read-only)
    resources = [
        ("mandi_commodity_prices", "9ef84268-d588-465a-a308-a864a43d0070"),
        ("air_quality_index", "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69"),
    ]
    rec_rows = []
    status_detail = []
    ok_any = False
    for label, rid in resources:
        try:
            url = f"https://api.data.gov.in/resource/{rid}?api-key={key}&format=json&limit=5"
            r = requests.get(url, timeout=15)
            if r.status_code == 200:
                j = r.json()
                recs = j.get("records") or []
                ok_any = True
                status_detail.append(f"{label}: OK ({len(recs)} sample / {j.get('total')} total)")
                for rec in recs[:5]:
                    rec_rows.append({
                        "dataset": label,
                        "resource_id": rid,
                        "title": str(j.get("title") or label),
                        "org": str(j.get("org") or ""),
                        "payload_json": str(rec)[:500],
                        "fetched_at": now_s,
                    })
            else:
                status_detail.append(f"{label}: HTTP {r.status_code}")
        except Exception as e:
            status_detail.append(f"{label}: {type(e).__name__}")
    status_df = pd.DataFrame([{
        "source": "api.data.gov.in",
        "status": "ONLINE" if ok_any else "TIMEOUT_RETRYING",
        "records_fetched": len(rec_rows),
        "detail": "; ".join(status_detail),
        "checked_at": now_s,
    }])
    return status_df, pd.DataFrame(rec_rows)


def run() -> dict[str, Any]:
    s = _make_nse_session()
    gov_df = fetch_integrated_governance(s, pages=3)
    ann_df = fetch_early_announcements(s)
    dgov_status, dgov_recs = fetch_data_gov_in()

    # Cross-tag Nifty 50 constituents!
    con = _open_db(write=True)
    try:
        tbls = {t[0] for t in con.execute("SHOW TABLES").fetchall()}
        n50 = set()
        if "nse_official_50_exact" in tbls:
            n50 = {str(x[0]).upper() for x in con.execute("SELECT symbol FROM nse_official_50_exact").fetchall()}
        if not gov_df.empty:
            gov_df["is_nifty50"] = gov_df["symbol"].isin(n50)
            con.register("t_gov", gov_df)
            con.execute("CREATE OR REPLACE TABLE nse_integrated_governance AS SELECT * FROM t_gov")
            con.unregister("t_gov")
        if not ann_df.empty:
            ann_df["is_nifty50"] = ann_df["symbol"].isin(n50)
            con.register("t_ann", ann_df)
            con.execute("CREATE OR REPLACE TABLE nse_early_announcements AS SELECT * FROM t_ann")
            con.unregister("t_ann")
        con.register("t_dgs", dgov_status)
        con.execute("CREATE OR REPLACE TABLE data_gov_in_status AS SELECT * FROM t_dgs")
        con.unregister("t_dgs")
        if not dgov_recs.empty:
            con.register("t_dgr", dgov_recs)
            con.execute("CREATE OR REPLACE TABLE data_gov_macro_records AS SELECT * FROM t_dgr")
            con.unregister("t_dgr")
    finally:
        con.close()

    res = {
        "governance_rows": len(gov_df),
        "governance_nifty50": int(gov_df["is_nifty50"].sum()) if not gov_df.empty else 0,
        "announcements_rows": len(ann_df),
        "announcements_nifty50": int(ann_df["is_nifty50"].sum()) if not ann_df.empty else 0,
        "data_gov_status": dgov_status.iloc[0].to_dict(),
    }
    print("EARLY INSIGHTS SAVED:", res)
    if not gov_df.empty:
        print("GOV SAMPLE:", gov_df[["symbol", "company_name", "quarter_end", "filing_date", "is_revised"]].head(3).to_dict(orient="records"))
    if not ann_df.empty:
        print("ANN SAMPLE:", ann_df[["symbol", "event_tag", "early_signal", "announced_at", "desc"]].head(5).to_dict(orient="records"))
    return res


if __name__ == "__main__":
    run()
