#!/usr/bin/env python3
"""Publish explicit freshness and entry-lock metadata for the isolated paper account."""
import argparse
import csv
import json
import math
from datetime import datetime, timezone
from pathlib import Path


def _as_datetime(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        numeric = float(raw)
        if math.isfinite(numeric):
            return datetime.fromtimestamp(numeric, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value):
    parsed = _as_datetime(value)
    return parsed.isoformat(timespec="seconds").replace("+00:00", "Z") if parsed else None


def _age_seconds(value, now):
    parsed = _as_datetime(value)
    return round((now - parsed).total_seconds(), 1) if parsed else None


def _latest_csv_timestamp(path, require_mint=False):
    path = Path(path)
    latest = None
    count = 0
    if not path.is_file():
        return None, count
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if require_mint and not row.get("mint"):
                continue
            stamp = _as_datetime(row.get("timestamp"))
            if stamp is None:
                continue
            count += 1
            if latest is None or stamp > latest:
                latest = stamp
    return (latest.isoformat(timespec="seconds").replace("+00:00", "Z") if latest else None), count


def _latest_path_timestamp(path):
    path = Path(path)
    latest = None
    count = 0
    if not path.is_file():
        return None, count
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            count += 1
            value = next((
                record.get(key) for key in ("observation_end_timestamp", "timestamp", "entry_timestamp")
                if record.get(key) is not None
            ), None)
            stamp = _as_datetime(value)
            if stamp is not None and (latest is None or stamp > latest):
                latest = stamp
    return (latest.isoformat(timespec="seconds").replace("+00:00", "Z") if latest else None), count


def build_freshness(state, trades_path, shadow_observations_path, shadow_paths_path, now=None):
    """Return independently timestamped paper-ledger and research-data freshness."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    last_trade, trade_count = _latest_csv_timestamp(trades_path, require_mint=True)
    last_shadow, shadow_count = _latest_csv_timestamp(shadow_observations_path)
    last_path, path_count = _latest_path_timestamp(shadow_paths_path)
    scan = state.get("paper_scan_diagnostics") if isinstance(state, dict) else {}
    scan = scan if isinstance(scan, dict) else {}
    strategy = state.get("strategy") if isinstance(state, dict) else {}
    strategy = strategy if isinstance(strategy, dict) else {}
    risk = state.get("risk_control") if isinstance(state, dict) else {}
    risk = risk if isinstance(risk, dict) else {}
    validation = str(strategy.get("validation_status") or "")
    lock_reasons = []
    if risk.get("status") == "halted":
        lock_reasons.append("risk_halted")
    if validation and validation != "validated":
        lock_reasons.append("strategy_not_validated:" + validation)
    last_cycle = _iso(state.get("last_run")) if isinstance(state, dict) else None
    last_monitor = _iso(state.get("last_position_monitor")) if isinstance(state, dict) else None
    last_scan = _iso(scan.get("timestamp"))
    return {
        "generated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "last_cycle_at": last_cycle,
        "last_position_monitor_at": last_monitor,
        "last_paper_scan_at": last_scan,
        "last_paper_trade_at": last_trade,
        "last_shadow_observation_at": last_shadow,
        "last_shadow_path_at": last_path,
        "paper_trade_count": trade_count,
        "shadow_observation_count": shadow_count,
        "shadow_path_count": path_count,
        "paper_cycle_age_seconds": _age_seconds(last_cycle, now),
        "position_monitor_age_seconds": _age_seconds(last_monitor, now),
        "paper_scan_age_seconds": _age_seconds(last_scan, now),
        "paper_trade_age_seconds": _age_seconds(last_trade, now),
        "shadow_observation_age_seconds": _age_seconds(last_shadow, now),
        "shadow_path_age_seconds": _age_seconds(last_path, now),
        "strategy_validation_status": validation or "unknown",
        "entry_lock_reason": ";".join(lock_reasons),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default="paper_account/state.json")
    parser.add_argument("--trades", default="paper_account/trades_log.csv")
    parser.add_argument("--shadow-observations", default="paper_account/shadow_observations.csv")
    parser.add_argument("--shadow-paths", default="paper_account/shadow_price_paths.jsonl")
    args = parser.parse_args()
    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    freshness = build_freshness(state, args.trades, args.shadow_observations, args.shadow_paths)
    state["data_freshness"] = freshness
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(freshness, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
