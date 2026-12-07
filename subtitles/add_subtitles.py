#!/usr/bin/env python3
"""Burn subtitles into a finished vertical video — post-pipeline step.

Subtitle style: true word timings from faster-whisper, true text from the
script, Anton 66, solid yellow + thick black outline, 2 words per line,
just below center (MarginV 620), appearing/disappearing in sync with
the narration.

Usage: add_subtitles.py <project_dir> <out.mp4>
  - build_ass.py: faster-whisper (small, id) transkripsi
    <project>/audio/voiceover_gemini.mp3 -> <project>/subtitles/words.json
    + <project>/subtitles/raw.ass
  - fix_ass.py: selaraskan timing whisper ke <project>/script/voiceover.txt
    (teks benar) -> <project>/subtitles/burned.ass
  - ffmpeg bakar ASS ke <project>/output/final.mp4 -> <out.mp4>
Checks: events > 0, OVERLAPS = 0, durasi output ~= durasi input, audio ada.
Exits non-zero on failure — the caller should fall back to the clean
final.mp4 instead of publishing nothing.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Python used to run build_ass.py / fix_ass.py (defaults to this interpreter).
SUBTITLE_PY = os.environ.get("SUBTITLE_PYTHON") or sys.executable
# Directory with the subtitle font(s) for ffmpeg's ass filter.
# Download Anton (OFL) from Google Fonts into subtitles/fonts/ or point
# SUBTITLE_FONTS_DIR at a folder that has it. If the folder is missing,
# the fontsdir option is omitted and ffmpeg uses its system fonts.
FONTS = Path(os.environ.get("SUBTITLE_FONTS_DIR", HERE / "fonts"))


def run(cmd, what):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"FAIL {what}: exit={r.returncode}\n{r.stdout[-1500:]}\n{r.stderr[-1500:]}")
        sys.exit(1)
    return r


def ffprobe(path, *args):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", *args,
         "-of", "default=noprint_wrappers=1", str(path)],
        capture_output=True, text=True)
    if r.returncode != 0:
        print(f"FAIL ffprobe {path}: {r.stderr[-500:]}")
        sys.exit(1)
    return r.stdout


def main():
    if len(sys.argv) != 3:
        print("Usage: add_subtitles.py <project_dir> <out.mp4>")
        sys.exit(2)
    proj = Path(sys.argv[1]).resolve()
    out = Path(sys.argv[2]).resolve()
    audio = proj / "audio" / "voiceover_gemini.mp3"
    voiceover = proj / "script" / "voiceover.txt"
    final = proj / "output" / "final.mp4"
    for p in (audio, voiceover, final):
        if not p.exists():
            print(f"FAIL file tidak ada: {p}")
            sys.exit(1)
    subdir = proj / "subtitles"
    subdir.mkdir(exist_ok=True)
    words = subdir / "words.json"
    raw_ass = subdir / "raw.ass"
    ass = subdir / "burned.ass"

    run([str(SUBTITLE_PY), str(HERE / "build_ass.py"), str(audio), str(raw_ass),
         str(words), "small"], "build_ass (whisper)")
    run([str(SUBTITLE_PY), str(HERE / "fix_ass.py"), str(voiceover), str(words),
         str(ass)], "fix_ass (align)")

    # Checks on the ASS.
    lines = [l for l in ass.read_text(encoding="utf-8").splitlines()
             if l.startswith("Dialogue")]

    def t(s):
        h, m, sec = s.split(":")
        return int(h) * 3600 + int(m) * 60 + float(sec)

    overlaps = 0
    for i in range(len(lines) - 1):
        end_prev = t(lines[i].split(",")[2])
        start_next = t(lines[i + 1].split(",")[1])
        if start_next < end_prev:
            overlaps += 1
    if not lines:
        print("FAIL ASS tanpa event")
        sys.exit(1)
    if overlaps:
        print(f"FAIL ASS overlaps={overlaps}")
        sys.exit(1)

    ass_filter = f"ass={ass}" + (f":fontsdir={FONTS}" if FONTS.is_dir() else "")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(final), "-vf",
         ass_filter, "-c:v", "libx264", "-crf", "20",
         "-preset", "veryfast", "-c:a", "copy", "-movflags", "+faststart",
         str(out)], "ffmpeg burn")

    def dur(p):
        m = re.search(r"duration=([\d.]+)", ffprobe(p, "format=duration"))
        return float(m.group(1)) if m else 0.0

    d_in, d_out = dur(final), dur(out)
    if abs(d_in - d_out) > 0.5 or d_out < 10:
        print(f"FAIL durasi: in={d_in} out={d_out}")
        sys.exit(1)
    streams = ffprobe(out, "stream=codec_type")
    if "audio" not in streams or "video" not in streams:
        print("FAIL stream audio/video tidak lengkap")
        sys.exit(1)
    print(f"SUBTITLES_OK events={len(lines)} overlaps=0 dur={d_out:.2f} out={out}")


if __name__ == "__main__":
    main()
