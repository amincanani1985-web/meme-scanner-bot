import unittest

from wallet_flow_research import analyze_wallet_flow


class WalletFlowResearchTests(unittest.TestCase):
    def test_ranks_mints_by_independent_buyer_flow_without_combining_quote_assets(self):
        state = {"wallets": {
            "buyer-a": {"normalized_swaps": [
                {"mint": "mint-good", "wallet": "buyer-a", "signature": "a1", "timestamp": 970,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
            ]},
            "buyer-b": {"normalized_swaps": [
                {"mint": "mint-good", "wallet": "buyer-b", "signature": "b1", "timestamp": 975,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
            ]},
            "buyer-c": {"normalized_swaps": [
                {"mint": "mint-good", "wallet": "buyer-c", "signature": "c1", "timestamp": 980,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
            ]},
            "seller-a": {"normalized_swaps": [
                {"mint": "mint-good", "wallet": "seller-a", "signature": "s1", "timestamp": 985,
                 "side": "sell", "quote_amount": 5, "quote_symbol": "USDC"},
            ]},
            "buyer-sol": {"normalized_swaps": [
                {"mint": "mint-good", "wallet": "buyer-sol", "signature": "sol1", "timestamp": 990,
                 "side": "buy", "quote_amount": 100, "quote_symbol": "SOL"},
            ]},
        }}
        report = analyze_wallet_flow(state, now=1000, window_seconds=300, min_buyers=3)
        row = report["candidates"][0]
        self.assertEqual(row["mint"], "mint-good")
        self.assertEqual(row["unique_buyers"], 3)
        self.assertEqual(row["dominant_quote_symbol"], "USDC")
        self.assertAlmostEqual(row["buy_sell_ratio"], 6.0)
        self.assertAlmostEqual(row["top_buyer_share"], 1 / 3, places=6)
        self.assertTrue(row["eligible_for_paper_review"])

    def test_rejects_one_wallet_wash_like_flow_and_deduplicates_signatures(self):
        state = {"wallets": {
            "wallet-a": {"normalized_swaps": [
                {"mint": "mint-x", "wallet": "wallet-a", "signature": "same", "timestamp": 990,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
                {"mint": "mint-x", "wallet": "wallet-a", "signature": "same", "timestamp": 990,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
            ]},
        }}
        report = analyze_wallet_flow(state, now=1000, window_seconds=300, min_buyers=3)
        self.assertEqual(report["candidates"][0]["unique_buyers"], 1)
        self.assertFalse(report["candidates"][0]["eligible_for_paper_review"])

    def test_ignores_stale_future_malformed_and_unsupported_quote_events(self):
        state = {"wallets": {
            "a": {"normalized_swaps": [
                {"mint": "stale", "wallet": "a", "signature": "old", "timestamp": 600,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
                {"mint": "future", "wallet": "a", "signature": "future", "timestamp": 1001,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "USDC"},
                {"mint": "bad", "wallet": "a", "signature": "bad", "timestamp": 990,
                 "side": "buy", "quote_amount": -1, "quote_symbol": "USDC"},
                {"mint": "unsupported", "wallet": "a", "signature": "u", "timestamp": 990,
                 "side": "buy", "quote_amount": 10, "quote_symbol": "UNKNOWN"},
            ]},
        }}
        report = analyze_wallet_flow(state, now=1000, window_seconds=300, min_buyers=1)
        self.assertEqual(report["events_accepted"], 0)
        self.assertEqual(report["candidates"], [])

    def test_does_not_call_low_volume_or_no_sell_denominator_a_valid_signal(self):
        state = {"wallets": {
            f"buyer-{i}": {"normalized_swaps": [
                {"mint": "mint-z", "wallet": f"buyer-{i}", "signature": f"b{i}", "timestamp": 990,
                 "side": "buy", "quote_amount": 0.01, "quote_symbol": "USDC"},
            ]} for i in range(3)
        }}
        report = analyze_wallet_flow(state, now=1000, window_seconds=300, min_buyers=3)
        row = report["candidates"][0]
        self.assertIsNone(row["buy_sell_ratio"])
        self.assertFalse(row["eligible_for_paper_review"])


if __name__ == "__main__":
    unittest.main()
