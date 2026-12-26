import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from paper_freshness import build_freshness


class PaperFreshnessTests(unittest.TestCase):
    def test_reports_distinct_timestamps_and_explicit_entry_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trades = root / "trades.csv"
            trades.write_text(
                "timestamp,mint,pnl_usd\n"
                "2026-12-25T10:00:00Z,mint-a,0.2\n"
                "2026-12-25T11:00:00Z,mint-b,-0.1\n",
                encoding="utf-8",
            )
            shadow = root / "shadow.csv"
            shadow.write_text(
                "timestamp,mint,score\n"
                "2026-12-26T11:30:00Z,mint-c,70\n",
                encoding="utf-8",
            )
            paths = root / "paths.jsonl"
            paths.write_text(
                json.dumps({"mint": "mint-c", "entry_timestamp": 1798280000, "observation_end_timestamp": 1798280900}) + "\n",
                encoding="utf-8",
            )
            state = {
                "strategy": {"validation_status": "no_validated_candidate"},
                "risk_control": {"status": "active"},
                "paper_scan_diagnostics": {"timestamp": "2026-10-26T08:57:22Z"},
                "last_position_monitor": "2026-12-26T11:59:30Z",
            }
            now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
            result = build_freshness(state, trades, shadow, paths, now=now)

            self.assertEqual(result["last_paper_trade_at"], "2026-12-25T11:00:00Z")
            self.assertEqual(result["last_shadow_observation_at"], "2026-12-26T11:30:00Z")
            self.assertIsNotNone(result["last_shadow_path_at"])
            self.assertEqual(result["last_position_monitor_at"], "2026-12-26T11:59:30Z")
            self.assertEqual(result["position_monitor_age_seconds"], 30.0)
            self.assertEqual(result["paper_trade_count"], 2)
            self.assertEqual(result["shadow_observation_count"], 1)
            self.assertEqual(result["entry_lock_reason"], "strategy_not_validated:no_validated_candidate")
            self.assertGreater(result["paper_scan_age_seconds"], 60 * 24 * 3600)

    def test_missing_ledgers_are_reported_as_missing_not_as_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = build_freshness(
                {"strategy": {"validation_status": "validated"}, "risk_control": {"status": "active"}},
                root / "missing-trades.csv",
                root / "missing-shadow.csv",
                root / "missing-paths.jsonl",
                now=datetime(2026, 12, 26, tzinfo=timezone.utc),
            )
            self.assertIsNone(result["last_paper_trade_at"])
            self.assertIsNone(result["last_shadow_observation_at"])
            self.assertIsNone(result["last_shadow_path_at"])
            self.assertEqual(result["entry_lock_reason"], "")


if __name__ == "__main__":
    unittest.main()
