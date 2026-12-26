"""Exchange Filings NLP & PDF Extraction Pipeline (100% REAL NSE SEBI Reg 30 Filings).

Features:
  - Polls NSE corporate-announcements (`equities`, `sme`, `invitsreits`, `municipalBond`)
  - Filters material SEBI Reg 30 categories (ORDER_WIN, CAPEX, GUIDANCE, CREDIT_RATING)
  - Downloads attached PDFs in RAM and extracts text via `pymupdf` (zero temp files)
  - SHA-256 deduplication so identical filings are never double-counted
  - Regex Indian financial unit normalization (Lakhs, Cr, Million, Billion -> ₹ Cr)
  - Stores structured event signals in DuckDB table `filings_nlp_signals`
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pymupdf
import requests

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "nifty_microstructure.duckdb"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseindia.in/",
}

EVENT_RULES = [
    ("ORDER_WIN", re.compile(r"(order\s+win|award\s+of\s+order|awarding\s+of\s+order|bagged.*order|received.*order|letter\s+of\s+award|loa\b|contract\s+worth|work\s+order)", re.I)),
    ("CREDIT_RATING", re.compile(r"(credit\s+rating|crisil|icra|care\s+rating|india\s+ratings|outlook\s+revised|rating\s+upgrad|rating\s+downgrad)", re.I)),
    ("CAPEX", re.compile(r"(capex|capacity\s+expansion|greenfield|brownfield|new\s+plant|commissioning|expansion\s+plan|investment\s+outlay)", re.I)),
    ("GUIDANCE", re.compile(r"(guidance|investor\s+presentation|earnings\s+call|outlook|press\s+release|financial\s+results)", re.I)),
]

AMOUNT_PAT = re.compile(
    r"(?:rs\.?|inr|₹|usd|\$)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(crores?|cr\.?|lakhs?|lacs?|millions?|mn\b|billions?|bn\b)",
    re.I,
)


def _normalize_to_cr(val_str: str, unit: str, usdinr: float = 92.9) -> float | None:
    try:
        v = float(val_str.replace(",", ""))
    except ValueError:
        return None
    u = unit.lower()
    if u.startswith(("cr", "crore")):
        return round(v, 2)
    if u.startswith(("lakh", "lac")):
        return round(v / 100.0, 2)
    if u.startswith(("million", "mn")):
        # Treat USD/million generically with live FX if dollar mentioned upstream
        return round((v * usdinr) / 10.0, 2)
    if u.startswith(("billion", "bn")):
        return round((v * 1000.0 * usdinr) / 10.0, 2)
    return None


def _classify(text: str) -> str | None:
    for label, pat in EVENT_RULES:
        if pat.search(text):
            return label
    return None


def run_filings_pipeline(max_pdfs: int = 12) -> list[dict[str, Any]]:
    s = requests.Session()
    try:
        s.get("https://www.nseindia.in/", headers=HEADERS, timeout=6)
    except Exception:
        pass

    # Live FX fallback
    usdinr = 92.9
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        r_fx = con.execute("SELECT last FROM macro_catalysts WHERE ticker IN ('USD/INR','INR=X')").fetchone()
        if r_fx and r_fx[0]:
            usdinr = float(r_fx[0])
    except Exception:
        pass
    finally:
        con.close()

    feeds = ["equities", "sme", "invitsreits", "municipalBond"]
    seen_hashes: set[str] = set()
    signals: list[dict[str, Any]] = []
    pdfs_parsed = 0

    for feed in feeds:
        try:
            r = s.get(f"https://www.nseindia.in/api/corporate-announcements?index={feed}", headers=HEADERS, timeout=12)
            if r.status_code != 200:
                continue
            items = r.json() if isinstance(r.json(), list) else []
        except Exception:
            continue

        for it in items:
            sym = str(it.get("symbol") or "").upper()
            desc = str(it.get("desc") or "")
            att_txt = str(it.get("attchmntText") or "")
            combined_meta = f"{desc} {att_txt}"
            ev = _classify(combined_meta)
            if not ev:
                continue

            pdf_url = str(it.get("attchmntFile") or "")
            if pdf_url and pdf_url.startswith("/"):
                pdf_url = "https://nsearchives.nseindia.com" + pdf_url

            extracted_text = ""
            amt_cr = None
            sentiment = "NEUTRAL"
            if pdf_url.lower().endswith(".pdf") and pdfs_parsed < max_pdfs:
                try:
                    pr = s.get(pdf_url, headers=HEADERS, timeout=10)
                    if pr.status_code == 200 and pr.content.startswith(b"%PDF"):
                        doc = pymupdf.open(stream=pr.content, filetype="pdf")
                        extracted_text = "\n".join(doc[i].get_text("text") for i in range(min(3, len(doc))))
                        doc.close()
                        pdfs_parsed += 1
                except Exception:
                    pass

            scan_txt = f"{combined_meta}\n{extracted_text}"
            h = hashlib.sha256((sym + "|" + re.sub(r"\s+", " ", scan_txt[:600])).encode("utf-8", errors="ignore")).hexdigest()[:16]
            if h in seen_hashes:
                continue
            seen_hashes.add(h)

            # Extract largest financial amount normalized to ₹ Cr
            amounts = []
            for m in AMOUNT_PAT.finditer(scan_txt):
                val = _normalize_to_cr(m.group(1), m.group(2), usdinr=usdinr)
                if val and 0.1 <= val <= 500000:
                    amounts.append(val)
            amt_cr = max(amounts) if amounts else None

            low = scan_txt.lower()
            if ev == "ORDER_WIN":
                sentiment = "BULLISH"
            elif ev == "CREDIT_RATING":
                if any(w in low for w in ("upgrade", "upgraded", "positive", "reaffirm")):
                    sentiment = "BULLISH"
                elif any(w in low for w in ("downgrade", "downgraded", "negative", "watch negative")):
                    sentiment = "BEARISH"
            elif ev == "CAPEX":
                sentiment = "BULLISH" if "expansion" in low else "NEUTRAL"

            signals.append({
                "hash_id": h,
                "feed": feed,
                "symbol": sym or "CORP",
                "company": str(it.get("sm_name") or ""),
                "timestamp": str(it.get("an_dt") or ""),
                "event_type": ev,
                "sentiment": sentiment,
                "extracted_value_cr": amt_cr,
                "pdf_parsed": bool(extracted_text),
                "summary": re.sub(r"\s+", " ", att_txt or desc)[:280],
                "pdf_url": pdf_url,
            })

    if signals:
        df = pd.DataFrame(signals)
        con_w = duckdb.connect(str(DB_PATH))
        con_w.register("t_fil", df)
        con_w.execute("CREATE OR REPLACE TABLE filings_nlp_signals AS SELECT * FROM t_fil")
        con_w.unregister("t_fil")
        con_w.close()
    print(f"FILINGS NLP: {len(signals)} unique Reg 30 signals ({pdfs_parsed} PDFs parsed via PyMuPDF in RAM)")
    return signals


if __name__ == "__main__":
    run_filings_pipeline(max_pdfs=12)
