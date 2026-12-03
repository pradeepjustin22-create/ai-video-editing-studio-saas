# -*- coding: utf-8 -*-
"""
Administrator-Only Payment Dashboard Routes.
Strictly gated by require_admin (HTTP 403 for non-admin accounts).
Never exposes Razorpay secrets, bank numbers, IFSC, or personal UPI IDs.
"""

from __future__ import annotations

import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from auth import require_admin
from billing import issue_payment_refund
from database import db

router = APIRouter(prefix="/api/admin", tags=["admin"])


class RefundRequest(BaseModel):
    reason: str = ""


class UpdatePlanRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    price_subunit: int = Field(..., ge=0)
    monthly_render_limit: int = Field(..., ge=-1)
    max_upload_mb: int = Field(..., ge=10, le=10240)
    max_export_quality: str = Field(...)


class UpdateUserRequest(BaseModel):
    is_active: Optional[bool] = None
    plan_code: Optional[str] = None


def _csv_safe(val: object) -> str:
    """Neutralizes spreadsheet formula injection (=, +, -, @) in CSV exports."""
    s = str(val if val is not None else "")
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _sanitize_admin_payment(row: dict) -> dict:
    return {
        "id": row["id"],
        "receipt_code": row["receipt_code"],
        "customer_name": row.get("customer_name", ""),
        "customer_email": row.get("customer_email", ""),
        "order_id": row["order_id"],
        "payment_id": row.get("payment_id", ""),
        "plan_code": row["plan_code"],
        "plan_name": row.get("plan_name") or row["plan_code"].title(),
        "billing_period": row.get("billing_period", "Monthly (30 days)"),
        "amount_subunit": row["amount_subunit"],
        "currency": row["currency"],
        "payment_method": row.get("payment_method", ""),
        "provider": row["provider"],
        "status": row["status"],
        "failure_reason": row.get("failure_reason", ""),
        "refund_id": row.get("refund_id", ""),
        "refund_amount_subunit": row.get("refund_amount_subunit", 0),
        "refunded_at": row.get("refunded_at", ""),
        "created_at": row["created_at"],
        "verified_at": row.get("verified_at", ""),
    }


@router.get("/payments")
def admin_list_payments(
    search: str = Query(default=""),
    status_filter: str = Query(default="all", alias="status"),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    admin=Depends(require_admin),
):
    stats = db.admin_get_payment_stats()
    rows = db.admin_list_payments(
        search=search,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
    )
    return {
        "stats": stats,
        "payments": [_sanitize_admin_payment(r) for r in rows],
    }


@router.get("/payments/export.csv")
def admin_export_payments_csv(
    search: str = Query(default=""),
    status_filter: str = Query(default="all", alias="status"),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    admin=Depends(require_admin),
):
    rows = db.admin_list_payments(
        search=search,
        status_filter=status_filter,
        date_from=date_from,
        date_to=date_to,
        limit=5000,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Receipt Code",
            "Customer Name",
            "Customer Email",
            "Order ID",
            "Payment ID",
            "Plan",
            "Billing Period",
            "Amount",
            "Currency",
            "Method",
            "Provider",
            "Status",
            "Failure Reason",
            "Refund ID",
            "Created At",
            "Verified At",
        ]
    )
    for r in rows:
        amount_display = f"{(int(r['amount_subunit']) / 100):.2f}"
        writer.writerow(
            [
                _csv_safe(r["receipt_code"]),
                _csv_safe(r.get("customer_name", "")),
                _csv_safe(r.get("customer_email", "")),
                _csv_safe(r["order_id"]),
                _csv_safe(r.get("payment_id", "")),
                _csv_safe(r.get("plan_name") or r["plan_code"]),
                _csv_safe(r.get("billing_period", "Monthly (30 days)")),
                amount_display,
                _csv_safe(r["currency"]),
                _csv_safe(r.get("payment_method", "")),
                _csv_safe(r["provider"]),
                _csv_safe(r["status"]),
                _csv_safe(r.get("failure_reason", "")),
                _csv_safe(r.get("refund_id", "")),
                _csv_safe(r["created_at"]),
                _csv_safe(r.get("verified_at", "")),
            ]
        )

    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="payment_report.csv"'},
    )


@router.get("/payments/{record_id}")
def admin_payment_detail(record_id: int, admin=Depends(require_admin)):
    row = db.admin_get_payment_detail(record_id)
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment record not found.")
    return {"payment": _sanitize_admin_payment(row)}


@router.post("/payments/{record_id}/refund")
def admin_refund_payment(record_id: int, body: RefundRequest, admin=Depends(require_admin)):
    updated = issue_payment_refund(record_id, reason=body.reason.strip())
    return {"ok": True, "payment": _sanitize_admin_payment(updated)}


@router.get("/plans")
def admin_get_plans(admin=Depends(require_admin)):
    return {"plans": db.list_plans()}


@router.put("/plans/{plan_code}")
def admin_update_plan(plan_code: str, body: UpdatePlanRequest, admin=Depends(require_admin)):
    q = body.max_export_quality.strip().lower()
    if q not in ("720p", "1080p", "2k", "4k"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Quality must be 720p, 1080p, 2k, or 4k.")
    if plan_code == "free" and body.price_subunit != 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Free plan price must remain 0.")
    updated = db.admin_update_plan(
        plan_code=plan_code.strip().lower(),
        name=body.name,
        price_subunit=body.price_subunit,
        monthly_render_limit=body.monthly_render_limit,
        max_upload_mb=body.max_upload_mb,
        max_export_quality=q,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found.")
    return {"ok": True, "plan": updated, "plans": db.list_plans()}


@router.get("/users")
def admin_get_users(search: str = Query(default=""), admin=Depends(require_admin)):
    return {"users": db.admin_list_users(search=search)}


@router.patch("/users/{user_id}")
def admin_patch_user(user_id: int, body: UpdateUserRequest, admin=Depends(require_admin)):
    target = db.get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    if body.is_active is not None:
        if int(user_id) == int(admin["id"]) and not body.is_active:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot disable your own admin account.")
        db.admin_set_user_active(user_id, body.is_active)
    if body.plan_code is not None:
        code = body.plan_code.strip().lower()
        if not db.get_plan(code):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid plan code.")
        if code == "free":
            db.revoke_paid_subscription_to_free(user_id)
        else:
            db.activate_subscription(
                user_id=user_id,
                plan_code=code,
                provider="admin_grant",
                provider_sub_id=f"admin_{admin['id']}",
                days=30,
            )
    users = db.admin_list_users(search=target["email"])
    updated_user = next((u for u in users if int(u["id"]) == int(user_id)), None)
    return {"ok": True, "user": updated_user}
