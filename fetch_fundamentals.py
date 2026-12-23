"""Fetch live Nifty 50 spot, near-month futures, and shares/float for all 50 constituents."""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
from pathlib import Path
from typing import Any

import requests
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

# Handle NSE tickers whose Yahoo Finance symbol differs (if any)
YF_TICKER_OVERRIDES: dict[str, str] = {
    "M&M": "M&M.NS",
    "BAJAJ-AUTO": "BAJAJ-AUTO.NS",
}


def fetch_market_snapshot() -> dict[str, Any]:
    session = requests.Session()
    all_idx = session.get("https://www.nseindia.in/api/allIndices", headers=HEADERS, timeout=15).json()
    n50 = next(r for r in all_idx["data"] if r.get("index") == "NIFTY 50")

    fut_resp = session.get(
        "https://www.nseindia.in/api/liveEquity-derivatives?index=nse50_fut",
        headers=HEADERS,
        timeout=15,
    ).json()
    futures = fut_resp.get("data", [])

    snapshot = {
        "fetched_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "nifty_50_spot": {
            "last": float(n50["last"]),
            "previous_close": float(n50["previousClose"]),
            "open": float(n50["open"]),
            "high": float(n50["high"]),
            "low": float(n50["low"]),
            "variation": float(n50["variation"]),
            "percent_change": float(n50["percentChange"]),
            "year_high": float(n50.get("yearHigh") or 0),
            "year_low": float(n50.get("yearLow") or 0),
        },
        "lot_size": 65,
        "lot_size_source": "NSE 2026 F&O contract specification (65 units per Nifty 50 lot)",
        "futures_contracts": [
            {
                "identifier": f.get("identifier"),
                "expiry_date": f.get("expiryDate"),
                "last_price": float(f["lastPrice"]) if f.get("lastPrice") is not None else None,
                "change": float(f["change"]) if f.get("change") is not None else None,
                "p_change": float(f["pChange"]) if f.get("pChange") is not None else None,
                "open_interest": f.get("openInterest"),
                "underlying_value": float(f["underlyingValue"]) if f.get("underlyingValue") is not None else None,
            }
            for f in futures
        ],
    }
    (DATA_DIR / "nifty50_market_snapshot.json").write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    print(
        f"Spot NIFTY 50: {snapshot['nifty_50_spot']['last']:.2f} "
        f"({snapshot['nifty_50_spot']['variation']:+.2f} / {snapshot['nifty_50_spot']['percent_change']:+.2f}%), "
        f"Futures contracts: {len(futures)}"
    )
    return snapshot


def fetch_one_stock(row: dict[str, Any]) -> dict[str, Any]:
    sym = row["symbol"]
    yf_sym = YF_TICKER_OVERRIDES.get(sym, f"{sym}.NS")
    try:
        info = yf.Ticker(yf_sym).info
        shares = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding")
        flt = info.get("floatShares")
        mcap = info.get("marketCap")
        price = info.get("currentPrice") or row["last_price"]
        raw_iwf = (flt / shares) if (shares and flt) else None
        # Clamp IWF strictly to (0, 1] because Yahoo floatShares can slightly exceed reported shares around corporate actions
        if raw_iwf is not None and raw_iwf > 1.0:
            iwf = 1.0
        else:
            iwf = raw_iwf
        return {
            "symbol": sym,
            "yf_symbol": yf_sym,
            "nse_last_price": row["last_price"],
            "yf_current_price": price,
            "shares_outstanding": int(shares) if shares else None,
            "float_shares": int(flt) if flt else None,
            "yf_market_cap_rs": float(mcap) if mcap else None,
            "iwf_from_yf_raw": round(raw_iwf, 6) if raw_iwf is not None else None,
            "iwf_from_yf_clamped": round(iwf, 6) if iwf is not None else None,
            "error": None,
        }
    except Exception as e:
        return {
            "symbol": sym,
            "yf_symbol": yf_sym,
            "nse_last_price": row["last_price"],
            "shares_outstanding": None,
            "float_shares": None,
            "yf_market_cap_rs": None,
            "iwf_from_yf_raw": None,
            "iwf_from_yf_clamped": None,
            "error": str(e),
        }


def fetch_all_shares() -> dict[str, Any]:
    master = json.loads((DATA_DIR / "nifty50_master.json").read_text(encoding="utf-8"))
    constituents = master["constituents"]
    print(f"Fetching shares/float for {len(constituents)} Nifty 50 stocks via yfinance...")
    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(fetch_one_stock, r) for r in constituents]
        for f in concurrent.futures.as_completed(futs):
            results.append(f.result())

    # Preserve rank order
    rank_map = {r["symbol"]: r["rank"] for r in constituents}
    results.sort(key=lambda x: rank_map[x["symbol"]])

    missing = [r["symbol"] for r in results if not r["shares_outstanding"]]
    missing_flt = [r["symbol"] for r in results if not r["float_shares"]]
    payload = {
        "fetched_at": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "source": "Yahoo Finance (yfinance) .NS tickers paired with NSE closing prices",
        "count": len(results),
        "missing_shares": missing,
        "missing_float": missing_flt,
        "stocks": results,
    }
    (DATA_DIR / "nifty50_shares_iwf.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"  -> Done: {len(results)} stocks, missing_shares={missing}, missing_float={missing_flt}")
    return payload


if __name__ == "__main__":
    fetch_market_snapshot()
    fetch_all_shares()
