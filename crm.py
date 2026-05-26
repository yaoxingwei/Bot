"""
Customer Relationship Management (CRM) module.

Tracks every customer interaction with:
- Star rating (1-5) based on transaction behavior
- Tags (lead, active, hot, deal-closed, returned, VIP)
- Last contact time for auto-greeting
- Chat message count and compression flag
- Full conversation log
- Notes and order history

Data stored in bot/crm_data/ SQLite (separate from wacli's store).
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# ── Schema ──────────────────────────────────────────────────────────

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS customers (
    jid TEXT PRIMARY KEY,
    phone TEXT,
    name TEXT,
    alias TEXT,
    first_contact_ts INTEGER NOT NULL DEFAULT 0,
    last_contact_ts INTEGER NOT NULL DEFAULT 0,
    last_message_ts INTEGER NOT NULL DEFAULT 0,
    last_message_text TEXT DEFAULT '',
    message_count INTEGER NOT NULL DEFAULT 0,
    star_rating INTEGER NOT NULL DEFAULT 0,
    tags TEXT DEFAULT '[]',
    notes TEXT DEFAULT '',
    order_count INTEGER NOT NULL DEFAULT 0,
    total_order_value REAL NOT NULL DEFAULT 0.0,
    compressed INTEGER NOT NULL DEFAULT 0,
    compression_info TEXT DEFAULT '',
    last_greeting_ts INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    jid TEXT NOT NULL,
    msg_id TEXT NOT NULL,
    ts INTEGER NOT NULL,
    from_me INTEGER NOT NULL DEFAULT 0,
    text TEXT DEFAULT '',
    media_type TEXT DEFAULT '',
    compressed INTEGER NOT NULL DEFAULT 0,
    original_length INTEGER NOT NULL DEFAULT 0,
    UNIQUE(jid, msg_id),
    FOREIGN KEY (jid) REFERENCES customers(jid) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_conv_jid_ts ON conversations(jid, ts);
CREATE INDEX IF NOT EXISTS idx_conv_ts ON conversations(ts);
CREATE INDEX IF NOT EXISTS idx_cust_star ON customers(star_rating);
CREATE INDEX IF NOT EXISTS idx_cust_last_contact ON customers(last_contact_ts);
"""

# ── Star rating logic ───────────────────────────────────────────────

STAR_RULES: list[tuple[str, int]] = [
    # (tag condition, stars to add)
    ("deal-closed", 3),
    ("hot", 2),
    ("returned", 1),
    ("active", 0),
]


def compute_star_rating(tags: list[str], order_count: int, total_order_value: float, message_count: int) -> int:
    """
    Compute star rating 1-5 based on customer engagement.

    1★ = lead (first contact, no orders)
    2★ = active (multiple conversations, engaged)
    3★ = hot (negotiating, asking prices, close to deal)
    4★ = verified buyer (has placed orders)
    5★ = VIP (high-value repeat customer)
    """
    tag_set = set(t.lower() for t in tags)

    if "vip" in tag_set or (order_count >= 3 and total_order_value > 10000):
        return 5
    if "deal-closed" in tag_set or order_count >= 1:
        return 4
    if "hot" in tag_set or message_count > 50:
        return 3
    if "active" in tag_set or message_count > 10:
        return 2
    return 1


# ── Tag helpers ─────────────────────────────────────────────────────

DEFAULT_TAGS = ["lead"]

LEAD_TAG_KEYWORDS = {
    "en": ["price", "quote", "how much", "cost", "sample", "order", "buy", "product"],
    "zh": ["价格", "多少钱", "报价", "样品", "下单", "购买", "产品"],
}

HOT_TAG_KEYWORDS = {
    "en": ["order", "po", "purchase order", "payment", "paid", "invoice", "delivery", "ship"],
    "zh": ["订单", "采购单", "付款", "已付", "发票", "发货", "物流"],
}

DEAL_TAG_KEYWORDS = {
    "en": ["paid", "payment received", "payment made", "payment done", "payment completed",
           "confirmed", "order confirmed", "deal", "po", "purchase order", "invoice paid",
           "thank you for the order", "payment has been made", "payment has been sent"],
    "zh": ["已付款", "付款了", "已付", "成交", "确认订单", "订单确认", "下单了", "采购单", "打款", "尾款已付"],
}


def detect_tags_from_message(text: str, current_tags: list[str]) -> list[str]:
    """Update customer tags based on message content."""
    tag_set = set(t.lower() for t in current_tags) | set(DEFAULT_TAGS)
    text_lower = text.lower()

    # Check deal keywords
    for words in DEAL_TAG_KEYWORDS.values():
        for w in words:
            if w in text_lower:
                tag_set.discard("lead")
                tag_set.add("deal-closed")
                break

    # Check hot keywords
    for words in HOT_TAG_KEYWORDS.values():
        for w in words:
            if w in text_lower:
                tag_set.discard("lead")
                tag_set.add("hot")
                break

    # Check lead keywords
    for words in LEAD_TAG_KEYWORDS.values():
        for w in words:
            if w in text_lower:
                tag_set.add("active")
                break

    return sorted(tag_set)


# ── CRM Database ────────────────────────────────────────────────────


class CRMDB:
    """SQLite-backed CRM for customer tracking."""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "crm.db"
        self._conn: sqlite3.Connection | None = None
        self._init_db()

    def _init_db(self) -> None:
        conn = self._get_conn()
        conn.executescript(SCHEMA_SQL)
        conn.commit()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(self.db_path))
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
        return self._conn

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ── Customer CRUD ────────────────────────────────────────────────

    def get_or_create_customer(self, jid: str, phone: str = "", name: str = "") -> dict[str, Any]:
        """Get customer by JID, creating if not exists."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM customers WHERE jid = ?", (jid,)
        ).fetchone()

        if row:
            # Update name/phone if provided
            if name or phone:
                updates = []
                params = []
                if name:
                    updates.append("name = COALESCE(NULLIF(?, ''), name)")
                    params.append(name)
                if phone:
                    updates.append("phone = COALESCE(NULLIF(?, ''), phone)")
                    params.append(phone)
                if updates:
                    params.append(jid)
                    conn.execute(
                        f"UPDATE customers SET {', '.join(updates)}, updated_at = strftime('%s','now') WHERE jid = ?",
                        params,
                    )
                    conn.commit()
            return dict(row)

        now = int(time.time())
        conn.execute(
            """INSERT INTO customers (jid, phone, name, first_contact_ts, last_contact_ts,
               last_message_ts, star_rating, tags, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
            (jid, phone, name, now, now, now, json.dumps(DEFAULT_TAGS), now, now),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM customers WHERE jid = ?", (jid,)).fetchone()
        return dict(row)

    def update_customer_after_message(
        self, jid: str, text: str, from_me: bool, phone: str = "", name: str = "",
    ) -> dict[str, Any]:
        """Update customer state after receiving or sending a message."""
        conn = self._get_conn()
        customer = self.get_or_create_customer(jid, phone, name)
        now = int(time.time())

        # Update contact timestamps
        conn.execute(
            """UPDATE customers SET
               last_contact_ts = MAX(last_contact_ts, ?),
               last_message_ts = ?,
               last_message_text = ?,
               message_count = message_count + 1,
               updated_at = ?
               WHERE jid = ?""",
            (now, now, text[:500], now, jid),
        )

        # Update tags based on message content
        if not from_me:
            current_tags = json.loads(customer.get("tags", "[]"))
            new_tags = detect_tags_from_message(text, current_tags)
            if set(new_tags) != set(current_tags):
                conn.execute(
                    "UPDATE customers SET tags = ?, updated_at = strftime('%s','now') WHERE jid = ?",
                    (json.dumps(new_tags), jid),
                )
                customer["tags"] = json.loads(json.dumps(new_tags))

        # Recompute star rating
        customer = self.get_customer(jid)
        new_star = compute_star_rating(
            json.loads(customer.get("tags", "[]")),
            customer.get("order_count", 0),
            customer.get("total_order_value", 0.0),
            customer.get("message_count", 0),
        )
        if new_star != customer.get("star_rating", 0):
            conn.execute(
                "UPDATE customers SET star_rating = ?, updated_at = strftime('%s','now') WHERE jid = ?",
                (new_star, jid),
            )

        conn.commit()
        return self.get_customer(jid)

    def get_customer(self, jid: str) -> dict[str, Any] | None:
        """Get customer by JID."""
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM customers WHERE jid = ?", (jid,)).fetchone()
        return dict(row) if row else None

    def get_all_customers(self) -> list[dict[str, Any]]:
        """Get all customers, ordered by last contact descending."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM customers ORDER BY last_contact_ts DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def search_customers(self, query: str) -> list[dict[str, Any]]:
        """Search customers by name, phone, JID, or notes."""
        conn = self._get_conn()
        like = f"%{query}%"
        rows = conn.execute(
            """SELECT * FROM customers WHERE
               name LIKE ? OR phone LIKE ? OR jid LIKE ? OR notes LIKE ? OR alias LIKE ?
               ORDER BY last_contact_ts DESC""",
            (like, like, like, like, like),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_customer_notes(self, jid: str, notes: str) -> None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE customers SET notes = ?, updated_at = strftime('%s','now') WHERE jid = ?",
            (notes, jid),
        )
        conn.commit()

    def update_customer_rating(self, jid: str, rating: int) -> None:
        """Manually set star rating (1-5)."""
        rating = max(1, min(5, rating))
        conn = self._get_conn()
        conn.execute(
            "UPDATE customers SET star_rating = ?, updated_at = strftime('%s','now') WHERE jid = ?",
            (rating, jid),
        )
        conn.commit()

    def record_order(self, jid: str, value: float) -> None:
        """Record a closed deal / order."""
        conn = self._get_conn()
        conn.execute(
            """UPDATE customers SET
               order_count = order_count + 1,
               total_order_value = total_order_value + ?,
               updated_at = strftime('%s','now')
               WHERE jid = ?""",
            (value, jid),
        )
        # Auto-update tags
        tags = json.loads(
            conn.execute("SELECT tags FROM customers WHERE jid = ?", (jid,)).fetchone()["tags"]
        )
        tags = list(set(t.lower() for t in tags) | {"deal-closed"})
        if "lead" in tags:
            tags.remove("lead")
        conn.execute(
            "UPDATE customers SET tags = ? WHERE jid = ?",
            (json.dumps(sorted(tags)), jid),
        )
        conn.commit()

        # Recompute star rating after order
        customer = self.get_customer(jid)
        new_star = compute_star_rating(
            json.loads(customer.get("tags", "[]")),
            customer.get("order_count", 0),
            customer.get("total_order_value", 0.0),
            customer.get("message_count", 0),
        )
        conn.execute(
            "UPDATE customers SET star_rating = ?, updated_at = strftime('%s','now') WHERE jid = ?",
            (new_star, jid),
        )
        conn.commit()

    def add_tag(self, jid: str, tag: str) -> None:
        """Add a single tag to a customer."""
        conn = self._get_conn()
        row = conn.execute("SELECT tags FROM customers WHERE jid = ?", (jid,)).fetchone()
        if not row:
            return
        tags = set(json.loads(row["tags"]))
        tags.add(tag.lower())
        conn.execute(
            "UPDATE customers SET tags = ?, updated_at = strftime('%s','now') WHERE jid = ?",
            (json.dumps(sorted(tags)), jid),
        )
        conn.commit()

    def remove_tag(self, jid: str, tag: str) -> None:
        conn = self._get_conn()
        row = conn.execute("SELECT tags FROM customers WHERE jid = ?", (jid,)).fetchone()
        if not row:
            return
        tags = set(json.loads(row["tags"]))
        tags.discard(tag.lower())
        conn.execute(
            "UPDATE customers SET tags = ?, updated_at = strftime('%s','now') WHERE jid = ?",
            (json.dumps(sorted(tags)), jid),
        )
        conn.commit()

    # ── Conversation Management ──────────────────────────────────────

    def add_message(
        self, jid: str, msg_id: str, text: str, from_me: bool,
        ts: int | None = None, media_type: str = "",
    ) -> None:
        """Store a message in conversation history."""
        conn = self._get_conn()
        now = ts or int(time.time())
        try:
            conn.execute(
                """INSERT OR IGNORE INTO conversations
                   (jid, msg_id, ts, from_me, text, media_type, original_length)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (jid, msg_id, now, 1 if from_me else 0, text[:5000], media_type, len(text)),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            pass

    def get_conversation(
        self, jid: str, limit: int = 100, offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Get conversation history for a customer."""
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT * FROM conversations
               WHERE jid = ? AND compressed = 0
               ORDER BY ts DESC LIMIT ? OFFSET ?""",
            (jid, limit, offset),
        ).fetchall()
        msgs = [dict(r) for r in rows]
        msgs.reverse()  # chronological order
        return msgs

    def count_conversation_messages(self, jid: str) -> int:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM conversations WHERE jid = ? AND compressed = 0",
            (jid,),
        ).fetchone()
        return row["cnt"] if row else 0

    def get_conversation_chars(self, jid: str) -> int:
        conn = self._get_conn()
        row = conn.execute(
            "SELECT COALESCE(SUM(original_length), 0) as total FROM conversations WHERE jid = ? AND compressed = 0",
            (jid,),
        ).fetchone()
        return row["total"] if row else 0

    # ── Compression ──────────────────────────────────────────────────

    def get_stale_customers(
        self, days: int = 7, limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Get customers not contacted in N days, for auto-greeting."""
        conn = self._get_conn()
        cutoff = int(time.time()) - days * 86400
        rows = conn.execute(
            """SELECT * FROM customers
               WHERE last_contact_ts < ?
               AND last_message_ts > 0
               ORDER BY last_contact_ts ASC
               LIMIT ?""",
            (cutoff, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_customers_needing_compression(
        self, max_chars: int = 4000, limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Find customers whose conversation exceeds the compression threshold."""
        conn = self._get_conn()
        rows = conn.execute(
            """SELECT c.*, COALESCE(SUM(co.original_length), 0) as total_chars
               FROM customers c
               LEFT JOIN conversations co ON co.jid = c.jid AND co.compressed = 0
               WHERE c.compressed = 0
               GROUP BY c.jid
               HAVING total_chars > ?
               ORDER BY total_chars DESC
               LIMIT ?""",
            (max_chars, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_compressed(
        self, jid: str, summary: str, original_chars: int,
    ) -> None:
        """Mark old messages as compressed, keeping only summary."""
        conn = self._get_conn()
        now = int(time.time())

        # Mark existing messages as compressed
        conn.execute(
            "UPDATE conversations SET compressed = 1 WHERE jid = ? AND compressed = 0",
            (jid,),
        )

        # Add the summary as a special compressed entry
        conn.execute(
            """INSERT OR IGNORE INTO conversations
               (jid, msg_id, ts, from_me, text, media_type, compressed, original_length)
               VALUES (?, ?, ?, 1, ?, 'compressed_summary', 1, ?)""",
            (jid, f"compressed_{now}", now, summary, original_chars),
        )

        conn.execute(
            """UPDATE customers SET
               compressed = 1,
               compression_info = ?,
               updated_at = strftime('%s','now')
               WHERE jid = ?""",
            (json.dumps({"summarized_at": now, "original_chars": original_chars}), jid),
        )
        conn.commit()

    # ── Export ───────────────────────────────────────────────────────

    def export_csv(self, output_path: str | Path) -> str:
        """Export all customers to a CSV file."""
        customers = self.get_all_customers()
        path = Path(output_path)

        with path.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow([
                "JID", "Phone", "Name", "Alias", "Star Rating",
                "Tags", "Message Count", "Order Count",
                "Total Order Value", "Last Contact",
                "Days Since Contact", "Notes", "Compressed",
            ])
            now = int(time.time())
            for c in customers:
                last_ts = c.get("last_contact_ts", 0)
                days_since = (now - last_ts) // 86400 if last_ts else -1
                writer.writerow([
                    c.get("jid", ""),
                    c.get("phone", ""),
                    c.get("name", ""),
                    c.get("alias", ""),
                    c.get("star_rating", 0),
                    ", ".join(json.loads(c.get("tags", "[]"))),
                    c.get("message_count", 0),
                    c.get("order_count", 0),
                    c.get("total_order_value", 0.0),
                    datetime.fromtimestamp(last_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if last_ts else "",
                    days_since if days_since >= 0 else "",
                    c.get("notes", ""),
                    "Yes" if c.get("compressed") else "No",
                ])

        return str(path)

    def export_summary(self) -> str:
        """Generate a plain-text summary table of all customers."""
        customers = self.get_all_customers()
        now = int(time.time())
        lines = [
            f"{'Name':<20} {'Rating':<8} {'Tags':<25} {'Messages':<10} {'Orders':<8} {'Last Contact':<20} {'Status'}",
            "-" * 120,
        ]
        for c in customers:
            name = (c.get("name") or c.get("phone") or c.get("jid", "")[:20])
            rating = "★" * c.get("star_rating", 0) + "☆" * (5 - c.get("star_rating", 0))
            tags = ", ".join(json.loads(c.get("tags", "[]")))
            msgs = c.get("message_count", 0)
            orders = c.get("order_count", 0)
            last_ts = c.get("last_contact_ts", 0)
            last_str = datetime.fromtimestamp(last_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if last_ts else "never"
            days = (now - last_ts) // 86400 if last_ts else 0
            status = f"inactive {days}d" if days > 7 else "active"

            lines.append(
                f"{name[:20]:<20} {rating:<8} {tags[:25]:<25} {msgs:<10} {orders:<8} {last_str:<20} {status}"
            )

        return "\n".join(lines)
