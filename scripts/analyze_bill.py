#!/usr/bin/env python3
"""Compare an extracted bill with historical data."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from collections import defaultdict
from statistics import mean

from storage import HistoryRow, load_history_csv


def money(value: float, currency: str) -> str:
    if currency == "USD":
        return f"${value:,.2f}"
    return f"{value:,.2f} {currency}"


def norm(value: str) -> str:
    return " ".join(value.lower().strip().split())


def latest_match(history: list[HistoryRow], merchant: str, item: str) -> HistoryRow | None:
    matches = [
        row
        for row in history
        if norm(row.merchant) == norm(merchant) and norm(row.item) == norm(item)
    ]
    return sorted(matches, key=lambda row: row.date)[-1] if matches else None


def compare_bill(bill: dict, history: list[HistoryRow]) -> dict:
    currency = bill.get("currency", "USD")
    comparisons = []
    flags = []

    for item in bill.get("items", []):
        previous = latest_match(history, bill["merchant"], item["name"])
        if not previous:
            flags.append(
                {
                    "type": "new_item",
                    "item": item["name"],
                    "message": f"{item['name']} was not in the saved history for this merchant.",
                }
            )
            continue

        current_quantity = float(item.get("quantity", 1) or 1)
        current_price = float(item["unit_price"])
        previous_price = previous.unit_price
        if current_quantity != previous.quantity and current_quantity == 1:
            current_price = float(item["line_total"])
            previous_price = previous.line_total
        delta = current_price - previous_price
        delta_percent = (delta / previous_price) * 100 if previous_price else 0.0
        if abs(delta_percent) >= 5:
            comparisons.append(
                {
                    "type": "price_change",
                    "item": item["name"],
                    "current": current_price,
                    "previous": previous_price,
                    "delta": delta,
                    "delta_percent": delta_percent,
                    "message": f"{item['name']} changed by {money(delta, currency)} since {previous.date}.",
                }
            )

    totals_by_date: dict[str, float] = defaultdict(float)
    for row in history:
        if norm(row.merchant) == norm(bill["merchant"]) and norm(row.bill_type) == norm(bill["bill_type"]):
            totals_by_date[row.date] += row.line_total
    if totals_by_date:
        average_total = mean(totals_by_date.values())
        if bill["total"] > average_total * 1.2:
            flags.append(
                {
                    "type": "high_total",
                    "message": "The total is more than 20 percent higher than the usual saved total.",
                }
            )

    low_confidence = [
        item["name"]
        for item in bill.get("items", [])
        if float(item.get("confidence", 1.0)) < 0.8
    ]
    if low_confidence:
        flags.append(
            {
                "type": "needs_confirmation",
                "message": f"Please confirm these lower-confidence items: {', '.join(low_confidence)}.",
            }
        )

    return {
        "summary": f"{bill['merchant']} {bill['bill_type']} with {len(bill.get('items', []))} items totals {money(float(bill['total']), currency)}.",
        "items": bill.get("items", []),
        "comparisons": comparisons,
        "flags": flags,
        "confidence": round(
            mean(float(item.get("confidence", 1.0)) for item in bill.get("items", [])),
            2,
        )
        if bill.get("items")
        else 0.0,
    }


def render_plain(result: dict, plain_language: bool) -> str:
    lines = []
    if plain_language:
        lines.append("Hermes reads the bill like an office order note.")
        lines.append("Then it puts each item into a tiny table and checks an old notebook.")
    lines.append(result["summary"])
    lines.append("")
    lines.append("Items found:")
    for item in result["items"]:
        lines.append(f"- {item['name']}: {money(float(item['line_total']), item.get('currency', 'USD'))}")
    if result["comparisons"]:
        lines.append("")
        lines.append("Changes Hermes noticed:")
        for comparison in result["comparisons"]:
            lines.append(f"- {comparison['message']}")
    if result["flags"]:
        lines.append("")
        lines.append("Check these:")
        for flag in result["flags"]:
            lines.append(f"- {flag['message']}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyze an extracted bill JSON file.")
    parser.add_argument("--bill", required=True, type=Path)
    parser.add_argument("--history", required=True, type=Path)
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    parser.add_argument("--plain-language", action="store_true", help="Use a simple plain-language explanation.")
    args = parser.parse_args()

    bill = json.loads(args.bill.read_text(encoding="utf-8"))
    result = compare_bill(bill, load_history_csv(args.history))
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(render_plain(result, args.plain_language))


if __name__ == "__main__":
    main()
