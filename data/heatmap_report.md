# Nifty 50 Heatmap & Free-Float Weightage Reconciliation

- **NSE Heatmap Snapshot:** `24-Dec-2026 16:00:28`
- **Daily Constituent Weights (StockMojo):** `23 Dec 2026` (raw sum `100.04%`, normalized to `99.9996%`)
- **Official Nifty 50 Factsheet (`ind_nifty50.pdf`):** As on `November 30, 2026` (HTTP Last-Modified: `Tue, 01 Dec 2026 04:30:04 GMT`)
- **Market Breadth:** 8 Advancers / 42 Decliners / 0 Unchanged | **Implied Weighted Move:** `-0.961%`

## Cross-Check of User Figures vs Official Factsheet & Live Weights

| Metric | User Note | Factsheet (Nov 30, 2026) | Daily Live (23 Dec 2026) |
|---|---:|---:|---:|
| Top 6 (HDFCBANK, ICICIBANK, RELIANCE, BHARTIARTL, LT, SBIN) | 42.17% | 42.18% | 41.35% |
| Larsen & Toubro (Construction) | 4.07% | 4.07% | 4.25% |
| NTPC + Power Grid (Power) | 2.37% | 2.37% | 2.32% |
| Bharat Electronics (Capital Goods) | 1.22% | 1.22% | 1.29% |
| Bharti Airtel (Telecommunication) | 5.40% | 5.40% | 5.13% |

## Official Sector Representation vs Aggregated Daily Stock Weights

| Official Industry | # Stocks | Factsheet % | Daily Raw % | Normalized % | Δ vs FS | Weighted Move % | Index Impact % |
|---|---:|---:|---:|---:|---:|---:|---:|
| Financial Services | 12 | 39.18% | 39.36% | 39.34% | +0.18% | -0.42% | -0.165% |
| Oil, Gas & Consumable Fuels | 3 | 9.15% | 8.49% | 8.49% | -0.66% | -0.45% | -0.038% |
| Information Technology | 4 | 7.91% | 7.73% | 7.73% | -0.18% | -1.97% | -0.152% |
| Automobile and Auto Components | 5 | 6.41% | 6.52% | 6.52% | +0.11% | -1.26% | -0.082% |
| Fast Moving Consumer Goods | 4 | 5.44% | 5.55% | 5.55% | +0.11% | -2.29% | -0.127% |
| Telecommunication | 1 | 5.40% | 5.13% | 5.13% | -0.27% | -2.51% | -0.129% |
| Healthcare | 5 | 4.52% | 4.91% | 4.91% | +0.39% | -1.09% | -0.053% |
| Construction | 1 | 4.07% | 4.25% | 4.25% | +0.18% | -1.53% | -0.065% |
| Metals & Mining | 4 | 4.05% | 3.97% | 3.97% | -0.08% | +0.14% | +0.005% |
| Consumer Services | 2 | 3.20% | 3.42% | 3.42% | +0.22% | -0.54% | -0.019% |
| Consumer Durables | 2 | 2.56% | 2.66% | 2.66% | +0.10% | -1.55% | -0.041% |
| Power | 2 | 2.37% | 2.32% | 2.32% | -0.05% | -0.62% | -0.014% |
| Services | 2 | 2.26% | 2.25% | 2.25% | -0.01% | -1.75% | -0.039% |
| Construction Materials | 2 | 2.27% | 2.19% | 2.19% | -0.08% | -0.31% | -0.007% |
| Capital Goods | 1 | 1.22% | 1.29% | 1.29% | +0.07% | -2.72% | -0.035% |
| **Total** | **50** | **100.01%** | **100.04%** | **100.00%** | — | — | **-0.961%** |

## Requested Heatmap Endpoints Overlap with Nifty 50

| Index Key | Label | Total Symbols | In Nifty 50 | Combined Nifty 50 Wt | Avg % Move |
|---|---|---:|---:|---:|---:|
| `nifty_50` | NIFTY 50 | 50 | 50 | 100.00% | -0.98% |
| `nifty_finsrv25_50` | NIFTY Financial Services 25/50 | 20 | 12 | 39.34% | +0.06% |
| `nifty_oil_and_gas` | NIFTY Oil & Gas | 15 | 2 | 7.71% | -0.29% |
| `nifty_auto` | NIFTY Auto | 15 | 5 | 6.52% | -1.72% |
| `nifty_fmcg` | NIFTY FMCG | 15 | 4 | 5.55% | -1.70% |
| `nifty_ms_it_telcm` | NIFTY MidSmall IT & Telecom | 20 | 0 | 0.00% | -2.05% |
| `nifty_healthcare` | NIFTY Healthcare | 20 | 5 | 4.91% | -0.78% |
| `nifty_reits_realty` | NIFTY REITs & Realty | 15 | 0 | 0.00% | -1.08% |
| `nifty_metal` | NIFTY Metal | 15 | 4 | 3.97% | -0.37% |
| `nifty_it_reference` | NIFTY IT (Supplementary Reference) *(extra ref)* | 10 | 4 | 7.73% | -2.82% |

## All 50 Nifty 50 Constituents (Reconciled to 100.00%)

| Rank | Symbol | Official Industry | Raw Wt % | Norm Wt % | FS Nov 30 % | LTP (₹) | % Chg | Impact % |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | `HDFCBANK` | Financial Services | 11.24% | 11.24% | 11.09% | 859.80 | -0.60% | -0.0674% |
| 2 | `ICICIBANK` | Financial Services | 9.92% | 9.92% | 9.99% | 1630.00 | -0.13% | -0.0129% |
| 3 | `RELIANCE` | Oil, Gas & Consumable Fuels | 6.99% | 6.99% | 7.65% | 1228.80 | -0.50% | -0.0349% |
| 4 | `BHARTIARTL` | Telecommunication | 5.13% | 5.13% | 5.40% | 1940.00 | -2.51% | -0.1287% |
| 5 | `LT` | Construction | 4.25% | 4.25% | 4.07% | 4220.00 | -1.53% | -0.0650% |
| 6 | `SBIN` | Financial Services | 3.82% | 3.82% | 3.98% | 1092.00 | +0.02% | +0.0008% |
| 7 | `AXISBANK` | Financial Services | 3.41% | 3.41% | 3.31% | 1393.30 | -0.56% | -0.0191% |
| 8 | `INFY` | Information Technology | 3.31% | 3.31% | 3.46% | 1083.50 | -2.03% | -0.0672% |
| 9 | `KOTAKBANK` | Financial Services | 3.19% | 3.19% | 3.12% | 510.00 | -0.12% | -0.0038% |
| 10 | `M&M` | Automobile and Auto Components | 2.65% | 2.65% | 2.59% | 3442.00 | -1.79% | -0.0474% |
| 11 | `BAJFINANCE` | Financial Services | 2.56% | 2.56% | — | 1075.00 | -1.10% | -0.0281% |
| 12 | `ETERNAL` | Consumer Services | 2.52% | 2.52% | — | 407.15 | -0.82% | -0.0207% |
| 13 | `ITC` | Fast Moving Consumer Goods | 2.48% | 2.48% | — | 296.50 | -2.44% | -0.0605% |
| 14 | `TCS` | Information Technology | 2.16% | 2.16% | — | 2474.90 | -1.00% | -0.0216% |
| 15 | `SUNPHARMA` | Healthcare | 1.93% | 1.93% | — | 2130.50 | -1.09% | -0.0210% |
| 16 | `TITAN` | Consumer Durables | 1.70% | 1.70% | — | 4776.00 | -1.42% | -0.0241% |
| 17 | `HINDUNILVR` | Fast Moving Consumer Goods | 1.64% | 1.64% | — | 2125.00 | -2.92% | -0.0479% |
| 18 | `BSE` | Financial Services | 1.49% | 1.49% | — | 4251.00 | -1.42% | -0.0211% |
| 19 | `MARUTI` | Automobile and Auto Components | 1.48% | 1.48% | — | 13231.00 | -1.63% | -0.0241% |
| 20 | `BEL` | Capital Goods | 1.29% | 1.29% | — | 412.40 | -2.72% | -0.0351% |
| 21 | `NTPC` | Power | 1.29% | 1.29% | — | 316.20 | -1.00% | -0.0129% |
| 22 | `HCLTECH` | Information Technology | 1.27% | 1.27% | — | 1394.00 | -2.18% | -0.0277% |
| 23 | `ADANIPORTS` | Services | 1.21% | 1.21% | — | 1797.30 | -1.46% | -0.0177% |
| 24 | `ULTRACEMCO` | Construction Materials | 1.20% | 1.20% | — | 11797.00 | -1.11% | -0.0133% |
| 25 | `HINDALCO` | Metals & Mining | 1.13% | 1.13% | — | 919.55 | +0.20% | +0.0023% |
| 26 | `TATASTEEL` | Metals & Mining | 1.12% | 1.12% | — | 158.41 | -0.57% | -0.0064% |
| 27 | `JSWSTEEL` | Metals & Mining | 1.07% | 1.07% | — | 1309.40 | +0.17% | +0.0018% |
| 28 | `INDIGO` | Services | 1.04% | 1.04% | — | 5300.00 | -2.08% | -0.0216% |
| 29 | `SHRIRAMFIN` | Financial Services | 1.04% | 1.04% | — | 872.30 | -0.23% | -0.0024% |
| 30 | `POWERGRID` | Power | 1.03% | 1.03% | — | 267.80 | -0.15% | -0.0015% |
| 31 | `TECHM` | Information Technology | 0.99% | 0.99% | — | 890.70 | -3.61% | -0.0357% |
| 32 | `GRASIM` | Construction Materials | 0.99% | 0.99% | — | 3123.40 | +0.66% | +0.0065% |
| 33 | `EICHERMOT` | Automobile and Auto Components | 0.98% | 0.98% | — | 8335.00 | -0.82% | -0.0080% |
| 34 | `ASIANPAINT` | Consumer Durables | 0.96% | 0.96% | — | 2470.00 | -1.79% | -0.0172% |
| 35 | `BAJAJ-AUTO` | Automobile and Auto Components | 0.96% | 0.96% | — | 10385.00 | +0.34% | +0.0033% |
| 36 | `TRENT` | Consumer Services | 0.90% | 0.90% | — | 3211.00 | +0.23% | +0.0021% |
| 37 | `BAJAJFINSV` | Financial Services | 0.90% | 0.90% | — | 1823.70 | -0.12% | -0.0011% |
| 38 | `APOLLOHOSP` | Healthcare | 0.83% | 0.83% | — | 9457.50 | -0.28% | -0.0023% |
| 39 | `NESTLEIND` | Fast Moving Consumer Goods | 0.79% | 0.79% | — | 1281.50 | -0.97% | -0.0077% |
| 40 | `COALINDIA` | Oil, Gas & Consumable Fuels | 0.78% | 0.78% | — | 383.00 | +0.16% | +0.0012% |
| 41 | `CIPLA` | Healthcare | 0.75% | 0.75% | — | 1536.60 | -1.78% | -0.0133% |
| 42 | `ONGC` | Oil, Gas & Consumable Fuels | 0.72% | 0.72% | — | 216.54 | -0.62% | -0.0045% |
| 43 | `MAXHEALTH` | Healthcare | 0.70% | 0.70% | — | 1095.20 | -1.24% | -0.0087% |
| 44 | `DRREDDY` | Healthcare | 0.70% | 0.70% | — | 1329.50 | -1.15% | -0.0080% |
| 45 | `SBILIFE` | Financial Services | 0.66% | 0.66% | — | 1739.50 | -0.25% | -0.0016% |
| 46 | `ADANIENT` | Metals & Mining | 0.65% | 0.65% | — | 2286.80 | +1.19% | +0.0077% |
| 47 | `TATACONSUM` | Fast Moving Consumer Goods | 0.64% | 0.64% | — | 1140.00 | -1.70% | -0.0109% |
| 48 | `JIOFIN` | Financial Services | 0.59% | 0.59% | — | 203.10 | -0.68% | -0.0040% |
| 49 | `HDFCLIFE` | Financial Services | 0.54% | 0.54% | — | 583.15 | -0.71% | -0.0038% |
| 50 | `TMPV` | Automobile and Auto Components | 0.45% | 0.45% | — | 249.75 | -1.28% | -0.0058% |
