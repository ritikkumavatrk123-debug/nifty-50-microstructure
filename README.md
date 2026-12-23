# Nifty 50 Microstructure Research & Risk Platform

A **100% real-data** quantitative microstructure, institutional flow, options GEX, whale-order detection, and multi-agent decision platform for **India's Nifty 50 (NSE & NSE IX / GIFT Nifty)**.

> **Disclaimer:** Research, analytics, and paper-trading risk-sizing software only. Not SEBI-registered investment advice and does not execute live brokerage orders.

---

## Architecture Overview

| Layer | Script(s) | What It Does |
|---|---|---|
| **1. Index Mechanics & Weights** | `fetch_nifty_data.py`, `build_dataset.py`, `fetch_official_nse_50.py` | Official NSE `getSymbolData` FFMC, Total MCap, Issued Shares, exact `IWF`, exact **Index Divisor**, Impact Cost %, Delivery %, circuit bands, 9 sectoral heatmaps & monthly `ind_nifty50.pdf` SHA-256 diffing |
| **2. Order Book & Tape Math** | `orderbook_engine.py`, `run_orderbook_lab.py`, `live_depth_poller.py` | `SyntheticSpotOrderBook` + `TBTLimitOrderBook` (`N`/`M`/`X`/`T`, `OBI`, `VWMP`, Simple & Cont–Kukanov–Stoikov `OFI`, Market Impact sweep, Iceberg/Absorption detector). Live 5-depth GIFT Nifty & top-10 equity wall/pull poller |
| **3. Constituent Internals** | `microstructure_engine.py`, `run_microstructure.py` | Exact intraday point contribution (`I₀ × Wᵢ,₀ × ΔPᵢ/Pᵢ,₀`), weighted breadth, sector contribution velocity |
| **4. Futures Term Structure** | `fetch_microstructure.py`, `microstructure_engine.py` | Near/Next/Far fair value (linear & continuous), basis mispricing, annualized roll yield, 4-quadrant OI buildup |
| **5. Options Greeks & Dealer GEX** | `microstructure_engine.py`, `run_microstructure.py` | Dynamic expiry discovery, Put-Call Parity synthetic forward, Brent IV solver, analytical **Δ, Γ, ν, Θ, Vanna, Charm**, 25Δ Risk Reversal, **GEX**, **Gamma Flip**, Call/Put Walls, Max Pain, PCR |
| **6. Institutional Flows & Macro** | `fetch_flows_macro.py`, `build_master_store.py`, `fill_all_gaps.py` | NSE FII/DII provisional cash, NSDL FPI cash/derivatives & fortnightly sector rotation, 1Y NSE Clearing Participant OI backfill, global macro cues & 2027 catalyst calendar |
| **7. Live GIFT Nifty (NSE IX)** | `fetch_gift_nifty.py` | Live GIFT Nifty quotes, 5-depth order book, last 5 trades, intraday graph, `G_COMBINED_OI` & `G_T_DSP_INDEX` daily reports |
| **8. Whale & Block-Deal Detector** | `whale_detector.py` | Official NSE named Bulk Deals, Block Deals, Short Selling, SEBI SAST Reg 29, delivery absorption anomalies, option ΔOI traps |
| **9. 1998–2026 Event Study & News** | `build_event_study.py`, `build_news_and_excel.py`, `build_archive_1998_2026.py`, `event_radar.py` | 28-year market history (`7,143` days), 38 landmark crises, 10Y/28Y empirical event probabilities, multi-factor conditional rules & analog matcher, live news aggregator |
| **10. Failover & Multi-Agent AI** | `data_failover.py`, `ai_failover_router.py`, `deepseek_r1_arbiter.py` | Multi-source live data failover + local Ollama **DeepSeek-R1 (`deepseek-r1:1.5b`)** & **Qwen3 (`qwen3:1.7b`)** reasoning arbiters on CPU (`num_gpu=0`) with automatic failover & repetition guard |
| **11. ₹50,000 Option Risk Desk** | `risk_desk_50k.py` | 10-rule defined-risk option-buying & debit-spread screener, holiday theta checks, persistent paper-trade journal |
| **12. Visual Dashboards** | `build_command_center.py` | Generates self-contained animated `nifty_command_center.html`, `nifty50_heatmap.html`, `orderbook_lab.html`, and `microstructure_dashboard.html` |

---

## Quick Start

```powershell
# 1. Install dependencies
pip install requests pymupdf numpy pandas scipy sortedcontainers yfinance duckdb pyarrow openpyxl beautifulsoup4 pytest

# 2. Configure API keys (optional for news APIs — core NSE/NSEIX/RSS feeds require no key)
copy .env.example .env

# 3. Run unit tests (verifies order book math + BSM Greeks via finite differences)
python -m pytest -v test_orderbook_engine.py test_microstructure.py

# 4. Refresh live data & build the unified Command Center
python fetch_official_nse_50.py
python fetch_gift_nifty.py
python run_microstructure.py
python build_master_store.py
python whale_detector.py
python risk_desk_50k.py
python build_command_center.py
```

Open `nifty_command_center.html` in any browser.

## Optional Local AI Arbiters (Ollama)

```powershell
ollama pull deepseek-r1:1.5b
ollama pull qwen3:1.7b
python ai_failover_router.py
```

## Key Outputs
- `nifty_command_center.html` — unified animated 4-tab visual command center
- `DESK_DECISION_BRIEF.md` — synthesized 9-agent desk decision brief
- `DEEPSEEK_R1_VERDICT.md` & `QWEN3_STRATEGIST_VERDICT.md` — local AI arbiter verdicts
- `data/nifty_microstructure.duckdb` — unified DuckDB SQL database (`58` tables)
- `data/*.xlsx` — styled Excel master workbooks
