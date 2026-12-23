"""Fetch NSE heatmap endpoints, Nifty 50 constituent CSV, daily weights, and factsheet PDF.

Saves raw JSON snapshots under ./data/raw/, parses the factsheet PDF into
./data/factsheet_parsed.json, and tracks factsheet changes across runs using
./data/factsheet_history.json.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html as html_lib
import json
import re
from pathlib import Path
from typing import Any

import pymupdf
import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

HEATMAP_ENDPOINTS: list[dict[str, Any]] = [
    {
        "key": "nifty_50",
        "label": "NIFTY 50",
        "user_note": "heatmap",
        "category": "Broad Market Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Broad%20Market%20Indices&indices=NIFTY%2050",
        "requested": True,
    },
    {
        "key": "nifty_finsrv25_50",
        "label": "NIFTY Financial Services 25/50",
        "user_note": "nifty financial service",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20FINSRV25%2050",
        "requested": True,
    },
    {
        "key": "nifty_oil_and_gas",
        "label": "NIFTY Oil & Gas",
        "user_note": "oil and natural gas",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20OIL%20AND%20GAS",
        "requested": True,
    },
    {
        "key": "nifty_auto",
        "label": "NIFTY Auto",
        "user_note": "auto",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20AUTO",
        "requested": True,
    },
    {
        "key": "nifty_fmcg",
        "label": "NIFTY FMCG",
        "user_note": "fmcg",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20FMCG",
        "requested": True,
    },
    {
        "key": "nifty_ms_it_telcm",
        "label": "NIFTY MidSmall IT & Telecom",
        "user_note": "telecom 5.40%",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20MS%20IT%20TELCM",
        "requested": True,
    },
    {
        "key": "nifty_healthcare",
        "label": "NIFTY Healthcare",
        "user_note": "healthcare",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20HEALTHCARE",
        "requested": True,
    },
    {
        "key": "nifty_reits_realty",
        "label": "NIFTY REITs & Realty",
        "user_note": "realty (construction)",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20REITS%20REALTY",
        "requested": True,
    },
    {
        "key": "nifty_metal",
        "label": "NIFTY Metal",
        "user_note": "metal",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20METAL",
        "requested": True,
    },
    {
        "key": "nifty_it_reference",
        "label": "NIFTY IT (Supplementary Reference)",
        "user_note": "supplementary reference for IT sector (7.91%)",
        "category": "Sectoral Indices",
        "url": "https://www.nseindia.in/api/heatmap-symbols?type=Sectoral%20Indices&indices=NIFTY%20IT",
        "requested": False,
    },
]

FACTSHEET_URL = "https://www.niftyindices.com/Factsheet/ind_nifty50.pdf"
CONSTITUENTS_CSV_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty50list.csv"
STOCKMOJO_URL = "https://stockmojo.in/index-weightage"


def ensure_dirs() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)


def fetch_heatmaps(session: requests.Session) -> dict[str, Any]:
    results: dict[str, Any] = {}
    summary: list[dict[str, Any]] = []
    for ep in HEATMAP_ENDPOINTS:
        key = ep["key"]
        print(f"Fetching {ep['label']} ({key})...")
        resp = session.get(ep["url"], headers=HEADERS, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        (RAW_DIR / f"{key}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        results[key] = data
        last_updated = data[0].get("lastUpdatedTime") if isinstance(data, list) and data else None
        summary.append(
            {
                "key": key,
                "label": ep["label"],
                "user_note": ep["user_note"],
                "requested": ep["requested"],
                "category": ep["category"],
                "url": ep["url"],
                "count": len(data) if isinstance(data, list) else 0,
                "last_updated": last_updated,
                "symbols": [row.get("symbol") for row in data] if isinstance(data, list) else [],
            }
        )
        print(f"  -> {len(data)} symbols (lastUpdatedTime={last_updated})")
    (DATA_DIR / "heatmaps_summary.json").write_text(
        json.dumps(
            {
                "fetched_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
                "indices": summary,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return results


def fetch_constituents_csv(session: requests.Session) -> Path:
    print(f"Fetching Nifty 50 constituents CSV from {CONSTITUENTS_CSV_URL}...")
    resp = session.get(CONSTITUENTS_CSV_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    out = DATA_DIR / "ind_nifty50list.csv"
    out.write_bytes(resp.content)
    print(f"  -> Saved {len(resp.content)} bytes")
    return out


def fetch_stockmojo_weights(session: requests.Session) -> dict[str, Any]:
    print(f"Fetching daily Nifty 50 constituent weights from {STOCKMOJO_URL}...")
    resp = session.get(STOCKMOJO_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    html = resp.text

    plain_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    as_of_match = re.search(r"as of\s+([0-9]{1,2}\s+[A-Za-z]+\s+[0-9]{4})", plain_text, re.I)
    as_of_date = as_of_match.group(1) if as_of_match else None

    rows = re.findall(
        r"<tr[^>]*>\s*<td[^>]*>(\d+)</td>\s*<td[^>]*>([^<]+)</td>\s*<td[^>]*>([0-9.]+)(?:<!--\s*-->)?%</td>\s*</tr>",
        html,
    )
    constituents = [
        {"rank": int(rank), "symbol": html_lib.unescape(sym.strip()), "raw_weight_pct": float(wt)}
        for rank, sym, wt in rows[:50]
    ]
    if len(constituents) != 50:
        raise RuntimeError(f"Expected 50 constituents from StockMojo, got {len(constituents)}")

    raw_sum = round(sum(c["raw_weight_pct"] for c in constituents), 4)
    payload = {
        "source_url": STOCKMOJO_URL,
        "fetched_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "as_of_date": as_of_date,
        "count": len(constituents),
        "raw_sum_pct": raw_sum,
        "constituents": constituents,
    }
    (DATA_DIR / "stockmojo_weights.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"  -> {len(constituents)} stocks (as_of={as_of_date}, raw_sum={raw_sum}%)")
    return payload


def parse_factsheet_pdf(pdf_path: Path) -> dict[str, Any]:
    doc = pymupdf.open(pdf_path)
    pages_text = [page.get_text("text") for page in doc]
    doc.close()
    full_text = "\n\n--- PAGE BREAK ---\n\n".join(pages_text)
    (DATA_DIR / "factsheet_text.txt").write_text(full_text, encoding="utf-8")

    as_on_match = re.search(r"([A-Z][a-z]+\s+\d{1,2},\s+\d{4})", full_text)
    as_on_date = as_on_match.group(1) if as_on_match else None

    top_constituents: list[dict[str, Any]] = []
    tc_match = re.search(
        r"Top constituents by weightage(.*?)(?:Index\s+Methodology|Portfolio\s+Characteristics|Index\s+Ret|Fundamentals|Risk|NSE\s+Indices|©|#\s*QTD)",
        full_text,
        re.S | re.I,
    )
    if tc_match:
        lines = [ln.strip() for ln in tc_match.group(1).splitlines() if ln.strip()]
        i = 0
        while i < len(lines):
            if lines[i].lower() in {"company's name", "company name", "weight(%)", "weight (%)", "weight"}:
                i += 1
                continue
            if i + 1 < len(lines) and re.fullmatch(r"\d+\.\d{1,2}", lines[i + 1]):
                top_constituents.append({"name": lines[i], "weight_pct": float(lines[i + 1])})
                i += 2
            else:
                i += 1

    sectors: list[dict[str, Any]] = []
    sec_match = re.search(
        r"Sector Representation(.*?)(?:Top constituents|Index\s+Methodology|Portfolio\s+Characteristics|©)",
        full_text,
        re.S | re.I,
    )
    if sec_match:
        lines = [ln.strip() for ln in sec_match.group(1).splitlines() if ln.strip()]
        i = 0
        while i < len(lines):
            if lines[i].lower() in {"sector", "weight(%)", "weight (%)", "weight"}:
                i += 1
                continue
            if i + 1 < len(lines) and re.fullmatch(r"\d+\.\d{1,2}", lines[i + 1]):
                sectors.append({"sector": lines[i], "weight_pct": float(lines[i + 1])})
                i += 2
            else:
                i += 1

    # Extract fundamentals (P/E, P/B, Dividend Yield) if present
    fundamentals: dict[str, float | None] = {"pe": None, "pb": None, "dividend_yield": None}
    fund_block = re.search(r"Fundamentals(.*?)Sector Representation", full_text, re.S | re.I)
    if fund_block:
        vals = re.findall(r"\d+\.\d{2}", fund_block.group(1))
        if len(vals) >= 3:
            # Order in PDF text: Dividend Yield, P/E, P/B labels with values interleaved
            nums = [float(v) for v in vals]
            pe = next((n for n in nums if n > 10), None)
            rest = [n for n in nums if n != pe]
            fundamentals = {
                "pe": pe,
                "pb": max(rest) if rest else None,
                "dividend_yield": min(rest) if rest else None,
            }

    return {
        "source_url": FACTSHEET_URL,
        "page_count": len(pages_text),
        "as_on_date_detected": as_on_date,
        "fundamentals_detected": fundamentals,
        "sectors": sectors,
        "sector_sum_pct": round(sum(s["weight_pct"] for s in sectors), 2),
        "top_constituents": top_constituents,
        "top_constituents_sum_pct": round(sum(c["weight_pct"] for c in top_constituents), 2),
    }


def fetch_factsheet(session: requests.Session) -> dict[str, Any]:
    print(f"Fetching Nifty 50 factsheet PDF from {FACTSHEET_URL}...")
    resp = session.get(FACTSHEET_URL, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    pdf_bytes = resp.content
    sha256 = hashlib.sha256(pdf_bytes).hexdigest()

    pdf_path = DATA_DIR / "ind_nifty50.pdf"
    prev_parsed_path = DATA_DIR / "factsheet_parsed.json"
    history_path = DATA_DIR / "factsheet_history.json"

    prev_parsed = json.loads(prev_parsed_path.read_text(encoding="utf-8")) if prev_parsed_path.exists() else None
    history = json.loads(history_path.read_text(encoding="utf-8")) if history_path.exists() else []

    pdf_path.write_bytes(pdf_bytes)
    parsed = parse_factsheet_pdf(pdf_path)
    now_iso = dt.datetime.now(dt.timezone.utc).astimezone().isoformat()
    parsed["fetched_at"] = now_iso
    parsed["sha256"] = sha256
    parsed["size_bytes"] = len(pdf_bytes)
    parsed["http_last_modified"] = resp.headers.get("Last-Modified")
    parsed["http_etag"] = resp.headers.get("ETag")

    diff: dict[str, Any] = {"changed": True, "reason": "initial_fetch"}
    if prev_parsed:
        if prev_parsed.get("sha256") == sha256:
            diff = {
                "changed": False,
                "reason": "identical_sha256",
                "as_on_date": parsed.get("as_on_date_detected"),
            }
        else:
            prev_sec = {s["sector"]: s["weight_pct"] for s in prev_parsed.get("sectors", [])}
            curr_sec = {s["sector"]: s["weight_pct"] for s in parsed.get("sectors", [])}
            sector_changes = [
                {
                    "sector": sec,
                    "old_pct": prev_sec.get(sec),
                    "new_pct": curr_sec.get(sec),
                    "delta_pct": round((curr_sec.get(sec) or 0) - (prev_sec.get(sec) or 0), 2),
                }
                for sec in sorted(set(prev_sec) | set(curr_sec))
                if prev_sec.get(sec) != curr_sec.get(sec)
            ]

            prev_tc = {c["name"]: c["weight_pct"] for c in prev_parsed.get("top_constituents", [])}
            curr_tc = {c["name"]: c["weight_pct"] for c in parsed.get("top_constituents", [])}
            constituent_changes = [
                {
                    "name": name,
                    "old_pct": prev_tc.get(name),
                    "new_pct": curr_tc.get(name),
                    "delta_pct": round((curr_tc.get(name) or 0) - (prev_tc.get(name) or 0), 2),
                }
                for name in sorted(set(prev_tc) | set(curr_tc))
                if prev_tc.get(name) != curr_tc.get(name)
            ]

            diff = {
                "changed": True,
                "reason": "sha256_updated",
                "previous_as_on": prev_parsed.get("as_on_date_detected"),
                "new_as_on": parsed.get("as_on_date_detected"),
                "sector_changes": sector_changes,
                "constituent_changes": constituent_changes,
            }

    parsed["diff_from_previous"] = diff
    prev_parsed_path.write_text(json.dumps(parsed, indent=2), encoding="utf-8")

    # Record check status log
    if diff["changed"]:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        archive_dir = DATA_DIR / "factsheet_archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        (archive_dir / f"ind_nifty50_{stamp}.pdf").write_bytes(pdf_bytes)
        history.append(
            {
                "fetched_at": now_iso,
                "sha256": sha256,
                "as_on_date_detected": parsed.get("as_on_date_detected"),
                "http_last_modified": parsed.get("http_last_modified"),
                "diff": diff,
            }
        )
        history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    print(
        f"  -> {len(pdf_bytes)} bytes, sha256={sha256[:12]}..., "
        f"as_on={parsed.get('as_on_date_detected')}, "
        f"sectors={len(parsed['sectors'])} (sum={parsed['sector_sum_pct']}%), "
        f"top_constituents={len(parsed['top_constituents'])} (sum={parsed['top_constituents_sum_pct']}%), "
        f"changed={diff['changed']} ({diff['reason']})"
    )
    return parsed


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch NSE heatmaps, weights, CSV, and Nifty 50 factsheet.")
    parser.add_argument(
        "--check-factsheet",
        action="store_true",
        help="Only check and download the Nifty 50 factsheet PDF and report changes.",
    )
    args = parser.parse_args()

    ensure_dirs()
    session = requests.Session()
    if not args.check_factsheet:
        fetch_heatmaps(session)
        fetch_constituents_csv(session)
        fetch_stockmojo_weights(session)
    fetch_factsheet(session)


if __name__ == "__main__":
    main()
