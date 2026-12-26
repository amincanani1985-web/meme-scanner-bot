#!/usr/bin/env python3
"""Independent, zero-cost Solana market-momentum paper-trading pilot.

Uses public DexScreener and keyless Jupiter market data. It never signs
transactions, requests wallet permissions, or submits real orders. Its ledger is separate
from the historical paper account and does not alter the production entry lock.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

API = "https://api.dexscreener.com"
JUPITER_TOKENS_API = "https://api.jup.ag/tokens/v2"
JUPITER_TOKEN_FEEDS = ("/toptrending/5m", "/toptraded/1h", "/toporganicscore/5m")
DISCOVERY_FEEDS = (
    "/token-boosts/latest/v1",
    "/token-boosts/top/v1",
    "/token-profiles/latest/v1",
    "/token-profiles/recent-updates/v1",
)
SEARCH_TERMS = (
    "2027", "Pyon", "ZOGE", "Imagine", "USELESS", "TAPP",
    "BONK", "WIF", "POPCAT", "PONKE", "PUMP", "PEPE", "DOG",
    "CAT", "AI", "TRUMP", "GOAT", "FROG", "INU", "MOON",
    "DEGEN", "CHAD", "BASED", "ELON", "JUP", "RAY",
)
DEFAULT_CONFIG = {
    "min_liquidity_usd": 15000.0,
    "min_volume_h1_usd": 2500.0,
    "min_entry_score": 45.0,
    "min_pair_age_seconds": 900.0,
    "min_liquidity_mcap_ratio": 0.05,
    "min_m5_buys": 3,
    "min_m5_sells": 2,
    "min_buy_sell_ratio": 1.25,
    "min_m5_change_pct": -3.0,
    "max_m5_change_pct": 6.0,
    "min_h1_change_pct": 0.5,
    "max_h1_change_pct": 30.0,
    "entry_slippage_bps": 150.0,
    "exit_slippage_bps": 200.0,
    "fee_reserve_pct": 1.0,
    "stop_loss_pct": 6.0,
    "take_profit_arm_pct": 8.0,
    "trailing_stop_pct": 4.0,
    "max_hold_seconds": 180.0,
}
EXPLORATORY_CONFIG = {
    **DEFAULT_CONFIG,
    "min_liquidity_usd": 10000.0,
    "min_volume_h1_usd": 1000.0,
    "min_pair_age_seconds": 600.0,
    "min_liquidity_mcap_ratio": 0.03,
    "min_m5_buys": 2,
    "min_m5_sells": 1,
    "min_buy_sell_ratio": 1.0,
    "min_m5_change_pct": -5.0,
    "max_m5_change_pct": 8.0,
    "min_h1_change_pct": 0.0,
    "max_h1_change_pct": 40.0,
    "min_entry_score": 30.0,
}


def _number(value: Any, default: float | None = None) -> float | None:
    if isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat()



JUPITER_ORDER_API = "https://api.jup.ag/swap/v2/order"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_MINT = "So11111111111111111111111111111111111111112"
BASE_SIGNATURE_FEE_LAMPORTS = 5000
USDC_DECIMALS = 6
MAX_ENTRY_PRICE_IMPACT_PCT = 1.5
MAX_PREFLIGHT_ROUND_TRIP_LOSS_PCT = 0.5
QUOTE_STOP_LOSS_PCT = 4.0
QUOTE_TAKE_PROFIT_PCT = 0.10
JUPITER_DISALLOWED_TAGS = {"stocks", "lst", "stable", "stablecoin"}


def parse_jupiter_quote(
    payload: dict[str, Any],
    input_mint: str,
    output_mint: str,
    input_amount: int,
) -> dict[str, Any]:
    """Validate a quote-only response; never accept or use a transaction."""
    if not isinstance(payload, dict):
        raise ValueError("invalid_quote_payload")
    if payload.get("inputMint") != input_mint or payload.get("outputMint") != output_mint:
        raise ValueError("quote_mint_mismatch")
    in_amount = _number(payload.get("inAmount"))
    out_amount = _number(payload.get("outAmount"))
    min_out = _number(payload.get("otherAmountThreshold"))
    if in_amount is None or int(in_amount) != int(input_amount):
        raise ValueError("quote_input_amount_mismatch")
    if out_amount is None or min_out is None or out_amount <= 0 or min_out <= 0:
        raise ValueError("quote_has_no_executable_output")
    if payload.get("transaction") is not None:
        raise ValueError("transaction_response_rejected")
    priority_fee_raw = payload.get("prioritizationFeeLamports")
    return {
        "input_mint": input_mint,
        "output_mint": output_mint,
        "in_amount": int(in_amount),
        "out_amount": int(out_amount),
        "min_out_amount": int(min_out),
        "price_impact_pct": _number(payload.get("priceImpact")),
        "fee_bps": _number(payload.get("feeBps")),
        "signature_fee_lamports": int(_number(payload.get("signatureFeeLamports"), BASE_SIGNATURE_FEE_LAMPORTS) or BASE_SIGNATURE_FEE_LAMPORTS),
        "prioritization_fee_lamports": int(_number(priority_fee_raw) or 0) if priority_fee_raw is not None else None,
        "priority_fee_known": priority_fee_raw is not None,
        "rent_fee_lamports": int(_number(payload.get("rentFeeLamports"), 0) or 0),
        "gasless": bool(payload.get("gasless", False)),
        "router": payload.get("router"),
        "route_plan": payload.get("routePlan") or [],
        "quoted_at": _utc(),
        "quote_source": "Jupiter Swap API v2 /order (quote only)",
    }


class JupiterRateLimiter:
    """Share one keyless 0.5 req/sec budget across Jupiter endpoints."""

    def __init__(self, sleep=time.sleep, clock=time.monotonic, min_interval: float = 2.1):
        self.sleep = sleep
        self.clock = clock
        self.min_interval = max(2.0, float(min_interval))
        self.last_request_at: float | None = None

    def wait(self) -> None:
        now = self.clock()
        if self.last_request_at is not None:
            delay = self.min_interval - (now - self.last_request_at)
            if delay > 0:
                self.sleep(delay)
        self.last_request_at = self.clock()


class JupiterQuoteClient:
    """Keyless quote-only client respecting the shared 0.5 req/sec limit."""

    def __init__(
        self,
        session: Any,
        sleep=time.sleep,
        clock=time.monotonic,
        min_interval: float = 2.1,
        limiter: JupiterRateLimiter | None = None,
    ):
        self.session = session
        self.limiter = limiter or JupiterRateLimiter(sleep=sleep, clock=clock, min_interval=min_interval)
        self.request_count = 0
        self.success_count = 0
        self.sol_price_usd: float | None = None

    def quote(self, input_mint: str, output_mint: str, amount: int) -> dict[str, Any]:
        amount = int(amount)
        if amount <= 0:
            raise ValueError("quote_amount_must_be_positive")
        self.limiter.wait()
        response = self.session.get(
            JUPITER_ORDER_API,
            params={
                "inputMint": input_mint,
                "outputMint": output_mint,
                "amount": amount,
                "swapMode": "ExactIn",
            },
            timeout=15,
            headers={"User-Agent": "market-momentum-paper-pilot/2.0"},
        )
        self.request_count += 1
        status = getattr(response, "status_code", 200)
        if status >= 400:
            try:
                details = response.json()
            except Exception:
                details = getattr(response, "text", "")
            raise RuntimeError(f"jupiter_order_http_{status}:{str(details)[:240]}")
        response.raise_for_status()
        quote = parse_jupiter_quote(response.json(), input_mint, output_mint, amount)
        self.success_count += 1
        return quote


class JupiterTokenDiscoveryClient:
    """Read-only keyless discovery from Jupiter's organic/trending token feeds."""

    def __init__(self, session: Any, limiter: JupiterRateLimiter | None = None):
        self.session = session
        self.limiter = limiter or JupiterRateLimiter()
        self.request_count = 0
        self.success_count = 0

    def get(self, path: str) -> Any:
        self.limiter.wait()
        response = self.session.get(
            JUPITER_TOKENS_API + path,
            timeout=15,
            headers={"User-Agent": "market-momentum-paper-pilot/2.0"},
        )
        self.request_count += 1
        response.raise_for_status()
        payload = response.json()
        self.success_count += 1
        return payload


def discover_jupiter_token_mints(
    session: Any,
    limit: int = 100,
    sleep=time.sleep,
    clock=time.monotonic,
    limiter: JupiterRateLimiter | None = None,
) -> tuple[list[str], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Collect and deduplicate Jupiter trending/traded/organic token metadata."""
    shared_limiter = limiter or JupiterRateLimiter(sleep=sleep, clock=clock)
    client = JupiterTokenDiscoveryClient(session, limiter=shared_limiter)
    mints: list[str] = []
    metadata: dict[str, dict[str, Any]] = {}
    diagnostics = []
    for path in JUPITER_TOKEN_FEEDS:
        try:
            payload = client.get(path)
            found = 0
            if isinstance(payload, list):
                for token in payload:
                    if not isinstance(token, dict):
                        continue
                    mint = token.get("id")
                    if not isinstance(mint, str) or not mint:
                        continue
                    found += 1
                    if mint not in mints:
                        mints.append(mint)
                    previous = metadata.get(mint) or {}
                    score = _number(token.get("organicScore"), -1.0) or -1.0
                    previous_score = _number(previous.get("organicScore"), -1.0) or -1.0
                    if mint not in metadata or score >= previous_score:
                        metadata[mint] = token
            diagnostics.append({"feed": path, "status": "ok", "available_tokens": found})
        except Exception as exc:
            diagnostics.append({"feed": path, "status": "error", "error": str(exc)[:180]})
    return mints[:max(0, int(limit))], metadata, diagnostics


def fetch_jupiter_sol_price(
    session: Any,
    sleep=time.sleep,
    clock=time.monotonic,
    limiter: JupiterRateLimiter | None = None,
) -> float:
    """Fetch a current SOL/USD reference from Jupiter's keyless token search."""
    shared_limiter = limiter or JupiterRateLimiter(sleep=sleep, clock=clock)
    client = JupiterTokenDiscoveryClient(session, limiter=shared_limiter)
    payload = client.get(f"/search?query={SOL_MINT}")
    if isinstance(payload, list):
        for token in payload:
            if isinstance(token, dict) and token.get("id") == SOL_MINT:
                price = _number(token.get("usdPrice"))
                if price is not None and price > 0:
                    return float(price)
    raise ValueError("jupiter_sol_usd_price_unavailable")


def calculate_quote_pnl(
    entry_quote: dict[str, Any],
    exit_quote: dict[str, Any],
    stable_decimals: int = USDC_DECIMALS,
    sol_price_usd: float | None = None,
) -> dict[str, Any]:
    """Calculate quote PnL after protocol base fees and the explicitly zero priority fee."""
    if entry_quote.get("input_mint") != USDC_MINT:
        raise ValueError("entry_quote_must_spend_usdc")
    if exit_quote.get("output_mint") != USDC_MINT:
        raise ValueError("exit_quote_must_return_usdc")
    if exit_quote.get("input_mint") != entry_quote.get("output_mint"):
        raise ValueError("round_trip_mint_mismatch")
    if sol_price_usd is None or float(sol_price_usd) <= 0:
        raise ValueError("sol_usd_price_required_for_net_pnl")
    token_amount = int(entry_quote.get("min_out_amount") or 0)
    if token_amount <= 0 or int(exit_quote.get("in_amount") or 0) != token_amount:
        raise ValueError("exit_quote_amount_mismatch")
    scale = 10 ** int(stable_decimals)
    cost_usd = int(entry_quote["in_amount"]) / scale
    expected_exit_usd = int(exit_quote["out_amount"]) / scale
    minimum_exit_usd = int(exit_quote["min_out_amount"]) / scale
    entry_signature_fee = max(BASE_SIGNATURE_FEE_LAMPORTS, int(entry_quote.get("signature_fee_lamports") or 0))
    exit_signature_fee = max(BASE_SIGNATURE_FEE_LAMPORTS, int(exit_quote.get("signature_fee_lamports") or 0))
    entry_priority_known = bool(entry_quote.get("priority_fee_known", entry_quote.get("prioritization_fee_lamports") is not None))
    exit_priority_known = bool(exit_quote.get("priority_fee_known", exit_quote.get("prioritization_fee_lamports") is not None))
    if not entry_priority_known or not exit_priority_known:
        raise ValueError("priority_fee_quote_unavailable")
    entry_priority_fee = int(entry_quote.get("prioritization_fee_lamports") or 0)
    exit_priority_fee = int(exit_quote.get("prioritization_fee_lamports") or 0)
    network_fee_lamports = entry_signature_fee + exit_signature_fee + entry_priority_fee + exit_priority_fee
    network_fee_usd = network_fee_lamports / 1_000_000_000 * float(sol_price_usd)
    rent_reserve_lamports = int(entry_quote.get("rent_fee_lamports") or 0) + int(exit_quote.get("rent_fee_lamports") or 0)
    rent_reserve_usd = rent_reserve_lamports / 1_000_000_000 * float(sol_price_usd)
    expected_net = expected_exit_usd - cost_usd - network_fee_usd
    minimum_net = minimum_exit_usd - cost_usd - network_fee_usd
    return {
        "token_amount_raw": token_amount,
        "cost_basis_usd": round(cost_usd, 8),
        "expected_exit_usd": round(expected_exit_usd, 8),
        "minimum_exit_usd": round(minimum_exit_usd, 8),
        "network_fee_lamports": network_fee_lamports,
        "network_fee_complete": True,
        "network_fee_usd": round(network_fee_usd, 8),
        "rent_reserve_lamports": rent_reserve_lamports,
        "rent_reserve_usd": round(rent_reserve_usd, 8),
        "sol_price_usd": round(float(sol_price_usd), 8),
        "expected_net_pnl_usd": round(expected_net, 8),
        "minimum_net_pnl_usd": round(minimum_net, 8),
        "expected_net_pnl_pct": round(expected_net / cost_usd * 100, 5),
        "minimum_net_pnl_pct": round(minimum_net / cost_usd * 100, 5),
        "entry_price_impact_pct": entry_quote.get("price_impact_pct"),
        "exit_price_impact_pct": exit_quote.get("price_impact_pct"),
        "entry_fee_bps": entry_quote.get("fee_bps"),
        "exit_fee_bps": exit_quote.get("fee_bps"),
        "entry_signature_fee_lamports": entry_signature_fee,
        "exit_signature_fee_lamports": exit_signature_fee,
        "entry_priority_fee_lamports": entry_priority_fee,
        "exit_priority_fee_lamports": exit_priority_fee,
        "priority_fee_policy": "Jupiter quote-provided prioritizationFeeLamports",
        "rent_reserve_excluded_from_pnl": True,
    }


def calculate_quote_pnl_for_client(
    entry_quote: dict[str, Any],
    exit_quote: dict[str, Any],
    quote_client: Any,
) -> dict[str, Any]:
    sol_price = _number(getattr(quote_client, "sol_price_usd", None))
    return calculate_quote_pnl(entry_quote, exit_quote, sol_price_usd=sol_price)


def open_quote_paper_position(
    account: dict[str, Any],
    candidate: dict[str, Any],
    quote_client: JupiterQuoteClient,
    now: float | None = None,
    position_size_usd: float = 2.0,
) -> dict[str, Any]:
    """Open a simulated position only after a fresh route quote exists."""
    now = time.time() if now is None else float(now)
    mint = str(candidate.get("mint") or "")
    size = max(0.0, float(position_size_usd))
    amount = int(round(size * (10 ** USDC_DECIMALS)))
    if not mint or amount <= 0 or mint in account.setdefault("positions", {}):
        raise ValueError("invalid_or_duplicate_paper_position")
    if (_number(account.get("cash"), 0.0) or 0.0) < size:
        raise ValueError("insufficient_paper_cash")
    sol_price = _number(getattr(quote_client, "sol_price_usd", None))
    if sol_price is None or sol_price <= 0:
        raise ValueError("sol_usd_price_unavailable")
    entry_quote = quote_client.quote(USDC_MINT, mint, amount)
    entry_impact = _number(entry_quote.get("price_impact_pct"))
    if entry_impact is None or abs(entry_impact) > MAX_ENTRY_PRICE_IMPACT_PCT:
        raise ValueError(f"entry_price_impact_exceeded:{entry_impact}")
    preflight_exit_quote = quote_client.quote(
        mint, USDC_MINT, int(entry_quote["min_out_amount"])
    )
    preflight_pnl = calculate_quote_pnl_for_client(entry_quote, preflight_exit_quote, quote_client)
    if preflight_pnl["minimum_net_pnl_pct"] < -MAX_PREFLIGHT_ROUND_TRIP_LOSS_PCT:
        raise ValueError(
            f"round_trip_cost_exceeded:{preflight_pnl['minimum_net_pnl_pct']}"
        )
    position = {
        "mint": mint,
        "symbol": candidate.get("symbol") or mint[:8],
        "entry_time": now,
        "entry_quote": entry_quote,
        "preflight_exit_quote": preflight_exit_quote,
        "preflight_round_trip": preflight_pnl,
        "token_amount_raw": entry_quote["min_out_amount"],
        "cost_basis_usd": size,
        "score": candidate.get("score"),
        "entry_liquidity_usd": candidate.get("liquidity_usd"),
        "status": "open",
    }
    account["positions"][mint] = position
    account["cash"] = round(float(account["cash"]) - size, 8)
    return dict(position)


def record_quote_observation(
    position: dict[str, Any],
    quote: dict[str, Any],
    pnl: dict[str, Any],
    observed_at: float | None = None,
) -> dict[str, Any]:
    """Retain every reverse-quote mark so exits can be optimized from evidence."""
    observed_at = time.time() if observed_at is None else float(observed_at)
    record = {
        "observed_at": _utc(observed_at),
        "quote_at": quote.get("quoted_at"),
        "hold_seconds": round(max(0.0, observed_at - float(position.get("entry_time", observed_at))), 2),
        "minimum_net_pnl_pct": pnl.get("minimum_net_pnl_pct"),
        "expected_net_pnl_pct": pnl.get("expected_net_pnl_pct"),
        "exit_price_impact_pct": quote.get("price_impact_pct"),
        "exit_fee_bps": quote.get("fee_bps"),
        "quoted_out_amount": quote.get("out_amount"),
        "minimum_out_amount": quote.get("min_out_amount"),
    }
    position.setdefault("quote_observations", []).append(record)
    return record


def quote_exit_reason(
    position: dict[str, Any],
    pnl: dict[str, Any],
    now: float,
    config: dict[str, float],
) -> str | None:
    """Choose exits from net, route-quoted PnL rather than raw token price."""
    net_pct = float(pnl.get("minimum_net_pnl_pct", -999.0))
    take_profit = float(config.get("take_profit_pct", QUOTE_TAKE_PROFIT_PCT))
    if net_pct >= take_profit:
        return "quote_based_take_profit"
    if net_pct <= -float(config["stop_loss_pct"]):
        return "quote_based_stop_loss"
    peak = float(position.get("peak_minimum_pnl_pct", net_pct))
    if (
        peak >= float(config["take_profit_arm_pct"])
        and net_pct <= peak - float(config["trailing_stop_pct"])
    ):
        return "quote_based_trailing_stop"
    if float(now) - float(position["entry_time"]) >= float(config["max_hold_seconds"]):
        return "max_hold_timeout"
    return None


def close_quote_paper_position(
    account: dict[str, Any],
    mint: str,
    quote_client: JupiterQuoteClient,
    now: float | None = None,
    reason: str = "probe_window_end",
) -> dict[str, Any]:
    """Close only against a fresh reverse route quote; never fabricate a fill."""
    now = time.time() if now is None else float(now)
    position = account.setdefault("positions", {}).get(mint)
    if not position:
        raise ValueError("paper_position_not_found")
    exit_quote = quote_client.quote(mint, USDC_MINT, int(position["token_amount_raw"]))
    sol_price = _number(getattr(quote_client, "sol_price_usd", None))
    pnl = calculate_quote_pnl_for_client(position["entry_quote"], exit_quote, quote_client)
    trade = {
        "mint": mint,
        "symbol": position.get("symbol"),
        "entry_time": _utc(float(position["entry_time"])),
        "exit_time": _utc(now),
        "position_size_usd": position["cost_basis_usd"],
        "net_pnl_usd": pnl["minimum_net_pnl_usd"],
        "net_pnl_pct": pnl["minimum_net_pnl_pct"],
        "expected_net_pnl_usd": pnl["expected_net_pnl_usd"],
        "expected_net_pnl_pct": pnl["expected_net_pnl_pct"],
        "minimum_exit_usd": pnl["minimum_exit_usd"],
        "network_fee_lamports": pnl["network_fee_lamports"],
        "network_fee_usd": pnl["network_fee_usd"],
        "rent_reserve_lamports": pnl["rent_reserve_lamports"],
        "rent_reserve_usd": pnl["rent_reserve_usd"],
        "sol_price_usd": pnl["sol_price_usd"],
        "expected_exit_usd": pnl["expected_exit_usd"],
        "entry_price_impact_pct": pnl["entry_price_impact_pct"],
        "exit_price_impact_pct": pnl["exit_price_impact_pct"],
        "entry_fee_bps": pnl["entry_fee_bps"],
        "exit_fee_bps": pnl["exit_fee_bps"],
        "hold_seconds": round(max(0.0, now - float(position["entry_time"])), 2),
        "reason": reason,
        "entry_score": position.get("score"),
        "entry_quote": position["entry_quote"],
        "preflight_round_trip": position.get("preflight_round_trip"),
        "quote_observations": position.get("quote_observations", []),
        "exit_quote": exit_quote,
        "fill_model": "Jupiter quoted minimum output thresholds; not an on-chain fill",
    }
    account["cash"] = round(
        float(account.get("cash", 0.0)) + pnl["minimum_exit_usd"] - pnl["network_fee_usd"], 8
    )
    account.setdefault("closed_trades", []).append(trade)
    del account["positions"][mint]
    return trade


def run_quote_aware_probe(
    duration_seconds: float = 120.0,
    poll_seconds: float = 20.0,
    max_positions: int = 2,
    position_size_usd: float = 2.0,
    session: Any = None,
    sleep=time.sleep,
    config: dict[str, float] | None = None,
    profile: str = "exploratory",
) -> dict[str, Any]:
    """Run isolated paper positions using fresh Jupiter round-trip quotes only."""
    import requests

    cfg = {**DEFAULT_CONFIG, **(config or {})}
    cfg["stop_loss_pct"] = min(float(cfg.get("stop_loss_pct", QUOTE_STOP_LOSS_PCT)), QUOTE_STOP_LOSS_PCT)
    session = session or requests.Session()
    jupiter_limiter = JupiterRateLimiter(sleep=sleep)
    quote_client = JupiterQuoteClient(session, limiter=jupiter_limiter)
    started = time.time()
    deadline = started + max(0.0, float(duration_seconds))
    account = new_account()
    pairs, collection = collect_market_pairs(session, limit=150)
    jupiter_mints, jupiter_metadata, jupiter_feeds = discover_jupiter_token_mints(
        session, limit=100, sleep=sleep, limiter=jupiter_limiter
    )
    existing_mints = {
        (pair.get("baseToken") or {}).get("address")
        for pair in pairs if isinstance(pair, dict)
    }
    additional_mints = [mint for mint in jupiter_mints if mint not in existing_mints]
    jupiter_pairs, jupiter_pair_errors = fetch_pairs(session, additional_mints)
    pairs.extend(jupiter_pairs)
    for market_pair in pairs:
        mint = (market_pair.get("baseToken") or {}).get("address")
        if mint in jupiter_metadata:
            market_pair["jupiterToken"] = jupiter_metadata[mint]
    collection["jupiter_token_discovery"] = {
        "feeds": jupiter_feeds,
        "unique_mints": len(jupiter_mints),
        "additional_mints_fetched": len(additional_mints),
        "additional_pairs_received": len(jupiter_pairs),
        "pair_fetch_errors": jupiter_pair_errors,
        "metadata_attached": sum(1 for p in pairs if (p.get("baseToken") or {}).get("address") in jupiter_metadata),
    }
    collection["discovered_mints"] = int(collection.get("discovered_mints", 0)) + len(additional_mints)
    collection["pairs_received"] = int(collection.get("pairs_received", 0)) + len(jupiter_pairs)
    category_exclusions = {}
    for market_pair in pairs:
        token_data = market_pair.get("jupiterToken") or {}
        tags = {str(tag).lower() for tag in (token_data.get("tags") or [])} if isinstance(token_data, dict) else set()
        for tag in tags & JUPITER_DISALLOWED_TAGS:
            category_exclusions[tag] = category_exclusions.get(tag, 0) + 1
    collection["jupiter_category_exclusions"] = category_exclusions
    quote_errors = []
    try:
        sol_price_usd = fetch_jupiter_sol_price(session, sleep=sleep, limiter=jupiter_limiter)
        quote_client.sol_price_usd = sol_price_usd
        collection["sol_price_usd"] = sol_price_usd
    except Exception as exc:
        sol_price_usd = None
        quote_errors.append({"stage": "sol_price", "error": str(exc)[:180]})
        collection["sol_price_usd"] = None
    candidate_screen_limit = max(10, int(max_positions) * 4)
    candidates = select_candidates(
        pairs, now_ms=int(started * 1000), max_candidates=candidate_screen_limit, config=cfg
    )
    opened = []
    candidate_rejections = []
    for candidate in candidates:
        if sol_price_usd is None:
            break
        if len(opened) >= max(0, int(max_positions)):
            break
        try:
            opened.append(open_quote_paper_position(
                account, candidate, quote_client, now=started,
                position_size_usd=position_size_usd,
            ))
        except Exception as exc:
            item = {"mint": candidate.get("mint"), "stage": "entry", "reason": str(exc)[:180]}
            if str(exc).startswith(("entry_price_impact_exceeded", "round_trip_cost_exceeded")):
                candidate_rejections.append(item)
            else:
                quote_errors.append(item)

    observations = 0
    while account["positions"] and time.time() < deadline:
        sleep(min(max(1.0, float(poll_seconds)), max(0.0, deadline - time.time())))
        for mint in list(account["positions"]):
            position = account["positions"].get(mint)
            if not position:
                continue
            try:
                # A reverse quote is a live mark. It is not treated as a fill until an exit rule fires.
                mark = quote_client.quote(mint, USDC_MINT, int(position["token_amount_raw"]))
                pnl = calculate_quote_pnl_for_client(position["entry_quote"], mark, quote_client)
                observation = record_quote_observation(position, mark, pnl, observed_at=time.time())
                position["last_minimum_pnl_pct"] = observation["minimum_net_pnl_pct"]
                position["last_expected_pnl_pct"] = observation["expected_net_pnl_pct"]
                position["last_quote_at"] = observation["quote_at"]
                position["peak_minimum_pnl_pct"] = max(
                    float(position.get("peak_minimum_pnl_pct", pnl["minimum_net_pnl_pct"])),
                    pnl["minimum_net_pnl_pct"],
                )
                reason = quote_exit_reason(position, pnl, time.time(), cfg)
                if reason:
                    # Use a fresh quote at close, never reuse the mark as a fill.
                    close_quote_paper_position(account, mint, quote_client, now=time.time(), reason=reason)
                observations += 1
            except Exception as exc:
                quote_errors.append({"mint": mint, "stage": "monitor_or_exit", "error": str(exc)[:180]})

    for mint in list(account["positions"]):
        try:
            close_quote_paper_position(
                account, mint, quote_client, now=time.time(), reason="probe_window_end"
            )
        except Exception as exc:
            quote_errors.append({"mint": mint, "stage": "final_exit", "error": str(exc)[:180]})

    open_cost = sum(float(p.get("cost_basis_usd", 0.0)) for p in account["positions"].values())
    account["equity"] = round(float(account["cash"]) + open_cost, 8)
    closed = account["closed_trades"]
    report = {
        "profile": profile,
        "entry_config": {k: v for k, v in cfg.items() if k not in {"entry_slippage_bps", "exit_slippage_bps", "fee_reserve_pct"}},
        "quote_cost_limits": {
            "max_entry_price_impact_pct": MAX_ENTRY_PRICE_IMPACT_PCT,
            "max_immediate_round_trip_loss_pct": MAX_PREFLIGHT_ROUND_TRIP_LOSS_PCT,
            "net_take_profit_pct": QUOTE_TAKE_PROFIT_PCT,
            "net_stop_loss_pct": QUOTE_STOP_LOSS_PCT,
            "base_signature_fee_lamports_per_tx": BASE_SIGNATURE_FEE_LAMPORTS,
            "priority_fee_lamports_per_tx": 0,
        },
        "status": "completed" if collection.get("pairs_received", 0) else "no_market_data",
        "generated_at": _utc(),
        "duration_seconds": round(time.time() - started, 2),
        "data_sources": ["public DexScreener API", "Jupiter Tokens API v2 (keyless trending/organic discovery)", "Jupiter Swap API v2 quote-only /order"],
        "api_key_used": False,
        "api_keyless_quotes_confirmed": quote_client.success_count > 0,
        "sol_price_usd": sol_price_usd,
        "network_fee_model": "5000 lamports per signature per transaction plus Jupiter quote-provided priority fees; refundable rent reserve reported separately",
        "quote_requests": quote_client.request_count,
        "successful_quotes": quote_client.success_count,
        "wallet_or_transaction_used": False,
        "research_only": True,
        "live_trading_authorized": False,
        "collection": collection,
        "qualified_candidates": candidates,
        "candidate_screen_limit": candidate_screen_limit,
        "opened_positions": opened,
        "closed_trades": closed,
        "open_positions": list(account["positions"].values()),
        "observations": observations,
        "quote_errors": quote_errors,
        "candidate_rejections": candidate_rejections,
        "initial_equity_usd": account["initial_equity"],
        "ending_equity_usd": account["equity"] if not account["positions"] else None,
        "equity_at_cost_basis_usd": account["equity"],
        "pnl_status": "fully_realized" if not account["positions"] else "open_positions_unrealized_unknown",
        "net_pnl_usd": round(sum(float(t["net_pnl_usd"]) for t in closed), 8) if not account["positions"] else None,
        "realized_net_pnl_usd": round(sum(float(t["net_pnl_usd"]) for t in closed), 8),
        "closed_trade_count": len(closed),
        "win_count": sum(1 for trade in closed if trade["net_pnl_usd"] > 0),
        "loss_count": sum(1 for trade in closed if trade["net_pnl_usd"] < 0),
        "limitations": [
            "Jupiter quotes are route estimates, not signed or confirmed on-chain fills.",
            "Minimum output thresholds are used for conservative paper PnL; actual fills can differ.",
            "Network, account, token restrictions, and quote availability can prevent entry or exit.",
            "No fixed slippage or fee percentage is invented; returned route fees and price impact are recorded.",
            "Network PnL subtracts the Solana base signature fee for entry and exit plus Jupiter quote-provided priority fees, priced with current Jupiter SOL/USD.",
            "Rent reserve is reported separately and excluded from PnL because it is refundable capital, not a permanent fee.",
            "No entry is forced and positions without a fresh exit quote remain open and are not marked closed.",
        ],
    }
    return {"account": account, "report": report}


def evaluate_candidate(
    pair: dict[str, Any],
    now_ms: int | None = None,
    config: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Apply a transparent market-only entry screen to one Solana DEX pair."""
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    if not isinstance(pair, dict) or pair.get("chainId") != "solana":
        return {"eligible": False, "reason": "wrong_chain_or_pair"}
    base = pair.get("baseToken") or {}
    mint = base.get("address") if isinstance(base, dict) else None
    price = _number(pair.get("priceUsd"))
    liquidity = _number((pair.get("liquidity") or {}).get("usd"))
    volume_h1 = _number((pair.get("volume") or {}).get("h1"))
    market_cap = _number(pair.get("marketCap") or pair.get("fdv"))
    created_ms = _number(pair.get("pairCreatedAt"))
    if not mint or price is None or price <= 0 or liquidity is None or volume_h1 is None:
        return {"eligible": False, "reason": "invalid_market_data"}
    if market_cap is None or market_cap <= 0 or created_ms is None or created_ms <= 0:
        return {"eligible": False, "reason": "missing_market_cap_or_pair_age"}

    jupiter_token = pair.get("jupiterToken") or {}
    jupiter_audit = jupiter_token.get("audit") if isinstance(jupiter_token, dict) else {}
    jupiter_tags = {str(tag).lower() for tag in (jupiter_token.get("tags") or [])} if isinstance(jupiter_token, dict) else set()
    if jupiter_tags & JUPITER_DISALLOWED_TAGS:
        return {"eligible": False, "reason": "jupiter_non_meme_category", "mint": mint}
    if isinstance(jupiter_audit, dict) and jupiter_audit.get("isSus") is True:
        return {"eligible": False, "reason": "jupiter_flagged_suspicious", "mint": mint}

    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    age_seconds = max(0.0, (now_ms - int(created_ms)) / 1000.0)
    if age_seconds < cfg["min_pair_age_seconds"]:
        return {"eligible": False, "reason": "pair_too_new", "mint": mint}
    if liquidity < cfg["min_liquidity_usd"]:
        return {"eligible": False, "reason": "low_liquidity", "mint": mint}
    if volume_h1 < cfg["min_volume_h1_usd"]:
        return {"eligible": False, "reason": "low_volume_h1", "mint": mint}
    liq_mcap_ratio = liquidity / market_cap
    if liq_mcap_ratio < cfg["min_liquidity_mcap_ratio"]:
        return {"eligible": False, "reason": "thin_liquidity_vs_market_cap", "mint": mint}

    changes = pair.get("priceChange") or {}
    m5 = _number(changes.get("m5"), 0.0)
    h1 = _number(changes.get("h1"), 0.0)
    if m5 < cfg["min_m5_change_pct"]:
        return {"eligible": False, "reason": "falling_m5", "mint": mint}
    if m5 > cfg["max_m5_change_pct"]:
        return {"eligible": False, "reason": "overextended_m5", "mint": mint}
    if h1 < cfg["min_h1_change_pct"]:
        return {"eligible": False, "reason": "negative_h1", "mint": mint}
    if h1 > cfg["max_h1_change_pct"]:
        return {"eligible": False, "reason": "overextended_h1", "mint": mint}

    txns = pair.get("txns") or {}
    m5_txns = txns.get("m5") or {}
    buys = int(_number(m5_txns.get("buys"), 0.0) or 0)
    sells = int(_number(m5_txns.get("sells"), 0.0) or 0)
    ratio = buys / max(sells, 1)
    if ratio < cfg["min_buy_sell_ratio"]:
        return {"eligible": False, "reason": "weak_buy_pressure", "mint": mint}
    if buys < cfg["min_m5_buys"] or sells < cfg["min_m5_sells"]:
        return {"eligible": False, "reason": "low_m5_activity", "mint": mint}

    # Ranking only: not a probability, expected return, or buy recommendation.
    breadth = min(1.0, (buys + sells) / 30.0)
    pressure = min(1.0, max(0.0, (ratio - 1.0) / 2.0))
    momentum = max(0.0, 1.0 - abs(m5 - 1.5) / 9.0)
    trend = min(1.0, max(0.0, h1 / 20.0))
    depth = min(1.0, liquidity / 100000.0)
    base_score = 100.0 * (
        0.20 * breadth + 0.25 * pressure + 0.20 * momentum
        + 0.20 * trend + 0.15 * depth
    )
    organic_score = _number(jupiter_token.get("organicScore")) if isinstance(jupiter_token, dict) else None
    score = round(0.80 * base_score + 0.20 * organic_score, 3) if organic_score is not None else round(base_score, 3)
    return {
        "eligible": True,
        "reason": "qualified",
        "mint": mint,
        "symbol": str(base.get("symbol") or mint[:8]).strip(),
        "name": str(base.get("name") or ""),
        "price_usd": price,
        "liquidity_usd": liquidity,
        "volume_h1_usd": volume_h1,
        "market_cap_usd": market_cap,
        "liquidity_mcap_ratio": round(liq_mcap_ratio, 6),
        "pair_age_seconds": round(age_seconds, 1),
        "m5_change_pct": m5,
        "h1_change_pct": h1,
        "m5_buys": buys,
        "m5_sells": sells,
        "buy_sell_ratio": round(ratio, 4),
        "score": score,
        "organic_score": organic_score,
        "jupiter_tags": sorted(jupiter_tags),
        "jupiter_verified": jupiter_token.get("isVerified") if isinstance(jupiter_token, dict) else None,
        "jupiter_top_holders_pct": _number(jupiter_audit.get("topHoldersPercentage")) if isinstance(jupiter_audit, dict) else None,
        "pair_address": pair.get("pairAddress"),
        "observed_at": _utc(now_ms / 1000.0),
    }


def select_candidates(
    pairs: list[dict[str, Any]],
    now_ms: int | None = None,
    max_candidates: int = 3,
    config: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate by mint, keep the deepest pair, and rank only qualified pairs."""
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    best_by_mint: dict[str, dict[str, Any]] = {}
    for pair in pairs or []:
        if not isinstance(pair, dict) or pair.get("chainId") != "solana":
            continue
        base = pair.get("baseToken") or {}
        mint = base.get("address") if isinstance(base, dict) else None
        if not isinstance(mint, str) or not mint:
            continue
        current = best_by_mint.get(mint)
        liq = _number((pair.get("liquidity") or {}).get("usd"), 0.0) or 0.0
        old_liq = _number((current or {}).get("liquidity", {}).get("usd"), 0.0) or 0.0
        if current is None or liq > old_liq:
            best_by_mint[mint] = pair

    qualified = []
    for pair in best_by_mint.values():
        result = evaluate_candidate(pair, now_ms=now_ms, config=cfg)
        if result.get("eligible") and result.get("score", 0.0) >= cfg["min_entry_score"]:
            qualified.append(result)
    qualified.sort(key=lambda item: (item["score"], item["liquidity_usd"]), reverse=True)
    return qualified[:max(0, int(max_candidates))]


def new_account(initial_equity: float = 1000.0) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "mode": "independent_market_momentum_paper",
        "research_only": True,
        "live_trading_authorized": False,
        "initial_equity": float(initial_equity),
        "cash": float(initial_equity),
        "equity": float(initial_equity),
        "positions": {},
        "closed_trades": [],
        "created_at": _utc(),
        "last_updated_at": _utc(),
    }


def open_paper_positions(
    account: dict[str, Any],
    candidates: list[dict[str, Any]],
    now: float | None = None,
    position_size_usd: float = 5.0,
    max_positions: int = 3,
    config: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    now = time.time() if now is None else float(now)
    size = max(0.0, float(position_size_usd))
    max_positions = max(0, int(max_positions))
    opened = []
    positions = account.setdefault("positions", {})
    for candidate in candidates or []:
        if len(positions) >= max_positions or size <= 0:
            break
        if not isinstance(candidate, dict) or not candidate.get("eligible"):
            continue
        mint = str(candidate.get("mint") or "")
        price = _number(candidate.get("price_usd"))
        if not mint or mint in positions or price is None or price <= 0:
            continue
        cash = _number(account.get("cash"), 0.0) or 0.0
        if cash < size:
            break
        entry_price = price * (1.0 + cfg["entry_slippage_bps"] / 10000.0)
        position = {
            "mint": mint,
            "symbol": candidate.get("symbol") or mint[:8],
            "entry_time": now,
            "entry_price": entry_price,
            "last_price": price,
            "peak_price": price,
            "units": size / entry_price,
            "cost_basis_usd": size,
            "score": candidate.get("score"),
            "entry_liquidity_usd": candidate.get("liquidity_usd"),
            "entry_m5_change_pct": candidate.get("m5_change_pct"),
            "entry_h1_change_pct": candidate.get("h1_change_pct"),
            "entry_buy_sell_ratio": candidate.get("buy_sell_ratio"),
            "status": "open",
        }
        positions[mint] = position
        account["cash"] = round(cash - size, 8)
        opened.append(dict(position))
    account["last_updated_at"] = _utc(now)
    _refresh_equity(account, cfg)
    return opened


def _position_mark(position: dict[str, Any], config: dict[str, float]) -> float | None:
    price = _number(position.get("last_price"))
    if price is None or price <= 0:
        return None
    exit_price = price * (1.0 - config["exit_slippage_bps"] / 10000.0)
    return position["units"] * exit_price * (1.0 - config["fee_reserve_pct"] / 100.0)


def _refresh_equity(account: dict[str, Any], config: dict[str, float]) -> None:
    cash = _number(account.get("cash"), 0.0) or 0.0
    marked = sum(_position_mark(p, config) or 0.0 for p in account.get("positions", {}).values())
    account["equity"] = round(cash + marked, 8)


def update_positions(
    account: dict[str, Any],
    pairs_by_mint: dict[str, dict[str, Any]],
    now: float | None = None,
    force_close: bool = False,
    config: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    cfg = {**DEFAULT_CONFIG, **(config or {})}
    now = time.time() if now is None else float(now)
    closed = []
    positions = account.setdefault("positions", {})
    for mint, position in list(positions.items()):
        pair = pairs_by_mint.get(mint) if isinstance(pairs_by_mint, dict) else None
        current_price = _number((pair or {}).get("priceUsd")) if isinstance(pair, dict) else None
        if current_price is None or current_price <= 0:
            continue
        position["last_price"] = current_price
        position["peak_price"] = max(
            _number(position.get("peak_price"), current_price) or current_price,
            current_price,
        )
        age = max(0.0, now - float(position["entry_time"]))
        entry_price = float(position["entry_price"])
        peak_return = (float(position["peak_price"]) / entry_price - 1.0) * 100.0
        exit_price = current_price * (1.0 - cfg["exit_slippage_bps"] / 10000.0)
        net_return = (
            (exit_price / entry_price) * (1.0 - cfg["fee_reserve_pct"] / 100.0) - 1.0
        ) * 100.0
        reason = None
        if net_return <= -cfg["stop_loss_pct"]:
            reason = "hard_stop_loss"
        elif peak_return >= cfg["take_profit_arm_pct"] and (
            current_price / float(position["peak_price"]) - 1.0
        ) * 100.0 <= -cfg["trailing_stop_pct"]:
            reason = "trailing_stop"
        elif force_close:
            reason = "probe_window_end"
        elif age >= cfg["max_hold_seconds"]:
            reason = "max_hold_timeout"
        if reason is None:
            continue

        proceeds = float(position["units"]) * exit_price * (
            1.0 - cfg["fee_reserve_pct"] / 100.0
        )
        cost = float(position["cost_basis_usd"])
        pnl = proceeds - cost
        trade = {
            "mint": mint,
            "symbol": position.get("symbol"),
            "entry_time": _utc(float(position["entry_time"])),
            "exit_time": _utc(now),
            "entry_price": round(entry_price, 12),
            "exit_price": round(exit_price, 12),
            "position_size_usd": round(cost, 6),
            "net_pnl_usd": round(pnl, 8),
            "net_pnl_pct": round(pnl / cost * 100.0, 5) if cost else None,
            "hold_seconds": round(age, 2),
            "reason": reason,
            "entry_score": position.get("score"),
        }
        account["cash"] = round(
            (_number(account.get("cash"), 0.0) or 0.0) + proceeds, 8
        )
        account.setdefault("closed_trades", []).append(trade)
        del positions[mint]
        closed.append(trade)

    account["last_updated_at"] = _utc(now)
    _refresh_equity(account, cfg)
    return closed


def _request_json(session: Any, path: str, params: dict[str, Any] | None = None) -> Any:
    import requests

    last_error = None
    for attempt in range(3):
        try:
            response = session.get(
                API + path,
                params=params,
                timeout=12,
                headers={"User-Agent": "market-momentum-paper-pilot/1.0"},
            )
            if response.status_code == 429:
                retry_after = _number(response.headers.get("Retry-After"), 2.0) or 2.0
                time.sleep(min(8.0, max(1.0, retry_after)))
                continue
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.0 + attempt)
    raise RuntimeError(f"DexScreener request failed for {path}: {last_error}")


def discover_mints(session: Any, limit: int = 90) -> tuple[list[str], dict[str, Any]]:
    """Interleave a bounded sample from public feeds before filling from search."""
    feed_batches: list[list[str]] = []
    feed_status = []
    for path in DISCOVERY_FEEDS:
        try:
            payload = _request_json(session, path)
            found = []
            if isinstance(payload, list):
                for item in payload:
                    if not isinstance(item, dict) or item.get("chainId") != "solana":
                        continue
                    mint = item.get("tokenAddress")
                    if isinstance(mint, str) and mint and mint not in found:
                        found.append(mint)
            feed_batches.append(found[:15])
            feed_status.append({"feed": path, "status": "ok", "available_mints": len(found)})
        except Exception as exc:
            feed_batches.append([])
            feed_status.append({"feed": path, "status": "error", "error": str(exc)[:180]})

    mints: list[str] = []
    # Round-robin keeps one large newest-token feed from consuming the entire
    # candidate budget before established, searchable Solana pairs are included.
    for index in range(max((len(batch) for batch in feed_batches), default=0)):
        for batch in feed_batches:
            if index < len(batch) and batch[index] not in mints:
                mints.append(batch[index])
                if len(mints) >= limit:
                    break
        if len(mints) >= limit:
            break

    search_batches: list[list[str]] = []
    search_status = []
    for term in SEARCH_TERMS:
        try:
            payload = _request_json(session, "/latest/dex/search", {"q": term})
            pairs = payload.get("pairs") if isinstance(payload, dict) else []
            found = []
            for pair in pairs if isinstance(pairs, list) else []:
                if not isinstance(pair, dict) or pair.get("chainId") != "solana":
                    continue
                address = (pair.get("baseToken") or {}).get("address")
                if isinstance(address, str) and address and address not in found:
                    found.append(address)
            # Cap each search so the first popular query cannot crowd out every
            # other narrative. All configured terms are queried before selection.
            search_batches.append(found[:5])
            search_status.append({"term": term, "status": "ok", "available_mints": len(found)})
        except Exception as exc:
            search_batches.append([])
            search_status.append({"term": term, "status": "error", "error": str(exc)[:180]})

    for index in range(max((len(batch) for batch in search_batches), default=0)):
        for batch in search_batches:
            if index < len(batch) and batch[index] not in mints:
                mints.append(batch[index])
                if len(mints) >= limit:
                    break
        if len(mints) >= limit:
            break
    return mints[:limit], {"feeds": feed_status, "search": search_status}

def fetch_pairs(session: Any, mints: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    pairs: list[dict[str, Any]] = []
    errors = []
    for offset in range(0, len(mints), 30):
        chunk = mints[offset:offset + 30]
        if not chunk:
            continue
        path = "/tokens/v1/solana/" + ",".join(chunk)
        try:
            payload = _request_json(session, path)
            if isinstance(payload, list):
                pairs.extend(
                    pair for pair in payload
                    if isinstance(pair, dict) and pair.get("chainId") == "solana"
                )
            else:
                errors.append("unexpected_pair_response_shape")
        except Exception as exc:
            errors.append(str(exc)[:180])
    return pairs, errors


def collect_market_pairs(session: Any, limit: int = 90) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    mints, discovery = discover_mints(session, limit=limit)
    pairs, errors = fetch_pairs(session, mints)
    # Keep one deepest pair for each mint; selection applies all other filters.
    best: dict[str, dict[str, Any]] = {}
    for pair in pairs:
        mint = (pair.get("baseToken") or {}).get("address")
        if not mint:
            continue
        liquidity = _number((pair.get("liquidity") or {}).get("usd"), 0.0) or 0.0
        old = best.get(mint)
        old_liquidity = _number((old or {}).get("liquidity", {}).get("usd"), 0.0) or 0.0
        if old is None or liquidity > old_liquidity:
            best[mint] = pair
    return list(best.values()), {
        "discovered_mints": len(mints),
        "pairs_received": len(pairs),
        "unique_mints_with_pairs": len(best),
        "pair_fetch_errors": errors,
        "discovery": discovery,
    }


def run_live_probe(
    duration_seconds: float = 120.0,
    poll_seconds: float = 30.0,
    max_positions: int = 3,
    position_size_usd: float = 5.0,
    session: Any = None,
    sleep=time.sleep,
    config: dict[str, float] | None = None,
    profile: str = "strict",
) -> dict[str, Any]:
    """Run a bounded live-data paper batch; close at the end of the observation window."""
    import requests

    cfg = {**DEFAULT_CONFIG, **(config or {})}
    session = session or requests.Session()
    duration = max(0.0, float(duration_seconds))
    poll = max(1.0, float(poll_seconds))
    started = time.time()
    deadline = started + duration
    account = new_account()
    pairs, collection = collect_market_pairs(session)
    candidates = select_candidates(
        pairs, now_ms=int(started * 1000), max_candidates=max_positions, config=cfg
    )
    opened = open_paper_positions(
        account, candidates, now=started,
        position_size_usd=position_size_usd, max_positions=max_positions, config=cfg,
    )
    observations = 0
    latest_errors = []
    while time.time() < deadline and account["positions"]:
        sleep(min(poll, max(0.0, deadline - time.time())))
        mints = list(account["positions"])
        fresh_pairs, errors = fetch_pairs(session, mints)
        latest_errors = errors
        pairs_by_mint = {
            (pair.get("baseToken") or {}).get("address"): pair
            for pair in fresh_pairs if isinstance(pair, dict)
        }
        update_positions(account, pairs_by_mint, now=time.time(), config=cfg)
        observations += 1

    # End-of-window closes are only recorded when a fresh exit quote exists.
    if account["positions"]:
        mints = list(account["positions"])
        fresh_pairs, errors = fetch_pairs(session, mints)
        latest_errors = errors
        pairs_by_mint = {
            (pair.get("baseToken") or {}).get("address"): pair
            for pair in fresh_pairs if isinstance(pair, dict)
        }
        update_positions(
            account, pairs_by_mint, now=time.time(), force_close=True, config=cfg
        )
        observations += 1

    account["last_updated_at"] = _utc()
    _refresh_equity(account, cfg)
    closed = account["closed_trades"]
    report = {
        "profile": profile,
        "entry_config": cfg,
        "status": "completed" if collection.get("pairs_received", 0) else "no_market_data",
        "generated_at": _utc(),
        "duration_seconds": round(time.time() - started, 2),
        "data_source": "public DexScreener API",
        "api_key_required": False,
        "research_only": True,
        "live_trading_authorized": False,
        "collection": collection,
        "qualified_candidates": candidates,
        "opened_positions": opened,
        "closed_trades": closed,
        "open_positions": list(account["positions"].values()),
        "observations": observations,
        "initial_equity_usd": account["initial_equity"],
        "ending_equity_usd": account["equity"],
        "net_pnl_usd": round(account["equity"] - account["initial_equity"], 8),
        "closed_trade_count": len(closed),
        "win_count": sum(1 for trade in closed if trade["net_pnl_usd"] > 0),
        "loss_count": sum(1 for trade in closed if trade["net_pnl_usd"] < 0),
        "latest_quote_errors": latest_errors,
        "limitations": [
            "This is a short paper probe, not a validated strategy or profitability claim.",
            "DexScreener snapshots do not provide full wallet-level flow or a guaranteed executable fill.",
            "Entry/exit slippage and fee reserve are conservative estimates, not measured fills.",
            "No trade is forced: zero qualifying candidates means zero entries.",
        ],
    }
    return {"account": account, "report": report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-seconds", type=float, default=120.0)
    parser.add_argument("--poll-seconds", type=float, default=30.0)
    parser.add_argument("--max-positions", type=int, default=3)
    parser.add_argument("--position-size-usd", type=float, default=None)
    parser.add_argument("--profile", choices=("strict", "exploratory"), default="strict")
    parser.add_argument("--quote-aware", action="store_true", help="Use keyless Jupiter quote-only round trips; never estimate slippage.")
    parser.add_argument("--state-path", default="paper_account/market_momentum_paper_state.json")
    parser.add_argument("--output", default="paper_account/market_momentum_paper_report.json")
    args = parser.parse_args()
    config = EXPLORATORY_CONFIG if args.profile == "exploratory" else DEFAULT_CONFIG
    position_size = args.position_size_usd
    if position_size is None:
        position_size = 2.0 if args.profile == "exploratory" else 5.0
    runner = run_quote_aware_probe if args.quote_aware else run_live_probe
    result = runner(
        duration_seconds=args.duration_seconds,
        poll_seconds=args.poll_seconds,
        max_positions=args.max_positions,
        position_size_usd=position_size,
        config=config,
        profile=args.profile,
    )
    state_path = Path(args.state_path)
    output_path = Path(args.output)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(result["account"], indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    output_path.write_text(
        json.dumps(result["report"], indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result["report"], indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
