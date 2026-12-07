#!/usr/bin/env python3
"""Upload one vertical-video project to YouTube as a Short.

Builds YouTube title/description/tags from the Reel project files, then
uploads with upload_yt.py (requests-based, proxy-safe).

Usage:
  upload_reel_to_yt.py <project_dir> [--thumb-title "LINE1|LINE2"]
      [--privacy public|unlisted|private] [--publish-at "2026-11-22T06:01:00+07:00"]
      [--force]

- video: output/final_ready.mp4, else final_small.mp4, final_sub.mp4, final.mp4
- title: --thumb-title converted to title case + " | <CHANNEL_NAME>"
  (e.g. "GUA KERING|DI DASAR LAUT?!" -> "Gua Kering di Dasar Laut?! | Science Channel");
  falls back to the pipeline topic from state.json.
- description: fb_caption.txt with #ReelsIndonesia swapped to #Shorts.
- tags: hashtags from fb_caption.txt + YT_BASE_TAGS (see .env.example).
- duplicate protection: upload_yt.py state file (upload_state.json).
- --publish-at: schedule the video (private + publishAt). If the given time is
  already past or less than 2 minutes away, falls back to uploading as public
  immediately (YouTube rejects a publishAt in the past).
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
# Python used to run upload_yt.py (defaults to the current interpreter).
PY = os.environ.get("YT_PYTHON") or sys.executable
UPLOAD_SCRIPT = os.path.join(HERE, "upload_yt.py")
TOKEN = os.environ.get("YOUTUBE_TOKEN_FILE") or os.path.join(HERE, "token.json")
STATE = os.path.join(HERE, "upload_state.json")

# Channel name shown as a title suffix (e.g. "My Title | Science Channel").
CHANNEL_NAME = (os.environ.get("CHANNEL_NAME") or "Science Channel").strip()

SMALL_WORDS = {"di", "dan", "yang", "ke", "dari", "untuk", "dengan", "atau",
               "adalah", "di", "pada", "dalam", "tanpa", "saat", "ketika"}


def title_case(text):
    words = text.split()
    out = []
    for i, w in enumerate(words):
        low = w.lower()
        # Keep ?! and other trailing punctuation attached.
        if i == 0 or low not in SMALL_WORDS:
            out.append(w.capitalize())
        else:
            out.append(low)
    return " ".join(out)


def thumb_title_to_yt(thumb_title):
    # "LINE1|LINE2" -> "Line1 Line2 | <CHANNEL_NAME>"
    base = thumb_title.replace("|", " ").strip()
    base = re.sub(r"\s+", " ", base)
    title = title_case(base)
    suffix = f" | {CHANNEL_NAME}"
    if len(title) + len(suffix) > 100:
        title = title[: 100 - len(suffix)].rstrip()
    return title + suffix


def topic_to_title(topic):
    # "Great Blue Hole, a giant blue hole off the coast of Belize"
    # -> "Great Blue Hole, A Giant Blue Hole Off The Coast Of Belize | <CHANNEL_NAME>"
    base = topic.strip().rstrip(".")
    title = title_case(base)
    suffix = f" | {CHANNEL_NAME}"
    if len(title) + len(suffix) > 100:
        title = title[: 100 - len(suffix)].rstrip()
    return title + suffix


def build_metadata(project_dir, thumb_title=None):
    state_path = os.path.join(project_dir, "state.json")
    topic = None
    if os.path.exists(state_path):
        try:
            topic = json.load(open(state_path, encoding="utf-8")).get("topic")
        except (OSError, json.JSONDecodeError):
            topic = None

    if thumb_title:
        title = thumb_title_to_yt(thumb_title)
    elif topic:
        title = topic_to_title(topic)
    else:
        title = f"{CHANNEL_NAME} | {CHANNEL_NAME}"

    caption_path = os.path.join(project_dir, "output", "fb_caption.txt")
    caption = ""
    if os.path.exists(caption_path):
        caption = open(caption_path, encoding="utf-8").read().strip()
    # YouTube-ify the caption: Reels hashtag -> Shorts.
    description = caption.replace("#ReelsIndonesia", "#Shorts")
    if "#Shorts" not in description:
        description = description.rstrip() + "\n\n#Shorts"

    hashtags = re.findall(r"#(\S+)", caption)
    tags = []
    for base in [t.strip() for t in
                 os.environ.get("YT_BASE_TAGS", "Science,ScienceChannel,Shorts").split(",")
                 if t.strip()]:
        if base.lower() not in [t.lower() for t in tags]:
            tags.append(base)
    for h in hashtags:
        h = h.strip(",.!?").replace("_", " ")
        # Skip FB-specific tags.
        if h.lower() in ("reelsindonesia",):
            continue
        if h and h.lower() not in [t.lower() for t in tags]:
            tags.append(h)
    if topic:
        # Short topic tag: text before the first comma, e.g. "Great Blue Hole".
        short = topic.split(",")[0].strip()
        short = re.sub(r"[^A-Za-z0-9 ]", "", short).strip()
        if short and len(short) <= 30 and short.lower() not in [
                x.lower() for x in tags]:
            tags.append(short)
    # YouTube tag limit: 500 chars total.
    total = 0
    final_tags = []
    for t in tags:
        if total + len(t) + 1 > 480:
            break
        final_tags.append(t)
        total += len(t) + 1

    return title, description, final_tags


def pick_video(project_dir):
    out = os.path.join(project_dir, "output")
    for name in ("final_ready.mp4", "final_small.mp4",
                 "final_sub.mp4", "final.mp4"):
        p = os.path.join(out, name)
        if os.path.isfile(p):
            return p
    return None


def main():
    if len(sys.argv) < 2:
        print("usage: upload_reel_to_yt.py <project_dir> "
              "[--thumb-title 'L1|L2'] [--privacy public] [--force]",
              file=sys.stderr)
        return 2
    project_dir = sys.argv[1]
    thumb_title = None
    privacy = "public"
    publish_at = None
    force = False
    i = 2
    while i < len(sys.argv):
        if sys.argv[i] == "--thumb-title" and i + 1 < len(sys.argv):
            thumb_title = sys.argv[i + 1]
            i += 2
        elif sys.argv[i] == "--privacy" and i + 1 < len(sys.argv):
            privacy = sys.argv[i + 1]
            i += 2
        elif sys.argv[i] == "--publish-at" and i + 1 < len(sys.argv):
            publish_at = sys.argv[i + 1]
            i += 2
        elif sys.argv[i] == "--force":
            force = True
            i += 1
        else:
            i += 1

    video = pick_video(project_dir)
    if not video:
        print(f"NO_VIDEO_IN={project_dir}", file=sys.stderr)
        return 2
    title, description, tags = build_metadata(project_dir, thumb_title)
    print(f"YT_TITLE={title}")
    print(f"YT_TAGS={', '.join(tags)}")
    print(f"YT_DESC_LEN={len(description)}")
    # Reel thumbnail (0.1s thumb.png) doubles as the YouTube thumbnail.
    thumb = os.path.join(project_dir, "thumb.png")
    if not os.path.isfile(thumb):
        thumb = None
    if thumb:
        print(f"YT_THUMBNAIL={thumb}")

    # Scheduled publish: private + publishAt. YouTube rejects a publishAt in
    # the past, so if the slot already passed (slow pipeline), fall back to
    # public immediately instead of failing.
    scheduled = False
    if publish_at:
        try:
            target = datetime.fromisoformat(publish_at)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if target > now + timedelta(minutes=2):
                privacy = "private"
                scheduled = True
                print(f"YT_SCHEDULED_FOR={publish_at}")
            else:
                print(f"YT_SCHEDULE_PASSED={publish_at} "
                      f"(now={now.isoformat()}) FALLBACK=public")
                privacy = "public"
        except ValueError:
            print(f"YT_SCHEDULE_INVALID={publish_at} FALLBACK=public")
            privacy = "public"

    cmd = [
        PY, UPLOAD_SCRIPT,
        "--video", video,
        "--title", title,
        "--description", description,
        "--tags", ", ".join(tags),
        "--privacy", privacy,
        "--token", TOKEN,
        "--state", STATE,
        "--key", os.path.basename(video) + "@" + os.path.basename(
            os.path.normpath(project_dir)),
    ]
    if scheduled:
        cmd += ["--publish-at", publish_at]
    if thumb:
        cmd += ["--thumbnail", thumb]
    if force:
        cmd.append("--force")
    result = subprocess.run(cmd)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
