# Hermes Bill Photo Intelligence

Hermes Bill Photo Intelligence is a local Codex skill for extracting structured data from bills, receipts, invoices, utility statements, OCR text, and PDFs. It identifies bill fields, extracts line items, compares them with saved history, and can persist results in CSV-backed workflows or SQLite.

## Features

- OCR for images with `tesseract`
- Text PDF extraction with `pdftotext`
- Scanned PDF extraction with `pdftoppm` and `tesseract`
- Heuristic parsing for merchant, bill type, date, currency, totals, taxes, fees, discounts, and line items
- Historical comparison for price changes, new items, unusual totals, and lower-confidence extraction results
- CSV history support for simple demos
- SQLite storage for local bill history
- Optional source-file attachment storage with SHA-256 metadata

## Requirements

Python 3.10 or newer is recommended.

Install system tools for photo/PDF extraction:

```bash
brew install tesseract poppler
```

The structured JSON analyzer does not require OCR tools.

## Install As A Codex Skill

Copy this folder into your Codex skills directory:

```bash
mkdir -p ~/.codex/skills
cp -R hermes-bill-photo-intelligence ~/.codex/skills/
```

Restart Codex after installing so the skill list refreshes.

## Quick Start

Run a structured demo bill against the sample CSV history:

```bash
cd hermes-bill-photo-intelligence
python3 scripts/analyze_bill.py \
  --bill assets/dummy_bills/office_supplies_bill.json \
  --history assets/dummy_history.csv \
  --plain-language
```

Process an image, PDF, text file, or extracted JSON:

```bash
python3 scripts/process_bill.py \
  --input path/to/bill.png \
  --history assets/dummy_history.csv \
  --plain-language
```

Print machine-readable output:

```bash
python3 scripts/process_bill.py \
  --input path/to/bill.pdf \
  --history assets/dummy_history.csv \
  --json
```

Save the extracted bill as JSON:

```bash
python3 scripts/process_bill.py \
  --input path/to/bill.png \
  --history assets/dummy_history.csv \
  --save-bill-json out/extracted_bill.json
```

## SQLite Storage

Use SQLite when you want persistent local history:

```bash
python3 scripts/process_bill.py \
  --input path/to/bill.png \
  --storage sqlite \
  --db-path data/hermes_bills.db \
  --import-history-csv assets/dummy_history.csv \
  --save-to-db
```

Use the example config instead of flags:

```bash
python3 scripts/process_bill.py \
  --input path/to/bill.png \
  --config configs/sqlite.example.json
```

The SQLite database contains:

- `bills`: bill-level fields and confidence metadata
- `bill_items`: extracted line items
- `bill_attachments`: optional source-file references

## Optional Source File Storage

To copy the original input file into an attachments folder and store its metadata:

```bash
python3 scripts/process_bill.py \
  --input path/to/bill.png \
  --storage sqlite \
  --db-path data/hermes_bills.db \
  --save-to-db \
  --store-source-file \
  --attachments-dir data/attachments
```

Attachment metadata includes original filename, stored path, MIME type, SHA-256 hash, and file size.

## Input Formats

Supported inputs:

- `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.bmp`, `.webp`
- `.pdf`
- `.txt`, `.ocr`
- extracted bill `.json`

## History CSV Format

CSV history rows use this shape:

```csv
date,merchant,bill_type,category,item,quantity,unit_price,line_total,currency
2026-05-01,North Star Office Supply,office supplies invoice,office supplies,Printer paper A4,5,18.00,90.00,USD
```

## Development Checks

```bash
python3 -m py_compile scripts/analyze_bill.py scripts/process_bill.py scripts/storage.py
python3 scripts/analyze_bill.py --bill assets/dummy_bills/office_supplies_bill.json --history assets/dummy_history.csv
python3 scripts/process_bill.py --input assets/dummy_bills/office_supplies_bill.json --history assets/dummy_history.csv
```
