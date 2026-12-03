# -*- coding: utf-8 -*-
"""
Razorpay Payment Gateway Integration, Signature Verification, Webhooks & Refunds.
- Creates Razorpay Orders server-side using RAZORPAY_KEY_ID & RAZORPAY_KEY_SECRET.
- Never exposes RAZORPAY_KEY_SECRET, bank/IFSC, personal UPI, or account details.
- Never collects or stores card numbers, CVV, or UPI PIN.
- Prevents duplicate payment processing and duplicate subscription activation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from typing import Any, Dict

from fastapi import HTTPException, status

from config import settings
from database import db

try:
    import razorpay  # type: ignore
except ImportError:
    razorpay = None

BILLING_PERIOD_LABEL = "Monthly (30 days)"


def _get_razorpay_client():
    if not settings.razorpay_configured:
        return None
    if razorpay is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="razorpay Python SDK is not installed.",
        )
    return razorpay.Client(auth=(settings.razorpay_key_id, settings.razorpay_key_secret))


def verify_razorpay_signature(order_id: str, payment_id: str, signature: str, secret: str) -> bool:
    """Constant-time HMAC-SHA256 check per Razorpay payment verification spec."""
    if not (order_id and payment_id and signature and secret):
        return False
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def verify_webhook_signature(raw_body: bytes, signature: str, webhook_secret: str) -> bool:
    if not (raw_body and signature and webhook_secret):
        return False
    expected = hmac.new(webhook_secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def create_checkout_order(user: Dict[str, Any], plan_code: str) -> Dict[str, Any]:
    plan = db.get_plan(plan_code)
    if not plan or plan_code == "free":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please choose a paid plan (basic or pro).")

    amount = int(plan["price_subunit"])
    currency = plan["currency"]
    receipt_code = f"rcpt_{user['id']}_{plan_code}_{uuid.uuid4().hex[:8]}"

    client = _get_razorpay_client()
    if client is not None:
        try:
            rp_order = client.order.create(
                {
                    "amount": amount,
                    "currency": currency,
                    "receipt": receipt_code,
                    "notes": {
                        "user_id": str(user["id"]),
                        "plan_code": plan_code,
                        "billing_period": BILLING_PERIOD_LABEL,
                    },
                }
            )
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unable to initialize Razorpay checkout order. Please verify gateway configuration.",
            )
        order_id = rp_order["id"]
        provider = "razorpay"
        db.create_payment_order(
            user_id=user["id"],
            plan_code=plan_code,
            provider=provider,
            order_id=order_id,
            amount_subunit=amount,
            currency=currency,
            receipt_code=receipt_code,
            billing_period=BILLING_PERIOD_LABEL,
        )
        return {
            "mode": "razorpay",
            "key_id": settings.razorpay_key_id,  # Public key only — secret never sent to frontend
            "business_name": settings.business_brand_name,
            "billing_period": BILLING_PERIOD_LABEL,
            "order_id": order_id,
            "amount_subunit": amount,
            "currency": currency,
            "plan": plan,
            "receipt": receipt_code,
            "prefill": {"name": user["full_name"], "email": user["email"]},
        }

    # Local Sandbox Checkout when Razorpay keys are not yet configured
    if not settings.allow_sandbox_billing:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment gateway is not configured on the server.",
        )

    order_id = f"order_sandbox_{uuid.uuid4().hex[:12]}"
    db.create_payment_order(
        user_id=user["id"],
        plan_code=plan_code,
        provider="sandbox",
        order_id=order_id,
        amount_subunit=amount,
        currency=currency,
        receipt_code=receipt_code,
        billing_period=BILLING_PERIOD_LABEL,
    )
    return {
        "mode": "sandbox",
        "key_id": "",
        "business_name": settings.business_brand_name,
        "billing_period": BILLING_PERIOD_LABEL,
        "order_id": order_id,
        "amount_subunit": amount,
        "currency": currency,
        "plan": plan,
        "receipt": receipt_code,
        "prefill": {"name": user["full_name"], "email": user["email"]},
    }


def complete_checkout_verification(
    user: Dict[str, Any],
    order_id: str,
    payment_id: str,
    signature: str = "",
    payment_method: str = "",
) -> Dict[str, Any]:
    order = db.get_payment_by_order_id(order_id)
    if not order or int(order["user_id"]) != int(user["id"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment order not found for this user.")

    if order["status"] == "refunded":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This payment order has been refunded and cannot be reused.",
        )

    if order["status"] == "paid":
        sub = db.get_active_subscription(user["id"])
        return {"payment": order, "subscription": sub, "already_processed": True}

    resolved_method = (payment_method or "").strip().lower()[:32]

    if order["provider"] == "razorpay":
        if not verify_razorpay_signature(order_id, payment_id, signature, settings.razorpay_key_secret):
            db.mark_payment_failed(order_id, payment_id=payment_id, reason="Signature verification failed")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Razorpay payment signature.")
        # Best-effort fetch of non-sensitive payment method label ('upi', 'card', 'netbanking', 'wallet')
        if not resolved_method:
            client = _get_razorpay_client()
            if client is not None and payment_id:
                try:
                    rp_pay = client.payment.fetch(payment_id)
                    resolved_method = str(rp_pay.get("method") or "")[:32]
                except Exception:
                    pass
    elif order["provider"] == "sandbox":
        if not settings.allow_sandbox_billing:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Sandbox billing is disabled.")
        if not payment_id:
            payment_id = f"pay_sandbox_{uuid.uuid4().hex[:10]}"
        if not resolved_method:
            resolved_method = "sandbox_test"
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported payment provider.")

    try:
        updated_payment, newly_paid = db.mark_payment_paid(order_id, payment_id, payment_method=resolved_method)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This payment ID has already been processed.",
        )

    if newly_paid:
        sub = db.activate_subscription(
            user_id=user["id"],
            plan_code=order["plan_code"],
            provider=order["provider"],
            provider_sub_id=payment_id,
            days=30,
        )
    else:
        sub = db.get_active_subscription(user["id"])

    return {"payment": updated_payment, "subscription": sub, "already_processed": not newly_paid}


def record_checkout_outcome(
    user: Dict[str, Any],
    order_id: str,
    payment_id: str = "",
    reason: str = "",
    cancelled: bool = False,
) -> Dict[str, Any]:
    order = db.get_payment_by_order_id(order_id)
    if not order or int(order["user_id"]) != int(user["id"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment order not found.")
    if order["status"] in ("paid", "refunded"):
        return order
    if cancelled:
        updated = db.mark_payment_cancelled(order_id, reason=reason or "Cancelled by customer")
    else:
        updated = db.mark_payment_failed(order_id, payment_id=payment_id, reason=reason or "Payment failed")
    return updated or order


def process_razorpay_webhook(raw_body: bytes, signature: str) -> Dict[str, Any]:
    if not settings.razorpay_webhook_secret:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Webhook secret not configured.")
    if not verify_webhook_signature(raw_body, signature, settings.razorpay_webhook_secret):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid webhook signature.")

    event = json.loads(raw_body.decode("utf-8"))
    event_name = event.get("event", "")
    payload = event.get("payload", {})

    if event_name in ("payment.captured", "order.paid"):
        entity = payload.get("payment", {}).get("entity", {})
        order_id = entity.get("order_id", "")
        payment_id = entity.get("id", "")
        method = str(entity.get("method") or "")[:32]
        order = db.get_payment_by_order_id(order_id)
        if order and order["status"] not in ("paid", "refunded"):
            try:
                _, newly_paid = db.mark_payment_paid(order_id, payment_id, payment_method=method)
                if newly_paid:
                    db.activate_subscription(
                        user_id=order["user_id"],
                        plan_code=order["plan_code"],
                        provider="razorpay",
                        provider_sub_id=payment_id,
                        days=30,
                    )
            except ValueError:
                pass

    elif event_name == "payment.failed":
        entity = payload.get("payment", {}).get("entity", {})
        order_id = entity.get("order_id", "")
        payment_id = entity.get("id", "")
        reason = entity.get("error_description") or entity.get("error_reason") or "Payment failed"
        if order_id:
            db.mark_payment_failed(order_id, payment_id=payment_id, reason=str(reason))

    elif event_name in ("refund.processed", "refund.created"):
        refund_entity = payload.get("refund", {}).get("entity", {})
        payment_id = refund_entity.get("payment_id", "")
        refund_id = refund_entity.get("id", "")
        refund_amount = int(refund_entity.get("amount") or 0)
        payment = db.get_payment_by_payment_id(payment_id)
        if payment and payment["status"] != "refunded":
            db.mark_payment_refunded(payment["order_id"], refund_id, refund_amount or payment["amount_subunit"])
            db.revoke_paid_subscription_to_free(int(payment["user_id"]))

    return {"received": True, "event": event_name}


def issue_payment_refund(record_id: int, reason: str = "") -> Dict[str, Any]:
    payment = db.admin_get_payment_detail(record_id)
    if not payment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payment record not found.")
    if payment["status"] == "refunded":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payment has already been refunded.")
    if payment["status"] != "paid":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Only successful ('paid') payments can be refunded (current status: {payment['status']}).",
        )

    amount = int(payment["amount_subunit"])
    if payment["provider"] == "razorpay":
        client = _get_razorpay_client()
        if client is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Razorpay credentials are not configured to process this refund.",
            )
        if not payment.get("payment_id"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing Razorpay payment ID.")
        try:
            rp_refund = client.payment.refund(
                payment["payment_id"],
                {
                    "amount": amount,
                    "notes": {"reason": (reason or "Admin issued refund")[:180], "order_id": payment["order_id"]},
                },
            )
            refund_id = str(rp_refund.get("id") or f"rfnd_{uuid.uuid4().hex[:10]}")
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Razorpay refund request failed. Please check the payment status in Razorpay.",
            )
    elif payment["provider"] == "sandbox":
        refund_id = f"rfnd_sandbox_{uuid.uuid4().hex[:10]}"
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported payment provider for refund.")

    db.mark_payment_refunded(payment["order_id"], refund_id=refund_id, refund_amount_subunit=amount)
    db.revoke_paid_subscription_to_free(int(payment["user_id"]))
    return db.admin_get_payment_detail(record_id) or payment
