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
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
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
    network_fee_usd: Decimal = Decimal("0.01")
    priority_fee_usd: Decimal = Decimal("0.02")
    safety_buffer_usd: Decimal = Decimal("0.02")
    quote_token_price_usd: Decimal = Decimal("1")
    quote_decimals: int = 6

    def total_quote_raw(self) -> int:
        if min(self.network_fee_usd, self.priority_fee_usd, self.safety_buffer_usd) < 0:
            raise ValueError("Fee estimates and safety buffer cannot be negative")
        if self.quote_token_price_usd <= 0:
            raise ValueError("quote_token_price_usd must be positive")
        if not 0 <= self.quote_decimals <= 18:
            raise ValueError("quote_decimals must be between 0 and 18")
        total_usd = self.network_fee_usd + self.priority_fee_usd + self.safety_buffer_usd
        raw = (total_usd / self.quote_token_price_usd) * (Decimal(10) ** self.quote_decimals)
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
        "net_profit_usd_estimate": str(
            (Decimal(net_raw) / (Decimal(10) ** cost_model.quote_decimals))
            * cost_model.quote_token_price_usd
        ),
        "net_margin_bps": str(margin_bps.quantize(Decimal("0.01"))),
        "quote_window_seconds": round(elapsed, 3),
        "buy_leg": first,
        "sell_leg": second,
        "cost_model_usd": {
            "network": str(cost_model.network_fee_usd),
            "priority": str(cost_model.priority_fee_usd),
            "safety_buffer": str(cost_model.safety_buffer_usd),
            "total": str(cost_model.network_fee_usd + cost_model.priority_fee_usd + cost_model.safety_buffer_usd),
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
    if input_amount <= 0:
        raise ValueError("input_amount must be positive raw quote-token units")
    if request_interval < 0 or quote_window_seconds < 0:
        raise ValueError("timing values cannot be negative")
    model = cost_model or CostModel()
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
    parser.add_argument("--quote-mint", default=USDC_MINT, help="Starting/ending token mint (default: Solana USDC)")
    parser.add_argument("--base-mint", help="Intermediate token mint, e.g. wrapped SOL")
    parser.add_argument("--amount", type=_decimal_arg, help="Starting amount in human quote-token units")
    parser.add_argument("--quote-decimals", type=int, default=6, help="Quote token decimals (USDC default: 6)")
    parser.add_argument("--quote-token-price-usd", type=_decimal_arg, default=Decimal("1"))
    parser.add_argument("--dex-a", help="Exact Jupiter DEX label for venue A")
    parser.add_argument("--dex-b", help="Exact Jupiter DEX label for venue B")
    parser.add_argument("--slippage-bps", type=int, default=50)
    parser.add_argument("--network-fee-usd", type=_decimal_arg, default=Decimal("0.01"))
    parser.add_argument("--priority-fee-usd", type=_decimal_arg, default=Decimal("0.02"))
    parser.add_argument("--safety-buffer-usd", type=_decimal_arg, default=Decimal("0.02"))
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

    missing = [name for name in ("base_mint", "amount", "dex_a", "dex_b") if getattr(args, name) is None]
    if missing:
        parser.error("required unless --list-dexes is used: " + ", ".join("--" + name.replace("_", "-") for name in missing))

    if args.quote_decimals < 0 or args.quote_decimals > 18:
        parser.error("--quote-decimals must be between 0 and 18")
    if args.slippage_bps < 0 or args.slippage_bps > 5000:
        parser.error("--slippage-bps must be between 0 and 5000")
    try:
        amount_raw = _to_raw(args.amount, args.quote_decimals)
        model = CostModel(
            network_fee_usd=args.network_fee_usd,
            priority_fee_usd=args.priority_fee_usd,
            safety_buffer_usd=args.safety_buffer_usd,
            quote_token_price_usd=args.quote_token_price_usd,
            quote_decimals=args.quote_decimals,
        )
        results = scan_cross_dex_pair(
            args.quote_mint, args.base_mint, amount_raw, args.dex_a, args.dex_b,
            args.slippage_bps, model, request_interval=args.request_interval,
            quote_window_seconds=args.quote_window_seconds,
        )
    except (ValueError, InvalidOperation) as exc:
        parser.error(str(exc))

    print("CROSS-DEX ARBITRAGE QUOTE SIMULATOR")
    print("READ_ONLY=True | SIMULATION_ONLY=True | TRANSACTIONS_SENT=False")
    print("Quote source: Jupiter DEX-restricted ExactIn quote endpoint")
    print("Both legs use slippage-adjusted minimum outputs; DEX fees are already included in quotes.")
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
        print("  NET PROFIT:", result["net_profit_quote"], "| USD estimate:", result["net_profit_usd_estimate"])
        print("  Net margin (bps):", result["net_margin_bps"])
        print("  Quote window (seconds):", result["quote_window_seconds"])
        print("  Price impact buy/sell:",
              result["buy_leg"]["price_impact_pct"], "/", result["sell_leg"]["price_impact_pct"])
    print("\nIMPORTANT: quote-only paper result. No wallet, transaction, signing, or execution is involved.")
    print("Separate quotes are not an atomic execution guarantee; actual costs and fills can differ.")


if __name__ == "__main__":
    main()
