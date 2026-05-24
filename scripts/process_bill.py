#!/usr/bin/env python3
"""Extract a bill from an image/PDF/text file and compare it with history.

This is a local, no-API pipeline:
1. OCR image files with the `tesseract` CLI.
2. Extract text PDFs with `pdftotext`; OCR scanned PDFs with `pdftoppm` + tesseract.
3. Parse common invoice/receipt layouts into the skill schema.
4. Reuse analyze_bill.compare_bill for historical comparison.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import mean

from analyze_bill import compare_bill, money
from storage import SqliteBillStore, load_history_csv, load_storage_config


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
TEXT_EXTENSIONS = {".txt", ".ocr"}
PDF_EXTENSIONS = {".pdf"}

DATE_PATTERNS = [
    re.compile(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b"),
    re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2})\b"),
    re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2}),?\s+(20\d{2})\b", re.I),
]
MONEY_RE = re.compile(r"(?<!\w)([$€£])?\s*(-?\d{1,3}(?:,\d{3})*(?:\.\d{2})?|-?\d+\.\d{2})(?:\s*(USD|EUR|GBP|DZD))?\b", re.I)
TOTAL_KEYWORDS = ("grand total", "amount due", "balance due", "total due", "invoice total", "total")
SUBTOTAL_KEYWORDS = ("subtotal", "sub total")
TAX_KEYWORDS = ("tax", "vat", "sales tax")
FEE_KEYWORDS = ("fee", "service charge", "shipping", "delivery")
DISCOUNT_KEYWORDS = ("discount", "coupon", "promo")
NOISE_LINE_KEYWORDS = {
    "invoice",
    "receipt",
    "bill to",
    "ship to",
    "date",
    "qty",
    "quantity",
    "description",
    "unit",
    "price",
    "amount",
    "subtotal",
    "total",
    "tax",
    "payment",
    "balance",
    "account",
    "card",
    "auth",
    "change",
    "cash",
}
SUMMARY_LINE_KEYWORDS = {
    "subtotal",
    "sub total",
    "tax",
    "vat",
    "total",
    "balance",
    "amount due",
    "payment",
    "paid",
    "change",
    "cash",
    "card",
    "discount",
    "fee",
    "shipping",
}
MONTHS = {
    "jan": "01",
    "feb": "02",
    "mar": "03",
    "apr": "04",
    "may": "05",
    "jun": "06",
    "jul": "07",
    "aug": "08",
    "sep": "09",
    "sept": "09",
    "oct": "10",
    "nov": "11",
    "dec": "12",
}


class BillExtractionError(RuntimeError):
    pass


def run_command(args: list[str], *, timeout: int = 60) -> str:
    try:
        result = subprocess.run(args, check=True, capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise BillExtractionError(f"Missing required command: {args[0]}") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        stdout = (exc.stdout or b"").decode("utf-8", errors="replace").strip()
        stderr = stderr or stdout
        raise BillExtractionError(f"{args[0]} failed: {stderr}") from exc
    return (result.stdout or b"").decode("utf-8", errors="replace")


def clean_ocr_text(text: str) -> str:
    lines = []
    for raw in text.replace("\r", "\n").splitlines():
        line = re.sub(r"[ \t]+", " ", raw).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def ocr_image(path: Path) -> str:
    scratch_root = Path.cwd() / ".hermes-bill-ocr-tmp"
    scratch_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ocr-", dir=scratch_root) as tmp:
        local_path = Path(tmp) / f"input{path.suffix.lower() or '.png'}"
        shutil.copy2(path, local_path)
        return clean_ocr_text(run_command(["tesseract", str(local_path), "stdout", "--psm", "6"], timeout=90))


def text_from_pdf(path: Path) -> str:
    text = clean_ocr_text(run_command(["pdftotext", "-layout", str(path), "-"], timeout=60))
    if len(text) >= 80:
        return text

    scratch_root = Path.cwd() / ".hermes-bill-ocr-tmp"
    scratch_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pdf-", dir=scratch_root) as tmp:
        prefix = str(Path(tmp) / "page")
        run_command(["pdftoppm", "-r", "220", "-png", "-f", "1", "-l", "3", str(path), prefix], timeout=90)
        page_text = []
        for page in sorted(Path(tmp).glob("page-*.png")):
            page_text.append(ocr_image(page))
        return clean_ocr_text("\n".join(page_text))


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return ocr_image(path)
    if suffix in TEXT_EXTENSIONS:
        return clean_ocr_text(path.read_text(encoding="utf-8"))
    if suffix in PDF_EXTENSIONS:
        return text_from_pdf(path)
    raise BillExtractionError(f"Unsupported input type: {path.suffix}")


def normalize_date(text: str) -> str | None:
    for pattern in DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        groups = match.groups()
        if groups[0].isalpha():
            month_name, day, year = groups
            month = MONTHS[month_name[:4].lower().rstrip(".")]
        elif groups[0].isdigit() and groups[0].startswith("20"):
            year, month, day = groups
        elif groups[2].isdigit() and groups[2].startswith("20"):
            day, month, year = groups
        else:
            continue
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    return None


def parse_money_value(match: re.Match[str]) -> float:
    return float(match.group(2).replace(",", ""))


def money_values(line: str) -> list[float]:
    return [parse_money_value(match) for match in MONEY_RE.finditer(line)]


def detect_currency(text: str) -> str:
    upper = text.upper()
    if "$" in text or " USD" in upper:
        return "USD"
    if "€" in text or " EUR" in upper:
        return "EUR"
    if "£" in text or " GBP" in upper:
        return "GBP"
    if " DZD" in upper:
        return "DZD"
    return "USD"


def merchant_from_lines(lines: list[str]) -> tuple[str, float]:
    candidates = []
    for line in lines[:10]:
        lower = line.lower()
        if not re.search(r"[a-zA-Z]", line):
            continue
        if any(keyword in lower for keyword in NOISE_LINE_KEYWORDS):
            continue
        if len(line) > 70:
            continue
        candidates.append(line.strip(" :-#"))
    if candidates:
        return candidates[0], 0.72
    for line in lines[:5]:
        if re.search(r"[a-zA-Z]", line):
            return line.strip(" :-#"), 0.45
    return "Unknown merchant", 0.2


def bill_type_from_text(text: str) -> tuple[str, float]:
    lower = text.lower()
    if "invoice" in lower:
        return "invoice", 0.78
    if "receipt" in lower:
        return "receipt", 0.78
    if "statement" in lower:
        return "statement", 0.7
    if "bill" in lower:
        return "bill", 0.65
    return "bill", 0.35


def value_for_keywords(lines: list[str], keywords: tuple[str, ...]) -> tuple[float, float] | tuple[None, float]:
    matches = []
    for line in lines:
        lower = line.lower()
        if any(keyword in lower for keyword in keywords):
            values = money_values(line)
            if values:
                matches.append(values[-1])
    if not matches:
        return None, 0.0
    return matches[-1], 0.82


def total_from_lines(lines: list[str]) -> tuple[float, float]:
    for line in reversed(lines):
        lower = line.lower().strip()
        if "subtotal" in lower or "sub total" in lower or "balance" in lower or lower.startswith("paid"):
            continue
        if lower.startswith("total") or "grand total" in lower or "invoice total" in lower:
            values = money_values(line)
            if values:
                return float(values[-1]), 0.88
    for keyword in ("amount due", "balance due", "total due"):
        value, confidence = value_for_keywords(lines, (keyword,))
        if value is not None:
            return float(value), confidence
    all_values = [value for line in lines for value in money_values(line)]
    if all_values:
        return max(all_values), 0.45
    return 0.0, 0.0


def strip_money_tail(line: str) -> str:
    matches = list(MONEY_RE.finditer(line))
    if not matches:
        return line
    return line[: matches[-1].start()].strip(" .:-\t")


def category_for_item(name: str, bill_type: str) -> str:
    lower = f"{name} {bill_type}".lower()
    if any(word in lower for word in ["electric", "utility", "water", "gas", "internet"]):
        return "utilities"
    if any(word in lower for word in ["paper", "pen", "toner", "notebook", "folder", "office", "stationery", "staple", "sticky"]):
        return "office supplies"
    if any(word in lower for word in ["furniture", "desk", "chair", "cabinet"]):
        return "office equipment"
    if any(word in lower for word in ["service", "subscription", "license", "software", "plumbing", "repair", "maintenance"]):
        return "services"
    if any(word in lower for word in ["hotel", "flight", "taxi", "fuel"]):
        return "travel"
    return "uncategorized"


def parse_tabular_item_line(line: str, bill_type: str) -> dict | None:
    matches = list(MONEY_RE.finditer(line))
    if len(matches) < 2:
        return None

    prefix = line[: matches[-2].start()].strip()
    match = re.match(r"^\s*(?:\d+\s+)?(?P<name>.+?)\s+(?P<quantity>\d+(?:\.\d+)?)\s*$", prefix)
    if not match:
        return None
    name = match.group("name").strip(" -:|")
    if len(name) < 3 or any(keyword == name.lower() for keyword in NOISE_LINE_KEYWORDS):
        return None

    quantity = float(match.group("quantity"))
    rate = parse_money_value(matches[-2])
    amount = parse_money_value(matches[-1])
    category = category_for_item(name, bill_type)
    confidence = 0.9 if category != "uncategorized" else 0.84
    return {
        "name": name[:80],
        "category": category,
        "quantity": quantity,
        "unit_price": round(rate, 2),
        "line_total": round(amount, 2),
        "confidence": confidence,
    }


def parse_quantity(line: str) -> float:
    match = re.search(r"\b(?:qty|quantity)\s*[:#]?\s*(\d+(?:\.\d+)?)\b", line, re.I)
    if match:
        return float(match.group(1))
    match = re.search(r"\bx\s*(\d+(?:\.\d+)?)\b", line, re.I)
    if match:
        return float(match.group(1))
    match = re.match(r"\s*(\d+(?:\.\d+)?)\s+[A-Za-z]", line)
    if match and len(money_values(line)) >= 2:
        return float(match.group(1))
    return 1.0


def parse_items(lines: list[str], bill_type: str) -> list[dict]:
    items = []
    for line in lines:
        lower = line.lower()
        if normalize_date(line) or lower.startswith(("date ", "date:", "order ", "order:")):
            continue
        if any(keyword in lower for keyword in ("invoice no", "invoice #", "invoice number", "receipt no", "receipt #")):
            continue
        if any(keyword in lower for keyword in SUMMARY_LINE_KEYWORDS):
            continue
        values = money_values(line)
        if not values:
            continue
        tabular_item = parse_tabular_item_line(line, bill_type)
        if tabular_item:
            items.append(tabular_item)
            continue
        name = strip_money_tail(line)
        name = re.sub(r"^\d+(?:\.\d+)?\s+", "", name).strip(" -:|")
        if len(name) < 3 or not re.search(r"[a-zA-Z]", name):
            continue
        if any(keyword == name.lower() for keyword in NOISE_LINE_KEYWORDS):
            continue
        quantity = parse_quantity(line)
        line_total = float(values[-1])
        unit_price = float(values[-2]) if len(values) >= 2 else (line_total / quantity if quantity else line_total)
        confidence = 0.82
        if len(values) >= 2 or quantity != 1:
            confidence += 0.05
        if category_for_item(name, bill_type) != "uncategorized":
            confidence += 0.06
        items.append(
            {
                "name": name[:80],
                "category": category_for_item(name, bill_type),
                "quantity": quantity,
                "unit_price": round(unit_price, 2),
                "line_total": round(line_total, 2),
                "confidence": round(min(confidence, 0.9), 2),
            }
        )
    return items


def parse_bill_text(text: str, source: str | None = None) -> dict:
    cleaned = clean_ocr_text(text)
    lines = cleaned.splitlines()
    currency = detect_currency(cleaned)
    merchant, merchant_confidence = merchant_from_lines(lines)
    bill_type, bill_type_confidence = bill_type_from_text(cleaned)
    date = normalize_date(cleaned)
    subtotal, subtotal_confidence = value_for_keywords(lines, SUBTOTAL_KEYWORDS)
    tax, tax_confidence = value_for_keywords(lines, TAX_KEYWORDS)
    fees, fees_confidence = value_for_keywords(lines, FEE_KEYWORDS)
    discounts, discount_confidence = value_for_keywords(lines, DISCOUNT_KEYWORDS)
    total, total_confidence = total_from_lines(lines)
    items = parse_items(lines, bill_type)

    if not total and items:
        total = round(sum(float(item["line_total"]) for item in items), 2)
        total_confidence = 0.35
    if subtotal is None:
        subtotal = round(sum(float(item["line_total"]) for item in items), 2) if items else total
        subtotal_confidence = 0.35 if items else 0.0

    item_confidence = mean(float(item["confidence"]) for item in items) if items else 0.0
    bill = {
        "merchant": merchant,
        "bill_type": bill_type,
        "date": date or "",
        "currency": currency,
        "subtotal": round(float(subtotal or 0.0), 2),
        "tax": round(float(tax or 0.0), 2),
        "fees": round(float(fees or 0.0), 2),
        "discounts": round(float(discounts or 0.0), 2),
        "total": round(float(total or 0.0), 2),
        "items": items,
        "field_confidence": {
            "merchant": round(merchant_confidence, 2),
            "bill_type": round(bill_type_confidence, 2),
            "date": 0.82 if date else 0.0,
            "subtotal": round(subtotal_confidence, 2),
            "tax": round(tax_confidence, 2),
            "fees": round(fees_confidence, 2),
            "discounts": round(discount_confidence, 2),
            "total": round(total_confidence, 2),
            "items": round(item_confidence, 2),
        },
    }
    if source:
        bill["source"] = source
    return bill


def result_flags_for_extraction(bill: dict, ocr_text: str) -> list[dict]:
    flags = []
    if len(ocr_text) < 80:
        flags.append({"type": "weak_ocr", "message": "OCR text is short; use a clearer image or confirm manually."})
    if not bill.get("date"):
        flags.append({"type": "missing_date", "message": "No reliable date was found."})
    if not bill.get("items"):
        flags.append({"type": "missing_items", "message": "No reliable line items were found."})
    if not bill.get("total"):
        flags.append({"type": "missing_total", "message": "No reliable total was found."})
    sum_items = round(sum(float(item["line_total"]) for item in bill.get("items", [])), 2)
    total = round(float(bill.get("total") or 0), 2)
    if sum_items and total and abs(sum_items - total) > max(1.0, total * 0.05):
        flags.append(
            {
                "type": "total_mismatch",
                "message": f"Line items add to {money(sum_items, bill['currency'])}, but the detected total is {money(total, bill['currency'])}.",
            }
        )
    critical_fields = {"merchant", "date", "total", "items"}
    low_fields = [
        name
        for name, score in bill.get("field_confidence", {}).items()
        if name in critical_fields and float(score) and float(score) < 0.7
    ]
    if low_fields:
        flags.append({"type": "low_confidence_fields", "message": f"Please confirm: {', '.join(low_fields)}."})
    return flags


def load_or_extract_bill(input_path: Path) -> tuple[dict, str]:
    if input_path.suffix.lower() == ".json":
        bill = json.loads(input_path.read_text(encoding="utf-8"))
        return bill, ""
    text = extract_text(input_path)
    return parse_bill_text(text, str(input_path)), text


def configured_value(config: dict, key: str, default=None):
    storage_config = config.get("storage", {}) if isinstance(config.get("storage", {}), dict) else {}
    return storage_config.get(key, config.get(key, default))


def load_comparison_history(args: argparse.Namespace, config: dict) -> tuple[list, SqliteBillStore | None, list[str]]:
    messages = []
    storage_type = (args.storage or configured_value(config, "type", "csv")).lower()
    if storage_type == "csv":
        history_path = args.history or configured_value(config, "history_csv")
        if not history_path:
            raise BillExtractionError("CSV storage requires --history or storage.history_csv in the config.")
        return load_history_csv(Path(history_path)), None, messages

    if storage_type != "sqlite":
        raise BillExtractionError(f"Unsupported storage type: {storage_type}")

    db_path = args.db_path or configured_value(config, "path")
    if not db_path:
        raise BillExtractionError("SQLite storage requires --db-path or storage.path in the config.")
    store = SqliteBillStore(Path(db_path))

    import_path = args.import_history_csv or configured_value(config, "import_history_csv")
    if import_path:
        count = store.import_history_rows(load_history_csv(Path(import_path)))
        messages.append(f"Imported {count} history rows into SQLite.")
    return store.load_history(), store, messages


def render_extraction_plain(bill: dict, comparison: dict, extraction_flags: list[dict], plain_language: bool) -> str:
    lines = []
    if plain_language:
        lines.append("Hermes read the bill photo, made a table, then checked the old notebook.")
    lines.append(comparison["summary"])
    lines.append("")
    lines.append("Extracted fields:")
    lines.append(f"- Merchant: {bill.get('merchant') or 'Unknown'}")
    lines.append(f"- Date: {bill.get('date') or 'Unknown'}")
    lines.append(f"- Total: {money(float(bill.get('total') or 0), bill.get('currency', 'USD'))}")
    lines.append("")
    lines.append("Items found:")
    for item in bill.get("items", []):
        lines.append(f"- {item['name']}: {money(float(item['line_total']), bill.get('currency', 'USD'))}")
    if comparison.get("comparisons"):
        lines.append("")
        lines.append("Changes Hermes noticed:")
        for item in comparison["comparisons"]:
            lines.append(f"- {item['message']}")
    all_flags = extraction_flags + comparison.get("flags", [])
    if all_flags:
        lines.append("")
        lines.append("Check these:")
        for flag in all_flags:
            lines.append(f"- {flag['message']}")
    if comparison.get("storage_messages"):
        lines.append("")
        lines.append("Storage:")
        for message in comparison["storage_messages"]:
            lines.append(f"- {message}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract and compare a bill from an image, PDF, text, or JSON file.")
    parser.add_argument("--input", required=True, type=Path, help="Path to bill image/PDF/text/JSON.")
    parser.add_argument("--history", type=Path, help="CSV history file for csv storage.")
    parser.add_argument("--config", type=Path, help="Optional JSON config for storage settings.")
    parser.add_argument("--storage", choices=("csv", "sqlite"), help="Storage adapter to use for history.")
    parser.add_argument("--db-path", type=Path, help="SQLite database path when --storage sqlite is used.")
    parser.add_argument("--import-history-csv", type=Path, help="Import a CSV history file into SQLite before comparison.")
    parser.add_argument("--save-to-db", action="store_true", help="Save the extracted bill into SQLite after parsing.")
    parser.add_argument("--store-source-file", action="store_true", help="Copy the original input file into SQLite attachment storage.")
    parser.add_argument("--attachments-dir", type=Path, help="Directory for stored source files when using --store-source-file.")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    parser.add_argument("--plain-language", action="store_true", help="Use a simple plain-language explanation.")
    parser.add_argument("--save-bill-json", type=Path, help="Optional path to save the extracted bill JSON.")
    parser.add_argument("--save-ocr-text", type=Path, help="Optional path to save raw OCR text for debugging.")
    parser.add_argument("--include-ocr-text", action="store_true", help="Include raw OCR text in --json output.")
    args = parser.parse_args()

    try:
        config = load_storage_config(args.config)
        bill, ocr_text = load_or_extract_bill(args.input)
        extraction_flags = result_flags_for_extraction(bill, ocr_text) if ocr_text else []
        history, store, storage_messages = load_comparison_history(args, config)
        comparison = compare_bill(bill, history)
        save_to_db = args.save_to_db or bool(config.get("save_to_db", False))
        if save_to_db:
            if not store:
                raise BillExtractionError("--save-to-db requires SQLite storage.")
            bill_id = store.save_bill(bill)
            storage_messages.append(f"Saved extracted bill to SQLite as bill_id {bill_id}.")
            store_source_file = args.store_source_file or bool(config.get("store_source_file", False))
            if store_source_file:
                attachments_dir = args.attachments_dir or configured_value(config, "attachments_dir")
                attachment_id = store.attach_source_file(
                    bill_id,
                    args.input,
                    Path(attachments_dir) if attachments_dir else None,
                )
                storage_messages.append(f"Stored source file as attachment_id {attachment_id}.")
        if storage_messages:
            comparison["storage_messages"] = storage_messages
    except BillExtractionError as exc:
        print(f"Bill extraction failed: {exc}", file=sys.stderr)
        raise SystemExit(2)
    finally:
        if "store" in locals() and store:
            store.close()

    if args.save_bill_json:
        args.save_bill_json.parent.mkdir(parents=True, exist_ok=True)
        args.save_bill_json.write_text(json.dumps(bill, indent=2), encoding="utf-8")
    if args.save_ocr_text and ocr_text:
        args.save_ocr_text.parent.mkdir(parents=True, exist_ok=True)
        args.save_ocr_text.write_text(ocr_text, encoding="utf-8")

    output = {
        "bill": bill,
        "comparison": comparison,
        "extraction_flags": extraction_flags,
    }
    if args.include_ocr_text:
        output["ocr_text"] = ocr_text
    if args.json:
        print(json.dumps(output, indent=2))
    else:
        print(render_extraction_plain(bill, comparison, extraction_flags, args.plain_language))


if __name__ == "__main__":
    main()
