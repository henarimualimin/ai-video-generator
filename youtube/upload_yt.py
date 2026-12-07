#!/usr/bin/env python3
"""YouTube Shorts uploader (requests-based).

Uses google.auth AuthorizedSession (requests) instead of googleapiclient/
httplib2, because httplib2 cannot do TLS through some egress proxies
(SSL WRONG_VERSION_NUMBER). requests honours the proxy env vars.

Usage:
  python upload_yt.py --video FILE --title "..." --description "..."
      --tags "a,b,c" [--privacy private|unlisted|public]
      [--publish-at "2026-11-22T06:01:00+07:00"] [--category 28]
      [--token token.json] [--state upload_state.json]

Exit 0 on success, prints YOUTUBE_VIDEO_ID / YOUTUBE_URL.
State file records uploads for duplicate protection (same shape as the
old app.py upload_state.json).
"""
import argparse
import json
import os
import subprocess
import sys
import time

import requests
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import AuthorizedSession

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
API_BASE = "https://youtube.googleapis.com/youtube/v3"
UPLOAD_BASE = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK = 8 * 1024 * 1024


def get_session(token_file):
    creds = Credentials.from_authorized_user_file(token_file, SCOPES)
    return AuthorizedSession(creds)


def load_state(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def resumable_upload(sess, video_path, metadata):
    size = os.path.getsize(video_path)
    headers = {
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(size),
    }
    r = sess.post(
        UPLOAD_BASE,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers=headers,
        json=metadata,
        timeout=180,
    )
    if r.status_code != 200:
        raise RuntimeError(f"UPLOAD_INIT_FAILED http_{r.status_code}: {r.text[:300]}")
    upload_url = r.headers.get("Location")
    if not upload_url:
        raise RuntimeError("UPLOAD_INIT_NO_LOCATION")

    with open(video_path, "rb") as f:
        data = f.read()
    # Single-chunk PUT is fine for ~12MB Shorts; retry once on 5xx.
    for attempt in range(3):
        put = requests.put(
            upload_url,
            headers={
                "Content-Type": "video/mp4",
                "Content-Length": str(size),
            },
            data=data,
            timeout=300,
        )
        if put.status_code in (200, 201):
            body = put.json()
            vid = body.get("id")
            if not vid:
                raise RuntimeError(f"UPLOAD_NO_ID: {put.text[:300]}")
            return vid
        if put.status_code in (500, 502, 503, 504) and attempt < 2:
            time.sleep(2 ** attempt)
            continue
        raise RuntimeError(f"UPLOAD_FAILED http_{put.status_code}: {put.text[:300]}")
    raise RuntimeError("UPLOAD_RETRIES_EXHAUSTED")


def find_existing_by_title(sess, title):
    """Second duplicate guard: check the channel's own uploads for a video
    with the same title (case-insensitive). Catches re-uploads even if the
    local state file was lost or a different key was used. Costs 2 quota
    units. Returns the existing video id, or None."""
    try:
        ch = sess.get(
            f"{API_BASE}/channels",
            params={"part": "contentDetails", "mine": "true"},
            timeout=30,
        )
        ch.raise_for_status()
        items = ch.json().get("items", [])
        if not items:
            return None
        uploads = items[0].get("contentDetails", {}).get(
            "relatedPlaylists", {}).get("uploads")
        if not uploads:
            return None
        pl = sess.get(
            f"{API_BASE}/playlistItems",
            params={
                "part": "snippet",
                "playlistId": uploads,
                "maxResults": 50,
            },
            timeout=30,
        )
        pl.raise_for_status()
        want = title.strip().lower()
        for it in pl.json().get("items", []):
            sn = it.get("snippet", {})
            if sn.get("title", "").strip().lower() == want:
                return sn.get("resourceId", {}).get("videoId")
    except Exception as exc:  # noqa: BLE001 - guard must never block upload
        print(f"DUP_TITLE_CHECK=FAILED error={exc}")
    return None


def _thumb_bytes(thumb_path):
    """Return (bytes, content_type) for a thumbnail. YouTube caps custom
    thumbnails at 2 MB, so a bigger PNG is re-encoded to JPEG via ffmpeg."""
    size = os.path.getsize(thumb_path)
    ext = os.path.splitext(thumb_path)[1].lower()
    if size <= 2_000_000:
        ctype = "image/png" if ext == ".png" else "image/jpeg"
        with open(thumb_path, "rb") as f:
            return f.read(), ctype
    tmp = f"/tmp/yt_thumb_{os.getpid()}.jpg"
    try:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", thumb_path,
             "-vf", "scale=1080:-1", "-q:v", "2", tmp],
            check=True, timeout=60,
        )
        with open(tmp, "rb") as f:
            return f.read(), "image/jpeg"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def set_thumbnail(sess, video_id, thumb_path):
    """Upload a custom thumbnail (thumbnails.set, 50 quota units).
    Non-fatal: returns True on success, False on failure (e.g. channel not
    verified for custom thumbnails — enable at youtube.com/verify).
    NOTE: the channel must be phone-verified; otherwise YouTube returns 403
    'doesn't have permissions to upload and set custom video thumbnails'."""
    if not os.path.isfile(thumb_path):
        print(f"THUMBNAIL_NOT_FOUND={thumb_path}")
        return False
    try:
        data, ctype = _thumb_bytes(thumb_path)
        r = sess.post(
            "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
            params={"videoId": video_id},
            headers={"Content-Type": ctype},
            data=data,
            timeout=120,
        )
        if r.status_code == 200:
            print(f"THUMBNAIL_SET_OK video_id={video_id}")
            return True
        print(f"THUMBNAIL_SET_FAILED http_{r.status_code}: "
              f"{r.text[:200]}")
        return False
    except Exception as exc:  # noqa: BLE001 - thumbnail must not fail upload
        print(f"THUMBNAIL_SET_FAILED error={exc}")
        return False


def verify(sess, video_id):
    r = sess.get(
        f"{API_BASE}/videos",
        params={
            "part": "snippet,status,processingDetails",
            "id": video_id,
        },
        timeout=30,
    )
    r.raise_for_status()
    items = r.json().get("items", [])
    if not items:
        raise RuntimeError(f"VIDEO_NOT_FOUND_AFTER_UPLOAD={video_id}")
    item = items[0]
    st = item.get("status", {})
    proc = item.get("processingDetails", {})
    return {
        "video_id": video_id,
        "privacy_status": st.get("privacyStatus"),
        "publish_at": st.get("publishAt"),
        "upload_status": st.get("uploadStatus"),
        "processing_status": proc.get("processingStatus"),
        "failure_reason": proc.get("processingFailureReason"),
        "title": item.get("snippet", {}).get("title"),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--description", required=True)
    ap.add_argument("--tags", default="")
    ap.add_argument("--privacy", default="private",
                    choices=["private", "unlisted", "public"])
    ap.add_argument("--publish-at", default=None,
                    help="RFC3339, e.g. 2026-11-22T06:01:00+07:00")
    ap.add_argument("--category", default="28")
    ap.add_argument("--token", default="token.json")
    ap.add_argument("--state", default="upload_state.json")
    ap.add_argument("--key", default=None,
                    help="state key (default: video basename)")
    ap.add_argument("--thumbnail", default=None,
                    help="image file (png/jpg) to set as the video thumbnail")
    ap.add_argument("--force", action="store_true",
                    help="upload even if state already has this video")
    args = ap.parse_args()

    if not os.path.isfile(args.video):
        print(f"VIDEO_NOT_FOUND={args.video}", file=sys.stderr)
        return 2
    if len(args.title) > 100:
        print(f"TITLE_TOO_LONG={len(args.title)} chars (max 100)",
              file=sys.stderr)
        return 2

    key = args.key or os.path.basename(args.video)
    state = load_state(args.state)
    prev = state.get(key, {})
    if prev.get("youtube_video_id") and not args.force:
        print(f"SKIP_ALREADY_UPLOADED={key} "
              f"video_id={prev['youtube_video_id']}")
        print(f"YOUTUBE_URL={prev.get('youtube_url')}")
        return 0

    sess = get_session(args.token)

    # Second duplicate guard (YouTube-side): same title already on channel?
    if not args.force:
        existing = find_existing_by_title(sess, args.title)
        if existing:
            url = f"https://www.youtube.com/watch?v={existing}"
            print(f"SKIP_DUPLICATE_TITLE title={args.title!r} "
                  f"video_id={existing}")
            print(f"YOUTUBE_URL={url}")
            # Record it in state so future runs skip via state too.
            state[key] = {
                "youtube_video_id": existing,
                "youtube_url": url,
                "youtube_status": "EXISTING_DUPLICATE_TITLE",
                "privacy_status": "unknown",
                "publish_at": None,
                "processing_status": "unknown",
            }
            save_state(args.state, state)
            return 0

    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    status = {
        "privacyStatus": args.privacy,
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": True,
    }
    if args.publish_at:
        status["publishAt"] = args.publish_at
    metadata = {
        "snippet": {
            "title": args.title,
            "description": args.description,
            "tags": tags,
            "categoryId": args.category,
            "defaultLanguage": "id",
        },
        "status": status,
    }

    print(f"UPLOAD_FILE={args.video}")
    print(f"TITLE={args.title}")
    print(f"PRIVACY={args.privacy}")
    if args.publish_at:
        print(f"SCHEDULE={args.publish_at}")
    if args.thumbnail:
        print(f"THUMBNAIL={args.thumbnail}")

    video_id = resumable_upload(sess, args.video, metadata)
    print(f"YOUTUBE_VIDEO_ID={video_id}")
    url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"YOUTUBE_URL={url}")

    state[key] = {
        "youtube_video_id": video_id,
        "youtube_url": url,
        "youtube_status": "UPLOADED",
        "privacy_status": args.privacy,
        "publish_at": args.publish_at,
        "processing_status": "unknown",
    }
    save_state(args.state, state)

    try:
        info = verify(sess, video_id)
        state[key].update({
            "youtube_status": (
                "SCHEDULED"
                if info.get("privacy_status") == "private"
                else "UPLOADED"
            ),
            "privacy_status": info.get("privacy_status"),
            "publish_at": info.get("publish_at"),
            "processing_status": info.get("processing_status"),
            "failure_reason": info.get("failure_reason"),
        })
        save_state(args.state, state)
        print(f"YOUTUBE_STATUS={state[key]['youtube_status']}")
        print(f"YOUTUBE_PROCESSING_STATUS={info.get('processing_status')}")
    except Exception as exc:  # noqa: BLE001 - verify must not trigger re-upload
        print(f"POST_UPLOAD_VERIFY=FAILED error={exc}")
        print("NOTE=VIDEO_ALREADY_UPLOADED_NO_REUPLOAD")

    # Custom thumbnail (non-fatal).
    if args.thumbnail:
        ok = set_thumbnail(sess, video_id, args.thumbnail)
        state[key]["thumbnail_set"] = ok
        save_state(args.state, state)

    print("DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
