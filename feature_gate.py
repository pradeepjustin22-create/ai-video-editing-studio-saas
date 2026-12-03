# -*- coding: utf-8 -*-
"""
Subscription Status Verification & Premium Feature Gating.
Restricts tools, export resolutions, upload sizes, and monthly render quotas by active plan.
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import HTTPException, status

from database import db

QUALITY_RANK = {
    "720p": 1,
    "1080p": 2,
    "2k": 3,
    "4k": 4,
    "3d_anaglyph": 4,
    "3d_sbs": 4,
}

# Maps tool IDs (compatible with C:\Ai_Video_Tool\ai_video_editing_studio_app.py) to required subscription tier
WEB_TOOL_CATALOG: List[Dict[str, Any]] = [
    {
        "id": "Slow Motion",
        "name": "Slow Motion",
        "required_tier": "free",
        "description": "Smooth slow-motion playback with pitch-preserved audio.",
        "options": ["0.5x  (2 times slower)", "0.25x  (4 times slower)"],
    },
    {
        "id": "Speed Control",
        "name": "Speed Control",
        "required_tier": "free",
        "description": "Speed up or fine-tune pacing.",
        "options": ["1.25x", "1.5x", "2x", "3x", "4x", "0.75x"],
    },
    {
        "id": "Video Effects",
        "name": "Video Effects",
        "required_tier": "free",
        "description": "Color grading presets from the studio engine.",
        "options": [
            "Cinematic Teal & Orange",
            "YouTube Vibrant Pop",
            "Golden Hour Warm",
            "Cyberpunk Neon",
            "Soft Matte Film",
            "Moody Dark Contrast",
            "Cool Crisp Blue",
            "HDR Clarity + Sharpen",
            "Bright and vivid",
            "Vignette",
            "Black and white (Dramatic)",
            "Vintage Sepia",
        ],
    },
    {
        "id": "Transitions",
        "name": "Transitions",
        "required_tier": "free",
        "description": "Clean fade-in / fade-out video and audio transitions.",
        "options": [
            "Fade in + fade out (0.5 s)",
            "Fade in + fade out (1 s)",
            "Fade in only (1 s)",
            "Fade out only (1 s)",
        ],
    },
    {
        "id": "Audio Correction",
        "name": "Audio Correction",
        "required_tier": "free",
        "description": "YouTube loudness normalization, noise & rumble reduction.",
        "options": [
            "Even out volume (YouTube level)",
            "Reduce background noise",
            "Remove low rumble",
        ],
    },
    {
        "id": "Voice Enhancement",
        "name": "Voice Enhancement",
        "required_tier": "basic",
        "description": "Broadcast speech clarity & dynamic vocal leveling.",
        "options": ["Clearer, evener voice (Recommended)"],
    },
    {
        "id": "Background Music",
        "name": "Background Music",
        "required_tier": "basic",
        "description": "Mix ambient music bed with auto-ducking & beat pulse.",
        "options": [
            "Balanced Music Bed (15%)",
            "Subtle Underscore (10%)",
            "Beat-Sync Energy (22%)",
        ],
    },
    {
        "id": "YouTube Shorts (9:16)",
        "name": "YouTube Shorts (9:16)",
        "required_tier": "basic",
        "description": "Convert video to 1080x1920 vertical Shorts format.",
        "options": [
            "Blurred background (1080x1920)",
            "Center crop (1080x1920)",
            "Smart face crop (1080x1920)",
            "Fit with black bars (1080x1920)",
        ],
    },
    {
        "id": "Animation Effects",
        "name": "Animation Effects",
        "required_tier": "pro",
        "description": "Ken Burns zoom, camera pan, bounce, letterbox & anime cel look.",
        "options": [
            "Ken Burns (Smooth Zoom & Pan)",
            "Cinematic Camera Pan",
            "Bounce / Pop Motion",
            "Cinema Letterbox Reveal",
            "Cartoon / Anime Cel Look",
            "Slide-In Intro Reveal",
        ],
    },
    {
        "id": "Gaming Effects",
        "name": "Gaming Effects",
        "required_tier": "pro",
        "description": "Action punch zoom, neon look, cam shake, RGB glitch & montage.",
        "options": [
            "Action punch (zoom + flash + RGB)",
            "Neon cyber look",
            "Cam shake",
            "RGB glitch",
            "Full gaming montage",
        ],
    },
    {
        "id": "Green Screen / BG",
        "name": "Green Screen / BG",
        "required_tier": "pro",
        "description": "Chroma key OR AI person cutout (MediaPipe) with studio backgrounds.",
        "options": [
            "Green screen -> Blur background",
            "Green screen -> Studio dark",
            "Green screen -> White background",
            "Blue screen -> Studio dark",
            "AI Cutout (No green screen) -> Blur background",
            "AI Cutout (No green screen) -> Studio dark",
        ],
    },
]


def get_effective_subscription(user_id: int) -> Dict[str, Any]:
    """Returns active subscription + plan details; falls back to Free if expired (Admins always get Pro)."""
    user = db.get_user_by_id(user_id)
    sub = db.get_active_subscription(user_id)
    effective_code = sub["plan_code"] if sub["status"] == "active" else "free"
    if user and str(user.get("role", "")).lower() == "admin":
        effective_code = "pro"
    plan = db.get_plan(effective_code) or db.get_plan("free")
    renders_used = db.count_monthly_renders(user_id)
    limit = int(plan["monthly_render_limit"])
    return {
        "subscription": sub,
        "plan": plan,
        "effective_plan_code": plan["code"],
        "renders_used_this_month": renders_used,
        "renders_remaining": None if limit < 0 else max(0, limit - renders_used),
    }


def require_render_quota(user_id: int) -> Dict[str, Any]:
    ctx = get_effective_subscription(user_id)
    limit = int(ctx["plan"]["monthly_render_limit"])
    used = int(ctx["renders_used_this_month"])
    if limit >= 0 and used >= limit:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Monthly render limit reached ({used}/{limit} on {ctx['plan']['name']} plan). "
                "Upgrade your subscription to continue rendering."
            ),
        )
    return ctx


def require_upload_limit(user_id: int, size_bytes: int) -> Dict[str, Any]:
    ctx = get_effective_subscription(user_id)
    max_mb = int(ctx["plan"]["max_upload_mb"])
    if size_bytes > max_mb * 1024 * 1024:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"File exceeds the {max_mb} MB upload limit for your {ctx['plan']['name']} plan. "
                "Upgrade to Basic (500 MB) or Pro (2 GB)."
            ),
        )
    return ctx


def require_tool_access(user_id: int, tool_id: str) -> Dict[str, Any]:
    ctx = require_render_quota(user_id)
    tool = next((t for t in WEB_TOOL_CATALOG if t["id"] == tool_id), None)
    if not tool:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown editing tool: {tool_id}")
    allowed = ctx["plan"]["allowed_tiers"]
    if tool["required_tier"] not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"'{tool['name']}' requires the {tool['required_tier'].title()} plan or higher.",
        )
    return ctx


def require_pro_feature(user_id: int, feature_name: str) -> Dict[str, Any]:
    ctx = require_render_quota(user_id)
    if "pro" not in ctx["plan"]["allowed_tiers"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{feature_name} is a Pro feature. Upgrade to the Pro plan to unlock it.",
        )
    return ctx


def require_export_quality(user_id: int, quality_key: str) -> Dict[str, Any]:
    ctx = require_render_quota(user_id)
    req_rank = QUALITY_RANK.get(quality_key.lower(), 2)
    max_rank = QUALITY_RANK.get(ctx["plan"]["max_export_quality"].lower(), 1)
    if req_rank > max_rank:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"{quality_key.upper()} export is locked on the {ctx['plan']['name']} plan "
                f"(max {ctx['plan']['max_export_quality'].upper()}). Please upgrade your plan."
            ),
        )
    return ctx
