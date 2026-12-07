#!/usr/bin/env python3
"""Prepend a 0.5s thumbnail image to a finished video (concat method).

Usage: prepend_thumb.py <thumb.png> <video.mp4> <out.mp4>
- thumb leg: 0.5s image at 30fps (15 frames) + 0.5s silence (48k stereo)
- main leg: video (fps 30, yuv420p) + audio resampled to 48k stereo, so the
  main audio shifts exactly 0.5s and burned subtitles stay in sync.
- Checks: output duration ~= input + 0.5s (tolerance 0.06s), 1080x1920,
  audio + video streams present. Exits non-zero on failure.
Method verified on Catatumbo v6/v7 and Bloop v1 (2026-11-20).
"""
import re
import subprocess
import sys
from pathlib import Path


def run(cmd, what):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"FAIL {what}: exit={r.returncode}\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
        sys.exit(1)
    return r


def probe(path, *entries):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", *entries,
         "-of", "default=noprint_wrappers=1", str(path)],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(f"FAIL ffprobe {path}: {r.stderr[-500:]}")
        sys.exit(1)
    return r.stdout


def dur(p):
    m = re.search(r"duration=([\d.]+)", probe(p, "format=duration"))
    return float(m.group(1)) if m else 0.0


def main():
    if len(sys.argv) != 4:
        print("Usage: prepend_thumb.py <thumb.png> <video.mp4> <out.mp4>")
        sys.exit(2)
    thumb, video, out = (Path(x).resolve() for x in sys.argv[1:4])
    for p in (thumb, video):
        if not p.exists():
            print(f"FAIL file tidak ada: {p}")
            sys.exit(1)
    run(["ffmpeg", "-y", "-v", "error",
         "-loop", "1", "-t", "0.5", "-i", str(thumb),
         "-i", str(video),
         "-filter_complex",
         "[0:v]fps=30,format=yuv420p[v0];"
         "[1:v]fps=30,format=yuv420p[v1];"
         "[v0][v1]concat=n=2:v=1:a=0[v];"
         "anullsrc=r=48000:cl=stereo:d=0.5[a0];"
         "[1:a]aresample=48000:async=1[a1];"
         "[a0][a1]concat=n=2:v=0:a=1[a]",
         "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
         "-c:a", "aac", "-movflags", "+faststart", str(out)],
        "ffmpeg concat")
    d_in, d_out = dur(video), dur(out)
    if abs(d_out - (d_in + 0.5)) > 0.06 or d_out < 10:
        print(f"FAIL durasi: in={d_in} out={d_out} (harap ~{d_in + 0.5:.2f})")
        sys.exit(1)
    streams = probe(out, "stream=codec_type,codec_name,width,height")
    if "audio" not in streams or "video" not in streams:
        print("FAIL stream audio/video tidak lengkap")
        sys.exit(1)
    if "width=1080" not in streams or "height=1920" not in streams:
        print("FAIL ukuran bukan 1080x1920")
        sys.exit(1)
    print(f"PREPEND_OK dur={d_out:.2f} (+{d_out - d_in:.2f}) out={out}")


if __name__ == "__main__":
    main()
