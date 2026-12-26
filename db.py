"""SQLite persistence layer for ImpulseLedger / BachatNiti."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "impulseledger.db"


def get_db_path() -> Path:
    custom = os.getenv("IMPULSELEDGER_DB_PATH", "").strip()
    return Path(custom) if custom else DEFAULT_DB_PATH


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(get_db_path()), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create tables if they do not exist."""
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS bills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                merchant TEXT NOT NULL DEFAULT 'Unknown Merchant',
                bill_type TEXT NOT NULL DEFAULT 'food_delivery',
                date TEXT DEFAULT '',
                time TEXT DEFAULT '',
                fees REAL NOT NULL DEFAULT 0,
                taxes REAL NOT NULL DEFAULT 0,
                discount REAL NOT NULL DEFAULT 0,
                printed_total REAL NOT NULL DEFAULT 0,
                computed_total REAL NOT NULL DEFAULT 0,
                difference REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'extracted',
                triage_source TEXT NOT NULL DEFAULT 'prism',
                is_replay INTEGER NOT NULL DEFAULT 0,
                month TEXT NOT NULL DEFAULT '',
                saved_name TEXT NOT NULL DEFAULT '',
                original_filename TEXT NOT NULL DEFAULT '',
                stored_path TEXT NOT NULL DEFAULT '',
                file_hash TEXT NOT NULL DEFAULT '',
                searchable_name TEXT NOT NULL DEFAULT '',
                merged_into_bill_id INTEGER DEFAULT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS monthly_baselines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                label TEXT NOT NULL,
                month TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT 'grocery',
                total_amount REAL NOT NULL DEFAULT 0,
                items_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bill_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                quantity REAL NOT NULL DEFAULT 1,
                amount REAL NOT NULL DEFAULT 0,
                category TEXT NOT NULL DEFAULT 'other',
                priority REAL NOT NULL DEFAULT 0,
                box_json TEXT DEFAULT 'null',
                confidence REAL DEFAULT NULL,
                flagged INTEGER NOT NULL DEFAULT 0,
                unit_price REAL NOT NULL DEFAULT 0,
                bucket TEXT NOT NULL DEFAULT 'Essential',
                review_status TEXT NOT NULL DEFAULT 'none',
                snooze_until TEXT DEFAULT '',
                low_confidence INTEGER NOT NULL DEFAULT 0,
                manual_override INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS verdicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                item_id INTEGER NOT NULL REFERENCES bill_items(id) ON DELETE CASCADE,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                worth_it TEXT NOT NULL,
                reason_tag TEXT DEFAULT '',
                transcript TEXT DEFAULT '',
                english_text TEXT DEFAULT '',
                explanation TEXT DEFAULT '',
                needs_followup INTEGER NOT NULL DEFAULT 0,
                followup_question TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id TEXT PRIMARY KEY,
                timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
                review_time TEXT NOT NULL DEFAULT '21:00',
                review_frequency TEXT NOT NULL DEFAULT 'daily',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS learned_patterns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                item_pattern TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'other',
                bucket TEXT NOT NULL DEFAULT 'Impulsive',
                reason_tag TEXT NOT NULL DEFAULT 'Other',
                hit_count INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, item_pattern)
            );

            CREATE TABLE IF NOT EXISTS rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                source_verdict_id INTEGER REFERENCES verdicts(id) ON DELETE SET NULL,
                bill_type TEXT NOT NULL DEFAULT 'food_delivery',
                category TEXT NOT NULL,
                reason TEXT NOT NULL,
                condition TEXT NOT NULL,
                time_window TEXT DEFAULT '',
                amount REAL NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rule_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_id INTEGER NOT NULL REFERENCES rules(id) ON DELETE CASCADE,
                bill_id INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
                result TEXT NOT NULL,
                estimate REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(bills)").fetchall()}
        for col_def in (
            ("month", "TEXT NOT NULL DEFAULT ''"),
            ("saved_name", "TEXT NOT NULL DEFAULT ''"),
            ("original_filename", "TEXT NOT NULL DEFAULT ''"),
            ("stored_path", "TEXT NOT NULL DEFAULT ''"),
            ("file_hash", "TEXT NOT NULL DEFAULT ''"),
            ("searchable_name", "TEXT NOT NULL DEFAULT ''"),
            ("merged_into_bill_id", "INTEGER DEFAULT NULL"),
            ("entry_type", "TEXT NOT NULL DEFAULT 'expense'"),
        ):
            if col_def[0] not in cols:
                conn.execute(f"ALTER TABLE bills ADD COLUMN {col_def[0]} {col_def[1]}")

        item_cols = {row["name"] for row in conn.execute("PRAGMA table_info(bill_items)").fetchall()}
        for col_def in (
            ("unit_price", "REAL NOT NULL DEFAULT 0"),
            ("bucket", "TEXT NOT NULL DEFAULT 'Essential'"),
            ("review_status", "TEXT NOT NULL DEFAULT 'none'"),
            ("snooze_until", "TEXT DEFAULT ''"),
            ("low_confidence", "INTEGER NOT NULL DEFAULT 0"),
            ("manual_override", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_def[0] not in item_cols:
                conn.execute(f"ALTER TABLE bill_items ADD COLUMN {col_def[0]} {col_def[1]}")

        verdict_cols = {row["name"] for row in conn.execute("PRAGMA table_info(verdicts)").fetchall()}
        for col_def in (
            ("explanation", "TEXT DEFAULT ''"),
            ("needs_followup", "INTEGER NOT NULL DEFAULT 0"),
            ("followup_question", "TEXT DEFAULT ''"),
        ):
            if col_def[0] not in verdict_cols:
                conn.execute(f"ALTER TABLE verdicts ADD COLUMN {col_def[0]} {col_def[1]}")

        pref_cols = {row["name"] for row in conn.execute("PRAGMA table_info(user_preferences)").fetchall()}
        for col_def in (
            ("display_name", "TEXT NOT NULL DEFAULT ''"),
            ("age", "INTEGER DEFAULT NULL"),
            ("spending_nickname", "TEXT NOT NULL DEFAULT ''"),
            ("preferred_language", "TEXT NOT NULL DEFAULT 'auto'"),
        ):
            if col_def[0] not in pref_cols:
                conn.execute(f"ALTER TABLE user_preferences ADD COLUMN {col_def[0]} {col_def[1]}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS category_budgets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                category TEXT NOT NULL,
                monthly_limit REAL NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                UNIQUE(user_id, category)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS udhaar_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                person_name TEXT NOT NULL,
                amount REAL NOT NULL DEFAULT 0,
                direction TEXT NOT NULL DEFAULT 'lent',
                note TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS savings_goals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                title TEXT NOT NULL,
                target_amount REAL NOT NULL DEFAULT 0,
                saved_amount REAL NOT NULL DEFAULT 0,
                target_date TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_cache (
                user_id TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, cache_key)
            )
            """
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_bill(
    user_id: str,
    merchant: str,
    bill_type: str,
    date: str,
    time: str,
    fees: float,
    taxes: float,
    discount: float,
    printed_total: float,
    computed_total: float,
    difference: float,
    items: list[dict[str, Any]],
    triage_source: str = "prism",
    is_replay: bool = False,
    month: str = "",
    original_filename: str = "",
    stored_path: str = "",
    file_hash: str = "",
    searchable_name: str = "",
    entry_type: str = "expense",
) -> int:
    derived_month = month or (date[:7] if len(date) >= 7 else datetime.now(timezone.utc).strftime("%Y-%m"))
    clean_entry_type = "income" if str(entry_type).lower() == "income" else "expense"
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO bills (
                user_id, merchant, bill_type, date, time,
                fees, taxes, discount, printed_total, computed_total, difference,
                status, triage_source, is_replay, month,
                original_filename, stored_path, file_hash, searchable_name, entry_type, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                merchant,
                bill_type,
                date,
                time,
                fees,
                taxes,
                discount,
                printed_total,
                computed_total,
                difference,
                triage_source,
                1 if is_replay else 0,
                derived_month,
                original_filename,
                stored_path,
                file_hash,
                searchable_name,
                clean_entry_type,
                _now_iso(),
            ),
        )
        bill_id = int(cur.lastrowid)
        for item in items:
            qty = float(item.get("quantity", 1) or 1)
            amt = float(item.get("amount", 0) or 0)
            unit_p = float(item.get("unit_price") or (round(amt / qty, 2) if qty else amt))
            conf = item.get("confidence")
            low_conf = 1 if (item.get("low_confidence") or (conf is not None and float(conf) < 0.75)) else 0
            conn.execute(
                """
                INSERT INTO bill_items (
                    bill_id, name, quantity, amount, category,
                    priority, box_json, confidence, flagged,
                    unit_price, bucket, review_status, low_confidence, manual_override
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bill_id,
                    str(item.get("name", "Item")),
                    qty,
                    amt,
                    str(item.get("category", "other")),
                    float(item.get("priority", 0) or 0),
                    json.dumps(item.get("box")),
                    conf,
                    1 if item.get("flagged") else 0,
                    unit_p,
                    str(item.get("bucket", "Essential")),
                    str(item.get("review_status", "none")),
                    low_conf,
                    1 if item.get("manual_override") else 0,
                ),
            )
    return bill_id


def find_duplicate_bill(user_id: str, file_hash: str) -> dict[str, Any] | None:
    if not file_hash:
        return None
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, merchant, date, computed_total, searchable_name FROM bills WHERE user_id = ? AND file_hash = ? ORDER BY id DESC LIMIT 1",
            (user_id, file_hash),
        ).fetchone()
    return dict(row) if row else None


def get_bill_with_details(bill_id: int, user_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        bill_row = conn.execute(
            "SELECT * FROM bills WHERE id = ? AND user_id = ?",
            (bill_id, user_id),
        ).fetchone()
        if not bill_row:
            return None
        bill = dict(bill_row)
        bill["is_replay"] = bool(bill["is_replay"])

        items_rows = conn.execute(
            "SELECT * FROM bill_items WHERE bill_id = ? ORDER BY id ASC",
            (bill_id,),
        ).fetchall()
        items = []
        for row in items_rows:
            d = dict(row)
            d["box"] = json.loads(d.pop("box_json") or "null")
            d["flagged"] = bool(d["flagged"])
            items.append(d)

        verdicts_rows = conn.execute(
            "SELECT * FROM verdicts WHERE bill_id = ? ORDER BY id ASC",
            (bill_id,),
        ).fetchall()

        checks_rows = conn.execute(
            """
            SELECT rc.*, r.condition, r.category, r.reason, r.time_window
            FROM rule_checks rc
            JOIN rules r ON r.id = rc.rule_id
            WHERE rc.bill_id = ?
            ORDER BY rc.id ASC
            """,
            (bill_id,),
        ).fetchall()

        bill["items"] = items
        bill["verdicts"] = [dict(r) for r in verdicts_rows]
        bill["rule_checks"] = [dict(r) for r in checks_rows]
        return bill


def list_bills(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM bills WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["is_replay"] = bool(d["is_replay"])
            out.append(d)
        return out


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def update_bill_items_and_totals(
    bill_id: int,
    user_id: str,
    time: str,
    fees: float,
    taxes: float,
    discount: float,
    printed_total: float,
    computed_total: float,
    difference: float,
    items: list[dict[str, Any]],
) -> bool:
    with get_conn() as conn:
        owner = conn.execute(
            "SELECT id FROM bills WHERE id = ? AND user_id = ?",
            (bill_id, user_id),
        ).fetchone()
        if not owner:
            return False

        conn.execute(
            """
            UPDATE bills
            SET time = ?, fees = ?, taxes = ?, discount = ?,
                printed_total = ?, computed_total = ?, difference = ?
            WHERE id = ? AND user_id = ?
            """,
            (time, fees, taxes, discount, printed_total, computed_total, difference, bill_id, user_id),
        )
        for item in items:
            qty = float(item.get("quantity", 1) or 1)
            amt = float(item.get("amount", 0) or 0)
            unit_p = float(item.get("unit_price") or (round(amt / qty, 2) if qty else amt))
            if "id" in item and item["id"]:
                conn.execute(
                    """
                    UPDATE bill_items
                    SET name = ?, quantity = ?, unit_price = ?, amount = ?, category = ?,
                        bucket = COALESCE(?, bucket), manual_override = 1
                    WHERE id = ? AND bill_id = ?
                    """,
                    (
                        str(item["name"]),
                        qty,
                        unit_p,
                        amt,
                        str(item.get("category", "other")),
                        item.get("bucket"),
                        int(item["id"]),
                        bill_id,
                    ),
                )
    return True


def get_past_verdicts_summary(user_id: str, limit: int = 10) -> list[str]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT bi.category, bi.name, v.worth_it, v.reason_tag, b.time
            FROM verdicts v
            JOIN bill_items bi ON bi.id = v.item_id
            JOIN bills b ON b.id = v.bill_id
            WHERE v.user_id = ?
            ORDER BY v.id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
    return [
        f"{r['category']} ({r['name']} at {r['time'] or 'unknown'}): {r['worth_it']}"
        + (f" [{r['reason_tag']}]" if r["reason_tag"] else "")
        for r in rows
    ]


def save_verdict(
    user_id: str,
    bill_id: int,
    item_id: int,
    worth_it: str,
    reason_tag: str,
    transcript: str,
    english_text: str,
    explanation: str = "",
    needs_followup: bool = False,
    followup_question: str = "",
    bucket: str | None = None,
    manual_bucket: bool = False,
) -> dict[str, Any]:
    with get_conn() as conn:
        item = conn.execute(
            """
            SELECT bi.*, b.bill_type, b.time
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE bi.id = ? AND bi.bill_id = ? AND b.user_id = ?
            """,
            (item_id, bill_id, user_id),
        ).fetchone()
        if not item:
            raise ValueError("Bill item not found for user")

        cur = conn.execute(
            """
            INSERT INTO verdicts (
                user_id, item_id, bill_id, worth_it, reason_tag, transcript, english_text,
                explanation, needs_followup, followup_question, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                item_id,
                bill_id,
                worth_it,
                reason_tag,
                transcript,
                english_text,
                explanation,
                1 if needs_followup else 0,
                followup_question,
                _now_iso(),
            ),
        )
        verdict_id = int(cur.lastrowid)
        next_status = "pending_review" if needs_followup else "reviewed"
        if bucket and (manual_bucket or not item["manual_override"]):
            conn.execute(
                "UPDATE bill_items SET review_status = ?, bucket = ?, manual_override = CASE WHEN ? THEN 1 ELSE manual_override END WHERE id = ?",
                (next_status, bucket, 1 if manual_bucket else 0, item_id),
            )
        else:
            conn.execute(
                "UPDATE bill_items SET review_status = ? WHERE id = ?",
                (next_status, item_id),
            )
        return {
            "verdict_id": verdict_id,
            "item": dict(item),
        }


def compute_spending_nickname(user_id: str) -> str:
    """Assign a spending-habit nickname from the user's transaction history."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT bi.amount, bi.bucket, LOWER(bi.category) AS category, b.time,
                   COALESCE(b.entry_type, 'expense') AS entry_type
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
            """,
            (user_id,),
        ).fetchall()

    if not rows:
        return "Fresh Starter"

    expense_rows = [r for r in rows if r["entry_type"] != "income"]
    income_total = sum(float(r["amount"] or 0) for r in rows if r["entry_type"] == "income")
    expense_total = sum(float(r["amount"] or 0) for r in expense_rows)
    if not expense_rows:
        return "Smart Surplus Builder" if income_total > 0 else "Fresh Starter"

    late_night_count = 0
    for r in expense_rows:
        t = str(r["time"] or "").strip()
        if ":" in t:
            try:
                hr = int(t.split(":")[0])
                if hr >= 22 or hr < 5:
                    late_night_count += 1
            except ValueError:
                pass

    imp_amt = sum(float(r["amount"] or 0) for r in expense_rows if r["bucket"] in ("Impulsive", "Luxury"))
    ess_amt = sum(float(r["amount"] or 0) for r in expense_rows if r["bucket"] == "Essential" or r["category"] == "grocery")
    treat_cnt = sum(1 for r in expense_rows if r["category"] in ("coffee", "dessert", "snacks", "food_delivery"))

    if late_night_count >= 2 or (late_night_count >= 1 and late_night_count * 2 >= len(expense_rows)):
        return "Midnight Craver"
    if expense_total > 0 and (imp_amt / expense_total) >= 0.4:
        return "Impulse Explorer"
    if expense_total > 0 and (ess_amt / expense_total) >= 0.7:
        return "Budget Monk"
    if income_total > expense_total and income_total > 0:
        return "Smart Surplus Builder"
    if treat_cnt >= 2:
        return "Treat Yourself Regular"
    return "Balanced Spender"


def get_user_preferences(user_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM user_preferences WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    auto_nick = compute_spending_nickname(user_id)
    if row:
        d = dict(row)
        d["auto_nickname"] = auto_nick
        if not d.get("spending_nickname"):
            d["spending_nickname"] = auto_nick
        return d
    return {
        "user_id": user_id,
        "timezone": "Asia/Kolkata",
        "review_time": "21:00",
        "review_frequency": "daily",
        "display_name": "",
        "age": None,
        "spending_nickname": auto_nick,
        "auto_nickname": auto_nick,
        "preferred_language": "auto",
        "updated_at": "",
    }


def upsert_user_preferences(
    user_id: str,
    timezone_str: str,
    review_time: str,
    review_frequency: str,
    display_name: str | None = None,
    age: int | None = None,
    spending_nickname: str | None = None,
    preferred_language: str | None = None,
) -> dict[str, Any]:
    now = _now_iso()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT display_name, age, spending_nickname, preferred_language FROM user_preferences WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        final_name = (display_name.strip() if display_name is not None else (existing["display_name"] if existing else ""))
        final_age = age if age is not None else (existing["age"] if existing else None)
        final_nick = (
            spending_nickname.strip()
            if spending_nickname is not None
            else (existing["spending_nickname"] if existing else "")
        )
        final_lang = (
            preferred_language.strip()
            if preferred_language is not None
            else (existing["preferred_language"] if existing else "auto")
        )
        conn.execute(
            """
            INSERT INTO user_preferences (
                user_id, timezone, review_time, review_frequency,
                display_name, age, spending_nickname, preferred_language, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                timezone = excluded.timezone,
                review_time = excluded.review_time,
                review_frequency = excluded.review_frequency,
                display_name = excluded.display_name,
                age = excluded.age,
                spending_nickname = excluded.spending_nickname,
                preferred_language = excluded.preferred_language,
                updated_at = excluded.updated_at
            """,
            (user_id, timezone_str, review_time, review_frequency, final_name, final_age, final_nick, final_lang, now),
        )
    return get_user_preferences(user_id)


def get_pending_reviews(user_id: str, now_iso: str | None = None) -> list[dict[str, Any]]:
    cutoff = now_iso or _now_iso()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT bi.*, b.merchant, b.date, b.time, b.bill_type
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND (bi.review_status = 'pending_review' OR (bi.review_status = 'snoozed' AND bi.snooze_until <= ?))
            ORDER BY b.id DESC, bi.id ASC
            """,
            (user_id, cutoff),
        ).fetchall()
    return [dict(r) for r in rows]


def update_item_review_status(
    item_id: int,
    user_id: str,
    review_status: str,
    snooze_until: str = "",
) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE bill_items
            SET review_status = ?, snooze_until = ?
            WHERE id = ? AND bill_id IN (SELECT id FROM bills WHERE user_id = ?)
            """,
            (review_status, snooze_until, item_id, user_id),
        )
        return cur.rowcount > 0


def create_rule(
    user_id: str,
    source_verdict_id: int | None,
    bill_type: str,
    category: str,
    reason: str,
    condition: str,
    time_window: str,
    amount: float,
    status: str = "active",
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO rules (
                user_id, source_verdict_id, bill_type, category,
                reason, condition, time_window, amount, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                source_verdict_id,
                bill_type,
                category,
                reason,
                condition,
                time_window,
                amount,
                status,
                _now_iso(),
            ),
        )
        return int(cur.lastrowid)


def get_active_rules(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM rules WHERE user_id = ? AND status = 'active' ORDER BY id DESC",
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def replace_rule_checks_for_bill(bill_id: int, checks: list[dict[str, Any]]) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM rule_checks WHERE bill_id = ?", (bill_id,))
        for chk in checks:
            conn.execute(
                """
                INSERT INTO rule_checks (rule_id, bill_id, result, estimate, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chk["rule_id"], bill_id, chk["result"], chk["estimate"], _now_iso()),
            )


def get_summary(user_id: str) -> dict[str, Any]:
    with get_conn() as conn:
        spend_row = conn.execute(
            "SELECT COUNT(*) AS bill_count, COALESCE(SUM(computed_total), 0) AS total_spend FROM bills WHERE user_id = ? AND COALESCE(entry_type, 'expense') != 'income'",
            (user_id,),
        ).fetchone()
        income_row = conn.execute(
            "SELECT COALESCE(SUM(computed_total), 0) AS total_income FROM bills WHERE user_id = ? AND entry_type = 'income'",
            (user_id,),
        ).fetchone()
        regret_row = conn.execute(
            """
            SELECT COUNT(*) AS count, COALESCE(SUM(bi.amount), 0) AS amount
            FROM verdicts v
            JOIN bill_items bi ON bi.id = v.item_id
            WHERE v.user_id = ? AND v.worth_it IN ('No', 'Partly')
            """,
            (user_id,),
        ).fetchone()
        kept_row = conn.execute(
            """
            SELECT COUNT(*) AS kept_count, COALESCE(SUM(rc.estimate), 0) AS estimated_saved
            FROM rule_checks rc
            JOIN rules r ON r.id = rc.rule_id
            WHERE r.user_id = ? AND rc.result = 'kept'
            """,
            (user_id,),
        ).fetchone()
        rules_rows = conn.execute(
            "SELECT * FROM rules WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()

    return {
        "bill_count": int(spend_row["bill_count"]),
        "total_spend": round(float(spend_row["total_spend"]), 2),
        "total_income": round(float(income_row["total_income"]), 2),
        "items_not_worth_it": int(regret_row["count"]),
        "not_worth_it_spend": round(float(regret_row["amount"]), 2),
        "rules_kept": int(kept_row["kept_count"]),
        "estimated_not_spent": round(float(kept_row["estimated_saved"]), 2),
        "active_rules": [dict(r) for r in rules_rows],
    }


def delete_user_data(user_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM verdicts WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM rules WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM bills WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM monthly_baselines WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM learned_patterns WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM category_budgets WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM udhaar_entries WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM savings_goals WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM user_cache WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM user_preferences WHERE user_id = ?", (user_id,))


def merge_bills(user_id: str, target_bill_id: int, child_bill_ids: list[int]) -> dict[str, Any]:
    """Group child bills into target_bill_id reversibly without double-counting."""
    with get_conn() as conn:
        target = conn.execute(
            "SELECT * FROM bills WHERE id = ? AND user_id = ?",
            (target_bill_id, user_id),
        ).fetchone()
        if not target:
            raise ValueError("Target bill not found")

        valid_children = [cid for cid in child_bill_ids if cid != target_bill_id]
        if not valid_children:
            raise ValueError("Provide at least one distinct child bill to merge")

        placeholders = ",".join("?" for _ in valid_children)
        conn.execute(
            f"UPDATE bills SET merged_into_bill_id = ? WHERE user_id = ? AND id IN ({placeholders})",
            (target_bill_id, user_id, *valid_children),
        )
        merged_rows = conn.execute(
            "SELECT id, merchant, computed_total FROM bills WHERE user_id = ? AND merged_into_bill_id = ?",
            (user_id, target_bill_id),
        ).fetchall()
        merged_sum = round(float(target["computed_total"]) + sum(float(r["computed_total"]) for r in merged_rows), 2)
    return {
        "target_bill_id": target_bill_id,
        "merged_children": [dict(r) for r in merged_rows],
        "combined_total": merged_sum,
    }


def unmerge_bill(user_id: str, child_bill_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE bills SET merged_into_bill_id = NULL WHERE id = ? AND user_id = ? AND merged_into_bill_id IS NOT NULL",
            (child_bill_id, user_id),
        )
        return cur.rowcount > 0


def delete_bills(user_id: str, bill_ids: list[int]) -> int:
    clean_ids = [int(bid) for bid in bill_ids]
    if not clean_ids:
        return 0
    placeholders = ",".join("?" for _ in clean_ids)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE bills SET merged_into_bill_id = NULL WHERE user_id = ? AND merged_into_bill_id IN ({placeholders})",
            (user_id, *clean_ids),
        )
        cur = conn.execute(
            f"DELETE FROM bills WHERE user_id = ? AND id IN ({placeholders})",
            (user_id, *clean_ids),
        )
        return int(cur.rowcount)


def delete_bills(user_id: str, bill_ids: list[int]) -> int:
    clean_ids = [int(bid) for bid in bill_ids]
    if not clean_ids:
        return 0
    placeholders = ",".join("?" for _ in clean_ids)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE bills SET merged_into_bill_id = NULL WHERE user_id = ? AND merged_into_bill_id IN ({placeholders})",
            (user_id, *clean_ids),
        )
        cur = conn.execute(
            f"DELETE FROM bills WHERE user_id = ? AND id IN ({placeholders})",
            (user_id, *clean_ids),
        )
        return int(cur.rowcount)


def record_learned_pattern(
    user_id: str,
    item_name: str,
    category: str,
    bucket: str,
    reason_tag: str,
) -> None:
    pattern = (item_name or "").strip().lower()
    if not pattern:
        return
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO learned_patterns (user_id, item_pattern, category, bucket, reason_tag, hit_count, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(user_id, item_pattern) DO UPDATE SET
                category = excluded.category,
                bucket = excluded.bucket,
                reason_tag = excluded.reason_tag,
                hit_count = learned_patterns.hit_count + 1,
                updated_at = excluded.updated_at
            """,
            (user_id, pattern, category, bucket, reason_tag, _now_iso()),
        )


def list_learned_patterns(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM learned_patterns WHERE user_id = ? ORDER BY hit_count DESC, id DESC",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def update_learned_pattern(
    pattern_id: int,
    user_id: str,
    category: str | None = None,
    bucket: str | None = None,
    reason_tag: str | None = None,
) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE learned_patterns
            SET category = COALESCE(?, category),
                bucket = COALESCE(?, bucket),
                reason_tag = COALESCE(?, reason_tag),
                updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (category, bucket, reason_tag, _now_iso(), pattern_id, user_id),
        )
        return cur.rowcount > 0


def delete_learned_patterns(user_id: str, pattern_id: int | None = None) -> int:
    with get_conn() as conn:
        if pattern_id is not None:
            cur = conn.execute("DELETE FROM learned_patterns WHERE id = ? AND user_id = ?", (pattern_id, user_id))
        else:
            cur = conn.execute("DELETE FROM learned_patterns WHERE user_id = ?", (user_id,))
        return cur.rowcount


def get_monthly_stats(user_id: str, month: str) -> dict[str, Any]:
    with get_conn() as conn:
        bill_row = conn.execute(
            """
            SELECT COUNT(*) AS bill_count, COALESCE(SUM(computed_total), 0) AS total_spend
            FROM bills
            WHERE user_id = ? AND month = ? AND COALESCE(entry_type, 'expense') != 'income'
            """,
            (user_id, month),
        ).fetchone()
        income_row = conn.execute(
            """
            SELECT COALESCE(SUM(computed_total), 0) AS total_income
            FROM bills
            WHERE user_id = ? AND month = ? AND entry_type = 'income'
            """,
            (user_id, month),
        ).fetchone()
        daily_rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(date, ''), substr(created_at, 1, 10)) AS day,
                   COALESCE(SUM(computed_total), 0) AS amount
            FROM bills
            WHERE user_id = ? AND month = ? AND COALESCE(entry_type, 'expense') != 'income'
            GROUP BY day
            ORDER BY day ASC
            """,
            (user_id, month),
        ).fetchall()
        cat_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.month = ? AND COALESCE(b.entry_type, 'expense') != 'income'
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, month),
        ).fetchall()
        bill_details_rows = conn.execute(
            """
            SELECT b.id, b.merchant, b.time, b.computed_total,
                   COALESCE(b.entry_type, 'expense') AS entry_type,
                   COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) AS day
            FROM bills b
            WHERE b.user_id = ? AND b.month = ?
            ORDER BY day ASC, b.id ASC
            """,
            (user_id, month),
        ).fetchall()
        bills_by_day: dict[str, list[dict[str, Any]]] = {}
        for br in bill_details_rows:
            item_rows = conn.execute(
                "SELECT id, name, quantity, amount, category, bucket FROM bill_items WHERE bill_id = ? ORDER BY id ASC",
                (br["id"],),
            ).fetchall()
            entry = {**dict(br), "items": [dict(ir) for ir in item_rows]}
            bills_by_day.setdefault(br["day"], []).append(entry)
    return {
        "month": month,
        "bill_count": int(bill_row["bill_count"]),
        "total_spend": round(float(bill_row["total_spend"]), 2),
        "total_income": round(float(income_row["total_income"]), 2),
        "daily": [{"day": r["day"], "amount": round(float(r["amount"]), 2)} for r in daily_rows],
        "by_category": [{"category": r["category"], "amount": round(float(r["amount"]), 2)} for r in cat_rows],
        "bills_by_day": bills_by_day,
    }


def get_purchase_time_distribution(user_id: str) -> list[dict[str, Any]]:
    """Aggregate item purchases by hour of day (0-23) and top category."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.time, LOWER(bi.category) AS category, bi.amount
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.time != '' AND COALESCE(b.entry_type, 'expense') != 'income'
            """,
            (user_id,),
        ).fetchall()

    by_hour: dict[int, dict[str, Any]] = {}
    for r in rows:
        parts = str(r["time"]).strip().split(":")
        if len(parts) != 2:
            continue
        try:
            hr = int(parts[0])
        except ValueError:
            continue
        if not (0 <= hr <= 23):
            continue
        bucket = by_hour.setdefault(hr, {"count": 0, "amount": 0.0, "cats": {}})
        bucket["count"] += 1
        bucket["amount"] += float(r["amount"] or 0)
        cat = str(r["category"] or "other")
        bucket["cats"][cat] = bucket["cats"].get(cat, 0) + 1

    out: list[dict[str, Any]] = []
    for hr in sorted(by_hour):
        info = by_hour[hr]
        top_cat = max(info["cats"].items(), key=lambda kv: kv[1])[0]
        out.append(
            {
                "hour": hr,
                "label": f"{hr:02d}:00",
                "count": info["count"],
                "amount": round(info["amount"], 2),
                "top_category": top_cat,
            }
        )
    return out


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_purchase_time_distribution(user_id: str) -> list[dict[str, Any]]:
    """Aggregate item purchases by hour of day (0-23) and top category."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.time, LOWER(bi.category) AS category, bi.amount
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.time != '' AND COALESCE(b.entry_type, 'expense') != 'income'
            """,
            (user_id,),
        ).fetchall()

    by_hour: dict[int, dict[str, Any]] = {}
    for r in rows:
        parts = str(r["time"]).strip().split(":")
        if len(parts) != 2:
            continue
        try:
            hr = int(parts[0])
        except ValueError:
            continue
        if not (0 <= hr <= 23):
            continue
        bucket = by_hour.setdefault(hr, {"count": 0, "amount": 0.0, "cats": {}})
        bucket["count"] += 1
        bucket["amount"] += float(r["amount"] or 0)
        cat = str(r["category"] or "other")
        bucket["cats"][cat] = bucket["cats"].get(cat, 0) + 1

    out: list[dict[str, Any]] = []
    for hr in sorted(by_hour):
        info = by_hour[hr]
        top_cat = max(info["cats"].items(), key=lambda kv: kv[1])[0]
        out.append(
            {
                "hour": hr,
                "label": f"{hr:02d}:00",
                "count": info["count"],
                "amount": round(info["amount"], 2),
                "top_category": top_cat,
            }
        )
    return out


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_monthly_stats(user_id: str, month: str) -> dict[str, Any]:
    with get_conn() as conn:
        bill_row = conn.execute(
            """
            SELECT COUNT(*) AS bill_count, COALESCE(SUM(computed_total), 0) AS total_spend
            FROM bills
            WHERE user_id = ? AND month = ? AND COALESCE(entry_type, 'expense') != 'income'
            """,
            (user_id, month),
        ).fetchone()
        income_row = conn.execute(
            """
            SELECT COALESCE(SUM(computed_total), 0) AS total_income
            FROM bills
            WHERE user_id = ? AND month = ? AND entry_type = 'income'
            """,
            (user_id, month),
        ).fetchone()
        daily_rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(date, ''), substr(created_at, 1, 10)) AS day,
                   COALESCE(SUM(computed_total), 0) AS amount
            FROM bills
            WHERE user_id = ? AND month = ? AND COALESCE(entry_type, 'expense') != 'income'
            GROUP BY day
            ORDER BY day ASC
            """,
            (user_id, month),
        ).fetchall()
        cat_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.month = ? AND COALESCE(b.entry_type, 'expense') != 'income'
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, month),
        ).fetchall()
        bill_details_rows = conn.execute(
            """
            SELECT b.id, b.merchant, b.time, b.computed_total,
                   COALESCE(b.entry_type, 'expense') AS entry_type,
                   COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) AS day
            FROM bills b
            WHERE b.user_id = ? AND b.month = ?
            ORDER BY day ASC, b.id ASC
            """,
            (user_id, month),
        ).fetchall()
        bills_by_day: dict[str, list[dict[str, Any]]] = {}
        for br in bill_details_rows:
            item_rows = conn.execute(
                "SELECT id, name, quantity, amount, category, bucket FROM bill_items WHERE bill_id = ? ORDER BY id ASC",
                (br["id"],),
            ).fetchall()
            entry = {**dict(br), "items": [dict(ir) for ir in item_rows]}
            bills_by_day.setdefault(br["day"], []).append(entry)
    return {
        "month": month,
        "bill_count": int(bill_row["bill_count"]),
        "total_spend": round(float(bill_row["total_spend"]), 2),
        "total_income": round(float(income_row["total_income"]), 2),
        "daily": [{"day": r["day"], "amount": round(float(r["amount"]), 2)} for r in daily_rows],
        "by_category": [{"category": r["category"], "amount": round(float(r["amount"]), 2)} for r in cat_rows],
        "bills_by_day": bills_by_day,
    }


def get_purchase_time_distribution(user_id: str) -> list[dict[str, Any]]:
    """Aggregate item purchases by hour of day (0-23) and top category."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.time, LOWER(bi.category) AS category, bi.amount
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.time != '' AND COALESCE(b.entry_type, 'expense') != 'income'
            """,
            (user_id,),
        ).fetchall()

    by_hour: dict[int, dict[str, Any]] = {}
    for r in rows:
        parts = str(r["time"]).strip().split(":")
        if len(parts) != 2:
            continue
        try:
            hr = int(parts[0])
        except ValueError:
            continue
        if not (0 <= hr <= 23):
            continue
        bucket = by_hour.setdefault(hr, {"count": 0, "amount": 0.0, "cats": {}})
        bucket["count"] += 1
        bucket["amount"] += float(r["amount"] or 0)
        cat = str(r["category"] or "other")
        bucket["cats"][cat] = bucket["cats"].get(cat, 0) + 1

    out: list[dict[str, Any]] = []
    for hr in sorted(by_hour):
        info = by_hour[hr]
        top_cat = max(info["cats"].items(), key=lambda kv: kv[1])[0]
        out.append(
            {
                "hour": hr,
                "label": f"{hr:02d}:00",
                "count": info["count"],
                "amount": round(info["amount"], 2),
                "top_category": top_cat,
            }
        )
    return out


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_purchase_time_distribution(user_id: str) -> list[dict[str, Any]]:
    """Aggregate item purchases by hour of day (0-23) and top category."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.time, LOWER(bi.category) AS category, bi.amount
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.time != '' AND COALESCE(b.entry_type, 'expense') != 'income'
            """,
            (user_id,),
        ).fetchall()

    by_hour: dict[int, dict[str, Any]] = {}
    for r in rows:
        parts = str(r["time"]).strip().split(":")
        if len(parts) != 2:
            continue
        try:
            hr = int(parts[0])
        except ValueError:
            continue
        if not (0 <= hr <= 23):
            continue
        bucket = by_hour.setdefault(hr, {"count": 0, "amount": 0.0, "cats": {}})
        bucket["count"] += 1
        bucket["amount"] += float(r["amount"] or 0)
        cat = str(r["category"] or "other")
        bucket["cats"][cat] = bucket["cats"].get(cat, 0) + 1

    out: list[dict[str, Any]] = []
    for hr in sorted(by_hour):
        info = by_hour[hr]
        top_cat = max(info["cats"].items(), key=lambda kv: kv[1])[0]
        out.append(
            {
                "hour": hr,
                "label": f"{hr:02d}:00",
                "count": info["count"],
                "amount": round(info["amount"], 2),
                "top_category": top_cat,
            }
        )
    return out


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def create_baseline(
    user_id: str,
    label: str,
    month: str,
    category: str,
    items: list[dict[str, Any]],
) -> int:
    total = round(sum(float(i.get("amount", 0) or 0) for i in items), 2)
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO monthly_baselines (
                user_id, label, month, category, total_amount, items_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, label, month, category, total, json.dumps(items), _now_iso()),
        )
        return int(cur.lastrowid)


def list_baselines(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM monthly_baselines WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["items"] = json.loads(d.pop("items_json") or "[]")
        out.append(d)
    return out


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(bi.category)
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    top_cat = imp_rows[0]["category"] if imp_rows else ""
    top_cat_amt = round(float(imp_rows[0]["amount"] or 0), 2) if imp_rows else 0.0
    fact = (
        f"This week you spent ₹{weekly_impulsive_total} on Impulsive/Luxury items (highest: {top_cat} ₹{top_cat_amt})."
        if weekly_impulsive_total > 0
        else "No Impulsive or Luxury spending recorded in the last 7 days."
    )

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_spending_insights(user_id: str) -> dict[str, Any]:
    """Compute weekly impulsive spend fact and actionable advice from learned patterns."""
    from datetime import timedelta

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    with get_conn() as conn:
        imp_rows = conn.execute(
            """
            SELECT MAX(TRIM(bi.name)) AS name, COALESCE(SUM(bi.amount), 0) AS amount, COUNT(*) AS cnt
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ?
              AND bi.bucket IN ('Impulsive', 'Luxury')
              AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?
            GROUP BY LOWER(TRIM(bi.name))
            ORDER BY amount DESC
            """,
            (user_id, cutoff_date),
        ).fetchall()

    weekly_impulsive_total = round(sum(float(r["amount"] or 0) for r in imp_rows), 2)
    if weekly_impulsive_total > 0 and imp_rows:
        if len(imp_rows) == 1:
            fact = f"This week you spent ₹{weekly_impulsive_total} on {imp_rows[0]['name']}."
        else:
            top_items = ", ".join(
                f"{r['name']} (₹{round(float(r['amount'] or 0), 2)})" for r in imp_rows[:3]
            )
            extra = f", and {len(imp_rows) - 3} more" if len(imp_rows) > 3 else ""
            fact = f"This week you spent ₹{weekly_impulsive_total} on {top_items}{extra}."
    else:
        fact = "No Impulsive or Luxury spending recorded in the last 7 days."

    patterns = list_learned_patterns(user_id)
    by_hour = get_purchase_time_distribution(user_id)
    peak = max(by_hour, key=lambda h: h["count"]) if by_hour else None

    advice: list[str] = []
    for p in patterns[:3]:
        if p["bucket"] in {"Impulsive", "Luxury"}:
            advice.append(
                f"Pattern spotted: '{p['item_pattern']}' ({p['category']}, {p['hit_count']}x, reason: {p['reason_tag']}) — consider skipping or setting a limit on it."
            )
    if peak:
        advice.append(
            f"Peak buying window is around {peak['label']} ({peak['top_category']}, ₹{peak['amount']}) — pause before checking out at that hour."
        )

    return {
        "weekly_impulsive_total": weekly_impulsive_total,
        "weekly_fact": fact,
        "advice": advice,
    }


def get_baseline(baseline_id: int, user_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM monthly_baselines WHERE id = ? AND user_id = ?",
            (baseline_id, user_id),
        ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["items"] = json.loads(d.pop("items_json") or "[]")
    return d


def get_items_for_month(user_id: str, month: str, category: str = "") -> list[dict[str, Any]]:
    with get_conn() as conn:
        query = """
            SELECT bi.*, b.merchant, b.date, b.time, b.month
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.month = ?
        """
        params: list[Any] = [user_id, month]
        if category and category.lower() != "all":
            query += " AND LOWER(bi.category) = LOWER(?)"
            params.append(category)
        query += " ORDER BY bi.id ASC"
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def save_bill_name(bill_id: int, user_id: str, saved_name: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE bills SET saved_name = ? WHERE id = ? AND user_id = ?",
            (saved_name.strip(), bill_id, user_id),
        )
        return cur.rowcount > 0


def list_named_bills(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, saved_name, merchant, computed_total, date, month
            FROM bills
            WHERE user_id = ? AND saved_name != ''
            ORDER BY id DESC
            """,
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def query_expenses_by_filter(
    user_id: str,
    category: str | None = None,
    item_query: str | None = None,
    merchant: str | None = None,
    month: str | None = None,
    bucket: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    """Execute exact SQL sums for Ask BachatNiti — never let the LLM do maths."""
    from datetime import timedelta

    query = """
        SELECT bi.name, bi.amount, bi.category, bi.bucket, b.id AS bill_id,
               b.merchant, COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) AS date
        FROM bill_items bi
        JOIN bills b ON b.id = bi.bill_id
        WHERE b.user_id = ? AND COALESCE(b.entry_type, 'expense') != 'income'
    """
    params: list[Any] = [user_id]
    if category:
        query += " AND LOWER(bi.category) = LOWER(?)"
        params.append(category.strip())
    if item_query:
        query += " AND (LOWER(bi.name) LIKE LOWER(?) OR LOWER(b.merchant) LIKE LOWER(?))"
        like_pat = f"%{item_query.strip()}%"
        params.extend([like_pat, like_pat])
    if merchant:
        query += " AND LOWER(b.merchant) LIKE LOWER(?)"
        params.append(f"%{merchant.strip()}%")
    if month:
        query += " AND b.month = ?"
        params.append(month.strip())
    if bucket:
        query += " AND LOWER(bi.bucket) = LOWER(?)"
        params.append(bucket.strip())
    if days and days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).strftime("%Y-%m-%d")
        query += " AND COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) >= ?"
        params.append(cutoff)
    query += " ORDER BY b.id DESC, bi.id ASC"

    with get_conn() as conn:
        rows = [dict(r) for r in conn.execute(query, params).fetchall()]

    total_amount = round(sum(float(r["amount"] or 0) for r in rows), 2)
    bill_ids = {r["bill_id"] for r in rows}
    return {
        "total_amount": total_amount,
        "match_count": len(rows),
        "bill_count": len(bill_ids),
        "items": rows[:15],
    }


def upsert_budget(user_id: str, category: str, monthly_limit: float) -> dict[str, Any]:
    clean_cat = category.strip().lower()
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO category_budgets (user_id, category, monthly_limit, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, category) DO UPDATE SET
                monthly_limit = excluded.monthly_limit,
                updated_at = excluded.updated_at
            """,
            (user_id, clean_cat, float(monthly_limit), now),
        )
    return {"category": clean_cat, "monthly_limit": float(monthly_limit)}


def delete_budget(user_id: str, category: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM category_budgets WHERE user_id = ? AND LOWER(category) = LOWER(?)",
            (user_id, category.strip()),
        )
        return cur.rowcount > 0


def list_budgets_with_usage(user_id: str, month: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        budgets = conn.execute(
            "SELECT category, monthly_limit FROM category_budgets WHERE user_id = ? ORDER BY category ASC",
            (user_id,),
        ).fetchall()
        spend_rows = conn.execute(
            """
            SELECT LOWER(bi.category) AS category, COALESCE(SUM(bi.amount), 0) AS spent
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND b.month = ? AND COALESCE(b.entry_type, 'expense') != 'income'
            GROUP BY LOWER(bi.category)
            """,
            (user_id, month),
        ).fetchall()
    spent_map = {r["category"]: round(float(r["spent"] or 0), 2) for r in spend_rows}
    out: list[dict[str, Any]] = []
    for b in budgets:
        cat = b["category"]
        limit_val = round(float(b["monthly_limit"] or 0), 2)
        spent = spent_map.get(cat, 0.0)
        pct = round((spent / limit_val) * 100, 1) if limit_val > 0 else 0.0
        out.append(
            {
                "category": cat,
                "monthly_limit": limit_val,
                "spent": spent,
                "pct_used": pct,
                "remaining": round(limit_val - spent, 2),
            }
        )
    return out


def detect_subscriptions_and_price_rises(user_id: str) -> dict[str, Any]:
    """Find repeat merchant/item charges and item unit-price increases >= 5%."""
    with get_conn() as conn:
        bill_rows = conn.execute(
            """
            SELECT id, merchant, computed_total, COALESCE(NULLIF(date, ''), substr(created_at, 1, 10)) AS date
            FROM bills
            WHERE user_id = ? AND COALESCE(entry_type, 'expense') != 'income'
            ORDER BY date ASC, id ASC
            """,
            (user_id,),
        ).fetchall()
        item_rows = conn.execute(
            """
            SELECT LOWER(TRIM(bi.name)) AS item_key, bi.name AS display_name,
                   bi.unit_price, bi.amount, b.merchant,
                   COALESCE(NULLIF(b.date, ''), substr(b.created_at, 1, 10)) AS date
            FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND COALESCE(b.entry_type, 'expense') != 'income'
            ORDER BY date ASC, b.id ASC, bi.id ASC
            """,
            (user_id,),
        ).fetchall()

    by_merchant: dict[str, list[dict[str, Any]]] = {}
    for b in bill_rows:
        m = str(b["merchant"] or "").strip()
        if not m or m.lower() in {"quick expense", "unknown merchant"}:
            continue
        by_merchant.setdefault(m.lower(), []).append(dict(b))

    subscriptions: list[dict[str, Any]] = []
    upcoming_bills: list[dict[str, Any]] = []
    today = datetime.now(timezone.utc).date()
    for _key, entries in by_merchant.items():
        if len(entries) >= 2:
            amounts = [float(e["computed_total"] or 0) for e in entries]
            avg = sum(amounts) / len(amounts)
            if avg > 0 and max(abs(a - avg) / avg for a in amounts) <= 0.15:
                last_date_str = str(entries[-1]["date"] or "")[:10]
                sub_obj = {
                    "merchant": entries[-1]["merchant"],
                    "count": len(entries),
                    "typical_amount": round(avg, 2),
                    "last_date": last_date_str,
                }
                subscriptions.append(sub_obj)
                try:
                    d_last = datetime.strptime(last_date_str, "%Y-%m-%d").date()
                    d_prev = datetime.strptime(str(entries[-2]["date"] or "")[:10], "%Y-%m-%d").date()
                    interval = max(7, min(31, (d_last - d_prev).days or 30))
                    next_due = d_last + __import__("datetime").timedelta(days=interval)
                    days_left = (next_due - today).days
                    if -2 <= days_left <= 7:
                        upcoming_bills.append(
                            {
                                "merchant": entries[-1]["merchant"],
                                "expected_amount": round(avg, 2),
                                "due_date": next_due.isoformat(),
                                "days_until_due": days_left,
                            }
                        )
                except ValueError:
                    pass

    by_item: dict[str, list[dict[str, Any]]] = {}
    for it in item_rows:
        by_item.setdefault(it["item_key"], []).append(dict(it))

    price_rises: list[dict[str, Any]] = []
    for _key, hist in by_item.items():
        if len(hist) >= 2:
            prev_p = float(hist[-2]["unit_price"] or hist[-2]["amount"] or 0)
            curr_p = float(hist[-1]["unit_price"] or hist[-1]["amount"] or 0)
            if prev_p > 0 and curr_p > prev_p * 1.05:
                pct = round(((curr_p - prev_p) / prev_p) * 100, 1)
                price_rises.append(
                    {
                        "item": hist[-1]["display_name"],
                        "previous_price": round(prev_p, 2),
                        "current_price": round(curr_p, 2),
                        "pct_increase": pct,
                        "merchant": hist[-1]["merchant"],
                    }
                )

    return {
        "subscriptions": subscriptions,
        "upcoming_bills": upcoming_bills,
        "price_rises": price_rises,
    }


def find_matching_bill_for_statement_entry(
    user_id: str,
    date: str,
    amount: float,
    merchant: str = "",
) -> int | None:
    """Return existing bill ID if a bill with the same date and ~same total already exists."""
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, merchant, computed_total
            FROM bills
            WHERE user_id = ? AND COALESCE(NULLIF(date, ''), substr(created_at, 1, 10)) = ?
              AND ABS(computed_total - ?) <= 1.0
            """,
            (user_id, date, float(amount)),
        ).fetchall()
    if not rows:
        return None
    if not merchant:
        return int(rows[0]["id"])
    m_low = merchant.strip().lower()
    for r in rows:
        rm = str(r["merchant"] or "").lower()
        if m_low in rm or rm in m_low:
            return int(r["id"])
    return int(rows[0]["id"])


def get_user_keyterms(user_id: str, limit: int = 50) -> list[str]:
    """Return distinct merchant and item names (<= 64 chars) to feed Saaras keyterms."""
    with get_conn() as conn:
        m_rows = conn.execute(
            "SELECT DISTINCT merchant FROM bills WHERE user_id = ? AND merchant != '' ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        i_rows = conn.execute(
            """
            SELECT DISTINCT bi.name FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND bi.name != ''
            ORDER BY bi.id DESC LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
    seen: set[str] = set()
    terms: list[str] = []
    for r in [*m_rows, *i_rows]:
        val = str(r[0] or "").strip()[:64]
        low = val.lower()
        if val and low not in seen and low not in {"quick expense", "unknown merchant"}:
            seen.add(low)
            terms.append(val)
        if len(terms) >= limit:
            break
    return terms


def create_udhaar(
    user_id: str,
    person_name: str,
    amount: float,
    direction: str = "lent",
    note: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    clean_dir = "owed" if direction == "owed" else "lent"
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO udhaar_entries (user_id, person_name, amount, direction, note, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?)
            """,
            (user_id, person_name.strip().title(), round(float(amount), 2), clean_dir, note.strip(), now),
        )
        uid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM udhaar_entries WHERE id = ?", (uid,)).fetchone()
    return dict(row)


def list_udhaar(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM udhaar_entries WHERE user_id = ? ORDER BY status ASC, id DESC",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def settle_udhaar(user_id: str, udhaar_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE udhaar_entries SET status = 'settled' WHERE id = ? AND user_id = ?",
            (udhaar_id, user_id),
        )
        return cur.rowcount > 0


def create_savings_goal(
    user_id: str,
    title: str,
    target_amount: float,
    saved_amount: float = 0.0,
    target_date: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO savings_goals (user_id, title, target_amount, saved_amount, target_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, title.strip(), round(float(target_amount), 2), round(float(saved_amount), 2), target_date.strip(), now),
        )
        gid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM savings_goals WHERE id = ?", (gid,)).fetchone()
    return _format_goal(dict(row))


def _format_goal(g: dict[str, Any]) -> dict[str, Any]:
    target = float(g.get("target_amount") or 0)
    saved = float(g.get("saved_amount") or 0)
    pct = round((saved / target) * 100, 1) if target > 0 else 0.0
    return {
        **g,
        "pct_saved": min(100.0, pct),
        "remaining": round(max(0.0, target - saved), 2),
    }


def list_savings_goals(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM savings_goals WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
    return [_format_goal(dict(r)) for r in rows]


def contribute_savings_goal(user_id: str, goal_id: int, amount: float) -> dict[str, Any] | None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE savings_goals SET saved_amount = saved_amount + ? WHERE id = ? AND user_id = ?",
            (round(float(amount), 2), goal_id, user_id),
        )
        row = conn.execute(
            "SELECT * FROM savings_goals WHERE id = ? AND user_id = ?",
            (goal_id, user_id),
        ).fetchone()
    return _format_goal(dict(row)) if row else None


def delete_savings_goal(user_id: str, goal_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM savings_goals WHERE id = ? AND user_id = ?",
            (goal_id, user_id),
        )
        return cur.rowcount > 0


def get_user_cache(user_id: str, cache_key: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM user_cache WHERE user_id = ? AND cache_key = ?",
            (user_id, cache_key),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload_json"])
    except json.JSONDecodeError:
        return None


def set_user_cache(user_id: str, cache_key: str, payload: dict[str, Any]) -> None:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_cache (user_id, cache_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, cache_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (user_id, cache_key, json.dumps(payload), now),
        )


def invalidate_user_cache(user_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM user_cache WHERE user_id = ?", (user_id,))


def update_bill_items_triage(bill_id: int, triaged_items: list[dict[str, Any]], triage_source: str) -> None:
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM bill_items WHERE bill_id = ? ORDER BY id ASC",
            (bill_id,),
        ).fetchall()
        for row, item in zip(existing, triaged_items):
            conn.execute(
                """
                UPDATE bill_items
                SET category = ?, priority = ?, flagged = ?, bucket = ?, review_status = ?
                WHERE id = ? AND manual_override = 0
                """,
                (
                    item.get("category", "other"),
                    float(item.get("priority", 0) or 0),
                    1 if item.get("flagged") else 0,
                    item.get("bucket", "Essential"),
                    item.get("review_status", "none"),
                    row["id"],
                ),
            )
        conn.execute("UPDATE bills SET triage_source = ? WHERE id = ?", (triage_source, bill_id))
    m_low = merchant.strip().lower()
    for r in rows:
        rm = str(r["merchant"] or "").lower()
        if m_low in rm or rm in m_low:
            return int(r["id"])
    return int(rows[0]["id"])


def get_user_keyterms(user_id: str, limit: int = 50) -> list[str]:
    """Return distinct merchant and item names (<= 64 chars) to feed Saaras keyterms."""
    with get_conn() as conn:
        m_rows = conn.execute(
            "SELECT DISTINCT merchant FROM bills WHERE user_id = ? AND merchant != '' ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        i_rows = conn.execute(
            """
            SELECT DISTINCT bi.name FROM bill_items bi
            JOIN bills b ON b.id = bi.bill_id
            WHERE b.user_id = ? AND bi.name != ''
            ORDER BY bi.id DESC LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
    seen: set[str] = set()
    terms: list[str] = []
    for r in [*m_rows, *i_rows]:
        val = str(r[0] or "").strip()[:64]
        low = val.lower()
        if val and low not in seen and low not in {"quick expense", "unknown merchant"}:
            seen.add(low)
            terms.append(val)
        if len(terms) >= limit:
            break
    return terms


def create_udhaar(
    user_id: str,
    person_name: str,
    amount: float,
    direction: str = "lent",
    note: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    clean_dir = "owed" if direction == "owed" else "lent"
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO udhaar_entries (user_id, person_name, amount, direction, note, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?)
            """,
            (user_id, person_name.strip().title(), round(float(amount), 2), clean_dir, note.strip(), now),
        )
        uid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM udhaar_entries WHERE id = ?", (uid,)).fetchone()
    return dict(row)


def list_udhaar(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM udhaar_entries WHERE user_id = ? ORDER BY status ASC, id DESC",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def settle_udhaar(user_id: str, udhaar_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE udhaar_entries SET status = 'settled' WHERE id = ? AND user_id = ?",
            (udhaar_id, user_id),
        )
        return cur.rowcount > 0


def create_savings_goal(
    user_id: str,
    title: str,
    target_amount: float,
    saved_amount: float = 0.0,
    target_date: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO savings_goals (user_id, title, target_amount, saved_amount, target_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, title.strip(), round(float(target_amount), 2), round(float(saved_amount), 2), target_date.strip(), now),
        )
        gid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM savings_goals WHERE id = ?", (gid,)).fetchone()
    return _format_goal(dict(row))


def _format_goal(g: dict[str, Any]) -> dict[str, Any]:
    target = float(g.get("target_amount") or 0)
    saved = float(g.get("saved_amount") or 0)
    pct = round((saved / target) * 100, 1) if target > 0 else 0.0
    return {
        **g,
        "pct_saved": min(100.0, pct),
        "remaining": round(max(0.0, target - saved), 2),
    }


def list_savings_goals(user_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM savings_goals WHERE user_id = ? ORDER BY id DESC",
            (user_id,),
        ).fetchall()
    return [_format_goal(dict(r)) for r in rows]


def contribute_savings_goal(user_id: str, goal_id: int, amount: float) -> dict[str, Any] | None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE savings_goals SET saved_amount = saved_amount + ? WHERE id = ? AND user_id = ?",
            (round(float(amount), 2), goal_id, user_id),
        )
        row = conn.execute(
            "SELECT * FROM savings_goals WHERE id = ? AND user_id = ?",
            (goal_id, user_id),
        ).fetchone()
    return _format_goal(dict(row)) if row else None


def delete_savings_goal(user_id: str, goal_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM savings_goals WHERE id = ? AND user_id = ?",
            (goal_id, user_id),
        )
        return cur.rowcount > 0


def get_user_cache(user_id: str, cache_key: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT payload_json FROM user_cache WHERE user_id = ? AND cache_key = ?",
            (user_id, cache_key),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload_json"])
    except json.JSONDecodeError:
        return None


def set_user_cache(user_id: str, cache_key: str, payload: dict[str, Any]) -> None:
    now = _now_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_cache (user_id, cache_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, cache_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (user_id, cache_key, json.dumps(payload), now),
        )


def invalidate_user_cache(user_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM user_cache WHERE user_id = ?", (user_id,))


def update_bill_items_triage(bill_id: int, triaged_items: list[dict[str, Any]], triage_source: str) -> None:
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM bill_items WHERE bill_id = ? ORDER BY id ASC",
            (bill_id,),
        ).fetchall()
        for row, item in zip(existing, triaged_items):
            conn.execute(
                """
                UPDATE bill_items
                SET category = ?, priority = ?, flagged = ?, bucket = ?, review_status = ?
                WHERE id = ? AND manual_override = 0
                """,
                (
                    item.get("category", "other"),
                    float(item.get("priority", 0) or 0),
                    1 if item.get("flagged") else 0,
                    item.get("bucket", "Essential"),
                    item.get("review_status", "none"),
                    row["id"],
                ),
            )
        conn.execute("UPDATE bills SET triage_source = ? WHERE id = ?", (triage_source, bill_id))
