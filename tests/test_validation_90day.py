import csv
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from validation_90day import build_report


class NinetyDayValidationReportTests(unittest.TestCase):
    def write_inputs(self, root, last_run="2026-12-04T09:59:00Z", observation_rows=None, paths=None):
        state = {
            "last_run": last_run,
            "equity": 965.0,
            "initial_equity": 1000.0,
            "trade_count": 2,
            "risk_control": {"status": "active", "drawdown_pct": 3.5},
            "strategy": {"validation_status": "no_validated_candidate"},
        }
        (root / "state.json").write_text(json.dumps(state), encoding="utf-8")
        with (root / "trades.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["timestamp", "mint", "pnl_usd"])
            writer.writeheader()
            writer.writerow({"timestamp": "2026-12-04T09:45:00Z", "mint": "mint-a", "pnl_usd": "1.25"})
            writer.writerow({"timestamp": "2026-12-03T08:00:00Z", "mint": "mint-b", "pnl_usd": "-0.50"})
        with (root / "observations.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["timestamp", "score", "pnl_pct", "reason"])
            writer.writeheader()
            for row in observation_rows or []:
                writer.writerow(row)
        (root / "paths.jsonl").write_text(
            "".join(json.dumps(item) + "\n" for item in (paths or [])),
            encoding="utf-8",
        )
        return root / "state.json", root / "trades.csv", root / "observations.csv", root / "paths.jsonl"

    def test_report_measures_fresh_heartbeat_and_real_ledger_without_authorizing_live_trading(self):
        with tempfile.TemporaryDirectory() as temp:
            files = self.write_inputs(Path(temp))
            report = build_report(*files, now=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(report["heartbeat"]["status"], "fresh")
        self.assertEqual(report["paper"]["ledger_rows"], 2)
        self.assertEqual(report["paper"]["trades_last_24h"], 1)
        self.assertAlmostEqual(report["paper"]["net_pnl_last_24h_usd"], 1.25)
        self.assertEqual(report["period"]["day_number"], 1)
        self.assertFalse(report["live_trading_authorized"])

    def test_stale_heartbeat_is_flagged_even_when_state_json_is_valid(self):
        with tempfile.TemporaryDirectory() as temp:
            files = self.write_inputs(Path(temp), last_run="2026-12-04T09:30:00Z")
            report = build_report(*files, now=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(report["heartbeat"]["status"], "stale")
        self.assertIn("heartbeat_stale", report["warnings"])

    def test_shadow_quote_gaps_are_counted_instead_of_calling_all_paths_usable(self):
        path = {
            "price_history": [
                {"timestamp": 1000, "price_usd": 1.0, "liquidity_usd": 1000},
                {"timestamp": 1030, "price_usd": 1.1, "liquidity_usd": 1000},
                {"timestamp": 1300, "price_usd": 1.2, "liquidity_usd": 1000},
            ]
        }
        with tempfile.TemporaryDirectory() as temp:
            files = self.write_inputs(Path(temp), paths=[path])
            report = build_report(*files, now=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(report["shadow"]["paths"], 1)
        self.assertEqual(report["shadow"]["paths_with_long_gaps"], 1)
        self.assertEqual(report["shadow"]["max_gap_seconds"], 270)

    def test_insufficient_learning_history_is_reported_as_not_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            files = self.write_inputs(Path(temp))
            report = build_report(*files, now=datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc))
        self.assertEqual(report["learning"]["validation_status"], "insufficient_history")
        self.assertEqual(report["learning"]["observations"], 0)
        self.assertFalse(report["live_trading_authorized"])


if __name__ == "__main__":
    unittest.main()
