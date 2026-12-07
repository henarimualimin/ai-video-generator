#!/usr/bin/env python3
"""Align whisper word timings to the TRUE voiceover text and rebuild the karaoke ASS.

Whisper sometimes mishears a word (Danau->dano, uap->wap) or merges/splits one
(henti-hentinya -> hentinya; bertahun-tahun -> bertahun + -tahun). The timings are
still right, so: sequence-match the normalized word lists, keep the TRUE display
text, take the timing span from the matched whisper token(s).
Usage: fix_ass.py <voiceover.txt> <words.json> <out.ass>
"""
import difflib
import json
import os
import re
import sys
from pathlib import Path

VOICEOVER = Path(sys.argv[1])
WORDS_JSON = Path(sys.argv[2])
OUT_ASS = Path(sys.argv[3])

true_text = VOICEOVER.read_text(encoding="utf-8-sig").strip()
# Tanda kutip melengkung dihapus dari tampilan (lebih bersih di layar + lebih hemat lebar).
true_words = [w.replace("‘", "").replace("’", "") for w in true_text.split()]
whisper = json.loads(WORDS_JSON.read_text(encoding="utf-8"))


def norm(w):
    return re.sub(r"[^a-z0-9]", "", w.lower())


true_norm = [norm(w) for w in true_words]
whis_norm = [norm(w["w"]) for w in whisper]

sm = difflib.SequenceMatcher(a=true_norm, b=whis_norm, autojunk=False)
corrected = []  # (display_word, start, end)
for tag, i1, i2, j1, j2 in sm.get_opcodes():
    if tag == "equal":
        for k in range(i2 - i1):
            tw = true_words[i1 + k]
            ww = whisper[j1 + k]
            corrected.append((tw, ww["s"], ww["e"]))
    elif tag == "replace":
        # True word(s) take the whole whisper span.
        span_s = whisper[j1]["s"]
        span_e = whisper[j2 - 1]["e"]
        n_true = i2 - i1
        n_whis = j2 - j1
        if n_true == 1:
            corrected.append((true_words[i1], span_s, span_e))
        else:
            # Split the span evenly across the true words.
            step = (span_e - span_s) / n_true
            for k in range(n_true):
                corrected.append(
                    (true_words[i1 + k], round(span_s + k * step, 3),
                     round(span_s + (k + 1) * step, 3))
                )
    elif tag == "delete":
        # True word whisper missed: interpolate between neighbours.
        prev_e = corrected[-1][2] if corrected else 0.0
        next_s = whisper[j2]["s"] if j2 < len(whisper) else prev_e + 0.4
        for k in range(i2 - i1):
            s = prev_e + (next_s - prev_e) * k / (i2 - i1)
            e = prev_e + (next_s - prev_e) * (k + 1) / (i2 - i1)
            corrected.append((true_words[i1 + k], round(s, 3), round(e, 3)))
    elif tag == "insert":
        pass  # Extra whisper token with no true word: drop it.

print(f"TRUE={len(true_words)} WHISPER={len(whisper)} CORRECTED={len(corrected)}", flush=True)
print("CORRECTED:", " ".join(w for w, _, _ in corrected), flush=True)


def fmt(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


# v5: 2 kata per baris — muncul bareng, lalu hilang, ganti 2 kata berikut.
# Pecah juga di akhir kalimat supaya pasangan tidak nyebrang kalimat.
lines = []
cur = []
for w in corrected:
    cur.append(w)
    if len(cur) >= 2 or w[0][-1:] in ".!?":
        lines.append(cur)
        cur = []
if cur:
    lines.append(cur)

events = [(" ".join(w for w, _, _ in line), line[0][1], line[-1][2]) for line in lines]

# Subtitle font name used in the ASS style (must match build_ass.py).
FONT_NAME = os.environ.get("SUBTITLE_FONT", "Anton")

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
