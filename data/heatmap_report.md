# Nifty 50 Heatmap & Free-Float Weightage Reconciliation

- **NSE Heatmap Snapshot:** `24-Dec-2026 11:15:52`
- **Daily Constituent Weights (StockMojo):** `23 Dec 2026` (raw sum `100.04%`, normalized to `99.9996%`)
- **Official Nifty 50 Factsheet (`ind_nifty50.pdf`):** As on `November 30, 2026` (HTTP Last-Modified: `Tue, 01 Dec 2026 04:30:04 GMT`)
- **Market Breadth:** 11 Advancers / 39 Decliners / 0 Unchanged | **Implied Weighted Move:** `-0.716%`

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
| Financial Services | 12 | 39.18% | 39.36% | 39.34% | +0.18% | -0.38% | -0.149% |
| Oil, Gas & Consumable Fuels | 3 | 9.15% | 8.49% | 8.49% | -0.66% | -0.55% | -0.047% |
| Information Technology | 4 | 7.91% | 7.73% | 7.73% | -0.18% | -0.99% | -0.076% |
| Automobile and Auto Components | 5 | 6.41% | 6.52% | 6.52% | +0.11% | -0.72% | -0.047% |
| Fast Moving Consumer Goods | 4 | 5.44% | 5.55% | 5.55% | +0.11% | -1.59% | -0.088% |
| Telecommunication | 1 | 5.40% | 5.13% | 5.13% | -0.27% | -2.70% | -0.139% |
| Healthcare | 5 | 4.52% | 4.91% | 4.91% | +0.39% | -0.39% | -0.019% |
| Construction | 1 | 4.07% | 4.25% | 4.25% | +0.18% | -1.55% | -0.066% |
| Metals & Mining | 4 | 4.05% | 3.97% | 3.97% | -0.08% | +0.19% | +0.007% |
| Consumer Services | 2 | 3.20% | 3.42% | 3.42% | +0.22% | -0.81% | -0.028% |
| Consumer Durables | 2 | 2.56% | 2.66% | 2.66% | +0.10% | -0.94% | -0.025% |
| Power | 2 | 2.37% | 2.32% | 2.32% | -0.05% | -0.09% | -0.002% |
| Services | 2 | 2.26% | 2.25% | 2.25% | -0.01% | -0.27% | -0.006% |
| Construction Materials | 2 | 2.27% | 2.19% | 2.19% | -0.08% | -0.98% | -0.021% |
| Capital Goods | 1 | 1.22% | 1.29% | 1.29% | +0.07% | -0.80% | -0.010% |
| **Total** | **50** | **100.01%** | **100.04%** | **100.00%** | — | — | **-0.716%** |

## Requested Heatmap Endpoints Overlap with Nifty 50

| Index Key | Label | Total Symbols | In Nifty 50 | Combined Nifty 50 Wt | Avg % Move |
|---|---|---:|---:|---:|---:|
| `nifty_50` | NIFTY 50 | 50 | 50 | 100.00% | -0.56% |
| `nifty_finsrv25_50` | NIFTY Financial Services 25/50 | 20 | 12 | 39.34% | +0.19% |
| `nifty_oil_and_gas` | NIFTY Oil & Gas | 15 | 2 | 7.71% | -0.24% |
| `nifty_auto` | NIFTY Auto | 15 | 5 | 6.52% | -1.22% |
| `nifty_fmcg` | NIFTY FMCG | 15 | 4 | 5.55% | -1.26% |
| `nifty_ms_it_telcm` | NIFTY MidSmall IT & Telecom | 20 | 0 | 0.00% | -1.30% |
| `nifty_healthcare` | NIFTY Healthcare | 20 | 5 | 4.91% | -0.23% |
| `nifty_reits_realty` | NIFTY REITs & Realty | 15 | 0 | 0.00% | -0.84% |
| `nifty_metal` | NIFTY Metal | 15 | 4 | 3.97% | -0.07% |
| `nifty_it_reference` | NIFTY IT (Supplementary Reference) *(extra ref)* | 10 | 4 | 7.73% | -1.52% |

## All 50 Nifty 50 Constituents (Reconciled to 100.00%)

| Rank | Symbol | Official Industry | Raw Wt % | Norm Wt % | FS Nov 30 % | LTP (₹) | % Chg | Impact % |
|---:|---|---|---:|---:|---:|---:|---:|---:|
| 1 | `HDFCBANK` | Financial Services | 11.24% | 11.24% | 11.09% | 858.60 | -0.74% | -0.0831% |
| 2 | `ICICIBANK` | Financial Services | 9.92% | 9.92% | 9.99% | 1629.30 | -0.17% | -0.0169% |
| 3 | `RELIANCE` | Oil, Gas & Consumable Fuels | 6.99% | 6.99% | 7.65% | 1227.50 | -0.61% | -0.0426% |
| 4 | `BHARTIARTL` | Telecommunication | 5.13% | 5.13% | 5.40% | 1936.20 | -2.70% | -0.1385% |
| 5 | `LT` | Construction | 4.25% | 4.25% | 4.07% | 4219.00 | -1.55% | -0.0658% |
| 6 | `SBIN` | Financial Services | 3.82% | 3.82% | 3.98% | 1090.70 | -0.10% | -0.0038% |
| 7 | `AXISBANK` | Financial Services | 3.41% | 3.41% | 3.31% | 1393.90 | -0.51% | -0.0174% |
| 8 | `INFY` | Information Technology | 3.31% | 3.31% | 3.46% | 1095.10 | -0.99% | -0.0328% |
| 9 | `KOTAKBANK` | Financial Services | 3.19% | 3.19% | 3.12% | 511.35 | +0.15% | +0.0048% |
| 10 | `M&M` | Automobile and Auto Components | 2.65% | 2.65% | 2.59% | 3460.80 | -1.25% | -0.0331% |
| 11 | `BAJFINANCE` | Financial Services | 2.56% | 2.56% | — | 1077.50 | -0.87% | -0.0223% |
| 12 | `ETERNAL` | Consumer Services | 2.52% | 2.52% | — | 405.65 | -1.18% | -0.0297% |
| 13 | `ITC` | Fast Moving Consumer Goods | 2.48% | 2.48% | — | 299.40 | -1.48% | -0.0367% |
| 14 | `TCS` | Information Technology | 2.16% | 2.16% | — | 2493.00 | -0.28% | -0.0060% |
| 15 | `SUNPHARMA` | Healthcare | 1.93% | 1.93% | — | 2140.90 | -0.61% | -0.0118% |
| 16 | `TITAN` | Consumer Durables | 1.70% | 1.70% | — | 4803.00 | -0.87% | -0.0148% |
| 17 | `HINDUNILVR` | Fast Moving Consumer Goods | 1.64% | 1.64% | — | 2139.70 | -2.25% | -0.0369% |
| 18 | `BSE` | Financial Services | 1.49% | 1.49% | — | 4297.60 | -0.34% | -0.0051% |
| 19 | `MARUTI` | Automobile and Auto Components | 1.48% | 1.48% | — | 13345.00 | -0.78% | -0.0115% |
| 20 | `BEL` | Capital Goods | 1.29% | 1.29% | — | 420.55 | -0.80% | -0.0103% |
| 21 | `NTPC` | Power | 1.29% | 1.29% | — | 319.15 | -0.08% | -0.0010% |
| 22 | `HCLTECH` | Information Technology | 1.27% | 1.27% | — | 1410.40 | -1.02% | -0.0129% |
| 23 | `ADANIPORTS` | Services | 1.21% | 1.21% | — | 1788.50 | -1.94% | -0.0235% |
| 24 | `ULTRACEMCO` | Construction Materials | 1.20% | 1.20% | — | 11728.00 | -1.69% | -0.0203% |
| 25 | `HINDALCO` | Metals & Mining | 1.13% | 1.13% | — | 918.85 | +0.12% | +0.0014% |
| 26 | `TATASTEEL` | Metals & Mining | 1.12% | 1.12% | — | 158.78 | -0.34% | -0.0038% |
| 27 | `JSWSTEEL` | Metals & Mining | 1.07% | 1.07% | — | 1313.50 | +0.48% | +0.0051% |
| 28 | `INDIGO` | Services | 1.04% | 1.04% | — | 5503.00 | +1.67% | +0.0174% |
| 29 | `SHRIRAMFIN` | Financial Services | 1.04% | 1.04% | — | 871.70 | -0.30% | -0.0031% |
| 30 | `POWERGRID` | Power | 1.03% | 1.03% | — | 267.90 | -0.11% | -0.0011% |
| 31 | `TECHM` | Information Technology | 0.99% | 0.99% | — | 901.20 | -2.48% | -0.0245% |
| 32 | `GRASIM` | Construction Materials | 0.99% | 0.99% | — | 3099.50 | -0.11% | -0.0011% |
| 33 | `EICHERMOT` | Automobile and Auto Components | 0.98% | 0.98% | — | 8381.00 | -0.27% | -0.0026% |
| 34 | `ASIANPAINT` | Consumer Durables | 0.96% | 0.96% | — | 2488.10 | -1.07% | -0.0103% |
| 35 | `BAJAJ-AUTO` | Automobile and Auto Components | 0.96% | 0.96% | — | 10348.00 | -0.02% | -0.0002% |
| 36 | `TRENT` | Consumer Services | 0.90% | 0.90% | — | 3210.30 | +0.21% | +0.0019% |
| 37 | `BAJAJFINSV` | Financial Services | 0.90% | 0.90% | — | 1818.30 | -0.42% | -0.0038% |
| 38 | `APOLLOHOSP` | Healthcare | 0.83% | 0.83% | — | 9480.50 | -0.04% | -0.0003% |
| 39 | `NESTLEIND` | Fast Moving Consumer Goods | 0.79% | 0.79% | — | 1284.60 | -0.73% | -0.0058% |
| 40 | `COALINDIA` | Oil, Gas & Consumable Fuels | 0.78% | 0.78% | — | 383.45 | +0.27% | +0.0021% |
| 41 | `CIPLA` | Healthcare | 0.75% | 0.75% | — | 1544.70 | -1.27% | -0.0095% |
| 42 | `ONGC` | Oil, Gas & Consumable Fuels | 0.72% | 0.72% | — | 216.00 | -0.87% | -0.0063% |
| 43 | `MAXHEALTH` | Healthcare | 0.70% | 0.70% | — | 1115.80 | +0.61% | +0.0043% |
| 44 | `DRREDDY` | Healthcare | 0.70% | 0.70% | — | 1341.80 | -0.24% | -0.0017% |
| 45 | `SBILIFE` | Financial Services | 0.66% | 0.66% | — | 1754.10 | +0.58% | +0.0038% |
| 46 | `ADANIENT` | Metals & Mining | 0.65% | 0.65% | — | 2276.80 | +0.74% | +0.0048% |
| 47 | `TATACONSUM` | Fast Moving Consumer Goods | 0.64% | 0.64% | — | 1143.60 | -1.39% | -0.0089% |
| 48 | `JIOFIN` | Financial Services | 0.59% | 0.59% | — | 203.56 | -0.46% | -0.0027% |
| 49 | `HDFCLIFE` | Financial Services | 0.54% | 0.54% | — | 588.15 | +0.14% | +0.0008% |
| 50 | `TMPV` | Automobile and Auto Components | 0.45% | 0.45% | — | 253.25 | +0.10% | +0.0004% |
