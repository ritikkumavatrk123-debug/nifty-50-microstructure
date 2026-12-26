# THE CONSTITUTION OF KAUTILYA
**Version 1.0 · Ratified: 26-Dec-2026 · Status: ACTIVE**

> ## PREAMBLE
> We, the builders and operators of **Kautilya Market Intelligence**, establish this Constitution with one supreme purpose: **sustainable, disciplined, net-of-cost profitability through verified truth and ruthless risk control.**
>
> Profits are never chased by prediction, leverage, or hope. **Capital protection comes first; positive expectancy net of taxes, slippage, and regime risk comes second; compounding profitability is the inevitable byproduct of obeying both.**

---

## Article I — Truth & Zero-Fabrication Mandate
1. **100% Real Data Only:** No simulated, demo, dummy, or hardcoded prices, volumes, open interest, financials, or news headlines shall ever enter any Kautilya calculation, chart, table, or decision.
2. **Fail Loud, Never Fake:** If a primary exchange source is closed, rate-limited, or unreachable, Kautilya switches transparently to a sanctioned backup mirror (`data_failover.py`). If all sources fail, the system flags `DATA_UNAVAILABLE` and **blocks new trade signals** rather than guessing.
3. **Verifiable Lineage:** Every metric shown to the user must trace back to an official exchange response, audited financial statement, or transparent deterministic formula.

## Article II — Capital Preservation & Dynamic Sizing Laws
1. **Custom Capital First:** Risk sizing is never locked to a single fixed number (`₹50,000` or otherwise). Every calculation reads the **user's declared capital** dynamically.
2. **Hard Loss Caps:**
   - **Maximum Risk per Trade:** `0.5% – 2.0%` of active capital (strict hard cap `2.0%`).
   - **Maximum Daily Drawdown Cap:** `1.5×` single-trade risk (once hit, trading halts for the session).
   - **No Moving Stops:** Stop-losses may only be tightened in the direction of profit — never widened in hope.
3. **Defined-Risk Priority:**
   - Prefer **Debit Spreads** or defined-risk option structures whenever single-lot premium exceeds `25%` of active capital, `IV Rank > 50%`, or holding crosses a weekend/holiday.
   - **Physical Settlement Ban:** Stock options carry compulsory physical delivery risk if ITM at expiry — **exit or avoid holding stock options into expiry week**.
4. **Correlation & Delta-Stacking Cap:** Do not stack multiple directional bets inside the same sector (e.g., `HDFCBANK` + `ICICIBANK` + `SBIN` + `BANKNIFTY` simultaneously count as one correlated Financial Services risk cluster).

## Article III — Pre-Trade Regime Gate & Net-of-Cost Law
1. **Regime Gate Precedes Every Signal:**
   - **`PINNING`** (`Net GEX > 0`, Spot > Flip, Low VIX, weak breadth): **Block** breakout chasing & naked momentum buys. Allow wall fades & defined-risk range plays.
   - **`TREND`** (`Net GEX < 0` or Spot < Flip, aligned Top-3 & Nifty-47 breadth): **Block** mean-reversion fades & short strangles. Allow debit spreads & VWAP continuation.
   - **`EVENT_SHOCK`** (`VIX ≥ 19`, sharp spike, IV backwardation, or wide spreads): **Block** standard directional setups. Default to `CASH_FLAT` or reduced-size defined-risk plays only after spreads normalize.
   - **`TRANSITION`** (`|Spot - Flip| < 0.20 × Straddle`): **Halve position size (`0.5×`)** until decisive clearance.
2. **Net-of-Cost Profitability Rule:**
   - Every trade plan must show **expected reward after deducting exact statutory taxes (FY 2026–27 Finance Act STT, NSE txn + IPFT, SEBI fees, Stamp Duty, 18% GST, DP charges), brokerage, and realistic bid-ask slippage** via `cost_and_sizing.py` & `data/statutory_rates.json`.
   - Minimum acceptable post-cost Risk:Reward ratio = **`1 : 1.5`** (prefer **`1 : 2.0+`**).
3. **Dynamic Tax & Rule Updates:** Whenever Government of India, SEBI, or NSE revises STT, GST, Stamp Duty, IPFT, or F&O lot sizes, `data/statutory_rates.json` and lot-size constants are updated immediately — **one config change propagates everywhere**.

## Article IV — Mandatory Pre-Trade Safety Filters
Before issuing any actionable signal on a stock or index:
1. **F&O Ban & MWPL Check:** **Hard-block** fresh stock F&O entries on any symbol in `fo_secban` or approaching `95%+` MWPL utilization.
2. **Event & Filing Check:** Flag any upcoming Earnings Date, Board Meeting, Ex-Dividend / Split / Bonus action, or material **SEBI Reg 30** filing (`ORDER_WIN`, `CAPEX`, `GUIDANCE`, `CREDIT_RATING`).
3. **Valuation & Quality Check (Investors/Swing):** Cross-check the **5-Axis Snowflake Score (`/30`)**, **Intrinsic DCF Fair Value**, **Debt/Equity**, **Free Cash Flow**, and **Pledge/Ownership** trends. Never hide weak balance-sheet metrics behind a momentum headline.
4. **Liquidity Floor:** Avoid intraday scalping on counters with wide spreads or elevated impact cost (`> 0.15%`).

## Article V — Closed-Loop Self-Learning & Accountability
1. **Every Decision Is an Experiment:** Log every actionable thesis with its full state snapshot (`regime`, `IVR`, `GEX`, `OBI`, `FII net`, `entry`, `predicted direction`) into `prediction_telemetry`.
2. **Honest Attribution:** Measure realized outcomes (`T+1`, `T+5`, `T+20`) net of costs, tracking **Brier Score**, **Factor IC**, **Win Rate**, and **Expectancy**.
3. **Anti-Overfitting Guardrails:**
   - Learning rate damping: **`η ≤ 0.03`** (max 3% shift per review cycle).
   - Sample-size gate: **No factor or regime weight may be penalized until `N ≥ 30` evaluated outcomes** exist in that state.
   - Shadow-mode testing: Candidate weights must outperform the baseline out-of-sample before promotion.

## Article VI — Zero-Broker-API Real-Data Resilience
1. **No Paid API Dependency & Zero Access-Control Bypass:** Kautilya never circumvents broker authentication, tokens, or anti-bot walls. It achieves live resilience purely through **sanctioned public exchange feeds**:
   - Official NSE 5-depth books (`getSymbolData`), Multi-Index `option-chain-v3` (`NIFTY`, `BANKNIFTY`, `FINNIFTY`), `chart-databyindex` real intraday ticks, `fo_secban`, `combineoi.zip`, `cmPreOpenApi`, `corporate-announcements` PDFs
   - Official NSEIX `nseix.com` GIFT Nifty 5-depth & trade feed (**21 hours/day**)
   - Multi-source Yahoo Finance OHLCV, India VIX, DXY, global macro & audited fundamentals
2. **Optional Plug-In Readiness:** Broker binary schemas (e.g., `schemas/MarketDataFeed.proto`) may be stored cleanly for future authenticated use **only** if the user chooses to supply valid credentials voluntarily.

## Article VII — Commercial Integrity, Security & Amendments
1. **Zero Secret Leaks:** API keys and tokens live solely in `.env` (git-ignored) and are scanned before every GitHub push.
2. **SEBI Non-Advisory Clarity:** All Kautilya outputs are quantitative research and decision-support tools — not SEBI-registered investment advice or guaranteed returns.
3. **Amendment Rule:** This Constitution may be amended **only** when a rule change demonstrably improves **risk-adjusted net profitability, data truthfulness, or regulatory accuracy** (e.g., new STT hikes, lot-size revisions, or verified attribution findings). Every amendment increments the version number and logs the date and reason below.

### Amendment Log
| Version | Date | Change Summary |
|---|---|---|
| `1.0` | `26-Dec-2026` | Initial Constitution ratified: Profitable net-of-cost Preamble, zero-fake-data rule, custom-capital sizing, FY 2026–27 STT/IPFT rates, Regime Gate, Reg 30 Filings NLP, Zero-Broker-API resilience & Closed-Loop Attribution (`N ≥ 30`, `η = 0.03`). |
