"""Build a caption for a vertical video from the pipeline output.

Source: script/voiceover.txt (final narration) + state.json (topic).
Output: output/fb_caption.txt, ready to paste into the Reels/Shorts composer.

Caption format:
  <hook singkat>

  <narasi ringkas 2-3 paragraf>

  Simpan video ini kalau kamu baru tahu <twist>.

  #ScienceChannel #... (18-20 tag)

Pakai: python fb_caption.py [project_dir]
"""

import io
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

BASE = Path(__file__).parent
CURRENT_FILE = BASE / "current_project.txt"

# Base tags are configurable via BASE_TAGS (comma-separated, see
# .env.example). Keep them neutral: do NOT put a domain tag here, or a
# video about insomnia would get astronomy tags by mistake. Domain tags
# are decided by TAG_RULES below.
BASE_TAGS = [
    t.strip()
    for t in os.environ.get(
        "BASE_TAGS",
        "ScienceChannel,Science,ScienceFacts,FunFacts",
    ).split(",")
    if t.strip()
]

# Pemicu -> tag tambahan, dicocokkan ke topik + narasi (lowercase).
TAG_RULES = [
    # --- astronomi / antariksa ---
    (("exoplanet", "hd 189733", "planet luar", "tata surya lain"), ["Exoplanet", "PlanetLuarTataSurya", "Eksoplanet"]),
    (("hujan kaca", "kaca"), ["HujanKaca", "PlanetEkstrem"]),
    (("black hole", "lubang hitam"), ["BlackHole", "LubangHitam", "Astronomi"]),
    (("magnetar",), ["Magnetar", "BintangNeutron", "Astronomi"]),
    (("bulan", "miranda", "europa", "titan", "enceladus"), ["Bulan", "SatelitAlam"]),
    (("mars",), ["Mars", "PlanetMerah"]),
    (("jupiter", "saturnus", "uranus", "neptunus"), ["PlanetRaksasa", "TataSurya"]),
    # "bintang" saja JANGAN menambahkan "Supernova": HD 189733b mengorbit
    # bintang deret utama tipe K, bukan supernova. Supernova hanya kalau
    # narasi benar-benar membahas ledakan bintang.
    (("supernova", "nebula", "sisa supernova"), ["Supernova", "Nebula", "Bintang"]),
    (("bintang", "bintangnya", "bintang induk"), ["Bintang", "Astronomi"]),
    (("nasa", "esa", "teleskop", "james webb"), ["NASA", "Teleskop"]),
    (("alam semesta", "galaksi", "antariksa", "luar angkasa", "bimasakti"),
     ["Astronomi", "LuarAngkasa", "AlamSemesta"]),
    # --- bumi / alam ---
    (("laut dalam", "palung", "zona hadal", "bawah laut", "antartika"),
     ["LautDalam", "Samudra"]),
    (("gunung", "vulkan", "letusan", "gempa"), ["Vulkanik", "Geologi"]),
    (("fosil", "arkeolog", "purba", "dinosaurus"), ["Arkeologi", "Sejarah"]),
    (("es", "gletser", "kutub", "brinicle"), ["Es", "Kutub"]),
    # --- medis / biologi / otak ---
    (("insomnia", "tidur", "talamus"), ["Insomnia", "KesehatanTidur", "Otak"]),
    (("otak", "neuron", "saraf", "genetik", "mutasi", "dna", "protein"),
     ["Otak", "Neurosains", "Kesehatan"]),
    (("penyakit", "virus", "bakteri", "wabah", "sindrom", "genetik"),
     ["Penyakit", "Kesehatan", "Medis"]),
    # "jantung" sendirian JANGAN memicu tag medis: narasi astronomi sering
    # memakai "di jantung gugus/galaksi" sebagai metafora. Butuh frasa medis
    # eksplisit agar video lubang hitam tidak dapat #KesehatanJantung.
    (("serangan jantung", "penyakit jantung", "jantung koroner", "gagal jantung",
      "detak jantung", "darah", "paru"), ["KesehatanJantung", "Kesehatan"]),
    # --- fisika / kimia ---
    (("kuantum", "atom", "molekul", "relativitas"), ["Fisika", "SainsFakta"]),
    (("aerogel", "material", "isolator", "nanometer", "pori"), ["Material", "Teknologi", "Fisika"]),
    (("teori", "hipotesis", "ilmuwan menduga"), ["SainsFakta"]),
]

# Kata yang tidak berguna sebagai tag topik.
STOP = set("yang dan di ke dari ini itu dengan untuk pada adalah akan bisa tidak "
           "lebih sangat kita kamu mereka saat ketika karena sudah belum juga "
           "hanya masih para sebuah seorang".split())


def resolve_project():
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return Path(sys.argv[1])
    if CURRENT_FILE.exists():
        return Path(CURRENT_FILE.read_text(encoding="utf-8").strip())
    raise SystemExit("PROJECT_NOT_FOUND: isi current_project.txt atau beri path")


def camel_tag(text, max_words=3):
    """'Planet HD 189733b' -> 'PlanetHD189733b' (aman untuk hashtag).

    Aksen harus dibuang lebih dulu: 'Boötes' kalau dipecah mentah pada
    karakter non-ASCII akan jadi 'Bo' + 'tes' -> hashtag '#Bo' (rusak).
    """
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    words = [w for w in re.split(r"[^0-9A-Za-z]+", text) if w]
    words = [w for w in words if w.lower() not in STOP][:max_words]
    return "".join(w[0].upper() + w[1:] for w in words)


def build(project):
    voice = (project / "script" / "voiceover.txt").read_text(
        encoding="utf-8-sig", errors="ignore"
    ).strip()

    state_file = project / "state.json"
    state = {}
    if state_file.exists():
        state = json.load(io.open(state_file, encoding="utf-8-sig"))
    topic = (state.get("topic") or "").strip()

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", voice) if s.strip()]
    if not sentences:
        raise SystemExit("VOICEOVER_EMPTY")

    hook = sentences[0].rstrip(".!?")

    # Body: sisakan kalimat terakhir sebagai CTA, sisanya dipadatkan.
    body_pool = sentences[1:-1] if len(sentences) > 2 else sentences[1:]
    body = " ".join(body_pool).strip()
    if not body:
        body = hook

    twist = sentences[-1].rstrip(".!?") if len(sentences) > 1 else hook
    # Buang kata sambung di awal twist supaya CTA tidak janggal.
    twist = re.sub(
        r"^(jadi|dan|tapi|namun|tetapi|maka|sehingga|ternyata)\b[,\s]*",
        "",
        twist,
        flags=re.I,
    ).strip()
    cta = f"Simpan video ini kalau kamu baru tahu {twist[0].lower() + twist[1:]}."

    # ---- tag ----
    tags = list(BASE_TAGS)

    if topic:
        # Subjek = bagian sebelum titik dua. "Aerogel: Padatan Paling Ringan..."
        # -> "Aerogel" -> #Aerogel. Ambil 2 kata pertama dari topik utuh
        # menghasilkan sampah seperti #AerogelPadatan.
        subject = re.split(r"[:—–\-]", topic, maxsplit=1)[0].strip()
        words = subject.split()

        # Topik berpola "<kata umum> yang ..." (mis. "Planet yang Hujannya
        # Diduga Berupa Kaca") menghasilkan tag canggung #PlanetHujannya
        # karena kata kedua adalah kata sambung. Dalam kasus itu, lewati tag
        # topik dan andalkan TAG_RULES yang sudah memberi tag spesifik
        # (#HujanKaca, #PlanetEkstrem).
        second_ok = len(words) == 1 or words[1][:1].isupper()
        if second_ok:
            obj = camel_tag(subject, 2)
            if len(obj) > 3:
                tags.append(obj)

        # Kode objek hanya kalau benar-benar kode (HD189733b, WASP76b).
        # JANGAN pakai re.I di sini: pola [A-Z]{2,}\d+ tanpa flag akan
        # salah menangkap frasa biasa seperti "yang 99" -> #Yang99.
        # Cari di topik DAN narasi: judul topik sering tidak menyebut kodenya
        # ("Planet yang Hujannya Diduga Berupa Kaca") padahal narasi
        # menyebut "HD 189733b".
        m = re.search(
            r"\b(HD\s*\d+[a-z]?|WASP\s*-?\s*\d+[a-z]?|KELT\s*-?\s*\d+[a-z]?)\b",
            topic + " " + voice,
        )
        if m:
            tags.append(camel_tag(re.sub(r"\s+", "", m.group(1)), 1))

    profile = (topic + " " + voice).lower()
    # Pemicu pendek (<=3 huruf) HARUS cocok per-kata. Substring biasa
    # membuat "es" cocok di dalam "Boöt-es" sehingga video Boötes Void
    # mendapat tag #Kutub yang tidak relevan.
    def _hit(trigger):
        if len(trigger) <= 3:
            return re.search(r"(?<![a-z])" + re.escape(trigger) + r"(?![a-z])", profile) is not None
        return trigger in profile

    for triggers, extra in TAG_RULES:
        if any(_hit(t) for t in triggers):
            tags.extend(extra)

    # dedupe case-insensitive, jaga urutan
    seen, final_tags = set(), []
    for t in tags:
        t = t[:40]
        if not t or len(t) < 3:
            continue
        if t.lower() in seen:
            continue
        seen.add(t.lower())
        final_tags.append(t)
        if len(final_tags) >= 20:
            break

    caption = (
        f"{hook}\n\n"
        f"{body}\n\n"
        f"{cta}\n\n"
        + " ".join("#" + t for t in final_tags)
    )
    return caption, final_tags


def main():
    project = resolve_project()
    caption, tags = build(project)

    out = project / "output" / "fb_caption.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(caption, encoding="utf-8")

    print(f"CAPTION_FILE={out}")
    print(f"CAPTION_CHARS={len(caption)}")
    print(f"TAG_COUNT={len(tags)}")
    print("TAGS=" + " ".join("#" + t for t in tags))
    print("---")
    print(caption)


if __name__ == "__main__":
    main()
