# -*- coding: utf-8 -*-
"""
Automated API, Security, Feature-Gating, Billing, and FFmpeg Integration Tests.
"""

from __future__ import annotations

import hashlib
import hmac
import sys
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

WEB_APP_DIR = Path(__file__).resolve().parent.parent
if str(WEB_APP_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_APP_DIR))

from billing import verify_razorpay_signature, verify_webhook_signature  # noqa: E402
from main import app  # noqa: E402


def _unique_email(prefix: str = "user") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}@example.com"


def test_health_and_public_plans_do_not_expose_secrets():
    with TestClient(app) as client:
        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["ok"] is True

        r_plans = client.get("/api/billing/plans")
        assert r_plans.status_code == 200
        body = r_plans.json()
        codes = [p["code"] for p in body["plans"]]
        assert set(codes) == {"free", "basic", "pro"}
        raw_text = r_plans.text.lower()
        assert "key_secret" not in raw_text
        assert "jwt_secret" not in raw_text

        for route in ("/terms", "/privacy", "/refund-policy", "/contact"):
            resp = client.get(route)
            assert resp.status_code == 200
            assert "AI Video Editing Studio" in resp.text


def test_razorpay_hmac_signature_verification():
    secret = "test_secret_123"
    order_id = "order_ABC123"
    payment_id = "pay_XYZ789"
    valid_sig = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()

    assert verify_razorpay_signature(order_id, payment_id, valid_sig, secret) is True
    assert verify_razorpay_signature(order_id, payment_id, "tampered_sig", secret) is False

    payload = b'{"event":"payment.captured"}'
    wh_sig = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    assert verify_webhook_signature(payload, wh_sig, secret) is True
    assert verify_webhook_signature(payload, "wrong", secret) is False


def test_auth_gating_billing_and_video_pipeline():
    email_a = _unique_email("creator_a")
    email_b = _unique_email("creator_b")

    with TestClient(app) as client_a, TestClient(app) as client_b:
        # 1. Register User A (starts on Free plan)
        reg_a = client_a.post(
            "/api/auth/register",
            json={"email": email_a, "full_name": "Creator A", "password": "password123"},
        )
        assert reg_a.status_code == 201
        assert reg_a.json()["subscription"]["effective_plan_code"] == "free"

        # Duplicate email rejected
        dup = client_a.post(
            "/api/auth/register",
            json={"email": email_a, "full_name": "Dup", "password": "password123"},
        )
        assert dup.status_code == 409

        # Wrong password rejected
        bad_login = client_a.post("/api/auth/login", json={"email": email_a, "password": "wrong"})
        assert bad_login.status_code == 401

        # 2. Generate Demo Clip for User A
        demo = client_a.post("/api/studio/demo")
        assert demo.status_code == 200
        vid_id = demo.json()["video"]["id"]

        # 3. Free plan restricts Basic/Pro features (403)
        shorts_try = client_a.post(
            "/api/studio/apply-tool",
            json={"video_id": vid_id, "tool_id": "YouTube Shorts (9:16)", "option": "Blurred background (1080x1920)"},
        )
        assert shorts_try.status_code == 403

        auto_try = client_a.post("/api/studio/auto-edit", json={"video_id": vid_id, "theme": "gaming_action", "look": "auto"})
        assert auto_try.status_code == 403

        state_res = client_a.get("/api/studio/state")
        assert state_res.status_code == 200
        theme_keys = {t["key"] for t in state_res.json()["auto_themes"]}
        assert {"auto", "gaming_action", "cinematic_doc", "youtube_vlog", "clean_tutorial", "anime_cartoon"}.issubset(theme_keys)

        exp_1080_try = client_a.post("/api/studio/export", json={"video_id": vid_id, "quality": "1080p"})
        assert exp_1080_try.status_code == 403

        # 4. User isolation: User B cannot stream or delete User A's video
        reg_b = client_b.post(
            "/api/auth/register",
            json={"email": email_b, "full_name": "Creator B", "password": "password123"},
        )
        assert reg_b.status_code == 201
        assert client_b.get(f"/api/studio/videos/{vid_id}/stream").status_code == 404
        assert client_b.delete(f"/api/studio/videos/{vid_id}").status_code == 404

        # 5. HTTP Range streaming works for User A
        stream_res = client_a.get(
            f"/api/studio/videos/{vid_id}/stream",
            headers={"Range": "bytes=0-1023"},
        )
        assert stream_res.status_code == 206
        assert len(stream_res.content) == 1024

        # 6. Free tool ("Video Effects") + 720p export succeed and track progress
        fx_res = client_a.post(
            "/api/studio/apply-tool",
            json={"video_id": vid_id, "tool_id": "Video Effects", "option": "Cinematic Teal & Orange"},
        )
        assert fx_res.status_code == 200
        job_id = fx_res.json()["job"]["id"]

        for _ in range(90):
            j = client_a.get(f"/api/studio/jobs/{job_id}").json()
            if j["job"]["status"] in ("completed", "failed"):
                break
            time.sleep(0.5)
        assert j["job"]["status"] == "completed", j["job"].get("error")
        assert j["output_video"]["id"]

        # 7. Upgrade User A to Basic plan via sandbox checkout + verify
        ck = client_a.post("/api/billing/checkout", json={"plan_code": "basic"})
        assert ck.status_code == 200
        order_id = ck.json()["checkout"]["order_id"]

        ver = client_a.post(
            "/api/billing/verify",
            json={"order_id": order_id, "payment_id": f"pay_test_{uuid.uuid4().hex[:8]}", "signature": ""},
        )
        assert ver.status_code == 200
        assert ver.json()["subscription"]["effective_plan_code"] == "basic"

        # Basic plan now unlocks 1080p export & AI Captions
        cap = client_a.post("/api/studio/ai-captions", json={"video_id": vid_id, "topic_hint": "Demo"})
        assert cap.status_code == 200
        assert "youtube" in cap.json()["captions"]

        exp_1080 = client_a.post("/api/studio/export", json={"video_id": vid_id, "quality": "1080p"})
        assert exp_1080.status_code == 200
        exp_job_id = exp_1080.json()["job"]["id"]
        for _ in range(90):
            ej = client_a.get(f"/api/studio/jobs/{exp_job_id}").json()
            if ej["job"]["status"] in ("completed", "failed"):
                break
            time.sleep(0.5)
        assert ej["job"]["status"] == "completed", ej["job"].get("error")
        assert ej["output_video"]["role"] == "export"

        # Profile update & password change
        prof = client_a.put("/api/account/profile", json={"full_name": "Creator A Updated"})
        assert prof.status_code == 200
        assert prof.json()["user"]["full_name"] == "Creator A Updated"

        pw = client_a.post(
            "/api/account/change-password",
            json={"current_password": "password123", "new_password": "newpass456"},
        )
        assert pw.status_code == 200


def test_razorpay_checkout_idempotency_failures_and_admin_dashboard(monkeypatch):
    import billing
    from config import settings
    from database import db

    # Configure mock Razorpay test credentials (never exposed to frontend)
    monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_mock_key123")
    monkeypatch.setattr(settings, "razorpay_key_secret", "rzp_secret_must_never_leak_999")
    monkeypatch.setattr(settings, "razorpay_webhook_secret", "whsec_test_999")

    class _FakeOrders:
        def create(self, data):
            return {"id": f"order_rzp_{uuid.uuid4().hex[:10]}", "amount": data["amount"], "currency": data["currency"]}

    class _FakePayments:
        def fetch(self, pid):
            return {"id": pid, "method": "upi"}

        def refund(self, pid, data):
            return {"id": f"rfnd_rzp_{uuid.uuid4().hex[:8]}", "payment_id": pid, "amount": data["amount"]}

    class _FakeClient:
        orders = _FakeOrders()
        order = orders
        payment = _FakePayments()

    monkeypatch.setattr(billing, "_get_razorpay_client", lambda: _FakeClient())

    customer_email = _unique_email("cust_rzp")
    admin_email = _unique_email("admin_boss")
    monkeypatch.setattr(settings, "admin_emails_raw", admin_email)

    with TestClient(app) as cust, TestClient(app) as admin_client, TestClient(app) as anon:
        # Unauthenticated admin request -> 401
        assert anon.get("/api/admin/payments").status_code == 401

        # Register regular customer & admin
        r_cust = cust.post(
            "/api/auth/register",
            json={"email": customer_email, "full_name": "RZP Customer", "password": "password123"},
        )
        assert r_cust.status_code == 201
        assert r_cust.json()["user"]["role"] == "user"

        r_adm = admin_client.post(
            "/api/auth/register",
            json={"email": admin_email, "full_name": "Studio Admin", "password": "password123"},
        )
        assert r_adm.status_code == 201
        assert r_adm.json()["user"]["role"] == "admin"
        assert r_adm.json()["subscription"]["effective_plan_code"] == "pro"

        # Regular customer is blocked from admin endpoints (403)
        assert cust.get("/api/admin/payments").status_code == 403
        assert cust.get("/api/admin/payments/export.csv").status_code == 403

        # 1. Cancelled checkout flow
        ck_cancel = cust.post("/api/billing/checkout", json={"plan_code": "basic"})
        assert ck_cancel.status_code == 200
        ck_data = ck_cancel.json()["checkout"]
        assert ck_data["key_id"] == "rzp_test_mock_key123"
        assert "rzp_secret_must_never_leak_999" not in ck_cancel.text
        cancel_res = cust.post(
            "/api/billing/fail",
            json={"order_id": ck_data["order_id"], "reason": "Closed modal", "cancelled": True},
        )
        assert cancel_res.status_code == 200
        assert cancel_res.json()["payment"]["status"] == "cancelled"
        assert cust.get("/api/auth/me").json()["subscription"]["effective_plan_code"] == "free"

        # 2. Failed checkout flow
        ck_fail = cust.post("/api/billing/checkout", json={"plan_code": "basic"})
        fail_order_id = ck_fail.json()["checkout"]["order_id"]
        fail_res = cust.post(
            "/api/billing/fail",
            json={"order_id": fail_order_id, "payment_id": f"pay_failed_{uuid.uuid4().hex[:8]}", "reason": "Insufficient funds", "cancelled": False},
        )
        assert fail_res.status_code == 200
        assert fail_res.json()["payment"]["status"] == "failed"
        assert cust.get("/api/auth/me").json()["subscription"]["effective_plan_code"] == "free"

        # 3. Successful Razorpay Pro payment + HMAC verification + duplicate prevention
        ck_pro = cust.post("/api/billing/checkout", json={"plan_code": "pro"})
        assert ck_pro.status_code == 200
        pro_order_id = ck_pro.json()["checkout"]["order_id"]
        pay_id = f"pay_rzp_{uuid.uuid4().hex[:8]}"

        # Tampered signature rejected
        bad_sig = cust.post(
            "/api/billing/verify",
            json={"order_id": pro_order_id, "payment_id": pay_id, "signature": "bad_sig"},
        )
        assert bad_sig.status_code == 400

        valid_sig = hmac.new(
            settings.razorpay_key_secret.encode(),
            f"{pro_order_id}|{pay_id}".encode(),
            hashlib.sha256,
        ).hexdigest()

        ok_ver = cust.post(
            "/api/billing/verify",
            json={"order_id": pro_order_id, "payment_id": pay_id, "signature": valid_sig},
        )
        assert ok_ver.status_code == 200
        assert ok_ver.json()["subscription"]["effective_plan_code"] == "pro"
        assert ok_ver.json()["already_processed"] is False

        # Re-submitting verification or webhook does NOT duplicate activation
        dup_ver = cust.post(
            "/api/billing/verify",
            json={"order_id": pro_order_id, "payment_id": pay_id, "signature": valid_sig},
        )
        assert dup_ver.status_code == 200
        assert dup_ver.json()["already_processed"] is True

        wh_payload = (
            f'{{"event":"payment.captured","payload":{{"payment":{{"entity":{{"id":"{pay_id}","order_id":"{pro_order_id}","method":"upi"}}}}}}}}'
        ).encode("utf-8")
        wh_sig = hmac.new(settings.razorpay_webhook_secret.encode(), wh_payload, hashlib.sha256).hexdigest()
        wh_res = anon.post("/api/billing/webhook", content=wh_payload, headers={"X-Razorpay-Signature": wh_sig})
        assert wh_res.status_code == 200

        # 4. Admin Dashboard: list, filter, CSV export, details, and refund
        adm_list = admin_client.get("/api/admin/payments", params={"search": customer_email, "status": "paid"})
        assert adm_list.status_code == 200
        adm_body = adm_list.json()
        assert len(adm_body["payments"]) == 1
        rec = adm_body["payments"][0]
        assert rec["customer_email"] == customer_email
        assert rec["payment_id"] == pay_id
        assert rec["payment_method"] == "upi"
        assert "rzp_secret" not in adm_list.text

        csv_res = admin_client.get("/api/admin/payments/export.csv", params={"search": customer_email})
        assert csv_res.status_code == 200
        assert "text/csv" in csv_res.headers["content-type"]
        assert pay_id in csv_res.text

        ref_res = admin_client.post(f"/api/admin/payments/{rec['id']}/refund", json={"reason": "Test refund"})
        assert ref_res.status_code == 200
        assert ref_res.json()["payment"]["status"] == "refunded"
        assert ref_res.json()["payment"]["refund_id"].startswith("rfnd_rzp_")

        # Refunded customer loses Pro access (back to free)
        assert cust.get("/api/auth/me").json()["subscription"]["effective_plan_code"] == "free"

        # Second refund attempt blocked
        dup_ref = admin_client.post(f"/api/admin/payments/{rec['id']}/refund", json={"reason": "Again"})
        assert dup_ref.status_code == 400

        # Verify static frontend files do not contain any private keys or bank details
        for fname in ("index.html", "app.js"):
            txt = (WEB_APP_DIR / "static" / fname).read_text(encoding="utf-8")
            assert "rzp_secret" not in txt
            assert "RAZORPAY_KEY_SECRET" not in txt
            assert "IFSC" not in txt or "never" in txt.lower()

        # 5. Admin-only Plan Editing & User Access Control
        assert cust.get("/api/admin/plans").status_code == 403
        assert cust.get("/api/admin/users").status_code == 403

        # Admin edits Basic plan price temporarily, verifies public /plans reflects it, then restores
        up_plan = admin_client.put(
            "/api/admin/plans/basic",
            json={
                "name": "Basic Plus",
                "price_subunit": 59900,
                "monthly_render_limit": 35,
                "max_upload_mb": 600,
                "max_export_quality": "1080p",
            },
        )
        assert up_plan.status_code == 200
        assert up_plan.json()["plan"]["price_subunit"] == 59900
        restore_plan = admin_client.put(
            "/api/admin/plans/basic",
            json={
                "name": "Basic",
                "price_subunit": 49900,
                "monthly_render_limit": 30,
                "max_upload_mb": 500,
                "max_export_quality": "1080p",
            },
        )
        assert restore_plan.status_code == 200
        with db.connect() as conn:
            conn.execute("UPDATE plans SET is_customized = 0 WHERE code = 'basic'")

        # Admin lists users, grants Pro plan, disables & re-enables customer, cannot self-disable
        u_list = admin_client.get("/api/admin/users", params={"search": customer_email})
        assert u_list.status_code == 200
        cust_row = u_list.json()["users"][0]
        adm_id = r_adm.json()["user"]["id"]
        assert admin_client.patch(f"/api/admin/users/{adm_id}", json={"is_active": False}).status_code == 400

        grant = admin_client.patch(
            f"/api/admin/users/{cust_row['id']}",
            json={"plan_code": "pro", "is_active": False},
        )
        assert grant.status_code == 200
        assert grant.json()["user"]["active_plan"] == "pro"
        assert grant.json()["user"]["is_active"] == 0
        # Disabled customer is blocked from accessing /api/auth/me
        assert cust.get("/api/auth/me").status_code == 401
        assert admin_client.patch(f"/api/admin/users/{cust_row['id']}", json={"is_active": True}).status_code == 200

        # 6. Pro/Admin Auto-Edit Theme Selection (invalid rejected, valid passes theme to engine)
        import shutil
        captured_auto_opts = []
        import routers.studio_routes as studio_routes

        def _fake_auto_edit(src_path, out_path, opts, cb=None):
            captured_auto_opts.append(opts)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_path, out_path)
            return out_path

        monkeypatch.setattr(studio_routes, "run_pro_auto_edit", _fake_auto_edit)

        adm_demo = admin_client.post("/api/studio/demo")
        assert adm_demo.status_code == 200
        adm_vid_id = adm_demo.json()["video"]["id"]

        bad_theme = admin_client.post("/api/studio/auto-edit", json={"video_id": adm_vid_id, "theme": "unknown_theme"})
        assert bad_theme.status_code == 400

        ok_theme = admin_client.post("/api/studio/auto-edit", json={"video_id": adm_vid_id, "theme": "gaming_action", "look": "auto"})
        assert ok_theme.status_code == 200
        assert "Gaming Action Montage" in ok_theme.json()["job"]["label"]
        ae_job_id = ok_theme.json()["job"]["id"]
        for _ in range(60):
            aj = admin_client.get(f"/api/studio/jobs/{ae_job_id}").json()
            if aj["job"]["status"] in ("completed", "failed"):
                break
            time.sleep(0.25)
        assert aj["job"]["status"] == "completed", aj["job"].get("error")
        assert captured_auto_opts and captured_auto_opts[0]["theme"] == "gaming_action"
        assert captured_auto_opts[0]["look"] == "auto"


def test_demo_reviewer_env_account_seeds_non_admin_user(monkeypatch):
    import main as web_main
    from config import settings

    rev_email = _unique_email("rzp_reviewer")
    rev_pw = "ReviewerPass!2026"
    monkeypatch.setattr(settings, "demo_reviewer_email", rev_email)
    monkeypatch.setattr(settings, "demo_reviewer_password", rev_pw)
    monkeypatch.setattr(settings, "demo_reviewer_name", "Razorpay Compliance")

    seeded = web_main.ensure_demo_reviewer_account()
    assert seeded is not None
    assert seeded["email"] == rev_email
    assert seeded["role"] == "user"

    with TestClient(app) as rev_client:
        res = rev_client.post("/api/auth/login", json={"email": rev_email, "password": rev_pw})
        assert res.status_code == 200
        assert res.json()["user"]["role"] == "user"
        assert res.json()["subscription"]["effective_plan_code"] == "free"
        # Non-admin reviewer cannot access Admin Dashboard endpoints
        assert rev_client.get("/api/admin/payments").status_code == 403


