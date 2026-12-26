"""Zero-Broker-API Free Live Real-Time Exchange Poller (Rate-Limited + Single-Writer Buffered).

Runs WITHOUT any paid broker API key or authentication bypass:
  - Routes EVERY outbound HTTP call through `rate_limiter.LIMITER` (<=70% caps, cache, 403/429 back-off)
  - Feeds real ticks into `tick_writer.WRITER` (single-writer bulk buffer -> raw_ticks, bars_1s, bars_1m)
  - Saves latest heartbeat snapshot -> `data/live_pulse.json`
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import time
from pathlib import Path
from typing import Any

import requests

import rate_limiter
import tick_writer

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PULSE_JSON = DATA_DIR / "live_pulse.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseindia.in/",
}

TOP10 = ["HDFCBANK", "ICICIBANK", "RELIANCE", "BHARTIARTL", "LT", "SBIN", "AXISBANK", "INFY", "KOTAKBANK", "M&M"]


def is_nse_market_hours(now: dt.datetime | None = None) -> bool:
    t = now or dt.datetime.now()
    if t.weekday() >= 5:
        return False
    hm = t.hour * 60 + t.minute
    return (9 * 60 + 15) <= hm <= (15 * 60 + 35)


def poll_once() -> dict[str, Any]:
    s = requests.Session()
    try:
        rate_limiter.LIMITER.get("nse", "https://www.nseindia.in/", session=s, headers=HEADERS, timeout=5, cache_ttl_sec=60)
    except Exception:
        pass

    pulse: dict[str, Any] = {
        "timestamp_ist": dt.datetime.now().strftime("%d-%b-%Y %H:%M:%S IST"),
        "market_hours": is_nse_market_hours(),
        "source_mode": "FREE_PUBLIC_EXCHANGE_FEEDS (Rate-Limited, Zero Broker API)",
        "indices": {},
        "gift_nifty": {},
        "top10_depth_obi": [],
        "errors": [],
    }

    # 1. NSE Official allIndices (Spot, Bank Nifty, Fin Nifty, India VIX)
    try:
        r = rate_limiter.LIMITER.get("nse", "https://www.nseindia.in/api/allIndices", session=s, headers=HEADERS, timeout=8)
        if r.status_code == 200:
            wanted = {"NIFTY 50", "NIFTY BANK", "NIFTY FINANCIAL SERVICES", "INDIA VIX", "NIFTY IT"}
            for row in r.json().get("data") or []:
                nm = row.get("index")
                if nm in wanted:
                    last = row.get("last")
                    pulse["indices"][nm] = {
                        "last": last,
                        "chg": row.get("variation"),
                        "pct": row.get("percentChange"),
                    }
                    if last:
                        tick_writer.WRITER.enqueue_tick(symbol=nm, ltp=float(last), source="nse_free_poll")
    except Exception as e:
        pulse["errors"].append(f"allIndices: {e}")

    # 2. NSEIX Official GIFT Nifty live quote (21h/day!)
    try:
        gr = rate_limiter.LIMITER.get(
            "nseix",
            "https://www.nseix.com/api/streamer-market-watch/",
            headers={"User-Agent": HEADERS["User-Agent"], "Referer": "https://www.nseix.com/"},
            timeout=8,
        )
        if gr.status_code == 200:
            data = gr.json()
            rows = data if isinstance(data, list) else (data.get("data") or data.get("NIFTY") or [])
            if isinstance(rows, dict):
                rows = list(rows.values())
            for x in rows:
                if isinstance(x, dict) and "NIFTY" in str(x.get("symbol") or x.get("instrument") or "NIFTY").upper():
                    ltp = x.get("lastPrice") or x.get("ltp") or x.get("lastTradedPrice")
                    pulse["gift_nifty"] = {
                        "symbol": x.get("symbol") or "GIFT NIFTY",
                        "ltp": ltp,
                        "chg": x.get("change") or x.get("netChange"),
                        "pct": x.get("pChange") or x.get("perChange"),
                    }
                    if ltp:
                        tick_writer.WRITER.enqueue_tick(symbol="GIFT_NIFTY", ltp=float(ltp), source="nseix_free_poll")
                    break
    except Exception as e:
        pulse["errors"].append(f"nseix: {e}")

    # 3. Top-10 Heavyweight 5-Depth OBI (real bids/asks)
    for sym in TOP10:
        try:
            url = (
                "https://www.nseindia.in/api/NextApi/apiClient/GetQuoteApi"
                f"?functionName=getSymbolData&marketType=N&series=EQ&symbol={requests.utils.quote(sym)}"
            )
            r = rate_limiter.LIMITER.get("nse", url, session=s, headers=HEADERS, timeout=6, endpoint_key="nse_getSymbolData")
            if r.status_code != 200:
                continue
            eqs = r.json().get("equityResponse") or []
            if not eqs:
                continue
            eq = eqs[0]
            ob = eq.get("orderBook") or {}
            ti = eq.get("tradeInfo") or {}
            md = eq.get("metaData") or {}
            bq = sum(float(ob.get(f"buyQuantity{i}") or 0) for i in range(1, 6))
            aq = sum(float(ob.get(f"sellQuantity{i}") or 0) for i in range(1, 6))
            obi = round((bq - aq) / (bq + aq), 3) if (bq + aq) > 0 else None
            ltp = ti.get("lastPrice") or md.get("closePrice")
            pulse["top10_depth_obi"].append({
                "symbol": sym,
                "ltp": ltp,
                "p_change": md.get("pChange"),
                "bid_l5": int(bq),
                "ask_l5": int(aq),
                "obi_l5": obi,
            })
            if ltp:
                tick_writer.WRITER.enqueue_tick(
                    symbol=sym,
                    ltp=float(ltp),
                    source="nse_free_poll",
                    bid_price=float(ob.get("buyPrice1") or 0) or None,
                    bid_qty=int(bq),
                    ask_price=float(ob.get("sellPrice1") or 0) or None,
                    ask_qty=int(aq),
                )
        except Exception:
            continue

    PULSE_JSON.write_text(json.dumps(pulse, indent=2), encoding="utf-8")
    return pulse


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=25)
    args = ap.parse_args()

    tick_writer.WRITER.start()
    try:
        if args.once:
            p = poll_once()
            tick_writer.WRITER.flush_once()
            print(f"PULSE OK @ {p['timestamp_ist']} | market_hours={p['market_hours']} | indices={len(p['indices'])} | top10={len(p['top10_depth_obi'])} | written={tick_writer.WRITER.total_ticks_written}")
            return

        print(f"Starting Kautilya Free Rate-Limited Poller (every {args.interval}s, Ctrl+C to stop)...")
        while True:
            try:
                p = poll_once()
                n50 = p["indices"].get("NIFTY 50", {})
                print(f"[{p['timestamp_ist']}] NIFTY={n50.get('last')} ({n50.get('pct')}%) | top10={len(p['top10_depth_obi'])} | errs={len(p['errors'])}")
            except Exception as e:
                print(f"Poller error: {e}")
            time.sleep(max(15, args.interval))
    finally:
        tick_writer.WRITER.stop()


if __name__ == "__main__":
    main()
