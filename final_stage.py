import json
import math
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
CURRENT_FILE = BASE / "current_project.txt"
CONFIG_FILE = BASE / "config.json"


def _cfg_path(value):
    """Resolve a config path: absolute stays absolute, relative is
    resolved against the repo root (BASE), not the caller's CWD."""
    p = Path(value)
    return p if p.is_absolute() else BASE / p

FPS = 30
WIDTH = 1080
HEIGHT = 1920

IMAGE_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".avif"
}

# ---------------------------------------------------------
# BACKGROUND MUSIC (BGM)
# ---------------------------------------------------------
# Background music is OPTIONAL. Set BGM_FILE to a royalty-free music
# file you own the rights to (e.g. from the YouTube Audio Library).
# If BGM_FILE is unset, the video renders with voiceover only.
_BGM_ENV = (os.environ.get("BGM_FILE") or "").strip()
BGM_FILE = Path(_BGM_ENV) if _BGM_ENV else None
BGM_START_SEC = 160.0       # 02:40
BGM_VOLUME = 0.12           # 12% dari level asli
BGM_FADE_IN_SEC = 1.0
BGM_FADE_OUT_SEC = 2.0


def load_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path, data):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")

    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(
            data,
            f,
            ensure_ascii=False,
            indent=2
        )

    tmp.replace(path)


def current_project():
    if not CURRENT_FILE.exists():
        raise RuntimeError(
            "CURRENT_PROJECT_NOT_FOUND"
        )

    project = Path(
        CURRENT_FILE.read_text(
            encoding="utf-8"
        ).strip()
    )

    if not project.exists():
        raise RuntimeError(
            f"PROJECT_NOT_FOUND={project}"
        )

    return project


def run(cmd, label):
    print(f"{label}=START")

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        print(f"{label}=FAIL")

        if result.stdout.strip():
            print(
                "STDOUT=" +
                result.stdout[-2000:]
            )

        if result.stderr.strip():
            print(
                "STDERR=" +
                result.stderr[-4000:]
            )

        raise RuntimeError(
            f"{label}_FAILED"
        )

    print(f"{label}=OK")

    return result


def ffprobe_json(path):
    result = run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries",
            "format=duration,size:"
            "stream=index,codec_type,codec_name,"
            "width,height,avg_frame_rate",
            "-of", "json",
            str(path)
        ],
        "FFPROBE"
    )

    return json.loads(
        result.stdout
    )


def ffprobe_duration(path):
    data = ffprobe_json(path)

    return float(
        data["format"]["duration"]
    )


def find_image(scene_dir):
    scene_dir = Path(scene_dir)

    if not scene_dir.exists():
        return None

    # Prioritas mutlak: hcnsec.png adalah hasil generate yang sah.
    # JANGAN pilih file terbesar: regen_scene.py menyimpan gambar lama
    # sebagai hcnsec.old.png, dan file lama itu sering LEBIH BESAR
    # (lebih banyak noise/detail gelap) sehingga sort-by-size memilih
    # gambar gelap yang justru mau diganti. Bug ini membuat regen
    # tampak berhasil (mean naik) tapi render tetap memakai file lama.
    primary = scene_dir / "hcnsec.png"
    if primary.is_file() and primary.stat().st_size > 5000:
        return primary

    candidates = []

    for file in scene_dir.iterdir():
        if (
            file.is_file()
            and file.suffix.lower() in IMAGE_EXTS
            and file.stat().st_size > 5000
            and not file.name.lower().endswith(".old.png")
        ):
            candidates.append(file)

    if not candidates:
        return None

    candidates.sort(
        key=lambda p: p.stat().st_size,
        reverse=True
    )

    return candidates[0]


def normalize_scene_durations(
    scenes,
    audio_duration
):
    durations = []

    for scene in scenes:
        try:
            d = float(
                scene.get(
                    "duration_sec",
                    1
                )
            )
        except Exception:
            d = 1

        durations.append(
            max(d, 0.5)
        )

    total = sum(durations)

    if total <= 0:
        durations = [
            audio_duration / len(scenes)
        ] * len(scenes)

    else:
        factor = (
            audio_duration /
            total
        )

        durations = [
            d * factor
            for d in durations
        ]

    # Hindari error rounding.
    difference = (
        audio_duration -
        sum(durations)
    )

    durations[-1] += difference

    return durations


def motion_filter(
    motion,
    frame_count
):
    """
    Cinematic motion for still Gemini images.

    The visual stage supplies a 9:16 image. This stage turns it into a
    moving-camera shot using FFmpeg zoom/pan. No AI video API is required.

    Supported motions:
      slow_zoom_in
      slow_zoom_out
      pan_left_to_right
      pan_right_to_left
      push_in
      drift_up
      drift_down
      orbit_left
      orbit_right
    """

    base = (
        "scale=1440:2560:"
        "force_original_aspect_ratio=increase,"
        "crop=1440:2560"
    )

    n = max(frame_count - 1, 1)

    if motion == "slow_zoom_out":
        zp = (
            "zoompan="
            "z='max(1.16-0.00045*on,1.02)':"
            "x='iw/2-(iw/zoom/2)':"
            "y='ih/2-(ih/zoom/2)':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "pan_left_to_right":
        zp = (
            "zoompan="
            "z='1.10':"
            f"x='(iw-iw/zoom)*on/{n}':"
            "y='ih/2-(ih/zoom/2)':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "pan_right_to_left":
        zp = (
            "zoompan="
            "z='1.10':"
            f"x='(iw-iw/zoom)*(1-on/{n})':"
            "y='ih/2-(ih/zoom/2)':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "push_in":
        zp = (
            "zoompan="
            "z='min(1.02+0.00075*on,1.20)':"
            "x='iw/2-(iw/zoom/2)':"
            "y='ih/2-(ih/zoom/2)':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "drift_up":
        zp = (
            "zoompan="
            "z='1.08':"
            "x='iw/2-(iw/zoom/2)':"
            f"y='(ih-ih/zoom)*(1-on/{n})':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "drift_down":
        zp = (
            "zoompan="
            "z='1.08':"
            "x='iw/2-(iw/zoom/2)':"
            f"y='(ih-ih/zoom)*on/{n}':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "orbit_left":
        zp = (
            "zoompan="
            "z='min(1.04+0.00035*on,1.10)':"
            f"x='(iw-iw/zoom)*(1-on/{n})':"
            f"y='(ih-ih/zoom)*(0.35+0.30*on/{n})':"
            "d=1:s=1080x1920:fps=30"
        )

    elif motion == "orbit_right":
        zp = (
            "zoompan="
            "z='min(1.04+0.00035*on,1.10)':"
            f"x='(iw-iw/zoom)*(0.05+0.90*on/{n})':"
            f"y='(ih-ih/zoom)*(0.65-0.30*on/{n})':"
            "d=1:s=1080x1920:fps=30"
        )

    else:
        zp = (
            "zoompan="
            "z='min(1.01+0.00050*on,1.11)':"
            "x='iw/2-(iw/zoom/2)':"
            "y='ih/2-(ih/zoom/2)':"
            "d=1:s=1080x1920:fps=30"
        )

    return (
        base + "," + zp +
        ",eq=contrast=1.02:saturation=1.03,"
        "unsharp=5:5:0.35:5:5:0,"
        "format=yuv420p"
    )



def render_scene(
    image,
    output,
    duration,
    motion,
    scene_no
):
    frame_count = max(
        int(
            math.ceil(
                duration * FPS
            )
        ),
        1
    )

    vf = motion_filter(
        motion,
        frame_count
    )

    print(
        f"SCENE_{scene_no:02d}_IMAGE="
        f"{image.name}"
    )

    print(
        f"SCENE_{scene_no:02d}_DURATION="
        f"{duration:.3f}"
    )

    print(
        f"SCENE_{scene_no:02d}_MOTION="
        f"{motion}"
    )

    print(
        f"SCENE_{scene_no:02d}_MOTION_ENGINE=FFMPEG_CINEMATIC"
    )

    run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel", "error",

            "-loop", "1",
            "-framerate", str(FPS),
            "-i", str(image),

            "-t", f"{duration:.6f}",

            "-vf", vf,

            "-an",

            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "18",

            "-pix_fmt", "yuv420p",

            "-r", str(FPS),

            str(output)
        ],
        f"SCENE_{scene_no:02d}_RENDER"
    )

    if (
        not output.exists()
        or output.stat().st_size < 10000
    ):
        raise RuntimeError(
            f"SCENE_{scene_no:02d}_INVALID"
        )


def make_concat_file(
    clips,
    path
):
    lines = []

    for clip in clips:
        safe = str(
            clip.resolve()
        ).replace(
            "\\",
            "/"
        )

        safe = safe.replace(
            "'",
            "'\\''"
        )

        lines.append(
            f"file '{safe}'"
        )

    path.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8"
    )


def append_history(
    history_file,
    topic,
    project
):
    history_file.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    if history_file.exists():
        existing = history_file.read_text(
            encoding="utf-8",
            errors="ignore"
        )
    else:
        existing = ""

    project_text = str(project)

    # Jangan duplicate kalau script dipanggil ulang.
    if (
        topic.lower()
        in existing.lower()
        and project_text.lower()
        in existing.lower()
    ):
        print(
            "HISTORY_ALREADY_PRESENT=true"
        )
        return

    from datetime import datetime

    line = (
        f"{datetime.now():%Y-%m-%d} | "
        f"{topic} | "
        f"{project}\n"
    )

    with open(
        history_file,
        "a",
        encoding="utf-8"
    ) as f:
        f.write(line)

    print(
        "HISTORY_UPDATED=true"
    )


def verify_final(
    final_file,
    audio_duration
):
    data = ffprobe_json(
        final_file
    )

    streams = data.get(
        "streams",
        []
    )

    video_streams = [
        s for s in streams
        if s.get(
            "codec_type"
        ) == "video"
    ]

    audio_streams = [
        s for s in streams
        if s.get(
            "codec_type"
        ) == "audio"
    ]

    subtitle_streams = [
        s for s in streams
        if s.get(
            "codec_type"
        ) == "subtitle"
    ]

    if len(video_streams) != 1:
        raise RuntimeError(
            "FINAL_VIDEO_STREAM_INVALID"
        )

    if len(audio_streams) < 1:
        raise RuntimeError(
            "FINAL_AUDIO_STREAM_MISSING"
        )

    if subtitle_streams:
        raise RuntimeError(
            "FINAL_SUBTITLE_STREAM_FOUND"
        )

    video = video_streams[0]
    audio = audio_streams[0]

    width = int(
        video.get(
            "width",
            0
        )
    )

    height = int(
        video.get(
            "height",
            0
        )
    )

    if (
        width != WIDTH
        or height != HEIGHT
    ):
        raise RuntimeError(
            f"FINAL_RESOLUTION_INVALID="
            f"{width}x{height}"
        )

    if video.get(
        "codec_name"
    ) != "h264":
        raise RuntimeError(
            "FINAL_VIDEO_CODEC_NOT_H264"
        )

    if audio.get(
        "codec_name"
    ) != "aac":
        raise RuntimeError(
            "FINAL_AUDIO_CODEC_NOT_AAC"
        )

    final_duration = float(
        data["format"]["duration"]
    )

    # Durasi final harus mengikuti voiceover yang dipilih.
    if abs(
        final_duration -
        audio_duration
    ) > 1.0:
        raise RuntimeError(
            "FINAL_DURATION_AUDIO_MISMATCH="
            f"{final_duration:.2f} vs "
            f"{audio_duration:.2f}"
        )

    print(
        "FINAL_VERIFY=PASS"
    )

    print(
        f"FINAL_RESOLUTION="
        f"{width}x{height}"
    )

    print(
        f"FINAL_VIDEO_CODEC="
        f"{video.get('codec_name')}"
    )

    print(
        f"FINAL_AUDIO_CODEC="
        f"{audio.get('codec_name')}"
    )

    print(
        f"FINAL_DURATION="
        f"{final_duration:.2f}"
    )

    return final_duration



def _find_text_value(obj, keys):
    """
    Cari teks narasi secara fleksibel dari scene_plan.json.
    Tidak mengubah storyboard; hanya mengambil field yang memang sudah ada.
    """
    keys = {str(k).lower() for k in keys}

    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key).lower() in keys and isinstance(value, str):
                value = value.strip()
                if value:
                    return value

        for value in obj.values():
            found = _find_text_value(value, keys)
            if found:
                return found

    elif isinstance(obj, list):
        for value in obj:
            found = _find_text_value(value, keys)
            if found:
                return found

    return ""


def _srt_timestamp(seconds):
    seconds = max(0.0, float(seconds))
    total_ms = int(round(seconds * 1000))

    hours = total_ms // 3600000
    total_ms %= 3600000
    minutes = total_ms // 60000
    total_ms %= 60000
    secs = total_ms // 1000
    millis = total_ms % 1000

    return (
        f"{hours:02d}:{minutes:02d}:{secs:02d},"
        f"{millis:03d}"
    )


def _clean_subtitle_text(value):
    """
    Bersihkan teks untuk subtitle.
    Tidak mengubah isi secara substantif; hanya whitespace dan marker.
    """
    if not isinstance(value, str):
        return ""

    text = value.strip()

    if not text:
        return ""

    # Hapus marker markdown umum, tetapi pertahankan kata-katanya.
    text = text.replace("```", " ")
    text = text.replace("\r", " ")
    text = text.replace("\n", " ")

    return " ".join(text.split())


def _extract_text_from_json(obj, preferred_keys):
    """
    Cari teks narasi/script secara rekursif dari JSON.
    """
    preferred_keys = {
        str(k).lower()
        for k in preferred_keys
    }

    if isinstance(obj, dict):
        # Prioritaskan key yang memang kemungkinan berisi narasi.
        for key, value in obj.items():
            if (
                str(key).lower() in preferred_keys
                and isinstance(value, str)
            ):
                cleaned = _clean_subtitle_text(value)
                if cleaned:
                    return cleaned

        for value in obj.values():
            found = _extract_text_from_json(
                value,
                preferred_keys
            )
            if found:
                return found

    elif isinstance(obj, list):
        for value in obj:
            found = _extract_text_from_json(
                value,
                preferred_keys
            )
            if found:
                return found

    return ""


def _split_subtitle_sentences(text):
    """
    Pecah narasi menjadi caption pendek untuk Shorts.

    Target utama:
      - 3-4 kata per caption
      - 1 baris
      - tidak membuat caption raksasa
    Jika sebuah kalimat sangat pendek, jumlah katanya boleh <3.
    """

    import re

    text = _clean_subtitle_text(text)

    if not text:
        return []

    # Pecah berdasarkan tanda baca agar ritme subtitle tetap natural.
    sentences = re.split(
        r"(?<=[.!?])\s+",
        text
    )

    chunks = []

    for sentence in sentences:
        words = sentence.split()

        if not words:
            continue

        # Pecah menjadi grup 3-4 kata.
        #
        # Strategi:
        #   8 -> 4 + 4
        #   7 -> 4 + 3
        #   6 -> 3 + 3
        #   5 -> 3 + 2
        #   4 -> 4
        #
        # Untuk sisa 1-2 kata, digabung ke grup sebelumnya jika masih
        # lebih natural daripada membuat caption satu-dua kata.
        while len(words) > 4:
            remaining = len(words)

            if remaining == 5:
                take = 3
            elif remaining == 6:
                take = 3
            else:
                # Ambil 4 jika sisanya masih minimal 3.
                take = 4 if (remaining - 4) >= 3 else 3

            chunks.append(
                " ".join(words[:take])
            )
            words = words[take:]

        if words:
            chunks.append(
                " ".join(words)
            )

    return chunks


def _find_narration_source(project):
    """
    Cari sumber narasi dari output stage sebelumnya.

    Prioritas:
      1. file bernama script/narration/voiceover
      2. JSON dengan field narration/script/voiceover
      3. TXT/MD dengan isi narasi

    Tidak mengambil file dari images/motion/output/subtitles.
    """
    project = Path(project)

    excluded = {
        "images",
        "motion",
        "output",
        "subtitles",
        "captions",
        "__pycache__",
    }

    preferred_names = (
        "script.json",
        "script_stage.json",
        "script.txt",
        "script.md",
        "narration.txt",
        "narration.md",
        "voiceover.txt",
        "voiceover.md",
        "voiceover_script.txt",
        "story_script.txt",
    )

    preferred_keys = (
        "narration",
        "narration_text",
        "voiceover",
        "voiceover_text",
        "script",
        "script_text",
        "spoken_text",
        "dialogue",
        "text",
        "content",
    )

    # Pass 1: nama file paling jelas.
    for name in preferred_names:
        for candidate in project.rglob(name):
            if not candidate.is_file():
                continue

            if any(
                part.lower() in excluded
                for part in candidate.parts
            ):
                continue

            if candidate.stat().st_size < 20:
                continue

            try:
                if candidate.suffix.lower() == ".json":
                    data = load_json(candidate)
                    found = _extract_text_from_json(
                        data,
                        preferred_keys
                    )
                else:
                    found = _clean_subtitle_text(
                        candidate.read_text(
                            encoding="utf-8-sig",
                            errors="ignore"
                        )
                    )
            except Exception:
                continue

            if len(found.split()) >= 5:
                print(
                    f"SUBTITLE_SOURCE={candidate}"
                )
                return found

    # Pass 2: JSON lain yang memiliki field narasi.
    for candidate in project.rglob("*.json"):
        if any(
            part.lower() in excluded
            for part in candidate.parts
        ):
            continue

        try:
            data = load_json(candidate)
            found = _extract_text_from_json(
                data,
                preferred_keys
            )
        except Exception:
            continue

        if len(found.split()) >= 8:
            print(
                f"SUBTITLE_SOURCE={candidate}"
            )
            return found

    # Pass 3: text/markdown lain.
    for pattern in ("*.txt", "*.md"):
        for candidate in project.rglob(pattern):
            if any(
                part.lower() in excluded
                for part in candidate.parts
            ):
                continue

            try:
                found = _clean_subtitle_text(
                    candidate.read_text(
                        encoding="utf-8-sig",
                        errors="ignore"
                    )
                )
            except Exception:
                continue

            if len(found.split()) >= 12:
                print(
                    f"SUBTITLE_SOURCE={candidate}"
                )
                return found

    return ""


def build_scene_subtitle_file(project, scenes, durations):
    """
    Buat SRT otomatis.

    Sumber diprioritaskan:
      1. narration/script di scene_plan
      2. file script/narration/voiceover dari project
      3. jika tidak ditemukan, return None.

    Jika sumber hanya berupa satu script penuh, caption dibagi
    proporsional berdasarkan jumlah kata agar sinkron dengan audio.
    """
    subtitle_dir = Path(project) / "subtitles"
    subtitle_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    output = (
        subtitle_dir /
        "auto_subtitles.srt"
    )

    subtitle_keys = (
        "narration",
        "narration_text",
        "voiceover",
        "voiceover_text",
        "subtitle",
        "caption",
        "text",
    )

    # ---------------------------------------------------------
    # 1. Coba narasi per-scene dari scene_plan.
    # ---------------------------------------------------------

    scene_texts = []

    for scene in scenes:
        value = _find_text_value(
            scene,
            subtitle_keys
        )

        value = _clean_subtitle_text(value)

        scene_texts.append(value)

    has_scene_text = any(
        len(x.split()) >= 2
        for x in scene_texts
    )

    # ---------------------------------------------------------
    # 2. Kalau scene_plan kosong, cari script output stage.
    # ---------------------------------------------------------

    if not has_scene_text:
        full_script = _find_narration_source(
            project
        )

        if full_script:
            chunks = _split_subtitle_sentences(
                full_script
            )

            if chunks:
                # Bagi caption ke total durasi audio secara
                # proporsional terhadap jumlah kata.
                total_words = sum(
                    len(x.split())
                    for x in chunks
                )

                if total_words <= 0:
                    return None

                entries = []
                cursor = 0.0

                for index, chunk in enumerate(chunks):
                    words = len(chunk.split())

                    duration = (
                        float(sum(durations))
                        * words
                        / total_words
                    )

                    # Hindari caption terlalu cepat atau terlalu lama.
                    duration = max(
                        0.80,
                        min(duration, 2.60)
                    )

                    start = cursor
                    end = min(
                        float(sum(durations)),
                        cursor + duration
                    )

                    if end <= start:
                        continue

                    entries.append(
                        (
                            len(entries) + 1,
                            start,
                            end,
                            chunk,
                        )
                    )

                    cursor = end

                    if cursor >= sum(durations):
                        break

            else:
                entries = []

        else:
            entries = []
    else:
        # -----------------------------------------------------
        # 3. Narasi memang tersedia per-scene.
        # -----------------------------------------------------
        entries = []
        cursor = 0.0

        for index, text in enumerate(
            scene_texts
        ):
            start = cursor
            end = (
                cursor +
                float(durations[index])
            )

            cursor = end

            if not text:
                continue

            # Pecah caption panjang dalam scene menjadi beberapa
            # caption, proporsional terhadap jumlah kata.
            chunks = _split_subtitle_sentences(
                text
            )

            if not chunks:
                continue

            total_words = sum(
                len(x.split())
                for x in chunks
            )

            local_cursor = start
            scene_duration = end - start

            for chunk in chunks:
                words = len(chunk.split())

                chunk_duration = max(
                    0.80,
                    min(
                        2.60,
                        scene_duration *
                        words /
                        max(total_words, 1)
                    )
                )

                chunk_end = min(
                    end,
                    local_cursor + chunk_duration
                )

                if chunk_end <= local_cursor:
                    continue

                entries.append(
                    (
                        len(entries) + 1,
                        local_cursor,
                        chunk_end,
                        chunk,
                    )
                )

                local_cursor = chunk_end

    if not entries:
        return None

    lines = []

    for number, start, end, subtitle_text in entries:
        lines.extend([
            str(number),
            f"{_srt_timestamp(start)} --> {_srt_timestamp(end)}",
            subtitle_text,
            "",
        ])

    output.write_text(
        "\n".join(lines),
        encoding="utf-8-sig",
    )

    print(
        f"SUBTITLE_ENTRIES={len(entries)}"
    )

    return output


def find_existing_srt(project):
    """
    Jika tahap sebelumnya sudah menghasilkan SRT, gunakan itu.
    """
    project = Path(project)

    candidates = [
        project / "subtitles" / "subtitles.srt",
        project / "subtitles" / "captions.srt",
        project / "subtitles" / "voiceover.srt",
        project / "subtitles" / "auto_subtitles.srt",
        project / "captions" / "subtitles.srt",
        project / "captions" / "captions.srt",
        project / "audio" / "voiceover_gemini.srt",
        project / "voiceover_gemini.srt",
        project / "audio" / "voiceover_andra.srt",
        project / "voiceover_andra.srt",
        project / "subtitles.srt",
    ]

    for candidate in candidates:
        if candidate.exists() and candidate.stat().st_size > 20:
            return candidate

    # Fallback: cari SRT lain di project, tetapi jangan mengambil file
    # dari motion/output agar hasil render tidak dipakai sebagai sumber.
    for candidate in project.rglob("*.srt"):
        parts = {p.lower() for p in candidate.parts}

        if "motion" in parts or "output" in parts:
            continue

        if candidate.stat().st_size > 20:
            return candidate

    return None


def escape_subtitles_filename(path):
    """
    Escape path Windows untuk FFmpeg subtitles/libass.
    """
    value = str(Path(path).resolve()).replace("\\", "/")
    value = value.replace(":", r"\:")
    value = value.replace("'", r"\'")
    value = value.replace("[", r"\[")
    value = value.replace("]", r"\]")
    return value

def main():
    config = load_json(
        CONFIG_FILE
    )

    project = current_project()

    state_file = (
        project /
        "state.json"
    )

    # prerender_scenes.py menulis "preplan.json", sedangkan stage lama
    # memakai "scene_plan.json". Terima keduanya supaya render tidak gagal
    # hanya karena beda nama file.
    plan_candidates = [
        project / "storyboard" / "scene_plan.json",
        project / "storyboard" / "preplan.json",
    ]
    plan_file = next(
        (p for p in plan_candidates if p.exists()),
        plan_candidates[0],
    )

    # ---------------------------------------------------------
    # VOICEOVER INPUT
    # ---------------------------------------------------------
    # Prioritas audio Gemini. File legacy tetap didukung.
    audio_candidates = [
        project / "audio" / "voiceover_gemini.mp3",
        project / "audio" / "voiceover_gemini.wav",
        project / "audio" / "voiceover_andra.mp3",
        project / "audio" / "voiceover_andra.wav",
        project / "audio" / "voiceover.mp3",
        project / "audio" / "voiceover.wav",
    ]

    audio_file = next(
        (
            candidate
            for candidate in audio_candidates
            if candidate.exists()
            and candidate.is_file()
            and candidate.stat().st_size > 10000
        ),
        None,
    )

    images_dir = (
        project /
        "images"
    )

    motion_dir = (
        project /
        "motion"
    )

    output_dir = (
        project /
        "output"
    )

    final_file = (
        output_dir /
        "final.mp4"
    )

    if not state_file.exists():
        raise RuntimeError(
            "STATE_NOT_FOUND"
        )

    if not plan_file.exists():
        raise RuntimeError(
            "SCENE_PLAN_NOT_FOUND"
        )

    if audio_file is None:
        checked = "\n".join(
            f"  - {candidate}"
            for candidate in audio_candidates
        )
        raise RuntimeError(
            "VOICE_AUDIO_NOT_FOUND\n"
            "Checked candidates:\n"
            f"{checked}"
        )

    print(f"AUDIO_FILE={audio_file}")
    print(f"AUDIO_FILE_SIZE={audio_file.stat().st_size}")

    if BGM_FILE is not None and not BGM_FILE.exists():
        raise RuntimeError(
            f"BGM_FILE_NOT_FOUND={BGM_FILE}"
        )

    if BGM_FILE is not None:
        print(f"BGM_FILE={BGM_FILE}")
        print(f"BGM_START={BGM_START_SEC:.1f}s (02:40)")
        print(f"BGM_VOLUME={BGM_VOLUME:.2f} (12%)")
    else:
        print("BGM_FILE=NONE (rendering without background music)")

    state = load_json(
        state_file
    )

    plan = load_json(
        plan_file
    )

    topic = str(
        state.get(
            "topic",
            ""
        )
    ).strip()

    scenes = plan.get(
        "scenes",
        []
    )

    if len(scenes) != 5:
        raise RuntimeError(
            f"SCENE_COUNT_INVALID="
            f"{len(scenes)}"
        )

    audio_duration = (
        ffprobe_duration(
            audio_file
        )
    )

    print(
        f"PROJECT={project}"
    )

    print(
        f"TOPIC={topic}"
    )

    print(
        f"AUDIO_DURATION="
        f"{audio_duration:.2f}"
    )

    # The voice_gate stage deliberately preserves the original narration.
    # Do NOT reject a good 37-45s narration just because an older version
    # of the pipeline expected 28-35s.
    #
    # Accepted Shorts narration range:
    #   20s <= audio <= 45s
    #
    # Durasi audio yang terpilih menjadi sumber otoritatif dan scene
    # durations dinormalisasi mengikuti durasi tersebut.
    if not (
        20 <= audio_duration <= 45
    ):
        raise RuntimeError(
            "AUDIO_DURATION_GATE_FAILED="
            f"{audio_duration:.2f}s "
            "(accepted range: 20-45s)"
        )

    print(
        "AUDIO_DURATION_GATE=PASS"
    )

    motion_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    durations = (
        normalize_scene_durations(
            scenes,
            audio_duration
        )
    )

    clips = []

    for index, scene in enumerate(
        scenes
    ):
        scene_no = index + 1

        scene_dir = (
            images_dir /
            f"scene_{scene_no:02d}"
        )

        image = find_image(
            scene_dir
        )

        if not image:
            raise RuntimeError(
                f"SCENE_{scene_no:02d}_IMAGE_MISSING"
            )

        motion = str(
            scene.get(
                "motion",
                "slow_zoom_in"
            )
        ).strip()

        clip = (
            motion_dir /
            f"scene_{scene_no:02d}.mp4"
        )

        render_scene(
            image,
            clip,
            durations[index],
            motion,
            scene_no
        )

        clips.append(
            clip
        )

    print(
        "MOTION_STAGE=PASS"
    )

    concat_file = (
        motion_dir /
        "concat.txt"
    )

    make_concat_file(
        clips,
        concat_file
    )

    # ---------------------------------------------------------
    # SUBTITLE / CAPTION (hanya untuk keperluan debugging, tidak dibakar)
    # ---------------------------------------------------------
    # Subtitle tidak ditampilkan di video final – hanya disimpan jika ada.
    subtitle_file = find_existing_srt(project)

    if subtitle_file is None:
        subtitle_file = build_scene_subtitle_file(
            project,
            scenes,
            durations,
        )

    if subtitle_file:
        print(f"SUBTITLE_FILE={subtitle_file}")
        print("SUBTITLE_RESULT=READY (not burned)")
    else:
        print("SUBTITLE_FILE=NONE")
        print("SUBTITLE_RESULT=SKIPPED")

    # ---------------------------------------------------------
    # CINEMATIC TRANSITIONS + WATERMARK
    # ---------------------------------------------------------
    # Scene 1 -> 2 : flash putih cepat
    # Scene 2 -> 3 : smooth swipe kiri
    # Scene 3 -> 4 : dissolve
    # Scene 4 -> 5 : fade

    TRANSITION_DURATIONS = [
        0.18,  # flash putih
        0.24,  # smooth swipe kiri
        0.22,  # dissolve
        0.20,  # fade
    ]

    TRANSITIONS = [
        "fadewhite",
        "smoothleft",
        "dissolve",
        "fade",
    ]

    if len(clips) != 5:
        raise RuntimeError(
            f"TRANSITION_CLIP_COUNT_INVALID={len(clips)}"
        )

    # xfade melakukan overlap antar-scene.
    # xfade melakukan overlap antar-scene.
    #
    # Agar durasi FINAL TIDAK berkurang sebesar total transition,
    # scene 1-4 diberi tail frame sebesar transition masing-masing.
    # Offset xfade dimulai tepat di akhir durasi asli scene sebelumnya.
    offsets = []
    timeline = durations[0]

    for i in range(4):
        transition_duration = TRANSITION_DURATIONS[i]

        # Safety jika scene terlalu pendek.
        if transition_duration >= durations[i]:
            transition_duration = max(
                0.08,
                durations[i] / 4
            )

        offset = timeline
        offsets.append(offset)

        # Timeline tetap berdasarkan durasi asli scene.
        timeline += durations[i + 1]


    # ---------------------------------------------------------
    # BUILD FFMPEG COMMAND
    # ---------------------------------------------------------

    ffmpeg_cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel", "error",
    ]

    # 5 scene = video input 0..4.
    for clip in clips:
        ffmpeg_cmd.extend([
            "-i",
            str(clip)
        ])

    # Audio = input 5 (voiceover).
    ffmpeg_cmd.extend([
        "-i",
        str(audio_file)
    ])

    # BGM = input 6 (only when BGM_FILE is set).
    # -ss before -i seeks straight to the music offset without
    # creating a trimmed copy of the file.
    if BGM_FILE is not None:
        ffmpeg_cmd.extend([
            "-ss",
            f"{BGM_START_SEC:.3f}",
            "-i",
            str(BGM_FILE)
        ])

    # ---------------------------------------------------------
    # XFADE FILTER GRAPH
    # ---------------------------------------------------------

    filter_parts = []

    # ---------------------------------------------------------
    # DURATION PRESERVATION
    # ---------------------------------------------------------
    # xfade mengurangi total durasi sebesar jumlah transition.
    # Scene 1-4 diberi tail frame (clone) sebesar transition masing-masing.
    # Tail hanya menjadi ruang overlap; durasi konten asli tetap utuh.
    # ---------------------------------------------------------

    padded_inputs = []

    for i in range(5):
        label = f"[v{i}]"

        if i < 4:
            filter_parts.append(
                f"[{i}:v]"
                f"tpad="
                f"stop_mode=clone:"
                f"stop_duration={TRANSITION_DURATIONS[i]:.3f}"
                f"{label}"
            )
        else:
            filter_parts.append(
                f"[{i}:v]format=yuv420p{label}"
            )

        padded_inputs.append(label)

    previous = padded_inputs[0]

    for i in range(4):
        next_input = padded_inputs[i + 1]
        output_label = f"[xf{i + 1}]"

        filter_parts.append(
            f"{previous}{next_input}"
            f"xfade="
            f"transition={TRANSITIONS[i]}:"
            f"duration={TRANSITION_DURATIONS[i]:.3f}:"
            f"offset={offsets[i]:.3f}"
            f"{output_label}"
        )

        previous = output_label

    # ---------------------------------------------------------
    # WATERMARK (optional, top-right)
    # ---------------------------------------------------------
    # Set VIDEO_WATERMARK to your channel/handle text (e.g. "@yourchannel").
    # Empty (default) = no watermark burned into the video.
    watermark_text = (os.environ.get("VIDEO_WATERMARK") or "").strip()
    watermark_font = (os.environ.get("VIDEO_WATERMARK_FONT") or
                      "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if watermark_text:
        font_esc = watermark_font.replace(":", "\\:")
        text_esc = watermark_text.replace("'", "\\'").replace(":", "\\:")
        filter_parts.append(
            f"{previous}"
            "drawtext="
            f"fontfile='{font_esc}':"
            f"text='{text_esc}':"
            "fontsize=30:"
            "fontcolor=white@0.72:"
            "x=w-tw-34:"
            "y=34:"
            "shadowcolor=black@0.55:"
            "shadowx=2:"
            "shadowy=2"
            "[watermarked]"
        )
        last_video = "[watermarked]"
    else:
        last_video = previous

    # ---------------------------------------------------------
    # BURN-IN SUBTITLE (DINONAKTIFKAN — JANGAN DIAKTIFKAN)
    # ---------------------------------------------------------
    # KEPUTUSAN USER: video TIDAK boleh punya transkrip/subtitle terbakar.
    # Teks di layar membuat video terlihat seperti rekaman mentah, bukan
    # konten jadi. SRT tetap dibuat (subtitles/auto_subtitles.srt) untuk
    # arsip/aksesibilitas, tetapi TIDAK dibakar ke frame.
    # Jangan ubah blok ini tanpa izin eksplisit dari user.
    burn_ok = False
    print(
        "SUBTITLE_BURN=DISABLED (kebijakan: tanpa transkrip di video)",
        flush=True,
    )

    filter_parts.append(
        f"{last_video}format=yuv420p[vout]"
    )

    # ---------------------------------------------------------
    # VOICEOVER + BACKGROUND MUSIC
    # ---------------------------------------------------------
    # Voiceover tetap audio utama.
    # BGM hanya 12%, mulai dari 02:40, fade in/out,
    # lalu otomatis berhenti mengikuti durasi voiceover.
    bgm_end_fade = max(audio_duration - BGM_FADE_OUT_SEC, 0.0)

    filter_parts.append(
        f"[5:a]"
        f"atrim=duration={audio_duration:.6f},"
        f"asetpts=PTS-STARTPTS"
        f"[voice]"
    )

    if BGM_FILE is not None:
        filter_parts.append(
            f"[6:a]"
            f"atrim=duration={audio_duration:.6f},"
            f"asetpts=PTS-STARTPTS,"
            f"volume={BGM_VOLUME:.3f},"
            f"afade=t=in:st=0:d={BGM_FADE_IN_SEC:.3f},"
            f"afade=t=out:st={bgm_end_fade:.3f}:d={BGM_FADE_OUT_SEC:.3f}"
            f"[bgm]"
        )

        filter_parts.append(
            "[voice][bgm]"
            "amix=inputs=2:duration=first:dropout_transition=0:"
            "normalize=0"
            "[aout]"
        )

        print("BGM_MIX=ENABLED")
        print("BGM_SOURCE_START=02:40")
        print(f"BGM_VOLUME={BGM_VOLUME * 100:.0f}%")
        print(f"BGM_FADE_IN={BGM_FADE_IN_SEC:.1f}s")
        print(f"BGM_FADE_OUT={BGM_FADE_OUT_SEC:.1f}s")
    else:
        filter_parts.append("[voice]anull[aout]")
        print("BGM_MIX=DISABLED (no BGM_FILE set)")

    filter_complex = ";".join(filter_parts)

    # ---------------------------------------------------------
    # FINAL RENDER
    # ---------------------------------------------------------

    ffmpeg_cmd.extend([
        "-filter_complex",
        filter_complex,

        "-map",
        "[vout]",

        "-map",
        "[aout]",

        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",

        "-pix_fmt",
        "yuv420p",
        "-r",
        str(FPS),

        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",

        "-movflags",
        "+faststart",

        "-shortest",

        str(final_file)
    ])

    expected_duration = float(sum(durations))
    transition_total = float(sum(TRANSITION_DURATIONS))

    print(
        f"EXPECTED_CONTENT_DURATION={expected_duration:.3f}"
    )
    print(
        f"TRANSITION_OVERLAP_COMPENSATED={transition_total:.3f}s"
    )
    print(
        "DURATION_POLICY=PRESERVE_FULL_AUDIO_DURATION"
    )
    print(
        "AUDIO_TRIM=VOICE_DURATION"
    )
    if BGM_FILE is not None:
        print(
            "BGM_TRIM=VOICE_DURATION"
        )

    print("TRANSITION_ENGINE=XFADE")
    print(
        "TRANSITIONS=" +
        ",".join(TRANSITIONS)
    )
    print(
        "TRANSITION_DURATIONS=" +
        ",".join(
            f"{x:.3f}s"
            for x in TRANSITION_DURATIONS
        )
    )
    print(f"WATERMARK={watermark_text or 'DISABLED'}")
    print("WATERMARK_POSITION=TOP_RIGHT")

    run(
        ffmpeg_cmd,
        "FINAL_RENDER"
    )

    if (
        not final_file.exists()
        or final_file.stat().st_size < 100000
    ):
        raise RuntimeError(
            "FINAL_FILE_INVALID"
        )

    final_duration = verify_final(
        final_file,
        audio_duration
    )

    state["stage"] = "DONE"
    state["status"] = "DONE"
    state["error"] = None
    state["audio_duration"] = (
        audio_duration
    )
    state["audio_file"] = str(audio_file)
    state["audio_provider"] = (
        "gemini"
        if "gemini" in audio_file.name.lower()
        else "legacy"
    )

    state.setdefault(
        "artifacts",
        {}
    )

    state[
        "artifacts"
    ][
        "motion_root"
    ] = str(motion_dir)

    state[
        "artifacts"
    ][
        "final_video"
    ] = str(final_file)

    state[
        "final_duration"
    ] = final_duration

    save_json(
        state_file,
        state
    )

    history_file = _cfg_path(
        config[
            "history_file"
        ]
    )

    append_history(
        history_file,
        topic,
        project
    )

    # ---------------------------------------------------------
    # YOUTUBE HANDOFF MANIFEST
    # ---------------------------------------------------------
    # final_stage.py does not upload anything. It only leaves a
    # deterministic handoff artifact for the agent/uploader layer.
    youtube_handoff = project / "youtube_handoff.json"

    handoff = {
        "version": 1,
        "status": "READY",
        "project": str(project),
        "topic": topic,
        "final_video": str(final_file),
        "final_size": final_file.stat().st_size,
        "final_duration": final_duration,
        "audio_duration": audio_duration,
        "audio_provider": (
            "gemini"
            if "gemini" in audio_file.name.lower()
            else "legacy"
        ),
        "word_count": state.get("word_count", 0),
        "voiceover_file": (
            str(project / "script" / "voiceover.txt")
            if (project / "script" / "voiceover.txt").exists()
            else None
        ),
        "youtube_uploader_dir": (
            os.environ.get("YOUTUBE_UPLOADER_DIR", "")
        ),
        "youtube_status": "NOT_QUEUED",
    }

    save_json(youtube_handoff, handoff)

    print(f"YOUTUBE_HANDOFF={youtube_handoff}")
    print("YOUTUBE_STATUS=NOT_QUEUED")

    print(
        "FINAL_STAGE_RESULT=SUCCESS"
    )

    print(
        f"FINAL_VIDEO={final_file}"
    )

    print(
        f"FINAL_SIZE="
        f"{final_file.stat().st_size}"
    )

    print(
        "PROJECT_STAGE=DONE"
    )


if __name__ == "__main__":

    try:
        main()

    except Exception as e:

        print(
            "FINAL_STAGE_RESULT=ERROR"
        )

        print(
            f"ERROR="
            f"{type(e).__name__}: "
            f"{e}"
        )

        sys.exit(1)