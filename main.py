# -*- coding: utf-8 -*-
"""
AI Video Editing Studio SaaS — FastAPI Application Entrypoint.
Serves the dark-themed web dashboard and mounts auth, billing, account, and studio APIs.
"""

from __future__ import annotations

import html
import os
import sys
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

# Ensure web_app directory is on sys.path even when launched from another directory
WEB_APP_DIR = Path(__file__).resolve().parent
if str(WEB_APP_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_APP_DIR))

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from auth import hash_password, verify_password
from config import STATIC_DIR, settings
from database import db
from routers.account_routes import router as account_router
from routers.admin_routes import router as admin_router
from routers.auth_routes import router as auth_router
from routers.billing_routes import router as billing_router
from routers.studio_routes import router as studio_router

def ensure_demo_reviewer_account() -> Optional[Dict[str, Any]]:
    """Seeds/syncs an optional non-admin reviewer demo account from Render env vars."""
    email = (settings.demo_reviewer_email or "").strip().lower()
    password = settings.demo_reviewer_password or ""
    if not email or len(password) < 6:
        return None
    if email in settings.admin_emails:
        return None
    existing = db.get_user_by_email(email)
    if not existing:
        return db.create_user(
            email=email,
            full_name=settings.demo_reviewer_name,
            password_hash=hash_password(password),
            role="user",
        )
    if existing.get("role") != "user":
        existing = db.set_user_role(existing["id"], "user")
    if not existing.get("is_active"):
        db.admin_set_user_active(existing["id"], True)
    if not verify_password(password, existing["password_hash"]):
        db.update_user_password(existing["id"], hash_password(password))
    return db.get_user_by_email(email)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    ensure_demo_reviewer_account()
    yield


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=_lifespan)
ensure_demo_reviewer_account()

app.include_router(auth_router)
app.include_router(billing_router)
app.include_router(account_router)
app.include_router(studio_router)
app.include_router(admin_router)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "app": settings.app_name,
        "currency": settings.currency,
        "plans_count": len(db.list_plans()),
    }


@app.get("/")
def serve_root():
    return FileResponse(STATIC_DIR / "index.html")


def _support_email() -> str:
    explicit = os.environ.get("SUPPORT_EMAIL", "").strip()
    if explicit:
        return explicit
    for e in sorted(settings.admin_emails):
        if e != "admin@studio.local":
            return e
    return "support@aivideoeditingstudio.com"


def _render_policy_page(title: str, body_html: str) -> HTMLResponse:
    brand = html.escape(settings.business_brand_name)
    safe_title = html.escape(title)
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title} — {brand}</title>
  <link rel="stylesheet" href="/static/styles.css" />
</head>
<body>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand">
        <div class="brand-logo" aria-hidden="true">AI</div>
        <div>
          <h1 class="brand-name">{brand}</h1>
          <p class="brand-sub">Legal &amp; Support Policies</p>
        </div>
      </div>
      <div class="topbar-right">
        <a class="btn btn-primary btn-sm" href="/">Back to Studio</a>
      </div>
    </header>
    <main class="main-content">
      <article class="card policy-card">
        <h2>{safe_title}</h2>
        {body_html}
      </article>
    </main>
    <footer class="site-footer">
      <span>&copy; 2026 {brand}. All rights reserved.</span>
      <nav class="footer-links" aria-label="Legal and support links">
        <a href="/terms">Terms &amp; Conditions</a>
        <a href="/privacy">Privacy Policy</a>
        <a href="/refund-policy">Refund &amp; Cancellation Policy</a>
        <a href="/contact">Contact Us</a>
      </nav>
    </footer>
  </div>
</body>
</html>"""
    return HTMLResponse(content=page)


@app.get("/terms", response_class=HTMLResponse)
def terms_page():
    brand = html.escape(settings.business_brand_name)
    support = html.escape(_support_email())
    return _render_policy_page(
        "Terms & Conditions",
        f"""
        <p>Welcome to <strong>{brand}</strong>. By creating an account or purchasing a monthly subscription on our platform, you agree to these Terms &amp; Conditions.</p>
        <h3>1. Services Provided</h3>
        <p>{brand} provides browser-based video editing, enhancement, AI captioning, and HD/4K export tools across Free, Basic, and Pro monthly subscription plans.</p>
        <h3>2. Subscriptions &amp; Billing</h3>
        <p>Paid plans (Basic and Pro) are billed monthly (30-day access period) in the displayed currency via Razorpay Checkout. Plan features, monthly render limits, upload limits, and export quality are enforced according to your active plan.</p>
        <h3>3. Acceptable Use</h3>
        <p>You retain full ownership of the videos you upload and export. You agree not to upload unlawful, infringing, or harmful content or attempt to bypass subscription limits or security controls.</p>
        <h3>4. Support</h3>
        <p>For billing or technical assistance, contact <a href="mailto:{support}">{support}</a>.</p>
        """,
    )


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page():
    brand = html.escape(settings.business_brand_name)
    support = html.escape(_support_email())
    return _render_policy_page(
        "Privacy Policy",
        f"""
        <p><strong>{brand}</strong> respects your privacy and handles account and media data securely.</p>
        <h3>1. Information We Collect</h3>
        <p>We collect your name, email address, securely hashed password, and metadata about the videos you upload and edit in your private account workspace.</p>
        <h3>2. Payment Security</h3>
        <p>All online payments are processed securely through <strong>Razorpay</strong>. We never collect, process, or store your credit/debit card numbers, CVV, bank passwords, or UPI PINs on our servers. We store only non-sensitive billing references (Order ID, Payment ID, Receipt Code, amount, and status) for support and accounting.</p>
        <h3>3. Data Isolation &amp; Deletion</h3>
        <p>Uploaded and exported videos are isolated per user account and are not shared publicly. You may delete your videos anytime from your Studio Library, or email <a href="mailto:{support}">{support}</a> for account deletion requests.</p>
        """,
    )


@app.get("/refund-policy", response_class=HTMLResponse)
def refund_policy_page():
    brand = html.escape(settings.business_brand_name)
    support = html.escape(_support_email())
    return _render_policy_page(
        "Refund & Cancellation Policy",
        f"""
        <p>This policy explains cancellations and refunds for monthly subscriptions on <strong>{brand}</strong>.</p>
        <h3>1. Subscription Cancellation</h3>
        <p>You may cancel your subscription anytime from <strong>Account &amp; Billing → Cancel Auto-Renew</strong>. Your paid features remain active until the end of your current 30-day billing period.</p>
        <h3>2. Refund Eligibility</h3>
        <p>If you experience a duplicate charge, failed/stuck activation after payment, or a technical issue preventing use of paid features within <strong>7 days</strong> of purchase, please contact <a href="mailto:{support}">{support}</a> with your Receipt Code or Payment ID.</p>
        <h3>3. Refund Processing</h3>
        <p>Approved refunds are issued back to your original payment method through Razorpay within <strong>5–7 business days</strong>. Once refunded, the corresponding paid subscription reverts to the Free plan.</p>
        """,
    )


@app.get("/contact", response_class=HTMLResponse)
def contact_page():
    brand = html.escape(settings.business_brand_name)
    support = html.escape(_support_email())
    return _render_policy_page(
        "Contact Us",
        f"""
        <p>Need help with your <strong>{brand}</strong> account, video exports, or billing?</p>
        <div class="subcard stack-gap">
          <div class="row-between"><span>Business Name</span><strong>{brand}</strong></div>
          <div class="row-between"><span>Support Email</span><a href="mailto:{support}"><strong>{support}</strong></a></div>
          <div class="row-between"><span>Support Hours</span><span>Monday – Saturday, 10:00 AM – 7:00 PM IST</span></div>
          <div class="row-between"><span>Response Time</span><span>Within 24 hours</span></div>
        </div>
        <p>Please include your registered email address and Receipt Code / Payment ID for billing inquiries.</p>
        """,
    )


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=int(os.environ.get("PORT", settings.port)),
        reload=False,
    )
