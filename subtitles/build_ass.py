#!/usr/bin/env python3
"""Transcribe narration with faster-whisper (word timestamps) and build a karaoke ASS file.
Usage: build_ass.py <audio.mp3> <out.ass> [words.json] [model=small]
Style: words start white, turn yellow as spoken (karaoke \\k), black outline, bold,
small font, bottom-center like movie subtitles.
"""
import json
import os
import sys
from pathlib import Path

AUDIO = Path(sys.argv[1])
OUT_ASS = Path(sys.argv[2])
WORDS_JSON = Path(sys.argv[3]) if len(sys.argv) > 3 else None
MODEL = sys.argv[4] if len(sys.argv) > 4 else "small"
# Subtitle font name used in the ASS style (default Anton; install the font
# or set SUBTITLE_FONT to a font you have, e.g. "DejaVu Sans").
FONT_NAME = os.environ.get("SUBTITLE_FONT", "Anton")
WHISPER_LANG = os.environ.get("WHISPER_LANG", "id")

from faster_whisper import WhisperModel

# PyAV 19 removed the metadata_errors kwarg that faster-whisper 1.2.1 passes
# to av.open. Drop it so decode_audio works with the installed av.
import av as _av

_orig_av_open = _av.open


def _av_open_patched(file, *args, **kwargs):
    kwargs.pop("metadata_errors", None)
    return _orig_av_open(file, *args, **kwargs)


_av.open = _av_open_patched

model = WhisperModel(MODEL, device="cpu", compute_type="int8")
segments, info = model.transcribe(
    str(AUDIO), language=WHISPER_LANG, word_timestamps=True, beam_size=5
)
words = []
for seg in segments:
    for w in (seg.words or []):
        words.append({"w": w.word.strip(), "s": round(w.start, 3), "e": round(w.end, 3)})
print(f"WORDS={len(words)} LANG={info.language} DUR={info.duration:.2f}", flush=True)
print("TRANSCRIPT:", " ".join(x["w"] for x in words), flush=True)
if WORDS_JSON:
    WORDS_JSON.write_text(json.dumps(words, ensure_ascii=False, indent=1), encoding="utf-8")


def fmt(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


# Group into lines: max 5 words, break after sentence punctuation if >= 3 words.
# v5: 2 kata per baris.
lines = []
cur = []
for w in words:
    cur.append(w)
    if len(cur) >= 2 or w["w"][-1:] in ".!?":
        lines.append(cur)
        cur = []
if cur:
    lines.append(cur)

events = [(" ".join(w["w"] for w in line), line[0]["s"], line[-1]["e"]) for line in lines]

header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Word,{FONT_NAME},66,&H0000FFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,0,2,60,60,620,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
out = [header]
for txt, s, e in events:
    out.append(f"Dialogue: 0,{fmt(s)},{fmt(e)},Word,,0,0,0,,{txt}")
OUT_ASS.write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"EVENTS={len(events)} ASS={OUT_ASS}", flush=True)
