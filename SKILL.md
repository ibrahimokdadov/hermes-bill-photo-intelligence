---
name: hermes-bill-photo-intelligence
description: Use when Hermes needs to understand bill or receipt photos, extract structured line items, compare them with historical bill data, and explain the result in plain language.
---

# Hermes Bill Photo Intelligence

Use this skill when the user gives Hermes a bill, receipt, invoice, utility statement, or OCR text and asks what it is, what items are on it, or how it compares to past bills.

## Data Handling

- Keep extracted records focused on merchant, date, category, item names, quantities, prices, taxes, fees, total, currency, and confidence.
- Save source files only when attachment storage is enabled.
- Use confidence scores and extraction flags before saving uncertain records.

## Workflow

1. Ingest the photo, PDF page, attachment, OCR text, or manually entered bill data.
2. Extract structured fields:
   - merchant, bill type, date, currency, subtotal, tax, fees, discounts, total
   - line items with item name, quantity, unit price, total, and confidence
3. Normalize names and categories so "A4 paper box" and "printer paper A4" can match the same history item.
4. Compare with historical records by merchant, category, recurring charge, item name, and total.
5. Flag meaningful differences:
   - price increases or decreases
   - duplicate or repeated bills
   - missing or new items
   - unusual fees, taxes, or totals
   - recurring bill drift
6. Explain the result in the user's preferred style.

## Full Local Photo/PDF Pipeline

Use `scripts/process_bill.py` for random bill images, text PDFs, scanned PDFs, OCR text files, or already-extracted JSON:

```bash
python scripts/process_bill.py --input path/to/bill.png --history assets/dummy_history.csv --plain-language
```

Useful options:

```bash
python scripts/process_bill.py \
  --input path/to/bill.pdf \
  --history path/to/history.csv \
  --save-bill-json out/extracted_bill.json \
  --save-ocr-text out/debug_ocr.txt \
  --json
```

The script is local-first and requires no API key. It uses:

- `tesseract` for image OCR.
- `pdftotext` for text PDFs.
- `pdftoppm` plus `tesseract` for scanned PDFs.
- Heuristic parsing for merchant, date, totals, currency, and line items.
- `analyze_bill.py` for historical comparison.

## Storage Options

The default storage mode is CSV, which is useful for demos and simple tests:

```bash
python scripts/process_bill.py \
  --input path/to/bill.png \
  --history assets/dummy_history.csv
```

For persistent local history, use SQLite:

```bash
python scripts/process_bill.py \
  --input path/to/bill.png \
  --storage sqlite \
  --db-path data/hermes_bills.db \
  --import-history-csv assets/dummy_history.csv \
  --save-to-db
```

SQLite creates two tables:

- `bills`: merchant, bill type, date, currency, subtotal, tax, fees, discounts, total, source, and field confidence.
- `bill_items`: item name, category, quantity, unit price, line total, and confidence.
- `bill_attachments`: optional original file reference, stored path, MIME type, SHA-256 hash, and file size.

To also store the original bill image/PDF/file, opt in with:

```bash
python scripts/process_bill.py \
  --input path/to/bill.png \
  --storage sqlite \
  --db-path data/hermes_bills.db \
  --save-to-db \
  --store-source-file \
  --attachments-dir data/attachments
```

This copies the source file to the attachments directory and records metadata in SQLite. It does not store source files unless `--store-source-file` is used or `store_source_file` is enabled in config.

Users can also configure SQLite with JSON:

```bash
python scripts/process_bill.py \
  --input path/to/bill.png \
  --config configs/sqlite.example.json
```

Keep raw photos out of storage by default. Store extracted structured records first, and store the original source file only when auditability is needed.

Random bills vary a lot, so treat the result as a best-effort extraction. Use confidence scores and extraction flags to decide when Hermes should ask the user to confirm a clearer image, total, date, or line item.

## Structured Data Analyzer

For demos, tests, or environments without OCR/vision tools, run:

```bash
python scripts/analyze_bill.py --bill assets/dummy_bills/office_supplies_bill.json --history assets/dummy_history.csv --plain-language
```

This accepts already-extracted JSON and compares it with historical CSV data.

## Output Shape

Return both a short explanation and structured JSON when possible:

```json
{
  "summary": "This is an office supplies invoice with 4 items. The total is $610.00.",
  "items": [],
  "comparisons": [],
  "flags": [],
  "confidence": 0.91
}
```

See `references/extraction_schema.md` for the extraction fields and confidence guidance.
