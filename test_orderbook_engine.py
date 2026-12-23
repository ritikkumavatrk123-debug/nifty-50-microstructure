"""Unit tests verifying exact math in orderbook_engine.py."""

from __future__ import annotations

import math

import pytest

from orderbook_engine import (
    ConstituentParams,
    DepthLevel,
    StockL2Book,
    SyntheticSpotOrderBook,
    TBTLimitOrderBook,
    TBTMessage,
)


def test_spot_sensitivity_and_divisor_identity() -> None:
    # Two-stock toy index summing to 100%, Spot = 25000
    c1 = ConstituentParams(
        symbol="A", company_name="A", industry="Tech", rank=1,
        last_price=1000.0, weight_pct=60.0, shares_outstanding=100,
        iwf_yf=0.5, implied_iwf=0.5, full_mcap_cr=1000.0,
        ff_mcap_yf_cr=500.0, ff_mcap_nse_est_cr=500.0,
        pts_per_rs1=(0.60 * 25000.0) / 1000.0,  # 15.0 pts per Rs 1
        pts_per_1pct=0.60 * 25000.0 * 0.01,     # 150.0 pts per 1%
        rs_move_for_1pt=1000.0 / 15000.0,
    )
    c2 = ConstituentParams(
        symbol="B", company_name="B", industry="Bank", rank=2,
        last_price=500.0, weight_pct=40.0, shares_outstanding=100,
        iwf_yf=0.5, implied_iwf=0.5, full_mcap_cr=1000.0,
        ff_mcap_yf_cr=500.0, ff_mcap_nse_est_cr=500.0,
        pts_per_rs1=(0.40 * 25000.0) / 500.0,   # 20.0 pts per Rs 1
        pts_per_1pct=0.40 * 25000.0 * 0.01,     # 100.0 pts per 1%
        rs_move_for_1pt=500.0 / 10000.0,
    )
    syn = SyntheticSpotOrderBook(spot_price=25000.0, constituents=[c1, c2], divisor_cr=1.0)

    # Stock A rises +Rs 10 (+1%) -> +150 pts; Stock B drops -Rs 5 (-1%) -> -100 pts; net +50 pts
    assert math.isclose(syn.delta_nifty_for_stock("A", 10.0), 150.0)
    assert math.isclose(syn.delta_nifty_for_stock("B", -5.0), -100.0)
    assert math.isclose(syn.compute_index_from_prices({"A": 1010.0, "B": 495.0}), 25050.0)

    # Synthetic L2 spread check
    agg = syn.aggregate_l2_books(
        {
            "A": StockL2Book("A", [DepthLevel(999.0, 100)], [DepthLevel(1001.0, 100)]),
            "B": StockL2Book("B", [DepthLevel(499.5, 200)], [DepthLevel(500.5, 200)]),
        },
        bucket_size_pts=5.0,
    )
    # Syn Bid = 25000 + (-1*15) + (-0.5*20) = 24975.0
    # Syn Ask = 25000 + (+1*15) + (+0.5*20) = 25025.0
    assert math.isclose(agg["synthetic_best_bid"], 24975.0)
    assert math.isclose(agg["synthetic_best_ask"], 25025.0)
    assert math.isclose(agg["synthetic_spread_pts"], 50.0)


def test_tbt_obi_vwmp_ofi_and_cancel_eviction() -> None:
    lob = TBTLimitOrderBook(symbol="NIFTYFUT", lot_size=65)
    lob.process(TBTMessage(1, 1000, "N", "B", 25515.0, 300, "b1"))
    snap = lob.process(TBTMessage(2, 1001, "N", "A", 25517.0, 100, "a1"))

    # OBI = (300 - 100) / (300 + 100) = +0.5
    assert math.isclose(snap["obi_l1"], 0.5)
    # VWMP = (25515 * 100 + 25517 * 300) / 400 = 25516.5 (skewed toward ask!)
    assert math.isclose(snap["mid_price"], 25516.0)
    assert math.isclose(snap["vwmp"], 25516.5)
    assert math.isclose(snap["vwmp_skew_pts"], 0.5)

    # Modify b1 quantity 300 -> 500
    snap2 = lob.process(TBTMessage(3, 1002, "M", "B", 25515.0, 500, "b1"))
    assert snap2["ofi_simple_l1"] == 200
    assert snap2["ofi_cks_l1"] == 200

    # New higher bid improves best bid price to 25516.0 with qty 130
    snap3 = lob.process(TBTMessage(4, 1003, "N", "B", 25516.0, 130, "b2"))
    # Simple OFI sees -370 (500 -> 130), whereas CKS sees +130 (bid price improved!)
    assert snap3["ofi_simple_l1"] == -370
    assert snap3["ofi_cks_l1"] == 130

    # Cancel b2 -> level 25516.0 must be evicted cleanly
    snap4 = lob.process(TBTMessage(5, 1004, "X", "B", 25516.0, 0, "b2"))
    assert snap4["best_bid"] == 25515.0
    assert 25516.0 not in lob.bids
    assert snap4["ofi_cks_l1"] == -130


def test_tbt_market_impact_sweep() -> None:
    lob = TBTLimitOrderBook(symbol="NIFTYFUT", lot_size=65)
    lob.process(TBTMessage(1, 1, "N", "B", 25515.0, 260, "b1"))
    lob.process(TBTMessage(2, 2, "N", "A", 25517.0, 65, "a1"))
    lob.process(TBTMessage(3, 3, "N", "A", 25519.0, 130, "a2"))

    # Mid = 25516.0. Buy 195 qty (3 lots): 65 @ 25517 + 130 @ 25519
    res = lob.compute_market_impact(target_qty=195, side="BUY")
    expected_vwap = (65 * 25517.0 + 130 * 25519.0) / 195.0
    expected_impact = ((expected_vwap - 25516.0) / 25516.0) * 100.0
    assert res["levels_swept"] == 2
    assert res["unfilled_qty"] == 0
    assert math.isclose(res["exec_vwap"], expected_vwap, rel_tol=1e-7)
    assert math.isclose(res["impact_pct"], expected_impact, abs_tol=1e-4)


def test_tbt_iceberg_absorption_detector() -> None:
    lob = TBTLimitOrderBook(symbol="NIFTYFUT", lot_size=65, iceberg_ratio_threshold=1.0)
    lob.process(TBTMessage(1, 100, "N", "B", 25515.0, 130, "ice1"))
    lob.process(TBTMessage(2, 101, "N", "A", 25517.0, 130, "a1"))

    # First trade consumes 100 (below peak 130) -> no alert
    lob.process(TBTMessage(3, 102, "T", "B", 25515.0, 100, "ice1"))
    assert len(lob.absorption_alerts) == 0

    # Iceberg reloads to 130 displayed, then trades another 100 (cum_traded = 200 > 130) while surviving!
    lob.process(TBTMessage(4, 103, "M", "B", 25515.0, 130, "ice1"))
    lob.process(TBTMessage(5, 104, "T", "B", 25515.0, 100, "ice1"))
    assert len(lob.absorption_alerts) == 1
    alert = lob.absorption_alerts[0]
    assert alert["price"] == 25515.0
    assert alert["cum_traded_qty"] == 200
    assert alert["peak_displayed_qty"] == 130
    assert math.isclose(alert["absorption_ratio"], round(200 / 130, 2))
