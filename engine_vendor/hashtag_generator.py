# -*- coding: utf-8 -*-
"""
AUTOMATIC HASHTAG GENERATOR
===========================
Generates concise, topic-relevant, non-spammy hashtags tailored separately
for YouTube, Instagram, and Facebook based on actual video content.
"""
import re

TOPIC_HASHTAGS = {
    "gaming": [
        "#Gaming", "#Gameplay", "#Gamer", "#GamingCommunity",
        "#PCGaming", "#ActionGaming", "#GamingHighlights",
    ],
    "kids_animation": [
        "#KidsAnimation", "#CartoonStories", "#3DAnimation",
        "#BedtimeStories", "#KidsStories", "#AnimatedStory", "#FamilyFriendly",
    ],
    "animation": [
        "#3DAnimation", "#Animation", "#AnimatedShort",
        "#DigitalArt", "#CartoonAnimation", "#Storytelling",
    ],
    "fantasy": [
        "#FantasyStory", "#MagicWorld", "#DragonStory",
        "#FantasyAnimation", "#AnimatedAdventure",
    ],
    "tutorial": [
        "#Tutorial", "#HowTo", "#Learning", "#EducationalVideo", "#TechTips",
    ],
    "vlog": [
        "#Vlog", "#DailyVlog", "#CreatorLife", "#VideoCreation",
    ],
    "general": [
        "#VideoCreation", "#ShortFilm", "#Entertainment", "#CreativeVideo",
    ],
}


def detect_topics(text, is_animation=False):
    """Detects relevant content topics from transcript/title/filename text."""
    t = (text or "").lower()
    topics = []
    if any(w in t for w in ("game", "gaming", "gameplay", "ps2", "ps5", "fps", "kill", "boss", "arena", "cyber")):
        topics.append("gaming")
    if any(w in t for w in ("dragon", "magic", "wizard", "fairy", "fantasy", "castle", "enchanted")):
        topics.append("fantasy")
    if is_animation or any(w in t for w in ("cartoon", "animation", "animated", "anime", "3d", "pixar", "story")):
        if any(w in t for w in ("kid", "boy", "girl", "child", "bedtime", "animal", "fox", "owl")):
            topics.append("kids_animation")
        else:
            topics.append("animation")
    if any(w in t for w in ("learn", "tutorial", "explain", "how to", "lesson", "science", "space", "planets")):
        topics.append("tutorial")
    if any(w in t for w in ("vlog", "day in", "travel", "journey")):
        topics.append("vlog")
    if not topics:
        topics.append("general")
    return topics


def has_tamil_content(text):
    if not text:
        return False
    if any("\u0B80" <= ch <= "\u0BFF" for ch in text):
        return True
    return "tamil" in text.lower()


def _dedupe_tags(seq, max_count):
    out, seen = [], set()
    for tag in seq:
        clean = "#" + re.sub(r"[^A-Za-z0-9_\u0B80-\u0BFF]", "", str(tag).lstrip("#"))
        if len(clean) < 3:
            continue
        low = clean.lower()
        if low not in seen:
            seen.add(low)
            out.append(clean)
        if len(out) >= max_count:
            break
    return out


def generate_platform_hashtags(topic_text, is_short=False, is_animation=False, extra_ai_tags=None):
    """
    Returns separate curated hashtag lists for YouTube, Instagram, and Facebook:
      {"YouTube": [...], "Instagram": [...], "Facebook": [...]}
    Avoids excessive or misleading hashtags.
    """
    topics = detect_topics(topic_text, is_animation=is_animation)
    is_tamil = has_tamil_content(topic_text)

    # Interleave tags across detected topics so secondary topics aren't crowded out
    topic_lists = [TOPIC_HASHTAGS.get(tp, []) for tp in topics]
    base = []
    max_len = max((len(lst) for lst in topic_lists), default=0)
    for idx in range(max_len):
        for lst in topic_lists:
            if idx < len(lst):
                base.append(lst[idx])
    if is_tamil:
        if "gaming" in topics:
            base.insert(1, "#TamilGaming")
        elif "kids_animation" in topics:
            base.insert(1, "#TamilKids")
        else:
            base.insert(1, "#TamilVideo")
    if extra_ai_tags:
        base = list(extra_ai_tags) + base

    yt_pool = (["#Shorts"] if is_short else []) + base
    ig_pool = (["#Reels", "#InstagramReels"] if is_short else ["#Reels"]) + base
    fb_pool = (["#FacebookReels"] if is_short else []) + base + ["#FacebookVideo"]

    return {
        "YouTube": _dedupe_tags(yt_pool, 5),
        "Instagram": _dedupe_tags(ig_pool, 9),
        "Facebook": _dedupe_tags(fb_pool, 5),
    }
