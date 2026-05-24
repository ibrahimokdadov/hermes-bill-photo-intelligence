# Bill Extraction Schema

Use this schema for the normalized bill record.

```json
{
  "merchant": "North Star Office Supply",
  "bill_type": "office supplies invoice",
  "date": "2026-05-21",
  "currency": "USD",
  "subtotal": 1780.0,
  "tax": 0.0,
  "fees": 0.0,
  "discounts": 0.0,
  "total": 1780.0,
  "items": [
    {
      "name": "Printer paper A4",
      "category": "office supplies",
      "quantity": 1,
      "unit_price": 260.0,
      "line_total": 260.0,
      "confidence": 0.94
    }
  ],
  "field_confidence": {
    "merchant": 0.95,
    "date": 0.9,
    "total": 0.98
  }
}
```

Comparison result fields:

```json
{
  "type": "price_change",
  "item": "Toner cartridge",
  "current": 375.0,
  "previous": 340.0,
  "delta": 35.0,
  "delta_percent": 10.29,
  "message": "Toner cartridge is $35.00 higher than last time."
}
```

Confidence guidance:

- `>= 0.90`: OK to summarize normally.
- `0.70-0.89`: mention uncertainty and ask the user to confirm before saving.
- `< 0.70`: do not save automatically; ask for a clearer image or manual confirmation.

SQLite storage tables:

```sql
CREATE TABLE bills (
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

CREATE TABLE bill_items (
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

CREATE TABLE bill_attachments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
  original_name TEXT NOT NULL,
  stored_path TEXT NOT NULL,
  mime_type TEXT,
  sha256 TEXT NOT NULL,
  size_bytes INTEGER NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```
