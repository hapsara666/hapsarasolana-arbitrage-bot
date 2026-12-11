"""Read-only two-sided cross-DEX arbitrage quote simulator.

Uses Jupiter Swap API v1 quote endpoint with a single DEX restriction per leg.
No taker, wallet, transaction builder, signer, or transaction submission is used.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_UP
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

QUOTE_ENDPOINT = "https://api.jup.ag/swap/v1/quote"
DEX_LABEL_ENDPOINT = "https://api.jup.ag/swap/v1/program-id-to-label"
WSOL_MINT = "So11111111111111111111111111111111111111112"
SIMULATION_ONLY = True
TRANSACTIONS_SENT = False


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": "solana-cross-dex-simulator/1.0"}
    key = os.getenv("JUPITER_API_KEY", "").strip()
    if key:
        headers["x-api-key"] = key
    return headers


def _http_json(url: str, timeout: int = 20) -> dict:
    try:
        with urlopen(Request(url, headers=_headers()), timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        raise RuntimeError(f"Jupiter HTTP {exc.code}; check API access and rate limits") from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Jupiter request failed: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Jupiter returned an unexpected non-object response")
    return payload


def fetch_dex_labels(timeout: int = 20) -> dict[str, str]:
    """Return current Jupiter program-id -> human-readable DEX labels."""
    return _http_json(DEX_LABEL_ENDPOINT, timeout=timeout)


def fetch_dex_quote(input_mint: str, output_mint: str, amount: int,
                    dex_label: str, slippage_bps: int = 50,
                    timeout: int = 20) -> dict:
    """Fetch an ExactIn quote restricted to one Jupiter DEX label.

    This is the read-only /quote endpoint. Deliberately never supplies taker,
    and never calls /swap, /build, /order, /execute, or a transaction endpoint.
    """
    if not input_mint or not output_mint or input_mint == output_mint:
        raise ValueError("Distinct input and output mint addresses are required")
    if not isinstance(amount, int) or amount <= 0:
        raise ValueError("amount must be a positive integer in raw token units")
    if not dex_label or not dex_label.strip():
        raise ValueError("A Jupiter DEX label is required")
    if not 0 <= slippage_bps <= 5000:
        raise ValueError("slippage_bps must be between 0 and 5000")
    params = {
        "inputMint": input_mint,
        "outputMint": output_mint,
        "amount": str(amount),
        "swapMode": "ExactIn",
        "slippageBps": str(slippage_bps),
        "dexes": dex_label,
        "onlyDirectRoutes": "true",
    }
    url = QUOTE_ENDPOINT + "?" + urlencode(params)
    return _http_json(url, timeout=timeout)


def _raw_amount(quote: dict, key: str) -> int:
    try:
        value = int(str(quote[key]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Quote is missing a valid {key}") from exc
    if value < 0:
        raise ValueError(f"Quote field {key} cannot be negative")
    return value


def _validate_quote(quote: dict, input_mint: str, output_mint: str,
                    expected_input: int, dex_label: str) -> dict:
    if quote.get("inputMint") != input_mint or quote.get("outputMint") != output_mint:
        raise ValueError("Quote mint pair does not match requested direction")
    actual_input = _raw_amount(quote, "inAmount")
    out_amount = _raw_amount(quote, "outAmount")
    min_out = _raw_amount(quote, "otherAmountThreshold")
    if actual_input != expected_input:
        raise ValueError("Quote input amount differs from requested raw amount")
    if out_amount <= 0 or min_out <= 0 or min_out > out_amount:
        raise ValueError("Quote has invalid output or slippage threshold")
    route = quote.get("routePlan")
    if not isinstance(route, list) or not route:
        raise ValueError("Quote has no routePlan; no verified DEX route")
    labels = []
    for step in route:
        label = ((step or {}).get("swapInfo") or {}).get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Route contains a step without a DEX label")
        labels.append(label.strip())
    if any(label.casefold() != dex_label.casefold() for label in labels):
        raise ValueError(
            f"Jupiter route did not stay on requested DEX {dex_label!r}; got {labels!r}"
        )
    return {
        "input_amount": actual_input,
        "quoted_output": out_amount,
        "minimum_output": min_out,
        "dex": dex_label,
        "route_labels": labels,
        "price_impact_pct": quote.get("priceImpactPct"),
        "context_slot": quote.get("contextSlot"),
        "route_plan": route,
    }


@dataclass(frozen=True)
class CostModel:
    network_fee_sol: Decimal = Decimal("0.00001")
    priority_fee_sol: Decimal = Decimal("0.00002")
    safety_buffer_sol: Decimal = Decimal("0.00002")
    quote_decimals: int = 9

    def total_quote_raw(self) -> int:
        if min(self.network_fee_sol, self.priority_fee_sol, self.safety_buffer_sol) < 0:
            raise ValueError("SOL fee estimates and safety buffer cannot be negative")
        if not 0 <= self.quote_decimals <= 18:
            raise ValueError("quote_decimals must be between 0 and 18")
        total_sol = self.network_fee_sol + self.priority_fee_sol + self.safety_buffer_sol
        raw = total_sol * (Decimal(10) ** self.quote_decimals)
        # Round fee costs up so fractional raw units never understate costs.
        return int(raw.to_integral_value(rounding=ROUND_UP))


def _human(raw: int, decimals: int) -> str:
    return format(Decimal(raw) / (Decimal(10) ** decimals), "f")


def _analyse_direction(quote_mint: str, base_mint: str, input_amount: int,
                       buy_dex: str, sell_dex: str, slippage_bps: int,
                       cost_model: CostModel, quote_fetcher, sleep_fn,
                       request_interval: float, quote_window_seconds: float) -> dict:
    started = time.monotonic()
    first_quote = quote_fetcher(quote_mint, base_mint, input_amount, buy_dex, slippage_bps)
    first = _validate_quote(first_quote, quote_mint, base_mint, input_amount, buy_dex)

    # Conservative sizing: leg two receives only leg one's minimum output,
    # not its optimistic quoted output.
    second_input = first["minimum_output"]
    if request_interval > 0:
        sleep_fn(request_interval)
    second_quote = quote_fetcher(base_mint, quote_mint, second_input, sell_dex, slippage_bps)
    second = _validate_quote(second_quote, base_mint, quote_mint, second_input, sell_dex)

    elapsed = time.monotonic() - started
    if quote_window_seconds > 0 and elapsed > quote_window_seconds:
        raise RuntimeError(
            f"Quote window expired ({elapsed:.2f}s > {quote_window_seconds:.2f}s); refresh both legs"
        )

    cost_raw = cost_model.total_quote_raw()
    conservative_output = second["minimum_output"]
    gross_raw = conservative_output - input_amount
    net_raw = gross_raw - cost_raw
    margin_bps = (Decimal(net_raw) / Decimal(input_amount)) * Decimal(10000)
    return {
        "status": "NET_POSITIVE_AFTER_ESTIMATED_COSTS" if net_raw > 0 else "NO_NET_EDGE",
        "buy_dex": buy_dex,
        "sell_dex": sell_dex,
        "route": f"{quote_mint} -> {base_mint} on {buy_dex} -> {quote_mint} on {sell_dex}",
        "input_quote_raw": input_amount,
        "intermediate_base_min_raw": first["minimum_output"],
        "final_quote_min_raw": conservative_output,
        "gross_profit_quote_raw": gross_raw,
        "estimated_cost_quote_raw": cost_raw,
        "net_profit_quote_raw": net_raw,
        "net_profit_quote": _human(net_raw, cost_model.quote_decimals),
        "net_margin_bps": str(margin_bps.quantize(Decimal("0.01"))),
        "quote_window_seconds": round(elapsed, 3),
        "buy_leg": first,
        "sell_leg": second,
        "cost_model_sol": {
            "network": str(cost_model.network_fee_sol),
            "priority": str(cost_model.priority_fee_sol),
            "safety_buffer": str(cost_model.safety_buffer_sol),
            "total": str(cost_model.network_fee_sol + cost_model.priority_fee_sol + cost_model.safety_buffer_sol),
        },
        "simulation_only": True,
        "transactions_sent": False,
    }


def scan_cross_dex_pair(quote_mint: str, base_mint: str, input_amount: int,
                        dex_a: str, dex_b: str, slippage_bps: int = 50,
                        cost_model: CostModel | None = None,
                        quote_fetcher=fetch_dex_quote, sleep_fn=time.sleep,
                        request_interval: float = 1.1,
                        quote_window_seconds: float = 20.0) -> list[dict]:
    """Quote both arbitrage directions using DEX-restricted buy and sell legs."""
    if dex_a.casefold() == dex_b.casefold():
        raise ValueError("Choose two different DEX labels")
    if quote_mint != WSOL_MINT:
        raise ValueError("SOL-only quote engine requires the wrapped SOL (WSOL) quote mint")
    if input_amount <= 0:
        raise ValueError("input_amount must be positive raw quote-token units")
    if request_interval < 0 or quote_window_seconds < 0:
        raise ValueError("timing values cannot be negative")
    model = cost_model or CostModel()
    if model.quote_decimals != 9:
        raise ValueError("WSOL has 9 decimals; CostModel.quote_decimals must be 9")
    results = []
    for index, (buy_dex, sell_dex) in enumerate(((dex_a, dex_b), (dex_b, dex_a))):
        if index and request_interval > 0:
            sleep_fn(request_interval)
        try:
            result = _analyse_direction(
                quote_mint, base_mint, input_amount, buy_dex, sell_dex,
                slippage_bps, model, quote_fetcher, sleep_fn,
                request_interval, quote_window_seconds,
            )
        except (RuntimeError, ValueError, KeyError) as exc:
            result = {
                "status": "QUOTE_UNAVAILABLE",
                "buy_dex": buy_dex,
                "sell_dex": sell_dex,
                "route": f"{quote_mint} -> {base_mint} on {buy_dex} -> {quote_mint} on {sell_dex}",
                "message": str(exc),
                "simulation_only": True,
                "transactions_sent": False,
            }
        results.append(result)
    return results






def enumerate_multi_hop_cycles(quote_mint: str, edges: list[dict],
                                min_legs: int = 3, max_legs: int = 5,
                                max_cycles: int = 100,
                                max_expansions: int = 50000) -> list[list[dict]]:
    """Enumerate bounded simple directed cycles that start/end at quote_mint.

    Edges are metadata only. Callers should add both directions for pools that
    support swaps both ways, and must still obtain fresh quotes for every leg.
    """
    if not isinstance(quote_mint, str) or not quote_mint.strip():
        raise ValueError("quote_mint is required")
    if not isinstance(edges, list):
        raise ValueError("edges must be a list")
    if not isinstance(min_legs, int) or isinstance(min_legs, bool) or min_legs < 3:
        raise ValueError("min_legs must be an integer >= 3")
    if not isinstance(max_legs, int) or isinstance(max_legs, bool) or max_legs < min_legs or max_legs > 8:
        raise ValueError("max_legs must be >= min_legs and <= 8")
    if not isinstance(max_cycles, int) or isinstance(max_cycles, bool) or not 1 <= max_cycles <= 1000:
        raise ValueError("max_cycles must be between 1 and 1000")
    if not isinstance(max_expansions, int) or isinstance(max_expansions, bool) or not 1 <= max_expansions <= 1_000_000:
        raise ValueError("max_expansions must be between 1 and 1000000")

    adjacency: dict[str, list[dict]] = {}
    seen_edges = set()
    for edge in edges:
        if not isinstance(edge, dict):
            continue
        source, target, dex = edge.get("input_mint"), edge.get("output_mint"), edge.get("dex")
        if not all(isinstance(value, str) and value.strip() for value in (source, target, dex)):
            continue
        source, target, dex = source.strip(), target.strip(), dex.strip()
        if source == target:
            continue
        identity = (source, target, dex.casefold(), str(edge.get("pool_address") or ""))
        if identity in seen_edges:
            continue
        seen_edges.add(identity)
        adjacency.setdefault(source, []).append({
            **edge, "input_mint": source, "output_mint": target, "dex": dex,
        })
    for outgoing in adjacency.values():
        outgoing.sort(key=lambda item: (
            item["output_mint"], item["dex"].casefold(),
            str(item.get("pool_address") or ""),
        ))

    cycles = []
    cycle_keys = set()
    expansions = 0

    def walk(current: str, visited: set[str], path: list[dict], venues: set[str]):
        nonlocal expansions
        if len(cycles) >= max_cycles or expansions >= max_expansions:
            return
        if len(path) >= max_legs:
            return
        for edge in adjacency.get(current, []):
            if expansions >= max_expansions:
                return
            expansions += 1
            target = edge["output_mint"]
            next_path = path + [edge]
            next_venues = venues | {edge["dex"].casefold()}
            if target == quote_mint:
                if len(next_path) < min_legs or len(next_venues) < 2:
                    continue
                key = tuple(
                    (leg["input_mint"], leg["output_mint"], leg["dex"].casefold(),
                     str(leg.get("pool_address") or ""))
                    for leg in next_path
                )
                if key not in cycle_keys:
                    cycle_keys.add(key)
                    cycles.append(next_path)
                if len(cycles) >= max_cycles:
                    return
            elif target not in visited and len(next_path) < max_legs:
                walk(target, visited | {target}, next_path, next_venues)

    walk(quote_mint, {quote_mint}, [], set())
    return cycles


def quote_multi_hop_cycle(quote_mint: str, input_amount: int, legs: list[dict],
                          slippage_bps: int = 50,
                          cost_model: CostModel | None = None,
                          quote_fetcher=fetch_dex_quote,
                          sleep_fn=time.sleep,
                          request_interval: float = 1.1,
                          quote_window_seconds: float = 20.0) -> dict:
    """Conservatively quote a closed 3+ leg token cycle, one DEX per leg.

    Each subsequent leg is sized from the prior leg's slippage-adjusted minimum
    output. These are independent quotes, not an atomic multi-swap execution.
    """
    if quote_mint != WSOL_MINT:
        raise ValueError("SOL-only multi-hop engine requires the wrapped SOL quote mint")
    if not isinstance(input_amount, int) or isinstance(input_amount, bool) or input_amount <= 0:
        raise ValueError("input_amount must be a positive integer in raw WSOL units")
    if not isinstance(legs, list) or len(legs) < 3:
        raise ValueError("A multi-hop cycle requires at least three swap legs")
    if not 0 <= slippage_bps <= 5000:
        raise ValueError("slippage_bps must be between 0 and 5000")
    if request_interval < 0 or quote_window_seconds < 0:
        raise ValueError("timing values cannot be negative")
    model = cost_model or CostModel()
    if model.quote_decimals != 9:
        raise ValueError("WSOL has 9 decimals; CostModel.quote_decimals must be 9")

    normalized = []
    for index, leg in enumerate(legs):
        if not isinstance(leg, dict):
            raise ValueError("Each leg must be an object")
        input_mint, output_mint, dex = (
            leg.get("input_mint"), leg.get("output_mint"), leg.get("dex")
        )
        if not all(isinstance(value, str) and value.strip()
                   for value in (input_mint, output_mint, dex)):
            raise ValueError(f"Leg {index + 1} requires input_mint, output_mint, and dex")
        if input_mint == output_mint:
            raise ValueError(f"Leg {index + 1} must swap between distinct mints")
        if normalized and normalized[-1]["output_mint"] != input_mint:
            raise ValueError(f"Leg {index + 1} does not continue the preceding token path")
        normalized.append({
            "input_mint": input_mint,
            "output_mint": output_mint,
            "dex": dex.strip(),
        })

    if normalized[0]["input_mint"] != quote_mint or normalized[-1]["output_mint"] != quote_mint:
        raise ValueError("Cycle must start and finish with the WSOL quote mint")
    tokens = [normalized[0]["input_mint"]] + [leg["output_mint"] for leg in normalized]
    if tokens[-1] != tokens[0] or len(set(tokens[:-1])) != len(tokens) - 1:
        raise ValueError("Cycle must not repeat intermediate token mints")
    if len({leg["dex"].casefold() for leg in normalized}) < 2:
        raise ValueError("Cycle must span at least two distinct DEX labels")

    started = time.monotonic()
    current_amount = input_amount
    quoted_legs = []
    try:
        for index, leg in enumerate(normalized):
            if index and request_interval > 0:
                sleep_fn(request_interval)
            raw_quote = quote_fetcher(
                leg["input_mint"], leg["output_mint"], current_amount,
                leg["dex"], slippage_bps,
            )
            checked = _validate_quote(
                raw_quote, leg["input_mint"], leg["output_mint"],
                current_amount, leg["dex"],
            )
            quoted_legs.append({
                "leg_number": index + 1,
                "input_mint": leg["input_mint"],
                "output_mint": leg["output_mint"],
                **checked,
            })
            current_amount = checked["minimum_output"]
            elapsed = time.monotonic() - started
            if quote_window_seconds > 0 and elapsed > quote_window_seconds:
                raise RuntimeError(
                    f"Quote window expired ({elapsed:.2f}s > {quote_window_seconds:.2f}s); refresh the full cycle"
                )
    except (RuntimeError, ValueError, KeyError) as exc:
        return {
            "status": "QUOTE_UNAVAILABLE",
            "message": str(exc),
            "legs": quoted_legs,
            "simulation_only": True,
            "transactions_sent": False,
        }

    cost_raw = model.total_quote_raw()
    gross_raw = current_amount - input_amount
    net_raw = gross_raw - cost_raw
    margin_bps = Decimal(net_raw) * Decimal(10000) / Decimal(input_amount)
    return {
        "status": "NET_POSITIVE_AFTER_ESTIMATED_COSTS" if net_raw > 0 else "NO_NET_EDGE",
        "route": " -> ".join(tokens),
        "dex_sequence": [leg["dex"] for leg in normalized],
        "input_quote_raw": input_amount,
        "final_quote_min_raw": current_amount,
        "gross_profit_quote_raw": gross_raw,
        "estimated_cost_quote_raw": cost_raw,
        "net_profit_quote_raw": net_raw,
        "net_profit_quote": _human(net_raw, model.quote_decimals),
        "net_margin_bps": str(margin_bps.quantize(Decimal("0.01"))),
        "quote_window_seconds": round(time.monotonic() - started, 3),
        "legs": quoted_legs,
        "simulation_only": True,
        "transactions_sent": False,
        "atomic_execution_guaranteed": False,
    }


def optimize_input_sizes(min_input_amount: int, max_input_amount: int, steps: int, evaluator):
    """Evaluate a bounded, evenly spaced input-size grid; this is not a global optimizer."""
    if not isinstance(min_input_amount, int) or isinstance(min_input_amount, bool) or min_input_amount <= 0:
        raise ValueError("min_input_amount must be a positive integer")
    if not isinstance(max_input_amount, int) or isinstance(max_input_amount, bool) or max_input_amount < min_input_amount:
        raise ValueError("max_input_amount must be an integer >= min_input_amount")
    if not isinstance(steps, int) or isinstance(steps, bool) or not 2 <= steps <= 15:
        raise ValueError("steps must be between 2 and 15")
    amounts = sorted({
        min_input_amount + ((max_input_amount - min_input_amount) * i // (steps - 1))
        for i in range(steps)
    })
    samples, best = [], None
    for amount in amounts:
        results = evaluator(amount)
        if not isinstance(results, list):
            raise ValueError("input-size evaluator must return a list of scan result dictionaries")
        usable = []
        for result in results:
            if not isinstance(result, dict):
                continue
            profit = result.get("net_profit_quote_raw")
            if (result.get("status") in {"NET_POSITIVE_AFTER_ESTIMATED_COSTS", "NO_NET_EDGE"}
                    and isinstance(profit, int) and not isinstance(profit, bool)):
                usable.append(result)
        sample_best = max(usable, key=lambda item: item["net_profit_quote_raw"]) if usable else None
        samples.append({"input_amount_raw": amount, "results": results, "best_result": sample_best})
        if sample_best is not None and (
            best is None
            or sample_best["net_profit_quote_raw"] > best["net_profit_quote_raw"]
            or (sample_best["net_profit_quote_raw"] == best["net_profit_quote_raw"]
                and amount < best["input_amount_raw"])
        ):
            best = {"input_amount_raw": amount, **sample_best}
    return {
        "status": "BEST_TESTED_SIZE_FOUND" if best is not None else "NO_VALID_QUOTES",
        "best": best,
        "samples": samples,
        "tested_input_amounts_raw": amounts,
        "optimization_is_discrete": True,
        "simulation_only": True,
        "transactions_sent": False,
    }


def _decimal_arg(value: str) -> Decimal:
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a valid decimal number") from exc
    if not result.is_finite():
        raise argparse.ArgumentTypeError("must be finite")
    return result


def _to_raw(amount: Decimal, decimals: int) -> int:
    if amount <= 0 or not 0 <= decimals <= 18:
        raise ValueError("amount must be positive and decimals must be between 0 and 18")
    raw = amount * (Decimal(10) ** decimals)
    if raw != raw.to_integral_value():
        raise ValueError("amount has more decimal places than quote token supports")
    return int(raw)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only two-sided cross-DEX arbitrage quote simulator; no transactions are built or sent"
    )
    parser.add_argument("--quote-mint", default=WSOL_MINT, help="Starting/ending token mint (must be wrapped SOL / WSOL)")
    parser.add_argument("--base-mint", help="Intermediate token mint, e.g. wrapped SOL")
    parser.add_argument("--amount", type=_decimal_arg, help="Starting amount in human quote-token units")
    parser.add_argument("--optimize-min-amount", type=_decimal_arg, help="Enable discrete input-size optimization: minimum SOL amount")
    parser.add_argument("--optimize-max-amount", type=_decimal_arg, help="Maximum SOL amount for input-size optimization")
    parser.add_argument("--optimization-steps", type=int, default=5, help="Number of evenly spaced sizes to test (2-15; each size requests both directions)")
    parser.add_argument("--quote-decimals", type=int, default=9, help="WSOL decimals (fixed at 9)")
    parser.add_argument("--dex-a", help="Exact Jupiter DEX label for venue A")
    parser.add_argument("--dex-b", help="Exact Jupiter DEX label for venue B")
    parser.add_argument("--slippage-bps", type=int, default=50)
    parser.add_argument("--network-fee-sol", type=_decimal_arg, default=Decimal("0.00001"), help="Estimated network fee in SOL")
    parser.add_argument("--priority-fee-sol", type=_decimal_arg, default=Decimal("0.00002"), help="Estimated priority fee in SOL")
    parser.add_argument("--safety-buffer-sol", type=_decimal_arg, default=Decimal("0.00002"), help="Additional safety buffer in SOL")
    parser.add_argument("--request-interval", type=float, default=1.1)
    parser.add_argument("--quote-window-seconds", type=float, default=20.0)
    parser.add_argument("--list-dexes", action="store_true", help="Print Jupiter's current program-id to DEX-label map")
    args = parser.parse_args()

    if args.list_dexes:
        try:
            labels = fetch_dex_labels()
        except RuntimeError as exc:
            parser.error(str(exc))
        for program_id, label in sorted(labels.items(), key=lambda item: item[1].casefold()):
            print(f"{label}: {program_id}")
        return

    optimizing = args.optimize_min_amount is not None or args.optimize_max_amount is not None
    missing = [name for name in ("base_mint", "dex_a", "dex_b") if getattr(args, name) is None]
    if optimizing and (args.optimize_min_amount is None or args.optimize_max_amount is None):
        parser.error("--optimize-min-amount and --optimize-max-amount must be supplied together")
    if not optimizing and args.amount is None:
        missing.append("amount")
    if missing:
        parser.error("required unless --list-dexes is used: " + ", ".join("--" + name.replace("_", "-") for name in missing))

    if args.quote_mint != WSOL_MINT:
        parser.error("This SOL-only simulator requires the wrapped SOL mint as --quote-mint")
    if args.quote_decimals != 9:
        parser.error("WSOL has 9 decimals; --quote-decimals must be 9")
    if args.slippage_bps < 0 or args.slippage_bps > 5000:
        parser.error("--slippage-bps must be between 0 and 5000")
    try:
        model = CostModel(
            network_fee_sol=args.network_fee_sol,
            priority_fee_sol=args.priority_fee_sol,
            safety_buffer_sol=args.safety_buffer_sol,
            quote_decimals=9,
        )
        if optimizing:
            if args.optimization_steps < 2 or args.optimization_steps > 15:
                raise ValueError("--optimization-steps must be between 2 and 15")
            min_raw = _to_raw(args.optimize_min_amount, args.quote_decimals)
            max_raw = _to_raw(args.optimize_max_amount, args.quote_decimals)
            optimization = optimize_input_sizes(
                min_raw, max_raw, args.optimization_steps,
                lambda raw: scan_cross_dex_pair(
                    args.quote_mint, args.base_mint, raw, args.dex_a, args.dex_b,
                    args.slippage_bps, model, request_interval=args.request_interval,
                    quote_window_seconds=args.quote_window_seconds,
                ),
            )
            results = []
        else:
            amount_raw = _to_raw(args.amount, args.quote_decimals)
            results = scan_cross_dex_pair(
                args.quote_mint, args.base_mint, amount_raw, args.dex_a, args.dex_b,
                args.slippage_bps, model, request_interval=args.request_interval,
                quote_window_seconds=args.quote_window_seconds,
            )
            optimization = None
    except (ValueError, InvalidOperation) as exc:
        parser.error(str(exc))

    print("CROSS-DEX ARBITRAGE QUOTE SIMULATOR")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    print("Quote token: wrapped SOL (WSOL); all amounts and estimated costs are in SOL")
    print("Quote source: Jupiter DEX-restricted ExactIn quote endpoint")
    print("Both legs use slippage-adjusted minimum outputs; DEX fees are already included in quotes.")
    if optimization is not None:
        print("INPUT-SIZE OPTIMIZATION: discrete grid search; not a guaranteed global optimum")
        print("Tested sizes:", ", ".join(_human(value, args.quote_decimals) for value in optimization["tested_input_amounts_raw"]), "SOL")
        if optimization["best"] is None:
            print("No valid quotes across tested sizes.")
        else:
            best = optimization["best"]
            print("BEST TESTED INPUT (SOL):", _human(best["input_amount_raw"], args.quote_decimals))
            print("BEST NET PROFIT (SOL):", best.get("net_profit_quote", _human(best["net_profit_quote_raw"], args.quote_decimals)))
            print("BEST STATUS:", best["status"])
        for sample in optimization["samples"]:
            best_sample = sample["best_result"]
            if best_sample is None:
                print("  size", _human(sample["input_amount_raw"], args.quote_decimals), "-> no valid quote")
            else:
                print("  size", _human(sample["input_amount_raw"], args.quote_decimals),
                      "->", best_sample["status"], "net=",
                      _human(best_sample["net_profit_quote_raw"], args.quote_decimals), "SOL")
    for result in results:
        print("\n", result["status"], "|", result["route"])
        if result["status"] == "QUOTE_UNAVAILABLE":
            print("  Reason:", result["message"])
            continue
        print("  Starting amount:", _human(result["input_quote_raw"], args.quote_decimals))
        print("  Intermediate base minimum (raw):", result["intermediate_base_min_raw"])
        print("  Final quote minimum:", _human(result["final_quote_min_raw"], args.quote_decimals))
        print("  Conservative gross profit:", _human(result["gross_profit_quote_raw"], args.quote_decimals))
        print("  Estimated costs:", _human(result["estimated_cost_quote_raw"], args.quote_decimals))
        print("  NET PROFIT (SOL):", result["net_profit_quote"])
        print("  Net margin (bps):", result["net_margin_bps"])
        print("  Quote window (seconds):", result["quote_window_seconds"])
        print("  Price impact buy/sell:",
              result["buy_leg"]["price_impact_pct"], "/", result["sell_leg"]["price_impact_pct"])
    print("\nIMPORTANT: quote-only paper result. No wallet, transaction, signing, or execution is involved.")
    print("Separate quotes are not an atomic execution guarantee; actual costs and fills can differ.")


if __name__ == "__main__":
    main()
