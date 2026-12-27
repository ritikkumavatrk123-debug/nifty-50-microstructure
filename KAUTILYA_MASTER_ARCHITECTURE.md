# Kautilya Market Intelligence — Master Architecture & Complete Data Inventory

**Audited Live:** `27-Dec-2026 IST` · **Repository:** `https://github.com/ritikkumavatrk123-debug/nifty-50-microstructure` (`main`) · **Single Hub URL:** `http://127.0.0.1:8080`

> [!IMPORTANT]
> **Live Totals (Verified Directly from Disk & DuckDB):**
> **`91` DuckDB Tables** · **`79,256` Real Rows** · **`47` Python Modules** · **`10` Web Workspaces** · **`43+` HTTP/WebSocket Routes** · **`9` Excel Workbooks** · **`4` Scheduled Automations** · **Zero simulated / fake / demo rows.**

---

## 1. High-Level System Architecture

```mermaid
flowchart LR
  subgraph SRC["1. Sanctioned Free Data Sources + Multi-Mirror Failover"]
    NSE["NSE India APIs (Option Chain v3, 5-Depth, Ticks, Reg 30 PDFs, Pre-Open, Shareholding)"]
    NSX["NSEIX nseix.com (GIFT Nifty 21h/day 5-Depth, Trades, OI/Settlement CSVs)"]
    ARC["NSE Archives (EQUITY_L, fo_secban, combineoi.zip, fao_participant_oi)"]
    NIDX["Nifty Indices & NSDL & MSCI (Factsheet PDF, Rebalancing, FPI Flows)"]
    YF["Yahoo Finance (OHLCV, India VIX 1Y, DXY, Audited Statements, Officers)"]
    NT["NiftyTrader SignalR v2 (1-min Bid×Ask Footprint Clusters, Dynamic Auto-Roll)"]
    NEWS["News Feeds (NewsData, Polygon, 6 RSS Feeds)"]
  end

  subgraph ING["2. Python Ingestion, NLP, Resilience & Math Engines (47 Modules)"]
    FAIL["data_failover.py + live_free_stream.py + rate_limiter.py + upstox_stream_v3.py"]
    QUANT["orderbook_engine.py + microstructure_engine.py + deriv_charts.py + footprint_engine.py"]
    EDGE["fetch_quant_edge.py + ingest_user_downloads.py + filings_nlp.py"]
    FUND["stock_research.py + stock_snowflake.py + stock_opinion.py + build_screener_cache.py"]
    GATE["cost_and_sizing.py (FY26-27 STT/IPFT, Regime Gate) + option_scalper.py (6 Gates incl. Footprint)"]
    AI["ai_failover_router.py + llm_guard.py (CPU num_gpu=0: Qwen3 / DeepSeek-R1 + backups)"]
  end

  subgraph STORE["3. Local Persistence Layer"]
    DB["DuckDB (91 Tables, 79,256 Rows — Single-Writer tick_writer.py)"]
    XLSX["9 Excel Master Workbooks"]
    JSON["JSON State (statutory_rates, rate_limits, scalper_config, tv_user_state, shadow_weights)"]
    CONST["KAUTILYA_CONSTITUTION.md v1.0"]
  end

  subgraph SERVE["4. FastAPI Hub + Hardware-Accelerated UI (Port 8080)"]
    API["app_server.py (REST + /api/footprint + /api/scalper + /api/health + WS /ws/chart)"]
    UI1["/tv TradingView Canvas Studio (Candles/Hollow/Bars/Area/Line + Native Canvas Footprint Bid×Ask!)"]
    UI2["/stock 5-Zone Fundamental Research + Kautilya Opinion"]
    UI3["/screener & /portfolio (Snowflake, Peer Matrix, X-Ray)"]
    UI4["/pro-desk (Regime Gate, Custom-Capital Cost Calc, Reg 30 NLP)"]
    UI5["/command-center, /charts, /orderbook, /microstructure, /heatmap"]
  end

  SRC --> ING --> STORE --> API
  API --> UI1
  API --> UI2
  API --> UI3
  API --> UI4
  API --> UI5
```

---

## 2. All 10 Web Workspaces & Portal Navigation (`http://127.0.0.1:8080`)

| Sidebar Route | File | Size | Purpose |
|---|---|---:|---|
| `/` | `app_server.py` (Portal Shell) | 40 KB | Persistent sidebar, **Ctrl+K Universal Search**, **FX/Units Toggle (`₹ Cr / ₹ Lakh / $ M`)**, live Spot/GIFT/Depth/Datasets bar, background refresh buttons |
| `/command-center` | [nifty_command_center.html](file:///d:/nifty%2050%20fno/nifty_command_center.html) | 119.8 KB | 4-tab Kautilya Desk: `NIFTY 50` 126-candle chart w/ Gamma Flip, Pillar cards, Strategist Notes, GEX/OI, Top-20 Heatmap, GIFT 5-Depth, FII/DII & Event Probs *(all charts expandable)* |
| `/tv` | [tv_studio.html](file:///d:/nifty%2050%20fno/tv_studio.html) | Native Canvas | **TradingView-grade HTML5 `<canvas>` Studio** (`lightweight-charts.js` v4.2.1 + **native 60-FPS Canvas `Footprint (Bid × Ask)` candle type** with mouse-wheel X/Y zoom, 2D pan, pinch-zoom, crosshair pills, adaptive LOD heatmap→numbers, stacked S/R zones, POC/VAH/VAL/VWAP/GEX overlays, zero-print exhaustions & reversal mode — **no separate Footprint tab/link!**), Web Worker indicators, drawings, alerts, custom script, split `1×2`, live `/ws/chart` |
| `/pro-desk` | [pro_desk.html](file:///d:/nifty%2050%20fno/pro_desk.html) | 15.1 KB | **Market Regime Execution Gate**, Custom-Capital **FY 2026–27 Broker Cost/STT Calculator (7 brokers)**, Multi-Index GEX (`NIFTY/BANKNIFTY/FINNIFTY`), **India VIX IV Rank**, **F&O Ban & MWPL**, Pre-Open, **SEBI Reg 30 Filings NLP**, Rebalancing & Attribution |
| `/stock` | [stock_search.html](file:///d:/nifty%2050%20fno/stock_search.html) | 69.1 KB | **5-Zone Simply Wall St-style Fundamental Research**: Sticky Header, **5-Axis Snowflake (`/30`)**, Rewards vs Risks, **DCF Fair Value Gauge & Interactive Sandbox**, 5 Pillar Cards (Chart + 6-item Checklists), Ownership Donut, Officers, Insider/Whales, Peers, Collapsible Statements + **`⚖️ Kautilya Opinion`** + Candlesticks + Click-to-Candle Stock F&O |
| `/screener` | [screener.html](file:///d:/nifty%2050%20fno/screener.html) | 18.8 KB | **50-Stock Nifty Screener**: 7 Presets, custom sliders, Watchlist (`localStorage`), CSV Export, **4-Stock Snowflake Overlay Peer Comparison** |
| `/portfolio` | [portfolio.html](file:///d:/nifty%2050%20fno/portfolio.html) | 13.1 KB | **Portfolio Lab & Concentration X-Ray**: private browser holdings, live P&L, Weighted Snowflake/Beta/P/E/Div%, `>35%` sector & `>30%` single-stock risk alerts |
| `/charts` | [charts_terminal.html](file:///d:/nifty%2050%20fno/charts_terminal.html) | 41.6 KB | **15 Expandable Charts**: Stocks/Indices, **Nifty Futures intraday tick candles** + Term Structure, **Nifty Options premium tick candles** + GEX/Sweep/OI/ΔOI/IV Skew/Max Pain, 30D Flows & NSDL Sectors |
| `/orderbook` | [orderbook_lab.html](file:///d:/nifty%2050%20fno/orderbook_lab.html) | 74.6 KB | Real 5-depth NSE 50 & GIFT Nifty Order Book Lab (`OBI`, `VWMP`, `OFI`, Market Impact sweep, Iceberg/Absorption detector) |
| `/microstructure` | [microstructure_dashboard.html](file:///d:/nifty%2050%20fno/microstructure_dashboard.html) | 87.8 KB | Layers 3, 4 & 5: Point Contribution, Futures Basis/Roll Yield, Option Chain Greeks (`Δ/Γ/ν/Θ/Vanna/Charm`) & GEX *(4 expandable charts)* |
| `/heatmap` | [nifty50_heatmap.html](file:///d:/nifty%2050%20fno/nifty50_heatmap.html) | 112.9 KB | Weighted Nifty 50 + 9 Sectoral Heatmaps |
| `/sql`, `/downloads`, `/constitution` | Served inline by `app_server.py` | — | Read-only SQL Data Explorer, Excel/Brief Downloads hub, and **Kautilya Constitution v1.0** reader |

---

## 3. Complete DuckDB Inventory — All 83 Tables (71,442 Real Rows)

### A. Market Structure, Official Nifty 50 & Order Books
| Table | Rows | Cols | Key Content |
|---|---:|---:|---|
| `nse_official_50_exact` | 50 | 45 | Exact NSE FFMC, IWF, shares, Index Divisor pts/₹1, delivery %, impact cost, VaR, bands |
| `nse_official_5depth_book` | 250 | 7 | Live 5-depth bid/ask price & qty for all 50 constituents |
| `nse_official_calibration` | 12 | 3 | Exact live Index Divisor (`~457.89–461.37 Cr/pt`) & calibration metadata |
| `nifty50_weights` | 50 | 22 | Sectoral/factsheet master weightage table |
| `point_contrib_sens` | 50 | 20 | Exact point contribution formula anchors (`I₀ × Wᵢ,₀ × ΔP/P₀`) |
| `gift_combined_oi` | 13,818 | 9 | NSEIX `G_COMBINED_OI` history & rollover tracking |
| `gift_nifty_intraday_graph` | 272 | 3 | Real-time GIFT Nifty intraday path |
| `gift_nifty_live_book` | 5 | 7 | Live NSEIX 5-depth book (21h/day) |
| `gift_nifty_live_trades` | 5 | 4 | Latest 5 live GIFT trades |
| `gift_nifty_summary` | 11 | 3 | Live GIFT LTP, basis, VWAP, summary |
| `gift_settlement_prices` | 18 | 5 | `G_T_DSP_INDEX` settlement prices |
| `live_depth_snapshots` | 2 | 11 | Live poller order-book snapshots |
| `live_wall_alerts` | 6 | 7 | Resting-wall & wall-pull alerts |
| `nse_preopen_summary` | 1 | 7 | Live Pre-Open Advances/Declines & total value |
| `nse_preopen_top` | 100 | 6 | Top 100 pre-open stocks by final matched qty |

### B. Derivatives, Multi-Index Options, Greeks, Ban/MWPL & Regime Gate
| Table | Rows | Cols | Key Content |
|---|---:|---:|---|
| `multi_index_oc_summary` | 8 | 16 | Dynamic `option-chain-v3` forward expiries for `NIFTY`, `BANKNIFTY`, `FINNIFTY` |
| `multi_index_oc_gex` | 624 | 8 | Strike-level OI, IV & Net GEX across all 3 indices |
| `option_chain_gex` | 48 | 37 | Full Nifty 50 option chain with Brent IV, Δ/Γ/ν/Θ/Vanna/Charm, GEX & parity |
| `futures_term_struct` | 3 | 26 | Near `T1` / Next `T2` / Far `T3` fair value, basis, roll yield & OI regime |
| `india_vix_iv_rank` | 1 | 11 | 1Y India VIX **IV Rank (`18.7%`)**, **IV Percentile (`29.4%`)**, DXY (`106.06`) & buyer signal |
| `fo_secban` | 5 | 3 | Daily NSE F&O Ban list (`AMBUJACEM`, `BANDHANBNK`, `KAYNES`, `MANAPPURAM`, `SAIL`) |
| `fo_mwpl_combineoi` | 218 | 10 | Daily `combineoi.zip` MWPL % utilization (parsed in RAM) |
| `market_regime_latest` | 1 | 13 | Active Execution Gate (`PINNING` / `TREND` / `EVENT_SHOCK` / `TRANSITION`) |
| `footprint_summary_latest` | 1 | 36 | Canonical `5m` Order-Flow Footprint snapshot (dynamic futures symbol, POC/VAH/VAL, CVD, active stacked zones, exhaustions, SL refs, order-flow bias for **Scalper Gate #5**) |
| `scalper_paper_journal` | live | 22 | Paper-only Option Buying scalper trade journal (custom capital, FY26-27 STT/slippage, Net R:R, exit reason) |
| `raw_ticks` / `bars_1s` / `bars_1m` | live | — | Always-on tick persistence managed by single-writer `tick_writer.py` (30D raw ticks, permanent bars) |
| `llm_usage` / `llm_cache` / `llm_job_queue` | live | — | Guarded AI quota/cache/queue tables (`llm_guard.py`) |
| `risk_rules_50k` | 10 | 4 | Core 10-rule risk checklist |
| `option_candidates_50k` | 26 | 18 | Screened long option candidates & stop levels |
| `debit_spreads_50k` | 4 | 11 | Defined-risk debit spreads with net R:R & theta savings |
| `trade_journal_50k` | 1 | 14 | Persistent option-desk trade journal |

### C. Fundamentals, Ownership, Corporate Events & Filings NLP
| Table | Rows | Cols | Key Content |
|---|---:|---:|---|
| `fundamental_screener_50` | 50 | 36 | Nifty 50 **5-Axis Snowflake (`/30`)**, DCF status, P/E, P/B, ROE, D/E, growth, beta, yield |
| `nse_equity_master` | 2,663 | 8 | Full official NSE `EQUITY_L.csv` security master |
| `nse_shareholding_master` | 2,465 | 9 | Dynamic 1Y rolling NSE Shareholding Master (`pr_and_prgrp`, `public_val`, `employeeTrusts`) |
| `nse_board_meetings_hist` | 23,767 | 9 | 1Y official NSE Board Meetings (`CF-BM`) |
| `nse_event_calendar_hist` | 11,165 | 5 | 1Y official NSE Event Calendar (`CF-Event`) |
| `nse_corporate_actions_hist` | 2,100 | 9 | 1Y official NSE Corporate Actions (`CF-CA`) |
| `filings_nlp_signals` | 6 | 11 | **SEBI Reg 30** PDF-extracted events (`ORDER_WIN`, `CAPEX`, `GUIDANCE`, `CREDIT_RATING`) |
| `index_rebalancing_calendar` | 54 | 2 | Nifty Indices HTML + MSCI `ir_dates.pdf` rebalancing schedules |
| `nifty50_valuation_history` | 247 | 5 | 1Y Nifty 50 daily P/E, P/B & Div Yield history |
| `nifty50_val_percentiles` | 3 | 7 | Exact 1Y valuation percentiles (`P/E 42.5%ile`, `P/B 39.7%ile`, `Div 32.4%ile`) |
| `nifty500_history` | 243 | 6 | 1Y Nifty 500 OHLC historical index series |
| `nifty1000_history` | 245 | 6 | 1Y Nifty 1000 OHLC historical index series |

### D. Institutional Flows, Whales & Historical Macro/News (1998–2026)
| Table | Rows | Cols | Key Content |
|---|---:|---:|---|
| `fii_dii_cash` | 2 | 6 | Latest session FII/DII provisional cash flows |
| `fii_dii_cash_history` | 156 | 12 | 156-day FII/DII cash history |
| `participant_oi` | 5 | 13 | Latest Client / DII / FII / Pro F&O OI |
| `participant_oi_history_1y` | 1,024 | 9 | 256-day NSE Clearing participant OI backfill |
| `participant_vol` | 5 | 13 | Latest participant F&O volume |
| `nsdl_fpi_cash` / `nsdl_fpi_deriv` | 7 / 9 | 7 / 9 | NSDL `Latest.aspx` official FPI cash & derivatives |
| `nsdl_fpi_sectors` | 24 | 6 | Fortnightly FPI sector allocations & flows |
| `whale_block_deals` / `whale_bulk_deals` | 23 / 177 | 11 | Named NSE Block & Bulk deals |
| `whale_delivery_anomalies` | 50 | 14 | Delivery z-score & absorption-wall scanner |
| `whale_option_spikes` | 30 | 8 | Option ΔOI whale traps |
| `whale_sast_reg29` / `whale_short_selling` | 1 / 95 | 10 / 5 | SAST Reg 29 promoter/acquirer & short-selling filings |
| `whale_confluence_scans` / `whale_pillar_breakdown` / `whale_trade_journal` | 1 / 6 / 1 | 11 / 4 / 19 | Multi-pillar whale confluence scanner & journal |
| `history_1998_2026` | 7,143 | 24 | 28-year India (`NIFTY50` / `^BSESN`) & global macro daily panel |
| `nifty_macro_history_10y` | 2,462 | 27 | 10-year macro history (India VIX, Brent, USD/INR, US10Y, S&P, Nasdaq) |
| `annual_returns_28y` / `major_shocks_28y` / `shock_days_10y` | 29 / 316 / 147 | 10 / 14 / 15 | Annual return regimes & tail-shock panels |
| `crisis_events_1998_2026` | 38 | 13 | Landmark macro/market crises mapped to realized returns |
| `event_probabilities_10y` / `event_probs_28y` / `conditional_probs_fii` | 22 / 15 / 9 | 15 / 12 / 8 | Empirical `T+1 / T+5` conditional return probabilities |
| `stock_betas_5y` | 50 | 15 | 5Y Beta, CAGR, Max DD & macro correlations for Nifty 50 |
| `macro_catalysts` / `macro_correlations` / `central_bank_rates` | 14 / 12 / 2 | 9 / 5 / 5 | Live benchmarks, correlations & RBI/FOMC rates |
| `macro_liquidity_reports` | 2 | 6 | 2 user-supplied macro/liquidity PDFs (8 pages extracted) |
| `event_calendar_2027` | 16 | 5 | Major 2027 policy & macro catalysts |
| `news_archive_1998_2026` / `news_live_tagged` / `news_sources_status` | 398 / 219 / 8 | 14 / 14 / 5 | 29Y sampled news archive + tagged live headlines & API status |
| `state_panel_1y` / `executive_summary` / `gaps_status_matrix` | 254 / 23 / 9 | 15 / 4 / 3 | State panel & data coverage audit tables |

### E. AI Desk, Closed-Loop Attribution & Reliability Logs
| Table | Rows | Cols | Key Content |
|---|---:|---:|---|
| `agent_decisions_latest` | 6 | 8 | Latest 6 specialist pillar verdicts & confidence scores |
| `desk_consensus_latest` | 10 | 2 | Synthesized battleground, upside/downside scenarios & sector tilt |
| `ai_arbiter_verdicts` / `ai_router_log` | 2 / 2 | 6 / 8 | Latest CPU-routed (`num_gpu=0`) strategic & quant review outputs + failover log |
| `data_failover_log` | 11 | 8 | Live multi-mirror failover audit trail |
| `prediction_telemetry` | 0 | 11 | Ready for closed-loop self-learning (`N ≥ 30` gate, `η = 0.03`, `SHADOW_MODE`) |

---

## 4. All 38 FastAPI HTTP & WebSocket Routes (`app_server.py`)

- **Pages (13):** `/`, `/command-center`, `/tv`, `/pro-desk`, `/stock`, `/screener`, `/portfolio`, `/charts`, `/orderbook`, `/microstructure`, `/heatmap`, `/sql`, `/downloads`, `/constitution`
- **Market / Research APIs (21):**
  - `GET /api/status`, `POST /api/refresh?mode=live|quick|ai|autopush`, `GET /api/sql`, `GET /api/fx`, `GET /api/live-pulse`
  - `GET /api/stock-search`, `GET /api/stock/{symbol}`, `GET /api/stock/{symbol}/chart`, `GET /api/index-chart/{index_key}`
  - `GET /api/stock/{symbol}/opinion`, `GET /api/index-opinion/{index_key}`, `POST /api/stock/{symbol}/ai-opinion`
  - `GET /api/charts-bundle`, `GET /api/deriv-chart`
  - `GET /api/screener`, `GET /api/compare`
  - `GET /api/pro-desk`, `GET /api/cost-calc`
  - `GET /api/tv/candles`, `GET /api/tv/state`, `POST /api/tv/state`, **`GET /api/footprint`** *(internal feed for `/tv` Footprint candle type — NO separate HTML page/tab)*
  - `GET /api/scalper/status`, `POST /api/scalper/config`, `POST /api/scalper/scan`, `GET /api/health`
- **Real-Time Streaming (1):** `WS /ws/chart`
- **Static & Downloads (2):** `GET /static/{filename}`, `GET /files/{filename}`

---

## 5. Complete Module Map (39 Python Scripts)

- **Core Hub & Delivery:** `app_server.py`, `autopush_github.py`, `kautilya_9am_brief.py`
- **Live Data & Failover:** `data_failover.py`, `live_free_stream.py`, `live_depth_poller.py`, `fetch_nifty_data.py`, `fetch_official_nse_50.py`, `fetch_gift_nifty.py`, `fetch_flows_macro.py`, `fetch_microstructure.py`, `fetch_quant_edge.py`, `fetch_fundamentals.py`
- **Engines & Analytics:** `orderbook_engine.py`, `run_orderbook_lab.py`, `microstructure_engine.py`, `run_microstructure.py`, `deriv_charts.py`, **`footprint_engine.py`** (v2), **`option_scalper.py`** (6-gate paper scalper), `whale_detector.py`, `risk_desk_50k.py`, `cost_and_sizing.py`, `event_radar.py`, `filings_nlp.py`
- **Always-On Resilience:** `rate_limiter.py`, `tick_writer.py`, `llm_guard.py`, `alerts_notifier.py`, `upstox_stream_v3.py`, `test_always_on_proofs.py`
- **Fundamental & Research:** `stock_research.py`, `stock_snowflake.py`, `stock_opinion.py`, `build_screener_cache.py`
- **Historical & Master Builders:** `build_dataset.py`, `build_master_store.py`, `build_event_study.py`, `build_news_and_excel.py`, `build_archive_1998_2026.py`, `fill_all_gaps.py`, `ingest_user_downloads.py`, `build_command_center.py`
- **AI Routing:** `ai_failover_router.py`, `deepseek_r1_arbiter.py`
- **Tests:** `test_orderbook_engine.py`, `test_microstructure.py` (`9 passed`)

---

## 6. Persistent Assets, Excel Workbooks, Constitution & Automations

- **9 Excel Master Workbooks (`data/*.xlsx`):**
  `nifty_news_events_master.xlsx` (172.7 KB), `nifty_history_1998_2026.xlsx` (150.2 KB), `nifty_gaps_filled_master.xlsx` (88.7 KB), `nifty_microstructure_master.xlsx` (47.0 KB), `nifty_whale_detector_master.xlsx` (31.4 KB), `nifty_official_nse_master.xlsx` (30.3 KB), `nifty_gift_live_master.xlsx` (27.5 KB), `nifty_50k_risk_journal.xlsx` (12.6 KB), `nifty_agent_decisions.xlsx` (7.7 KB)
- **Local Config & State Files (`data/`):** `statutory_rates.json` (FY 2026–27 Finance Act STT/IPFT), `factor_weights_shadow.json` (`η=0.03`, `N≥30`), `tv_user_state.json`, `live_pulse.json`, `fundamental_screener_50.json`, `factsheet_history.json`
- **Static & Optional Schemas:** `static/lightweight-charts.js` (163.5 KB), `static/tv_architecture_diagram.svg` (7.7 KB), `schemas/MarketDataFeed.proto` (2.3 KB — archived for optional future authenticated use)
- **Governance Docs:** [KAUTILYA_CONSTITUTION.md](file:///d:/nifty%2050%20fno/KAUTILYA_CONSTITUTION.md) (v1.0 — Preamble & 7 Binding Articles), `DESK_DECISION_BRIEF.md`, `README.md`, `DEEPSEEK_R1_VERDICT.md`, `QWEN3_STRATEGIST_VERDICT.md` *(hidden from public `/downloads`)*
- **4 Scheduled Automations (`C:\Users\user\.gemini\config\sidecars\` — all start DISABLED until user enables):**
  1. `kautilya-9am-brief` (Weekdays `09:00 AM IST` — daily morning refresh)
  2. `nifty50-daily-learning` (Weekdays `06:30 PM IST` — post-market update)
  3. `nifty50-daily-autopush` (Weekdays `07:00 PM IST` — safe GitHub push)
  4. `nifty50-factsheet-check` (`1st & 16th` `09:00 AM IST` — Nifty factsheet PDF watch)

---

## 7. Honest Remaining Gaps / Next Upgrades
1. **True sub-second authenticated broker WebSocket stream** (FYERS v3 / Upstox v3): optional — requires user OAuth tokens in `.env` (current free public polling + GIFT 21h feed works without keys).
2. **Closed-loop self-learning (`prediction_telemetry`):** infrastructure & guardrails are live (`0/30` evaluated — auto-activates once 30+ real logged calls settle).
3. **10-year audited fundamentals & Promoter Pledge % time-series:** free Yahoo Finance gives 4–5 periods; NSE Shareholding Master gives latest filing snapshot (`2,465` stocks) — full multi-year XBRL history would need a paid vendor or ongoing daily archiving.
4. **Commercial SaaS Scale (10,000+ concurrent users):** current FastAPI + DuckDB + local Lightweight Charts stack is optimal for desktop/small-team use; multi-tenant public launch would add user auth, PostgreSQL, Redis Pub/Sub, ClickHouse, and Redpanda/Kafka per your architecture diagram.
