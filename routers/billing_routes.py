# -*- coding: utf-8 -*-
"""Billing routes: configurable plans, Razorpay checkout/verification, fail/cancel, webhook, cancel."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel

from auth import get_current_user
from billing import (
    complete_checkout_verification,
    create_checkout_order,
    process_razorpay_webhook,
    record_checkout_outcome,
)
from config import settings
from database import db
from feature_gate import get_effective_subscription

router = APIRouter(prefix="/api/billing", tags=["billing"])


class CheckoutRequest(BaseModel):
    plan_code: str


class VerifyPaymentRequest(BaseModel):
    order_id: str
    payment_id: str = ""
    signature: str = ""
    payment_method: str = ""


class PaymentOutcomeRequest(BaseModel):
    order_id: str
    payment_id: str = ""
    reason: str = ""
    cancelled: bool = False


@router.get("/plans")
def list_plans():
    return {
        "currency": settings.currency,
        "business_name": settings.business_brand_name,
        "razorpay_enabled": settings.razorpay_configured,
        "sandbox_enabled": settings.allow_sandbox_billing,
        "plans": db.list_plans(),
    }


@router.post("/select-free")
def select_free_plan(user=Depends(get_current_user)):
    db.revoke_paid_subscription_to_free(user["id"])
    return {"ok": True, "subscription": get_effective_subscription(user["id"])}


@router.post("/checkout")
def create_checkout(body: CheckoutRequest, user=Depends(get_current_user)):
    order_payload = create_checkout_order(user, body.plan_code.strip().lower())
    return {"ok": True, "checkout": order_payload}


@router.post("/verify")
def verify_checkout(body: VerifyPaymentRequest, user=Depends(get_current_user)):
    res = complete_checkout_verification(
        user=user,
        order_id=body.order_id.strip(),
        payment_id=body.payment_id.strip(),
        signature=body.signature.strip(),
        payment_method=body.payment_method.strip(),
    )
    sub_ctx = get_effective_subscription(user["id"])
    return {
        "ok": True,
        "payment": res["payment"],
        "subscription": sub_ctx,
        "already_processed": res["already_processed"],
    }


@router.post("/fail")
def record_payment_failure_or_cancel(body: PaymentOutcomeRequest, user=Depends(get_current_user)):
    updated = record_checkout_outcome(
        user=user,
        order_id=body.order_id.strip(),
        payment_id=body.payment_id.strip(),
        reason=body.reason.strip(),
        cancelled=bool(body.cancelled),
    )
    return {"ok": True, "payment": updated}


@router.post("/cancel")
def cancel_subscription(user=Depends(get_current_user)):
    db.cancel_subscription(user["id"])
    return {"ok": True, "subscription": get_effective_subscription(user["id"])}


@router.get("/payments")
def payment_history(user=Depends(get_current_user)):
    return {"payments": db.list_payments_for_user(user["id"])}


@router.post("/webhook")
async def razorpay_webhook(request: Request, x_razorpay_signature: str = Header(default="")):
    raw_body = await request.body()
    return process_razorpay_webhook(raw_body, x_razorpay_signature)
