"""Quantitative Order Book Engine for Nifty 50 Spot (Approach 1) and Nifty Futures TBT (Approach 2).

Implements:
1. SyntheticSpotOrderBook
   - Exact Nifty 50 index level from free-float market capitalization & divisor
   - Single-stock index point sensitivity (dNifty / dP_i, pts per 1% move, Rs move per 1 pt)
   - Synthetic Best Bid / Ask / Spread aggregated across constituents
   - Level-2 rupee liquidity per depth level (Price * Qty) & weight-scaled liquidity
   - Discrete Nifty index-point tick bucket ladder (e.g., 5.00-point walls)

2. TBTLimitOrderBook
   - Exact Limit Order Book reconstruction from exchange Tick-by-Tick messages:
     N (New), M (Modify), X (Cancel), T (Trade)
   - Sorted bid/ask ladders with automatic zero-qty level eviction & order counts (nord)
   - Order Book Imbalance (OBI) across configurable depth N (e.g., 1, 5, 20)
   - Volume-Weighted Mid Price (VWMP / micro-price) and skew
   - Order Flow Imbalance (OFI): both simple delta-volume and Cont-Kukanov-Stoikov (CKS)
   - Market Impact Cost (%) for sweeping k levels for a target lot size / quantity
   - Absorption / Exhaustion (Hidden Iceberg) detector tracking cumulative traded volume
     vs displayed resting quantity at each price level
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from sortedcontainers import SortedDict

Side = Literal["B", "A"]
MsgType = Literal["N", "M", "X", "T"]


# ---------------------------------------------------------------------------
# Approach 1: Synthetic Spot Order Book (Weightage Aggregation)
# ---------------------------------------------------------------------------


@dataclass
class ConstituentParams:
    symbol: str
    company_name: str
    industry: str
    rank: int
    last_price: float
    weight_pct: float  # Normalized index weight (sums to 100.0)
    shares_outstanding: int
    iwf_yf: float
    implied_iwf: float
    full_mcap_cr: float
    ff_mcap_yf_cr: float
    ff_mcap_nse_est_cr: float
    pts_per_rs1: float
    pts_per_1pct: float
    rs_move_for_1pt: float


@dataclass
class DepthLevel:
    price: float
    qty: int
    orders: int = 1

    @property
    def rupee_liquidity(self) -> float:
        return self.price * self.qty


@dataclass
class StockL2Book:
    symbol: str
    bids: list[DepthLevel]  # sorted descending by price
    asks: list[DepthLevel]  # sorted ascending by price


class SyntheticSpotOrderBook:
    """Free-float weighted Nifty 50 synthetic spot order book & sensitivity model."""

    def __init__(
        self,
        spot_price: float,
        constituents: list[ConstituentParams],
        divisor_cr: float,
    ) -> None:
        self.spot_price = spot_price
        self.constituents = {c.symbol: c for c in constituents}
        self.divisor_cr = divisor_cr

    @classmethod
    def from_market_data(
        cls,
        spot_price: float,
        master_constituents: list[dict[str, Any]],
        shares_rows: list[dict[str, Any]],
    ) -> tuple["SyntheticSpotOrderBook", dict[str, Any]]:
        """Calibrate both bottom-up yfinance FF MCap and median-anchored NSE Divisor."""
        sh_map = {x["symbol"]: x for x in shares_rows}

        # Compute bottom-up full & yfinance FF MCap
        full_mcaps_cr: dict[str, float] = {}
        ff_yf_cr: dict[str, float] = {}
        total_ff_ratios: list[float] = []

        for r in master_constituents:
            sym = r["symbol"]
            s = sh_map[sym]
            full_cr = (r["last_price"] * s["shares_outstanding"]) / 1e7
            ff_cr = full_cr * s["iwf_from_yf_clamped"]
            full_mcaps_cr[sym] = full_cr
            ff_yf_cr[sym] = ff_cr
            if r["weight_pct"] > 0 and ff_cr > 0:
                total_ff_ratios.append(ff_cr / (r["weight_pct"] / 100.0))

        tot_full_cr = sum(full_mcaps_cr.values())
        tot_ff_yf_cr = sum(ff_yf_cr.values())
        divisor_yf_cr = tot_ff_yf_cr / spot_price

        # Median anchor removes outliers (e.g. ADR/GDR treatment differences) to estimate true NSE FF MCap
        total_ff_ratios.sort()
        n = len(total_ff_ratios)
        est_tot_ff_nse_cr = (
            total_ff_ratios[n // 2]
            if n % 2 == 1
            else 0.5 * (total_ff_ratios[n // 2 - 1] + total_ff_ratios[n // 2])
        )
        divisor_nse_est_cr = est_tot_ff_nse_cr / spot_price

        params: list[ConstituentParams] = []
        for r in master_constituents:
            sym = r["symbol"]
            s = sh_map[sym]
            w_frac = r["weight_pct"] / 100.0
            full_cr = full_mcaps_cr[sym]
            ff_nse_cr = w_frac * est_tot_ff_nse_cr
            implied_iwf = min(1.0, max(0.0, ff_nse_cr / full_cr)) if full_cr > 0 else 0.0
            p = r["last_price"]
            # Exact algebraic identity: (Q_i * IWF_i) / Divisor == (w_i * Spot) / P_i
            pts_per_rs1 = (w_frac * spot_price) / p
            pts_per_1pct = w_frac * spot_price * 0.01
            rs_for_1pt = 1.0 / pts_per_rs1 if pts_per_rs1 > 0 else math.inf

            params.append(
                ConstituentParams(
                    symbol=sym,
                    company_name=r["company_name"],
                    industry=r["industry"],
                    rank=r["rank"],
                    last_price=p,
                    weight_pct=r["weight_pct"],
                    shares_outstanding=s["shares_outstanding"],
                    iwf_yf=s["iwf_from_yf_clamped"],
                    implied_iwf=round(implied_iwf, 4),
                    full_mcap_cr=round(full_cr, 2),
                    ff_mcap_yf_cr=round(ff_yf_cr[sym], 2),
                    ff_mcap_nse_est_cr=round(ff_nse_cr, 2),
                    pts_per_rs1=round(pts_per_rs1, 6),
                    pts_per_1pct=round(pts_per_1pct, 4),
                    rs_move_for_1pt=round(rs_for_1pt, 4),
                )
            )

        calibration = {
            "spot_price": spot_price,
            "total_full_mcap_cr": round(tot_full_cr, 2),
            "total_ff_mcap_yf_cr": round(tot_ff_yf_cr, 2),
            "est_total_ff_mcap_nse_cr": round(est_tot_ff_nse_cr, 2),
            "divisor_yf_cr": round(divisor_yf_cr, 4),
            "divisor_nse_est_cr": round(divisor_nse_est_cr, 4),
            "rs_per_index_point_nse_est": round(divisor_nse_est_cr * 1e7, 2),
            "avg_iwf_yf": round(tot_ff_yf_cr / tot_full_cr, 4),
            "avg_iwf_nse_est": round(est_tot_ff_nse_cr / tot_full_cr, 4),
            "sum_pts_per_1pct_check": round(sum(p.pts_per_1pct for p in params), 4),
            "expected_pts_per_1pct": round(spot_price * 0.01, 4),
            "top_10_weight_pct": round(sum(p.weight_pct for p in params[:10]), 2),
            "top_15_weight_pct": round(sum(p.weight_pct for p in params[:15]), 2),
            "top_20_weight_pct": round(sum(p.weight_pct for p in params[:20]), 2),
        }
        return cls(spot_price, params, divisor_nse_est_cr), calibration

    def compute_index_from_prices(self, prices: dict[str, float]) -> float:
        """Compute Nifty Spot using exact dNifty_i = (dP_i * w_i * S) / P_0 summation."""
        delta = 0.0
        for sym, c in self.constituents.items():
            px = prices.get(sym, c.last_price)
            delta += (px - c.last_price) * c.pts_per_rs1
        return self.spot_price + delta

    def delta_nifty_for_stock(self, symbol: str, delta_price: float) -> float:
        """Translate a single stock's price move (Rs) into Nifty index points."""
        return delta_price * self.constituents[symbol].pts_per_rs1

    def aggregate_l2_books(
        self,
        books: dict[str, StockL2Book],
        bucket_size_pts: float = 5.0,
        reference_anchor: float | None = None,
    ) -> dict[str, Any]:
        """Aggregate constituent L2 depth into Synthetic Spot Bid/Ask & tick-bucket walls."""
        anchor = self.spot_price if reference_anchor is None else reference_anchor

        best_bids: dict[str, float] = {}
        best_asks: dict[str, float] = {}
        stock_contributions: list[dict[str, Any]] = []

        bid_buckets_rs: dict[float, float] = {}
        ask_buckets_rs: dict[float, float] = {}
        bid_buckets_wtd: dict[float, float] = {}
        ask_buckets_wtd: dict[float, float] = {}

        total_bid_liq_rs = 0.0
        total_ask_liq_rs = 0.0
        total_wtd_bid_liq = 0.0
        total_wtd_ask_liq = 0.0

        for sym, c in self.constituents.items():
            bk = books.get(sym)
            if not bk or not bk.bids or not bk.asks:
                best_bids[sym] = c.last_price
                best_asks[sym] = c.last_price
                continue

            b1 = bk.bids[0].price
            a1 = bk.asks[0].price
            best_bids[sym] = b1
            best_asks[sym] = a1

            stock_bid_rs = sum(lv.rupee_liquidity for lv in bk.bids)
            stock_ask_rs = sum(lv.rupee_liquidity for lv in bk.asks)
            w_frac = c.weight_pct / 100.0
            stock_bid_wtd = stock_bid_rs * w_frac
            stock_ask_wtd = stock_ask_rs * w_frac

            total_bid_liq_rs += stock_bid_rs
            total_ask_liq_rs += stock_ask_rs
            total_wtd_bid_liq += stock_bid_wtd
            total_wtd_ask_liq += stock_ask_wtd

            # Map each resting depth level onto an implied Nifty index point offset:
            # Anchor + (Level_Price - LTP) * (Spot / LTP) gives the index level if the broader
            # index moved by the same % distance as this constituent's resting level.
            # (We also track direct single-stock index point impact = (Level_Price - LTP) * pts_per_rs1.)
            pct_scale = anchor / c.last_price if c.last_price > 0 else 0.0

            for lv in bk.bids:
                implied_idx = anchor + (lv.price - c.last_price) * pct_scale
                bkt = math.floor(implied_idx / bucket_size_pts) * bucket_size_pts
                liq = lv.rupee_liquidity
                bid_buckets_rs[bkt] = bid_buckets_rs.get(bkt, 0.0) + liq
                bid_buckets_wtd[bkt] = bid_buckets_wtd.get(bkt, 0.0) + liq * w_frac

            for lv in bk.asks:
                implied_idx = anchor + (lv.price - c.last_price) * pct_scale
                bkt = math.ceil(implied_idx / bucket_size_pts) * bucket_size_pts
                liq = lv.rupee_liquidity
                ask_buckets_rs[bkt] = ask_buckets_rs.get(bkt, 0.0) + liq
                ask_buckets_wtd[bkt] = ask_buckets_wtd.get(bkt, 0.0) + liq * w_frac

            stock_contributions.append(
                {
                    "symbol": sym,
                    "weight_pct": c.weight_pct,
                    "best_bid": b1,
                    "best_ask": a1,
                    "spread_bps": round(((a1 - b1) / ((a1 + b1) / 2.0)) * 10000.0, 2),
                    "bid_liquidity_cr": round(stock_bid_rs / 1e7, 4),
                    "ask_liquidity_cr": round(stock_ask_rs / 1e7, 4),
                    "weighted_bid_cr": round(stock_bid_wtd / 1e7, 4),
                    "weighted_ask_cr": round(stock_ask_wtd / 1e7, 4),
                    "stock_obi": round(
                        (stock_bid_rs - stock_ask_rs) / (stock_bid_rs + stock_ask_rs), 4
                    )
                    if (stock_bid_rs + stock_ask_rs) > 0
                    else 0.0,
                    "spread_impact_pts": round((a1 - b1) * c.pts_per_rs1, 4),
                }
            )

        syn_bid = self.compute_index_from_prices(best_bids)
        syn_ask = self.compute_index_from_prices(best_asks)
        syn_mid = 0.5 * (syn_bid + syn_ask)
        syn_spread = syn_ask - syn_bid

        syn_obi = (
            (total_wtd_bid_liq - total_wtd_ask_liq) / (total_wtd_bid_liq + total_wtd_ask_liq)
            if (total_wtd_bid_liq + total_wtd_ask_liq) > 0
            else 0.0
        )
        syn_vwmp = (
            (syn_bid * total_wtd_ask_liq + syn_ask * total_wtd_bid_liq)
            / (total_wtd_bid_liq + total_wtd_ask_liq)
            if (total_wtd_bid_liq + total_wtd_ask_liq) > 0
            else syn_mid
        )

        # Build sorted bucket ladder around anchor
        all_bkts = sorted(set(bid_buckets_rs) | set(ask_buckets_rs))
        ladder = [
            {
                "bucket_pts": round(bkt, 2),
                "bid_liquidity_cr": round(bid_buckets_rs.get(bkt, 0.0) / 1e7, 4),
                "ask_liquidity_cr": round(ask_buckets_rs.get(bkt, 0.0) / 1e7, 4),
                "weighted_bid_cr": round(bid_buckets_wtd.get(bkt, 0.0) / 1e7, 4),
                "weighted_ask_cr": round(ask_buckets_wtd.get(bkt, 0.0) / 1e7, 4),
                "net_liquidity_cr": round(
                    (bid_buckets_rs.get(bkt, 0.0) - ask_buckets_rs.get(bkt, 0.0)) / 1e7, 4
                ),
            }
            for bkt in all_bkts
        ]

        stock_contributions.sort(key=lambda x: x["weight_pct"], reverse=True)
        return {
            "anchor_spot": round(anchor, 2),
            "bucket_size_pts": bucket_size_pts,
            "synthetic_best_bid": round(syn_bid, 2),
            "synthetic_best_ask": round(syn_ask, 2),
            "synthetic_mid": round(syn_mid, 2),
            "synthetic_spread_pts": round(syn_spread, 2),
            "synthetic_spread_bps": round((syn_spread / syn_mid) * 10000.0, 2) if syn_mid > 0 else 0.0,
            "synthetic_vwmp": round(syn_vwmp, 2),
            "synthetic_obi_weighted": round(syn_obi, 4),
            "total_bid_liquidity_cr": round(total_bid_liq_rs / 1e7, 2),
            "total_ask_liquidity_cr": round(total_ask_liq_rs / 1e7, 2),
            "total_weighted_bid_cr": round(total_wtd_bid_liq / 1e7, 4),
            "total_weighted_ask_cr": round(total_wtd_ask_liq / 1e7, 4),
            "ladder": ladder,
            "top_stock_contributions": stock_contributions[:15],
        }


# ---------------------------------------------------------------------------
# Approach 2: Direct Derivative Order Book Reconstruction (TBT Math)
# ---------------------------------------------------------------------------


@dataclass
class OrderRecord:
    order_id: str
    side: Side
    price: float
    qty: int


@dataclass
class LevelState:
    qty: int = 0
    nord: int = 0
    peak_displayed_qty: int = 0
    cum_traded_qty: int = 0
    iceberg_flagged: bool = False


@dataclass
class TBTMessage:
    seq: int
    ts_ms: int
    msg_type: MsgType  # 'N', 'M', 'X', 'T'
    side: Side
    price: float
    qty: int
    order_id: str
    note: str = ""


class TBTLimitOrderBook:
    """High-speed Limit Order Book reconstructed from N/M/X/T exchange messages."""

    def __init__(
        self,
        symbol: str,
        lot_size: int = 65,
        iceberg_ratio_threshold: float = 1.0,
    ) -> None:
        self.symbol = symbol
        self.lot_size = lot_size
        self.iceberg_ratio_threshold = iceberg_ratio_threshold

        # bids: SortedDict keyed by price (we iterate reversed() for descending best-bid order)
        # asks: SortedDict keyed by price (ascending best-ask order)
        self.bids: SortedDict[float, LevelState] = SortedDict()
        self.asks: SortedDict[float, LevelState] = SortedDict()
        self.orders: dict[str, OrderRecord] = {}

        # Track previous top-of-book for OFI calculations
        self._prev_best_bid_px: float | None = None
        self._prev_best_bid_qty: int = 0
        self._prev_best_ask_px: float | None = None
        self._prev_best_ask_qty: int = 0
        self._prev_top5_bid_qty: int = 0
        self._prev_top5_ask_qty: int = 0

        self.cum_ofi_simple_l1: int = 0
        self.cum_ofi_cks_l1: int = 0
        self.absorption_alerts: list[dict[str, Any]] = []
        self.total_traded_qty: int = 0

    def _side_book(self, side: Side) -> SortedDict[float, LevelState]:
        return self.bids if side == "B" else self.asks

    def _add_to_level(self, side: Side, price: float, qty: int) -> None:
        book = self._side_book(side)
        if price not in book:
            book[price] = LevelState(qty=qty, nord=1, peak_displayed_qty=qty)
        else:
            lv = book[price]
            lv.qty += qty
            lv.nord += 1
            if lv.qty > lv.peak_displayed_qty:
                lv.peak_displayed_qty = lv.qty

    def _remove_from_level(self, side: Side, price: float, qty: int, dec_order: bool = True) -> None:
        book = self._side_book(side)
        lv = book.get(price)
        if lv is None:
            return
        lv.qty = max(0, lv.qty - qty)
        if dec_order:
            lv.nord = max(0, lv.nord - 1)
        if lv.qty == 0:
            del book[price]

    def process(self, msg: TBTMessage) -> dict[str, Any]:
        """Apply one TBT message (N/M/X/T) and return updated LOB metrics snapshot."""
        t = msg.msg_type
        if t == "N":
            if msg.order_id in self.orders:
                raise ValueError(f"Duplicate order_id on N: {msg.order_id}")
            self.orders[msg.order_id] = OrderRecord(msg.order_id, msg.side, msg.price, msg.qty)
            self._add_to_level(msg.side, msg.price, msg.qty)

        elif t == "M":
            rec = self.orders.get(msg.order_id)
            if rec is None:
                # Treat orphan modify as new order gracefully
                self.orders[msg.order_id] = OrderRecord(msg.order_id, msg.side, msg.price, msg.qty)
                self._add_to_level(msg.side, msg.price, msg.qty)
            elif rec.price != msg.price:
                self._remove_from_level(rec.side, rec.price, rec.qty, dec_order=True)
                rec.side = msg.side
                rec.price = msg.price
                rec.qty = msg.qty
                self._add_to_level(rec.side, rec.price, rec.qty)
            else:
                delta_qty = msg.qty - rec.qty
                book = self._side_book(rec.side)
                lv = book[rec.price]
                lv.qty = max(0, lv.qty + delta_qty)
                if lv.qty > lv.peak_displayed_qty:
                    lv.peak_displayed_qty = lv.qty
                rec.qty = msg.qty
                if rec.qty <= 0:
                    del self.orders[msg.order_id]
                    self._remove_from_level(rec.side, rec.price, 0, dec_order=True)

        elif t == "X":
            rec = self.orders.pop(msg.order_id, None)
            if rec is not None:
                self._remove_from_level(rec.side, rec.price, rec.qty, dec_order=True)

        elif t == "T":
            # Trade executes against resting order on `msg.side` at `msg.price`
            book = self._side_book(msg.side)
            lv = book.get(msg.price)
            trade_qty = msg.qty
            self.total_traded_qty += trade_qty

            if lv is not None:
                lv.cum_traded_qty += trade_qty
                # Check absorption / hidden iceberg BEFORE removing qty:
                # If cumulative traded volume exceeds peak displayed resting qty while level survives
                # (or replenished iceberg order still sits on the level)
                ref_qty = max(1, lv.peak_displayed_qty)
                ratio = lv.cum_traded_qty / ref_qty
                rec = self.orders.get(msg.order_id)
                if rec is not None:
                    # Handle iceberg reload: if trade_qty >= rec.qty but caller still has reserve or
                    # same level was replenished earlier via M/N before this trade
                    consumed = min(rec.qty, trade_qty)
                    rec.qty -= consumed
                    if rec.qty == 0:
                        del self.orders[msg.order_id]
                        self._remove_from_level(msg.side, msg.price, consumed, dec_order=True)
                    else:
                        self._remove_from_level(msg.side, msg.price, consumed, dec_order=False)
                else:
                    self._remove_from_level(msg.side, msg.price, trade_qty, dec_order=False)

                # Flag absorption if level still holds resting qty AND cum_traded > peak_displayed * threshold
                surviving_lv = book.get(msg.price)
                if surviving_lv is not None and ratio > self.iceberg_ratio_threshold:
                    surviving_lv.iceberg_flagged = True
                    alert = {
                        "seq": msg.seq,
                        "ts_ms": msg.ts_ms,
                        "side": "BID" if msg.side == "B" else "ASK",
                        "price": msg.price,
                        "cum_traded_qty": surviving_lv.cum_traded_qty,
                        "peak_displayed_qty": surviving_lv.peak_displayed_qty,
                        "remaining_displayed_qty": surviving_lv.qty,
                        "absorption_ratio": round(ratio, 2),
                        "note": (
                            f"Traded {surviving_lv.cum_traded_qty} vs peak displayed "
                            f"{surviving_lv.peak_displayed_qty} ({ratio:.2f}x) — level held!"
                        ),
                    }
                    self.absorption_alerts.append(alert)
        else:
            raise ValueError(f"Unsupported TBT message type: {t}")

        return self.snapshot(seq=msg.seq, ts_ms=msg.ts_ms, last_msg=msg)

    def top_levels(self, side: Side, depth: int = 5) -> list[dict[str, Any]]:
        book = self._side_book(side)
        items = list(reversed(book.items()))[:depth] if side == "B" else list(book.items())[:depth]
        return [
            {
                "price": px,
                "qty": lv.qty,
                "nord": lv.nord,
                "cum_traded_qty": lv.cum_traded_qty,
                "peak_displayed_qty": lv.peak_displayed_qty,
                "iceberg_flagged": lv.iceberg_flagged,
            }
            for px, lv in items
        ]

    def compute_obi(self, depth: int = 5) -> float:
        """OBI = (V_bid - V_ask) / (V_bid + V_ask) over top `depth` levels."""
        v_bid = sum(lv["qty"] for lv in self.top_levels("B", depth))
        v_ask = sum(lv["qty"] for lv in self.top_levels("A", depth))
        denom = v_bid + v_ask
        return (v_bid - v_ask) / denom if denom > 0 else 0.0

    def compute_vwmp(self) -> tuple[float | None, float | None, float | None]:
        """Return (mid_price, vwmp_micro_price, skew_pts) from Level 1."""
        b = self.top_levels("B", 1)
        a = self.top_levels("A", 1)
        if not b or not a:
            return None, None, None
        p_bid, v_bid = b[0]["price"], b[0]["qty"]
        p_ask, v_ask = a[0]["price"], a[0]["qty"]
        mid = 0.5 * (p_bid + p_ask)
        denom = v_bid + v_ask
        vwmp = (p_bid * v_ask + p_ask * v_bid) / denom if denom > 0 else mid
        return mid, vwmp, vwmp - mid

    def compute_market_impact(self, target_qty: int, side: Literal["BUY", "SELL"]) -> dict[str, Any]:
        """Sweep opposite side of book to execute `target_qty` units.

        BUY sweeps asks (ascending). SELL sweeps bids (descending).
        Impact % = ((P_exec - P_mid) / P_mid) * 100  (positive cost for BUY, signed for SELL).
        """
        mid, _, _ = self.compute_vwmp()
        if mid is None or target_qty <= 0:
            return {
                "side": side,
                "target_qty": target_qty,
                "lots": round(target_qty / self.lot_size, 2),
                "exec_vwap": None,
                "mid_price": mid,
                "slippage_pts": None,
                "impact_pct": None,
                "levels_swept": 0,
                "unfilled_qty": target_qty,
            }

        book_side: Side = "A" if side == "BUY" else "B"
        levels = self.top_levels(book_side, depth=len(self._side_book(book_side)))
        remaining = target_qty
        notional = 0.0
        filled = 0
        swept = 0

        for lv in levels:
            if remaining <= 0:
                break
            take = min(remaining, lv["qty"])
            notional += take * lv["price"]
            filled += take
            remaining -= take
            swept += 1

        if filled == 0:
            return {
                "side": side,
                "target_qty": target_qty,
                "lots": round(target_qty / self.lot_size, 2),
                "exec_vwap": None,
                "mid_price": round(mid, 2),
                "slippage_pts": None,
                "impact_pct": None,
                "levels_swept": 0,
                "unfilled_qty": remaining,
            }

        p_exec = notional / filled
        slippage_pts = p_exec - mid
        impact_pct = (slippage_pts / mid) * 100.0
        return {
            "side": side,
            "target_qty": target_qty,
            "lots": round(target_qty / self.lot_size, 2),
            "filled_qty": filled,
            "unfilled_qty": remaining,
            "mid_price": round(mid, 2),
            "exec_vwap": round(p_exec, 4),
            "slippage_pts": round(slippage_pts, 4),
            "impact_pct": round(impact_pct, 5),
            "impact_bps": round(impact_pct * 100.0, 3),
            "levels_swept": swept,
        }

    def snapshot(
        self,
        seq: int = 0,
        ts_ms: int = 0,
        last_msg: TBTMessage | None = None,
    ) -> dict[str, Any]:
        b1 = self.top_levels("B", 1)
        a1 = self.top_levels("A", 1)
        cur_bp = b1[0]["price"] if b1 else None
        cur_bq = b1[0]["qty"] if b1 else 0
        cur_ap = a1[0]["price"] if a1 else None
        cur_aq = a1[0]["qty"] if a1 else 0

        cur_t5_bq = sum(lv["qty"] for lv in self.top_levels("B", 5))
        cur_t5_aq = sum(lv["qty"] for lv in self.top_levels("A", 5))

        # 1) Simple OFI from table: dV_bid - dV_ask
        if self._prev_best_bid_px is None:
            ofi_simple_l1 = 0
            ofi_simple_l5 = 0
            ofi_cks_l1 = 0
        else:
            ofi_simple_l1 = (cur_bq - self._prev_best_bid_qty) - (cur_aq - self._prev_best_ask_qty)
            ofi_simple_l5 = (cur_t5_bq - self._prev_top5_bid_qty) - (cur_t5_aq - self._prev_top5_ask_qty)

            # 2) Cont-Kukanov-Stoikov (2014) exact price-shift-aware OFI at L1
            if cur_bp is None or self._prev_best_bid_px is None:
                e_bid = 0
            elif cur_bp > self._prev_best_bid_px:
                e_bid = cur_bq
            elif cur_bp == self._prev_best_bid_px:
                e_bid = cur_bq - self._prev_best_bid_qty
            else:
                e_bid = -self._prev_best_bid_qty

            if cur_ap is None or self._prev_best_ask_px is None:
                e_ask = 0
            elif cur_ap < self._prev_best_ask_px:
                e_ask = cur_aq
            elif cur_ap == self._prev_best_ask_px:
                e_ask = cur_aq - self._prev_best_ask_qty
            else:
                e_ask = -self._prev_best_ask_qty

            ofi_cks_l1 = e_bid - e_ask

        self.cum_ofi_simple_l1 += ofi_simple_l1
        self.cum_ofi_cks_l1 += ofi_cks_l1

        self._prev_best_bid_px = cur_bp
        self._prev_best_bid_qty = cur_bq
        self._prev_best_ask_px = cur_ap
        self._prev_best_ask_qty = cur_aq
        self._prev_top5_bid_qty = cur_t5_bq
        self._prev_top5_ask_qty = cur_t5_aq

        mid, vwmp, skew = self.compute_vwmp()
        spread = (cur_ap - cur_bp) if (cur_ap is not None and cur_bp is not None) else None

        return {
            "seq": seq,
            "ts_ms": ts_ms,
            "event": f"{last_msg.msg_type} {last_msg.side} {last_msg.price:.2f} x {last_msg.qty}" if last_msg else "INIT",
            "note": last_msg.note if last_msg else "",
            "best_bid": cur_bp,
            "best_ask": cur_ap,
            "best_bid_qty": cur_bq,
            "best_ask_qty": cur_aq,
            "spread_pts": round(spread, 2) if spread is not None else None,
            "mid_price": round(mid, 4) if mid is not None else None,
            "vwmp": round(vwmp, 4) if vwmp is not None else None,
            "vwmp_skew_pts": round(skew, 4) if skew is not None else None,
            "obi_l1": round(self.compute_obi(1), 4),
            "obi_l5": round(self.compute_obi(5), 4),
            "obi_l20": round(self.compute_obi(20), 4),
            "ofi_simple_l1": ofi_simple_l1,
            "ofi_simple_l5": ofi_simple_l5,
            "ofi_cks_l1": ofi_cks_l1,
            "cum_ofi_cks_l1": self.cum_ofi_cks_l1,
            "depth_ratio_l5": round(cur_t5_bq / cur_t5_aq, 3) if cur_t5_aq > 0 else None,
            "bids_l20": self.top_levels("B", 20),
            "asks_l20": self.top_levels("A", 20),
            "alerts_count": len(self.absorption_alerts),
        }


class BrokerWebSocketAdapter:
    """Adapter interface for plugging in live L2 / TBT broker WebSocket feeds later.

    Supported broker integration pattern (Kite Connect, DhanHQ, Upstox, Fyers):
      1. Authenticate using your API key / access token (not stored in this repo).
      2. Forward L2 depth snapshots to `SyntheticSpotOrderBook.aggregate_l2_books(...)`.
      3. Forward TBT N/M/X/T messages to `TBTLimitOrderBook.process(TBTMessage(...))`.
    """

    def on_l2_snapshot(self, symbol: str, bids: list[tuple[float, int, int]], asks: list[tuple[float, int, int]]) -> StockL2Book:
        return StockL2Book(
            symbol=symbol,
            bids=[DepthLevel(price=p, qty=q, orders=n) for p, q, n in bids],
            asks=[DepthLevel(price=p, qty=q, orders=n) for p, q, n in asks],
        )

    def on_tbt_message(self, lob: TBTLimitOrderBook, msg: TBTMessage) -> dict[str, Any]:
        return lob.process(msg)
