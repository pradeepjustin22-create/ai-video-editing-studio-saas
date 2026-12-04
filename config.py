# -*- coding: utf-8 -*-
"""
Configuration & Plan Pricing Settings for AI Video Editing Studio SaaS.
Reads environment variables and optional .env file without exposing secrets to frontend code.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

WEB_APP_DIR = Path(__file__).resolve().parent
DESKTOP_ENGINE_DIR = WEB_APP_DIR.parent
STORAGE_DIR = WEB_APP_DIR / "storage"
USERS_STORAGE_DIR = STORAGE_DIR / "users"
STATIC_DIR = WEB_APP_DIR / "static"


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv(WEB_APP_DIR / ".env")


def _resolve_jwt_secret() -> str:
    env_val = os.environ.get("JWT_SECRET_KEY", "").strip()
    if env_val and not env_val.startswith("change-this"):
        return env_val
    secret_file = STORAGE_DIR / ".jwt_secret"
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    if secret_file.is_file():
        saved = secret_file.read_text(encoding="utf-8").strip()
        if len(saved) >= 32:
            return saved
    generated = secrets.token_urlsafe(48)
    secret_file.write_text(generated, encoding="utf-8")
    return generated


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    app_name: str = os.environ.get("APP_NAME", "AI Video Editing Studio SaaS")
    business_brand_name: str = os.environ.get("BUSINESS_BRAND_NAME", "AI Video Editing Studio")
    app_env: str = os.environ.get("APP_ENV", "development")
    host: str = os.environ.get("HOST", "127.0.0.1")
    port: int = int(os.environ.get("PORT", "8000"))

    jwt_secret_key: str = _resolve_jwt_secret()
    jwt_algorithm: str = "HS256"
    jwt_expire_hours: int = int(os.environ.get("JWT_EXPIRE_HOURS", "72"))
    cookie_name: str = "studio_session"
    cookie_secure: bool = _env_bool("COOKIE_SECURE", False)
    admin_emails_raw: str = os.environ.get("ADMIN_EMAILS", "admin@studio.local")
    demo_reviewer_email: str = os.environ.get("DEMO_REVIEWER_EMAIL", "").strip().lower()
    demo_reviewer_password: str = os.environ.get("DEMO_REVIEWER_PASSWORD", "")
    demo_reviewer_name: str = os.environ.get("DEMO_REVIEWER_NAME", "Razorpay Reviewer").strip() or "Razorpay Reviewer"

    currency: str = os.environ.get("CURRENCY", "INR").upper()
    basic_name: str = os.environ.get("PLAN_BASIC_NAME", "Basic")
    basic_price_subunit: int = int(os.environ.get("PLAN_BASIC_PRICE_SUBUNIT", "49900"))
    pro_name: str = os.environ.get("PLAN_PRO_NAME", "Pro")
    pro_price_subunit: int = int(os.environ.get("PLAN_PRO_PRICE_SUBUNIT", "149900"))

    razorpay_key_id: str = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    razorpay_key_secret: str = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    razorpay_webhook_secret: str = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "").strip()
    allow_sandbox_billing: bool = _env_bool("ALLOW_SANDBOX_BILLING", True)

    gemini_api_key: str = os.environ.get("GEMINI_API_KEY", "").strip()
    db_path: Path = STORAGE_DIR / "web_studio.db"

    @property
    def razorpay_configured(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret)

    @property
    def admin_emails(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails_raw.split(",") if e.strip()}

    def get_plan_catalog(self) -> Dict[str, Dict[str, Any]]:
        return {
            "free": {
                "code": "free",
                "name": "Free",
                "price_subunit": 0,
                "currency": self.currency,
                "monthly_render_limit": 3,
                "max_upload_mb": 100,
                "max_export_quality": "720p",
                "allowed_tiers": ["free"],
                "features": [
                    "Up to 3 video renders / month",
                    "720p HD export quality",
                    "Max 100 MB video upload",
                    "Core tools (Slow-Mo, Speed, Color Looks, Transitions, Audio Fix)",
                ],
            },
            "basic": {
                "code": "basic",
                "name": self.basic_name,
                "price_subunit": self.basic_price_subunit,
                "currency": self.currency,
                "monthly_render_limit": 30,
                "max_upload_mb": 500,
                "max_export_quality": "1080p",
                "allowed_tiers": ["free", "basic"],
                "features": [
                    "30 video renders / month",
                    "1080p Full HD YouTube export",
                    "Max 500 MB video upload",
                    "All Free tools + Voice Enhancement, BG Music Mixer & 9:16 Shorts",
                    "AI Titles, Descriptions & Hashtags Generator",
                ],
            },
            "pro": {
                "code": "pro",
                "name": self.pro_name,
                "price_subunit": self.pro_price_subunit,
                "currency": self.currency,
                "monthly_render_limit": -1,  # Unlimited
                "max_upload_mb": 2048,
                "max_export_quality": "4k",
                "allowed_tiers": ["free", "basic", "pro"],
                "features": [
                    "Unlimited monthly renders & priority processing",
                    "Up to 4K Ultra HD & 3D Stereo export",
                    "Max 2 GB video upload",
                    "One-Click Auto Edit & 8 Style Themes (Gaming, Cinema, Vlog, Anime & more)",
                    "AI Background Removal (MediaPipe), Gaming FX & Animation Effects",
                ],
            },
        }


settings = Settings()
for _d in (STORAGE_DIR, USERS_STORAGE_DIR):
    _d.mkdir(parents=True, exist_ok=True)
