#!/usr/bin/env python3
"""Composite a 0.1s thumbnail frame (1080x1920) from a generated base image.

Gaya thumbnail DIPILIH ACAK tiap video (aturan the creator 2026-11-20:
random — letak, tatanan, dan style beda tiap Reels, menyesuaikan
naskah; tidak mengulang gaya/warna terakhir dipakai). Motif:
- arrow: judul 2 baris dua warna rata kiri + panah lurus merah tebal
  ke subjek + subjudul fakta (gaya contoh the creator 2026-11-20:
  Blood Falls / WASP-193b / Kamo'oalewa). Panah di KANAN tulisan,
  agak ke ATAS, warna MERAH (aturan the creator 21 Nov 2026).
- arrow_center: judul + subjudul di pita tengah + panah ke subjek
- bottom_band: pita gelap bawah-tengah berisi judul 2 baris + fakta
- question_waveform: tanda "?" besar + strip waveform audio (Bloop)
- frame: bingkai kuning tebal + badge "!" (chip CTA "TONTON SAMPAI
  HABIS" DIHAPUS 2026-11-20 atas perintah the creator — thumbnail tanpa
  CTA, teks harus bikin penasaran, menarget sesuatu yang spesifik)
- arrow_right: judul 2 baris rata kanan + panah ke subjek
- stat_hero: judul rata kiri atas + fakta BESAR di tengah + panah
Warna judul juga DIPILIH ACAK per video (kuning+merah / putih+kuning /
cyan+putih / oranye+kuning) supaya feed tidak monoton — the creator
2026-11-20: judul jangan warna sama terus.
--motif auto: baca thumb_rotation.json (di folder script), pilih motif
  dan warna judul SECARA ACAK (tidak mengulang yang terakhir dipakai),
  lalu catat pilihannya.

Usage: make_thumb_general.py <base_image> <out.png>
       --title "SUARA MISTERIUS?!" --subtitle "Terdengar 5.000 km jauhnya"
       --motif auto|arrow|question_waveform|frame
       [--point X,Y]  (motif arrow: titik subjek, ujung panah;
                       default 540,1300)
       [--colors B1,B2]  (pasangan warna judul; default: dipilih acak
                       saat --motif auto, kuning+merah bila manual)
Judul + subjudul diambil dari naskah video (hook + fakta), bukan dari scene.
Gambar dasar HARUS gambar hasil generate yang beda dari semua scene video.
"""
import argparse
import json
import math
import os
import random
import sys
import zlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

HERE = Path(__file__).resolve().parent


def _resolve_font():
    """Title font: THUMB_FONT env, else bundled fonts/Anton-Regular.ttf,
    else system DejaVu Sans Bold. (Anton is OFL — download it from
    Google Fonts into subtitles/fonts/ if you want the default look.)"""
    env_font = (os.environ.get("THUMB_FONT") or "").strip()
    if env_font:
        return Path(env_font)
    bundled = HERE / "fonts" / "Anton-Regular.ttf"
    if bundled.exists():
        return bundled
    return Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")


FONT = _resolve_font()
NOTO_BOLD = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"
# Optional top-right watermark pill text (e.g. "@yourchannel").
# Empty (default) = no watermark on the thumbnail.
WATERMARK_TEXT = (os.environ.get("VIDEO_WATERMARK") or "").strip()
STATE = HERE / "thumb_rotation.json"
MOTIFS = ["arrow", "arrow_center", "bottom_band", "question_waveform",
          "frame", "arrow_right", "stat_hero"]
YELLOW = "#FFE600"
CYAN = "#00E5FF"
RED = "#FF2D20"

# Warna judul dirotasi per video supaya feed tidak monoton (the creator
# 2026-11-20: "judul jangan warna sama terus"). Tiap pasangan dipakai
# berurutan: (baris 1, baris 2).
COLOR_PAIRS = [("yellow", "red"), ("white", "yellow"),
               ("cyan", "white"), ("orange", "yellow")]
COLORS = {"yellow": YELLOW, "red": RED, "white": "white",
          "cyan": CYAN, "orange": "#FF7A00"}


def fit_font(d, text, start_size, max_w, font_path=FONT):
    size = start_size
    while size > 40:
        f = ImageFont.truetype(font_path, size)
        if d.textlength(text, font=f) <= max_w:
            return f
        size -= 5
    return ImageFont.truetype(font_path, size)


def draw_arrow(d, p0, p1, color=RED):
    """Panah lurus tebal warna + outline hitam (gaya contoh the creator).

    LURUS dan KECIL pas (the creator 21 Nov 2026): ukuran menyesuaikan
    panjang panah — panah pendek = panah kecil, jangan besar terus.
    Warna MERAH (the creator 21 Nov 2026: jangan kuning lagi). Kepala
    panah LANCIP (the creator 21 Nov 2026: ujungnya jangan tumpul) —
    kepala panjang dan ramping, bukan segitiga gemuk selebar
    panjangnya (itu yang bikin ujung kelihatan tumpul).
    """
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy) or 1
    scale = max(0.55, min(1.0, length / 600.0))
    shaft_w = round(22 * scale)
    head_len = round(120 * scale)
    head_hw = round(32 * scale)
    ux, uy = dx / length, dy / length
    px, py = -uy, ux
    bx, by = p1[0] - ux * head_len, p1[1] - uy * head_len
    # Gagang BERHENTI di pangkal kepala (bx,by) — jangan sampai ke
    # ujung (p1). Kalau gagang ditarik sampai ujung, gagangnya nembus
    # kepala panah dan ujungnya jadi kelihatan kacau (the creator 21 Nov
    # 2026: anak panah yang normal, gagang tidak boleh nembus).
    d.line([p0, (bx, by)], fill="black", width=shaft_w + 10)
    d.line([p0, (bx, by)], fill=color, width=shaft_w)
    head = [(p1[0], p1[1]),
            (bx + px * head_hw, by + py * head_hw),
            (bx - px * head_hw, by - py * head_hw)]
    d.polygon(head, fill=color, outline="black",
              width=max(2, round(4 * scale)))


def straight_arrow(d, p0, p1, color=RED):
    """Panah lurus (alias draw_arrow)."""
    draw_arrow(d, p0, p1, color=color)


def _seg_hits_rect(p0, p1, rect, margin=8):
    """True kalau segmen p0->p1 menyentuh kotak rect (x0,y0,x1,y1)."""
    x0, y0, x1, y1 = (rect[0] - margin, rect[1] - margin,
                      rect[2] + margin, rect[3] + margin)

    def inside(p):
        return x0 <= p[0] <= x1 and y0 <= p[1] <= y1

    if inside(p0) or inside(p1):
        return True
    edges = [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)),
             ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]

    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    def seg_int(a, b, c, e):
        d1, d2 = cross(c, e, a), cross(c, e, b)
        d3, d4 = cross(a, b, c), cross(a, b, e)
        return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))

    return any(seg_int(p0, p1, c, e) for c, e in edges)


def draw_centered_title(d, title, subtitle, W, pair):
    """Judul + subjudul di pita tengah (dipakai question_waveform & frame).

    Judul boleh 2 baris dipisah "|": baris 1 warna pair[0], baris 2 pair[1].
    """
    lines = title.split("|")
    if len(lines) > 1:
        y = 700
        for i, line in enumerate(lines[:2]):
            f = fit_font(d, line, 150, 980)
            d.text((W // 2, y), line, font=f,
                   fill=COLORS[pair[i]],
                   stroke_width=9, stroke_fill="black", anchor="ma")
            y += f.size + 10
        f2 = fit_font(d, subtitle, 54, 980)
        d.text((W // 2, y + 10), subtitle, font=f2, fill="white",
               stroke_width=6, stroke_fill="black", anchor="ma")
    else:
        f1 = fit_font(d, title, 150, 980)
        d.text((W // 2, 780), title, font=f1, fill=COLORS[pair[0]],
               stroke_width=9, stroke_fill="black", anchor="ma")
        f2 = fit_font(d, subtitle, 54, 980)
        d.text((W // 2, 960), subtitle, font=f2, fill="white",
               stroke_width=6, stroke_fill="black", anchor="ma")


def next_motif():
    """Motif berikutnya: ACAK, tidak mengulang yang terakhir dipakai."""
    state = {}
    if STATE.exists():
        try:
            state = json.loads(STATE.read_text())
        except Exception:
            state = {}
    last = state.get("last_motif")
    choices = [m for m in MOTIFS if m != last] or list(MOTIFS)
    motif = random.SystemRandom().choice(choices)
    hist = state.get("history", [])
    hist.append(motif)
    state["last_motif"] = motif
    state["history"] = hist[-20:]
    STATE.write_text(json.dumps(state, indent=2))
    return motif


def next_colors():
    """Pasangan warna judul berikutnya: ACAK, tidak mengulang terakhir."""
    state = {}
    if STATE.exists():
        try:
            state = json.loads(STATE.read_text())
        except Exception:
            state = {}
    last_idx = state.get("last_colors", -1)
    choices = [i for i in range(len(COLOR_PAIRS)) if i != last_idx]
    idx = random.SystemRandom().choice(choices)
    state["last_colors"] = idx
    STATE.write_text(json.dumps(state, indent=2))
    return COLOR_PAIRS[idx]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    ap.add_argument("--title", required=True)
    ap.add_argument("--subtitle", required=True)
    ap.add_argument("--motif", default="auto",
                    choices=["auto"] + MOTIFS)
    ap.add_argument("--point", default="540,1300",
                    help="motif arrow: titik subjek, format X,Y")
    ap.add_argument("--colors", default=None,
                    help='pasangan warna judul, mis. "cyan,white"')
    a = ap.parse_args()
    motif = next_motif() if a.motif == "auto" else a.motif
    if a.colors:
        pair = tuple(a.colors.split(","))
    elif a.motif == "auto":
        pair = next_colors()
    else:
        pair = COLOR_PAIRS[0]

    img = ImageOps.fit(Image.open(a.base).convert("RGB"), (1080, 1920))
    W, H = img.size
    d = ImageDraw.Draw(img)

    if motif == "arrow":
        # Gaya contoh the creator (Blood Falls / WASP-193b / Kamo'oalewa):
        # judul besar 2 baris dua warna rata kiri, panah lurus kuning
        # ke subjek, subjudul fakta di bawah judul. Judul dipisah "|":
        # baris 1 warna pair[0], baris 2 warna pair[1].
        lines = a.title.split("|")
        y = 330
        max_w = 0
        boxes = []
        for i, line in enumerate(lines[:2]):
            f = fit_font(d, line, 150, 940)
            w = d.textlength(line, font=f)
            max_w = max(max_w, w)
            d.text((70, y), line, font=f,
                   fill=COLORS[pair[i]],
                   stroke_width=9, stroke_fill="black", anchor="la")
            boxes.append((70, y, 70 + w, y + f.size))
            y += f.size + 8
        f2 = fit_font(d, a.subtitle, 54, 560)
        sub_w = d.textlength(a.subtitle, font=f2)
        d.text((70, y + 16), a.subtitle, font=f2, fill="white",
               stroke_width=6, stroke_fill="black", anchor="la")
        boxes.append((70, y + 16, 70 + sub_w, y + 16 + f2.size))
        sub_end = y + 16 + f2.size
        px, py = (int(v) for v in a.point.split(","))
        # Posisi panah (aturan the creator 21 Nov 2026, berlaku ke depan):
        # LURUS, KECIL pas, di KANAN tulisan, agak ke ATAS, warna
        # MERAH (bukan kuning). Ekor panah di kanan teks, agak ke atas.
        # Panah TIDAK BOLEH bengkok dan TIDAK BOLEH menutupi judul/
        # subjudul: kalau garis lurus dari ekor ke subjek menabrak
        # kotak teks (dicek per baris, bukan kotak gabungan), panah
        # mulai di BAWAH teks (tetap lurus). --point HARUS ke bagian
        # subjek yang TERLIHAT (tidak tertutup judul) — mis. tepi
        # kawah/api yang kelihatan, bukan titik tengah yang ketutup teks.
        text_w = max(max_w, sub_w)
        ax = min(70 + text_w + 50, 1010)
        ay = 330 + int(0.3 * (sub_end - 330))
        if any(_seg_hits_rect((ax, ay), (px, py), b) for b in boxes):
            draw_arrow(d, (ax, sub_end + 24), (px, py))
        else:
            draw_arrow(d, (ax, ay), (px, py))
    elif motif == "arrow_center":
        # Judul + subjudul di pita TENGAH, panah dari bawah teks ke subjek.
        draw_centered_title(d, a.title, a.subtitle, W, pair)
        px, py = (int(v) for v in a.point.split(","))
        straight_arrow(d, (540, 1120), (px, py))
    elif motif == "bottom_band":
        # Pita gelap bawah-tengah berisi judul 2 baris + fakta (tanpa panah).
        lines = a.title.split("|")
        y0, y1 = 1240, 1640
        d.rectangle([40, y0, W - 40, y1], fill="#0F172A")
        y = y0 + 36
        for i, line in enumerate(lines[:2]):
            f = fit_font(d, line, 110, 920)
            d.text((80, y), line, font=f, fill=COLORS[pair[i]],
                   stroke_width=7, stroke_fill="black", anchor="la")
            y += f.size + 6
        f2 = fit_font(d, a.subtitle, 48, 920)
        d.text((80, y + 10), a.subtitle, font=f2, fill="white",
               stroke_width=5, stroke_fill="black", anchor="la")
    elif motif == "arrow_right":
        # Cerminan arrow: judul 2 baris rata KANAN, panah dari kiri judul.
        lines = a.title.split("|")
        y = 330
        max_w = 0
        for i, line in enumerate(lines[:2]):
            f = fit_font(d, line, 150, 940)
            max_w = max(max_w, d.textlength(line, font=f))
            d.text((W - 70, y), line, font=f,
                   fill=COLORS[pair[i]],
                   stroke_width=9, stroke_fill="black", anchor="ra")
            y += f.size + 8
        f2 = fit_font(d, a.subtitle, 54, 560)
        d.text((W - 70, y + 16), a.subtitle, font=f2, fill="white",
               stroke_width=6, stroke_fill="black", anchor="ra")
        sub_end = y + 16 + f2.size
        px, py = (int(v) for v in a.point.split(","))
        # Panah mulai di BAWAH blok teks, kiri judul — kalau mulai dari
        # atas, batangnya menabrak baris kedua judul yang rata kanan.
        ax = max(100, W - 70 - max_w - 50)
        straight_arrow(d, (ax, sub_end + 24), (px, py))
    elif motif == "stat_hero":
        # Judul rata kiri atas + fakta BESAR di tengah + panah ke subjek.
        lines = a.title.split("|")
        y = 330
        for i, line in enumerate(lines[:2]):
            f = fit_font(d, line, 150, 940)
            d.text((70, y), line, font=f,
                   fill=COLORS[pair[i]],
                   stroke_width=9, stroke_fill="black", anchor="la")
            y += f.size + 8
        fb = fit_font(d, a.subtitle, 130, 980)
        d.text((W // 2, 1000), a.subtitle, font=fb,
               fill=COLORS[pair[1]],
               stroke_width=10, stroke_fill="black", anchor="ma")
        px, py = (int(v) for v in a.point.split(","))
        straight_arrow(d, (540, 1180), (px, py))
    elif motif == "question_waveform":
        # Teks misteri DI TENGAH (aturan the creator 2026-11-20: jangan nempel
        # pojok atas/bawah — di grid FB ketutup view count & crop).
        draw_centered_title(d, a.title, a.subtitle, W, pair)
        # "?" BESAR dipindah ke bawah subjudul (dulu (885,1150) menutup
        # huruf terakhir subjudul — di Reels Danau Baikal 21 Nov 2026
        # "dunia" jadi "duni"). Posisi baru (935,1320): di bawah
        # subjudul (berakhir ~y1084) dan di atas strip waveform (~y1632).
        fq = ImageFont.truetype(FONT, 250)
        d.text((935, 1320), "?", font=fq, fill=YELLOW,
               stroke_width=10, stroke_fill="black", anchor="mm")
        rng = random.Random(zlib.crc32(a.title.encode()))
        n_bars = 26
        x0, x1 = 90, 990
        bar_w = 20
        gap = (x1 - x0 - n_bars * bar_w) / (n_bars - 1)
        cy = 1680
        for i in range(n_bars):
            x = x0 + i * (bar_w + gap)
            h = 18 + rng.random() * 78
            env = math.sin(math.pi * (i + 0.5) / n_bars) ** 0.7
            h *= 0.35 + 0.65 * env
            d.rectangle([x, cy - h / 2, x + bar_w, cy + h / 2],
                        fill=YELLOW, outline="black", width=2)
    elif motif == "frame":
        draw_centered_title(d, a.title, a.subtitle, W, pair)
        d.rectangle([12, 12, W - 12, H - 12], outline=YELLOW, width=24)
        # Badge "!" pindah ke kiri-atas (dulu di pojok kiri-bawah, ketutup
        # angka view di grid FB). Chip naik ke bawah blok teks tengah.
        cx, cy = 170, 660
        d.ellipse([cx - 95, cy - 95, cx + 95, cy + 95], fill=YELLOW,
                  outline="black", width=6)
        fb = ImageFont.truetype(FONT, 150)
        d.text((cx, cy + 8), "!", font=fb, fill="black", anchor="mm")
        # Chip "TONTON SAMPAI HABIS" DIHAPUS 2026-11-20 (the creator: jangan
        # ada CTA di thumbnail; teksnya harus bikin penasaran saja).
    else:  # pragma: no cover
        print(f"FAIL motif tidak dikenal: {motif}")
        sys.exit(1)

    # Optional watermark pill (top-right), only when VIDEO_WATERMARK is set.
    if WATERMARK_TEXT:
        wm = ImageFont.truetype(NOTO_BOLD, 34)
        tw = d.textlength(WATERMARK_TEXT, font=wm)
        x1 = W - 60
        x0 = x1 - tw - 48
        d.rounded_rectangle([x0, 44, x1, 108], radius=32, fill="#0F172A")
        d.text(((x0 + x1) / 2, 76), WATERMARK_TEXT, font=wm, fill="white",
               anchor="mm")

    img.save(a.out)
    print(f"THUMB_OK motif={motif} colors={pair[0]}+{pair[1]} "
          f"out={a.out} {W}x{H}")


if __name__ == "__main__":
    main()
