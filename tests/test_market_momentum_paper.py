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
        self.assertEqual(len(mints), 60 + len(SEARCH_TERMS))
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


class JupiterQuotePaperTests(unittest.TestCase):

    def test_parse_quote_requires_exact_mints_amounts_and_quote_only_response(self):
        from market_momentum_paper import parse_jupiter_quote
        payload = {
            "inputMint": "USDC",
            "outputMint": "TOKEN",
            "inAmount": "2000000",
            "outAmount": "500000",
            "otherAmountThreshold": "490000",
            "priceImpact": -0.7,
            "feeBps": 8,
            "signatureFeeLamports": 5000,
            "prioritizationFeeLamports": 0,
            "rentFeeLamports": 0,
            "transaction": None,
        }
        parsed = parse_jupiter_quote(payload, "USDC", "TOKEN", 2000000)
        self.assertEqual(parsed["out_amount"], 500000)
        self.assertEqual(parsed["min_out_amount"], 490000)
        self.assertEqual(parsed["price_impact_pct"], -0.7)
        self.assertEqual(parsed["signature_fee_lamports"], 5000)
        self.assertEqual(parsed["prioritization_fee_lamports"], 0)
        self.assertTrue(parsed["priority_fee_known"])
        with self.assertRaises(ValueError):
            parse_jupiter_quote({**payload, "transaction": "base64-tx"}, "USDC", "TOKEN", 2000000)
        with self.assertRaises(ValueError):
            parse_jupiter_quote({**payload, "inAmount": "1999999"}, "USDC", "TOKEN", 2000000)

    def test_quote_pnl_uses_minimum_entry_output_and_exit_threshold_not_fixed_slippage(self):
        from market_momentum_paper import calculate_quote_pnl, USDC_MINT
        entry = {
            "input_mint": USDC_MINT, "output_mint": "TOKEN",
            "in_amount": 2_000_000, "out_amount": 500_000,
            "min_out_amount": 490_000, "price_impact_pct": -0.2,
            "fee_bps": 8,
            "signature_fee_lamports": 5000,
            "prioritization_fee_lamports": 0,
            "rent_fee_lamports": 0,
        }
        exit_quote = {
            "input_mint": "TOKEN", "output_mint": USDC_MINT,
            "in_amount": 490_000, "out_amount": 2_100_000,
            "min_out_amount": 2_079_000, "price_impact_pct": -0.3,
            "fee_bps": 8,
            "signature_fee_lamports": 5000,
            "prioritization_fee_lamports": 0,
            "rent_fee_lamports": 0,
        }
        result = calculate_quote_pnl(entry, exit_quote, stable_decimals=6, sol_price_usd=100.0)
        self.assertEqual(result["token_amount_raw"], 490_000)
        self.assertAlmostEqual(result["expected_exit_usd"], 2.1)
        self.assertAlmostEqual(result["minimum_exit_usd"], 2.079)
        self.assertAlmostEqual(result["minimum_net_pnl_usd"], 0.078)
        self.assertEqual(result["network_fee_lamports"], 10_000)
        self.assertTrue(result["network_fee_complete"])
        self.assertAlmostEqual(result["network_fee_usd"], 0.001)
        with self.assertRaises(ValueError):
            calculate_quote_pnl(entry, {**exit_quote, "in_amount": 500_000})

    def test_jupiter_client_uses_keyless_quote_only_order_and_rate_limit(self):
        from market_momentum_paper import JupiterQuoteClient
        class Response:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {
                    "inputMint": "USDC", "outputMint": "TOKEN",
                    "inAmount": "2000000", "outAmount": "500000",
                    "otherAmountThreshold": "490000", "priceImpact": -0.1,
                    "feeBps": 5, "signatureFeeLamports": 5000,
                    "prioritizationFeeLamports": 0, "rentFeeLamports": 0,
                    "transaction": None,
                }
        class Session:
            def __init__(self): self.calls = []
            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return Response()
        clock = [0.0]
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        session = Session()
        client = JupiterQuoteClient(session, sleep=sleep, clock=lambda: clock[0], min_interval=2.0)
        client.quote("USDC", "TOKEN", 2_000_000)
        client.quote("USDC", "TOKEN", 2_000_000)
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0][1]["params"]["amount"], 2_000_000)
        self.assertNotIn("priorityFeeLamports", session.calls[0][1]["params"])
        self.assertNotIn("taker", session.calls[0][1]["params"])
        self.assertNotIn("x-api-key", session.calls[0][1]["headers"])
        self.assertGreaterEqual(sum(sleeps), 2.0)


    def test_quote_entry_rejects_excessive_price_impact_before_reserving_paper_cash(self):
        from market_momentum_paper import open_quote_paper_position, USDC_MINT
        class Quotes:
            sol_price_usd = 100.0
            def __init__(self): self.calls = []
            def quote(self, input_mint, output_mint, amount):
                self.calls.append((input_mint, output_mint, amount))
                return {
                    "input_mint": USDC_MINT, "output_mint": "TOKEN",
                    "in_amount": 2_000_000, "out_amount": 500_000,
                    "min_out_amount": 490_000, "price_impact_pct": -3.2,
                    "fee_bps": 10,
                    "signature_fee_lamports": 5000,
                    "prioritization_fee_lamports": 0,
                    "rent_fee_lamports": 0,
                }
        account = new_account()
        with self.assertRaisesRegex(ValueError, "entry_price_impact_exceeded"):
            open_quote_paper_position(
                account, {"mint": "TOKEN", "symbol": "T"}, Quotes(),
                now=1_800_000_000, position_size_usd=2,
            )
        self.assertEqual(account["cash"], 1000.0)
        self.assertEqual(account["positions"], {})

    def test_quote_entry_requires_profitable_enough_immediate_round_trip_cost(self):
        from market_momentum_paper import open_quote_paper_position, USDC_MINT
        class Quotes:
            sol_price_usd = 100.0
            def __init__(self): self.calls = 0
            def quote(self, input_mint, output_mint, amount):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "input_mint": USDC_MINT, "output_mint": "TOKEN",
                        "in_amount": 2_000_000, "out_amount": 500_000,
                        "min_out_amount": 490_000, "price_impact_pct": -0.5,
                        "fee_bps": 10,
                        "signature_fee_lamports": 5000,
                        "prioritization_fee_lamports": 0,
                        "rent_fee_lamports": 0,
                    }
                return {
                    "input_mint": "TOKEN", "output_mint": USDC_MINT,
                    "in_amount": 490_000, "out_amount": 1_940_000,
                    "min_out_amount": 1_940_000, "price_impact_pct": -0.6,
                    "fee_bps": 10,
                    "signature_fee_lamports": 5000,
                    "prioritization_fee_lamports": 0,
                    "rent_fee_lamports": 0,
                }
        account = new_account()
        client = Quotes()
        with self.assertRaisesRegex(ValueError, "round_trip_cost_exceeded"):
            open_quote_paper_position(
                account, {"mint": "TOKEN", "symbol": "T"}, client,
                now=1_800_000_000, position_size_usd=2,
            )
        self.assertEqual(client.calls, 2)
        self.assertEqual(account["cash"], 1000.0)
        self.assertEqual(account["positions"], {})


    def test_quote_entry_opens_only_after_both_entry_and_preflight_quotes_pass(self):
        from market_momentum_paper import open_quote_paper_position, USDC_MINT
        class Quotes:
            sol_price_usd = 100.0
            def __init__(self): self.calls = 0
            def quote(self, input_mint, output_mint, amount):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "input_mint": USDC_MINT, "output_mint": "TOKEN",
                        "in_amount": 2_000_000, "out_amount": 500_000,
                        "min_out_amount": 490_000, "price_impact_pct": -0.5,
                        "fee_bps": 10,
                    "signature_fee_lamports": 5000,
                    "prioritization_fee_lamports": 0,
                    "rent_fee_lamports": 0,
                    }
                return {
                    "input_mint": "TOKEN", "output_mint": USDC_MINT,
                    "in_amount": 490_000, "out_amount": 1_995_000,
                    "min_out_amount": 1_995_000, "price_impact_pct": -0.6,
                    "fee_bps": 10,
                    "signature_fee_lamports": 5000,
                    "prioritization_fee_lamports": 0,
                    "rent_fee_lamports": 0,
                }
        account = new_account()
        client = Quotes()
        position = open_quote_paper_position(
            account, {"mint": "TOKEN", "symbol": "T"}, client,
            now=1_800_000_000, position_size_usd=2,
        )
        self.assertEqual(client.calls, 2)
        self.assertEqual(position["token_amount_raw"], 490_000)
        self.assertAlmostEqual(position["preflight_round_trip"]["minimum_net_pnl_pct"], -0.30)
        self.assertEqual(account["cash"], 998.0)
        self.assertIn("TOKEN", account["positions"])


    def test_jupiter_token_discovery_uses_trending_traded_and_organic_feeds_keylessly(self):
        from market_momentum_paper import discover_jupiter_token_mints
        class Response:
            def __init__(self, data): self.data = data
            def raise_for_status(self): return None
            def json(self): return self.data
        class Session:
            def __init__(self): self.calls = []
            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                if url.endswith("/toptrending/5m"):
                    return Response([{"id": "mint-a", "organicScore": 82}])
                if url.endswith("/toptraded/1h"):
                    return Response([{"id": "mint-b", "organicScore": 76}, {"id": "mint-a", "organicScore": 83}])
                return Response([{"id": "mint-c", "organicScore": 91}])
        clock = [0.0]
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds
        session = Session()
        mints, metadata, diagnostics = discover_jupiter_token_mints(
            session, limit=10, sleep=sleep, clock=lambda: clock[0]
        )
        self.assertEqual(mints, ["mint-a", "mint-b", "mint-c"])
        self.assertEqual(metadata["mint-a"]["organicScore"], 83)
        self.assertEqual(len(diagnostics), 3)
        self.assertEqual(len(session.calls), 3)
        self.assertNotIn("x-api-key", session.calls[0][1]["headers"])
        self.assertGreaterEqual(sum(sleeps), 4.0)

    def test_candidate_rejects_jupiter_flagged_suspicious_token(self):
        now_ms = 1_800_000_000_000
        candidate = pair()
        candidate["jupiterToken"] = {"organicScore": 90, "audit": {"isSus": True}}
        result = evaluate_candidate(candidate, now_ms=now_ms)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "jupiter_flagged_suspicious")

    def test_candidate_score_uses_jupiter_organic_score_when_available(self):
        now_ms = 1_800_000_000_000
        low = evaluate_candidate(pair(), now_ms=now_ms)
        high_pair = pair()
        high_pair["jupiterToken"] = {"organicScore": 100, "isVerified": True, "audit": {}}
        high = evaluate_candidate(high_pair, now_ms=now_ms)
        self.assertGreater(high["score"], low["score"])
        self.assertEqual(high["organic_score"], 100)


    def test_candidate_rejects_tokenized_stocks_and_liquid_staking_tokens(self):
        now_ms = 1_800_000_000_000
        for tag in ("stocks", "lst"):
            with self.subTest(tag=tag):
                candidate = pair()
                candidate["jupiterToken"] = {"organicScore": 99, "tags": [tag], "audit": {}}
                result = evaluate_candidate(candidate, now_ms=now_ms)
                self.assertFalse(result["eligible"])
                self.assertEqual(result["reason"], "jupiter_non_meme_category")

    def test_quote_observation_history_is_preserved_for_exit_analysis(self):
        from market_momentum_paper import record_quote_observation
        position = {"entry_time": 1_800_000_000.0}
        quote = {"quoted_at": "2026-12-26T18:00:00+00:00", "price_impact_pct": -0.2}
        pnl = {"minimum_net_pnl_pct": 1.25, "expected_net_pnl_pct": 1.4}
        record = record_quote_observation(position, quote, pnl, observed_at=1_800_000_030.0)
        self.assertEqual(len(position["quote_observations"]), 1)
        self.assertEqual(record["minimum_net_pnl_pct"], 1.25)
        self.assertEqual(record["hold_seconds"], 30.0)


    def test_quote_take_profit_closes_only_after_net_quote_crosses_target(self):
        from market_momentum_paper import quote_exit_reason
        config = {
            "take_profit_pct": 0.10,
            "stop_loss_pct": 6.0,
            "take_profit_arm_pct": 8.0,
            "trailing_stop_pct": 4.0,
            "max_hold_seconds": 180.0,
        }
        position = {"entry_time": 100.0, "peak_minimum_pnl_pct": 0.12}
        self.assertEqual(
            quote_exit_reason(position, {"minimum_net_pnl_pct": 0.11}, 150.0, config),
            "quote_based_take_profit",
        )
        self.assertIsNone(
            quote_exit_reason(position, {"minimum_net_pnl_pct": 0.05}, 150.0, config)
        )

    def test_quote_entry_rejects_round_trip_cost_above_half_percent_limit(self):
        from market_momentum_paper import open_quote_paper_position, USDC_MINT
        class Quotes:
            sol_price_usd = 100.0
            def __init__(self): self.calls = 0
            def quote(self, input_mint, output_mint, amount):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "input_mint": USDC_MINT, "output_mint": "TOKEN",
                        "in_amount": 2_000_000, "out_amount": 500_000,
                        "min_out_amount": 490_000, "price_impact_pct": -0.5,
                        "fee_bps": 10,
                    "signature_fee_lamports": 5000,
                    "prioritization_fee_lamports": 0,
                    "rent_fee_lamports": 0,
                    }
                return {
                    "input_mint": "TOKEN", "output_mint": USDC_MINT,
                    "in_amount": 490_000, "out_amount": 1_982_000,
                    "min_out_amount": 1_982_000, "price_impact_pct": -0.6,
                    "fee_bps": 10,
                    "signature_fee_lamports": 5000,
                    "prioritization_fee_lamports": 0,
                    "rent_fee_lamports": 0,
                }
        account = new_account()
        with self.assertRaisesRegex(ValueError, "round_trip_cost_exceeded"):
            open_quote_paper_position(
                account, {"mint": "TOKEN", "symbol": "T"}, Quotes(),
                now=1_800_000_000, position_size_usd=2,
            )
        self.assertEqual(account["cash"], 1000.0)


    def test_quote_stop_loss_uses_four_percent_net_threshold(self):
        from market_momentum_paper import quote_exit_reason
        config = {
            "take_profit_pct": 0.10,
            "stop_loss_pct": 4.0,
            "take_profit_arm_pct": 8.0,
            "trailing_stop_pct": 4.0,
            "max_hold_seconds": 180.0,
        }
        position = {"entry_time": 100.0, "peak_minimum_pnl_pct": -3.8}
        self.assertEqual(
            quote_exit_reason(position, {"minimum_net_pnl_pct": -4.2}, 150.0, config),
            "quote_based_stop_loss",
        )
        self.assertIsNone(
            quote_exit_reason(position, {"minimum_net_pnl_pct": -3.8}, 150.0, config)
        )


    def test_jupiter_sol_price_lookup_uses_keyless_token_search(self):
        from market_momentum_paper import fetch_jupiter_sol_price
        class Response:
            def raise_for_status(self): return None
            def json(self):
                return [{"id": "So11111111111111111111111111111111111111112", "usdPrice": 142.5}]
        class Session:
            def __init__(self): self.calls = []
            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return Response()
        clock = [0.0]
        session = Session()
        price = fetch_jupiter_sol_price(
            session, sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
            clock=lambda: clock[0],
        )
        self.assertEqual(price, 142.5)
        self.assertIn("/search?query=So111", session.calls[0][0])
        self.assertNotIn("x-api-key", session.calls[0][1]["headers"])


    def test_quote_pnl_helper_passes_live_sol_price_into_fee_calculation(self):
        from types import SimpleNamespace
        from market_momentum_paper import calculate_quote_pnl_for_client, USDC_MINT
        entry = {
            "input_mint": USDC_MINT, "output_mint": "TOKEN",
            "in_amount": 2_000_000, "out_amount": 500_000, "min_out_amount": 490_000,
            "signature_fee_lamports": 5000, "prioritization_fee_lamports": 0,
        }
        exit_quote = {
            "input_mint": "TOKEN", "output_mint": USDC_MINT,
            "in_amount": 490_000, "out_amount": 2_010_000, "min_out_amount": 2_010_000,
            "signature_fee_lamports": 5000, "prioritization_fee_lamports": 0,
        }
        result = calculate_quote_pnl_for_client(
            entry, exit_quote, SimpleNamespace(sol_price_usd=100.0)
        )
        self.assertAlmostEqual(result["network_fee_usd"], 0.001)


    def test_candidate_rejects_stablecoins_from_meme_scanner(self):
        now_ms = 1_800_000_000_000
        candidate = pair()
        candidate["jupiterToken"] = {"organicScore": 99, "tags": ["stable", "verified"], "audit": {}}
        result = evaluate_candidate(candidate, now_ms=now_ms)
        self.assertFalse(result["eligible"])
        self.assertEqual(result["reason"], "jupiter_non_meme_category")


if __name__ == "__main__":
    unittest.main()
