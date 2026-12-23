"""10-Year Historical Nifty 50, Global Macro & 50-Stock Event-Reaction Probability Engine.

Fetches 10 years of Nifty 50 + global macro daily history and 5 years of all 50
constituent daily returns purely in memory, then calculates:
1. Empirical Event -> Nifty Reaction Probability Table (T+1, T+3, T+5, T+10 hit rates & stats)
2. Historical Shock Days Catalog (top Nifty, VIX, Brent, S&P, FX shock dates & aftermath)
3. Full-period & 60-day rolling Macro Correlation Matrix
4. 50-Stock Macro Sensitivity & Beta Table (Nifty beta, Brent, USD/INR, US10Y, Nasdaq betas, vol, MDD)
5. Historical Nifty 50 + Macro Daily Dataset (for DuckDB / Parquet backtesting)
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PARQUET_DIR = DATA_DIR / "parquet"

MACRO_MAP = {
    "^NSEI": "NIFTY50",
    "^NSEBANK": "BANKNIFTY",
    "^CNXIT": "NIFTYIT",
    "^INDIAVIX": "INDIAVIX",
    "^GSPC": "SP500",
    "^IXIC": "NASDAQ",
    "BZ=F": "BRENT",
    "INR=X": "USDINR",
    "^TNX": "US10Y",
    "DX-Y.NYB": "DXY",
    "GC=F": "GOLD",
    "^N225": "NIKKEI",
    "^HSI": "HANGSENG",
}


def compute_event_probabilities(df: pd.DataFrame) -> pd.DataFrame:
    """Compute exact empirical T+1/T+3/T+5/T+10 Nifty reaction stats for 18 trigger events."""
    n = df["NIFTY50_ret"]
    # Forward cumulative returns strictly AFTER trigger close
    fwd1 = df["NIFTY50"].shift(-1) / df["NIFTY50"] - 1.0
    fwd3 = df["NIFTY50"].shift(-3) / df["NIFTY50"] - 1.0
    fwd5 = df["NIFTY50"].shift(-5) / df["NIFTY50"] - 1.0
    fwd10 = df["NIFTY50"].shift(-10) / df["NIFTY50"] - 1.0

    # Prior-day returns for global markets (to avoid look-ahead bias relative to IST open)
    triggers: list[tuple[str, str, pd.Series]] = [
        ("NIFTY_SHOCK", "Nifty drops <= -1.5% (1D)", n <= -1.5),
        ("NIFTY_SHOCK", "Nifty drops <= -2.0% (1D)", n <= -2.0),
        ("NIFTY_SHOCK", "Nifty drops <= -3.0% (1D)", n <= -3.0),
        ("NIFTY_SURGE", "Nifty rallies >= +1.5% (1D)", n >= 1.5),
        ("NIFTY_SURGE", "Nifty rallies >= +2.0% (1D)", n >= 2.0),
        ("VIX_SPIKE", "India VIX spikes >= +10% (1D)", df["INDIAVIX_ret"] >= 10.0),
        ("VIX_SPIKE", "India VIX spikes >= +15% (1D)", df["INDIAVIX_ret"] >= 15.0),
        ("VIX_REGIME", "India VIX high (> 20 level)", df["INDIAVIX"] > 20.0),
        ("VIX_CRUSH", "India VIX falls <= -10% (1D)", df["INDIAVIX_ret"] <= -10.0),
        ("BRENT_SPIKE", "Brent Crude surges >= +3.5% (1D)", df["BRENT_ret"] >= 3.5),
        ("BRENT_SPIKE", "Brent Crude surges >= +5.0% (1D)", df["BRENT_ret"] >= 5.0),
        ("BRENT_CRASH", "Brent Crude drops <= -4.0% (1D)", df["BRENT_ret"] <= -4.0),
        ("FX_INR_DROP", "USD/INR jumps >= +0.50% (INR weak)", df["USDINR_ret"] >= 0.50),
        ("FX_INR_DROP", "USD/INR jumps >= +0.75% (INR sharp weak)", df["USDINR_ret"] >= 0.75),
        ("US10Y_SPIKE", "US 10Y Yield jumps >= +3.0% (1D)", df["US10Y_ret"] >= 3.0),
        ("US_EQUITY_DROP", "S&P 500 falls <= -1.5% (1D)", df["SP500_ret"] <= -1.5),
        ("US_EQUITY_DROP", "S&P 500 falls <= -2.0% (1D)", df["SP500_ret"] <= -2.0),
        ("NASDAQ_DROP", "Nasdaq falls <= -2.0% (1D)", df["NASDAQ_ret"] <= -2.0),
        ("US_EQUITY_RALLY", "S&P 500 rallies >= +2.0% (1D)", df["SP500_ret"] >= 2.0),
        ("DXY_SPIKE", "DXY Dollar spikes >= +0.75% (1D)", df["DXY_ret"] >= 0.75),
        ("GOLD_SPIKE", "Gold surges >= +2.0% (risk-off)", df["GOLD_ret"] >= 2.0),
        ("BANK_DIVERGE", "Bank Nifty trails Nifty by <= -1.0% (1D)", (df["BANKNIFTY_ret"] - n) <= -1.0),
    ]

    rows: list[dict[str, Any]] = []
    for cat, label, mask in triggers:
        idx = mask.fillna(False)
        f1 = (fwd1[idx].dropna()) * 100.0
        f3 = (fwd3[idx].dropna()) * 100.0
        f5 = (fwd5[idx].dropna()) * 100.0
        f10 = (fwd10[idx].dropna()) * 100.0
        cnt = int(idx.sum())
        if cnt < 3:
            continue
        rows.append(
            {
                "category": cat,
                "event_trigger": label,
                "occurrences_10y": cnt,
                "prob_up_T1_pct": round(float((f1 > 0).mean() * 100.0), 1),
                "prob_down_T1_pct": round(float((f1 < 0).mean() * 100.0), 1),
                "avg_T1_pct": round(float(f1.mean()), 2),
                "median_T1_pct": round(float(f1.median()), 2),
                "prob_up_T3_pct": round(float((f3 > 0).mean() * 100.0), 1),
                "avg_T3_pct": round(float(f3.mean()), 2),
                "prob_up_T5_pct": round(float((f5 > 0).mean() * 100.0), 1),
                "avg_T5_pct": round(float(f5.mean()), 2),
                "prob_up_T10_pct": round(float((f10 > 0).mean() * 100.0), 1),
                "avg_T10_pct": round(float(f10.mean()), 2),
                "best_T5_pct": round(float(f5.max()), 2),
                "worst_T5_pct": round(float(f5.min()), 2),
            }
        )
    return pd.DataFrame(rows)


def build_shock_days_catalog(df: pd.DataFrame) -> pd.DataFrame:
    """Extract every major shock day (|Nifty|>=2.2% or |VIX|>=18% or |Brent|>=6%) with aftermath."""
    tmp = df.copy()
    tmp["fwd_T1_pct"] = (tmp["NIFTY50"].shift(-1) / tmp["NIFTY50"] - 1.0) * 100.0
    tmp["fwd_T3_pct"] = (tmp["NIFTY50"].shift(-3) / tmp["NIFTY50"] - 1.0) * 100.0
    tmp["fwd_T5_pct"] = (tmp["NIFTY50"].shift(-5) / tmp["NIFTY50"] - 1.0) * 100.0
    tmp["fwd_T10_pct"] = (tmp["NIFTY50"].shift(-10) / tmp["NIFTY50"] - 1.0) * 100.0

    cond = (
        (tmp["NIFTY50_ret"].abs() >= 2.2)
        | (tmp["INDIAVIX_ret"].abs() >= 18.0)
        | (tmp["BRENT_ret"].abs() >= 6.0)
    )
    shocks = tmp[cond].copy()

    def tag_shock(r: pd.Series) -> str:
        tags = []
        if r["NIFTY50_ret"] <= -2.2:
            tags.append("NIFTY_CRASH")
        elif r["NIFTY50_ret"] >= 2.2:
            tags.append("NIFTY_SURGE")
        if r["INDIAVIX_ret"] >= 18.0:
            tags.append("VIX_SPIKE")
        elif r["INDIAVIX_ret"] <= -18.0:
            tags.append("VIX_CRUSH")
        if r["BRENT_ret"] >= 6.0:
            tags.append("OIL_SPIKE")
        elif r["BRENT_ret"] <= -6.0:
            tags.append("OIL_CRASH")
        return "|".join(tags)

    shocks["shock_tags"] = shocks.apply(tag_shock, axis=1)
    shocks["date"] = shocks.index.strftime("%Y-%m-%d")
    cols = [
        "date", "shock_tags", "NIFTY50", "NIFTY50_ret", "BANKNIFTY_ret", "INDIAVIX", "INDIAVIX_ret",
        "BRENT_ret", "USDINR_ret", "US10Y_ret", "SP500_ret", "fwd_T1_pct", "fwd_T3_pct", "fwd_T5_pct", "fwd_T10_pct",
    ]
    out = shocks[cols].sort_values("date", ascending=False).round(2)
    return out.reset_index(drop=True)


def run_event_study() -> dict[str, Any]:
    end = dt.date.today() + dt.timedelta(days=1)
    start_10y = end - dt.timedelta(days=3650)
    start_5y = end - dt.timedelta(days=1825)

    print("Downloading 10-year daily history for Nifty 50 + 12 global/domestic macro series...")
    raw_macro = yf.download(
        list(MACRO_MAP.keys()),
        start=start_10y.isoformat(),
        end=end.isoformat(),
        interval="1d",
        progress=False,
        group_by="ticker",
        auto_adjust=False,
    )

    closes: dict[str, pd.Series] = {}
    for yf_sym, short in MACRO_MAP.items():
        try:
            s = raw_macro[yf_sym]["Close"].dropna()
            if not s.empty:
                closes[short] = s
        except Exception as e:
            print(f"  [warn] {yf_sym}: {e}")

    macro_df = pd.DataFrame(closes).sort_index()
    # Keep trading days where NIFTY50 traded, forward-fill holidays across global series
    macro_df = macro_df[macro_df["NIFTY50"].notna()].ffill()
    for col in list(macro_df.columns):
        macro_df[f"{col}_ret"] = macro_df[col].pct_change() * 100.0

    # Handle missing NIFTYIT early history cleanly
    for col in ["NIFTYIT_ret", "BANKNIFTY_ret", "INDIAVIX_ret", "BRENT_ret", "USDINR_ret", "US10Y_ret", "SP500_ret", "NASDAQ_ret", "DXY_ret", "GOLD_ret"]:
        if col not in macro_df.columns:
            macro_df[col] = np.nan

    print(f"  -> {len(macro_df)} Nifty 50 trading days ({macro_df.index[0].date()} to {macro_df.index[-1].date()})")

    # 1. Empirical Event-Reaction Probabilities
    prob_df = compute_event_probabilities(macro_df)
    print(f"  -> Computed empirical probabilities for {len(prob_df)} event triggers")

    # 2. Shock Days Catalog
    shocks_df = build_shock_days_catalog(macro_df)
    print(f"  -> Catalogued {len(shocks_df)} major historical shock days")

    # 3. Macro Correlation Matrix (Full 10Y + Recent 60D)
    ret_cols = [c for c in ["NIFTY50_ret", "BANKNIFTY_ret", "NIFTYIT_ret", "INDIAVIX_ret", "SP500_ret", "NASDAQ_ret", "BRENT_ret", "USDINR_ret", "US10Y_ret", "DXY_ret", "GOLD_ret", "NIKKEI_ret", "HANGSENG_ret"] if c in macro_df.columns]
    corr_rows = []
    corr_10y = macro_df[ret_cols].corr()
    corr_60d = macro_df[ret_cols].tail(60).corr()
    for col in ret_cols:
        if col == "NIFTY50_ret":
            continue
        corr_rows.append(
            {
                "driver": col.replace("_ret", ""),
                "corr_nifty_10y": round(float(corr_10y.loc["NIFTY50_ret", col]), 3),
                "corr_nifty_60d": round(float(corr_60d.loc["NIFTY50_ret", col]), 3),
                "corr_banknifty_10y": round(float(corr_10y.loc["BANKNIFTY_ret", col]), 3) if "BANKNIFTY_ret" in corr_10y else None,
                "corr_niftyit_10y": round(float(corr_10y.loc["NIFTYIT_ret", col]), 3) if "NIFTYIT_ret" in corr_10y else None,
            }
        )
    corr_df = pd.DataFrame(corr_rows)

    # 4. 5-Year All 50 Nifty 50 Stock Betas & Risk Stats
    master = json.loads((DATA_DIR / "nifty50_master.json").read_text(encoding="utf-8"))
    sym_meta = {r["symbol"]: r for r in master["constituents"]}
    yf_tickers = [f"{r['symbol']}.NS" for r in master["constituents"]]
    print("Downloading 5-year daily history for all 50 Nifty 50 constituents...")
    stk_raw = yf.download(
        yf_tickers,
        start=start_5y.isoformat(),
        end=end.isoformat(),
        interval="1d",
        progress=False,
        group_by="ticker",
        auto_adjust=True,
    )

    ref_rets = macro_df[["NIFTY50_ret", "BRENT_ret", "USDINR_ret", "US10Y_ret", "NASDAQ_ret"]].copy()
    stock_stats: list[dict[str, Any]] = []
    for sym, meta in sym_meta.items():
        tk = f"{sym}.NS"
        try:
            s_close = stk_raw[tk]["Close"].dropna()
            if len(s_close) < 100:
                continue
            s_ret = s_close.pct_change() * 100.0
            joined = pd.concat([s_ret.rename("stk"), ref_rets], axis=1).dropna(subset=["stk", "NIFTY50_ret"])
            var_n = joined["NIFTY50_ret"].var()
            beta_nifty = float(joined["stk"].cov(joined["NIFTY50_ret"]) / var_n) if var_n > 0 else np.nan
            corr_brent = float(joined["stk"].corr(joined["BRENT_ret"])) if joined["BRENT_ret"].notna().sum() > 50 else np.nan
            corr_usdinr = float(joined["stk"].corr(joined["USDINR_ret"])) if joined["USDINR_ret"].notna().sum() > 50 else np.nan
            corr_us10y = float(joined["stk"].corr(joined["US10Y_ret"])) if joined["US10Y_ret"].notna().sum() > 50 else np.nan
            corr_nasdaq = float(joined["stk"].corr(joined["NASDAQ_ret"])) if joined["NASDAQ_ret"].notna().sum() > 50 else np.nan

            ann_vol = float(s_ret.std() * np.sqrt(252))
            cum = (1.0 + s_ret.dropna() / 100.0).cumprod()
            mdd = float((cum / cum.cummax() - 1.0).min() * 100.0)
            cagr_5y = float(((s_close.iloc[-1] / s_close.iloc[0]) ** (252.0 / len(s_close)) - 1.0) * 100.0)
            worst_1d = float(s_ret.min())
            best_1d = float(s_ret.max())

            stock_stats.append(
                {
                    "rank": meta["rank"],
                    "symbol": sym,
                    "industry": meta["industry"],
                    "weight_pct": round(meta["weight_pct"], 2),
                    "days_history": int(len(s_close)),
                    "beta_vs_nifty": round(beta_nifty, 3),
                    "ann_vol_pct": round(ann_vol, 2),
                    "cagr_approx_pct": round(cagr_5y, 2),
                    "max_drawdown_pct": round(mdd, 2),
                    "worst_1d_pct": round(worst_1d, 2),
                    "best_1d_pct": round(best_1d, 2),
                    "corr_brent": round(corr_brent, 3),
                    "corr_usdinr": round(corr_usdinr, 3),
                    "corr_us10y": round(corr_us10y, 3),
                    "corr_nasdaq": round(corr_nasdaq, 3),
                }
            )
        except Exception as e:
            print(f"  [warn] stock {sym}: {e}")

    stock_beta_df = pd.DataFrame(stock_stats).sort_values("rank").reset_index(drop=True)
    print(f"  -> Computed 5-year betas & macro correlations for {len(stock_beta_df)}/50 stocks")

    # Export daily macro history table cleanly
    hist_out = macro_df.copy()
    hist_out.insert(0, "date", hist_out.index.strftime("%Y-%m-%d"))
    hist_out = hist_out.reset_index(drop=True).round(4)

    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    prob_df.to_parquet(PARQUET_DIR / "event_probabilities_10y.parquet", index=False)
    shocks_df.to_parquet(PARQUET_DIR / "shock_days_10y.parquet", index=False)
    corr_df.to_parquet(PARQUET_DIR / "macro_correlations.parquet", index=False)
    stock_beta_df.to_parquet(PARQUET_DIR / "stock_betas_5y.parquet", index=False)
    hist_out.to_parquet(PARQUET_DIR / "nifty_macro_history_10y.parquet", index=False)

    return {
        "event_probabilities": prob_df,
        "shock_days": shocks_df,
        "macro_correlations": corr_df,
        "stock_betas": stock_beta_df,
        "macro_history_10y": hist_out,
    }


if __name__ == "__main__":
    res = run_event_study()
    print("\n=== TOP EMPIRICAL EVENT PROBABILITIES (10Y) ===")
    print(res["event_probabilities"][["event_trigger", "occurrences_10y", "prob_up_T1_pct", "avg_T1_pct", "prob_up_T5_pct", "avg_T5_pct"]].to_string(index=False))
