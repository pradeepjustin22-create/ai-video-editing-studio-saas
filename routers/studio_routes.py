# -*- coding: utf-8 -*-
"""
Studio Routes: Video Upload, Engine Processing, Progress Tracking, Streaming & Export.
Every route validates user authentication, file ownership, and subscription tier limits.
"""

from __future__ import annotations

import mimetypes
import re
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

from auth import get_current_user
from database import db
from engine_bridge import (
    apply_desktop_tool,
    export_video_quality,
    extract_thumbnail,
    generate_ai_captions_for_video,
    generate_demo_clip,
    get_auto_themes,
    get_engine_info,
    probe_video,
    run_pro_auto_edit,
)
from feature_gate import (
    WEB_TOOL_CATALOG,
    get_effective_subscription,
    require_export_quality,
    require_pro_feature,
    require_tool_access,
    require_upload_limit,
)
from jobs import enqueue_video_job, resolve_user_file, user_storage_root

router = APIRouter(prefix="/api/studio", tags=["studio"])

ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


class ApplyToolRequest(BaseModel):
    video_id: str
    tool_id: str
    option: str


class AutoEditRequest(BaseModel):
    video_id: str
    theme: str = "auto"
    look: str = "auto"
    shorts_mode: str = "none"
    gaming_fx: str = "auto"
    title: str = ""
    subtitle: str = ""
    subscribe_text: str = "SUBSCRIBE NOW"


class ExportRequest(BaseModel):
    video_id: str
    quality: str = "1080p"


class CaptionsRequest(BaseModel):
    video_id: str
    topic_hint: str = ""


def _safe_filename(name: str) -> str:
    base = Path(name or "video.mp4").name
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return cleaned or "video.mp4"


def _annotate_tools(sub_ctx: Dict[str, Any]) -> list:
    allowed = set(sub_ctx["plan"]["allowed_tiers"])
    out = []
    for t in WEB_TOOL_CATALOG:
        item = dict(t)
        item["locked"] = t["required_tier"] not in allowed
        out.append(item)
    return out


@router.get("/state")
def studio_state(user=Depends(get_current_user)):
    sub_ctx = get_effective_subscription(user["id"])
    return {
        "engine": get_engine_info(),
        "subscription": sub_ctx,
        "tools": _annotate_tools(sub_ctx),
        "auto_themes": get_auto_themes(),
        "videos": db.list_videos_for_user(user["id"]),
        "jobs": db.list_jobs_for_user(user["id"]),
    }


@router.post("/demo")
def create_demo_video(user=Depends(get_current_user)):
    vid_id = f"vid_{uuid.uuid4().hex[:12]}"
    root = user_storage_root(user["id"])
    filename = f"demo_{vid_id}.mp4"
    rel_path = f"originals/{filename}"
    abs_path = root / rel_path
    generate_demo_clip(abs_path, duration=6.0)
    meta = probe_video(abs_path)
    extract_thumbnail(abs_path, root / f"thumbs/{vid_id}.jpg")
    rec = db.add_video(
        {
            "id": vid_id,
            "user_id": user["id"],
            "role": "original",
            "label": "Studio Demo Clip (720p)",
            "tool_name": "demo",
            "filename": filename,
            "rel_path": rel_path,
            **meta,
        }
    )
    return {"ok": True, "video": rec}


@router.post("/upload")
async def upload_video(file: UploadFile = File(...), user=Depends(get_current_user)):
    orig_name = _safe_filename(file.filename or "upload.mp4")
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported video format '{ext}'. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXT))}",
        )

    sub_ctx = get_effective_subscription(user["id"])
    max_bytes = int(sub_ctx["plan"]["max_upload_mb"]) * 1024 * 1024

    vid_id = f"vid_{uuid.uuid4().hex[:12]}"
    root = user_storage_root(user["id"])
    stored_name = f"{vid_id}_{orig_name}"
    rel_path = f"originals/{stored_name}"
    abs_path = root / rel_path

    total_written = 0
    try:
        with abs_path.open("wb") as fh:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail=f"Upload exceeds {sub_ctx['plan']['max_upload_mb']} MB limit on {sub_ctx['plan']['name']} plan.",
                    )
                fh.write(chunk)
    except Exception:
        abs_path.unlink(missing_ok=True)
        raise

    if total_written == 0:
        abs_path.unlink(missing_ok=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

    require_upload_limit(user["id"], total_written)
    try:
        meta = probe_video(abs_path)
    except Exception as exc:
        abs_path.unlink(missing_ok=True)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid video file: {exc}")

    extract_thumbnail(abs_path, root / f"thumbs/{vid_id}.jpg")
    rec = db.add_video(
        {
            "id": vid_id,
            "user_id": user["id"],
            "role": "original",
            "label": f"Uploaded: {orig_name}",
            "tool_name": "upload",
            "filename": orig_name,
            "rel_path": rel_path,
            **meta,
        }
    )
    return {"ok": True, "video": rec}


@router.post("/apply-tool")
def apply_tool_endpoint(body: ApplyToolRequest, user=Depends(get_current_user)):
    require_tool_access(user["id"], body.tool_id)
    src = db.get_video_for_user(body.video_id, user["id"])
    if not src:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source video not found.")
    src_path = resolve_user_file(user["id"], src["rel_path"])
    label = f"{body.tool_id}: {body.option}"

    job = enqueue_video_job(
        user_id=user["id"],
        source_video=src,
        job_type="tool",
        label=label,
        role="preview",
        tool_name=body.tool_id,
        worker_fn=lambda out_path, cb: apply_desktop_tool(src_path, out_path, body.tool_id, body.option, cb),
    )
    return {"ok": True, "job": job}


@router.post("/auto-edit")
def auto_edit_endpoint(body: AutoEditRequest, user=Depends(get_current_user)):
    require_pro_feature(user["id"], "One-Click Auto Edit")
    src = db.get_video_for_user(body.video_id, user["id"])
    if not src:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source video not found.")
    themes_by_key = {t["key"]: t for t in get_auto_themes()}
    theme_key = (body.theme or "auto").strip().lower()
    if theme_key not in themes_by_key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown auto-edit theme: {body.theme}")
    theme_label = themes_by_key[theme_key]["label"]
    src_path = resolve_user_file(user["id"], src["rel_path"])
    opts = body.model_dump()
    opts["theme"] = theme_key

    job = enqueue_video_job(
        user_id=user["id"],
        source_video=src,
        job_type="auto_edit",
        label=f"Auto Edit ({theme_label})",
        role="preview",
        tool_name="Auto Edit",
        worker_fn=lambda out_path, cb: run_pro_auto_edit(src_path, out_path, opts, cb),
    )
    return {"ok": True, "job": job}


@router.post("/export")
def export_endpoint(body: ExportRequest, user=Depends(get_current_user)):
    quality = body.quality.strip().lower()
    require_export_quality(user["id"], quality)
    src = db.get_video_for_user(body.video_id, user["id"])
    if not src:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Source video not found.")
    src_path = resolve_user_file(user["id"], src["rel_path"])

    job = enqueue_video_job(
        user_id=user["id"],
        source_video=src,
        job_type="export",
        label=f"Export ({quality.upper()})",
        role="export",
        tool_name=f"export_{quality}",
        worker_fn=lambda out_path, cb: export_video_quality(src_path, out_path, quality, cb),
    )
    return {"ok": True, "job": job}


@router.post("/ai-captions")
def ai_captions_endpoint(body: CaptionsRequest, user=Depends(get_current_user)):
    sub_ctx = get_effective_subscription(user["id"])
    if "basic" not in sub_ctx["plan"]["allowed_tiers"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="AI Captions & Hashtag Generator requires the Basic or Pro plan.",
        )
    src = db.get_video_for_user(body.video_id, user["id"])
    if not src:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    src_path = resolve_user_file(user["id"], src["rel_path"])
    captions = generate_ai_captions_for_video(src_path, body.topic_hint)
    return {"ok": True, "captions": captions}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, user=Depends(get_current_user)):
    job = db.get_job_for_user(job_id, user["id"])
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found.")
    output_video = None
    if job.get("output_video_id"):
        output_video = db.get_video_for_user(job["output_video_id"], user["id"])
    return {"job": job, "output_video": output_video}


@router.get("/videos/{video_id}/stream")
def stream_video(
    video_id: str,
    download: int = Query(default=0),
    range_header: Optional[str] = Header(default=None, alias="Range"),
    user=Depends(get_current_user),
):
    video = db.get_video_for_user(video_id, user["id"])
    if not video:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    file_path = resolve_user_file(user["id"], video["rel_path"])
    if not file_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video file missing from storage.")

    if download == 1:
        dl_name = f"AI_Studio_{video['role']}_{video['filename']}"
        return FileResponse(path=file_path, media_type="video/mp4", filename=dl_name)

    file_size = file_path.stat().st_size
    ctype, _ = mimetypes.guess_type(str(file_path))
    media_type = ctype or "video/mp4"

    start = 0
    end = file_size - 1
    status_code = 200
    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if m:
            if m.group(1):
                start = int(m.group(1))
            if m.group(2):
                end = min(file_size - 1, int(m.group(2)))
            if start >= file_size or start > end:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
            status_code = 206

    chunk_len = end - start + 1

    def file_iter():
        with file_path.open("rb") as fh:
            fh.seek(start)
            rem = chunk_len
            while rem > 0:
                buf = fh.read(min(65536, rem))
                if not buf:
                    break
                rem -= len(buf)
                yield buf

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_len),
    }
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"

    return StreamingResponse(file_iter(), status_code=status_code, media_type=media_type, headers=headers)


@router.get("/videos/{video_id}/thumb")
def video_thumbnail(video_id: str, user=Depends(get_current_user)):
    video = db.get_video_for_user(video_id, user["id"])
    if not video:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    thumb_path = resolve_user_file(user["id"], f"thumbs/{video_id}.jpg")
    if not thumb_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thumbnail not found.")
    return FileResponse(path=thumb_path, media_type="image/jpeg")


@router.delete("/videos/{video_id}")
def delete_video(video_id: str, user=Depends(get_current_user)):
    deleted = db.delete_video_for_user(video_id, user["id"])
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video not found.")
    try:
        resolve_user_file(user["id"], deleted["rel_path"]).unlink(missing_ok=True)
        resolve_user_file(user["id"], f"thumbs/{video_id}.jpg").unlink(missing_ok=True)
    except Exception:
        pass
    return {"ok": True}
