---
title: AI Video Editing Studio SaaS
emoji: 🎬
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# AI Video Editing Studio — Subscription Web App (FastAPI)

A standalone dark-themed SaaS web application built with **HTML, CSS, JavaScript, and Python FastAPI** that connects to your existing `C:\Ai_Video_Tool` video engine (`ai_video_studio.py`, `studio_runtime.py`, `ai_caption_generator.py`) without modifying your desktop application.

## Features

- **User Accounts & Authentication**: Registration, login, salted `scrypt` password hashing, `HttpOnly` JWT sessions, profile updates, and password changes.
- **Configurable Monthly Plans**: `Free`, `Basic`, and `Pro` plans configured via `.env` (`CURRENCY`, `PLAN_BASIC_PRICE_SUBUNIT`, `PLAN_PRO_PRICE_SUBUNIT`).
- **Secure Razorpay Integration**:
  - Pre-payment summary modal displaying plan, billing period (`Monthly (30 days)`), and total amount before payment.
  - Official Razorpay Hosted Checkout (UPI, Cards, NetBanking, Wallets) — card numbers, CVV, UPI PIN, and receiving bank/IFSC details are never collected or exposed.
  - Backend HMAC-SHA256 signature verification, webhook verification (`payment.captured`, `payment.failed`, `refund.processed`), and database-enforced duplicate-payment prevention.
- **Admin-Only Payment Dashboard**:
  - Restricted strictly to authenticated admin emails listed in `ADMIN_EMAILS`.
  - Live KPI metrics (Total Revenue, Successful, Pending, Failed/Refunded), search & date/status filters, CSV report export, payment detail view, and full Razorpay refunds.
- **Subscription Feature Gating**: Enforces monthly render limits, max upload sizes (`100 MB` / `500 MB` / `2 GB`), max export resolutions (`720p` / `1080p` / `4K & 3D`), and Basic/Pro tool locks server-side (`HTTP 403`).

## Configuring Razorpay (Test Mode → Live Mode)

1. Copy `.env.example` to `.env` inside `C:\Ai_Video_Tool\web_app\`:
   ```powershell
   cd C:\Ai_Video_Tool\web_app
   copy .env.example .env
   ```
2. Edit `.env` and set:
   - `ADMIN_EMAILS=your-admin-email@example.com` (register/login with this email to unlock the **Admin Payments** tab)
   - `BUSINESS_BRAND_NAME=AI Video Editing Studio`
   - **Test Mode Credentials** (from Razorpay Dashboard → **Account & Settings → API Keys** in **Test Mode**):
     - `RAZORPAY_KEY_ID=rzp_test_...`
     - `RAZORPAY_KEY_SECRET=...`
     - `RAZORPAY_WEBHOOK_SECRET=...` (set webhook URL to `https://<your-domain>/api/billing/webhook` for `payment.captured`, `payment.failed`, `refund.processed`)
3. **Switching to Live Mode**:
   - In Razorpay Dashboard, switch from **Test Mode** to **Live Mode**, generate Live API keys (`rzp_live_...`), and update `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` in `.env`.
   - Set `APP_ENV=production`, `COOKIE_SECURE=true`, and `ALLOW_SANDBOX_BILLING=false` (with HTTPS enabled).

## Running Locally on Windows

Double-click `RUN_WEB_APP.bat`, or run:
```powershell
cd C:\Ai_Video_Tool\web_app
.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```
Open `http://127.0.0.1:8000` in Chrome.

## Running Automated Tests

```powershell
cd C:\Ai_Video_Tool\web_app
.venv\Scripts\pytest.exe -v
```
