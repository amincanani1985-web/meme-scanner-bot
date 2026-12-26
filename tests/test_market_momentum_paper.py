import unittest
from unittest.mock import patch

from market_momentum_paper import (
    DEFAULT_CONFIG,
    EXPLORATORY_CONFIG,
    discover_mints,
    evaluate_candidate,
    new_account,
    open_paper_positions,
    SEARCH_TERMS,
    select_candidates,
    update_positions,
)


def pair(
    mint="mint-a",
    liquidity=25000,
    volume_h1=12000,
    m5=1.0,
    h1=8.0,
    buys=8,
    sells=4,
    age_seconds=3600,
    market_cap=200000,
    price=0.001,
):
    return {
        "chainId": "solana",
        "pairAddress": "pair-" + mint,
        "pairCreatedAt": 1_800_000_000_000 - age_seconds * 1000,
        "baseToken": {"address": mint, "symbol": mint.upper()[:8], "name": mint},
        "quoteToken": {"symbol": "SOL"},
        "priceUsd": str(price),
        "liquidity": {"usd": liquidity},
        "volume": {"h1": volume_h1},
        "marketCap": market_cap,
        "priceChange": {"m5": m5, "h1": h1},
        "txns": {"m5": {"buys": buys, "sells": sells}},
    }


class MarketMomentumPaperTests(unittest.TestCase):

    def test_discovery_interleaves_feeds_and_queries_all_search_terms(self):
        feeds = [
            [{"chainId": "solana", "tokenAddress": f"feed-{feed}-{i}"} for i in range(25)]
            for feed in range(4)
        ]
        searches = [
            {"pairs": [{
                "chainId": "solana",
                "baseToken": {"address": f"search-{i}"},
            }]}
            for i, _ in enumerate(SEARCH_TERMS)
        ]
        with patch("market_momentum_paper._request_json", side_effect=feeds + searches) as request:
            mints, diagnostics = discover_mints(object(), limit=90)
        self.assertTrue(all(f"search-{i}" in mints for i in range(len(SEARCH_TERMS))))
        self.assertEqual(len(mints), 70)
        self.assertEqual(len(diagnostics["feeds"]), 4)
        self.assertEqual(len(diagnostics["search"]), len(SEARCH_TERMS))
        self.assertEqual(request.call_count, 4 + len(SEARCH_TERMS))


    def test_strict_rank_floor_rejects_low_score_while_exploratory_profile_keeps_it_separate(self):
        now_ms = 1_800_000_000_000
        zect_like = pair(
            "zect-like",
            liquidity=26768,
            volume_h1=7561,
            m5=-2.51,
            h1=5.68,
            buys=8,
            sells=6,
            age_seconds=204753,
            market_cap=76155,
        )
        self.assertTrue(evaluate_candidate(zect_like, now_ms=now_ms)["eligible"])
        self.assertEqual(select_candidates([zect_like], now_ms=now_ms, config=DEFAULT_CONFIG), [])

        exploratory_only = pair(
            "exploratory-only",
            liquidity=12000,
            volume_h1=1800,
            m5=-2,
            h1=8,
            buys=5,
            sells=3,
            age_seconds=1000,
            market_cap=100000,
        )
        self.assertFalse(evaluate_candidate(exploratory_only, now_ms=now_ms)["eligible"])
        selected = select_candidates(
            [exploratory_only], now_ms=now_ms, config=EXPLORATORY_CONFIG
        )
        self.assertEqual([item["mint"] for item in selected], ["exploratory-only"])

    def test_candidate_requires_fresh_liquid_market_with_confirmed_buy_pressure(self):
        now_ms = 1_800_000_000_000
        result = evaluate_candidate(pair(), now_ms=now_ms)
        self.assertTrue(result["eligible"])
        self.assertGreaterEqual(result["score"], 0)
        self.assertEqual(result["mint"], "mint-a")

    def test_rejects_thin_new_overheated_and_sell_dominated_pairs(self):
        now_ms = 1_800_000_000_000
        cases = [
            (pair(liquidity=1000), "low_liquidity"),
            (pair(volume_h1=100), "low_volume_h1"),
            (pair(age_seconds=60), "pair_too_new"),
            (pair(buys=2, sells=10), "weak_buy_pressure"),
            (pair(m5=18), "overextended_m5"),
            (pair(h1=-4), "negative_h1"),
        ]
        for candidate, expected_reason in cases:
            with self.subTest(expected_reason=expected_reason):
                result = evaluate_candidate(candidate, now_ms=now_ms)
                self.assertFalse(result["eligible"])
                self.assertEqual(result["reason"], expected_reason)

    def test_selection_deduplicates_mints_and_ranks_qualified_pairs(self):
        now_ms = 1_800_000_000_000
        pairs = [
            pair("mint-low", liquidity=18000, volume_h1=6000, h1=2),
            pair("mint-high", liquidity=50000, volume_h1=40000, h1=12),
            pair("mint-high", liquidity=30000, volume_h1=20000, h1=8),
            pair("mint-bad", buys=1, sells=12),
        ]
        selected = select_candidates(
            pairs, now_ms=now_ms, max_candidates=3,
            config={**DEFAULT_CONFIG, "min_entry_score": 0.0},
        )
        self.assertEqual([item["mint"] for item in selected], ["mint-high", "mint-low"])

    def test_opens_independent_small_positions_with_entry_slippage_and_no_duplicates(self):
        now = 1_800_000_000.0
        account = new_account(initial_equity=1000)
        candidates = [
            evaluate_candidate(pair("mint-a"), now_ms=int(now * 1000)),
            evaluate_candidate(pair("mint-b"), now_ms=int(now * 1000)),
            evaluate_candidate(pair("mint-c"), now_ms=int(now * 1000)),
        ]
        opened = open_paper_positions(
            account, candidates, now=now, position_size_usd=5, max_positions=2
        )
        self.assertEqual(len(opened), 2)
        self.assertEqual(len(account["positions"]), 2)
        self.assertAlmostEqual(account["positions"]["mint-a"]["entry_price"], 0.001 * 1.015)
        self.assertAlmostEqual(account["positions"]["mint-a"]["units"], 5 / (0.001 * 1.015))
        self.assertLess(account["equity"], 1000)
        self.assertGreater(account["equity"], 999)

    def test_close_records_net_pnl_after_exit_slippage_and_fee_reserve(self):
        now = 1_800_000_000.0
        account = new_account(initial_equity=1000)
        candidate = evaluate_candidate(pair(), now_ms=int(now * 1000))
        open_paper_positions(account, [candidate], now=now, position_size_usd=5)
        closed = update_positions(
            account,
            {"mint-a": pair(price=0.0011)},
            now=now + 180,
            force_close=True,
        )
        self.assertEqual(len(closed), 1)
        trade = account["closed_trades"][0]
        self.assertEqual(trade["reason"], "probe_window_end")
        self.assertLess(trade["net_pnl_pct"], 0.0011 / 0.001015 * 100 - 100)
        self.assertAlmostEqual(account["equity"], 1000 + trade["net_pnl_usd"])
        self.assertEqual(account["positions"], {})

    def test_missing_price_does_not_fabricate_a_close_or_zero_return(self):
        now = 1_800_000_000.0
        account = new_account(initial_equity=1000)
        candidate = evaluate_candidate(pair(), now_ms=int(now * 1000))
        open_paper_positions(account, [candidate], now=now, position_size_usd=5)
        closed = update_positions(account, {}, now=now + 180, force_close=True)
        self.assertEqual(closed, [])
        self.assertEqual(len(account["positions"]), 1)
        self.assertEqual(account["closed_trades"], [])


if __name__ == "__main__":
    unittest.main()
