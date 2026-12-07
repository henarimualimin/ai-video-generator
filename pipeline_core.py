import json
import re
import sys
import os
from pathlib import Path
from datetime import datetime

from hcnsec import chat_json
from tavily import TavilyClient

BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "config.json"


def _cfg_path(value):
    """Resolve a config path: absolute stays absolute, relative is
    resolved against the repo root (BASE), not the caller's CWD."""
    p = Path(value)
    return p if p.is_absolute() else BASE / p

# ---------------------------------------------------------------
# ROTASI OPENING (opening rotation)
# Daftar pola opening sudah ada di prompt (VARIASI OPENING), tapi
# model selalu default ke "Di..." / "Ada..." — jadi pola opening
# sekarang DIPAKSA giliran demi giliran (round-robin) supaya tiap
# Reels buka beda-beda dan bikin penonton penasaran.
# State: work/opener_rotation.json (last_index).
# ---------------------------------------------------------------
OPENING_PATTERNS = [
    "Tahukah kamu, ...",
    "Bagaimana jadinya kalau ...",
    "Seperti inilah jika ...",
    "Pernah kepikiran kenapa ...",
    "Ada sesuatu yang aneh tentang ...",
    "Yang terjadi di sini ternyata ...",
    "Ini mungkin terdengar mustahil, tapi ...",
    "Ada sebuah tempat yang ...",
    "Ternyata, ... tidak seperti yang kita bayangkan.",
    "Apa jadinya jika ...",
    "Kenapa ... bisa sampai ...",
    "Di tempat ini, ...",
    "Hal paling aneh dari ... adalah ...",
    "Kamu mungkin tidak menyangka bahwa ...",
    "Sekilas, ini terlihat seperti ..., padahal ...",
    "Ada alasan ilmiah kenapa ...",
    "Yang mengejutkan, ...",
    "Pernah lihat sesuatu seperti ini?",
    "Ini bukan ..., meskipun kelihatannya ...",
    "Ada satu fakta tentang ... yang jarang diketahui.",
    "Bayangkan ...",
]

OPENER_STATE_FILE = BASE / "work" / "opener_rotation.json"


def _load_opener_state():
    try:
        data = load_json(OPENER_STATE_FILE)
        return int(data.get("last_index", -1))
    except Exception:
        return -1


def pick_next_opener():
    """Pola opening berikutnya (round-robin, tidak mengulang yang terakhir)."""
    last = _load_opener_state()
    nxt = (last + 1) % len(OPENING_PATTERNS)
    return nxt, OPENING_PATTERNS[nxt]


def save_opener_state(index):
    save_json(OPENER_STATE_FILE, {"last_index": int(index)})


def load_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    tmp = path.with_suffix(path.suffix + ".tmp")

    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    tmp.replace(path)


def repair_mojibake(text):
    """
    Memperbaiki teks UTF-8 yang salah terbaca sebagai Latin-1/Windows-1252,
    misalnya:
      GalÃ¡pagos -> Galápagos
      â€” -> —
      â€œteksâ€ -> “teks”

    Hanya mencoba repair jika ada pola mojibake yang umum.
    """
    if not isinstance(text, str) or not text:
        return text

    bad_markers = (
        "Ã", "Â", "â", "ð", "�"
    )

    if not any(marker in text for marker in bad_markers):
        return text

    try:
        repaired = text.encode("latin1").decode("utf-8")
        # Pakai hasil repair hanya jika jelas lebih bersih.
        if sum(text.count(m) for m in bad_markers) > sum(
            repaired.count(m) for m in bad_markers
        ):
            return repaired
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass

    return text


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = repair_mojibake(str(text))
    path.write_text(text.strip() + "\n", encoding="utf-8")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


CONFIG = load_json(CONFIG_FILE)
PROFILE = load_json(_cfg_path(CONFIG["channel_profile"]))

PROJECTS = _cfg_path(CONFIG["projects_dir"])
CURRENT_FILE = _cfg_path(CONFIG["current_project_file"])
HISTORY_FILE = _cfg_path(CONFIG["history_file"])


def slugify(text):
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    text = text.strip("-")
    return text[:55] or "topic"


def count_words(text):
    return len(re.findall(r"\S+", text.strip()))


def new_project():
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    project = PROJECTS / f"{stamp}-pending-topic"

    for folder in [
        "research",
        "script",
        "images",
        "motion",
        "audio",
        "output",
        "logs"
    ]:
        (project / folder).mkdir(parents=True, exist_ok=True)

    state = {
        "version": 2,
        "project_path": str(project),
        "topic": None,
        "slug": None,
        "stage": "INIT",
        "status": "RUNNING",
        "word_count": 0,
        "audio_duration": 0,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "retries": {
            "TOPIC": 0,
            "RESEARCH": 0,
            "SCRIPT": 0,
            "VOICE": 0,
            "VISUALS": 0,
            "RENDER": 0,
            "VERIFY": 0
        },
        "artifacts": {
            "topic_selection": None,
            "research": None,
            "search_plan": None,
            "tavily_web_results": None,
            "tavily_youtube_results": None,
            "performance_script": None,
            "voiceover": None,
            "audio": None,
            "storyboard": None,
            "final_video": None
        },
        "error": None
    }

    save_json(project / "state.json", state)
    CURRENT_FILE.write_text(str(project), encoding="utf-8")

    print("NEW PROJECT CREATED")
    print(f"PROJECT={project}")
    print("STAGE=INIT")
    print("STATUS=RUNNING")


def read_state(project):
    file = Path(project) / "state.json"
    return load_json(file) if file.exists() else None


def save_state(project, state):
    state["updated_at"] = now_iso()
    save_json(Path(project) / "state.json", state)


def current_project():
    if CURRENT_FILE.exists():
        raw = CURRENT_FILE.read_text(encoding="utf-8").strip()

        if raw:
            p = Path(raw)
            if (p / "state.json").exists():
                return p

    candidates = []

    for state_file in PROJECTS.glob("*/state.json"):
        try:
            s = load_json(state_file)
            if s.get("stage") != "DONE":
                candidates.append(
                    (s.get("updated_at", ""), state_file.parent)
                )
        except Exception:
            pass

    if not candidates:
        return None

    candidates.sort(reverse=True)
    return candidates[0][1]


def used_topics():
    if not HISTORY_FILE.exists():
        return "(belum ada)"

    text = HISTORY_FILE.read_text(
        encoding="utf-8",
        errors="ignore"
    ).strip()

    return text if text else "(belum ada)"


def rename_project(project, topic):
    slug = slugify(topic)

    # Pertahankan timestamp dari folder lama.
    prefix = project.name.split("-pending-topic")[0]

    new_project = project.parent / f"{prefix}-{slug}"

    if new_project == project:
        return project

    if new_project.exists():
        return project

    project.rename(new_project)
    CURRENT_FILE.write_text(str(new_project), encoding="utf-8")

    return new_project


def stage_topic(project, state):
    print("[TOPIC] Memilih micro-topic...")

    system = """
Kamu adalah editor YouTube Shorts channel Science Channel.
Keluarkan JSON VALID saja. Tanpa markdown dan tanpa penjelasan lain.
"""

    prompt = f"""
Buat 10 kandidat MICRO-TOPIC Science Channel untuk YouTube Shorts.

==================================================
CAKUPAN CHANNEL
==================================================

Channel Science Channel boleh membahas SELURUH SAINS yang
memiliki unsur aneh, mengejutkan, misterius, ekstrem,
kontra-intuitif, atau sulit dipercaya tetapi nyata.

Kategori utama:

1. 🌌 ALAM SEMESTA DAN KOSMOLOGI
- asal-usul dan evolusi alam semesta
- galaksi
- Bima Sakti
- galaksi aktif
- nebula
- gugus galaksi
- materi antarbintang
- dark matter
- dark energy
- ruang dan waktu
- ekspansi alam semesta
- latar belakang gelombang mikro kosmik
- struktur skala besar alam semesta

2. ⭐ BINTANG
- kelahiran dan kematian bintang
- katai putih
- bintang neutron
- pulsar
- magnetar
- supernova
- hipernova
- bintang variabel
- bintang ekstrem
- sistem bintang ganda
- ledakan bintang
- fenomena permukaan bintang

3. 🕳️ BLACK HOLE
- pembentukan black hole
- event horizon
- akresi
- jet relativistik
- gravitasi ekstrem
- dilatasi waktu
- black hole supermasif
- interaksi black hole
- merger black hole
- fenomena yang benar-benar teramati atau diprediksi
  kuat oleh fisika

4. 🪐 PLANET DAN TATA SURYA
- Merkurius, Venus, Bumi, Mars
- Jupiter, Saturnus, Uranus, Neptunus
- planet kerdil
- exoplanet
- planet ekstrem
- planet yang mengorbit bintang lain
- atmosfer planet
- cuaca planet
- cincin planet
- bulan
- asteroid
- komet
- Matahari
- angin Matahari
- badai Matahari
- aurora
- magnetosfer

5. 🌙 BULAN DAN BENDA LANGIT
- Bulan
- bulan-bulan Jupiter
- bulan-bulan Saturnus
- Europa
- Enceladus
- Titan
- Io
- Triton
- asteroid
- komet
- objek trans-Neptunus
- Kuiper Belt
- Oort Cloud
- objek antarbintang

6. 👽 MISTERI DAN KEHIDUPAN DI LUAR BUMI
- pencarian kehidupan
- biosignature
- technosignature
- lingkungan yang mungkin mendukung kehidupan
- kehidupan ekstrem
- sinyal atau fenomena astronomi yang belum sepenuhnya dipahami
- pertanyaan ilmiah tentang kehidupan di luar Bumi

JANGAN mengubah hipotesis menjadi fakta.
Bedakan fakta, bukti, kemungkinan, hipotesis, dan spekulasi.

7. 🌍 BUMI DAN FENOMENA ALAM
- laut dalam
- gunung berapi
- gempa
- petir
- aurora
- atmosfer
- cuaca ekstrem
- es
- gua
- sungai dan air terjun
- fenomena geologi
- fenomena laut
- fenomena alam yang langka

8. 🧬 BIOLOGI DAN KEHIDUPAN
- manusia
- DNA
- evolusi
- mikroorganisme
- hewan ekstrem
- hewan laut dalam
- parasit
- simbiosis
- adaptasi ekstrem
- kehidupan tanpa cahaya
- organisme dengan kemampuan aneh
- asal-usul kehidupan

9. 🧠 OTAK DAN TUBUH MANUSIA
- otak
- indra
- memori
- tidur
- persepsi
- refleks
- evolusi tubuh
- mekanisme biologis yang aneh tetapi nyata

10. ⚛️ FISIKA
- relativitas
- gravitasi
- waktu
- cahaya
- suara
- kuantum
- antimateri
- energi
- partikel
- medan
- fenomena fisika yang kontra-intuitif

11. 🧪 KIMIA DAN MATERI
- material ekstrem
- reaksi kimia aneh
- unsur
- molekul
- kristal
- fase materi
- material dengan sifat tidak biasa
- kimia di luar angkasa

12. 🤖 TEKNOLOGI DAN SAINS MODERN
- teleskop
- eksplorasi luar angkasa
- robot penjelajah
- eksperimen fisika
- teknologi ilmiah yang menarik
- penemuan ilmiah yang benar-benar terverifikasi

==================================================
ATURAN PEMILIHAN TOPIK
==================================================

Jangan memilih nama kategori atau objek yang terlalu luas.

BURUK:
"Black hole"
"Planet Mars"
"Jupiter"
"Galaksi"

BAGUS:
"Planet yang hujannya diduga berupa kaca"
"Jupiter memiliki aurora yang sangat kuat"
"Ada bulan yang menyemburkan material dari bawah permukaannya"
"Black hole dapat membuat waktu berjalan berbeda bagi pengamat"

Setiap kandidat harus memiliki SATU ANGLE utama.

Topik harus:
- dapat diceritakan dalam 28-35 detik
- maksimal sekitar 80 kata
- memiliki hook kuat
- mudah divisualisasikan
- memiliki science payoff
- cukup menarik untuk Shorts
- berdasarkan sains nyata
- tidak bergantung pada clickbait palsu

Jangan memasukkan semua fakta tentang satu objek.
Cari satu keanehan yang paling kuat.

==================================================
VARIASI
==================================================

Buat kandidat yang bervariasi.

Jangan membuat 10 kandidat semuanya tentang planet.
Jangan membuat 10 kandidat semuanya tentang Bumi.

Utamakan variasi antara:
alam semesta, bintang, planet, bulan, black hole,
fenomena Bumi, biologi, tubuh manusia, fisika, kimia,
dan sains modern.

Jika ada topik luar angkasa yang sangat kuat,
boleh jumlahnya lebih banyak, tetapi jangan sampai
semua kandidat terasa seperti topik yang sama.

==================================================
AKURASI
==================================================

Jangan membuat klaim seperti:
"NASA menemukan alien"
"Alien pasti ada"
"Black hole adalah portal"
"Planet ini pasti bisa dihuni"

kecuali research berikutnya benar-benar mendukung
klaim tersebut.

Jika sebuah hal masih menjadi hipotesis,
pertahankan statusnya sebagai hipotesis.

==================================================
TOPIK YANG DIHINDARI
==================================================

Hindari topik yang sudah digunakan.

USED TOPICS:
{used_topics()}

Untuk sementara jangan pilih:
- FRB
- magnetar
- Dark Oxygen
- black hole awal semesta

kecuali topik tersebut benar-benar berbeda angle-nya
dan tidak mengulang cerita sebelumnya.

==================================================
PRIORITAS
==================================================

Jika dua topik sama-sama benar, prioritaskan yang:

1. paling membuat penasaran
2. paling mudah dipahami
3. paling mudah divisualisasikan
4. memiliki fakta utama yang kuat
5. punya reveal yang jelas
6. cocok untuk narasi 28-35 detik

Jangan mengorbankan akurasi demi viralitas.

==================================================
OUTPUT
==================================================

Pilih satu kandidat TERBAIK.

Return JSON persis dengan struktur:

{{
  "candidates": [
    {{
      "topic": "...",
      "angle": "...",
      "category": "...",
      "hook_potential": 1,
      "visual_potential": 1,
      "reason": "..."
    }}
  ],
  "selected_topic": "...",
  "selected_angle": "...",
  "why_selected": "..."
}}

ATURAN:
- candidates WAJIB tepat 10
- hook_potential angka 1-10
- visual_potential angka 1-10
- category wajib diisi
- selected_topic harus sama persis dengan salah satu candidate
- selected_angle harus berasal dari candidate terpilih

Return JSON persis dengan struktur:

{{
  "candidates": [
    {{
      "topic": "...",
      "angle": "...",
      "hook_potential": 1,
      "visual_potential": 1,
      "reason": "..."
    }}
  ],
  "selected_topic": "...",
  "selected_angle": "...",
  "why_selected": "..."
}}

candidates WAJIB tepat 10.
"""

    result = chat_json(system, prompt)

    forced = state.get("forced_topic") and str(state.get("topic") or "").strip()
    if forced:
        topic = state["topic"].strip()
        result = {
            "candidates": result.get("candidates", []),
            "selected_topic": topic,
            "selected_angle": result.get("selected_angle", ""),
            "why_selected": "FORCED_TOPIC dari --topic",
        }
        print(f"[TOPIC] FORCED={topic}")
        write_text(
            project / "research" / "topic_selection.json",
            json.dumps(result, ensure_ascii=False, indent=2)
        )
        project = rename_project(project, topic)
        state["project_path"] = str(project)
        state["topic"] = topic
        state["slug"] = slugify(topic)
        state["stage"] = "TOPIC"
        state["artifacts"]["topic_selection"] = str(
            project / "research" / "topic_selection.json"
        )
        save_state(project, state)
        print(f"[TOPIC] TERPILIH={topic}")
        return project, state

    candidates = result.get("candidates", [])

    if len(candidates) != 10:
        raise RuntimeError(
            f"AI mengembalikan {len(candidates)} kandidat, harus 10"
        )

    topic = str(result.get("selected_topic", "")).strip()

    if not topic:
        raise RuntimeError("selected_topic kosong")

    write_text(
        project / "research" / "topic_selection.json",
        json.dumps(result, ensure_ascii=False, indent=2)
    )

    project = rename_project(project, topic)

    state["project_path"] = str(project)
    state["topic"] = topic
    state["slug"] = slugify(topic)
    state["stage"] = "TOPIC"
    state["artifacts"]["topic_selection"] = str(
        project / "research" / "topic_selection.json"
    )

    save_state(project, state)

    print(f"[TOPIC] TERPILIH={topic}")

    return project, state


# ==========================================================
# TAVILY RESEARCH ENGINE
# ==========================================================

SCIENCE_WEB_DOMAINS = [
    "science.nasa.gov",
    "nasa.gov",
    "jpl.nasa.gov",
    "esa.int",
    "noaa.gov",
    "usgs.gov",
    "nih.gov",
    "nibib.nih.gov",
    "ninds.nih.gov",
    "nsf.gov",
    "cern.ch",
    "home.cern",
    "ligo.caltech.edu",
    "caltech.edu",
    "mit.edu",
    "harvard.edu",
    "nature.com",
    "science.org",
    "arxiv.org",
]

YOUTUBE_DOMAINS = [
    "youtube.com",
    "youtu.be",
]


def get_tavily_client():
    api_key = os.getenv("TAVILY_API_KEY", "").strip()

    if not api_key:
        raise RuntimeError(
            "TAVILY_API_KEY belum diset. "
            "Set environment variable TAVILY_API_KEY terlebih dahulu."
        )

    return TavilyClient(api_key=api_key)


def unique_clean_list(values, limit):
    result = []

    if not isinstance(values, list):
        return result

    for value in values:
        value = str(value).strip()

        if value and value not in result:
            result.append(value)

        if len(result) >= limit:
            break

    return result


def build_search_plan(topic):
    """
    HCNSEC hanya bertugas membuat search plan.
    Ia TIDAK boleh menjawab fakta topik dari memorinya.
    """

    system = """
Kamu adalah SEARCH PLANNER untuk channel YouTube Shorts
Science Channel.

Tugasmu bukan menjawab pertanyaan sains.
Tugasmu hanya membuat query pencarian web yang nantinya
akan diberikan kepada Tavily.

Channel membahas sains secara luas:
- alam semesta
- kosmologi
- galaksi
- bintang
- black hole
- planet dan exoplanet
- bulan
- asteroid dan komet
- Matahari
- kecepatan cahaya
- relativitas
- fisika
- kuantum
- kimia
- biologi
- DNA
- evolusi
- manusia
- hewan ekstrem
- laut dalam
- Bumi dan geologi
- atmosfer
- cuaca ekstrem
- teknologi
- AI
- robot
- teleskop
- eksplorasi ruang angkasa
- energi
- material
- penemuan ilmiah modern

Buat query dalam bahasa Inggris karena coverage sumber
ilmiah dan YouTube biasanya lebih luas.

Jangan membuat klaim fakta.
Jangan membuat URL.
Output JSON VALID saja.
"""

    prompt = f"""
TOPIK:
{topic}

Buat SEARCH PLAN untuk topik tersebut.

==================================================
WEB SCIENCE SEARCH
==================================================

Buat 3 query berbeda:

1. Query sumber resmi / institusi
2. Query scientific / research
3. Query untuk mencari angle atau fakta unik topik

Query harus spesifik terhadap topik.

==================================================
YOUTUBE SEARCH
==================================================

Buat 3 query berbeda untuk menemukan video YouTube
yang relevan dan memiliki potensi penonton tinggi.

Cari:
- video tentang fenomena yang sama
- video dari NASA/ESA/universitas/channel sains
- video populer atau banyak dibahas tentang topik

Jangan menganggap video populer otomatis benar.

==================================================
OUTPUT
==================================================

{{
  "web_queries": [
    "...",
    "...",
    "..."
  ],
  "youtube_queries": [
    "...",
    "...",
    "..."
  ]
}}

ATURAN:
- web_queries tepat 3
- youtube_queries tepat 3
- semua query harus spesifik
- jangan mengulang query yang sama
- jangan memasukkan URL
- jangan menjawab fakta
"""

    result = chat_json(system, prompt)

    web_queries = unique_clean_list(
        result.get("web_queries", []),
        3
    )

    youtube_queries = unique_clean_list(
        result.get("youtube_queries", []),
        3
    )

    if len(web_queries) < 3:
        raise RuntimeError(
            f"Search planner hanya menghasilkan {len(web_queries)} web query"
        )

    if len(youtube_queries) < 3:
        raise RuntimeError(
            f"Search planner hanya menghasilkan "
            f"{len(youtube_queries)} YouTube query"
        )

    return {
        "web_queries": web_queries,
        "youtube_queries": youtube_queries
    }


def tavily_search(
    client,
    query,
    domains,
    max_results=5
):
    response = client.search(
        query=query,
        search_depth="advanced",
        topic="general",
        max_results=max_results,
        include_answer=False,
        include_raw_content=True,
        include_images=False,
        include_domains=domains,
    )

    return response.get("results", [])


def run_tavily_web_search(client, queries):
    results = []

    for query in queries:
        try:
            found = tavily_search(
                client,
                query,
                SCIENCE_WEB_DOMAINS,
                max_results=5
            )

            for item in found:
                results.append({
                    "search_type": "science_web",
                    "query": query,
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "content": item.get("content", ""),
                    "raw_content": item.get("raw_content", ""),
                    "score": item.get("score"),
                    "published_date": item.get("published_date"),
                })

        except Exception as e:
            print(
                f"[RESEARCH] WEB_QUERY_WARNING="
                f"{query} :: {e}"
            )

    return deduplicate_results(results)


def run_tavily_youtube_search(client, queries):
    results = []

    for query in queries:
        try:
            found = tavily_search(
                client,
                query,
                YOUTUBE_DOMAINS,
                max_results=5
            )

            for item in found:
                results.append({
                    "search_type": "youtube",
                    "query": query,
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "content": item.get("content", ""),
                    "raw_content": item.get("raw_content", ""),
                    "score": item.get("score"),
                    "published_date": item.get("published_date"),
                })

        except Exception as e:
            print(
                f"[RESEARCH] YOUTUBE_QUERY_WARNING="
                f"{query} :: {e}"
            )

    return deduplicate_results(results)


def deduplicate_results(results):
    unique = {}

    for item in results:
        url = str(item.get("url", "")).strip()

        if not url:
            continue

        # URL menjadi identitas utama.
        # Jika URL sama dari beberapa query, pertahankan satu saja.
        if url not in unique:
            unique[url] = item
        else:
            old_score = unique[url].get("score") or 0
            new_score = item.get("score") or 0

            if new_score > old_score:
                unique[url] = item

    return list(unique.values())


def build_fact_pack_prompt(topic, web_results, youtube_results):
    web_blocks = []

    for i, item in enumerate(web_results[:15], 1):
        raw = item.get("raw_content") or item.get("content") or ""
        raw = raw[:7000]

        web_blocks.append(
            f"""
WEB SOURCE {i}
TITLE: {item.get("title", "")}
URL: {item.get("url", "")}
SCORE: {item.get("score", "")}
PUBLISHED: {item.get("published_date", "")}
QUERY: {item.get("query", "")}

CONTENT:
{raw}
"""
        )

    youtube_blocks = []

    for i, item in enumerate(youtube_results[:10], 1):
        content = item.get("content") or item.get("raw_content") or ""
        content = content[:3500]

        youtube_blocks.append(
            f"""
YOUTUBE RESULT {i}
TITLE: {item.get("title", "")}
URL: {item.get("url", "")}
SCORE: {item.get("score", "")}
PUBLISHED: {item.get("published_date", "")}
QUERY: {item.get("query", "")}

CONTENT:
{content}
"""
        )

    web_text = "\n".join(web_blocks) or "(tidak ada hasil web)"
    youtube_text = "\n".join(youtube_blocks) or "(tidak ada hasil YouTube)"

    return f"""
TOPIK:
{topic}

Kamu adalah SCIENCE FACT-CHECKER untuk channel
YouTube Shorts Science Channel.

Tavily telah melakukan pencarian web dan YouTube.

WEB adalah SUMBER UTAMA UNTUK FAKTA.

YouTube hanya digunakan sebagai:
- discovery
- referensi topik
- referensi visual
- sinyal bahwa sebuah angle banyak dibahas

JANGAN menjadikan jumlah view atau judul YouTube
sebagai bukti kebenaran ilmiah.

==================================================
WEB SCIENCE SOURCES
==================================================

{web_text}

==================================================
YOUTUBE RESULTS
==================================================

{youtube_text}

==================================================
TUGAS
==================================================

Buat fact pack yang cukup untuk voiceover
28-35 detik / maksimal 80 kata.

Pilih 3-5 fakta paling kuat.

Prioritaskan:
1. sumber resmi atau institusi ilmiah
2. paper / jurnal / universitas
3. sumber ilmiah terpercaya lainnya

Gunakan YouTube hanya untuk membantu menemukan
angle yang menarik atau visual yang relevan.

Jika sumber berbeda pendapat:
- jangan memilih klaim paling sensasional
- pilih klaim yang dukungannya paling kuat
- jelaskan ketidakpastian bila memang ada

Bedakan dengan jelas:
- fakta terverifikasi
- angka yang perlu kehati-hatian
- hipotesis
- kemungkinan
- klaim yang harus dihindari

Jangan mengubah hipotesis menjadi fakta.

==================================================
OUTPUT JSON VALID SAJA
==================================================

{{
  "core_question": "...",
  "verified_style_facts": [
    "..."
  ],
  "numbers_to_double_check": [
    "..."
  ],
  "avoid_claims": [
    "..."
  ],
  "preferred_source_types": [
    "..."
  ],
  "search_queries": [
    "..."
  ],
  "short_explanation": "...",
  "sources": [
    {{
      "title": "...",
      "url": "...",
      "type": "official|paper|university|other",
      "why_relevant": "..."
    }}
  ],
  "youtube_references": [
    {{
      "title": "...",
      "url": "...",
      "why_relevant": "..."
    }}
  ],
  "visual_keywords": [
    "..."
  ]
}}

ATURAN:
- verified_style_facts maksimal 5
- sources maksimal 6
- youtube_references maksimal 5
- visual_keywords maksimal 8
- jangan mengarang sumber
- jangan mengarang URL
- URL harus persis berasal dari hasil Tavily
- setiap fakta penting harus didukung WEB SOURCE
- jangan menggunakan YouTube sebagai bukti tunggal
- jangan memasukkan fakta yang tidak didukung
"""


def stage_research(project, state):
    print("[RESEARCH] Membuat fact pack dengan Tavily...")

    topic = state["topic"]

    # ----------------------------------------------------------
    # 1. HCNSEC membuat query otomatis.
    # ----------------------------------------------------------
    print("[RESEARCH] Membuat search plan...")

    search_plan = build_search_plan(topic)

    print(
        f"[RESEARCH] WEB_QUERIES={len(search_plan['web_queries'])}"
    )
    print(
        f"[RESEARCH] YOUTUBE_QUERIES="
        f"{len(search_plan['youtube_queries'])}"
    )

    search_plan_file = (
        project / "research" / "search_plan.json"
    )

    write_text(
        search_plan_file,
        json.dumps(
            search_plan,
            ensure_ascii=False,
            indent=2
        )
    )

    # ----------------------------------------------------------
    # 2. Tavily search.
    # ----------------------------------------------------------
    client = get_tavily_client()

    print("[RESEARCH] Mencari sumber web sains...")
    web_results = run_tavily_web_search(
        client,
        search_plan["web_queries"]
    )

    print(
        f"[RESEARCH] WEB_SOURCES={len(web_results)}"
    )

    print("[RESEARCH] Mencari referensi YouTube...")
    youtube_results = run_tavily_youtube_search(
        client,
        search_plan["youtube_queries"]
    )

    print(
        f"[RESEARCH] YOUTUBE_SOURCES={len(youtube_results)}"
    )

    if not web_results:
        raise RuntimeError(
            "Tavily tidak menemukan sumber web sains. "
            "Research dihentikan agar AI tidak mengarang fakta."
        )

    # ----------------------------------------------------------
    # 3. Simpan hasil mentah untuk audit.
    # ----------------------------------------------------------
    web_file = (
        project / "research" / "tavily_web_results.json"
    )

    youtube_file = (
        project / "research" / "tavily_youtube_results.json"
    )

    write_text(
        web_file,
        json.dumps(
            web_results,
            ensure_ascii=False,
            indent=2
        )
    )

    write_text(
        youtube_file,
        json.dumps(
            youtube_results,
            ensure_ascii=False,
            indent=2
        )
    )

    # ----------------------------------------------------------
    # 4. HCNSEC menyusun fact pack berdasarkan sumber Tavily.
    # ----------------------------------------------------------
    print("[RESEARCH] Memverifikasi fakta dari sumber web...")

    system = """
Kamu adalah science fact-checker profesional.

Gunakan sumber web yang diberikan sebagai dasar utama.

Jangan mengarang fakta, angka, tanggal, URL,
penelitian, atau nama institusi.

YouTube bukan bukti ilmiah tunggal.

Output JSON VALID saja.
"""

    result = chat_json(
        system,
        build_fact_pack_prompt(
            topic,
            web_results,
            youtube_results
        )
    )

    # Provider bisa mengembalikan JSON array (Pollinations/openai kadang
    # membungkus hasil dalam list) padahal kode di bawah mengharapkan dict.
    # Normalisasi: list -> ambil dict pertama; tipe lain -> dict kosong.
    if isinstance(result, list):
        dicts = [x for x in result if isinstance(x, dict)]
        result = dicts[0] if dicts else {}
        print(
            f"[RESEARCH] WARN provider mengembalikan list, "
            f"dinormalisasi ke dict ({len(result)} key)",
            flush=True,
        )
    elif not isinstance(result, dict):
        print(
            f"[RESEARCH] WARN provider mengembalikan {type(result).__name__}, "
            f"dinormalisasi ke dict kosong",
            flush=True,
        )
        result = {}

    # Kalau fact-pack kosong/gagal, JANGAN biarkan sources=0: Tavily sudah
    # menemukan sumber nyata. Pakai sumber mentah Tavily supaya skrip tetap
    # punya dasar dan tidak mengarang.
    if not result.get("sources"):
        raw_sources = []
        for item in (web_results or []):
            if not isinstance(item, dict):
                continue
            url = item.get("url") or item.get("link") or ""
            if not url:
                continue
            raw_sources.append({
                "title": item.get("title") or url,
                "url": url,
                "snippet": (item.get("content") or item.get("snippet")
                            or "")[:400],
            })
        if raw_sources:
            result["sources"] = raw_sources
            print(
                f"[RESEARCH] WARN fact-pack kosong -> pakai "
                f"{len(raw_sources)} sumber mentah Tavily",
                flush=True,
            )
            # fakta dasar dari snippet supaya skrip punya bahan
            if not result.get("key_facts"):
                result["key_facts"] = [
                    (s.get("snippet") or "")[:300]
                    for s in raw_sources[:6]
                    if s.get("snippet")
                ]

    # Pastikan query yang benar-benar dipakai tercatat.
    result["search_queries"] = (
        search_plan["web_queries"]
        + search_plan["youtube_queries"]
    )

    if not isinstance(result.get("sources"), list):
        result["sources"] = []

    if not isinstance(result.get("youtube_references"), list):
        result["youtube_references"] = []

    if not isinstance(result.get("visual_keywords"), list):
        result["visual_keywords"] = []

    research_file = (
        project / "research" / "research_draft.json"
    )

    write_text(
        research_file,
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2
        )
    )

    # ----------------------------------------------------------
    # 5. Checkpoint.
    # ----------------------------------------------------------
    state["stage"] = "RESEARCH"
    state["artifacts"]["research"] = str(research_file)
    state["artifacts"]["search_plan"] = str(search_plan_file)
    state["artifacts"]["tavily_web_results"] = str(web_file)
    state["artifacts"]["tavily_youtube_results"] = str(
        youtube_file
    )

    save_state(project, state)

    print("[RESEARCH] DRAFT_OK")
    print(
        f"[RESEARCH] VERIFIED_SOURCES="
        f"{len(result.get('sources', []))}"
    )
    print(
        f"[RESEARCH] YOUTUBE_REFERENCES="
        f"{len(result.get('youtube_references', []))}"
    )

    return project, state


def build_script_prompt(state, research, correction=None, forced_opener=None):
    correction_text = ""

    if correction:
        correction_text = f"""
KOREKSI:
{correction}

Jangan sekadar mengganti beberapa kata.
Jika perlu, tulis ulang bagian tersebut agar tetap terdengar
alami ketika dibacakan.
"""

    forced_opener_text = ""
    if forced_opener:
        forced_opener_text = f"""
==================================================
OPENING WAJIB (ROTASI)
==================================================

Kalimat PERTAMA voiceover HARUS mengikuti pola ini:

"{forced_opener}"

Jangan memakai pola opening lain untuk kalimat pertama.
Pola ini dipilih oleh sistem rotasi agar setiap video
membuka dengan cara yang berbeda dan membuat penonton
penasaran.

Isi "..." dengan fakta pembuka dari research yang
paling mengejutkan dan relevan dengan topik.
"""

    return f"""
Kamu adalah penulis naskah voiceover profesional untuk channel
YouTube Shorts "Science Channel".

Tugasmu adalah MENGUBAH RESEARCH MENJADI CERITA YANG ENAK DIDENGAR.

Voiceover ini akan langsung dibacakan oleh Gemini TTS.

Karena itu, kamu sedang menulis UCAPAN NARRATOR,
bukan artikel.

==================================================
TOPIK
==================================================

{state["topic"]}

==================================================
RESEARCH
==================================================

{json.dumps(research, ensure_ascii=False)}

==================================================
TARGET
==================================================

Buat satu cerita pendek untuk voiceover sekitar 28-35 detik.

Target sekitar 60-75 kata.
HARD MAX 80 kata.

Tetapi JANGAN mengejar jumlah kata.

Jika cerita sudah kuat dengan lebih sedikit kata,
jangan menambahkan kalimat hanya untuk memenuhi target.

==================================================
CARA BERPIKIR
==================================================

Anggap research sebagai kumpulan bahan mentah.

Jangan membaca research lalu menceritakan
fakta nomor satu, dua, tiga, dan empat.

Sebelum menulis, tentukan:

"Apa hal paling menarik yang sebenarnya ingin
saya ceritakan kepada penonton?"

Kemudian bangun cerita di sekitar hal tersebut.

Pilih hanya fakta yang membantu cerita.

Fakta yang tidak membantu cerita BOLEH DIBUANG.

==================================================
GAYA BICARA
==================================================

Bayangkan seorang narrator dokumenter Indonesia
sedang berbicara kepada penonton.

Bukan membaca artikel.

Bukan membaca berita.

Bukan membaca Wikipedia.

Bukan membaca hasil penelitian.

Harus terdengar seperti seseorang yang benar-benar
sedang menceritakan sesuatu yang menarik.

Contoh gaya:

"Tahukah kamu, ada sebuah kawah di tengah gurun
yang sudah terbakar selama puluhan tahun?"

"Yang menarik, tempat ini sebenarnya bukan gunung berapi."

"Api itu muncul karena gas alam dari bawah tanah
terus keluar dan terbakar."

"Jadi, yang terlihat seperti pintu menuju neraka
sebenarnya adalah fenomena alam yang jauh lebih nyata."

Perhatikan bahwa contoh tersebut TERASA SEPERTI UCAPAN,
bukan seperti paragraf ensiklopedia.

==================================================
ATURAN PENTING UNTUK AUDIO
==================================================

Tulis untuk TELINGA.

Kalau naskah dibaca keras-keras, harus terasa natural.

Gunakan kalimat yang mengalir.

Jangan membuat banyak kalimat pendek berturut-turut.

BURUK:

"Gas keluar.
Api menyala.
Tanah runtuh.
Orang datang."

LEBIH BAIK:

"Gas alam yang keluar dari bawah tanah itu kemudian terbakar,
dan api pun terus menyala di dalam kawah."

Jangan membuat kalimat terlalu panjang sampai narrator
kehabisan napas.

Gunakan kombinasi kalimat pendek dan sedang.

==================================================
JANGAN MEMULAI DENGAN INFORMASI DATABASE
==================================================

Hindari opening seperti:

"Ada sebuah air terjun kecil di Chestnut Ridge Park..."

"Pada tahun 1971..."

"Di Turkmenistan terdapat sebuah kawah..."

"Fenomena ini merupakan..."

Opening harus dimulai dari HAL YANG MENARIK,
bukan dari data lokasi.

Lebih baik:

"Bayangkan sebuah kawah di tengah gurun
yang sudah terbakar selama puluhan tahun."

atau:

"Di tengah gurun Turkmenistan, ada sebuah kawah
yang dijuluki Pintu ke Neraka."

atau:

"Ada sebuah tempat di bumi yang terlihat seperti
lubang menuju neraka."

Pilih gaya yang paling cocok dengan topik.
Jangan selalu memakai "Tahukah kamu".

==================================================
BANGUN RASA PENASARAN
==================================================

Jangan langsung menjelaskan semuanya pada kalimat pertama.

Buat penonton ingin mengetahui:

"Kenapa bisa begitu?"

Lalu jawab rasa penasaran tersebut secara bertahap.

Gunakan hubungan alami seperti:

"tapi ternyata..."
"yang menarik..."
"ternyata penyebabnya..."
"dan di sinilah..."
"karena..."
"itulah sebabnya..."

Jangan menggunakan transisi hanya karena aturan.
Gunakan jika memang terdengar alami.

==================================================
PRIORITASKAN CERITA, BUKAN URUTAN FAKTA
==================================================

Setelah hook, JANGAN langsung memuntahkan fakta research
satu per satu.

Bayangkan narrator sedang membawa penonton melewati
sebuah cerita.

Setiap kalimat harus terasa sebagai kelanjutan
dari kalimat sebelumnya.

Contoh BURUK:

"Di laut dalam hidup Riftia.
Cacing ini tidak memiliki mulut.
Cacing ini tidak memiliki perut.
Cacing ini memiliki bakteri.
Bakteri menghasilkan nutrisi."

Ini terdengar seperti daftar fakta.

Contoh LEBIH BAIK:

"Bayangkan cacing raksasa yang tidak pernah makan.
Di dasar laut, hewan ini bahkan tidak punya mulut atau perut.
Lalu bagaimana ia bisa hidup?
Ternyata, tubuhnya menjadi rumah bagi bakteri
yang mengubah bahan kimia dari dasar laut menjadi makanan."

Ini terdengar seperti sebuah cerita.

==================================================
JANGAN TERLALU CEPAT MENYEBUT DETAIL
==================================================

Jika sebuah fakta bisa membuat penonton penasaran,
jangan langsung memberikan jawabannya.

Gunakan pola:

FAKTA ANEH
→ PERTANYAAN ALAMI
→ JAWABAN

==================================================
FAKTA TEKNIS HARUS MELAYANI CERITA
==================================================

Jangan memasukkan nama tempat, tahun, instrumen,
nama spesies, istilah ilmiah, atau angka hanya karena
informasi tersebut tersedia di research.

Masukkan hanya jika:
1. membuat cerita lebih menarik,
2. membantu penonton memahami sesuatu, atau
3. menjadi bagian penting dari reveal.

Jika tidak memenuhi salah satu dari tiga fungsi tersebut,
BUANG.

==================================================
BATASI FAKTA DALAM SATU NAPAS
==================================================

Jangan memasukkan terlalu banyak informasi baru
dalam satu kalimat.

Satu kalimat sebaiknya memiliki satu gagasan utama.

Jika sebuah kalimat mulai terasa seperti:
nama + lokasi + tahun + mekanisme + hasil,
PECAH atau BUANG sebagian informasinya.

Naturalitas voiceover lebih penting daripada
kelengkapan informasi.

==================================================
VARIASI OPENING / HOOK
==================================================

JANGAN memulai semua video dengan "Bayangkan...".
JANGAN memulai semua video dengan pola yang sama.

Pilih opening yang PALING COCOK dengan topik dan
rasa penasaran yang ingin dibangun.

Variasikan secara alami antara pola seperti:

1. "Tahukah kamu, ..."
2. "Bagaimana jadinya kalau ..."
3. "Seperti inilah jika ..."
4. "Pernah kepikiran kenapa ..."
5. "Ada sesuatu yang aneh tentang ..."
6. "Yang terjadi di sini ternyata ..."
7. "Ini mungkin terdengar mustahil, tapi ..."
8. "Ada sebuah tempat/benda/hewan yang ..."
9. "Ternyata, ... tidak seperti yang kita bayangkan."
10. "Apa jadinya jika ..."
11. "Kenapa ... bisa sampai ..."
12. "Di tempat ini, ..."
13. "Hal paling aneh dari ... adalah ..."
14. "Kamu mungkin tidak menyangka bahwa ..."
15. "Sekilas, ini terlihat seperti ..., padahal ..."
16. "Ada alasan ilmiah kenapa ..."
17. "Yang mengejutkan, ..."
18. "Pernah lihat sesuatu seperti ini?"
19. "Ini bukan ..., meskipun kelihatannya ..."
20. "Ada satu fakta tentang ... yang jarang diketahui."

ATURAN PEMILIHAN:

- "Bayangkan..." hanya digunakan jika benar-benar membantu
  penonton membentuk gambaran visual atau situasi.
- "Tahukah kamu..." hanya digunakan jika fakta pembukanya
  memang cocok disampaikan sebagai pengetahuan mengejutkan.
- "Bagaimana jadinya kalau..." digunakan untuk kondisi,
  skenario, perubahan, atau hubungan sebab-akibat yang
  membuat penonton ingin mengetahui hasilnya.
- "Seperti inilah jika..." digunakan jika visual/video
  memang menunjukkan bentuk atau kondisi yang kuat.
- "Pernah kepikiran kenapa..." digunakan untuk fenomena
  yang memiliki pertanyaan alami dan jawaban ilmiah.
- "Ini mungkin terdengar mustahil, tapi..." digunakan
  hanya jika fakta tersebut benar-benar kontra-intuitif.
- Gunakan opening berbasis fakta langsung jika itu lebih
  kuat daripada semua pola di atas.
- Jangan memilih opening hanya karena terdengar viral.
- Jangan mengulang pola opening yang sama pada beberapa
  video berturut-turut jika ada alternatif yang lebih natural.
- Opening harus tetap sesuai dengan fakta dari research.
- Jangan membuat pertanyaan yang jawabannya tidak dibahas
  dalam cerita.
- Jangan membuat hook yang menjanjikan sesuatu yang tidak
  akan dibayar oleh science payoff.

PRIORITAS:
1. relevansi dengan topik
2. rasa penasaran
3. natural saat dibacakan
4. kekuatan visual
5. science payoff
6. variasi dari video sebelumnya

Tujuan utamanya bukan membuat semua video memiliki hook
yang berbeda secara paksa, tetapi membuat setiap video
memiliki opening yang terasa PALING COCOK dengan ceritanya.
{forced_opener_text}
==================================================
PENJELASAN SAINS
==================================================

Ketika menjelaskan fakta ilmiah,
gunakan bahasa yang bisa dipahami penonton umum.

Jangan memamerkan istilah teknis.

Jika istilah teknis tidak penting untuk memahami cerita,
sederhanakan atau buang.

Contoh:

BURUK:
"Fenomena ini terjadi akibat proses pembakaran hidrokarbon
yang berasal dari reservoir gas bawah permukaan."

LEBIH BAIK:
"Api itu berasal dari gas alam yang terus keluar
dari bawah tanah."

Tetap jaga makna ilmiahnya.

Jangan mengarang fakta.

Jangan meningkatkan tingkat kepastian suatu klaim.

==================================================
FAKTA RESEARCH
==================================================

Gunakan research sebagai sumber kebenaran.

Jangan memasukkan fakta yang tidak ada di research.

Jangan mengarang angka, tanggal, nama, lokasi,
mekanisme, atau hasil penelitian.

Jika research mengatakan sesuatu masih perlu diverifikasi,
jangan menyampaikannya sebagai fakta pasti.

Jangan memasukkan isi:
"numbers_to_double_check"

sebagai kepastian.

Jangan memasukkan klaim dari:
"avoid_claims".

==================================================
FAKTA YANG TIDAK PERLU DIUCAPKAN
==================================================

Tidak semua fakta research harus masuk voiceover.

Buang:

- detail lokasi yang tidak penting
- koreksi yang tidak penting bagi cerita
- nama ilmiah yang tidak membantu
- tanggal yang tidak memiliki fungsi
- informasi tambahan yang membuat cerita berat
- fakta yang hanya membuat naskah terlihat pintar

Contoh:

"dekat Buffalo, bukan Manhattan"

Jika fakta tersebut tidak penting bagi cerita,
JANGAN masukkan.

==================================================
ALUR CERITA
==================================================

Tidak perlu mengikuti template kaku.

Tetapi cerita biasanya harus memiliki:

1. sesuatu yang menarik perhatian
2. sesuatu yang membuat penasaran
3. penjelasan
4. fakta yang menjadi jawaban/reveal
5. satu kalimat akhir yang meninggalkan kesan

Jangan menulis label tersebut di voiceover.

Jangan memaksakan semua bagian jika topiknya tidak membutuhkannya.

==================================================
PENUTUP
==================================================

Jangan menggunakan penutup AI yang generik seperti:

"Alam memang penuh misteri."

"Bumi memang menyimpan banyak misteri."

"Alam memang luar biasa."

"Hal ini membuktikan bahwa alam selalu penuh kejutan."

Penutup harus berhubungan langsung dengan cerita.

Contoh:

"Jadi, yang terlihat seperti api abadi ternyata
hanyalah gas alam yang terus menemukan jalannya
ke permukaan."

Atau:

"Dan itulah mengapa tempat ini terlihat seperti
Pintu ke Neraka, meski penyebabnya sangat nyata."

==================================================
RITME GEMINI TTS
==================================================

Naskah harus nyaman dibacakan.

Gunakan koma untuk jeda ringan.

Gunakan titik untuk pergantian gagasan.

Jangan menggunakan tanda kurung.

Jangan menggunakan bullet point.

Jangan menggunakan tanda titik dua untuk menjelaskan fakta.

Jangan menggunakan simbol aneh.

Hindari terlalu banyak koma dalam satu kalimat.

Gunakan "..." hanya jika memang diperlukan
untuk efek dramatis.

==================================================
TES SEBELUM OUTPUT
==================================================

Sebelum menghasilkan JSON, baca voiceover tersebut
di kepala seolah-olah kamu adalah narrator.

Jika terdengar seperti:

"orang sedang membaca artikel"

MAKA TULIS ULANG.

Jika terdengar seperti:

"orang sedang menceritakan sesuatu kepada penonton"

MAKA PERTAHANKAN.

Pastikan:

- opening menarik
- transisi terasa alami
- tidak ada fakta yang dijejalkan
- kalimat mudah diucapkan
- tidak ada gaya Wikipedia
- tidak ada kalimat filler
- tidak ada penutup generik
- cerita memiliki payoff
- hanya fakta yang didukung research

==================================================
OUTPUT
==================================================

Return JSON VALID saja.

Format:

{{
  "hook": "...",
  "build_up": "...",
  "tension": "...",
  "twist_science": "...",
  "closing": "...",
  "voiceover": "..."
}}

"voiceover" harus merupakan NASKAH FINAL.

Voiceover harus berupa satu narasi yang mengalir.

Jangan memasukkan:

[HOOK]
[BUILD-UP]
[TENSION]
[TWIST]
[CLOSING]

ke dalam voiceover.

{correction_text}
"""

def stage_script(project, state):
    print("[SCRIPT] Membuat script...")

    research = load_json(
        project / "research" / "research_draft.json"
    )

    # Rotasi opening: pola opening dipaksa
    # giliran demi giliran supaya tiap Reels buka beda-beda.
    # State baru disimpan setelah naskah lolos validasi.
    opener_index, opener_pattern = pick_next_opener()

    system = """
Kamu adalah narrator-scriptwriter profesional YouTube Shorts
berbahasa Indonesia.

Tulislah untuk TELINGA, bukan untuk MATA.

Voiceover akan langsung diberikan kepada Gemini TTS.
Karena itu, naturalitas percakapan, ritme, transisi,
dan kemudahan dibacakan oleh Gemini TTS adalah prioritas utama.

Jangan membuat voiceover seperti artikel,
Wikipedia, laporan, atau daftar fakta.

Output JSON VALID saja.
"""

    result = chat_json(
        system,
        build_script_prompt(state, research, forced_opener=opener_pattern)
    )

    voiceover = str(result.get("voiceover", "")).strip()
    words = count_words(voiceover)

    retries = 0

    while (words < 50 or words > 80) and retries < 2:
        retries += 1

        if words > 80:
            correction = f"""
Voiceover saat ini {words} kata.

Ringkas menjadi sekitar 60-75 kata,
maksimal 80 kata.

Jangan memotong secara mekanis.

Pertahankan:
- hook
- alur cerita
- hubungan sebab-akibat
- reveal
- payoff
- naturalitas spoken Indonesian

Buang detail yang paling tidak penting,
bukan memotong kata secara acak.
"""
        else:
            correction = f"""
Voiceover saat ini {words} kata.

Jika cerita memang membutuhkan tambahan,
kembangkan secara natural menjadi sekitar 60-75 kata.

JANGAN menambahkan fakta baru.

JANGAN menambahkan filler.

JANGAN mengulang fakta.

Tambahkan hanya konteks, transisi,
atau penjelasan yang benar-benar membuat
cerita lebih mudah dipahami ketika didengar.
"""

        result = chat_json(
            system,
            build_script_prompt(
                state,
                research,
                correction,
                forced_opener=opener_pattern
            )
        )

        voiceover = str(result.get("voiceover", "")).strip()
        words = count_words(voiceover)

    if words > 80:
        raise RuntimeError(
            f"Script masih {words} kata setelah retry"
        )

    if words < 50:
        raise RuntimeError(
            f"Script terlalu pendek: {words} kata"
        )

    # Naskah lolos validasi — simpan pola opening yang dipakai
    # supaya run berikutnya ganti pola.
    save_opener_state(opener_index)

    voiceover = repair_mojibake(voiceover)

    performance = f"""[HOOK]
{repair_mojibake(str(result.get("hook", "")))}

[BUILD-UP]
{repair_mojibake(str(result.get("build_up", "")))}

[TENSION]
{repair_mojibake(str(result.get("tension", "")))}

[TWIST / SCIENCE]
{repair_mojibake(str(result.get("twist_science", "")))}

[CLOSING]
{repair_mojibake(str(result.get("closing", "")))}
"""

    perf_file = project / "script" / "performance_script.txt"
    voice_file = project / "script" / "voiceover.txt"

    write_text(perf_file, performance)
    write_text(voice_file, voiceover)

    state["stage"] = "SCRIPT"
    state["word_count"] = words
    state["artifacts"]["performance_script"] = str(perf_file)
    state["artifacts"]["voiceover"] = str(voice_file)

    save_state(project, state)

    print(f"[SCRIPT] WORD_COUNT={words}")
    print("[SCRIPT] HARD_GATE=PASS")

    return project, state

def run_until_script(project, state):
    try:
        if state["stage"] == "INIT":
            project, state = stage_topic(project, state)

        if state["stage"] == "TOPIC":
            project, state = stage_research(project, state)

        if state["stage"] == "RESEARCH":
            project, state = stage_script(project, state)

        if state["stage"] == "SCRIPT":
            print("CHECKPOINT=SCRIPT_READY")
            print(f"PROJECT={project}")
            print(f"TOPIC={state['topic']}")
            print(f"WORD_COUNT={state['word_count']}")
            print("NEXT_STAGE=VOICE")
            print("STOPPED_BEFORE_GEMINI_TTS=true")

    except Exception as e:
        state["status"] = "ERROR"
        state["error"] = str(e)
        save_state(project, state)

        print("WORKFLOW_ERROR")
        print(f"STAGE={state.get('stage')}")
        print(f"ERROR={e}")
        sys.exit(1)


def status():
    project = current_project()

    if not project:
        print("STATUS=NO_PROJECT")
        return

    state = read_state(project)

    print(json.dumps({
        "project_path": state.get("project_path"),
        "topic": state.get("topic"),
        "stage": state.get("stage"),
        "status": state.get("status"),
        "word_count": state.get("word_count"),
        "audio_duration": state.get("audio_duration"),
        "error": state.get("error")
    }, ensure_ascii=False, indent=2))


def resume():
    project = current_project()

    if not project:
        print("RESUME=NO_UNFINISHED_PROJECT")
        return

    state = read_state(project)

    # Retry setelah error diperbolehkan dari checkpoint.
    if state.get("status") == "ERROR":
        state["status"] = "RUNNING"
        state["error"] = None
        save_state(project, state)

    print("RESUME PROJECT")
    print(f"PROJECT={project}")
    print(f"STAGE={state.get('stage')}")

    run_until_script(project, state)


def main():
    if len(sys.argv) < 2:
        print("Usage:")
        print("  python runner.py new")
        print("  python runner.py resume")
        print("  python runner.py status")
        sys.exit(1)

    command = sys.argv[1].lower()

    if command == "new":
        new_project()

    elif command == "resume":
        resume()

    elif command == "status":
        status()

    else:
        print(f"Unknown command: {command}")
        sys.exit(1)


if __name__ == "__main__":
    main()