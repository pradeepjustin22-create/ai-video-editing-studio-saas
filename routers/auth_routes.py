# -*- coding: utf-8 -*-
"""Authentication routes: register, login, logout, current session."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from auth import (
    clear_auth_cookie,
    create_access_token,
    get_current_user,
    hash_password,
    set_auth_cookie,
    verify_password,
)
from database import db
from config import settings
from feature_gate import get_effective_subscription

router = APIRouter(prefix="/api/auth", tags=["auth"])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)
    full_name: str = Field(..., min_length=2, max_length=100)
    password: str = Field(..., min_length=6, max_length=128)


class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/register", status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, response: Response):
    email = body.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Please enter a valid email address.")
    if db.get_user_by_email(email):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists.")

    pw_hash = hash_password(body.password)
    user = db.create_user(email=email, full_name=body.full_name, password_hash=pw_hash)
    user.pop("password_hash", None)

    token = create_access_token(user["id"], user["email"])
    set_auth_cookie(response, token)
    sub_ctx = get_effective_subscription(user["id"])
    return {"user": user, "access_token": token, "subscription": sub_ctx}


@router.post("/login")
def login(body: LoginRequest, response: Response):
    user = db.get_user_by_email(body.email)
    if not user or not verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")
    if not user.get("is_active"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled.")

    if user["email"].lower() in settings.admin_emails and user.get("role") != "admin":
        user = db.set_user_role(user["id"], "admin")

    user.pop("password_hash", None)
    token = create_access_token(user["id"], user["email"])
    set_auth_cookie(response, token)
    sub_ctx = get_effective_subscription(user["id"])
    return {"user": user, "access_token": token, "subscription": sub_ctx}


@router.post("/logout")
def logout(response: Response):
    clear_auth_cookie(response)
    return {"ok": True}


@router.get("/me")
def me(user=Depends(get_current_user)):
    sub_ctx = get_effective_subscription(user["id"])
    return {"user": user, "subscription": sub_ctx}
