#!/usr/bin/env python3
"""Read-only feature extraction for the public SolRPDS Solana liquidity dataset.

The dataset is historical research evidence, not a live feed and not a ground-truth
rug-pull label. This module deliberately emits features only; it never changes
scanner thresholds, creates trade signals, or submits transactions.
"""
import argparse
import csv
import io
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

DATASET_REPOSITORY = "maikaisogawa/SolRPDS"
DATASET_COMMIT = "79f20947fcac4ae878ce4e20b03d159a644622e6"
DATASET_FILES = {
    2021: "dataset/CSV/2021.csv",
    2022: "dataset/CSV/2022.csv",
    2023: "dataset/CSV/2023.csv",
    2024: "dataset/CSV/Jan_2024-Nov_2024.csv",
}
DATASET_CITATION = (
    "Alhaidari, A., Kalal, B., Palanisamy, B., Sural, S. "
    "SolRPDS: A Dataset for Analyzing Rug Pulls in Solana Decentralized Finance. "
    "ACM CODASPY, 2025, pp. 293-298."
)
DATASET_LICENSE = "CC BY 4.0"
REQUIRED_COLUMNS = {
    "LIQUIDITY_POOL_ADDRESS", "MINT", "TOTAL_ADDED_LIQUIDITY",
    "TOTAL_REMOVED_LIQUIDITY", "NUM_LIQUIDITY_ADDS",
    "NUM_LIQUIDITY_REMOVES", "LAST_POOL_ACTIVITY_TIMESTAMP",
    "FIRST_POOL_ACTIVITY_TIMESTAMP", "INACTIVITY_STATUS",
}


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return result if math.isfinite(result) and result >= 0 else 0.0


def _timestamp(value):
    if not value:
        return None
    raw = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def _row_key(row):
    mint = str(row.get("MINT") or "").strip()
    pool = str(row.get("LIQUIDITY_POOL_ADDRESS") or "").strip()
    if not mint or not pool:
        return None
    return pool, mint


def aggregate_rows(rows):
    """Aggregate latest pool snapshot per (pool, mint), then produce mint features."""
    latest_by_pool_mint = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = _row_key(row)
        if key is None:
            continue
        observed = _timestamp(row.get("LAST_POOL_ACTIVITY_TIMESTAMP"))
        previous = latest_by_pool_mint.get(key)
        previous_time = previous[0] if previous else None
        if previous is None or (observed is not None and (previous_time is None or observed >= previous_time)):
            latest_by_pool_mint[key] = (observed, row)

    grouped = defaultdict(list)
    for (pool, mint), (observed, row) in latest_by_pool_mint.items():
        grouped[mint].append((pool, observed, row))

    output = {}
    for mint, pools in grouped.items():
        added = sum(_number(row.get("TOTAL_ADDED_LIQUIDITY")) for _, _, row in pools)
        removed = sum(_number(row.get("TOTAL_REMOVED_LIQUIDITY")) for _, _, row in pools)
        adds = sum(_number(row.get("NUM_LIQUIDITY_ADDS")) for _, _, row in pools)
        removes = sum(_number(row.get("NUM_LIQUIDITY_REMOVES")) for _, _, row in pools)
        statuses = [str(row.get("INACTIVITY_STATUS") or "").strip().lower() for _, _, row in pools]
        known_statuses = [status for status in statuses if status in {"active", "inactive"}]
        first_times = [_timestamp(row.get("FIRST_POOL_ACTIVITY_TIMESTAMP")) for _, _, row in pools]
        last_times = [observed for _, observed, _ in pools if observed is not None]
        first_times = [value for value in first_times if value is not None]
        output[mint] = {
            "mint": mint,
            "pool_count": len(pools),
            "liquidity_added_token_units": round(added, 12),
            "liquidity_removed_token_units": round(removed, 12),
            "removed_to_added_ratio": round(removed / added, 8) if added > 0 else None,
            "liquidity_add_events": int(adds),
            "liquidity_remove_events": int(removes),
            "inactive_pool_count": statuses.count("inactive"),
            "known_status_pool_count": len(known_statuses),
            "inactive_pool_share": round(statuses.count("inactive") / len(known_statuses), 8) if known_statuses else None,
            "first_activity": min(first_times).isoformat() if first_times else None,
            "last_activity": max(last_times).isoformat() if last_times else None,
            "source": "solrpds",
            "source_repository": DATASET_REPOSITORY,
            "source_commit": DATASET_COMMIT,
            "license": DATASET_LICENSE,
            "citation": DATASET_CITATION,
            "research_only": True,
            "label": None,
        }
    return output


def aggregate_csv_text(csv_text):
    reader = csv.DictReader(io.StringIO(csv_text))
    columns = set(reader.fieldnames or [])
    missing = sorted(REQUIRED_COLUMNS - columns)
    if missing:
        raise ValueError("SolRPDS CSV is missing required columns: " + ", ".join(missing))
    return aggregate_rows(reader)


def download_year(year, cache_dir, session=None, refresh=False):
    if year not in DATASET_FILES:
        raise ValueError(f"Unsupported SolRPDS year: {year}")
    session = session or requests.Session()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    filename = Path(DATASET_FILES[year]).name
    cached = cache_dir / filename
    if cached.is_file() and not refresh and cached.stat().st_size:
        return cached
    url = f"https://raw.githubusercontent.com/{DATASET_REPOSITORY}/{DATASET_COMMIT}/{DATASET_FILES[year]}"
    response = session.get(url, timeout=60)
    response.raise_for_status()
    content = response.content
    if not content or not content.lstrip().startswith(b"LIQUIDITY_POOL_ADDRESS,"):
        raise ValueError(f"Unexpected or empty SolRPDS CSV for {year}")
    temporary = cached.with_suffix(cached.suffix + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(cached)
    return cached


def build_research_dataset(years=(2021, 2022, 2023, 2024), cache_dir=".cache/solrpds",
                           output_path="data/research/solrpds_features.jsonl",
                           session=None, refresh=False):
    merged_rows = {}
    source_files = []
    for year in years:
        path = download_year(int(year), cache_dir, session=session, refresh=refresh)
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = sorted(REQUIRED_COLUMNS - set(reader.fieldnames or []))
            if missing:
                raise ValueError(f"{path.name} is missing required columns: {', '.join(missing)}")
            for row in reader:
                key = _row_key(row)
                if key is None:
                    continue
                observed = _timestamp(row.get("LAST_POOL_ACTIVITY_TIMESTAMP"))
                previous = merged_rows.get(key)
                if previous is None or (observed is not None and
                                        (previous[0] is None or observed >= previous[0])):
                    merged_rows[key] = (observed, row)
        source_files.append(path.name)

    features = aggregate_rows(row for _, row in merged_rows.values())
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = {
        "record_type": "dataset_metadata",
        "dataset": DATASET_REPOSITORY,
        "dataset_commit": DATASET_COMMIT,
        "source_files": source_files,
        "license": DATASET_LICENSE,
        "citation": DATASET_CITATION,
        "mint_feature_count": len(features),
        "pool_mint_snapshot_count": len(merged_rows),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "research_only": True,
        "labels_created": False,
        "live_trading_authorized": False,
    }
    with output.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(metadata, sort_keys=True) + "\n")
        for mint in sorted(features):
            handle.write(json.dumps(features[mint], sort_keys=True) + "\n")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--years", nargs="+", type=int, default=[2021, 2022, 2023, 2024])
    parser.add_argument("--cache-dir", default=".cache/solrpds")
    parser.add_argument("--output", default="data/research/solrpds_features.jsonl")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    result = build_research_dataset(args.years, args.cache_dir, args.output, refresh=args.refresh)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
