# -*- coding: utf-8 -*-
"""
STUDIO RUNTIME: HARDWARE PROFILING, LOGGING & TEMP CLEANUP
===========================================================
Ultra-lightweight stdlib-only helper loaded at startup (<1 ms) to:
  - Detect actual CPU cores and RAM so FFmpeg presets/threads fit this PC
  - Provide rotating application & crash logs
  - Clean leftover temporary preview/animation files safely
  - Translate raw technical exceptions into clear user messages
"""
import ctypes
import logging
import os
import sys
import tempfile
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

_HW_CACHE = None
_LOGGER = None


def _total_ram_gb():
    if os.name != "nt":
        return 8.0
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        ms = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        return round(ms.ullTotalPhys / (1024.0 ** 3), 2)
    except Exception:
        return 8.0


def get_hardware_profile():
    """Returns cached hardware capabilities and safe FFmpeg encoding defaults."""
    global _HW_CACHE
    if _HW_CACHE is not None:
        return _HW_CACHE
    cpus = os.cpu_count() or 2
    ram_gb = _total_ram_gb()
    low_ram = ram_gb < 6.0
    # Keep 1 CPU core free on <=4-core laptops so GUI & Windows remain smooth
    safe_threads = max(1, cpus - 1) if cpus <= 6 else min(6, cpus - 2)
    preset = "veryfast" if (low_ram or cpus <= 4) else "fast"
    _HW_CACHE = {
        "cpu_count": cpus,
        "ram_gb": ram_gb,
        "low_ram": low_ram,
        "safe_threads": safe_threads,
        "default_x264_preset": preset,
        "supports_4k_comfortable": (not low_ram and cpus >= 6),
    }
    return _HW_CACHE


def setup_app_logging(studio_dir=None):
    """Configures rotating app & unhandled crash logging cleanly."""
    global _LOGGER
    if _LOGGER is not None:
        return _LOGGER
    if studio_dir:
        log_dir = Path(studio_dir) / "04_PROJECT_FILES" / "logs"
    else:
        log_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AIVideoEditingStudio" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "studio_app.log"

    logger = logging.getLogger("AIVideoStudio")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        try:
            fh = RotatingFileHandler(str(log_file), maxBytes=1_500_000, backupCount=3, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
            logger.addHandler(fh)
        except Exception:
            pass

    def _sys_hook(exc_type, exc_val, exc_tb):
        logger.exception("Unhandled exception", exc_info=(exc_type, exc_val, exc_tb))
        sys.__excepthook__(exc_type, exc_val, exc_tb)

    def _thread_hook(args):
        logger.error("Unhandled thread error (%s): %s", getattr(args.thread, "name", "?"), args.exc_value,
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook

    _LOGGER = logger
    return logger


def clean_stale_temp_files(max_age_hours=12):
    """Deletes stale temporary preview thumbnails left behind by interrupted runs."""
    tmp = Path(tempfile.gettempdir())
    cutoff = time.time() - (max_age_hours * 3600)
    removed = 0
    for pattern in ("ai_studio_thumb_*.png",):
        try:
            for p in tmp.glob(pattern):
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
        except Exception:
            pass
    return removed


def user_friendly_error(err):
    """Converts common low-level errors into clear, actionable guidance."""
    txt = str(err or "").strip()
    low = txt.lower()
    if not txt:
        return "An unexpected error occurred. Check the log for details."
    if "not found in path" in low or "ffmpeg" in low and "no such file" in low:
        return "FFmpeg was not found. Please install FFmpeg and add C:\\ffmpeg\\bin to PATH.\n\nDetails: " + txt
    if "401" in low or "unauthorized" in low or "invalid credentials" in low or "expired" in low:
        return "Authentication failed or expired. Please reconnect your API key or OAuth account.\n\nDetails: " + txt
    if "timed out" in low or "timeout" in low or "connectionerror" in low:
        return "Network request timed out or could not reach the server. Check your internet connection and retry.\n\nDetails: " + txt
    if "memoryerror" in low or "out of memory" in low:
        return "Your system ran low on RAM. Try 720p or 1080p quality and close other heavy programs.\n\nDetails: " + txt
    return txt
