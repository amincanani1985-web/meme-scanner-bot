#!/usr/bin/env python3
"""Read-only wallet-flow ranking for Solana meme-token paper research.

This is a descriptive flow screen, not a price predictor or trade authorization.
It only analyzes already-observed normalized swaps; it never fetches, signs, or
submits transactions. Quote assets are never added together because SOL and
stablecoin amounts are not directly comparable without timestamped FX prices.
"""
import argparse
import json
import math
import time
from collections import defaultdict
from pathlib import Path

VALID_QUOTES = {"SOL", "USDC", "USDT"}
DEFAULT_WINDOW_SECONDS = 300.0
MIN_DOMINANT_QUOTE_VOLUME = 25.0
MIN_BUY_SELL_RATIO = 1.5
MAX_TOP_BUYER_SHARE = 0.50


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def analyze_wallet_flow(state, now=None, window_seconds=DEFAULT_WINDOW_SECONDS,
                        min_buyers=3, min_quote_volume=MIN_DOMINANT_QUOTE_VOLUME):
    """Summarize fresh independent wallet buys by mint, conservatively.

    One event per (wallet, signature) is counted. Metrics are computed separately
    per quote symbol. A mint is eligible only when it has multiple buyers,
    meaningful observed quote volume, both buy and sell flow, a positive
    buy/sell imbalance, and no single buyer dominates the buy volume.
    """
    now = float(time.time() if now is None else now)
    window = max(0.0, float(window_seconds))
    min_buyers = max(1, int(min_buyers))
    min_volume = max(0.0, float(min_quote_volume))
    wallets = state.get("wallets", {}) if isinstance(state, dict) else {}
    if not isinstance(wallets, dict):
        wallets = {}

    events_by_mint = defaultdict(list)
    seen = set()
    accepted = 0
    rejected = 0
    for owner, record in wallets.items():
        if not isinstance(record, dict):
            continue
        swaps = record.get("normalized_swaps", [])
        if not isinstance(swaps, list):
            continue
        for raw in swaps:
            if not isinstance(raw, dict):
                rejected += 1
                continue
            wallet = str(raw.get("wallet") or owner or "").strip()
            mint = str(raw.get("mint") or "").strip()
            signature = str(raw.get("signature") or "").strip()
            timestamp = _finite(raw.get("timestamp"))
            amount = _finite(raw.get("quote_amount"))
            side = raw.get("side")
            quote = str(raw.get("quote_symbol") or "").upper()
            if (not wallet or not mint or not signature or timestamp is None
                    or timestamp <= 0 or amount is None or amount <= 0
                    or side not in {"buy", "sell"} or quote not in VALID_QUOTES):
                rejected += 1
                continue
            age = now - timestamp
            if age < 0 or age > window:
                continue
            key = (wallet, signature)
            if key in seen:
                continue
            seen.add(key)
            events_by_mint[mint].append({
                "wallet": wallet, "timestamp": timestamp, "amount": amount,
                "side": side, "quote": quote,
            })
            accepted += 1

    candidates = []
    for mint, events in events_by_mint.items():
        by_quote = defaultdict(list)
        for event in events:
            by_quote[event["quote"]].append(event)
        # Prefer the quote denomination with the most independent observations;
        # tie-break on its own volume. Never sum unlike assets.
        quote = max(
            by_quote,
            key=lambda symbol: (
                len(by_quote[symbol]),
                sum(e["amount"] for e in by_quote[symbol]),
                symbol,
            ),
        )
        chosen = by_quote[quote]
        buys = [e for e in chosen if e["side"] == "buy"]
        sells = [e for e in chosen if e["side"] == "sell"]
        buy_volume = sum(e["amount"] for e in buys)
        sell_volume = sum(e["amount"] for e in sells)
        buyer_volume = defaultdict(float)
        for event in buys:
            buyer_volume[event["wallet"]] += event["amount"]
        unique_buyers = len(buyer_volume)
        unique_sellers = len({e["wallet"] for e in sells})
        ratio = buy_volume / sell_volume if sell_volume > 0 else None
        top_share = max(buyer_volume.values()) / buy_volume if buy_volume > 0 else None
        latest = max(e["timestamp"] for e in chosen)
        age = max(0.0, now - latest)
        eligible = bool(
            unique_buyers >= min_buyers
            and buy_volume >= min_volume
            and sell_volume > 0
            and ratio is not None and ratio >= MIN_BUY_SELL_RATIO
            and top_share is not None and top_share <= MAX_TOP_BUYER_SHARE
            and age <= window
        )
        # A transparent ranking heuristic, not a probability or expected return.
        breadth = min(1.0, unique_buyers / max(min_buyers * 2, 1))
        pressure = min(1.0, max(0.0, ((ratio or 0.0) - 1.0) / 2.0))
        distribution = 0.0 if top_share is None else max(0.0, 1.0 - top_share)
        freshness = max(0.0, 1.0 - age / max(window, 1.0))
        flow_score = round(100.0 * (
            0.35 * breadth + 0.30 * pressure + 0.20 * distribution + 0.15 * freshness
        ), 2)
        candidates.append({
            "mint": mint,
            "dominant_quote_symbol": quote,
            "events": len(chosen),
            "unique_buyers": unique_buyers,
            "unique_sellers": unique_sellers,
            "buy_volume_quote": round(buy_volume, 8),
            "sell_volume_quote": round(sell_volume, 8),
            "buy_sell_ratio": round(ratio, 6) if ratio is not None else None,
            "top_buyer_share": round(top_share, 6) if top_share is not None else None,
            "latest_buy_age_seconds": round(age, 3),
            "flow_score": flow_score,
            "eligible_for_paper_review": eligible,
            "eligibility_reason": (
                "flow_screen_passed" if eligible else "insufficient_or_concentrated_flow"
            ),
        })

    candidates.sort(
        key=lambda row: (
            row["eligible_for_paper_review"],
            row["flow_score"],
            row["unique_buyers"],
        ),
        reverse=True,
    )
    return {
        "schema_version": 1,
        "research_only": True,
        "live_trading_authorized": False,
        "window_seconds": window,
        "min_buyers": min_buyers,
        "min_dominant_quote_volume": min_volume,
        "events_accepted": accepted,
        "events_rejected": rejected,
        "candidates": candidates,
        "warning": (
            "Flow score is descriptive, not a probability or price forecast. "
            "Tracked-wallet coverage may be incomplete; passing is not a buy signal."
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="whale_copy_state.json")
    parser.add_argument("--output", default="-")
    parser.add_argument("--window-seconds", type=float, default=DEFAULT_WINDOW_SECONDS)
    parser.add_argument("--min-buyers", type=int, default=3)
    parser.add_argument("--min-quote-volume", type=float, default=MIN_DOMINANT_QUOTE_VOLUME)
    args = parser.parse_args()
    try:
        state = json.loads(Path(args.input).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        parser.error(f"cannot read input state: {exc}")
    report = analyze_wallet_flow(
        state, window_seconds=args.window_seconds,
        min_buyers=args.min_buyers, min_quote_volume=args.min_quote_volume,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\\n"
    if args.output == "-":
        print(rendered, end="")
    else:
        Path(args.output).write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
