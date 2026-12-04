#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI VIDEO STUDIO  v6  (free, runs on your own PC)

What it does
  auto    : ONE CLICK. Takes every new video in 01_ORIGINAL _VIDEOS and makes a
            finished YouTube video: cuts silence + filler words, reduces noise,
            evens out volume, burns in captions, adds background music (louder at
            the start/end, quiet under your voice, optional BPM beat-sync), adds
            slow zoom-ins on sentences, and removes OBVIOUS boring scenes (no
            speech + no movement). Less obvious boring parts are only MARKED in
            the report.
            Graphics & FX: fixes a dark/flat picture, gentle fade in/out, title,
            name bar (lower third), end card, logo, colour "look", flash at big
            cuts, animated SUBSCRIBE button, 9:16 YouTube Shorts formatting,
            gaming effects, green screen / AI background removal, and 1080p cap.
            (Safe-mode commands below still exist if you want to approve cuts.)
  analyze : reads a video (READ-ONLY), finds silences + scene changes,
            makes subtitles (.srt), and writes an editing PLAN (.csv)
            where every row starts as "Pending".
  cut     : applies ONLY the rows you changed to "Approved" (action CUT)
            and saves a NEW video. Your original is never touched.
  shorts  : converts a video to 9:16 YouTube Shorts (1080x1920).
  bgremove: removes green/blue screen or AI-segments a person's background.
  doctor  : checks that FFmpeg, ffprobe, faster-whisper, OpenCV, MediaPipe,
            and librosa are installed.

Safety rules built in
  * Original videos are only read, never modified, moved or deleted.
  * No file is ever overwritten. New files get numbered names (_001, _002...).
  * Nothing is cut until YOU approve rows in the plan and type "yes".
"""
import argparse
import bisect
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from collections import namedtuple
from pathlib import Path

try:
    from studio_runtime import get_hardware_profile
except ImportError:
    get_hardware_profile = None

_WHISPER_CACHE = {}
_WHISPER_LOCK = threading.Lock()


def _safe_threads():
    if get_hardware_profile:
        return get_hardware_profile()["safe_threads"]
    return max(1, min(3, (os.cpu_count() or 2) - 1))


def get_whisper_model(model_name="tiny"):
    """Thread-safe cached loader for faster-whisper CTranslate2 models."""
    with _WHISPER_LOCK:
        m = _WHISPER_CACHE.get(model_name)
        if m is not None:
            return m
        from faster_whisper import WhisperModel
        m = WhisperModel(model_name, device="cpu", compute_type="int8", cpu_threads=_safe_threads())
        _WHISPER_CACHE[model_name] = m
        return m

STUDIO_NAME = "AI VIDEO EDITING STUDIO"
FOLDERS = {
    "originals": "01_ORIGINAL _VIDEOS",   # note: space after ORIGINAL (matches your folder)
    "audio": "02_AUDIO_MUSIC",
    "plans": "03_CLAUDE_PLANS",
    "projects": "04_PROJECT_FILES",
    "subs": "05_SUBTITLES",
    "preview": "06_PREVIEW",
    "final": "07_FINAL_EXPORTS",
}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v", ".mts", ".wmv", ".flv"}
COLUMNS = [
    "Scene",
    "Original Timestamp",
    "Proposed Action",
    "Editing Effect",
    "Reason",
    "Expected Result",
    "Approval Status",
    "Source Video",
]
SILENCE_PAD = 0.25  # seconds of breathing room kept on each side of a silence
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd, **kwargs):
    """Run a subprocess without opening a console window on Windows."""
    kwargs.setdefault("creationflags", NO_WINDOW)
    return subprocess.run(cmd, **kwargs)


def _popen(cmd, **kwargs):
    """Spawn a subprocess without opening a console window on Windows."""
    kwargs.setdefault("creationflags", NO_WINDOW)
    return subprocess.Popen(cmd, **kwargs)


def _run_stream(cmd, cwd=None):
    """Run FFmpeg silently in background while forwarding progress/warnings to stdout."""
    p = _popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
               text=True, encoding="utf-8", errors="replace", cwd=cwd)
    for line in p.stdout:
        line = line.rstrip()
        if line:
            print(line)
    return p.wait()


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def die(msg):
    print("\nERROR: " + msg)
    sys.exit(1)


def find_tool(name):
    path = shutil.which(name)
    if not path:
        die("'%s' was not found. Install FFmpeg and add it to PATH "
            "(see README.txt). Run 'doctor' to check." % name)
    return path


def fmt_ts(sec):
    ms = int(round(max(0.0, float(sec)) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d.%03d" % (h, m, s, ms)


def srt_time(sec):
    return fmt_ts(sec).replace(".", ",")


def parse_ts(text):
    total = 0.0
    for part in text.strip().replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


def confirm(question):
    answer = input("\n%s\nType yes to continue (anything else cancels): " % question)
    return answer.strip().lower() == "yes"


def find_studio(arg):
    if arg:
        p = Path(arg).expanduser()
        if not p.is_dir():
            die("Studio folder not found: %s" % p)
        return p
    candidates = []
    for env in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        v = os.environ.get(env)
        if v:
            candidates.append(Path(v) / STUDIO_NAME)
    candidates.append(Path.home() / "OneDrive" / STUDIO_NAME)
    for c in candidates:
        if c.is_dir():
            return c
    die("Could not find your '%s' folder.\n"
        "Run again with:  --studio \"C:\\Users\\YOURNAME\\OneDrive\\%s\"" % (STUDIO_NAME, STUDIO_NAME))


def folder(studio, key, create=False):
    p = studio / FOLDERS[key]
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def safe_name(text):
    return re.sub(r"[^\w\-. ]", "_", text).strip() or "video"


def numbered_path(directory, base, ext):
    """Never overwrite: returns base_001.ext, base_002.ext, ..."""
    n = 1
    while True:
        p = directory / ("%s_%03d%s" % (base, n, ext))
        if not p.exists():
            return p
        n += 1


def choose(items, label):
    print("\n%s" % label)
    for i, it in enumerate(items, 1):
        print("  %d. %s" % (i, it.name))
    while True:
        raw = input("Enter a number (or press Enter to cancel): ").strip()
        if not raw:
            sys.exit(0)
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return items[int(raw) - 1]
        print("Please enter a number from the list.")


def filter_file_flags(tmp_dir):
    """Newer FFmpeg uses -/filter, older uses -filter_script. Test which one works."""
    probe_file = Path(tmp_dir) / "probe_filter.txt"
    probe_file.write_text("null", encoding="utf-8")
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", "nullsrc=s=16x16:d=0.1", "-/filter:v", str(probe_file), "-f", "null", "-"]
    ok = _run(cmd, capture_output=True).returncode == 0
    return ("-/filter:v", "-/filter:a") if ok else ("-filter_script:v", "-filter_script:a")


# --------------------------------------------------------------------------
# video analysis (all READ-ONLY)
# --------------------------------------------------------------------------
def probe(video):
    cmd = [find_tool("ffprobe"), "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(video)]
    p = _run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        die("ffprobe could not read the file:\n" + p.stderr)
    data = json.loads(p.stdout)
    vstream = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
    if vstream is None:
        die("No video stream found in this file.")
    has_audio = any(s.get("codec_type") == "audio" for s in data["streams"])
    duration = float(data["format"].get("duration") or vstream.get("duration") or 0)
    num, _, den = (vstream.get("r_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    return {
        "duration": duration,
        "width": vstream.get("width"),
        "height": vstream.get("height"),
        "fps": fps,
        "codec": vstream.get("codec_name"),
        "has_audio": has_audio,
    }


def detect_silences(video, noise_db, min_dur, duration):
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(video), "-vn",
           "-af", "silencedetect=noise=%sdB:d=%s" % (noise_db, min_dur), "-f", "null", "-"]
    p = _run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    silences, start = [], None
    for line in p.stderr.splitlines():
        m = re.search(r"silence_start:\s*(-?[\d.]+)", line)
        if m:
            start = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end:\s*([\d.]+)", line)
        if m and start is not None:
            silences.append((start, float(m.group(1))))
            start = None
    if start is not None:  # silence runs to the very end
        silences.append((start, duration))
    return silences


def detect_scenes(video, threshold):
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(video), "-an",
           "-vf", "scale=320:-2,select='gt(scene,%s)',showinfo" % threshold,
           "-f", "null", "-"]
    p = _run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    times = [float(m.group(1)) for m in re.finditer(r"pts_time:([\d.]+)", p.stderr)]
    merged = []
    for t in sorted(times):
        if not merged or t - merged[-1] >= 5.0:  # ignore changes closer than 5 s
            merged.append(t)
    return merged


def write_srt(segments, path):
    n = 0
    with open(path, "w", encoding="utf-8") as f:
        for seg in segments:
            text = seg.text.strip()
            if not text:
                continue
            n += 1
            lines = textwrap.wrap(text, width=42) or [text]
            f.write("%d\n%s --> %s\n%s\n\n" % (n, srt_time(seg.start), srt_time(seg.end), "\n".join(lines)))
            if n % 25 == 0:
                print("   subtitles written up to %s" % fmt_ts(seg.end))
    return n


def load_audio_16k(video):
    """Decode the audio with FFmpeg into the format Whisper wants (16 kHz mono numbers).
    Doing it ourselves avoids a known faster-whisper / PyAV version clash."""
    import numpy as np
    cmd = [find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(video),
           "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    p = _run(cmd, capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("FFmpeg could not read the audio: " + p.stderr.decode("utf-8", "replace")[-200:])
    return np.frombuffer(p.stdout, dtype=np.float32)


def transcribe(video, srt_path, model_name, language):
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("\n[!] faster-whisper is not installed, so subtitles were skipped.")
        print("    Install it with:  pip install faster-whisper")
        return 0
    print("\nMaking subtitles with the '%s' model (first run downloads the model; "
          "this can take a while on a basic PC)..." % model_name)
    try:
        audio = load_audio_16k(video)
        model = get_whisper_model(model_name)
        segments, info = model.transcribe(audio, language=language, vad_filter=True)
        print("   detected language: %s" % info.language)
        return write_srt(segments, srt_path)
    except Exception as exc:
        print("\n[!] Subtitles could not be made (%s). Continuing without them." % exc)
        print("    If it mentions 'metadata_errors', run:  pip install \"av<18\"")
        return 0


# --------------------------------------------------------------------------
# plan file
# --------------------------------------------------------------------------
def build_plan_rows(video, info, silences, scenes):
    rows = []
    for (s, e) in silences:
        cs, ce = s + SILENCE_PAD, e - SILENCE_PAD
        if ce - cs < 0.3:
            continue
        rows.append((cs, {
            "ts": "%s - %s" % (fmt_ts(cs), fmt_ts(ce)),
            "action": "CUT",
            "effect": "Hard cut (if you hear a click, add a 0.1 s audio crossfade in VSDC)",
            "reason": "Silence / dead air of %.1f s detected. %.2f s is kept on each side so speech does not feel rushed."
                      % (e - s, SILENCE_PAD),
            "result": "Saves %.1f s and tightens the pacing" % (ce - cs),
        }))
    bounds = [0.0] + list(scenes) + [info["duration"]]
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        if b - a < 1.0:
            continue
        rows.append((a, {
            "ts": "%s - %s" % (fmt_ts(a), fmt_ts(b)),
            "action": "MARK SCENE",
            "effect": "Optional: 0.5 s cross dissolve or a light zoom-in at the start of this scene (do in VSDC)",
            "reason": "Visual scene change detected here (scene lasts %.0f s)" % (b - a),
            "result": "Clear section boundary and smoother flow",
        }))
    rows.sort(key=lambda r: r[0])
    out = []
    for n, (_, r) in enumerate(rows, 1):
        out.append({
            "Scene": n,
            "Original Timestamp": r["ts"],
            "Proposed Action": r["action"],
            "Editing Effect": r["effect"],
            "Reason": r["reason"],
            "Expected Result": r["result"],
            "Approval Status": "Pending",
            "Source Video": str(video),
        })
    return out


def write_plan(rows, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig: opens cleanly in Excel
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def read_plan(path):
    with open(path, "r", newline="", encoding="utf-8-sig") as f:
        text = f.read()
    first = text.splitlines()[0] if text else ""
    delim = max([",", ";", "\t"], key=first.count)  # Excel in some regions saves with ;
    return list(csv.DictReader(text.splitlines(), delimiter=delim))


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------
def cmd_doctor(args, studio_arg):
    print("AI VIDEO STUDIO - setup check\n")
    print("Python        : %s" % sys.version.split()[0])
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        print("%-14s: %s" % (tool, path if path else "NOT FOUND  (install FFmpeg, see README.txt)"))
    for mod, label, note in [
        ("faster_whisper", "faster-whisper", "optional, needed for subtitles & auto-cuts: pip install faster-whisper"),
        ("cv2", "opencv-python", "optional, needed for smart face crop & AI background removal"),
        ("mediapipe", "mediapipe", "optional, needed for AI background removal without green screen"),
        ("librosa", "librosa", "optional, needed for background music BPM beat-sync"),
    ]:
        try:
            __import__(mod)
            print("%-14s: installed" % label)
        except ImportError:
            print("%-14s: NOT installed  (%s)" % (label, note))
    try:
        studio = find_studio(studio_arg)
        print("\nStudio folder : %s" % studio)
        for key, name in FOLDERS.items():
            print("  [%s] %s" % ("ok" if (studio / name).is_dir() else "missing", name))
    except SystemExit:
        raise


def cmd_analyze(args, studio):
    originals = folder(studio, "originals")
    video = None
    if args.video:
        video = Path(args.video).expanduser()
        if not video.is_file():
            video = originals / args.video
    else:
        vids = [p for p in sorted(originals.glob("*")) if p.suffix.lower() in VIDEO_EXT]
        if not vids:
            die("No videos found in: %s" % originals)
        video = choose(vids, "Videos in 01_ORIGINAL _VIDEOS:")
    if not video.is_file():
        die("Video not found: %s" % video)
    video = video.resolve()

    print("\nAnalyzing (READ-ONLY): %s" % video.name)
    info = probe(video)
    print("  length     : %s" % fmt_ts(info["duration"]))
    print("  resolution : %sx%s at %.2f fps (%s)" % (info["width"], info["height"], info["fps"], info["codec"]))
    print("  audio      : %s" % ("yes" if info["has_audio"] else "NO audio track"))

    silences = []
    if info["has_audio"]:
        print("\nLooking for silences / dead air...")
        silences = detect_silences(video, args.silence_db, args.silence_min, info["duration"])
        print("  found %d silent parts" % len(silences))
    scenes = []
    if not args.no_scenes:
        print("\nLooking for scene changes (can take a few minutes on a long video)...")
        scenes = detect_scenes(video, args.scene_threshold)
        print("  found %d scene changes" % len(scenes))

    base = safe_name(video.stem)
    srt_count = 0
    if not args.no_transcribe and info["has_audio"]:
        srt_path = numbered_path(folder(studio, "subs", True), base, ".srt")
        srt_count = transcribe(video, srt_path, args.model, args.language)
        if srt_count:
            print("  subtitles saved: %s (%d lines)" % (srt_path, srt_count))
        elif srt_path.exists() and srt_path.stat().st_size == 0:
            srt_path.unlink()  # remove the empty file we created ourselves

    rows = build_plan_rows(video, info, silences, scenes)
    plan_path = numbered_path(folder(studio, "plans", True), "plan_" + base, ".csv")
    write_plan(rows, plan_path)
    cuts = [r for r in rows if r["Proposed Action"] == "CUT"]
    print("\nDONE. Plan saved: %s" % plan_path)
    print("  %d rows, %d proposed cuts, every row is 'Pending'." % (len(rows), len(cuts)))
    print("\nNEXT STEP (your approval):")
    print("  1. Open the plan in Excel (or Notepad).")
    print("  2. In 'Approval Status', change Pending -> Approved for cuts you want")
    print("     (or Rejected for ones you do not). Save the file as CSV.")
    print("  3. Run the 'cut' command to make a PREVIEW.")


def cmd_cut(args, studio):
    plans_dir = folder(studio, "plans")
    if args.plan:
        plan_path = Path(args.plan).expanduser()
        if not plan_path.is_file():
            plan_path = plans_dir / args.plan
    else:
        plans = sorted(plans_dir.glob("plan_*.csv"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not plans:
            die("No plan_*.csv files found in %s. Run 'analyze' first." % plans_dir)
        plan_path = choose(plans, "Plans in 03_CLAUDE_PLANS (newest first):")
    if not plan_path.is_file():
        die("Plan not found: %s" % plan_path)

    rows = read_plan(plan_path)
    if not rows or "Source Video" not in rows[0]:
        die("This does not look like a plan made by this tool (no 'Source Video' column).")
    src = Path(rows[0]["Source Video"])
    if not src.is_file():
        alt = folder(studio, "originals") / src.name
        if alt.is_file():
            src = alt
        else:
            die("Original video not found: %s" % src)

    cuts = []
    for r in rows:
        if r.get("Proposed Action", "").strip().upper() != "CUT":
            continue
        if r.get("Approval Status", "").strip().lower() != "approved":
            continue
        try:
            a, b = r["Original Timestamp"].split(" - ")
            cuts.append((parse_ts(a), parse_ts(b)))
        except (ValueError, KeyError):
            print("  skipped row %s (cannot read its timestamp)" % r.get("Scene"))
    if not cuts:
        die("No rows are both 'CUT' and 'Approved'.\n"
            "Open the plan, change Pending -> Approved for the cuts you want, save as CSV, run again.")

    cuts.sort()
    merged = [list(cuts[0])]
    for s, e in cuts[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    cuts = [tuple(c) for c in merged]

    info = probe(src)
    removed = sum(e - s for s, e in cuts)
    print("\nSource      : %s" % src.name)
    print("Approved cuts: %d" % len(cuts))
    for s, e in cuts[:15]:
        print("   %s -> %s  (%.1f s)" % (fmt_ts(s), fmt_ts(e), e - s))
    if len(cuts) > 15:
        print("   ... and %d more" % (len(cuts) - 15))
    print("Time removed : %.1f s   New length about %s" % (removed, fmt_ts(info["duration"] - removed)))

    final = args.final
    mode = "FINAL YouTube export (slow, best quality)" if final else "PREVIEW (fast, smaller)"
    if not confirm("Make a new %s video? Your original will NOT be changed." % mode):
        print("Cancelled. Nothing was created.")
        return

    out_dir = folder(studio, "final" if final else "preview", True)
    out_path = numbered_path(out_dir, safe_name(src.stem) + ("_youtube" if final else "_preview"), ".mp4")

    expr = "+".join("between(t,%.3f,%.3f)" % (s, e) for s, e in cuts)
    vf = "select='not(%s)',setpts=N/FRAME_RATE/TB" % expr
    if not final:
        vf += ",scale=-2:'min(720,ih)'"
    elif getattr(args, "max_1080p", False):
        vf += ",scale=-2:'min(1080,ih)'"
    af = "aselect='not(%s)',asetpts=N/SR/TB" % expr

    with tempfile.TemporaryDirectory() as tmp:
        vflag, aflag = filter_file_flags(tmp)
        vfile = Path(tmp) / "video_filter.txt"
        afile = Path(tmp) / "audio_filter.txt"
        vfile.write_text(vf, encoding="utf-8")
        afile.write_text(af, encoding="utf-8")
        cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "warning", "-stats", "-n",
               "-i", str(src), vflag, str(vfile)]
        if info["has_audio"]:
            cmd += [aflag, str(afile)]
        if final:
            p_final = get_hardware_profile()["default_x264_preset"] if get_hardware_profile else "fast"
            cmd += ["-c:v", "libx264", "-preset", p_final, "-threads", str(_safe_threads()),
                    "-crf", "18", "-profile:v", "high", "-pix_fmt", "yuv420p"]
            if info["has_audio"]:
                cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        else:
            cmd += ["-c:v", "libx264", "-preset", "veryfast", "-threads", str(_safe_threads()),
                    "-crf", "26", "-pix_fmt", "yuv420p"]
            if info["has_audio"]:
                cmd += ["-c:a", "aac", "-b:a", "128k"]
        cmd += ["-movflags", "+faststart", str(out_path)]
        print("\nRendering... (this can take several minutes)\n")
        t0 = time.time()
        rc = _run_stream(cmd)
    if rc != 0:
        if out_path.exists():
            out_path.unlink()  # remove only the unfinished file we just created
        die("FFmpeg failed (see message above). No video was created.")
    print("\nDONE in %.0f s. Saved: %s" % (time.time() - t0, out_path))
    if final:
        print("Upload this to YouTube. Upload the .srt from 05_SUBTITLES as captions.")
    else:
        print("Watch the preview. If happy, run 'cut' again with --final for the YouTube export.")



# --------------------------------------------------------------------------
# v2: ONE-CLICK AUTO EDIT
# --------------------------------------------------------------------------
FILLERS_EN = {"um", "umm", "uh", "uhh", "er", "erm", "ah", "hmm", "mm", "mmm"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
SPEEDS = {"fast": ("veryfast", "22"), "balanced": ("fast", "20"), "best": ("slow", "18")}
CAPTION_STYLE = ("FontName=Arial,FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                 "BorderStyle=1,Outline=2,Shadow=0,Alignment=2,MarginV=35")
CAPTION_STYLE_SHORTS = ("FontName=Arial,FontSize=15,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                        "BorderStyle=1,Outline=2,Shadow=0,Alignment=2,MarginV=55")
Cap = namedtuple("Cap", "start end text")
MUSIC_INTRO = 5.0     # seconds of louder music at the start
MUSIC_OUTRO = 8.0     # seconds of louder music at the end
FILLER_PROMPT = "Umm, let me think, like, hmm... okay. Uh, so, you know, I mean, basically, yeah."


def merge_cuts(cuts):
    cuts = sorted((max(0.0, s), e) for s, e in cuts if e > s)
    merged = []
    for s, e in cuts:
        if merged and s <= merged[-1][1] + 0.02:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [tuple(m) for m in merged]


def make_remapper(cuts):
    """Original time -> time in the edited video (None if that moment was cut out)."""
    starts = [c[0] for c in cuts]
    cum = [0.0]
    for s, e in cuts:
        cum.append(cum[-1] + (e - s))

    def remap(t):
        i = bisect.bisect_right(starts, t)
        if i > 0 and t < cuts[i - 1][1]:
            return None
        return t - cum[i]
    return remap


def remap_words(words, remap):
    items = []
    for (ws, we, w) in words:
        ns = remap(ws)
        if ns is None:
            continue
        ne = remap(we)
        if ne is None or ne <= ns:
            ne = ns + max(0.1, we - ws)
        items.append((ns, ne, w.strip()))
    return items


def build_captions(words, remap, max_words=7, max_gap=0.8, max_chars=70):
    items = remap_words(words, remap)
    caps, cur = [], []

    def flush():
        if cur:
            caps.append(Cap(cur[0][0], cur[-1][1], " ".join(x[2] for x in cur)))
            cur.clear()

    for it in items:
        if cur and (len(cur) >= max_words
                    or it[0] - cur[-1][1] > max_gap
                    or len(" ".join(x[2] for x in cur)) + len(it[2]) > max_chars
                    or cur[-1][2].endswith((".", "?", "!"))):
            flush()
        cur.append(it)
    flush()
    out = []
    for i, c in enumerate(caps):  # show each caption long enough to read, never overlapping the next
        end = max(c.end, c.start + 0.7)
        if i + 1 < len(caps):
            end = min(end, caps[i + 1].start)
        out.append(Cap(c.start, max(end, c.start + 0.1), c.text))
    return out


def build_zooms(words, remap, min_len=2.0, max_len=8.0, max_gap=0.8, limit=400):
    """Sentence time ranges (in the EDITED video) that get a slow zoom-in."""
    items = remap_words(words, remap)
    sentences, cur = [], []
    for it in items:
        if cur and (it[0] - cur[-1][1] > max_gap or it[1] - cur[0][0] > max_len
                    or cur[-1][2].endswith((".", "?", "!"))):
            sentences.append((cur[0][0], cur[-1][1]))
            cur = []
        cur.append(it)
    if cur:
        sentences.append((cur[0][0], cur[-1][1]))
    return [(a, b) for (a, b) in sentences if b - a >= min_len][:limit]


# --------------------------------------------------------------------------
# boring-scene finder (guess based on: no speech + almost no movement)
# --------------------------------------------------------------------------
def motion_profile(video):
    """[(time, movement score)] sampled 2 times per second. Reads only."""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(video), "-an", "-vf",
           "fps=2,scale=160:-2,select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=-",
           "-f", "null", "-"]
    p = _run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    out, t = [], None
    for line in p.stdout.splitlines():
        m = re.search(r"pts_time:([\d.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        m = re.search(r"lavfi\.scene_score=([\d.]+)", line)
        if m and t is not None:
            out.append((t, float(m.group(1))))
    return out


def find_boring(duration, words, motion, thr, win=5.0, protect=10.0):
    """Returns (obvious, maybe). Each item: (start, end, reason).
    obvious = no speech AND almost no movement for 8+ seconds (safe to cut)
    maybe   = very little speech and movement for 20+ seconds (only marked)
    The first and last 10 s are never auto-cut (intro / outro)."""
    nwin = int(duration // win) + (1 if duration % win else 0)
    if nwin == 0 or not motion:
        return [], []
    wcount, msum, mcnt = [0] * nwin, [0.0] * nwin, [0] * nwin
    for (ws, we, w) in words:
        wcount[min(nwin - 1, int(ws // win))] += 1
    for (t, sc) in motion:
        i = min(nwin - 1, int(t // win))
        msum[i] += sc
        mcnt[i] += 1
    kind = []
    for i in range(nwin):
        m = msum[i] / mcnt[i] if mcnt[i] else 1.0   # no data -> treat as moving (safe side)
        if wcount[i] == 0 and m < thr:
            kind.append("dead")
        elif wcount[i] / win < 0.4 and m < thr * 3:
            kind.append("sparse")
        else:
            kind.append("ok")

    def runs(pred):
        out, i = [], 0
        while i < nwin:
            if pred(kind[i]):
                j = i
                while j < nwin and pred(kind[j]):
                    j += 1
                out.append((i * win, min(duration, j * win)))
                i = j
            else:
                i += 1
        return out

    obvious, maybe = [], []
    for (a, b) in runs(lambda k: k == "dead"):
        a2, b2 = max(a, protect) + 0.5, min(b, duration - protect) - 0.5
        if b2 - a2 >= 8.0:
            obvious.append((a2, b2, "no speech and almost no movement for %.0f s" % (b2 - a2)))
        elif b - a >= 10.0:
            maybe.append((a, b, "no speech and no movement for %.0f s (in the intro/outro, kept)" % (b - a)))
    for (a, b) in runs(lambda k: k in ("dead", "sparse")):
        pieces = [(a, b)]
        for (os_, oe, _) in obvious:          # remove the parts that are already being cut
            nxt = []
            for (x, y) in pieces:
                if oe <= x or os_ >= y:
                    nxt.append((x, y))
                else:
                    if os_ > x:
                        nxt.append((x, os_))
                    if oe < y:
                        nxt.append((oe, y))
            pieces = nxt
        for (x, y) in pieces:
            if y - x >= 20.0:
                maybe.append((x, y, "very little speech and movement for %.0f s" % (y - x)))
    return obvious, sorted(maybe)


def transcribe_words(video, model_name, language):
    """Returns (list of (start, end, word), detected_language) or ([], None)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print("\n[!] faster-whisper is not installed -> captions and filler-word removal skipped.")
        print("    Install it with:  pip install faster-whisper")
        return [], None
    print("\nListening to the speech with the '%s' model (first run downloads it; "
          "can be slow on a basic PC)..." % model_name)
    try:
        audio = load_audio_16k(video)
        model = get_whisper_model(model_name)
        kwargs = dict(language=language, word_timestamps=True, vad_filter=True)
        if language in (None, "en"):
            kwargs["initial_prompt"] = FILLER_PROMPT  # nudges Whisper to keep "um/uh" instead of hiding them
        segments, info = model.transcribe(audio, **kwargs)
        words = []
        last_print = 0
        for seg in segments:
            for w in (seg.words or []):
                words.append((w.start, w.end, w.word))
            if seg.end - last_print >= 120:
                print("   heard up to %s" % fmt_ts(seg.end))
                last_print = seg.end
        print("   detected language: %s, %d words" % (info.language, len(words)))
        return words, info.language
    except Exception as exc:
        print("\n[!] Speech recognition failed: %s" % exc)
        print("    The edit CONTINUES without captions, filler removal, boring-scene removal and zoom-ins.")
        print("    If the message mentions 'metadata_errors', fix it with:  pip install \"av<18\"")
        return [], None


def filter_complex_flag(tmp_dir):
    probe_file = Path(tmp_dir) / "probe_graph.txt"
    probe_file.write_text("[0:v]null[o]", encoding="utf-8")
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
           "-i", "nullsrc=s=16x16:d=0.1", "-/filter_complex", str(probe_file),
           "-map", "[o]", "-f", "null", "-"]
    ok = _run(cmd, capture_output=True).returncode == 0
    return "-/filter_complex" if ok else "-filter_complex_script"


# --------------------------------------------------------------------------
# v4: GRAPHICS / VFX  (only added when needed or when you give the text)
# --------------------------------------------------------------------------
def has_filter(name):
    try:
        out = _run([find_tool("ffmpeg"), "-hide_banner", "-filters"], capture_output=True,
                   text=True, errors="replace").stdout
    except Exception:
        return False
    return re.search(r"\s%s\s" % re.escape(name), out) is not None


def find_font(text=""):
    """A bold font file that exists on this computer (or None)."""
    nonlatin = any(ord(c) > 0x24F for c in text)
    cands = []
    if os.name == "nt":
        win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        if nonlatin:
            cands += [win / "Nirmala.ttf", win / "nirmala.ttf", win / "NirmalaB.ttf", win / "segoeuib.ttf"]
        cands += [win / "arialbd.ttf", win / "segoeuib.ttf", win / "arial.ttf"]
    else:
        cands += [Path(x) for x in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/Library/Fonts/Arial Bold.ttf")]
    for c in cands:
        if c.is_file():
            return c
    return None


def measure_picture(video):
    """Average brightness, contrast range, saturation, and U/V colour balance. Reads only."""
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(video), "-an", "-vf",
           "fps=0.5,scale=160:-2,signalstats,metadata=print:file=-", "-f", "null", "-"]
    p = _run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    avg, lo, hi, sat, uavg, vavg = [], [], [], [], [], []
    for line in p.stdout.splitlines():
        for key, bucket in (("YAVG", avg), ("YLOW", lo), ("YHIGH", hi), ("SATAVG", sat),
                            ("UAVG", uavg), ("VAVG", vavg)):
            m = re.search(r"lavfi\.signalstats\.%s=([\d.]+)" % key, line)
            if m:
                bucket.append(float(m.group(1)))
    if not avg or not lo or not hi:
        return None
    n = len(avg)
    return {
        "avg": sum(avg) / n,
        "range": (sum(hi) / len(hi)) - (sum(lo) / len(lo)),
        "sat": (sum(sat) / len(sat)) if sat else 40.0,
        "u_avg": (sum(uavg) / len(uavg)) if uavg else 128.0,
        "v_avg": (sum(vavg) / len(vavg)) if vavg else 128.0,
    }


def decide_enhance(stats):
    """Returns (filter or None, explanation). Only fixes a picture that clearly needs it."""
    if not stats:
        return None, "picture check unavailable"
    avg, rng = stats["avg"], stats["range"]
    parts, why = [], []
    if avg < 85:
        g = min(1.55, 1.0 + (95 - avg) / 90.0)
        parts.append("gamma=%.2f" % g)
        why.append("looks dark (average brightness %.0f of 255) -> brightened" % avg)
    elif avg > 195:
        parts.append("gamma=0.90")
        why.append("looks washed-out bright (%.0f of 255) -> toned down" % avg)
    if rng < 110:
        c = min(1.2, 1.0 + (130 - rng) / 250.0)
        parts.append("contrast=%.2f" % c)
        why.append("looks flat (contrast range %.0f) -> contrast added" % rng)
    if not parts:
        return None, "picture looks fine (brightness %.0f, contrast range %.0f) -> no fix needed" % (avg, rng)
    return "eq=" + ":".join(parts), "; ".join(why)


def _alpha(t0, t1, f=0.5):
    f = min(f, (t1 - t0) / 2.0)
    return "if(lt(t,%.2f),(t-%.2f)/%.2f,if(gt(t,%.2f),(%.2f-t)/%.2f,1))" % (t0 + f, t0, f, t1 - f, t1, f)


def _wrap(text, width_px, fs):
    per_line = max(8, int(width_px * 0.88 / (fs * 0.58)))
    return "\n".join(textwrap.fill(line, per_line) for line in text.splitlines() if line.strip()) or text


def make_overlays(tmp, dims, new_dur, args, font, animated=False):
    """Writes small text files into tmp and returns drawtext/drawbox filters. Times are in the EDITED video."""
    W, H = dims
    unit = min(W, H)
    ov, made = [], []

    def text_filter(name, text, size, x, y, t0, t1, color="white"):
        (tmp / name).write_text(text, encoding="utf-8")
        return ("drawtext=fontfile=%s:textfile=%s:expansion=none:fontsize=%d:fontcolor=%s:"
                "borderw=%d:bordercolor=black@0.85:shadowx=2:shadowy=2:x=%s:y=%s:"
                "enable='between(t,%.2f,%.2f)':alpha='%s'"
                % ("font.ttf", name, size, color, max(2, size // 14), x, y, t0, t1, _alpha(t0, t1)))

    title = (args.title or "").strip()
    sub = (args.subtitle or "").strip()
    if title and new_dur >= 6:
        fs = max(18, int(unit * 0.075))
        t1 = min(4.5, new_dur - 1.5)
        ty = int(H * 0.12)
        ty_expr = ("'%d-40*(1-min(1,(t-0.40)/0.45))'" % ty) if animated else str(ty)
        ov.append(text_filter("title.txt", _wrap(title, W, fs), fs, "(w-text_w)/2", ty_expr, 0.4, t1))
        made.append("title")
        if sub:
            fs2 = max(14, int(fs * 0.6))
            sy = ty + int(fs * 1.4 * (_wrap(title, W, fs).count("\n") + 1)) + 6
            sy_expr = ("'%d-28*(1-min(1,(t-0.60)/0.45))'" % sy) if animated else str(sy)
            ov.append(text_filter("subtitle.txt", _wrap(sub, W, fs2), fs2, "(w-text_w)/2",
                                  sy_expr, 0.6, t1, "0xDDDDDD"))
    name = (args.name or "").strip()
    role = (args.role or "").strip()
    if name and new_dur >= 8:
        fs = max(16, int(unit * 0.055))
        lm = int(W * 0.06)
        y0 = int(H * 0.64)
        t0, t1 = 1.5, min(6.5, new_dur - 1.0)
        bar_h = int(fs * (2.4 if role else 1.4))
        ov.append("drawbox=x=%d:y=%d:w=%d:h=%d:color=0xFFB800@0.95:t=fill:enable='between(t,%.2f,%.2f)'"
                  % (lm, y0, max(6, fs // 6), bar_h, t0, t1))
        nx = lm + max(6, fs // 6) + int(fs * 0.5)
        nx_expr = ("'%d-120*(1-min(1,(t-%.2f)/0.45))'" % (nx, t0)) if animated else str(nx)
        ov.append(text_filter("name.txt", name, fs, nx_expr, y0 + int(fs * 0.05), t0, t1))
        if role:
            fs2 = max(12, int(fs * 0.62))
            rx_expr = ("'%d-120*(1-min(1,(t-%.2f)/0.45))'" % (nx, t0 + 0.2)) if animated else str(nx)
            ov.append(text_filter("role.txt", role, fs2, rx_expr,
                                  y0 + int(fs * 1.35), t0 + 0.2, t1, "0xDDDDDD"))
        made.append("name bar")
    end = (args.endcard or "").strip()
    if end and new_dur >= 12:
        t0, t1 = new_dur - 5.0, new_dur - 0.2
        fs = max(18, int(unit * 0.07))
        ov.append("drawbox=x=0:y=0:w=iw:h=ih:color=black@0.5:t=fill:enable='between(t,%.2f,%.2f)'" % (t0, t1))
        ov.append(text_filter("end.txt", _wrap(end.replace("|", "\n"), W, fs), fs, "(w-text_w)/2",
                              "(h-text_h)/2", t0, t1))
        made.append("end card")
    return ov, made


LOOKS = {
    "none": None,
    "cinematic": "eq=contrast=1.10:brightness=0.01:saturation=1.10,"
                 "colorbalance=rs=-0.05:gs=-0.01:bs=0.06:rm=0.01:rh=0.06:gh=0.02:bh=-0.06,"
                 "unsharp=3:3:0.35:3:3:0.0,vignette=PI/8",
    "blockbuster": "eq=contrast=1.14:saturation=1.16,"
                   "colorbalance=rs=-0.08:gs=-0.02:bs=0.10:rm=0.02:rh=0.09:gh=0.02:bh=-0.09,"
                   "unsharp=3:3:0.45:3:3:0.0,vignette=PI/7",
    "vibrant_pop": "eq=contrast=1.12:brightness=0.02:saturation=1.30:gamma=1.04,"
                   "unsharp=5:5:0.8:5:5:0.0",
    "golden_hour": "colorbalance=rs=0.05:gs=0.01:bs=-0.06:rm=0.08:gm=0.03:bm=-0.08:rh=0.09:gh=0.04:bh=-0.07,"
                   "eq=contrast=1.08:saturation=1.18,vignette=PI/8",
    "cyberpunk": "eq=contrast=1.16:saturation=1.35,"
                 "colorbalance=rs=0.04:gs=-0.05:bs=0.10:rm=0.05:bm=0.06:rh=-0.04:gh=0.03:bh=0.09,"
                 "unsharp=5:5:0.7:5:5:0.0",
    "matte_film": "curves=all='0/0.06 0.25/0.25 0.75/0.77 1/0.96',"
                  "eq=saturation=1.08:contrast=1.04,"
                  "colorbalance=rs=0.02:bs=0.03:rh=0.03:bh=-0.03",
    "vivid": "eq=contrast=1.10:brightness=0.02:saturation=1.32,unsharp=5:5:0.7:5:5:0.0",
    "hdr_clarity": "eq=contrast=1.15:saturation=1.20:gamma=1.03,unsharp=5:5:1.0:5:5:0.0",
    "moody_dark": "eq=contrast=1.20:brightness=-0.03:saturation=0.94:gamma=0.95,"
                  "colorbalance=rs=-0.03:bs=0.05:bh=-0.02,vignette=PI/6",
    "cool_crisp": "colorbalance=rs=-0.06:bs=0.07:rm=-0.08:bm=0.08:rh=-0.05:bh=0.06,"
                  "eq=contrast=1.08:saturation=1.10,unsharp=3:3:0.4:3:3:0.0",
    "warm": "colorbalance=rs=0.04:bs=-0.05:rm=0.07:gm=0.02:bm=-0.07:rh=0.07:gh=0.03:bh=-0.06,eq=contrast=1.05:saturation=1.12",
    "cool": "colorbalance=rs=-0.06:bs=0.06:rm=-0.085:bm=0.085:rh=-0.06:bh=0.06,eq=contrast=1.06:saturation=1.08",
    "bw": "hue=s=0,eq=contrast=1.18:brightness=-0.01,vignette=PI/8",
}
COLOR_FX_MODES = ("none", "cinema_glow", "bloom", "clarity")


def cut_points_edited(cuts, min_len=1.5, limit=120):
    """Moments in the EDITED video where a big cut happened (for the optional flash)."""
    pts, removed_before = [], 0.0
    for (s, e) in cuts:
        if e - s >= min_len:
            pts.append(s - removed_before)
        removed_before += (e - s)
    return [t for t in pts if t > 0.3][:limit]


def flash_expr(points, strength=0.28, width=0.10):
    if not points:
        return None
    terms = "+".join("max(0,1-abs(t-%.3f)/%.2f)" % (t, width) for t in points)
    return "min(0.45,%.2f*(%s))" % (strength, terms)


def plan_subscribe(new_dur, at=None):
    """(start, end) of the Subscribe button in the EDITED video, or None if it does not fit."""
    if at is not None:
        t0 = max(0.5, float(at))
        t1 = min(t0 + 5.0, new_dur - 0.5)
        return (t0, t1) if t1 - t0 >= 2.5 else None
    if new_dur < 20:
        return None
    t0 = max(7.5, new_dur / 2.0 - 2.5)    # about the middle, but clear of the title / name bar
    t1 = t0 + 5.0
    return (t0, t1) if t1 <= new_dur - 6.0 else None   # and clear of the end card


def make_subscribe(tmp, dims, window, text, font):
    """Prepares the animated button. Returns the numbers build_graph needs."""
    W, H = dims
    unit = min(W, H)
    bh = max(28, int(unit * 0.085))
    fs = max(12, int(bh * 0.48))
    bw = int(len(text) * fs * 0.72 + bh * 1.3)
    shutil.copyfile(font, tmp / "font_sub.ttf")
    (tmp / "subscribe.txt").write_text(text, encoding="utf-8")
    return {"w": bw, "h": bh, "fs": fs, "t0": window[0], "t1": window[1],
            "margin": int(W * 0.04), "y": int(H * 0.68)}


# --------------------------------------------------------------------------
# v6: 9:16 SHORTS, GAMING FX, MUSIC BEAT-SYNC & GREEN SCREEN / BG REMOVAL
# --------------------------------------------------------------------------
SHORTS_MODES = ("none", "blur", "crop", "face", "fit")
GAMING_MODES = ("none", "neon", "shake", "glitch", "punch", "combo")
RES_PRESETS = ("original", "720p", "1080p", "2k", "4k")
RES_SHORT_EDGE = {"original": None, "720p": 720, "1080p": 1080, "2k": 1440, "4k": 2160}
STEREO_3D_MODES = ("none", "anaglyph", "sbs")
ANIMATION_MODES = ("none", "ken_burns", "cinematic_pan", "bounce_pop", "letterbox_reveal", "cartoon_cel", "slide_intro")
AUTO_THEMES = {
    "auto": {
        "label": "Auto (Smart AI)",
        "summary": "Smart AI picks look, music, FX & motion for each clip automatically",
        "vibe": None,
        "look": "auto",
        "gaming_fx": "auto",
        "color_fx": "auto",
        "animation": "auto",
        "beat_sync_mode": "auto",
        "cut_flash_mode": "auto",
    },
    "gaming_action": {
        "label": "Gaming Action Montage",
        "summary": "Cyberpunk punch + Action combo FX, bounce motion, beat-sync & cut flash",
        "vibe": "action_gaming",
        "look": "cyberpunk",
        "gaming_fx": "combo",
        "color_fx": "cinema_glow",
        "animation": "bounce_pop",
        "beat_sync_mode": "on",
        "cut_flash_mode": "on",
    },
    "cinematic_doc": {
        "label": "Cinematic Documentary",
        "summary": "Teal & orange cinema grade, glow polish, smooth pan, clean audio",
        "vibe": "cinematic_broll",
        "look": "cinematic",
        "gaming_fx": "none",
        "color_fx": "cinema_glow",
        "animation": "cinematic_pan",
        "beat_sync_mode": "off",
        "cut_flash_mode": "off",
    },
    "youtube_vlog": {
        "label": "High-Energy YouTube Vlog",
        "summary": "Vibrant pop colour, bloom polish, slide intro, punch zoom & beat-sync",
        "vibe": "vlog_talking",
        "look": "vibrant_pop",
        "gaming_fx": "punch",
        "color_fx": "bloom",
        "animation": "slide_intro",
        "beat_sync_mode": "on",
        "cut_flash_mode": "off",
    },
    "clean_tutorial": {
        "label": "Clean Tutorial / Tech",
        "summary": "HDR clarity crispness, calm background music & gentle Ken Burns zoom",
        "vibe": "tutorial_calm",
        "look": "hdr_clarity",
        "gaming_fx": "none",
        "color_fx": "clarity",
        "animation": "ken_burns",
        "beat_sync_mode": "off",
        "cut_flash_mode": "off",
    },
    "anime_cartoon": {
        "label": "Anime / Cartoon Stylized",
        "summary": "Vivid cartoon cel shading, neon glow, bloom, beat-sync & flashes",
        "vibe": "action_gaming",
        "look": "vivid",
        "gaming_fx": "neon",
        "color_fx": "bloom",
        "animation": "cartoon_cel",
        "beat_sync_mode": "on",
        "cut_flash_mode": "on",
    },
    "dark_drama": {
        "label": "Moody Dark Drama",
        "summary": "Moody dark cinema grade, glow, letterbox reveal & dramatic pacing",
        "vibe": "dark_moody",
        "look": "moody_dark",
        "gaming_fx": "none",
        "color_fx": "cinema_glow",
        "animation": "letterbox_reveal",
        "beat_sync_mode": "off",
        "cut_flash_mode": "off",
    },
    "golden_lifestyle": {
        "label": "Golden Warm Lifestyle",
        "summary": "Golden hour warmth, soft bloom & smooth Ken Burns motion",
        "vibe": "cinematic_broll",
        "look": "golden_hour",
        "gaming_fx": "none",
        "color_fx": "bloom",
        "animation": "ken_burns",
        "beat_sync_mode": "auto",
        "cut_flash_mode": "off",
    },
}
SELFIE_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/"
                    "image_segmenter/selfie_segmenter/float16/latest/selfie_segmenter.tflite")


def build_animation_graph(in_pad, out_pad, mode, dims, duration=10.0, cut_points=None):
    """Returns list of filtergraph steps for an animation mode transforming in_pad -> out_pad."""
    W, H = dims
    dur = max(1.0, float(duration or 10.0))
    if not mode or mode == "none":
        return ["[%s]null[%s]" % (in_pad, out_pad)]
    if mode == "ken_burns":
        zexpr = "(1+0.08*min(1,t/%.2f))" % min(dur, 12.0)
        return [
            "[%s]scale=w='trunc(iw*%s/2)*2':h='trunc(ih*%s/2)*2':eval=frame:flags=bicubic,"
            "crop=%d:%d:x='(iw-ow)/2*(1+0.4*sin(t*0.35))':y='(ih-oh)/2*(1-0.3*cos(t*0.25))',setsar=1[%s]"
            % (in_pad, zexpr, zexpr, W, H, out_pad)
        ]
    if mode == "cinematic_pan":
        sw = (int(W * 1.08) // 2) * 2
        sh = (int(H * 1.08) // 2) * 2
        return [
            "[%s]scale=%d:%d:flags=bicubic,"
            "crop=%d:%d:x='(iw-ow)/2*(1+0.8*sin(t*0.7))':y='(ih-oh)/2',setsar=1[%s]"
            % (in_pad, sw, sh, W, H, out_pad)
        ]
    if mode == "bounce_pop":
        pts = [0.05] + [p for p in (cut_points or []) if p > 0.4][:40]
        if len(pts) == 1 and dur >= 4.0:
            pts += [round(t, 2) for t in [i * 3.5 for i in range(1, min(15, int(dur // 3.5)))]]
        pe = pulse_expr(pts, strength=0.09, width=0.22) or "0"
        zexpr = "(1+%s)" % pe
        return [
            "[%s]scale=w='trunc(iw*%s/2)*2':h='trunc(ih*%s/2)*2':eval=frame:flags=bicubic,"
            "crop=%d:%d,setsar=1[%s]" % (in_pad, zexpr, zexpr, W, H, out_pad)
        ]
    if mode == "cartoon_cel":
        return [
            "[%s]hqdn3d=6:4:8:6,bilateral=sigmaS=4:sigmaR=0.12,"
            "eq=saturation=1.42:contrast=1.16,unsharp=5:5:1.3:5:5:0.0,setsar=1[%s]" % (in_pad, out_pad)
        ]
    if mode == "letterbox_reveal":
        bar_h = max(16, (int(H * 0.11) // 2) * 2)
        return [
            "color=c=black:s=%dx%d:r=25:d=0.04,loop=loop=-1:size=1:start=0[an_lbt]" % (W, bar_h),
            "color=c=black:s=%dx%d:r=25:d=0.04,loop=loop=-1:size=1:start=0[an_lbb]" % (W, bar_h),
            "[%s][an_lbt]overlay=x=0:y='-h+h*min(1,t/0.75)':shortest=1[an_lb1]" % in_pad,
            "[an_lb1][an_lbb]overlay=x=0:y='H-h*min(1,t/0.75)':shortest=1,setsar=1[%s]" % out_pad,
        ]
    if mode == "slide_intro":
        return [
            "color=c=black:s=%dx%d:r=25:d=0.04,loop=loop=-1:size=1:start=0[an_curt]" % (W, H),
            "[%s][an_curt]overlay=x='W*pow(min(1,t/0.70),2)':y=0:enable='lt(t,0.72)':shortest=1,setsar=1[%s]" % (in_pad, out_pad),
        ]
    return ["[%s]null[%s]" % (in_pad, out_pad)]


def choose_smart_animation(profile):
    """Picks an ideal camera/motion animation style based on the detected video vibe."""
    vibe = profile["vibe"]
    if vibe in ("cinematic_broll", "dark_moody"):
        return "ken_burns", "smooth Ken Burns zoom & drift for cinematic footage"
    if vibe == "action_gaming":
        return "bounce_pop", "energetic bounce-pop on intro & cuts for high-action footage"
    if vibe == "vlog_talking":
        if profile["avg_motion"] < 0.008:
            return "cinematic_pan", "subtle camera pan to keep static talking-head dynamic"
        return "bounce_pop", "subtle bounce-pop at cuts for dynamic vlog"
    # tutorial_calm
    if not profile["has_face"] and profile["avg_motion"] < 0.005:
        return "none", "static screen tutorial -> no camera pan so UI edges stay uncropped"
    return "ken_burns", "gentle Ken Burns motion for spoken explainer"


def resolve_target_dims(src_dims, quality="original", shorts_mode="none"):
    """Computes even (W, H) target dimensions for 720p/1080p/2k/4k and 9:16 Shorts."""
    short_target = RES_SHORT_EDGE.get((quality or "original").lower())
    if shorts_mode and shorts_mode != "none":
        w = short_target or 1080
        h = ((int(round(w * 16.0 / 9.0))) // 2) * 2
        return (w, h)
    sw, sh = max(2, src_dims[0] or 1280), max(2, src_dims[1] or 720)
    if not short_target:
        return (sw // 2 * 2, sh // 2 * 2)
    cur_short = min(sw, sh)
    scale = float(short_target) / float(cur_short)
    nw = max(2, (int(round(sw * scale)) // 2) * 2)
    nh = max(2, (int(round(sh * scale)) // 2) * 2)
    return (nw, nh)


def build_3d_filter_graph(in_pad, out_pad, dims, mode="anaglyph"):
    """Creates stereoscopic 3D (depth-displaced anaglyph or half-width side-by-side) from 2D stream."""
    W, H = dims
    tail = (
        "stereo3d=sbsl:sbs2l,scale=%d:%d:flags=lanczos,format=yuv420p,setsar=1" % (W, H)
        if mode == "sbs"
        else "stereo3d=sbsl:arcd,format=yuv420p,setsar=1"
    )
    return [
        "[%s]format=yuv420p,split=4[d_sL][d_sR][d_map][d_ym]" % in_pad,
        "[d_map]scale=160:90,format=gray,gblur=sigma=3,"
        "geq=lum='128+clip((lum(X,Y)-110)*0.09+(Y/H-0.4)*14,-14,14)',"
        "scale=%d:%d:flags=bilinear[xmL]" % (W, H),
        "[xmL]split=2[xmLa][xmLb]",
        "[xmLb]negate[xmR]",
        "[d_ym]scale=160:90,format=gray,geq=lum='128',scale=%d:%d:flags=neighbor,split=2[ymL][ymR]" % (W, H),
        "[d_sL][xmLa][ymL]displace=edge=smear[eyeL]",
        "[d_sR][xmR][ymR]displace=edge=smear[eyeR]",
        "[eyeL][eyeR]hstack,%s[%s]" % (tail, out_pad),
    ]


def detect_face_presence(video, sample_step=0.75, max_samples=45):
    """Returns (has_face_bool, median_horizontal_center_0_to_1) via OpenCV Haar cascade."""
    try:
        import cv2
    except ImportError:
        return False, 0.5
    cascade_path = Path(getattr(getattr(cv2, "data", None), "haarcascades", "")) / "haarcascade_frontalface_default.xml"
    if not cascade_path.is_file():
        return False, 0.5
    face_cascade = cv2.CascadeClassifier(str(cascade_path))
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        return False, 0.5
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        step_frames = max(1, int(round(fps * sample_step)))
        if total_frames > 0 and total_frames // step_frames > max_samples:
            step_frames = max(1, total_frames // max_samples)
        centers = []
        sampled = 0
        idx = 0
        while sampled < max_samples:
            if total_frames > 0 and idx >= total_frames:
                break
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            sampled += 1
            h, w = frame.shape[:2]
            scale = min(1.0, 480.0 / max(1, w))
            small = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else frame
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(28, 28))
            if len(faces) > 0:
                x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
                centers.append((x + fw * 0.5) / max(1.0, small.shape[1]))
            idx += step_frames
        if not centers:
            return False, 0.5
        centers.sort()
        has_face = len(centers) >= max(2, sampled // 6)
        return has_face, max(0.0, min(1.0, float(centers[len(centers) // 2])))
    except Exception:
        return False, 0.5
    finally:
        cap.release()


def detect_face_x_ratio(video, sample_step=0.75, max_samples=45):
    """Best-effort normalized horizontal face center in [0.0, 1.0] via OpenCV Haar cascade."""
    return detect_face_presence(video, sample_step=sample_step, max_samples=max_samples)[1]


def shorts_filter_graph(in_pad, out_pad, mode, face_x=0.5, target_dims=(1080, 1920)):
    """Returns list of filtergraph chains transforming in_pad -> vertical target_dims out_pad."""
    TW, TH = target_dims
    if mode == "blur":
        return [
            "[%s]split=2[sh_bg][sh_fg]" % in_pad,
            "[sh_bg]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,boxblur=25:2[sh_bgb]" % (TW, TH, TW, TH),
            "[sh_fg]scale=%d:%d:force_original_aspect_ratio=decrease[sh_fgb]" % (TW, TH),
            "[sh_bgb][sh_fgb]overlay=(W-w)/2:(H-h)/2,setsar=1[%s]" % out_pad,
        ]
    if mode == "crop":
        return ["[%s]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,setsar=1[%s]"
                % (in_pad, TW, TH, TW, TH, out_pad)]
    if mode == "face":
        xr = max(0.0, min(1.0, float(face_x)))
        return ["[%s]scale=%d:%d:force_original_aspect_ratio=increase,"
                "crop=%d:%d:x='clip((iw-%d)*%.4f,0,iw-%d)':y='(ih-%d)/2',setsar=1[%s]"
                % (in_pad, TW, TH, TW, TH, TW, xr, TW, TH, out_pad)]
    if mode == "fit":
        return ["[%s]scale=%d:%d:force_original_aspect_ratio=decrease,"
                "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:black,setsar=1[%s]" % (in_pad, TW, TH, TW, TH, out_pad)]
    return ["[%s]null[%s]" % (in_pad, out_pad)]


def load_audio_pcm(path, sr=22050, max_sec=None):
    """Decode any audio/video file to mono float32 PCM via FFmpeg."""
    import numpy as np
    cmd = [find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path)]
    if max_sec:
        cmd += ["-t", "%.2f" % float(max_sec)]
    cmd += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    p = _run(cmd, capture_output=True)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("FFmpeg could not decode audio from %s" % path)
    return np.frombuffer(p.stdout, dtype=np.float32)


def detect_music_beats(music_path, max_dur=None, stride=2, limit=140):
    """Returns (bpm, beat_times_list). Uses librosa if installed; falls back to empty list."""
    try:
        import librosa
        import numpy as np
    except ImportError:
        return None, []
    try:
        sr = 22050
        cap_sec = min(45.0, float(max_dur) + 2.0) if max_dur else 45.0
        y = load_audio_pcm(music_path, sr=sr, max_sec=cap_sec)
        if y.size < sr:
            return None, []
        tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr, units="frames")
        bpm = float(np.atleast_1d(tempo)[0]) if tempo is not None else None
        times = [float(t) for t in librosa.frames_to_time(beat_frames, sr=sr)]
        if not times:
            return bpm, []
        period = (60.0 / bpm) if (bpm and bpm > 20) else 0.5
        base_len = float(len(y)) / sr
        expanded = list(times[::max(1, int(stride))])
        if max_dur and max_dur > base_len and base_len > period:
            k = 1
            while k * base_len < max_dur and len(expanded) < limit:
                for bt in times[::max(1, int(stride))]:
                    t_off = k * base_len + bt
                    if t_off < max_dur - 0.3:
                        expanded.append(t_off)
                k += 1
        elif max_dur:
            expanded = [t for t in expanded if t < max_dur - 0.2]
        return (round(bpm, 1) if bpm else None), expanded[:limit]
    except Exception:
        return None, []


def detect_action_peaks(video, duration, has_audio=True, min_gap=2.2, limit=60):
    """Finds high-action moments (loud audio bursts + high visual motion) for gaming highlight FX."""
    import numpy as np
    scores = {}
    if has_audio:
        try:
            sr = 8000
            y = load_audio_pcm(video, sr=sr)
            win = sr // 2  # 0.5 s windows
            n = len(y) // win
            if n >= 4:
                rms = np.sqrt(np.mean(y[:n * win].reshape(n, win) ** 2, axis=1))
                med = float(np.median(rms)) + 1e-6
                std = float(np.std(rms)) + 1e-6
                for i, val in enumerate(rms):
                    z = (float(val) - med) / std
                    if z > 1.35:
                        scores[round(i * 0.5, 1)] = scores.get(round(i * 0.5, 1), 0.0) + z
        except Exception:
            pass
    try:
        mot = motion_profile(video)
        if len(mot) >= 4:
            vals = np.array([m[1] for m in mot], dtype=np.float32)
            med = float(np.median(vals)) + 1e-6
            std = float(np.std(vals)) + 1e-6
            for t, v in mot:
                z = (float(v) - med) / std
                if z > 1.5:
                    k = round(t * 2.0) / 2.0
                    scores[k] = scores.get(k, 0.0) + z
    except Exception:
        pass
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    picked = []
    for t, _ in ranked:
        if t < 0.6 or t > max(0.8, duration - 0.6):
            continue
        if all(abs(t - p) >= min_gap for p in picked):
            picked.append(t)
        if len(picked) >= limit:
            break
    if not picked and duration >= 1.5:
        if duration < 4.0:
            picked.append(round(duration * 0.5, 2))
        else:
            step = max(2.5, duration / 8.0)
            t = 1.5
            while t < duration - 0.8 and len(picked) < 12:
                picked.append(round(t, 2))
                t += step
    return sorted(picked)


def pulse_expr(points, strength=0.04, width=0.18):
    """Smooth attack/decay zoom pulse centered just after each timestamp."""
    if not points:
        return None
    terms = "+".join("max(0,1-abs(t-%.3f)/%.2f)" % (t + width * 0.3, width) for t in points)
    return "min(%.3f,%.3f*(%s))" % (strength * 1.4, strength, terms)


def enable_windows_expr(points, width=0.22):
    if not points:
        return "0"
    return "+".join("between(t,%.3f,%.3f)" % (max(0.0, t - 0.04), t + width) for t in points)


def build_gaming_filters(mode, dims, peaks=None):
    """Returns list of FFmpeg video filters for gaming effects (applied at dims)."""
    if not mode or mode == "none":
        return []
    W, H = dims
    fx = []
    if mode in ("neon", "combo"):
        fx.append("eq=contrast=1.14:brightness=0.02:saturation=1.35")
        fx.append("unsharp=5:5:0.9:5:5:0.0")
        fx.append("vignette=PI/6")
    if mode == "shake":
        sw = (int(W * 1.06) // 2) * 2
        sh = (int(H * 1.06) // 2) * 2
        fx.append("scale=%d:%d,crop=%d:%d:x='(iw-ow)/2+(iw-ow)/2*sin(t*28)*cos(t*17)':"
                  "y='(ih-oh)/2+(ih-oh)/2*cos(t*23)*sin(t*13)'" % (sw, sh, W, H))
    if mode == "glitch":
        fx.append("rgbashift=rh=7:bh=-7:rv=2:bv=-2:enable='lt(mod(t,2.5),0.18)+lt(mod(t+0.7,4.0),0.12)'")
    if mode in ("punch", "combo") and peaks:
        fl = flash_expr(peaks, strength=0.26, width=0.12)
        if fl:
            fx.append("eq=brightness='%s':eval=frame" % fl)
        fx.append("rgbashift=rh=6:bh=-6:enable='%s'" % enable_windows_expr(peaks, 0.16))
    return fx


# --------------------------------------------------------------------------
# v6.2: SMART AI DIRECTOR (auto-selects look, music track, and visual FX)
# --------------------------------------------------------------------------
SFX_KEYWORDS = ("riser", "stinger", "sfx", "whoosh", "transition", "impact")


def probe_audio_duration(path):
    cmd = [find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", str(path)]
    p = _run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return float((p.stdout or "").strip())
    except ValueError:
        return 0.0


def analyze_music_track(path):
    """Fast read-only analysis of an audio track: duration, energy (rms), punchiness, and mood tags."""
    import numpy as np
    name_l = path.name.lower()
    dur = probe_audio_duration(path)
    is_sfx = any(k in name_l for k in SFX_KEYWORDS) or (0.0 < dur < 12.0)
    rms, punch = 0.08, 1.5
    if dur >= 8.0:
        try:
            start = min(8.0, max(0.0, dur * 0.2))
            cmd = [find_tool("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error",
                   "-ss", "%.1f" % start, "-t", "12", "-i", str(path),
                   "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
            p = _run(cmd, capture_output=True)
            if p.returncode == 0 and p.stdout:
                y = np.frombuffer(p.stdout, dtype=np.float32)
                if y.size >= 1600:
                    win = 800  # 50 ms
                    n = len(y) // win
                    env = np.sqrt(np.mean(y[:n * win].reshape(n, win) ** 2, axis=1))
                    rms = float(np.mean(env))
                    p90 = float(np.percentile(env, 90))
                    med = float(np.median(env)) + 1e-6
                    punch = p90 / med
        except Exception:
            pass
    return {"path": path, "name": name_l, "duration": dur, "rms": rms, "punch": punch, "is_sfx": is_sfx}


def profile_video_vibe(video, info, words, motion, pic_stats, has_face):
    """Classifies video style/mood from speech density, visual motion, brightness, saturation & face."""
    dur = max(1.0, float(info.get("duration") or 1.0))
    wps = len(words) / dur if words else 0.0
    has_speech = len(words) >= 8 or wps >= 0.35
    if motion:
        scores = sorted(m[1] for m in motion)
        avg_m = sum(scores) / len(scores)
        p90_m = scores[min(len(scores) - 1, int(len(scores) * 0.9))]
    else:
        avg_m, p90_m = 0.005, 0.01
    avg_y = pic_stats.get("avg", 120.0) if pic_stats else 120.0
    rng = pic_stats.get("range", 140.0) if pic_stats else 140.0
    sat = pic_stats.get("sat", 40.0) if pic_stats else 40.0
    u_avg = pic_stats.get("u_avg", 128.0) if pic_stats else 128.0
    v_avg = pic_stats.get("v_avg", 128.0) if pic_stats else 128.0

    if p90_m >= 0.04 or avg_m >= 0.016 or (not has_speech and avg_m >= 0.010):
        vibe = "action_gaming"
        reason = "high visual motion (avg %.3f, peak %.3f)" % (avg_m, p90_m)
    elif has_face and has_speech:
        vibe = "vlog_talking"
        reason = "detected speaker face + steady speech (%.1f words/s)" % wps
    elif has_speech:
        vibe = "tutorial_calm"
        reason = "steady speech (%.1f words/s) with calm screen/visuals" % wps
    elif avg_y < 85:
        vibe = "dark_moody"
        reason = "low-key lighting (brightness %.0f/255) & sparse speech" % avg_y
    else:
        vibe = "cinematic_broll"
        reason = "visual montage / sparse speech (avg motion %.3f)" % avg_m

    return {
        "vibe": vibe,
        "reason": reason,
        "wps": wps,
        "has_speech": has_speech,
        "has_face": has_face,
        "avg_motion": avg_m,
        "peak_motion": p90_m,
        "avg_y": avg_y,
        "range": rng,
        "sat": sat,
        "u_avg": u_avg,
        "v_avg": v_avg,
    }


def choose_smart_look(profile):
    """Picks the best colour look from LOOKS based on vibe, brightness, contrast, saturation & colour cast."""
    vibe = profile["vibe"]
    y = profile.get("avg_y", 120.0)
    rng = profile.get("range", 140.0)
    sat = profile.get("sat", 40.0)
    u_avg = profile.get("u_avg", 128.0)
    v_avg = profile.get("v_avg", 128.0)
    warm_cast = (v_avg - u_avg) > 4.0
    cool_cast = (u_avg - v_avg) > 4.0

    if vibe == "action_gaming":
        if sat > 72:
            return "cinematic", "already vibrant action colours (sat %.0f) -> balanced cinematic depth" % sat
        if y < 100 or cool_cast:
            return "cyberpunk", "dark/cool action vibe -> cyberpunk neon punch"
        return "vibrant_pop", "fast action video -> vibrant_pop for crisp contrast & pop"
    if vibe == "vlog_talking":
        if sat < 30 or rng < 95:
            return "vibrant_pop", "flat/muted talking-head footage -> vibrant_pop"
        if warm_cast:
            return "cinematic", "already warm footage -> cinematic teal & orange to keep skin balanced"
        if cool_cast or y > 138:
            return "golden_hour", "cool/bright talking-head footage -> warm golden_hour glow"
        return "cinematic", "balanced talking-head vlog -> cinematic teal & orange"
    if vibe == "tutorial_calm":
        if rng < 110 or sat < 32:
            return "hdr_clarity", "flat explainer/screen capture -> hdr_clarity for crisp readability"
        if not profile["has_face"] and profile["avg_motion"] < 0.005:
            return "hdr_clarity", "calm screen/explainer -> hdr_clarity"
        return "matte_film", "calm spoken video -> clean matte_film look"
    if vibe == "dark_moody":
        if rng >= 120:
            return "moody_dark", "high-contrast low-key footage -> moody_dark cinema grade"
        return "blockbuster", "low-key dark footage -> dramatic blockbuster grade"
    # cinematic_broll
    if sat < 28:
        return "vibrant_pop", "low-saturation B-roll -> vibrant_pop"
    if cool_cast:
        return "golden_hour", "cool-toned B-roll -> warm golden_hour balance"
    if warm_cast:
        return "blockbuster", "warm B-roll -> dramatic blockbuster teal & orange"
    if y > 135:
        return "golden_hour", "bright B-roll montage -> golden_hour"
    return "cinematic", "cinematic B-roll montage -> cinematic teal & orange"


def choose_smart_music(tracks, profile, target_dur):
    """Selects the most fitting background music track from 02_AUDIO_MUSIC."""
    if not tracks:
        return None, "no music files in 02_AUDIO_MUSIC"
    infos = [analyze_music_track(t) for t in tracks]
    full_tracks = [i for i in infos if not i["is_sfx"]]
    pool = full_tracks if (full_tracks and target_dur > 10.0) else infos

    vibe = profile["vibe"]
    vibe_kw = {
        "action_gaming": (["future", "bass", "cyberpunk", "stomp", "drums", "percussion", "epic", "gun", "rhythm"],
                          ["funny", "dreamy"]),
        "vlog_talking": (["vlog", "funny", "no-copyright-music", "upbeat", "happy"],
                         ["gun", "cyberpunk", "dramatic", "epic-drums"]),
        "tutorial_calm": (["dreamy", "no-copyright-music", "score", "calm", "soft"],
                          ["gun", "stomp", "epic-drums", "cyberpunk", "football"]),
        "cinematic_broll": (["cinematic", "dreamy", "dramatic", "epic", "score"],
                            ["funny", "gun"]),
        "dark_moody": (["cinematic", "dramatic", "cyberpunk", "dreamy", "score"],
                       ["funny", "vlog"]),
    }
    good_kw, bad_kw = vibe_kw.get(vibe, ([], []))

    def score_item(item):
        sc = 0.0
        nm = item["name"]
        dur = item["duration"]
        if dur >= max(20.0, target_dur * 0.7):
            sc += 3.0
        elif dur >= 15.0:
            sc += 1.5
        else:
            sc -= 4.0
        for kw in good_kw:
            if kw in nm:
                sc += 2.2
        for kw in bad_kw:
            if kw in nm:
                sc -= 2.5
        # Audio energy & rhythmic punch matching
        if vibe == "action_gaming":
            sc += min(3.0, item["punch"] * 1.1) + (1.5 if item["rms"] > 0.09 else 0.0)
        elif vibe == "tutorial_calm":
            sc += max(0.0, 2.5 - item["punch"]) + (1.2 if item["rms"] < 0.14 else -0.8)
        elif vibe == "vlog_talking":
            sc += (1.5 if 1.3 <= item["punch"] <= 2.4 else 0.4)
        elif vibe in ("cinematic_broll", "dark_moody"):
            sc += min(2.0, item["punch"] * 0.8)
        return sc

    best = max(pool, key=score_item)
    why = "%s (%.0fs, matched '%s' vibe)" % (best["path"].name, best["duration"], vibe)
    return best["path"], why


def choose_smart_visual_fx(profile, cuts, has_music, look_name="cinematic"):
    """Auto-decides gaming/visual FX, colour polish FX, beat-sync, and cut-flash for Auto Edit."""
    vibe = profile["vibe"]
    big_cuts = sum(1 for (s, e) in cuts if (e - s) >= 1.5)
    if vibe == "action_gaming":
        gaming_fx = "combo" if profile["peak_motion"] >= 0.05 else "punch"
        color_fx = "none"
        beat_sync = has_music
        cut_flash = big_cuts >= 1
        why = "%s FX on high-action peaks%s" % (gaming_fx, " + BPM beat-sync" if beat_sync else "")
    elif vibe in ("cinematic_broll", "dark_moody"):
        gaming_fx = "none"
        color_fx = "cinema_glow" if look_name != "none" else "none"
        beat_sync = has_music
        cut_flash = False
        why = "soft cinema glow%s" % (" + BPM beat-sync pulses" if beat_sync else "")
    elif vibe == "vlog_talking":
        gaming_fx = "none"
        color_fx = "cinema_glow" if look_name == "golden_hour" else "clarity"
        beat_sync = False
        cut_flash = big_cuts >= 2
        why = "%s polish for talking-head%s" % (color_fx, " + cut flashes at big jumps" if cut_flash else "")
    else:  # tutorial_calm
        gaming_fx = "none"
        color_fx = "clarity"
        beat_sync = False
        cut_flash = False
        why = "crisp clarity polish for tutorial presentation"
    return {
        "gaming_fx": gaming_fx,
        "color_fx": color_fx,
        "beat_sync": beat_sync,
        "cut_flash": cut_flash,
        "why": why,
    }


def find_or_fetch_selfie_model(studio=None):
    """Locates selfie_segmenter.tflite locally or downloads it once to the cache."""
    import urllib.request
    candidates = [Path(__file__).resolve().parent / "selfie_segmenter.tflite"]
    if studio:
        candidates.append(Path(studio) / FOLDERS["projects"] / "selfie_segmenter.tflite")
    cache_dir = Path.home() / ".cache" / "ai_video_studio"
    cache_path = cache_dir / "selfie_segmenter.tflite"
    candidates.append(cache_path)
    for c in candidates:
        if c.is_file() and c.stat().st_size > 10000:
            return c
    cache_dir.mkdir(parents=True, exist_ok=True)
    print("Downloading MediaPipe selfie segmentation model (once, ~250 KB)...")
    try:
        urllib.request.urlretrieve(SELFIE_MODEL_URL, str(cache_path))
        return cache_path
    except Exception as exc:
        if cache_path.exists():
            cache_path.unlink()
        raise RuntimeError(
            "Could not download selfie_segmenter.tflite (%s).\n"
            "Check your internet connection or place selfie_segmenter.tflite in 04_PROJECT_FILES." % exc
        )


def build_chromakey_cmd(ffmpeg, src, out, info, key_color="0x00FF00", similarity=0.18, blend=0.08,
                        bg_mode="blur", bg_path=None):
    """Builds an FFmpeg command for Green/Blue screen removal + background replacement."""
    W = (info["width"] or 1280) // 2 * 2
    H = (info["height"] or 720) // 2 * 2
    has_a = info.get("has_audio", False)
    despill_type = "blue" if key_color.lower() in ("blue", "0x0000ff") else "green"
    ck_hex = "0x0000FF" if despill_type == "blue" else "0x00FF00"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-stats", "-n", "-i", str(src)]
    fg = ("[0:v]scale=%d:%d,format=rgba,chromakey=%s:%.2f:%.2f,"
          "despill=type=%s[fg]" % (W, H, ck_hex, similarity, blend, despill_type))

    if bg_mode == "image" and bg_path:
        cmd += ["-loop", "1", "-i", str(bg_path)]
        bg = "[1:v]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,setsar=1[bg]" % (W, H, W, H)
    elif bg_mode == "video" and bg_path:
        cmd += ["-stream_loop", "-1", "-i", str(bg_path)]
        bg = "[1:v]scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,setsar=1[bg]" % (W, H, W, H)
    elif bg_mode == "white":
        bg = "color=c=0xFFFFFF:s=%dx%d[bg]" % (W, H)
    elif bg_mode == "black":
        bg = "color=c=0x11141B:s=%dx%d[bg]" % (W, H)
    else:  # blur original background behind keyed subject
        fg = ("[0:v]scale=%d:%d,split=2[src_bg][src_fg];"
              "[src_bg]boxblur=25:2[bg];"
              "[src_fg]format=rgba,chromakey=%s:%.2f:%.2f,despill=type=%s[fg]"
              % (W, H, ck_hex, similarity, blend, despill_type))
        bg = None

    parts = [p for p in (bg, fg, "[bg][fg]overlay=shortest=1:format=auto,format=yuv420p[vout]") if p]
    cmd += ["-filter_complex", ";".join(parts), "-map", "[vout]"]
    if has_a:
        cmd += ["-map", "0:a", "-c:a", "copy"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out)]
    return cmd


def ai_remove_background(src, out, bg_mode="blur", bg_path=None, studio=None, progress_cb=None):
    """AI person segmentation without a green screen using MediaPipe ImageSegmenter + OpenCV."""
    import cv2
    import numpy as np
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision as mp_vision

    info = probe(src)
    W = (info["width"] or 1280) // 2 * 2
    H = (info["height"] or 720) // 2 * 2
    fps = info["fps"] or 30.0
    model_path = find_or_fetch_selfie_model(studio)

    base_opts = mp_python.BaseOptions(model_asset_path=str(model_path))
    seg_opts = mp_vision.ImageSegmenterOptions(
        base_options=base_opts,
        running_mode=mp_vision.RunningMode.VIDEO,
        output_confidence_masks=True,
    )

    bg_static = None
    bg_cap = None
    if bg_mode == "image" and bg_path:
        img = cv2.imread(str(bg_path))
        if img is None:
            raise RuntimeError("Could not read background image: %s" % bg_path)
        bg_static = cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
    elif bg_mode == "video" and bg_path:
        bg_cap = cv2.VideoCapture(str(bg_path))
        if not bg_cap.isOpened():
            raise RuntimeError("Could not open background video: %s" % bg_path)
    elif bg_mode == "green":
        bg_static = np.full((H, W, 3), (0, 255, 0), dtype=np.uint8)
    elif bg_mode == "white":
        bg_static = np.full((H, W, 3), (255, 255, 255), dtype=np.uint8)
    elif bg_mode == "black":
        bg_static = np.full((H, W, 3), (27, 20, 17), dtype=np.uint8)

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError("OpenCV could not open video: %s" % src)

    ffmpeg = find_tool("ffmpeg")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "bgr24",
        "-s", "%dx%d" % (W, H), "-r", "%.4f" % fps, "-i", "-",
    ]
    if info["has_audio"]:
        cmd += ["-i", str(src), "-map", "0:v", "-map", "1:a", "-c:a", "copy"]
    else:
        cmd += ["-map", "0:v"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-threads", str(_safe_threads()),
            "-crf", "19", "-pix_fmt", "yuv420p", "-shortest", "-movflags", "+faststart", str(out)]

    proc = _popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    idx = 0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    try:
        with mp_vision.ImageSegmenter.create_from_options(seg_opts) as segmenter:
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if frame.shape[1] != W or frame.shape[0] != H:
                    frame = cv2.resize(frame, (W, H), interpolation=cv2.INTER_AREA)
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                ts_ms = int(round(idx * 1000.0 / fps))
                result = segmenter.segment_for_video(mp_img, ts_ms)
                masks = result.confidence_masks
                # index 0 or 1 depending on model; foreground person mask has shape (H, W)
                mask = masks[-1].numpy_view() if masks else np.ones((H, W), dtype=np.float32)
                if mask.ndim == 3:
                    mask = mask[:, :, 0]
                alpha = np.clip((mask - 0.35) / 0.35, 0.0, 1.0).astype(np.float32)
                alpha = cv2.GaussianBlur(alpha, (7, 7), 0)[:, :, None]

                if bg_cap is not None:
                    bok, bframe = bg_cap.read()
                    if not bok or bframe is None:
                        bg_cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        bok, bframe = bg_cap.read()
                    bg_frame = cv2.resize(bframe, (W, H)) if bok and bframe is not None else frame
                elif bg_static is not None:
                    bg_frame = bg_static
                else:
                    bg_frame = cv2.GaussianBlur(frame, (45, 45), 0)

                comp = (frame.astype(np.float32) * alpha + bg_frame.astype(np.float32) * (1.0 - alpha))
                proc.stdin.write(np.clip(comp, 0, 255).astype(np.uint8).tobytes())
                idx += 1
                if progress_cb and idx % 30 == 0:
                    progress_cb(idx, total)
        proc.stdin.close()
        out_log = proc.stdout.read().decode("utf-8", "replace")
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError("FFmpeg encoding failed:\n" + out_log[-400:])
    except Exception:
        if out.exists():
            out.unlink()
        raise
    finally:
        cap.release()
        if bg_cap is not None:
            bg_cap.release()


def build_graph(cuts, has_audio, burn_subs, music, denoise, music_vol,
                zooms=None, dims=None, new_dur=0.0, zoom_amount=0.06, gfx=None):
    expr = "+".join("between(t,%.3f,%.3f)" % (s, e) for s, e in cuts)
    parts = []
    parts.append("[0:v]%s[v0]" % ("select='not(%s)',setpts=N/FRAME_RATE/TB" % expr if cuts else "null"))
    vlast = "v0"
    gfx = gfx or {}

    shorts_cfg = gfx.get("shorts")
    if shorts_cfg and shorts_cfg[0] != "none":
        parts.extend(shorts_filter_graph(vlast, "vsh", shorts_cfg[0], shorts_cfg[1], dims or (1080, 1920)))
        vlast = "vsh"
    elif (gfx.get("scale_target") or gfx.get("scale_1080p")) and dims:
        parts.append("[%s]scale=%d:%d:flags=lanczos,setsar=1[vscale]" % (vlast, dims[0], dims[1]))
        vlast = "vscale"

    z_terms = []
    if zooms:
        z = "+".join("lte(%.3f,t)*lt(t,%.3f)*(t-%.3f)/%.3f" % (a, b, a, b - a) for a, b in zooms)
        z_terms.append("%.3f*(%s)" % (zoom_amount, z))
    if gfx.get("pulse_zoom"):
        z_terms.append("(%s)" % gfx["pulse_zoom"])
    if z_terms and dims:
        zexpr = "(1+%s)" % "+".join(z_terms)
        parts.append("[%s]scale=w='trunc(iw*%s/2)*2':h='trunc(ih*%s/2)*2':eval=frame:flags=bicubic,"
                     "crop=%d:%d[v1]" % (vlast, zexpr, zexpr, dims[0], dims[1]))
        vlast = "v1"

    fx = []
    if gfx.get("enhance"):
        fx.append(gfx["enhance"])
    if gfx.get("look"):
        fx.append(gfx["look"])
    if gfx.get("gaming_fx"):
        fx += gfx["gaming_fx"]
    if gfx.get("flash"):
        fx.append("eq=brightness='%s':eval=frame" % gfx["flash"])
    if gfx.get("fades") and new_dur > 3:
        fx.append("fade=t=in:st=0:d=0.4,fade=t=out:st=%.3f:d=0.6" % (new_dur - 0.6))
    fx += gfx.get("overlays", [])
    if fx:
        parts.append("[%s]%s[vfx]" % (vlast, ",".join(fx)))
        vlast = "vfx"
    cfx = gfx.get("color_fx")
    if cfx in ("cinema_glow", "bloom"):
        op = 0.18 if cfx == "cinema_glow" else 0.28
        parts.append("[%s]split=2[cfx0][cfx1]" % vlast)
        parts.append("[cfx1]gblur=sigma=12,eq=brightness=-0.10:contrast=1.25[cfx2]")
        parts.append("[cfx0][cfx2]blend=all_mode=screen:all_opacity=%.2f[vcfx]" % op)
        vlast = "vcfx"
    elif cfx == "clarity":
        parts.append("[%s]unsharp=5:5:0.55:5:5:0.0[vcfx]" % vlast)
        vlast = "vcfx"
    anim_mode = gfx.get("animation")
    if anim_mode and anim_mode != "none" and dims:
        parts.extend(build_animation_graph(vlast, "vanim", anim_mode, dims, new_dur, gfx.get("anim_cuts")))
        vlast = "vanim"
    if gfx.get("logo_idx") is not None and dims:
        parts.append("[%d:v]format=rgba,colorchannelmixer=aa=0.85,scale=-2:%d[lg]"
                     % (gfx["logo_idx"], max(16, int(min(dims) * 0.09))))
        parts.append("[%s][lg]overlay=x=W-w-%d:y=%d[vlogo]" % (vlast, int(dims[0] * 0.03), int(dims[1] * 0.03)))
        vlast = "vlogo"
    sb = gfx.get("subscribe")
    if sb:
        bw, bh = sb["w"], sb["h"]
        r = bh / 2.0
        alpha = ("if(lte(hypot(max(abs(X-%.1f)-%.1f,0),max(abs(Y-%.1f)-%.1f,0)),%.1f),255,0)"
                 % (bw / 2.0, bw / 2.0 - r, bh / 2.0, bh / 2.0 - r, r))
        parts.append("color=c=0xE62117:s=%dx%d:r=25:d=0.04,format=yuva444p,"
                     "geq=lum='lum(X,Y)':cb='cb(X,Y)':cr='cr(X,Y)':a='%s',"
                     "drawtext=fontfile=font_sub.ttf:textfile=subscribe.txt:expansion=none:fontsize=%d:"
                     "fontcolor=white:x=(w-text_w)/2:y=(h-text_h)/2,loop=loop=-1:size=1:start=0[btn]"
                     % (bw, bh, alpha, sb["fs"]))
        prog = "min(clip((t-%.2f)/0.5,0,1),clip((%.2f-t)/0.5,0,1))" % (sb["t0"], sb["t1"])
        parts.append("[%s][btn]overlay=x='W-(w+%d)*((%s)*(%s)*(3-2*(%s)))':y=%d:enable='between(t,%.2f,%.2f)'[vsub]"
                     % (vlast, sb["margin"], prog, prog, prog, sb["y"], sb["t0"], sb["t1"]))
        vlast = "vsub"
    stereo_mode = gfx.get("stereo_3d")
    if stereo_mode == "sbs":
        if burn_subs:
            style = CAPTION_STYLE_SHORTS if (shorts_cfg and shorts_cfg[0] != "none") else CAPTION_STYLE
            parts.append("[%s]subtitles=subs.srt:force_style='%s'[vpre3d]" % (vlast, style))
            vlast = "vpre3d"
        parts.extend(build_3d_filter_graph(vlast, "vout", dims, "sbs"))
    elif stereo_mode == "anaglyph":
        parts.extend(build_3d_filter_graph(vlast, "v3d", dims, "anaglyph"))
        vlast = "v3d"
        if burn_subs:
            style = CAPTION_STYLE_SHORTS if (shorts_cfg and shorts_cfg[0] != "none") else CAPTION_STYLE
            parts.append("[%s]subtitles=subs.srt:force_style='%s'[vout]" % (vlast, style))
        else:
            parts.append("[%s]null[vout]" % vlast)
    elif burn_subs:
        style = CAPTION_STYLE_SHORTS if (shorts_cfg and shorts_cfg[0] != "none") else CAPTION_STYLE
        parts.append("[%s]subtitles=subs.srt:force_style='%s'[vout]" % (vlast, style))
    else:
        parts.append("[%s]null[vout]" % vlast)
    if has_audio:
        chain = ["aselect='not(%s)',asetpts=N/SR/TB" % expr if cuts else "anull"]
        if denoise:
            chain.append("afftdn=nf=-30")
        chain += ["aresample=48000", "aformat=channel_layouts=stereo"]
        parts.append("[0:a]%s[a0]" % ",".join(chain))
        norm = "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"
        if gfx.get("fades") and new_dur > 3:
            norm += ",afade=t=in:st=0:d=0.3,afade=t=out:st=%.3f:d=0.6" % (new_dur - 0.6)
        if music:
            hi = min(0.6, music_vol * 3)
            env = "if(isnan(t),%s,%s+(%s-%s)*max(clip(1-(t-%.1f)/2,0,1),clip((t-%.3f)/2,0,1)))" % (
                music_vol, music_vol, hi, music_vol, MUSIC_INTRO, new_dur - MUSIC_OUTRO)
            parts.append("[a0]asplit=2[av][ac]")
            parts.append("[1:a]aresample=48000,aformat=channel_layouts=stereo,volume='%s':eval=frame,"
                         "afade=t=in:d=1.5,afade=t=out:st=%.3f:d=3[mu]" % (env, max(0.0, new_dur - 3)))
            parts.append("[mu][ac]sidechaincompress=threshold=0.04:ratio=10:attack=20:release=500[md]")
            parts.append("[av][md]amix=inputs=2:duration=first:normalize=0[mix]")
            parts.append("[mix]%s[aout]" % norm)
        else:
            parts.append("[a0]%s[aout]" % norm)
    return ";\n".join(parts)


def subtract_intervals(cuts, protect):
    """Remove from each cut any part that overlaps a protected interval (recognised speech)."""
    out = []
    for (a, b) in cuts:
        pieces = [(a, b)]
        for (ps, pe) in protect:
            nxt = []
            for (x, y) in pieces:
                if pe <= x or ps >= y:
                    nxt.append((x, y))
                else:
                    if ps > x:
                        nxt.append((x, ps))
                    if pe < y:
                        nxt.append((pe, y))
            pieces = nxt
        out += [(x, y) for (x, y) in pieces if y - x >= 0.3]
    return out


def save_report(studio, base, video, info, new_dur, removed, srt_path, music, zooms, args,
                reasons, maybe, out_path=None, note=None, extras=None):
    report = numbered_path(folder(studio, "plans", True), "report_" + base, ".txt")
    lines = ["AI VIDEO STUDIO - AUTO EDIT REPORT", "",
             "Original : %s (NOT modified)" % video,
             "Result   : %s" % (out_path if out_path else "NO VIDEO WAS MADE")]
    if note:
        lines.append("NOTE     : %s" % note)
    lines += ["Length   : %s -> %s (cuts total %.1f s)" % (fmt_ts(info["duration"]), fmt_ts(new_dur), removed),
              "Captions : %s" % (srt_path.name if srt_path else "none"),
              "Music    : %s" % (music.name if music else "none"),
              "Zoom-ins : %d sentences (slow zoom up to %d%%)" % (len(zooms), round(args.zoom_amount * 100)),
              "Noise reduction: %s | Loudness: YouTube level (-14 LUFS)" % ("off" if args.no_denoise else "on")]
    lines += [("Graphics: " if i == 0 else "          ") + n.strip() for i, n in enumerate(extras or [])] \
        or ["Graphics: none"]
    lines += ["", "CUTS %s (times are in the ORIGINAL video):" % ("MADE" if out_path else "PROPOSED - NOT APPLIED")]
    for (s, e, why) in sorted(reasons):
        lines.append("  %s - %s  %s" % (fmt_ts(s), fmt_ts(e), why))
    lines += ["", "POSSIBLY BORING - NOT REMOVED (please watch these parts of the ORIGINAL and decide):"]
    if maybe:
        for (s, e, why) in maybe:
            lines.append("  %s - %s  %s" % (fmt_ts(s), fmt_ts(e), why))
    else:
        lines.append("  none found")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def auto_one(video, studio, args):
    base = safe_name(video.stem)
    print("\n" + "=" * 60)
    print("AUTO EDIT: %s" % video.name)
    print("=" * 60)
    info = probe(video)
    print("length %s, %sx%s, audio: %s" % (fmt_ts(info["duration"]), info["width"], info["height"],
                                           "yes" if info["has_audio"] else "NO"))

    words, lang = [], None
    if not args.no_transcribe and info["has_audio"]:
        words, lang = transcribe_words(video, args.model, args.language)

    sil_cuts, fill_cuts, bor_cuts, maybe = [], [], [], []   # each item: (start, end, reason)
    if info["has_audio"]:
        print("\nFinding silences...")
        raw = []
        for (s, e) in detect_silences(video, args.silence_db, args.silence_min, info["duration"]):
            cs, ce = s + SILENCE_PAD, e - SILENCE_PAD
            if ce - cs >= 0.3:
                raw.append((cs, ce, "silence of %.1f s" % (e - s)))
        if words:   # recognised speech always wins over the silence detector (protects quiet voices)
            protect = [(ws - 0.15, we + 0.15) for (ws, we, _) in words]
            for (cs, ce, why) in raw:
                for (x, y) in subtract_intervals([(cs, ce)], protect):
                    full = abs(x - cs) < 0.01 and abs(y - ce) < 0.01
                    sil_cuts.append((x, y, why if full else "quiet pause between spoken words (%.1f s)" % (y - x)))
        else:
            sil_cuts = raw
        print("  %d silent parts to cut" % len(sil_cuts))
    if words and not args.no_fillers and (lang == "en" or args.language == "en"):
        for (ws, we, w) in words:
            if w.strip().lower().strip(".,!?;:-") in FILLERS_EN:
                fill_cuts.append((max(0.0, ws - 0.03), we + 0.03, "filler word '%s'" % w.strip()))
        print("  %d filler words to cut" % len(fill_cuts))

    motion = None
    if args.no_boring:
        pass
    elif not words:
        print("\nBoring-scene check skipped (it needs working speech recognition).")
    else:
        print("\nLooking for boring scenes (no speech + almost no movement)...")
        motion = motion_profile(video)
        obvious, maybe = find_boring(info["duration"], words, motion, args.boring_motion)
        bor_cuts = [(s, e, "BORING SCENE: " + why) for (s, e, why) in obvious]
        print("  %d obvious boring scenes found, %d possible ones marked for you" % (len(bor_cuts), len(maybe)))

    def total(items):
        return sum(e - s for s, e, _ in items)

    dur = info["duration"]
    print("\nPROPOSED CUTS: silence %.1f s | filler words %.1f s | boring scenes %.1f s  (video is %.1f s)"
          % (total(sil_cuts), total(fill_cuts), total(bor_cuts), dur))
    limit = dur * args.max_remove / 100.0
    note = None
    chosen = sil_cuts + fill_cuts + bor_cuts
    if bor_cuts and sum(e - s for s, e in merge_cuts([(a, b) for a, b, _ in chosen])) > limit:
        print("  [!] Too much is being cut (more than %d%%). The boring-scene cuts are NOT trusted, so they are only marked."
              % args.max_remove)
        maybe = sorted(maybe + bor_cuts)
        chosen = sil_cuts + fill_cuts
        note = "boring-scene cuts were not applied (too much of the video would be removed)"
    cuts = merge_cuts([(a, b) for a, b, _ in chosen])
    reasons = list(chosen)
    removed = sum(e - s for s, e in cuts)
    new_dur = dur - removed
    if removed > limit:
        print("\n[!] SKIPPED: the cuts would remove %.0f%% of this video (limit %d%%), which looks wrong."
              % (100 * removed / dur, args.max_remove))
        print("    Why: see the PROPOSED CUTS line above (silence / fillers / boring).")
        print("    To see exactly what it wanted to cut, open the report. To allow it anyway, use --max-remove %d."
              % min(100, int(100 * removed / dur) + 5))
        rep = save_report(studio, base, video, info, new_dur, removed, None, None, [], args, reasons, maybe,
                          None, "SKIPPED: cuts would remove %.0f%% of the video" % (100 * removed / dur))
        print("    Report saved: %s" % rep)
        return False
    print("\nRemoving %.1f s in %d cuts. New length about %s" % (removed, len(cuts), fmt_ts(new_dur)))

    remap = make_remapper(cuts)
    caps, srt_path = [], None
    if words and not args.no_captions:
        caps = build_captions(words, remap)
        if caps:
            srt_path = numbered_path(folder(studio, "subs", True), base + "_edited", ".srt")
            write_srt(caps, srt_path)
            print("Captions saved: %s (%d lines)" % (srt_path.name, len(caps)))

    zooms = []
    if words and not args.no_zoom:
        zooms = build_zooms(words, remap)
        print("Slow zoom-ins: %d sentences" % len(zooms))

    gfx_notes = []
    pic_stats = measure_picture(video)
    enhance_filter = None
    if not args.no_enhance:
        enhance_filter, why = decide_enhance(pic_stats)
        print("Picture check: %s" % why)
        gfx_notes.append("Picture : " + why)
    if not args.no_fades:
        gfx_notes.append("Fades   : gentle fade in at the start and fade out at the end")

    if motion is None:
        motion = motion_profile(video)
    has_face, detected_face_x = detect_face_presence(video)
    vibe_profile = profile_video_vibe(video, info, words, motion, pic_stats, has_face)
    theme_key = (getattr(args, "theme", "auto") or "auto").lower()
    theme_cfg = AUTO_THEMES.get(theme_key, AUTO_THEMES["auto"])
    if theme_key != "auto":
        vibe_profile = dict(vibe_profile)
        if theme_cfg.get("vibe"):
            vibe_profile["vibe"] = theme_cfg["vibe"]
        print("\nAuto Edit Theme: %s (%s)" % (theme_cfg["label"], theme_cfg["summary"]))
        gfx_notes.append("Theme   : %s (%s)" % (theme_cfg["label"], theme_cfg["summary"]))
    print("\nSmart AI Director: detected '%s' (%s)" % (vibe_profile["vibe"], vibe_profile["reason"]))
    gfx_notes.append("Director: %s (%s)" % (vibe_profile["vibe"], vibe_profile["reason"]))

    music = None
    if not args.no_music and info["has_audio"]:
        mdir = folder(studio, "audio")
        tracks = sorted(p for p in mdir.glob("*") if p.suffix.lower() in AUDIO_EXT) if mdir.is_dir() else []
        req_track = (getattr(args, "music_track", "auto") or "auto").strip()
        if req_track and req_track.lower() != "auto":
            cand = Path(req_track).expanduser()
            if not cand.is_file():
                cand = mdir / req_track
            if cand.is_file():
                music = cand
                print("Background music (selected): %s" % music.name)
            else:
                print("[!] Requested music '%s' not found -> auto-selecting best match." % req_track)
        if music is None:
            if tracks:
                music, m_why = choose_smart_music(tracks, vibe_profile, new_dur)
                print("Background music (auto): %s" % m_why)
                gfx_notes.append("MusicPick: " + m_why)
            else:
                print("No music file in 02_AUDIO_MUSIC -> no background music.")

    out_path = numbered_path(folder(studio, "final", True), base + "_auto", ".mp4")
    preset, crf = SPEEDS[args.speed]
    src_dims = ((info["width"] or 0) // 2 * 2, (info["height"] or 0) // 2 * 2)
    shorts_mode = getattr(args, "shorts_mode", "none") or "none"
    if getattr(args, "shorts", False) and shorts_mode == "none":
        shorts_mode = "blur"
    quality = (getattr(args, "quality", "original") or "original").lower()
    stereo_3d = (getattr(args, "stereo_3d", "none") or "none").lower()
    scale_target = False
    scale_1080p = False
    face_x = detected_face_x
    if shorts_mode != "none":
        dims = resolve_target_dims(src_dims, quality, shorts_mode)
        print("YouTube Shorts (9:16): %s -> %dx%d (%s)" % (shorts_mode, dims[0], dims[1], quality))
        gfx_notes.append("Shorts  : 9:16 (%s, %dx%d)" % (shorts_mode, dims[0], dims[1]))
    elif quality != "original":
        dims = resolve_target_dims(src_dims, quality, "none")
        scale_target = (dims != src_dims)
        print("Target resolution (%s): %dx%d -> %dx%d" % (quality.upper(), src_dims[0], src_dims[1], dims[0], dims[1]))
        gfx_notes.append("Quality : %s (%dx%d)" % (quality.upper(), dims[0], dims[1]))
    elif getattr(args, "max_1080p", False) and src_dims[1] > 1080:
        dims = ((int(round(src_dims[0] * 1080.0 / src_dims[1])) // 2) * 2, 1080)
        scale_1080p = True
        print("Resolution cap: %dx%d -> %dx%d (1080p)" % (src_dims[0], src_dims[1], dims[0], dims[1]))
        gfx_notes.append("Export  : capped to 1080p (%dx%d)" % dims)
    else:
        dims = src_dims

    if stereo_3d != "none":
        print("3D Mode: %s stereoscopic depth" % stereo_3d)
        gfx_notes.append("3D Mode : %s stereoscopic depth" % stereo_3d)

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        render_src = video
        bg_remove = getattr(args, "bg_remove", "none") or "none"
        bg_replace = getattr(args, "bg_replace", "blur") or "blur"
        if bg_remove != "none":
            bg_clean = tmp / "bg_clean.mp4"
            bg_mode = bg_replace if bg_replace in ("blur", "black", "white", "green") else "image"
            bg_path = None if bg_replace in ("blur", "black", "white", "green") else Path(bg_replace).expanduser()
            if bg_path and bg_path.suffix.lower() in VIDEO_EXT:
                bg_mode = "video"
            if bg_remove == "ai":
                print("AI background removal (MediaPipe)...")
                ai_remove_background(video, bg_clean, bg_mode=bg_mode, bg_path=bg_path, studio=studio)
            else:
                print("Chroma key (%s screen) removal..." % bg_remove)
                ck_cmd = build_chromakey_cmd(find_tool("ffmpeg"), video, bg_clean, info,
                                             key_color=bg_remove, bg_mode=bg_mode, bg_path=bg_path)
                if _run_stream(ck_cmd) != 0:
                    raise RuntimeError("Chroma key background removal failed.")
            render_src = bg_clean
            gfx_notes.append("BG      : %s removal -> %s" % (bg_remove, bg_replace))

        req_anim = getattr(args, "animation", "auto") or "auto"
        if req_anim == "auto" and theme_cfg.get("animation") != "auto":
            anim_mode, anim_why = theme_cfg["animation"], "theme '%s'" % theme_cfg["label"]
        elif req_anim == "auto":
            anim_mode, anim_why = choose_smart_animation(vibe_profile)
        else:
            anim_mode, anim_why = req_anim, "manual animation selection"

        gfx = {
            "enhance": enhance_filter,
            "fades": not args.no_fades,
            "overlays": [],
            "logo_idx": None,
            "shorts": (shorts_mode, face_x) if shorts_mode != "none" else None,
            "scale_1080p": scale_1080p,
            "scale_target": scale_target,
            "stereo_3d": stereo_3d if stereo_3d != "none" else None,
            "animation": anim_mode if anim_mode != "none" else None,
            "anim_cuts": cut_points_edited(cuts, min_len=0.8),
        }
        if anim_mode != "none":
            print("Animation%s: %s (%s)" % (" (auto)" if req_anim == "auto" else "", anim_mode, anim_why))
            gfx_notes.append("Animate : %s (%s)" % (anim_mode, anim_why))
        elif req_anim == "auto":
            print("Animation (auto): none (%s)" % anim_why)
            gfx_notes.append("Animate : none (%s)" % anim_why)

        texts = " ".join([args.title or "", args.subtitle or "", args.name or "", args.role or "", args.endcard or ""])
        if texts.strip():
            font = find_font(texts)
            if font is None or not has_filter("drawtext"):
                print("[!] Text graphics skipped: this FFmpeg cannot draw text, or no font was found.")
                gfx_notes.append("Text    : SKIPPED (FFmpeg cannot draw text or no font found)")
            else:
                shutil.copyfile(font, tmp / "font.ttf")        # short relative name avoids Windows path escaping
                gfx["overlays"], made = make_overlays(tmp, dims, new_dur, args, font,
                                                      animated=(anim_mode != "none"))
                if made:
                    print("Text graphics: %s" % ", ".join(made))
                    gfx_notes.append("Text    : " + ", ".join(made))
                else:
                    print("[!] Text graphics skipped: the video is too short for them.")
        logo = None
        if args.logo and Path(args.logo).expanduser().is_file():
            logo = Path(args.logo).expanduser()
        elif (studio / "04_PROJECT_FILES" / "logo.png").is_file():
            logo = studio / "04_PROJECT_FILES" / "logo.png"
        if logo:
            shutil.copyfile(logo, tmp / ("logo" + (logo.suffix.lower() or ".png")))
            gfx["logo_idx"] = 2 if music else 1
            print("Logo: %s" % logo.name)
            gfx_notes.append("Logo    : %s (top-right corner)" % logo.name)
        req_look = getattr(args, "look", "auto") or "auto"
        if req_look == "auto" and theme_cfg.get("look") != "auto":
            look_name, look_why = theme_cfg["look"], "theme '%s'" % theme_cfg["label"]
        elif req_look == "auto":
            look_name, look_why = choose_smart_look(vibe_profile)
            print("Colour look (auto): %s (%s)" % (look_name, look_why))
        else:
            look_name, look_why = req_look, "%s colour look" % req_look
        if look_name != "none" and LOOKS.get(look_name):
            gfx["look"] = LOOKS[look_name]
            gfx_notes.append("Look    : %s (%s)" % (look_name, look_why))

        smart_fx = choose_smart_visual_fx(vibe_profile, cuts, bool(music), look_name=look_name)
        req_cfx = getattr(args, "color_fx", "auto") or "auto"
        if req_cfx == "auto" and theme_cfg.get("color_fx") != "auto":
            color_fx = theme_cfg["color_fx"]
        else:
            color_fx = smart_fx["color_fx"] if req_cfx == "auto" else req_cfx
        if color_fx != "none":
            gfx["color_fx"] = color_fx
            print("Colour visual polish%s: %s" % (" (auto)" if req_cfx == "auto" else "", color_fx))
            gfx_notes.append("ColorFX : %s (%s)" % (color_fx, "auto" if req_cfx == "auto" else "manual"))
        bs_mode = getattr(args, "beat_sync_mode", "auto") or "auto"
        if bs_mode == "auto" and theme_cfg.get("beat_sync_mode") != "auto":
            bs_mode = theme_cfg["beat_sync_mode"]
        use_beat_sync = bool(getattr(args, "beat_sync", False) or bs_mode == "on"
                             or (bs_mode == "auto" and smart_fx["beat_sync"]))
        cf_mode = getattr(args, "cut_flash_mode", "auto") or "auto"
        if cf_mode == "auto" and theme_cfg.get("cut_flash_mode") != "auto":
            cf_mode = theme_cfg["cut_flash_mode"]
        use_cut_flash = bool(getattr(args, "cut_flash", False) or cf_mode == "on"
                             or (cf_mode == "auto" and smart_fx["cut_flash"]))

        pulse_terms = []
        if music and use_beat_sync:
            bpm, beats = detect_music_beats(music, max_dur=new_dur)
            if beats:
                pe = pulse_expr(beats, strength=0.035, width=0.16)
                if pe:
                    pulse_terms.append(pe)
                print("Music beat-sync: %.1f BPM (%d beat pulses)" % (bpm or 0.0, len(beats)))
                gfx_notes.append("BeatSync: %.1f BPM (%d beat pulses)" % (bpm or 0.0, len(beats)))
            else:
                print("Music beat-sync: could not detect beats (continuing with voice ducking).")

        req_gfx = getattr(args, "gaming_fx", "auto") or "auto"
        if req_gfx == "auto" and theme_cfg.get("gaming_fx") != "auto":
            gaming_mode = theme_cfg["gaming_fx"]
        else:
            gaming_mode = smart_fx["gaming_fx"] if req_gfx == "auto" else req_gfx
        if gaming_mode != "none":
            edited_peaks = []
            if gaming_mode in ("punch", "combo"):
                raw_peaks = detect_action_peaks(video, dur, info["has_audio"])
                edited_peaks = [rt for rt in (remap(t) for t in raw_peaks) if rt is not None and 0.3 < rt < new_dur - 0.3]
                pe = pulse_expr(edited_peaks, strength=0.10, width=0.22)
                if pe:
                    pulse_terms.append(pe)
            gfx["gaming_fx"] = build_gaming_filters(gaming_mode, dims, edited_peaks)
            print("Visual / Gaming FX%s: %s%s" % (
                " (auto)" if req_gfx == "auto" else "",
                gaming_mode,
                (" (%d action peaks)" % len(edited_peaks)) if edited_peaks else ""))
            gfx_notes.append("VisualFX: %s (%s)" % (gaming_mode, smart_fx["why"] if req_gfx == "auto" else "manual"))
        elif req_gfx == "auto":
            print("Visual / Gaming FX (auto): %s" % smart_fx["why"])
            gfx_notes.append("VisualFX: none (%s)" % smart_fx["why"])

        if pulse_terms:
            gfx["pulse_zoom"] = "+".join(pulse_terms)

        if use_cut_flash:
            pts = cut_points_edited(cuts)
            gfx["flash"] = flash_expr(pts)
            if pts:
                print("Flash at big cuts: %d" % len(pts))
                gfx_notes.append("Flashes : %d quick flashes at big cuts" % len(pts))
        if not args.no_subscribe:
            win = plan_subscribe(new_dur, args.subscribe_at)
            sub_text = (args.subscribe_text or "SUBSCRIBE").strip()
            if win is None:
                print("Subscribe button skipped: the video is too short for it (needs about 20 s or more).")
            else:
                sfont = find_font(sub_text)
                if sfont is None or not has_filter("drawtext"):
                    print("[!] Subscribe button skipped: this FFmpeg cannot draw text, or no font was found.")
                    gfx_notes.append("Subscribe: SKIPPED (FFmpeg cannot draw text or no font found)")
                else:
                    gfx["subscribe"] = make_subscribe(tmp, dims, win, sub_text, sfont)
                    print("Subscribe button: %s - %s" % (fmt_ts(win[0]).split(".")[0], fmt_ts(win[1]).split(".")[0]))
                    gfx_notes.append("Subscribe: '%s' button slides in at %s (edited video), 5 s"
                                     % (sub_text, fmt_ts(win[0]).split(".")[0]))
        graph = build_graph(cuts, info["has_audio"], bool(caps), music, not args.no_denoise,
                            args.music_volume, zooms, dims, new_dur, args.zoom_amount, gfx)
        (tmp / "graph.txt").write_text(graph, encoding="utf-8")
        if caps:
            shutil.copyfile(srt_path, tmp / "subs.srt")  # short relative name avoids Windows path escaping
        cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "warning", "-stats", "-n",
               "-i", str(render_src)]
        if music:
            cmd += ["-stream_loop", "-1", "-i", str(music)]
        if logo:
            cmd += ["-i", str(tmp / ("logo" + (logo.suffix.lower() or ".png")))]
        cmd += [filter_complex_flag(tmp), "graph.txt", "-map", "[vout]"]
        if info["has_audio"]:
            cmd += ["-map", "[aout]"]
        cmd += ["-t", "%.3f" % new_dur, "-c:v", "libx264", "-preset", preset, "-threads", str(_safe_threads()),
                "-crf", crf, "-pix_fmt", "yuv420p"]
        if info["has_audio"]:
            cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        cmd += ["-movflags", "+faststart", str(out_path)]
        print("\nRendering the final video (speed: %s). Please wait...\n" % args.speed)
        t0 = time.time()
        rc = _run_stream(cmd, cwd=str(tmp))
    if rc != 0:
        if out_path.exists():
            out_path.unlink()
        print("\n[!] FFmpeg failed for this video (message above). No video was created.")
        return False

    report = save_report(studio, base, video, info, new_dur, removed, srt_path, music, zooms, args,
                         reasons, maybe, out_path, note, gfx_notes)
    print("\nDONE in %.0f s" % (time.time() - t0))
    print("  Video  : %s" % out_path)
    print("  Report : %s" % report)
    if maybe:
        print("  %d possibly-boring parts are listed in the report for you to check." % len(maybe))
    return True


def cmd_auto(args, studio):
    originals = folder(studio, "originals")
    if args.video:
        v = Path(args.video).expanduser()
        if not v.is_file():
            v = originals / args.video
        if not v.is_file():
            die("Video not found: %s" % args.video)
        todo = [v.resolve()]
    else:
        todo = []
        done_names = [p.name for p in folder(studio, "final").glob("*_auto_*.mp4")] if folder(studio, "final").is_dir() else []
        for p in sorted(originals.glob("*")):
            if p.suffix.lower() in VIDEO_EXT and not any(n.startswith(safe_name(p.stem) + "_auto_") for n in done_names):
                todo.append(p.resolve())
        if not todo:
            print("\nNothing new to edit. Put a video in:\n  %s\n(videos that already have a *_auto_ result "
                  "in 07_FINAL_EXPORTS are skipped)" % originals)
            return
    print("\nVideos to edit: %d" % len(todo))
    ok = 0
    for v in todo:
        try:
            ok += 1 if auto_one(v, studio, args) else 0
        except SystemExit:
            raise
        except Exception as exc:  # keep going with the next video
            print("\n[!] Problem with %s: %s" % (v.name, exc))
    print("\nFINISHED: %d of %d videos edited. Results are in 07_FINAL_EXPORTS." % (ok, len(todo)))


def _resolve_video_arg(studio, video_arg):
    originals = folder(studio, "originals")
    if video_arg:
        v = Path(video_arg).expanduser()
        if not v.is_file():
            v = originals / video_arg
        if not v.is_file():
            die("Video not found: %s" % video_arg)
        return v.resolve()
    vids = [p for p in sorted(originals.glob("*")) if p.suffix.lower() in VIDEO_EXT]
    if not vids:
        die("No videos found in: %s" % originals)
    return choose(vids, "Videos in 01_ORIGINAL _VIDEOS:").resolve()


def cmd_shorts(args, studio):
    video = _resolve_video_arg(studio, args.video)
    info = probe(video)
    mode = args.mode
    face_x = detect_face_x_ratio(video) if mode == "face" else 0.5
    out_path = numbered_path(folder(studio, "final", True), safe_name(video.stem) + "_shorts_" + mode, ".mp4")
    graph = ";".join(shorts_filter_graph("0:v", "vout", mode, face_x))
    cmd = [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "warning", "-stats", "-n",
           "-i", str(video), "-filter_complex", graph, "-map", "[vout]"]
    if info["has_audio"]:
        cmd += ["-map", "0:a", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    if args.max_duration and info["duration"] > args.max_duration:
        cmd += ["-t", "%.3f" % args.max_duration]
    cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(out_path)]
    print("\nMaking 9:16 YouTube Short (%s)..." % mode)
    if _run_stream(cmd) != 0:
        if out_path.exists():
            out_path.unlink()
        die("FFmpeg failed while creating 9:16 Short.")
    print("DONE. Saved: %s" % out_path)


def cmd_bgremove(args, studio):
    video = _resolve_video_arg(studio, args.video)
    info = probe(video)
    bg_path = Path(args.background).expanduser() if args.background else None
    bg_mode = args.bg_mode
    if bg_path:
        if not bg_path.is_file():
            die("Background file not found: %s" % bg_path)
        bg_mode = "video" if bg_path.suffix.lower() in VIDEO_EXT else "image"
    out_path = numbered_path(folder(studio, "final", True), safe_name(video.stem) + "_bg_" + args.method, ".mp4")
    if args.method == "ai":
        print("\nRemoving background with AI (MediaPipe Selfie Segmenter)...")
        ai_remove_background(video, out_path, bg_mode=bg_mode, bg_path=bg_path, studio=studio)
    else:
        print("\nRemoving %s screen with FFmpeg chromakey..." % args.method)
        cmd = build_chromakey_cmd(find_tool("ffmpeg"), video, out_path, info,
                                  key_color=args.method, similarity=args.similarity, blend=args.blend,
                                  bg_mode=bg_mode, bg_path=bg_path)
        if _run_stream(cmd) != 0:
            if out_path.exists():
                out_path.unlink()
            die("FFmpeg failed during chroma key background removal.")
    print("DONE. Saved: %s" % out_path)


# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="AI Video Studio v6 - one-click auto edit, Shorts, Gaming FX & BG removal.")
    ap.add_argument("--studio", help="path to your 'AI VIDEO EDITING STUDIO' folder (auto-detected if omitted)")
    sub = ap.add_subparsers(dest="cmd")

    u = sub.add_parser("auto", help="ONE CLICK: fully edit every new video in 01_ORIGINAL _VIDEOS")
    u.add_argument("video", nargs="?", help="one video (default: all new videos in 01_ORIGINAL _VIDEOS)")
    u.add_argument("--no-transcribe", action="store_true", help="no speech recognition (no captions, no filler removal)")
    u.add_argument("--no-captions", action="store_true", help="do not burn captions into the video")
    u.add_argument("--no-fillers", action="store_true", help="do not remove um/uh")
    u.add_argument("--no-music", action="store_true", help="no background music")
    u.add_argument("--music-track", default="auto",
                   help="music track name from 02_AUDIO_MUSIC, or 'auto' to pick best match (default: auto)")
    u.add_argument("--beat-sync", action="store_true", help="force BPM beat-sync zoom pulses on")
    u.add_argument("--beat-sync-mode", choices=["auto", "on", "off"], default="auto",
                   help="music beat-sync mode: auto (default), on, or off")
    u.add_argument("--no-boring", action="store_true", help="do not look for boring scenes")
    u.add_argument("--theme", choices=list(AUTO_THEMES), default="auto",
                   help="auto-edit style theme preset: auto (default), or " + ", ".join(AUTO_THEMES))
    u.add_argument("--look", choices=["auto"] + list(LOOKS), default="auto",
                   help="colour look: auto (default), or " + ", ".join(LOOKS))
    u.add_argument("--color-fx", choices=["auto"] + list(COLOR_FX_MODES), default="auto",
                   help="colour visual polish: auto (default), none, cinema_glow, bloom, clarity")
    u.add_argument("--animation", choices=["auto"] + list(ANIMATION_MODES), default="auto",
                   help="animation effect: auto (default), none, ken_burns, cinematic_pan, bounce_pop, letterbox_reveal, cartoon_cel, slide_intro")
    u.add_argument("--shorts", action="store_true", help="convert output to 9:16 YouTube Shorts (1080x1920 blur)")
    u.add_argument("--shorts-mode", choices=list(SHORTS_MODES), default="none",
                   help="9:16 Shorts framing: none, blur, crop, face, fit")
    u.add_argument("--gaming-fx", choices=["auto"] + list(GAMING_MODES), default="auto",
                   help="visual/gaming FX: auto (default), none, neon, shake, glitch, punch, combo")
    u.add_argument("--bg-remove", choices=["none", "green", "blue", "ai"], default="none",
                   help="remove background before editing: none, green, blue, or ai")
    u.add_argument("--bg-replace", default="blur",
                   help="replacement background: blur, black, white, green, or image/video path")
    u.add_argument("--quality", choices=list(RES_PRESETS), default="original",
                   help="output resolution preset: original, 720p, 1080p, 2k, 4k")
    u.add_argument("--3d", dest="stereo_3d", choices=list(STEREO_3D_MODES), default="none",
                   help="convert to 3D video: none, anaglyph (red-cyan), or sbs (side-by-side)")
    u.add_argument("--max-1080p", action="store_true", help="cap landscape export resolution to 1080p")
    u.add_argument("--cut-flash", action="store_true", help="force quick flash at big cuts on")
    u.add_argument("--cut-flash-mode", choices=["auto", "on", "off"], default="auto",
                   help="flash at big cuts: auto (default), on, or off")
    u.add_argument("--no-subscribe", action="store_true", help="no Subscribe button in the middle")
    u.add_argument("--subscribe-text", default="SUBSCRIBE", help="text on the button (default SUBSCRIBE)")
    u.add_argument("--subscribe-at", type=float, default=None,
                   help="show the button at this second of the EDITED video (default: the middle)")
    u.add_argument("--no-enhance", action="store_true", help="do not fix a dark / flat picture")
    u.add_argument("--no-fades", action="store_true", help="no fade in / fade out")
    u.add_argument("--title", default="", help="title text shown in the first seconds")
    u.add_argument("--subtitle", default="", help="smaller line under the title")
    u.add_argument("--name", default="", help="name for the name bar (lower third)")
    u.add_argument("--role", default="", help="small line under the name (e.g. your channel)")
    u.add_argument("--endcard", default="", help="end card text; use | for a new line")
    u.add_argument("--logo", default="", help="logo picture (png). Or put logo.png in 04_PROJECT_FILES")
    u.add_argument("--max-remove", type=int, default=60,
                   help="safety limit: refuse to cut more than this percent of the video (default 60)")
    u.add_argument("--no-zoom", action="store_true", help="no automatic zoom-ins")
    u.add_argument("--zoom-amount", type=float, default=0.06, help="how far to zoom, 0.06 = 6%% (default)")
    u.add_argument("--boring-motion", type=float, default=0.002,
                   help="below this movement score a scene counts as 'still' (default 0.002)")
    u.add_argument("--no-denoise", action="store_true", help="no noise reduction")
    u.add_argument("--model", default="base", help="whisper model: tiny, base, small (default: base)")
    u.add_argument("--language", default=None, help="language code, e.g. en or ta (default: auto-detect)")
    u.add_argument("--silence-db", type=float, default=-35.0, help="silence threshold in dB (default -35)")
    u.add_argument("--silence-min", type=float, default=1.0, help="min silence length in seconds (default 1.0)")
    u.add_argument("--music-volume", type=float, default=0.15, help="music loudness 0-1 (default 0.15)")
    u.add_argument("--speed", choices=list(SPEEDS), default="balanced", help="fast / balanced / best quality")

    a = sub.add_parser("analyze", help="analyze a video and write a Pending plan + subtitles")
    a.add_argument("video", nargs="?", help="video file (or file name inside 01_ORIGINAL _VIDEOS)")
    a.add_argument("--no-transcribe", action="store_true", help="skip subtitles")
    a.add_argument("--no-scenes", action="store_true", help="skip scene-change detection (faster)")
    a.add_argument("--model", default="base", help="whisper model: tiny, base, small (default: base)")
    a.add_argument("--language", default=None, help="language code, e.g. en or ta (default: auto-detect)")
    a.add_argument("--silence-db", type=float, default=-35.0, help="silence threshold in dB (default -35)")
    a.add_argument("--silence-min", type=float, default=1.5, help="min silence length in seconds (default 1.5)")
    a.add_argument("--scene-threshold", type=float, default=0.35, help="scene change sensitivity 0-1 (default 0.35)")

    c = sub.add_parser("cut", help="apply only APPROVED cuts and save a NEW video")
    c.add_argument("plan", nargs="?", help="plan .csv (or file name inside 03_CLAUDE_PLANS)")
    c.add_argument("--final", action="store_true", help="best-quality YouTube export instead of a quick preview")
    c.add_argument("--max-1080p", action="store_true", help="cap final export height at 1080p")

    s = sub.add_parser("shorts", help="convert a video to 9:16 YouTube Shorts (1080x1920)")
    s.add_argument("video", nargs="?", help="video file (or file name inside 01_ORIGINAL _VIDEOS)")
    s.add_argument("--mode", choices=[m for m in SHORTS_MODES if m != "none"], default="blur",
                   help="blur (default), crop, face, or fit")
    s.add_argument("--max-duration", type=float, default=0.0, help="optional max length in seconds (e.g. 59)")

    b = sub.add_parser("bgremove", help="remove green/blue screen or AI-segment a person's background")
    b.add_argument("video", nargs="?", help="video file (or file name inside 01_ORIGINAL _VIDEOS)")
    b.add_argument("--method", choices=["green", "blue", "ai"], default="green",
                   help="green (chromakey), blue (chromakey), or ai (no green screen needed)")
    b.add_argument("--bg-mode", choices=["blur", "black", "white", "green"], default="blur",
                   help="replacement background when no --background file is given")
    b.add_argument("--background", default="", help="optional replacement image or video path")
    b.add_argument("--similarity", type=float, default=0.18, help="chroma key tolerance 0.01-0.5 (default 0.18)")
    b.add_argument("--blend", type=float, default=0.08, help="chroma key edge softness 0.0-0.3 (default 0.08)")

    sub.add_parser("doctor", help="check that everything is installed")

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return
    if args.cmd == "doctor":
        cmd_doctor(args, args.studio)
        return
    studio = find_studio(args.studio)
    print("Studio folder: %s" % studio)
    if args.cmd == "auto":
        cmd_auto(args, studio)
    elif args.cmd == "analyze":
        cmd_analyze(args, studio)
    elif args.cmd == "cut":
        cmd_cut(args, studio)
    elif args.cmd == "shorts":
        cmd_shorts(args, studio)
    elif args.cmd == "bgremove":
        cmd_bgremove(args, studio)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nCancelled.")
