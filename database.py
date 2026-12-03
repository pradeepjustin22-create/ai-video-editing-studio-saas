# -*- coding: utf-8 -*-
"""
SQLite Database Layer for Users, Configurable Plans, Subscriptions, Payments, Videos, and Edit Jobs.
Never stores credit/debit card numbers, CVV, or bank credentials.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import Settings, settings

_DB_LOCK = threading.RLock()


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    def __init__(self, db_path: Path = settings.db_path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.sync_plans(settings)

    @contextmanager
    def connect(self):
        with _DB_LOCK:
            conn = sqlite3.connect(str(self.db_path), timeout=20, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA journal_mode = WAL;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT NOT NULL UNIQUE,
                    full_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS plans (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    price_subunit INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    monthly_render_limit INTEGER NOT NULL,
                    max_upload_mb INTEGER NOT NULL,
                    max_export_quality TEXT NOT NULL,
                    allowed_tiers_json TEXT NOT NULL,
                    features_json TEXT NOT NULL,
                    is_customized INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS subscriptions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    plan_code TEXT NOT NULL REFERENCES plans(code),
                    status TEXT NOT NULL DEFAULT 'active',
                    provider TEXT NOT NULL DEFAULT 'free',
                    provider_sub_id TEXT NOT NULL DEFAULT '',
                    current_period_start TEXT NOT NULL,
                    current_period_end TEXT NOT NULL,
                    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_subs_user ON subscriptions(user_id, id DESC);

                CREATE TABLE IF NOT EXISTS payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    plan_code TEXT NOT NULL REFERENCES plans(code),
                    provider TEXT NOT NULL,
                    order_id TEXT NOT NULL UNIQUE,
                    payment_id TEXT NOT NULL DEFAULT '',
                    amount_subunit INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    billing_period TEXT NOT NULL DEFAULT 'Monthly (30 days)',
                    payment_method TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'created',
                    failure_reason TEXT NOT NULL DEFAULT '',
                    refund_id TEXT NOT NULL DEFAULT '',
                    refund_amount_subunit INTEGER NOT NULL DEFAULT 0,
                    refunded_at TEXT NOT NULL DEFAULT '',
                    receipt_code TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    verified_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id, id DESC);

                CREATE TABLE IF NOT EXISTS videos (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    parent_video_id TEXT DEFAULT NULL,
                    role TEXT NOT NULL DEFAULT 'original',
                    label TEXT NOT NULL,
                    tool_name TEXT NOT NULL DEFAULT '',
                    filename TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    fps REAL NOT NULL DEFAULT 30.0,
                    duration REAL NOT NULL DEFAULT 0.0,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    has_audio INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_videos_user ON videos(user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS edit_jobs (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    source_video_id TEXT NOT NULL,
                    output_video_id TEXT DEFAULT NULL,
                    job_type TEXT NOT NULL,
                    label TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    progress INTEGER NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_user ON edit_jobs(user_id, created_at DESC);
                """
            )
            # Safe additive migrations for pre-existing databases
            self._ensure_column(conn, "users", "role", "TEXT NOT NULL DEFAULT 'user'")
            self._ensure_column(conn, "plans", "is_customized", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "payments", "billing_period", "TEXT NOT NULL DEFAULT 'Monthly (30 days)'")
            self._ensure_column(conn, "payments", "payment_method", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "payments", "failure_reason", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "payments", "refund_id", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "payments", "refund_amount_subunit", "INTEGER NOT NULL DEFAULT 0")
            self._ensure_column(conn, "payments", "refunded_at", "TEXT NOT NULL DEFAULT ''")
            try:
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_payment_id_unique "
                    "ON payments(payment_id) WHERE payment_id != ''"
                )
            except sqlite3.IntegrityError:
                # Preserve pre-migration duplicate test rows safely before enforcing uniqueness
                conn.execute(
                    """
                    UPDATE payments
                    SET payment_id = payment_id || '_legacy_' || id
                    WHERE payment_id != ''
                      AND id NOT IN (
                        SELECT MIN(id) FROM payments WHERE payment_id != '' GROUP BY payment_id
                      )
                    """
                )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_payments_payment_id_unique "
                    "ON payments(payment_id) WHERE payment_id != ''"
                )

    @staticmethod
    def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def sync_plans(self, cfg: Settings = settings) -> None:
        now = utcnow_iso()
        catalog = cfg.get_plan_catalog()
        with self.connect() as conn:
            for code, item in catalog.items():
                conn.execute(
                    """
                    INSERT INTO plans (
                        code, name, price_subunit, currency, monthly_render_limit,
                        max_upload_mb, max_export_quality, allowed_tiers_json, features_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        name = excluded.name,
                        price_subunit = excluded.price_subunit,
                        currency = excluded.currency,
                        monthly_render_limit = excluded.monthly_render_limit,
                        max_upload_mb = excluded.max_upload_mb,
                        max_export_quality = excluded.max_export_quality,
                        allowed_tiers_json = excluded.allowed_tiers_json,
                        features_json = excluded.features_json,
                        updated_at = excluded.updated_at
                    WHERE plans.is_customized = 0
                    """,
                    (
                        code,
                        item["name"],
                        item["price_subunit"],
                        item["currency"],
                        item["monthly_render_limit"],
                        item["max_upload_mb"],
                        item["max_export_quality"],
                        json.dumps(item["allowed_tiers"]),
                        json.dumps(item["features"]),
                        now,
                    ),
                )

    def list_plans(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM plans ORDER BY price_subunit ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["allowed_tiers"] = json.loads(d.pop("allowed_tiers_json"))
                d["features"] = json.loads(d.pop("features_json"))
                out.append(d)
            return out

    def get_plan(self, plan_code: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM plans WHERE code = ?", (plan_code,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["allowed_tiers"] = json.loads(d.pop("allowed_tiers_json"))
            d["features"] = json.loads(d.pop("features_json"))
            return d

    def admin_update_plan(
        self,
        plan_code: str,
        name: str,
        price_subunit: int,
        monthly_render_limit: int,
        max_upload_mb: int,
        max_export_quality: str,
    ) -> Optional[Dict[str, Any]]:
        now = utcnow_iso()
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM plans WHERE code = ?", (plan_code,)).fetchone()
            if not existing:
                return None
            conn.execute(
                """
                UPDATE plans
                SET name = ?, price_subunit = ?, monthly_render_limit = ?,
                    max_upload_mb = ?, max_export_quality = ?, is_customized = 1, updated_at = ?
                WHERE code = ?
                """,
                (
                    name.strip(),
                    max(0, int(price_subunit)),
                    int(monthly_render_limit),
                    max(10, int(max_upload_mb)),
                    max_export_quality.strip().lower(),
                    now,
                    plan_code,
                ),
            )
        return self.get_plan(plan_code)

    def admin_list_users(self, search: str = "", limit: int = 200) -> List[Dict[str, Any]]:
        clause = "1=1"
        params: List[Any] = []
        if search and search.strip():
            q = f"%{search.strip().lower()}%"
            clause = "(LOWER(u.email) LIKE ? OR LOWER(u.full_name) LIKE ?)"
            params.extend([q, q])
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    u.id, u.email, u.full_name, u.role, u.is_active, u.created_at,
                    COALESCE((
                        SELECT s.plan_code FROM subscriptions s
                        WHERE s.user_id = u.id AND s.status = 'active'
                        ORDER BY s.id DESC LIMIT 1
                    ), 'free') AS active_plan,
                    COALESCE((
                        SELECT s.current_period_end FROM subscriptions s
                        WHERE s.user_id = u.id AND s.status = 'active'
                        ORDER BY s.id DESC LIMIT 1
                    ), '') AS period_end
                FROM users u
                WHERE {clause}
                ORDER BY u.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def admin_set_user_active(self, user_id: int, is_active: bool) -> Optional[Dict[str, Any]]:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?",
                (1 if is_active else 0, now, user_id),
            )
            row = conn.execute(
                "SELECT id, email, full_name, role, is_active, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
            return dict(row) if row else None

    # Users
    def create_user(self, email: str, full_name: str, password_hash: str, role: Optional[str] = None) -> Dict[str, Any]:
        now = utcnow_iso()
        norm_email = email.strip().lower()
        assigned_role = role or ("admin" if norm_email in settings.admin_emails else "user")
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO users (email, full_name, password_hash, role, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (norm_email, full_name.strip(), password_hash, assigned_role, now, now),
            )
            user_id = cur.lastrowid
            # Assign Pro plan to admins for testing, Free plan to regular users on signup
            initial_plan = "pro" if assigned_role == "admin" else "free"
            initial_provider = "admin_grant" if assigned_role == "admin" else "free"
            period_end = (datetime.now(timezone.utc) + timedelta(days=3650)).isoformat()
            conn.execute(
                """
                INSERT INTO subscriptions (
                    user_id, plan_code, status, provider, provider_sub_id,
                    current_period_start, current_period_end, cancel_at_period_end, created_at, updated_at
                ) VALUES (?, ?, 'active', ?, '', ?, ?, 0, ?, ?)
                """,
                (user_id, initial_plan, initial_provider, now, period_end, now, now),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row)

    def set_user_role(self, user_id: int, role: str) -> Dict[str, Any]:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE users SET role = ?, updated_at = ? WHERE id = ?",
                (role, now, user_id),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row)

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
            return dict(row) if row else None

    def get_user_by_id(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None

    def update_user_profile(self, user_id: int, full_name: str) -> Dict[str, Any]:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE users SET full_name = ?, updated_at = ? WHERE id = ?",
                (full_name.strip(), now, user_id),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return dict(row)

    def update_user_password(self, user_id: int, new_hash: str) -> None:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (new_hash, now, user_id),
            )

    # Subscriptions & Payments
    def get_active_subscription(self, user_id: int) -> Dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM subscriptions WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            if not row:
                now = utcnow_iso()
                end = (datetime.now(timezone.utc) + timedelta(days=3650)).isoformat()
                conn.execute(
                    """
                    INSERT INTO subscriptions (
                        user_id, plan_code, status, provider, provider_sub_id,
                        current_period_start, current_period_end, cancel_at_period_end, created_at, updated_at
                    ) VALUES (?, 'free', 'active', 'free', '', ?, ?, 0, ?, ?)
                    """,
                    (user_id, now, end, now, now),
                )
                row = conn.execute(
                    "SELECT * FROM subscriptions WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                    (user_id,),
                ).fetchone()

            sub = dict(row)
            # Check expiration for paid subscriptions
            if sub["plan_code"] != "free" and sub["status"] == "active":
                try:
                    end_dt = datetime.fromisoformat(sub["current_period_end"])
                    if end_dt < datetime.now(timezone.utc):
                        now = utcnow_iso()
                        conn.execute(
                            "UPDATE subscriptions SET status = 'expired', updated_at = ? WHERE id = ?",
                            (now, sub["id"]),
                        )
                        sub["status"] = "expired"
                except ValueError:
                    pass
            return sub

    def activate_subscription(
        self,
        user_id: int,
        plan_code: str,
        provider: str,
        provider_sub_id: str = "",
        days: int = 30,
    ) -> Dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        end = (now_dt + timedelta(days=days)).isoformat()
        with self.connect() as conn:
            conn.execute(
                "UPDATE subscriptions SET status = 'superseded', updated_at = ? WHERE user_id = ? AND status = 'active'",
                (now, user_id),
            )
            cur = conn.execute(
                """
                INSERT INTO subscriptions (
                    user_id, plan_code, status, provider, provider_sub_id,
                    current_period_start, current_period_end, cancel_at_period_end, created_at, updated_at
                ) VALUES (?, ?, 'active', ?, ?, ?, ?, 0, ?, ?)
                """,
                (user_id, plan_code, provider, provider_sub_id, now, end, now, now),
            )
            row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def cancel_subscription(self, user_id: int) -> Dict[str, Any]:
        sub = self.get_active_subscription(user_id)
        if sub["plan_code"] == "free":
            return sub
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                "UPDATE subscriptions SET cancel_at_period_end = 1, updated_at = ? WHERE id = ?",
                (now, sub["id"]),
            )
            row = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (sub["id"],)).fetchone()
            return dict(row)

    def create_payment_order(
        self,
        user_id: int,
        plan_code: str,
        provider: str,
        order_id: str,
        amount_subunit: int,
        currency: str,
        receipt_code: str,
        billing_period: str = "Monthly (30 days)",
    ) -> Dict[str, Any]:
        now = utcnow_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO payments (
                    user_id, plan_code, provider, order_id, payment_id,
                    amount_subunit, currency, billing_period, status, receipt_code, created_at
                ) VALUES (?, ?, ?, ?, '', ?, ?, ?, 'created', ?, ?)
                """,
                (user_id, plan_code, provider, order_id, amount_subunit, currency, billing_period, receipt_code, now),
            )
            row = conn.execute("SELECT * FROM payments WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_payment_by_order_id(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            return dict(row) if row else None

    def get_payment_by_payment_id(self, payment_id: str) -> Optional[Dict[str, Any]]:
        if not payment_id:
            return None
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM payments WHERE payment_id = ?", (payment_id,)).fetchone()
            return dict(row) if row else None

    def mark_payment_paid(
        self,
        order_id: str,
        payment_id: str,
        payment_method: str = "",
    ) -> tuple[Optional[Dict[str, Any]], bool]:
        """Atomically marks an order paid once; returns (payment_row, newly_paid)."""
        now = utcnow_iso()
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            if not existing:
                return None, False
            if existing["status"] == "paid":
                return dict(existing), False
            if payment_id:
                dup = conn.execute(
                    "SELECT id FROM payments WHERE payment_id = ? AND order_id != ?",
                    (payment_id, order_id),
                ).fetchone()
                if dup:
                    raise ValueError("Duplicate payment_id detected.")
            cur = conn.execute(
                """
                UPDATE payments
                SET payment_id = ?, payment_method = ?, status = 'paid', failure_reason = '', verified_at = ?
                WHERE order_id = ? AND status != 'paid' AND status != 'refunded'
                """,
                (payment_id, payment_method, now, order_id),
            )
            row = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            return (dict(row) if row else None), (cur.rowcount > 0)

    def mark_payment_failed(self, order_id: str, payment_id: str = "", reason: str = "") -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            if not existing:
                return None
            if existing["status"] in ("paid", "refunded"):
                return dict(existing)
            conn.execute(
                """
                UPDATE payments
                SET payment_id = CASE WHEN ? != '' THEN ? ELSE payment_id END,
                    status = 'failed',
                    failure_reason = ?
                WHERE order_id = ? AND status IN ('created', 'pending', 'failed', 'cancelled')
                """,
                (payment_id, payment_id, (reason or "Payment failed")[:300], order_id),
            )
            row = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            return dict(row) if row else None

    def mark_payment_cancelled(self, order_id: str, reason: str = "Cancelled by customer") -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            existing = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            if not existing:
                return None
            if existing["status"] in ("paid", "refunded"):
                return dict(existing)
            conn.execute(
                """
                UPDATE payments
                SET status = 'cancelled', failure_reason = ?
                WHERE order_id = ? AND status IN ('created', 'pending')
                """,
                ((reason or "Cancelled by customer")[:300], order_id),
            )
            row = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            return dict(row) if row else None

    def mark_payment_refunded(
        self,
        order_id: str,
        refund_id: str,
        refund_amount_subunit: int,
    ) -> Optional[Dict[str, Any]]:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE payments
                SET status = 'refunded', refund_id = ?, refund_amount_subunit = ?, refunded_at = ?
                WHERE order_id = ?
                """,
                (refund_id, int(refund_amount_subunit), now, order_id),
            )
            row = conn.execute("SELECT * FROM payments WHERE order_id = ?", (order_id,)).fetchone()
            return dict(row) if row else None

    def revoke_paid_subscription_to_free(self, user_id: int) -> Dict[str, Any]:
        return self.activate_subscription(
            user_id=user_id,
            plan_code="free",
            provider="free",
            provider_sub_id="",
            days=3650,
        )

    def list_payments_for_user(self, user_id: int, limit: int = 25) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM payments WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def admin_get_payment_stats(self) -> Dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN status = 'paid' THEN amount_subunit ELSE 0 END), 0) AS total_revenue_subunit,
                    COALESCE(SUM(CASE WHEN status = 'refunded' THEN refund_amount_subunit ELSE 0 END), 0) AS total_refunded_subunit,
                    COALESCE(SUM(CASE WHEN status = 'paid' THEN 1 ELSE 0 END), 0) AS successful_count,
                    COALESCE(SUM(CASE WHEN status IN ('created', 'pending') THEN 1 ELSE 0 END), 0) AS pending_count,
                    COALESCE(SUM(CASE WHEN status IN ('failed', 'cancelled') THEN 1 ELSE 0 END), 0) AS failed_count,
                    COALESCE(SUM(CASE WHEN status = 'refunded' THEN 1 ELSE 0 END), 0) AS refunded_count,
                    COUNT(*) AS total_count
                FROM payments
                """
            ).fetchone()
            return dict(row) if row else {}

    def admin_list_payments(
        self,
        search: str = "",
        status_filter: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 250,
    ) -> List[Dict[str, Any]]:
        clauses = ["1=1"]
        params: List[Any] = []
        if search and search.strip():
            q = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(u.full_name) LIKE ? OR LOWER(u.email) LIKE ? OR LOWER(p.payment_id) LIKE ? OR LOWER(p.order_id) LIKE ? OR LOWER(p.receipt_code) LIKE ?)"
            )
            params.extend([q, q, q, q, q])
        if status_filter and status_filter.strip().lower() != "all":
            st = status_filter.strip().lower()
            if st == "pending":
                clauses.append("p.status IN ('created', 'pending')")
            else:
                clauses.append("p.status = ?")
                params.append(st)
        if date_from and date_from.strip():
            clauses.append("SUBSTR(p.created_at, 1, 10) >= ?")
            params.append(date_from.strip()[:10])
        if date_to and date_to.strip():
            clauses.append("SUBSTR(p.created_at, 1, 10) <= ?")
            params.append(date_to.strip()[:10])

        where_sql = " AND ".join(clauses)
        params.append(int(limit))
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    p.*,
                    u.full_name AS customer_name,
                    u.email AS customer_email,
                    pl.name AS plan_name
                FROM payments p
                JOIN users u ON u.id = p.user_id
                LEFT JOIN plans pl ON pl.code = p.plan_code
                WHERE {where_sql}
                ORDER BY p.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def admin_get_payment_detail(self, record_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    p.*,
                    u.full_name AS customer_name,
                    u.email AS customer_email,
                    pl.name AS plan_name
                FROM payments p
                JOIN users u ON u.id = p.user_id
                LEFT JOIN plans pl ON pl.code = p.plan_code
                WHERE p.id = ?
                """,
                (record_id,),
            ).fetchone()
            return dict(row) if row else None

    # Usage tracking
    def count_monthly_renders(self, user_id: int) -> int:
        month_prefix = datetime.now(timezone.utc).strftime("%Y-%m")
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM edit_jobs
                WHERE user_id = ? AND status IN ('queued', 'running', 'completed')
                  AND created_at LIKE ?
                """,
                (user_id, f"{month_prefix}%"),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # Videos & Jobs
    def add_video(self, video: Dict[str, Any]) -> Dict[str, Any]:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO videos (
                    id, user_id, parent_video_id, role, label, tool_name, filename,
                    rel_path, width, height, fps, duration, size_bytes, has_audio, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video["id"],
                    video["user_id"],
                    video.get("parent_video_id"),
                    video.get("role", "original"),
                    video["label"],
                    video.get("tool_name", ""),
                    video["filename"],
                    video["rel_path"],
                    int(video.get("width", 0)),
                    int(video.get("height", 0)),
                    float(video.get("fps", 30.0)),
                    float(video.get("duration", 0.0)),
                    int(video.get("size_bytes", 0)),
                    1 if video.get("has_audio", True) else 0,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM videos WHERE id = ?", (video["id"],)).fetchone()
            return dict(row)

    def get_video_for_user(self, video_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM videos WHERE id = ? AND user_id = ?",
                (video_id, user_id),
            ).fetchone()
            return dict(row) if row else None

    def list_videos_for_user(self, user_id: int, limit: int = 50) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM videos WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_video_for_user(self, video_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM videos WHERE id = ? AND user_id = ?",
                (video_id, user_id),
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM videos WHERE id = ? AND user_id = ?", (video_id, user_id))
            return dict(row)

    def create_job(self, job_id: str, user_id: int, source_video_id: str, job_type: str, label: str) -> Dict[str, Any]:
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO edit_jobs (
                    id, user_id, source_video_id, output_video_id, job_type, label,
                    status, progress, message, error, created_at, updated_at
                ) VALUES (?, ?, ?, NULL, ?, ?, 'queued', 5, 'Queued for processing...', '', ?, ?)
                """,
                (job_id, user_id, source_video_id, job_type, label, now, now),
            )
            row = conn.execute("SELECT * FROM edit_jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row)

    def update_job(self, job_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        if not fields:
            return None
        fields["updated_at"] = utcnow_iso()
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [job_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE edit_jobs SET {sets} WHERE id = ?", vals)
            row = conn.execute("SELECT * FROM edit_jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def get_job_for_user(self, job_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM edit_jobs WHERE id = ? AND user_id = ?",
                (job_id, user_id),
            ).fetchone()
            return dict(row) if row else None

    def list_jobs_for_user(self, user_id: int, limit: int = 25) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM edit_jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]


db = Database()
