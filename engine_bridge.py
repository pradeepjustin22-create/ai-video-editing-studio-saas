# -*- coding: utf-8 -*-
"""
Read-Only Adapter to the Existing Desktop Video Engine (C:\\Ai_Video_Tool).
Imports ai_video_studio.py, studio_runtime.py, and ai_caption_generator.py directly
without modifying or launching the CustomTkinter desktop app.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from config import DESKTOP_ENGINE_DIR, WEB_APP_DIR, settings

VENDOR_ENGINE_DIR = WEB_APP_DIR / "engine_vendor"
ACTIVE_ENGINE_DIR = DESKTOP_ENGINE_DIR if (DESKTOP_ENGINE_DIR / "ai_video_studio.py").is_file() else VENDOR_ENGINE_DIR

# Add active engine directory to sys.path in read-only mode
if str(ACTIVE_ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ACTIVE_ENGINE_DIR))

import ai_video_studio as desktop_engine  # noqa: E402
import studio_runtime  # noqa: E402

try:
    import ai_caption_generator  # noqa: E402
except Exception:
    ai_caption_generator = None

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_ffmpeg() -> str:
    return desktop_engine.find_tool("ffmpeg") or r"C:\FFmpeg\bin\ffmpeg.exe"


def find_ffprobe() -> str:
    return desktop_engine.find_tool("ffprobe") or r"C:\FFmpeg\bin\ffprobe.exe"


def get_auto_themes() -> List[Dict[str, str]]:
    """Returns Pro Auto-Edit theme presets from the desktop engine."""
    raw = getattr(desktop_engine, "AUTO_THEMES", None) or {
        "auto": {
            "label": "Auto (Smart AI)",
            "summary": "Smart AI picks look, music, FX & motion for each clip automatically",
        }
    }
    return [
        {
            "key": str(k),
            "label": str(cfg.get("label") or k),
            "summary": str(cfg.get("summary") or ""),
        }
        for k, cfg in raw.items()
    ]


def get_engine_info() -> Dict[str, Any]:
    hw = studio_runtime.get_hardware_profile()
    ffmpeg_path = find_ffmpeg()
    ffprobe_path = find_ffprobe()
    return {
        "desktop_engine_path": str(DESKTOP_ENGINE_DIR),
        "ffmpeg_available": Path(ffmpeg_path).is_file(),
        "ffprobe_available": Path(ffprobe_path).is_file(),
        "hardware": hw,
    }


def probe_video(video_path: Path) -> Dict[str, Any]:
    """Probes video metadata using the existing desktop engine's probe()."""
    info = desktop_engine.probe(video_path)
    return {
        "width": int(info.get("width") or 0),
        "height": int(info.get("height") or 0),
        "fps": round(float(info.get("fps") or 30.0), 2),
        "duration": round(float(info.get("duration") or 0.0), 2),
        "has_audio": bool(info.get("has_audio", False)),
        "size_bytes": int(video_path.stat().st_size),
    }


def run_ffmpeg_with_progress(
    cmd: List[str],
    duration: float,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    stage_label: str = "Rendering video...",
) -> None:
    """Runs an FFmpeg command while streaming -progress pipe:1 to report 0-100% progress."""
    # Insert -y and -progress pipe:1 right after ffmpeg executable
    exec_cmd = [cmd[0], "-y", "-progress", "pipe:1", "-nostats"]
    for token in cmd[1:]:
        if token in ("-n", "-y", "-stats"):
            continue
        exec_cmd.append(token)

    proc = subprocess.Popen(
        exec_cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=NO_WINDOW,
    )
    tail: List[str] = []
    dur_us = max(1.0, float(duration or 1.0) * 1_000_000.0)
    last_pct = 10

    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("out_time_us="):
            try:
                us = int(line.split("=", 1)[1])
                pct = min(96, max(12, int((us / dur_us) * 85) + 10))
                if pct > last_pct and progress_cb:
                    last_pct = pct
                    progress_cb(pct, stage_label)
            except ValueError:
                pass
        elif "=" not in line:
            tail.append(line)
            if len(tail) > 25:
                tail.pop(0)

    rc = proc.wait()
    if rc != 0:
        raise RuntimeError("FFmpeg failed: " + (" | ".join(tail[-5:]) or f"exit code {rc}"))


def generate_demo_clip(output_path: Path, duration: float = 6.0) -> Path:
    """Generates a 720p demo clip so users can test editing immediately."""
    ffmpeg = find_ffmpeg()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    hw = studio_runtime.get_hardware_profile()
    font = desktop_engine.find_font("AI")
    vf = "format=yuv420p,eq=saturation=1.22:contrast=1.08"
    if font:
        fp = str(font).replace("\\", "/").replace(":", r"\:")
        vf += (
            f",drawtext=fontfile='{fp}':text='AI VIDEO EDITING STUDIO':"
            "fontsize=46:fontcolor=white:borderw=3:bordercolor=0x090c12:x=(w-text_w)/2:y=(h-text_h)/2-24"
            f",drawtext=fontfile='{fp}':text='SAAS WEB DEMO  |  720p':"
            "fontsize=22:fontcolor=0x38bdf8:borderw=2:bordercolor=0x090c12:x=(w-text_w)/2:y=(h-text_h)/2+32"
        )
    cmd = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=1280x720:rate=30:duration={duration:.1f}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration:.1f}",
        "-vf",
        vf,
        "-af",
        "volume=0.16,afade=t=in:st=0:d=0.4,afade=t=out:st=5.4:d=0.6",
        "-c:v",
        "libx264",
        "-preset",
        hw["default_x264_preset"],
        "-threads",
        str(hw["safe_threads"]),
        "-crf",
        "21",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    run_ffmpeg_with_progress(cmd, duration, stage_label="Creating demo clip...")
    return output_path


def extract_thumbnail(video_path: Path, thumb_path: Path) -> Path:
    ffmpeg = find_ffmpeg()
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        "0.4",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=480:-2",
        str(thumb_path),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    if proc.returncode != 0 or not thumb_path.is_file():
        cmd[3] = "0.0"
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    return thumb_path


def _parse_speed(choice: str) -> float:
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*x", choice or "")
    return max(0.25, min(4.0, float(m.group(1)))) if m else 1.0


def _atempo_chain(speed: float) -> str:
    parts: List[str] = []
    rem = float(speed)
    while rem < 0.5:
        parts.append("atempo=0.5")
        rem /= 0.5
    while rem > 2.0:
        parts.append("atempo=2.0")
        rem /= 2.0
    parts.append(f"atempo={rem:.4f}")
    return ",".join(parts)


def apply_desktop_tool(
    src_path: Path,
    out_path: Path,
    tool_id: str,
    option: str,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Path:
    """Applies any of the 11 desktop tools using C:\\Ai_Video_Tool filter builders."""
    ffmpeg = find_ffmpeg()
    info = probe_video(src_path)
    dur = max(0.5, float(info["duration"] or 1.0))
    W = max(2, (int(info["width"] or 1280) // 2) * 2)
    H = max(2, (int(info["height"] or 720) // 2) * 2)
    has_a = bool(info["has_audio"])
    hw = studio_runtime.get_hardware_profile()
    venc = [
        "-c:v",
        "libx264",
        "-preset",
        hw["default_x264_preset"],
        "-threads",
        str(hw["safe_threads"]),
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
    ]
    aenc = ["-c:a", "aac", "-b:a", "192k"]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-i", str(src_path)]

    if tool_id in ("Slow Motion", "Speed Control"):
        f = _parse_speed(option)
        cmd += ["-vf", f"setpts=PTS/{f:.4f}"] + venc
        if has_a:
            cmd += ["-af", _atempo_chain(f)] + aenc
        cmd += ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur / f, progress_cb, f"Applying {tool_id} ({option})...")
        return out_path

    if tool_id == "Video Effects":
        vf_map = {
            "Cinematic Teal & Orange": (
                "eq=contrast=1.12:brightness=0.01:saturation=1.14,"
                "colorbalance=rs=-0.06:gs=-0.01:bs=0.08:rm=0.01:rh=0.07:gh=0.02:bh=-0.07,"
                "unsharp=3:3:0.4:3:3:0.0,vignette=PI/8"
            ),
            "YouTube Vibrant Pop": "eq=contrast=1.12:brightness=0.02:saturation=1.30:gamma=1.04,unsharp=5:5:0.8:5:5:0.0",
            "Golden Hour Warm": (
                "colorbalance=rs=0.05:gs=0.01:bs=-0.06:rm=0.08:gm=0.03:bm=-0.08:rh=0.09:gh=0.04:bh=-0.07,"
                "eq=contrast=1.08:saturation=1.18,vignette=PI/8"
            ),
            "Cyberpunk Neon": (
                "eq=contrast=1.16:saturation=1.35,"
                "colorbalance=rs=0.04:gs=-0.05:bs=0.10:rm=0.05:bm=0.06:rh=-0.04:gh=0.03:bh=0.09,"
                "unsharp=5:5:0.7:5:5:0.0"
            ),
            "Soft Matte Film": (
                "curves=all='0/0.06 0.25/0.25 0.75/0.77 1/0.96',"
                "eq=saturation=1.08:contrast=1.04,colorbalance=rs=0.02:bs=0.03:rh=0.03:bh=-0.03"
            ),
            "Moody Dark Contrast": "eq=contrast=1.20:brightness=-0.04:saturation=0.92:gamma=0.94,vignette=PI/6",
            "Cool Crisp Blue": "colorbalance=rs=-0.06:bs=0.07:rm=-0.08:bm=0.08,eq=contrast=1.08:saturation=1.10",
            "HDR Clarity + Sharpen": "eq=contrast=1.15:saturation=1.20:gamma=1.03,unsharp=5:5:1.1:5:5:0.0",
            "Bright and vivid": "eq=brightness=0.05:contrast=1.12:saturation=1.28",
            "Vignette": "vignette=PI/5",
            "Black and white (Dramatic)": "hue=s=0,eq=contrast=1.20:brightness=-0.01,vignette=PI/8",
            "Vintage Sepia": "colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131",
        }
        vf = vf_map.get(option, "eq=contrast=1.08:saturation=1.12")
        cmd += ["-vf", vf] + venc
        if has_a:
            cmd += ["-c:a", "copy"]
        cmd += ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, f"Applying {option}...")
        return out_path

    if tool_id == "Animation Effects":
        opt = option.lower()
        mode = "ken_burns"
        if "pan" in opt:
            mode = "pan"
        elif "bounce" in opt or "pop" in opt:
            mode = "bounce"
        elif "letterbox" in opt:
            mode = "letterbox"
        elif "cartoon" in opt or "anime" in opt:
            mode = "anime"
        elif "slide" in opt:
            mode = "slide_intro"
        graph = ";".join(desktop_engine.build_animation_graph("0:v", "vout", mode, (W, H), dur))
        cmd += ["-filter_complex", graph, "-map", "[vout]"] + venc
        if has_a:
            cmd += ["-map", "0:a", "-c:a", "copy"]
        cmd += ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, f"Rendering {option}...")
        return out_path

    if tool_id == "Transitions":
        d = 0.5 if "0.5" in option else 1.0
        d = min(d, max(0.2, dur / 3.0))
        opt = option.lower()
        vf, af = [], []
        if "fade in" in opt:
            vf.append(f"fade=t=in:st=0:d={d:.2f}")
            af.append(f"afade=t=in:st=0:d={d:.2f}")
        if "fade out" in opt:
            vf.append(f"fade=t=out:st={max(0.0, dur - d):.3f}:d={d:.2f}")
            af.append(f"afade=t=out:st={max(0.0, dur - d):.3f}:d={d:.2f}")
        cmd += ["-vf", ",".join(vf)] + venc
        if has_a and af:
            cmd += ["-af", ",".join(af)] + aenc
        cmd += ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, "Applying transitions...")
        return out_path

    if tool_id == "Voice Enhancement":
        if not has_a:
            raise ValueError("This video has no audio track.")
        af = (
            "highpass=f=80,afftdn=nf=-28,"
            "acompressor=threshold=-18dB:ratio=3:attack=5:release=80,"
            "equalizer=f=3000:t=q:w=1:g=2,loudnorm=I=-16:TP=-1.5:LRA=11"
        )
        cmd += ["-c:v", "copy", "-af", af] + aenc + ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, "Enhancing voice clarity...")
        return out_path

    if tool_id == "Audio Correction":
        if not has_a:
            raise ValueError("This video has no audio track.")
        af_map = {
            "Even out volume (YouTube level)": "loudnorm=I=-14:TP=-1.5:LRA=11",
            "Reduce background noise": "afftdn=nf=-28",
            "Remove low rumble": "highpass=f=100",
        }
        af = af_map.get(option, "loudnorm=I=-14:TP=-1.5:LRA=11")
        cmd += ["-c:v", "copy", "-af", af] + aenc + ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, "Correcting audio...")
        return out_path

    if tool_id == "Background Music":
        vol = 0.10 if "10%" in option else (0.22 if "22%" in option else 0.15)
        beat_sync = "beat" in option.lower()
        cmd = [
            ffmpeg,
            "-i",
            str(src_path),
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=110:sample_rate=48000:duration={dur:.2f}",
        ]
        v_part = (
            f"[0:v]scale='trunc(iw*(1+0.03*max(0\\,sin(2*PI*2*t)))/2)*2':"
            f"'trunc(ih*(1+0.03*max(0\\,sin(2*PI*2*t)))/2)*2',crop={W}:{H}:(iw-{W})/2:(ih-{H})/2,format=yuv420p[vout]"
            if beat_sync
            else "[0:v]format=yuv420p[vout]"
        )
        if has_a:
            a_part = f"[1:a]volume={vol*0.25:.3f},lowpass=f=240[bg];[0:a][bg]amix=inputs=2:duration=first[aout]"
        else:
            a_part = f"[1:a]volume={vol*0.35:.3f},lowpass=f=260[aout]"
        cmd += ["-filter_complex", f"{v_part};{a_part}", "-map", "[vout]"] + venc + ["-map", "[aout]"] + aenc
        cmd += ["-t", f"{dur:.3f}", "-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, "Mixing background music...")
        return out_path

    if tool_id == "YouTube Shorts (9:16)":
        opt = option.lower()
        mode = "blur"
        if "center" in opt:
            mode = "crop"
        elif "face" in opt:
            mode = "face"
        elif "black" in opt or "fit" in opt:
            mode = "fit"
        graph = ";".join(desktop_engine.shorts_filter_graph("0:v", "vout", mode, 0.5))
        cmd += ["-filter_complex", graph, "-map", "[vout]"] + venc
        if has_a:
            cmd += ["-map", "0:a"] + aenc
        if dur > 59.5:
            cmd += ["-t", "59.500"]
        cmd += ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, min(dur, 59.5), progress_cb, "Formatting 9:16 YouTube Shorts...")
        return out_path

    if tool_id == "Gaming Effects":
        opt = option.lower()
        mode = "punch"
        if "neon" in opt:
            mode = "neon"
        elif "shake" in opt:
            mode = "shake"
        elif "glitch" in opt:
            mode = "glitch"
        elif "montage" in opt or "combo" in opt:
            mode = "combo"
        peaks = desktop_engine.detect_action_peaks(src_path, dur, has_a)
        filters: List[str] = []
        if mode in ("punch", "combo") and peaks:
            pe = desktop_engine.pulse_expr(peaks, strength=0.10, width=0.22)
            if pe:
                zexpr = f"(1+{pe})"
                filters.append(f"scale=w='trunc(iw*{zexpr}/2)*2':h='trunc(ih*{zexpr}/2)*2':eval=frame:flags=bicubic,crop={W}:{H}")
        filters += desktop_engine.build_gaming_filters(mode, (W, H), peaks)
        cmd += ["-vf", ",".join(filters)] + venc
        if has_a:
            cmd += ["-c:a", "copy"]
        cmd += ["-movflags", "+faststart", str(out_path)]
        run_ffmpeg_with_progress(cmd, dur, progress_cb, f"Rendering {option}...")
        return out_path

    if tool_id == "Green Screen / BG":
        opt = option.lower()
        bg_mode = "blur"
        if "white" in opt:
            bg_mode = "white"
        elif "dark" in opt:
            bg_mode = "black"
        if "ai cutout" in opt:
            # Try invoking desktop engine's MediaPipe cutout via system Python if available
            py_sys = shutil.which("python") or sys.executable
            script = (
                f"import sys; sys.path.insert(0, {repr(str(ACTIVE_ENGINE_DIR))}); "
                f"import ai_video_studio as e; "
                f"e.ai_remove_background({repr(str(src_path))}, {repr(str(out_path))}, bg_mode={repr(bg_mode)})"
            )
            if progress_cb:
                progress_cb(35, "Running AI Background Removal (MediaPipe)...")
            res = subprocess.run([py_sys, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=NO_WINDOW)
            if res.returncode == 0 and out_path.is_file():
                return out_path
            raise RuntimeError(f"AI Background Cutout requires MediaPipe in Python: {res.stderr[-300:]}")
        key_color = "blue" if "blue" in opt else "green"
        ck_cmd = desktop_engine.build_chromakey_cmd(ffmpeg, src_path, out_path, info, key_color=key_color, bg_mode=bg_mode)
        run_ffmpeg_with_progress(ck_cmd, dur, progress_cb, "Applying Chroma Key...")
        return out_path

    raise ValueError(f"Unsupported tool: {tool_id}")


def run_pro_auto_edit(
    src_path: Path,
    out_path: Path,
    options: Dict[str, Any],
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Path:
    """
    Runs Pro One-Click Auto Edit via C:\\Ai_Video_Tool\\ai_video_studio.py in an isolated
    temporary studio workspace so desktop folders are never touched.
    """
    themes_map = getattr(desktop_engine, "AUTO_THEMES", None) or {}
    theme = str(options.get("theme", "auto") or "auto").strip().lower()
    if themes_map and theme not in themes_map:
        theme = "auto"
    look = str(options.get("look", "auto") or "auto").strip().lower()
    shorts_mode = str(options.get("shorts_mode", "none") or "none").strip().lower()
    gaming_fx = str(options.get("gaming_fx", "auto") or "auto").strip().lower()
    title = str(options.get("title", "") or "").strip()
    subtitle = str(options.get("subtitle", "") or "").strip()
    subscribe_text = str(options.get("subscribe_text", "") or "").strip()

    if progress_cb:
        progress_cb(18, "Preparing Auto Edit studio workspace...")

    # Try calling ai_video_studio.py CLI via system python (has faster-whisper + mediapipe)
    py_sys = shutil.which("python") or sys.executable
    with tempfile.TemporaryDirectory(prefix="web_auto_studio_") as tmp:
        studio_root = Path(tmp)
        for folder_name in desktop_engine.FOLDERS.values():
            (studio_root / folder_name).mkdir(parents=True, exist_ok=True)
        in_copy = studio_root / desktop_engine.FOLDERS["originals"] / src_path.name
        shutil.copy2(src_path, in_copy)

        cli = [
            py_sys,
            str(ACTIVE_ENGINE_DIR / "ai_video_studio.py"),
            "--studio",
            str(studio_root),
            "auto",
            "--theme",
            theme,
            "--look",
            look,
            "--max-1080p",
        ]
        if shorts_mode in ("blur", "crop", "face", "fit"):
            cli += ["--shorts-mode", shorts_mode]
        if gaming_fx in ("auto", "none", "neon", "shake", "glitch", "punch", "combo"):
            cli += ["--gaming-fx", gaming_fx]
        if title:
            cli += ["--title", title]
        if subtitle:
            cli += ["--subtitle", subtitle]
        if subscribe_text:
            cli += ["--subscribe-text", subscribe_text]
        else:
            cli += ["--no-subscribe"]

        if progress_cb:
            progress_cb(45, "Running AI Auto Edit (Whisper + FFmpeg)...")
        proc = subprocess.run(
            cli,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            timeout=600,
        )
        exports_dir = studio_root / desktop_engine.FOLDERS["final"]
        produced = sorted(exports_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
        if proc.returncode == 0 and produced:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(produced[0], out_path)
            if progress_cb:
                progress_cb(96, "Auto Edit complete!")
            return out_path
        raise RuntimeError(f"Auto Edit engine error: {proc.stdout[-500:]}")


def export_video_quality(
    src_path: Path,
    out_path: Path,
    quality_key: str,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Path:
    """Exports video using C:\\Ai_Video_Tool's target resolution & 3D filter builders."""
    ffmpeg = find_ffmpeg()
    info = probe_video(src_path)
    dur = max(0.5, float(info["duration"] or 1.0))
    W = max(2, (int(info["width"] or 1280) // 2) * 2)
    H = max(2, (int(info["height"] or 720) // 2) * 2)
    has_a = bool(info["has_audio"])
    hw = studio_runtime.get_hardware_profile()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [ffmpeg, "-i", str(src_path)]
    q = quality_key.lower()
    if q in ("3d_anaglyph", "3d_sbs"):
        mode = "sbs" if q == "3d_sbs" else "anaglyph"
        graph = ";".join(desktop_engine.build_3d_filter_graph("0:v", "vout", (W, H), mode))
        cmd += ["-filter_complex", graph, "-map", "[vout]"]
        if has_a:
            cmd += ["-map", "0:a"]
    else:
        tw, th = desktop_engine.resolve_target_dims((W, H), q if q in ("720p", "1080p", "2k", "4k") else "1080p", "none")
        cmd += ["-vf", f"scale={tw}:{th}:flags=lanczos,setsar=1"]

    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        hw["default_x264_preset"],
        "-threads",
        str(hw["safe_threads"]),
        "-crf",
        "18",
        "-profile:v",
        "high",
        "-pix_fmt",
        "yuv420p",
    ]
    if has_a:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += ["-movflags", "+faststart", str(out_path)]
    run_ffmpeg_with_progress(cmd, dur, progress_cb, f"Exporting {quality_key.upper()} master...")
    return out_path


def generate_ai_captions_for_video(video_path: Path, topic_hint: str = "") -> Dict[str, Any]:
    """Uses C:\\Ai_Video_Tool\\ai_caption_generator.py to create platform titles/captions/hashtags."""
    info = probe_video(video_path)
    meta = {
        "width": info["width"],
        "height": info["height"],
        "duration": info["duration"],
        "is_short": info["height"] > info["width"],
    }
    if ai_caption_generator is not None:
        res = ai_caption_generator.generate_social_content(
            video_path=video_path,
            video_meta=meta,
            api_key=settings.gemini_api_key,
            run_whisper=False,
        )
        return res
    title = topic_hint or video_path.stem.replace("_", " ").title()
    return {
        "youtube": {"title": title, "description": f"{title} — Edited in AI Video Editing Studio.", "tags": ["AIVideo", "VideoEditing"]},
        "instagram": {"caption": f"{title} #Reels #AIVideo"},
        "facebook": {"title": title, "description": f"{title} — Watch now!"},
    }
