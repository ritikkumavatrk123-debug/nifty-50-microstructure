"""Fetch dynamic live NSE & Nifty Indices microstructure data (Layers 3, 4, 5).

Endpoints fetched:
- Dynamic Nifty Indices Daily Snapshot CSV: ind_close_all_DDMMYYYY.csv (auto-fallback for holidays)
- NSE NextApi all-index snapshot: getIndexData&&type=All
- NSE Nifty Futures (3 active expiries): liveEquity-derivatives?index=nse50_fut + getSymbolDerivativesData
- NSE Dynamic Option Chain expiry discovery: getOptionChainDropdown&symbol=NIFTY
- NSE Dynamic Option Chain data: getOptionChainData&symbol=NIFTY&params=expiryDate=<next expiry>
- NSE Most Active Calls & Puts: getDerivativesMostActive
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
from pathlib import Path
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
MICRO_DIR = DATA_DIR / "microstructure"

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


def fetch_daily_snapshot_csv(session: requests.Session, ref_date: dt.date | None = None) -> dict[str, Any]:
    """Fetch ind_close_all_DDMMYYYY.csv, stepping back up to 5 days for weekends/holidays."""
    start = ref_date or dt.date.today()
    for offset in range(6):
        d = start - dt.timedelta(days=offset)
        tag = d.strftime("%d%m%Y")
        url = f"https://www.niftyindices.com/Daily_Snapshot/ind_close_all_{tag}.csv"
        resp = session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code == 200 and "Index Name" in resp.text:
            csv_path = MICRO_DIR / f"ind_close_all_{tag}.csv"
            csv_path.write_bytes(resp.content)
            rows = list(csv.DictReader(io.StringIO(resp.text)))
            nifty_row = next((r for r in rows if r["Index Name"].strip() == "Nifty 50"), None)
            if nifty_row is None:
                continue
            cleaned = {k.strip(): (v.strip() if isinstance(v, str) else v) for k, v in nifty_row.items()}
            out = {
                "url": url,
                "date_tag": tag,
                "index_date": cleaned.get("Index Date"),
                "open": float(cleaned["Open Index Value"]),
                "high": float(cleaned["High Index Value"]),
                "low": float(cleaned["Low Index Value"]),
                "close": float(cleaned["Closing Index Value"]),
                "points_change": float(cleaned["Points Change"]),
                "pct_change": float(cleaned["Change(%)"]),
                "volume": int(float(cleaned["Volume"])),
                "turnover_cr": float(cleaned["Turnover (Rs. Cr.)"]),
                "pe": float(cleaned["P/E"]),
                "pb": float(cleaned["P/B"]),
                "div_yield_pct": float(cleaned["Div Yield"]),
                "total_indices_in_csv": len(rows),
                "csv_path": str(csv_path),
            }
            print(
                f"Daily Snapshot CSV ({tag}): Nifty 50 Close={out['close']:.2f}, "
                f"Turnover=Rs {out['turnover_cr']:,.2f} Cr, P/E={out['pe']}, DivYield={out['div_yield_pct']}%"
            )
            return out
    raise RuntimeError("Could not fetch ind_close_all_DDMMYYYY.csv for the past 6 days.")


def fetch_all() -> dict[str, Any]:
    MICRO_DIR.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    try:
        session.get("https://www.nseindia.in/", headers=HEADERS, timeout=10)
    except Exception:
        pass

    # 1. Dynamic Nifty Indices Daily Snapshot CSV
    daily_csv = fetch_daily_snapshot_csv(session)

    # 2. NSE NextApi Index Data
    idx_resp = session.get(
        "https://www.nseindia.in/api/NextApi/apiClient?functionName=getIndexData&&type=All",
        headers=HEADERS,
        timeout=15,
    ).json()
    (MICRO_DIR / "index_data_all.json").write_text(json.dumps(idx_resp, indent=2), encoding="utf-8")

    # 3. Nifty Futures (3 active monthly expiries) + check getSymbolDerivativesData for extra OI change fields
    fut_resp = session.get(
        "https://www.nseindia.in/api/liveEquity-derivatives?index=nse50_fut",
        headers=HEADERS,
        timeout=15,
    ).json()
    (MICRO_DIR / "nifty_futures_raw.json").write_text(json.dumps(fut_resp, indent=2), encoding="utf-8")

    sym_deriv = session.get(
        "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolDerivativesData&symbol=NIFTY",
        headers=HEADERS,
        timeout=15,
    ).json()
    (MICRO_DIR / "symbol_derivatives_raw.json").write_text(json.dumps(sym_deriv, indent=2), encoding="utf-8")
    # Build lookup by identifier for any extra OI change data
    deriv_extra = {r["identifier"]: r for r in sym_deriv.get("data", []) if r.get("identifier")}

    # 4. Dynamic Option Chain expiry discovery
    exp_resp = session.get(
        "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi?functionName=getOptionChainDropdown&symbol=NIFTY",
        headers=HEADERS,
        timeout=15,
    ).json()
    expiry_dates = exp_resp.get("expiryDates", [])
    if not expiry_dates:
        raise RuntimeError("No expiry dates returned by getOptionChainDropdown.")
    nearest_expiry = expiry_dates[0]
    next_expiry = expiry_dates[1] if len(expiry_dates) > 1 else None
    print(f"Discovered dynamic expiries: nearest={nearest_expiry}, next={next_expiry} (total {len(expiry_dates)})")

    # 5. Fetch Option Chain for nearest active expiry
    oc_url = (
        "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi"
        f"?functionName=getOptionChainData&symbol=NIFTY&params=expiryDate={nearest_expiry}"
    )
    oc_resp = session.get(oc_url, headers=HEADERS, timeout=20).json()
    (MICRO_DIR / f"option_chain_{nearest_expiry}.json").write_text(json.dumps(oc_resp, indent=2), encoding="utf-8")
    print(f"Option Chain ({nearest_expiry}): {len(oc_resp.get('data', []))} strikes, underlying={oc_resp.get('underlyingValue')}")

    # 6. Most active Calls & Puts
    ma_calls = session.get(
        "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi?functionName=getDerivativesMostActive&symbol=NIFTY&callType=C",
        headers=HEADERS,
        timeout=15,
    ).json()
    ma_puts = session.get(
        "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi?functionName=getDerivativesMostActive&symbol=NIFTY&callType=P",
        headers=HEADERS,
        timeout=15,
    ).json()
    (MICRO_DIR / "most_active_options.json").write_text(
        json.dumps({"calls": ma_calls, "puts": ma_puts}, indent=2),
        encoding="utf-8",
    )

    bundle = {
        "fetched_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "daily_snapshot": daily_csv,
        "index_data_all": idx_resp,
        "futures_raw": fut_resp,
        "derivatives_extra_by_id": {
            k: {
                "changeinOpenInterest": v.get("changeinOpenInterest"),
                "pchangeinOpenInterest": v.get("pchangeinOpenInterest"),
                "openInterest": v.get("openInterest"),
                "closePrice": v.get("closePrice"),
                "lastPrice": v.get("lastPrice"),
            }
            for k, v in deriv_extra.items()
            if k.startswith("FUTIDX")
        },
        "expiry_dates": expiry_dates,
        "nearest_expiry": nearest_expiry,
        "next_expiry": next_expiry,
        "option_chain_url": oc_url,
        "option_chain": oc_resp,
        "most_active_calls": ma_calls.get("data", []),
        "most_active_puts": ma_puts.get("data", []),
    }
    (MICRO_DIR / "latest_raw_bundle.json").write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    return bundle


if __name__ == "__main__":
    fetch_all()
