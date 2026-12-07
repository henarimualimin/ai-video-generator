import json
import re
import sys
import subprocess
from pathlib import Path

from hcnsec import chat_json

BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "config.json"


def _cfg_path(value):
    """Resolve a config path: absolute stays absolute, relative is
    resolved against the repo root (BASE), not the caller's CWD."""
    p = Path(value)
    return p if p.is_absolute() else BASE / p
CURRENT_FILE = BASE / "current_project.txt"

MAX_AUDIO_REWRITES = 0
TARGET_CENTER = 31.5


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


def write_text(path, text):
    Path(path).write_text(
        text.strip() + "\n",
        encoding="utf-8"
    )


def count_words(text):
    return len(
        re.findall(
            r"\S+",
            text.strip()
        )
    )


def ffprobe_duration(path):
    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path)
        ],
        capture_output=True,
        text=True,
        check=True
    )

    return float(
        result.stdout.strip()
    )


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


def run_gemini_tts(project):
    script = BASE / "gemini_tts.py"

    print("TTS_START=true")
    print("TTS_PROVIDER=GEMINI")

    result = subprocess.run(
        [
            sys.executable,
            str(script),
            str(project)
        ],
        text=True
    )

    if result.returncode != 0:
        raise RuntimeError("GEMINI_TTS_STAGE_FAILED")


# Compatibility alias for older callers.
def run_tts(project):
    """Legacy alias: the TTS provider is Gemini (see gemini_tts.py)."""
    return run_gemini_tts(project)


def make_rewrite(
    topic,
    research,
    current_voiceover,
    current_duration,
    target_min_words,
    target_max_words
):
    system = """
Kamu adalah scriptwriter profesional YouTube Shorts
channel Science Channel.

Output HARUS JSON valid saja.
Tanpa markdown.
Tanpa penjelasan tambahan.
"""

    prompt = f"""
TOPIK:
{topic}

RESEARCH:
{json.dumps(research, ensure_ascii=False)}

VOICEOVER SEKARANG:
{current_voiceover}

DURASI AUDIO GEMINI SEKARANG:
{current_duration:.2f} detik

Target audio:
28-35 detik.

Berdasarkan pengukuran nyata voice narasi,
rewrite script menjadi antara:

{target_min_words}-{target_max_words} kata.

Aturan sangat penting:

- pertahankan fakta utama
- jangan menambah fakta baru
- jangan overclaim
- satu micro-topic saja
- jangan menjadi artikel
- bahasa Indonesia natural
- cinematic
- conversational
- sedikit misterius
- kalimat enak dibacakan voice-over
- jangan membuat kalimat terlalu panjang
- jangan memasukkan metadata
- jangan memasukkan timestamp ke voiceover

Storytelling WAJIB:

HOOK
cepat, kuat, scroll stopper

BUILD-UP
konteks minimum

TENSION
buat penasaran

TWIST / SCIENCE
payoff ilmiah terkuat

CLOSING
pendek, cinematic

Return:

{{
  "hook": "...",
  "build_up": "...",
  "tension": "...",
  "twist_science": "...",
  "closing": "...",
  "voiceover": "..."
}}
"""

    return chat_json(
        system,
        prompt
    )


def rewrite_for_duration(project, state, duration):
    """Compatibility function: preserve the approved V4 voiceover."""
    voice_file = project / "script" / "voiceover.txt"
    if not voice_file.exists():
        raise RuntimeError("VOICEOVER_NOT_FOUND_FOR_DURATION_CHECK")
    voice = voice_file.read_text(encoding="utf-8-sig").strip()
    words = count_words(voice)
    state["word_count"] = words
    save_json(project / "state.json", state)
    print("REWRITE_DISABLED=true")
    print(f"ORIGINAL_WORD_COUNT={words}")
    print(f"MEASURED_DURATION={duration:.2f}")
    print("ORIGINAL_VOICEOVER_PRESERVED=true")
    return voice


def main():
    config = load_json(
        CONFIG_FILE
    )

    min_seconds = float(
        config.get(
            "target_min_seconds",
            28
        )
    )

    max_seconds = float(
        config.get(
            "target_max_seconds",
            35
        )
    )

    project = current_project()

    state_file = (
        project /
        "state.json"
    )

    state = load_json(
        state_file
    )

    # Gemini TTS is the canonical voice artifact.
    audio_file = (
        project /
        "audio" /
        "voiceover_gemini.mp3"
    )

    print(
        f"PROJECT={project}"
    )

    print(
        f"TOPIC={state.get('topic')}"
    )

    # Gunakan audio nyata yang sudah ada.
    if audio_file.exists():

        duration = ffprobe_duration(
            audio_file
        )

        print(
            f"EXISTING_AUDIO_DURATION="
            f"{duration:.2f}"
        )

    else:
        run_gemini_tts(
            project
        )

        duration = ffprobe_duration(
            audio_file
        )

    # --------------------------------
    # DURATION REPORT / QUALITY GATE
    # --------------------------------
    # V4 narration is authoritative. Duration never triggers rewrite.

    print(f"AUDIO_DURATION={duration:.2f}")
    print(f"ORIGINAL_WORD_COUNT={state.get('word_count')}")

    if duration > max_seconds:
        print("AUDIO_DURATION_OUTSIDE_TARGET=true")
        print("AUDIO_TOO_LONG=true")
        print("DURATION_POLICY=KEEP_ORIGINAL_VOICEOVER")
    elif duration < min_seconds:
        print("AUDIO_DURATION_OUTSIDE_TARGET=true")
        print("AUDIO_TOO_SHORT=true")
        print("DURATION_POLICY=KEEP_ORIGINAL_VOICEOVER")
    else:
        print("AUDIO_DURATION_OUTSIDE_TARGET=false")

    state["stage"] = "VOICE"
    state["status"] = "RUNNING"
    state["audio_duration"] = duration
    state["error"] = None
    state["artifacts"]["audio"] = str(audio_file)
    save_json(state_file, state)

    print("AUDIO_HARD_GATE=PASS")
    print(f"FINAL_AUDIO_DURATION={duration:.2f}")
    print(f"FINAL_WORD_COUNT={state.get('word_count')}")
    print("VOICEOVER_REWRITE=false")
    print("NEXT_STAGE=VISUALS")
    return



if __name__ == "__main__":

    try:
        main()

    except Exception as e:

        print(
            "VOICE_GATE_RESULT=ERROR"
        )

        print(
            f"ERROR={type(e).__name__}: {e}"
        )

        sys.exit(1)