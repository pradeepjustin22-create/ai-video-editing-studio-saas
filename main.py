# -*- coding: utf-8 -*-
"""
AI Video Editing Studio SaaS — FastAPI Application Entrypoint.
Serves the dark-themed web dashboard and mounts auth, billing, account, and studio APIs.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure web_app directory is on sys.path even when launched from another directory
WEB_APP_DIR = Path(__file__).resolve().parent
if str(WEB_APP_DIR) not in sys.path:
    sys.path.insert(0, str(WEB_APP_DIR))

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from config import STATIC_DIR, settings
from database import db
from routers.account_routes import router as account_router
from routers.admin_routes import router as admin_router
from routers.auth_routes import router as auth_router
from routers.billing_routes import router as billing_router
from routers.studio_routes import router as studio_router

app = FastAPI(title=settings.app_name, version="1.0.0")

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


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=int(os.environ.get("PORT", settings.port)),
        reload=False,
    )
