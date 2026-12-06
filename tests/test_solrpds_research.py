import unittest

import solrpds_research


class SolRPDSResearchTests(unittest.TestCase):
    def test_aggregates_pool_liquidity_behavior_by_mint_without_creating_labels(self):
        rows = [
            {
                "LIQUIDITY_POOL_ADDRESS": "pool-a", "MINT": "mint-a",
                "TOTAL_ADDED_LIQUIDITY": "100", "TOTAL_REMOVED_LIQUIDITY": "80",
                "NUM_LIQUIDITY_ADDS": "4", "NUM_LIQUIDITY_REMOVES": "2",
                "ADD_TO_REMOVE_RATIO": "1.25", "FIRST_POOL_ACTIVITY_TIMESTAMP": "2024-01-01 00:00:00",
                "LAST_POOL_ACTIVITY_TIMESTAMP": "2024-01-02 00:00:00", "INACTIVITY_STATUS": "Inactive",
            },
            {
                "LIQUIDITY_POOL_ADDRESS": "pool-b", "MINT": "mint-a",
                "TOTAL_ADDED_LIQUIDITY": "300", "TOTAL_REMOVED_LIQUIDITY": "30",
                "NUM_LIQUIDITY_ADDS": "6", "NUM_LIQUIDITY_REMOVES": "1",
                "ADD_TO_REMOVE_RATIO": "10", "FIRST_POOL_ACTIVITY_TIMESTAMP": "2024-01-03 00:00:00",
                "LAST_POOL_ACTIVITY_TIMESTAMP": "2024-01-04 00:00:00", "INACTIVITY_STATUS": "Active",
            },
            {
                "LIQUIDITY_POOL_ADDRESS": "pool-c", "MINT": "mint-b",
                "TOTAL_ADDED_LIQUIDITY": "50", "TOTAL_REMOVED_LIQUIDITY": "50",
                "NUM_LIQUIDITY_ADDS": "2", "NUM_LIQUIDITY_REMOVES": "2",
                "ADD_TO_REMOVE_RATIO": "1", "FIRST_POOL_ACTIVITY_TIMESTAMP": "2024-01-01 00:00:00",
                "LAST_POOL_ACTIVITY_TIMESTAMP": "2024-01-01 01:00:00", "INACTIVITY_STATUS": "Active",
            },
        ]

        features = solrpds_research.aggregate_rows(rows)
        mint_a = features["mint-a"]
        self.assertEqual(mint_a["pool_count"], 2)
        self.assertEqual(mint_a["liquidity_added_token_units"], 400.0)
        self.assertEqual(mint_a["liquidity_removed_token_units"], 110.0)
        self.assertAlmostEqual(mint_a["removed_to_added_ratio"], 0.275)
        self.assertEqual(mint_a["inactive_pool_share"], 0.5)
        self.assertIsNone(mint_a["label"])
        self.assertEqual(features["mint-b"]["pool_count"], 1)

    def test_ignores_invalid_rows_and_non_finite_amounts(self):
        rows = [
            {"MINT": "", "TOTAL_ADDED_LIQUIDITY": "10"},
            {"LIQUIDITY_POOL_ADDRESS": "pool-a", "MINT": "mint-a",
             "TOTAL_ADDED_LIQUIDITY": "NaN", "TOTAL_REMOVED_LIQUIDITY": "Infinity",
             "LAST_POOL_ACTIVITY_TIMESTAMP": "2024-01-01 00:00:00",
             "INACTIVITY_STATUS": "Unknown"},
        ]
        features = solrpds_research.aggregate_rows(rows)
        self.assertEqual(features["mint-a"]["liquidity_added_token_units"], 0.0)
        self.assertEqual(features["mint-a"]["liquidity_removed_token_units"], 0.0)
        self.assertIsNone(features["mint-a"]["inactive_pool_share"])


    def test_uses_latest_snapshot_for_each_pool_and_mint(self):
        rows = [
            {"LIQUIDITY_POOL_ADDRESS": "pool-a", "MINT": "mint-a",
             "TOTAL_ADDED_LIQUIDITY": "100", "TOTAL_REMOVED_LIQUIDITY": "10",
             "LAST_POOL_ACTIVITY_TIMESTAMP": "2024-01-01 00:00:00",
             "INACTIVITY_STATUS": "Inactive"},
            {"LIQUIDITY_POOL_ADDRESS": "pool-a", "MINT": "mint-a",
             "TOTAL_ADDED_LIQUIDITY": "200", "TOTAL_REMOVED_LIQUIDITY": "50",
             "LAST_POOL_ACTIVITY_TIMESTAMP": "2024-01-02 00:00:00",
             "INACTIVITY_STATUS": "Active"},
        ]
        features = solrpds_research.aggregate_rows(rows)
        self.assertEqual(features["mint-a"]["pool_count"], 1)
        self.assertEqual(features["mint-a"]["liquidity_added_token_units"], 200.0)
        self.assertEqual(features["mint-a"]["inactive_pool_share"], 0.0)

    def test_csv_parser_requires_expected_columns(self):
        with self.assertRaises(ValueError):
            solrpds_research.aggregate_csv_text("MINT,OTHER\\nmint-a,1\\n")


if __name__ == "__main__":
    unittest.main()
