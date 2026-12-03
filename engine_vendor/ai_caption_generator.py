# -*- coding: utf-8 -*-
"""
AI AUTOMATIC TITLE, DESCRIPTION & CAPTION GENERATOR
===================================================
Inspects the selected video (filename, project metadata, matching .srt subtitles,
or optional speech snippet via faster-whisper) and generates tailored, editable
content separately for YouTube, Instagram, and Facebook.
"""
import json
import os
import re
from pathlib import Path

from hashtag_generator import detect_topics, generate_platform_hashtags, has_tamil_content


def _read_srt_text(srt_path, max_chars=900):
    try:
        lines = []
        for raw in Path(srt_path).read_text(encoding="utf-8", errors="replace").splitlines():
            s = raw.strip()
            if not s or s.isdigit() or "-->" in s:
                continue
            lines.append(s)
        return " ".join(lines)[:max_chars]
    except Exception:
        return ""


def find_video_context(video_path, studio_dir=None, run_whisper=False):
    """Collects transcript/subtitle text and clean topic hints from the video."""
    vp = Path(video_path)
    stem_clean = re.sub(r"[_-]+", " ", vp.stem)
    stem_clean = re.sub(r"\b(auto|export|preview|shorts|blur|crop|final|\d{3,})\b", " ", stem_clean, flags=re.I)
    stem_clean = re.sub(r"\s+", " ", stem_clean).strip()

    transcript = ""
    # Check adjacent .srt first (animations & edited exports)
    adj_srt = vp.with_suffix(".srt")
    if adj_srt.is_file():
        transcript = _read_srt_text(adj_srt)
    elif studio_dir:
        subs_dir = Path(studio_dir) / "05_SUBTITLES"
        if subs_dir.is_dir():
            base_prefix = vp.stem.split("_auto")[0].split("_export")[0]
            matches = sorted(subs_dir.glob("%s*.srt" % base_prefix), key=lambda p: p.stat().st_mtime, reverse=True)
            if matches:
                transcript = _read_srt_text(matches[0])

    # Optional faster-whisper snippet if no .srt exists and requested
    if not transcript and run_whisper:
        try:
            import ai_video_studio as eng
            audio = eng.load_audio_16k(vp)[:16000 * 35]  # first 35s max
            model = eng.get_whisper_model("tiny")
            segs, _ = model.transcribe(audio, vad_filter=True)
            transcript = " ".join(s.text.strip() for s in segs)[:900]
        except Exception:
            pass

    is_animation = "ai_animations" in str(vp).lower() or "animation" in vp.stem.lower()
    return {
        "topic_hint": stem_clean or vp.stem,
        "transcript": transcript,
        "is_animation": is_animation,
    }


def _heuristic_captions(video_meta, ctx):
    topic_hint = ctx["topic_hint"]
    transcript = ctx["transcript"]
    combined = ("%s %s" % (topic_hint, transcript)).strip()
    topics = detect_topics(combined, is_animation=ctx["is_animation"])
    is_short = bool(video_meta.get("is_short"))
    is_tamil = has_tamil_content(combined)

    pretty_topic = topic_hint.title() if len(topic_hint) > 3 else "Creative Story"
    if "kids_animation" in topics or "fantasy" in topics:
        yt_title = "%s | 3D Animated Story%s" % (pretty_topic[:70], " #Shorts" if is_short else "")
        ig_cap = "%s ✨ A colourful animated adventure brought to life!" % pretty_topic
        fb_cap = "Watch this animated story: %s! Which scene was your favourite?" % pretty_topic
    elif "gaming" in topics:
        yt_title = "%s | Action Gaming Highlights%s" % (pretty_topic[:68], " #Shorts" if is_short else "")
        ig_cap = "%s 🎮 High-energy gaming moments!" % pretty_topic
        fb_cap = "%s — Check out these gaming highlights! Drop your thoughts below." % pretty_topic
    elif "tutorial" in topics:
        yt_title = "%s | Step-by-Step Guide%s" % (pretty_topic[:70], " #Shorts" if is_short else "")
        ig_cap = "%s 💡 Quick visual breakdown!" % pretty_topic
        fb_cap = "Learn %s in this clear walkthrough. Save and share if helpful!" % pretty_topic
    else:
        yt_title = "%s%s" % (pretty_topic[:88], " #Shorts" if is_short else "")
        ig_cap = "%s 🎬 Made with AI Video Editing Studio" % pretty_topic
        fb_cap = "New video: %s! Let us know what you think in the comments." % pretty_topic

    summary = transcript[:260] + ("..." if len(transcript) > 260 else "") if transcript else (
        "Watch %s in %s quality." % (pretty_topic, video_meta.get("resolution_label", "HD"))
    )

    tags_map = generate_platform_hashtags(combined, is_short=is_short, is_animation=ctx["is_animation"])
    kw = [t.lstrip("#") for t in tags_map["YouTube"]] + [w for w in topic_hint.split() if len(w) > 2][:6]
    if is_tamil and "Tamil" not in kw:
        kw.append("Tamil")

    yt_desc = "%s\n\n%s\n\n%s" % (
        yt_title.replace(" #Shorts", ""),
        summary,
        " ".join(tags_map["YouTube"]),
    )
    ig_desc = "%s\n\n%s" % (summary, " ".join(tags_map["Instagram"]))
    fb_desc = "%s\n\n%s\n\n%s" % (summary, "Tell us your favourite moment below!", " ".join(tags_map["Facebook"]))

    return {
        "youtube": {
            "title": yt_title[:100],
            "description": yt_desc.strip(),
            "hashtags": " ".join(tags_map["YouTube"]),
            "keywords": ", ".join(dict.fromkeys(kw)),
            "tags": list(dict.fromkeys(kw)),
        },
        "instagram": {
            "caption": ("%s\n\n%s" % (ig_cap, ig_desc)).strip(),
            "short_description": summary,
            "hashtags": " ".join(tags_map["Instagram"]),
            "keywords": ", ".join(dict.fromkeys(kw)),
        },
        "facebook": {
            "caption": fb_cap,
            "description": fb_desc.strip(),
            "engagement_text": "Which part did you enjoy most? Share your thoughts in the comments!",
            "hashtags": " ".join(tags_map["Facebook"]),
        },
        "generator": "local-topic-analyzer",
    }


def generate_social_content(video_path, video_meta, studio_dir=None, api_key="", run_whisper=False):
    """
    Analyzes the video and generates distinct, editable YouTube, Instagram,
    and Facebook titles, descriptions, captions, keywords, and hashtags.
    Uses Gemini (`gemini-4-hydrogen`) or Hugging Face when available, else local analyzer.
    """
    ctx = find_video_context(video_path, studio_dir=studio_dir, run_whisper=run_whisper)
    fallback = _heuristic_captions(video_meta, ctx)
    combined = ("%s %s" % (ctx["topic_hint"], ctx["transcript"])).strip()
    is_short = bool(video_meta.get("is_short"))

    sys_inst = (
        "You are a professional social media content strategist. Given a video's topic, transcript, "
        "duration, and aspect ratio, generate a JSON object with keys 'youtube', 'instagram', 'facebook'. "
        "Each platform must have DIFFERENT tailored copy (never identical across platforms) and must NOT "
        "promise guaranteed viral/trending performance. "
        "Schema: "
        "{'youtube': {'title': str<=95, 'description': str, 'keywords': [str], 'hashtags': [str<=5]}, "
        "'instagram': {'caption': str, 'short_description': str, 'keywords': [str], 'hashtags': [str<=9]}, "
        "'facebook': {'caption': str, 'description': str, 'engagement_text': str, 'hashtags': [str<=5]}}."
        "Output ONLY valid JSON."
    )
    user_msg = (
        "Topic hint: %s\nTranscript/Subtitles: %s\nDuration: %.1fs\nAspect: %s\nIs Short/Reel: %s\nAnimation: %s"
        % (
            ctx["topic_hint"],
            ctx["transcript"] or "(none)",
            float(video_meta.get("duration") or 0),
            video_meta.get("aspect_label", "16:9"),
            is_short,
            ctx["is_animation"],
        )
    )

    parsed = None
    gkey = (api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if gkey:
        try:
            from google import genai
            client = genai.Client(api_key=gkey)
            inter = client.interactions.create(model="gemini-4-hydrogen", system_instruction=sys_inst, input=user_msg)
            m = re.search(r"\{.*\}", (inter.output_text or ""), re.S)
            if m:
                parsed = json.loads(m.group(0))
        except Exception:
            parsed = None

    if not parsed:
        hftok = (os.environ.get("HF_TOKEN") or "").strip()
        if hftok and len(hftok) > 15:
            try:
                import requests
                r = requests.post(
                    "https://router.huggingface.co/v1/chat/completions",
                    headers={"Authorization": "Bearer %s" % hftok, "Content-Type": "application/json"},
                    json={
                        "model": "Qwen/Qwen2.5-7B-Instruct",
                        "messages": [{"role": "system", "content": sys_inst}, {"role": "user", "content": user_msg}],
                        "max_tokens": 900,
                    },
                    timeout=20,
                )
                if r.status_code == 200:
                    m = re.search(r"\{.*\}", r.json()["choices"][0]["message"]["content"], re.S)
                    if m:
                        parsed = json.loads(m.group(0))
            except Exception:
                parsed = None

    if not parsed or not isinstance(parsed.get("youtube"), dict):
        return fallback

    yt = parsed.get("youtube", {})
    ig = parsed.get("instagram", {})
    fb = parsed.get("facebook", {})

    tags_map = generate_platform_hashtags(
        combined, is_short=is_short, is_animation=ctx["is_animation"],
        extra_ai_tags=yt.get("hashtags") if isinstance(yt.get("hashtags"), list) else None,
    )
    yt_kw = yt.get("keywords") or fallback["youtube"]["tags"]
    if isinstance(yt_kw, list):
        yt_kw_str = ", ".join(str(x) for x in yt_kw)
        yt_tags = [str(x) for x in yt_kw]
    else:
        yt_kw_str = str(yt_kw)
        yt_tags = [x.strip() for x in yt_kw_str.split(",") if x.strip()]

    ig_tags = ig.get("hashtags") if isinstance(ig.get("hashtags"), list) else tags_map["Instagram"]
    fb_tags = fb.get("hashtags") if isinstance(fb.get("hashtags"), list) else tags_map["Facebook"]
    ig_tags_str = " ".join("#" + str(t).lstrip("#") for t in ig_tags[:9])
    fb_tags_str = " ".join("#" + str(t).lstrip("#") for t in fb_tags[:5])
    yt_tags_str = " ".join("#" + str(t).lstrip("#") for t in (yt.get("hashtags") or tags_map["YouTube"])[:5])

    return {
        "youtube": {
            "title": str(yt.get("title") or fallback["youtube"]["title"])[:100],
            "description": str(yt.get("description") or fallback["youtube"]["description"]),
            "hashtags": yt_tags_str or fallback["youtube"]["hashtags"],
            "keywords": yt_kw_str,
            "tags": yt_tags,
        },
        "instagram": {
            "caption": str(ig.get("caption") or fallback["instagram"]["caption"]),
            "short_description": str(ig.get("short_description") or fallback["instagram"]["short_description"]),
            "hashtags": ig_tags_str or fallback["instagram"]["hashtags"],
            "keywords": ", ".join(ig.get("keywords", [])) if isinstance(ig.get("keywords"), list) else str(ig.get("keywords") or fallback["instagram"]["keywords"]),
        },
        "facebook": {
            "caption": str(fb.get("caption") or fallback["facebook"]["caption"]),
            "description": str(fb.get("description") or fallback["facebook"]["description"]),
            "engagement_text": str(fb.get("engagement_text") or fallback["facebook"]["engagement_text"]),
            "hashtags": fb_tags_str or fallback["facebook"]["hashtags"],
        },
        "generator": "ai-cloud",
    }
