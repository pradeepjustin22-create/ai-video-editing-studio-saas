# -*- coding: utf-8 -*-
"""
Background Video Processing Queue with Progress Tracking.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict

from config import USERS_STORAGE_DIR
from database import db
from engine_bridge import extract_thumbnail, probe_video

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="studio-worker")


def user_storage_root(user_id: int) -> Path:
    root = USERS_STORAGE_DIR / str(user_id)
    for sub in ("originals", "previews", "exports", "thumbs"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def resolve_user_file(user_id: int, rel_path: str) -> Path:
    root = user_storage_root(user_id).resolve()
    target = (root / rel_path).resolve()
    if not str(target).startswith(str(root)):
        raise ValueError("Invalid storage path.")
    return target


def enqueue_video_job(
    user_id: int,
    source_video: Dict[str, Any],
    job_type: str,
    label: str,
    role: str,
    tool_name: str,
    worker_fn: Callable[[Path, Callable[[int, str], None]], Path],
) -> Dict[str, Any]:
    job_id = f"job_{uuid.uuid4().hex[:12]}"
    out_video_id = f"vid_{uuid.uuid4().hex[:12]}"
    root = user_storage_root(user_id)
    folder_map = {"preview": "previews", "export": "exports", "original": "originals"}
    subdir = folder_map.get(role, "previews")
    out_filename = f"{out_video_id}.mp4"
    out_rel_path = f"{subdir}/{out_filename}"
    out_abs_path = root / out_rel_path

    job = db.create_job(job_id=job_id, user_id=user_id, source_video_id=source_video["id"], job_type=job_type, label=label)

    def _run() -> None:
        try:
            db.update_job(job_id, status="running", progress=10, message=f"Starting {label}...")

            def _progress(pct: int, msg: str) -> None:
                db.update_job(job_id, status="running", progress=max(10, min(98, int(pct))), message=msg)

            produced_path = worker_fn(out_abs_path, _progress)
            meta = probe_video(produced_path)
            thumb_rel = f"thumbs/{out_video_id}.jpg"
            extract_thumbnail(produced_path, root / thumb_rel)

            db.add_video(
                {
                    "id": out_video_id,
                    "user_id": user_id,
                    "parent_video_id": source_video["id"],
                    "role": role,
                    "label": label,
                    "tool_name": tool_name,
                    "filename": out_filename,
                    "rel_path": out_rel_path,
                    "width": meta["width"],
                    "height": meta["height"],
                    "fps": meta["fps"],
                    "duration": meta["duration"],
                    "size_bytes": meta["size_bytes"],
                    "has_audio": meta["has_audio"],
                }
            )
            db.update_job(
                job_id,
                status="completed",
                progress=100,
                output_video_id=out_video_id,
                message=f"{label} completed.",
            )
        except Exception as exc:
            if out_abs_path.exists():
                out_abs_path.unlink(missing_ok=True)
            db.update_job(
                job_id,
                status="failed",
                progress=100,
                message="Processing failed.",
                error=str(exc),
            )

    _EXECUTOR.submit(_run)
    return job
