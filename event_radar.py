"""Self-learning Event Radar & Multi-Factor Historical Analog Matcher.

Usage:
  python event_radar.py --check-today
  python event_radar.py --headline "Brent crude surges 5% on Middle East escalation"
  python event_radar.py --append-today   (appends today's live FII/DII + Participant OI into history)
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

import fetch_flows_macro
from build_news_and_excel import classify_article

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PARQUET_DIR = DATA_DIR / "parquet"
DB_PATH = DATA_DIR / "nifty_microstructure.duckdb"


def append_today_snapshot() -> None:
    """Append today's live FII/DII cash & Participant OI into Parquet + DuckDB (deduplicated by date)."""
    flows = fetch_flows_macro.fetch_all_flows_and_macro()

    # 1. Append FII/DII Cash
    cash_p = PARQUET_DIR / "fii_dii_cash_history.parquet"
    hist_cash = pd.read_parquet(cash_p)
    fii = next((r for r in flows["nse_fii_dii_cash"] if "FII" in r["category"]), None)
    dii = next((r for r in flows["nse_fii_dii_cash"] if "DII" in r["category"]), None)
    if fii and dii:
        iso_dt = dt.datetime.strptime(fii["date"], "%d-%b-%Y").strftime("%Y-%m-%d")
        new_row = {
            "date": iso_dt,
            "fii_buy_cr": fii["buy_cr"],
            "fii_sell_cr": fii["sell_cr"],
            "fii_net_cr": fii["net_cr"],
            "dii_buy_cr": dii["buy_cr"],
            "dii_sell_cr": dii["sell_cr"],
            "dii_net_cr": dii["net_cr"],
            "combined_net_cr": round((fii["net_cr"] or 0) + (dii["net_cr"] or 0), 2),
        }
        hist_cash = hist_cash[hist_cash["date"] != iso_dt]
        hist_cash = pd.concat([hist_cash, pd.DataFrame([new_row])], ignore_index=True).sort_values("date").reset_index(drop=True)
        hist_cash["fii_net_5d_cr"] = hist_cash["fii_net_cr"].rolling(5).sum().round(2)
        hist_cash["fii_net_20d_cr"] = hist_cash["fii_net_cr"].rolling(20).sum().round(2)
        hist_cash["dii_net_5d_cr"] = hist_cash["dii_net_cr"].rolling(5).sum().round(2)
        hist_cash["dii_net_20d_cr"] = hist_cash["dii_net_cr"].rolling(20).sum().round(2)
        hist_cash.to_parquet(cash_p, index=False)

    # 2. Append Participant OI
    oi_p = PARQUET_DIR / "participant_oi_history_1y.parquet"
    hist_oi = pd.read_parquet(oi_p)
    oi_dt = flows["participant_oi_date"]
    if oi_dt and flows["participant_oi"]:
        new_oi = [
            {
                "date": oi_dt,
                "client_type": r["client_type"],
                "fut_idx_long": r["fut_idx_long"],
                "fut_idx_short": r["fut_idx_short"],
                "fut_idx_net": r["fut_idx_net"],
                "fut_idx_long_pct": r["fut_idx_long_pct"],
                "fut_stk_net": r["fut_stk_net"],
                "opt_idx_call_net": r["opt_idx_call_net"],
                "opt_idx_put_net": r["opt_idx_put_net"],
            }
            for r in flows["participant_oi"]
            if r["client_type"] in {"FII", "DII", "Pro", "Client"}
        ]
        hist_oi = hist_oi[hist_oi["date"] != oi_dt]
        hist_oi = pd.concat([hist_oi, pd.DataFrame(new_oi)], ignore_index=True).sort_values(["date", "client_type"]).reset_index(drop=True)
        hist_oi.to_parquet(oi_p, index=False)

    con = duckdb.connect(str(DB_PATH))
    con.register("_c", hist_cash)
    con.execute("CREATE OR REPLACE TABLE fii_dii_cash_history AS SELECT * FROM _c")
    con.register("_o", hist_oi)
    con.execute("CREATE OR REPLACE TABLE participant_oi_history_1y AS SELECT * FROM _o")
    con.close()
    print(f"Appended & deduplicated! Cash history: {len(hist_cash)} days | OI history: {hist_oi['date'].nunique()} days")


def check_today_state() -> None:
    con = duckdb.connect(str(DB_PATH), read_only=True)
    panel = con.execute("SELECT * FROM state_panel_1y ORDER BY date DESC").df()
    cond = con.execute("SELECT * FROM conditional_probs_fii").df()
    cal = con.execute("SELECT * FROM event_calendar_2027 WHERE date >= '2026-12-23' ORDER BY date LIMIT 5").df()
    con.close()

    cur = panel.iloc[0]
    print(f"=== EVENT RADAR STATE ({cur['date']}) ===")
    print(
        f"Nifty: {cur['NIFTY50']:.2f} ({cur['INDIA_RET']:+.2f}%) | "
        f"FII Fut Net: {int(cur['fut_idx_net']):+,d} ({cur['fut_idx_long_pct']:.2f}% Long) | "
        f"FII Cash: Rs {cur['fii_net_cr']:+,.2f} Cr | DII Cash: Rs {cur['dii_net_cr']:+,.2f} Cr | "
        f"S&P: {cur['SP500_RET']:+.2f}% | Brent: {cur['BRENT_RET']:+.2f}%"
    )

    # Nearest historical analog days (Euclidean distance on standardized features)
    feat_cols = ["INDIA_RET", "SP500_RET", "BRENT_RET", "USDINR_RET", "fut_idx_long_pct"]
    for col in feat_cols + ["fwd_T1", "fwd_T5"]:
        panel[col] = pd.to_numeric(panel[col], errors="coerce")
    cur = panel.iloc[0]
    hist = panel.iloc[5:].dropna(subset=feat_cols + ["fwd_T5"]).copy()
    if not hist.empty:
        mu = hist[feat_cols].mean().astype(float)
        sd = hist[feat_cols].std().astype(float).replace(0, 1.0)
        z_cur = ((cur[feat_cols].astype(float) - mu) / sd).to_numpy(dtype=float)
        z_hist = ((hist[feat_cols].astype(float) - mu) / sd).to_numpy(dtype=float)
        hist["dist"] = np.sqrt(((z_hist - z_cur) ** 2).sum(axis=1))
        nn = hist.sort_values("dist").head(7)
        print("\n=== TOP 7 MOST SIMILAR HISTORICAL DAYS (MULTI-FACTOR ANALOGS) ===")
        print(nn[["date", "dist", "INDIA_RET", "fut_idx_long_pct", "SP500_RET", "BRENT_RET", "fwd_T1", "fwd_T5"]].round(2).to_string(index=False))
        print(
            f"\nAnalog Consensus -> Prob Up T+1: {(nn['fwd_T1'] > 0).mean() * 100:.1f}% "
            f"(avg {nn['fwd_T1'].mean():+.2f}%) | Prob Up T+5: {(nn['fwd_T5'] > 0).mean() * 100:.1f}% "
            f"(avg {nn['fwd_T5'].mean():+.2f}%)"
        )

    print("\n=== ACTIVE CONDITIONAL RULES REFERENCE ===")
    print(cond.head(6).to_string(index=False))

    print("\n=== NEXT 5 UPCOMING MACRO / EXPIRY EVENTS ===")
    print(cal[["date", "category", "event", "impact"]].to_string(index=False))


def score_headline(headline: str) -> None:
    cat, analog, sent, score, linked = classify_article(headline, "")
    con = duckdb.connect(str(DB_PATH), read_only=True)
    probs10 = con.execute("SELECT * FROM event_probabilities_10y").df()
    con.close()
    print(f"Headline: {headline}")
    print(f"  Category: {cat} | Sentiment: {sent} ({score:+d}) | Linked Stocks: {linked}")
    if analog:
        match = probs10[probs10["category"] == analog]
        if not match.empty:
            print("\nMatched 10Y Historical Analog Probabilities:")
            print(match[["event_trigger", "occurrences_10y", "prob_up_T1_pct", "avg_T1_pct", "prob_up_T5_pct", "avg_T5_pct"]].to_string(index=False))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check-today", action="store_true")
    p.add_argument("--append-today", action="store_true")
    p.add_argument("--headline", type=str, default=None)
    args = p.parse_args()
    if args.append_today:
        append_today_snapshot()
    if args.headline:
        score_headline(args.headline)
    if args.check_today or (not args.append_today and not args.headline):
        check_today_state()
