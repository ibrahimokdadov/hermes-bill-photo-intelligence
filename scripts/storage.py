#!/usr/bin/env python3
"""Storage adapters for Hermes bill history."""

from __future__ import annotations

import csv
import hashlib
import json
import mimetypes
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class HistoryRow:
    date: str
    merchant: str
    bill_type: str
    category: str
    item: str
    quantity: float
    unit_price: float
    line_total: float
    currency: str


def load_history_csv(path: Path) -> list[HistoryRow]:
    with path.open(newline="", encoding="utf-8") as handle:
        return [
            HistoryRow(
                date=row["date"],
                merchant=row["merchant"],
                bill_type=row["bill_type"],
                category=row["category"],
                item=row["item"],
                quantity=float(row["quantity"]),
                unit_price=float(row["unit_price"]),
                line_total=float(row["line_total"]),
                currency=row["currency"],
            )
            for row in csv.DictReader(handle)
        ]


class SqliteBillStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.init_schema()

    def close(self) -> None:
        self.connection.close()

    def init_schema(self) -> None:
        self.connection.executescript(
            """
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                merchant TEXT NOT NULL,
                bill_type TEXT NOT NULL,
                bill_date TEXT,
                currency TEXT NOT NULL DEFAULT 'USD',
                subtotal REAL NOT NULL DEFAULT 0,
                tax REAL NOT NULL DEFAULT 0,
                fees REAL NOT NULL DEFAULT 0,
                discounts REAL NOT NULL DEFAULT 0,
                total REAL NOT NULL DEFAULT 0,
                source TEXT,
                field_confidence_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS bill_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                item_name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'uncategorized',
                quantity REAL NOT NULL DEFAULT 1,
                unit_price REAL NOT NULL DEFAULT 0,
                line_total REAL NOT NULL DEFAULT 0,
                confidence REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS bill_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                original_name TEXT NOT NULL,
                stored_path TEXT NOT NULL,
                mime_type TEXT,
                sha256 TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_bills_lookup
                ON bills (merchant, bill_type, bill_date);

            CREATE INDEX IF NOT EXISTS idx_bill_items_lookup
                ON bill_items (item_name, category);

            CREATE INDEX IF NOT EXISTS idx_bill_attachments_bill_id
                ON bill_attachments (bill_id);
            """
        )
        self.connection.commit()

    def import_history_rows(self, rows: list[HistoryRow]) -> int:
        inserted = 0
        with self.connection:
            for row in rows:
                existing = self.connection.execute(
                    """
                    SELECT i.id
                    FROM bill_items i
                    JOIN bills b ON b.id = i.bill_id
                    WHERE b.source = ?
                      AND b.merchant = ?
                      AND b.bill_type = ?
                      AND COALESCE(b.bill_date, '') = ?
                      AND i.item_name = ?
                      AND i.quantity = ?
                      AND i.unit_price = ?
                      AND i.line_total = ?
                    LIMIT 1
                    """,
                    (
                        "imported-history-csv",
                        row.merchant,
                        row.bill_type,
                        row.date,
                        row.item,
                        row.quantity,
                        row.unit_price,
                        row.line_total,
                    ),
                ).fetchone()
                if existing:
                    continue
                cursor = self.connection.execute(
                    """
                    INSERT INTO bills (
                        merchant, bill_type, bill_date, currency, subtotal, total, source
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row.merchant,
                        row.bill_type,
                        row.date,
                        row.currency,
                        row.line_total,
                        row.line_total,
                        "imported-history-csv",
                    ),
                )
                self.connection.execute(
                    """
                    INSERT INTO bill_items (
                        bill_id, item_name, category, quantity, unit_price, line_total, confidence
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cursor.lastrowid,
                        row.item,
                        row.category,
                        row.quantity,
                        row.unit_price,
                        row.line_total,
                        1.0,
                    ),
                )
                inserted += 1
        return inserted

    def save_bill(self, bill: dict[str, Any]) -> int:
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO bills (
                    merchant, bill_type, bill_date, currency, subtotal, tax, fees,
                    discounts, total, source, field_confidence_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bill.get("merchant", "Unknown merchant"),
                    bill.get("bill_type", "bill"),
                    bill.get("date", ""),
                    bill.get("currency", "USD"),
                    float(bill.get("subtotal") or 0),
                    float(bill.get("tax") or 0),
                    float(bill.get("fees") or 0),
                    float(bill.get("discounts") or 0),
                    float(bill.get("total") or 0),
                    bill.get("source"),
                    json.dumps(bill.get("field_confidence", {}), sort_keys=True),
                ),
            )
            bill_id = int(cursor.lastrowid)
            for item in bill.get("items", []):
                self.connection.execute(
                    """
                    INSERT INTO bill_items (
                        bill_id, item_name, category, quantity, unit_price, line_total, confidence
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bill_id,
                        item.get("name", "Unknown item"),
                        item.get("category", "uncategorized"),
                        float(item.get("quantity") or 1),
                        float(item.get("unit_price") or 0),
                        float(item.get("line_total") or 0),
                        float(item.get("confidence") or 0),
                    ),
                )
        return bill_id

    def attach_source_file(self, bill_id: int, source_path: Path, attachments_dir: Path | None = None) -> int:
        if not source_path.exists() or not source_path.is_file():
            raise FileNotFoundError(f"Source file does not exist: {source_path}")

        destination_dir = attachments_dir or (self.path.parent / "attachments")
        destination_dir.mkdir(parents=True, exist_ok=True)

        digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
        suffix = source_path.suffix.lower()
        stored_name = f"bill-{bill_id}-{digest[:12]}{suffix}"
        stored_path = destination_dir / stored_name
        if not stored_path.exists():
            shutil.copy2(source_path, stored_path)

        size_bytes = stored_path.stat().st_size
        mime_type = mimetypes.guess_type(source_path.name)[0]
        with self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO bill_attachments (
                    bill_id, original_name, stored_path, mime_type, sha256, size_bytes
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    bill_id,
                    source_path.name,
                    str(stored_path),
                    mime_type,
                    digest,
                    size_bytes,
                ),
            )
        return int(cursor.lastrowid)

    def load_history(self) -> list[HistoryRow]:
        rows = self.connection.execute(
            """
            SELECT
                b.bill_date AS date,
                b.merchant,
                b.bill_type,
                i.category,
                i.item_name AS item,
                i.quantity,
                i.unit_price,
                i.line_total,
                b.currency
            FROM bill_items i
            JOIN bills b ON b.id = i.bill_id
            ORDER BY b.bill_date, b.id, i.id
            """
        ).fetchall()
        return [
            HistoryRow(
                date=row["date"] or "",
                merchant=row["merchant"],
                bill_type=row["bill_type"],
                category=row["category"],
                item=row["item"],
                quantity=float(row["quantity"]),
                unit_price=float(row["unit_price"]),
                line_total=float(row["line_total"]),
                currency=row["currency"],
            )
            for row in rows
        ]


def load_storage_config(path: Path | None) -> dict[str, Any]:
    if not path:
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
