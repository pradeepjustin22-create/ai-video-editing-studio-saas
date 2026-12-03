# -*- coding: utf-8 -*-
"""Account management routes: profile update, password change, usage summary."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from auth import get_current_user, hash_password, verify_password
from database import db
from feature_gate import get_effective_subscription

router = APIRouter(prefix="/api/account", tags=["account"])


class UpdateProfileRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=100)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=6, max_length=128)


@router.get("/summary")
def account_summary(user=Depends(get_current_user)):
    return {
        "user": user,
        "subscription": get_effective_subscription(user["id"]),
        "payments": db.list_payments_for_user(user["id"]),
        "videos": db.list_videos_for_user(user["id"]),
    }


@router.put("/profile")
def update_profile(body: UpdateProfileRequest, user=Depends(get_current_user)):
    updated = db.update_user_profile(user["id"], body.full_name)
    updated.pop("password_hash", None)
    return {"ok": True, "user": updated}


@router.post("/change-password")
def change_password(body: ChangePasswordRequest, user=Depends(get_current_user)):
    full_user = db.get_user_by_id(user["id"])
    if not full_user or not verify_password(body.current_password, full_user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
    new_hash = hash_password(body.new_password)
    db.update_user_password(user["id"], new_hash)
    return {"ok": True, "message": "Password updated successfully."}
