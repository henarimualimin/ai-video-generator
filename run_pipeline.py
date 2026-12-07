#!/usr/bin/env python3
"""run_pipeline.py — one command: empty project -> `output/final.mp4`.

Orchestrates the whole faceless-video pipeline (no upload; publishing is a
separate step, see youtube/):

  1. pipeline_core.py new       -> empty project
  2. pipeline_core.py resume    -> topic -> research -> script (stops at SCRIPT)
  3. [INLINE] Gemini TTS        -> audio/voiceover_gemini.wav + .mp3
  4. prerender_scenes.py        -> 5 images in parallel (Stable Horde)
  5. visual_stage.py            -> visual hard gate
  6. final_stage.py             -> render final.mp4
  7. verify_video.py            -> full decode + frame sampling
  8. fb_caption.py              -> caption + hashtags

Usage:
  python3 run_pipeline.py
  python3 run_pipeline.py --topic "Why is the sky blue?"
  python3 run_pipeline.py --resume
  python3 run_pipeline.py --from VOICE_TTS
  python3 run_pipeline.py --tts-mode script

  --tts-mode inline (default): TTS runs inside this process
  --tts-mode script          : call voice_gate.py (fallback)
  --tts-mode auto            : inline, fall back to script on failure

Every stage is verified against REAL artifacts (files, ffprobe duration,
state.json) — not just exit codes.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PY = sys.executable
CURRENT_FILE = BASE / "current_project.txt"
CONFIG_FILE = BASE / "config.json"
LOGDIR = BASE / "logs"

# Batas keras, diambil dari config.json (fallback ke nilai yang terbukti).
WORD_MIN = 50
WORD_MAX = 80
WORD_IDEAL_MIN = 55
WORD_IDEAL_MAX = 75
AUDIO_MIN_SEC = 18.0
AUDIO_MAX_SEC = 40.0
MIN_PNG_BYTES = 5000
SCENE_COUNT = 5
PLAN_TOLERANCE = 1.5

STAGES = [
    "CREATE_PROJECT",
    "TOPIC_RESEARCH_SCRIPT",
    "VOICE_TTS",
    "PRERENDER_IMAGES",
    "VISUAL_GATE",
    "FINAL_RENDER",
    "VERIFY_RENDER",
    "BUILD_CAPTION",
]

_LOGFILE = None


def log(msg=""):
    print(msg, flush=True)


def section(msg):
    bar = "=" * 72
    log(f"\n{bar}\n{msg}\n{bar}")


def say(msg):
    """Tulis ke console + logfile."""
    print(msg, flush=True)
    if _LOGFILE:
        _LOGFILE.write(msg + "\n")
        _LOGFILE.flush()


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


def probe_duration(path):
    """Durasi media menurut ffprobe; 0.0 kalau gagal."""
    if not path or not Path(path).exists():
        return 0.0
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=120,
        )
        return float((r.stdout or "").strip())
    except Exception:
        return 0.0


def base_env(full_chain=True):
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    # Render-only: jangan pernah menyentuh uploader YouTube.
    env["SAINS_NO_UPLOAD"] = "1"

    # Default: biarkan rantai penuh
    # Cloudflare -> Gemini -> Pollinations. Cloudflare 429 jatuh otomatis.
    env.pop("SAINS_SKIP_CLOUDFLARE", None)
    env.pop("SAINS_SKIP_HCNSEC", None)
    if not full_chain:
        # Opt-in cepat: hindari Cloudflare 429 kuota harian & HCNSEC 503
        # yang bisa retry sampai 120s/attempt.
        env["SAINS_SKIP_CLOUDFLARE"] = "1"
        env["SAINS_SKIP_HCNSEC"] = "1"

    # API keys come from the environment only (see .env.example).
    key = (env.get("TAVILY_API_KEY") or "").strip().strip('"')
    env["TAVILY_API_KEY"] = key
    return env


def resolve_project():
    if not CURRENT_FILE.exists():
        return None
    raw = CURRENT_FILE.read_text(encoding="utf-8").strip()
    return Path(raw) if raw else None


def state_of(proj):
    f = Path(proj) / "state.json"
    if not f.exists():
        return {}
    try:
        return load_json(f)
    except Exception:
        return {}


def word_count(text):
    return len([w for w in re.split(r"\s+", text.strip()) if w])


# ===========================================================================
# GEMINI TTS — DITANAM PENUH (inline)
# ===========================================================================
# Inlined from gemini_tts.py (generate_voice) so this script is self-contained:
# no subprocess call to gemini_tts.py or voice_gate.py.
# Konstanta, prompt API, ekstraksi PCM, WAV, konversi MP3, dan semua batas
# validasi SAMA PERSIS dengan aslinya. Kalau provider berubah, ubah di sini.

TTS_MODEL = "gemini-3.8-flash-tts"
TTS_VOICE = "Charon"
TTS_LANGUAGE_CODE = "id-ID"
TTS_SAMPLE_RATE = 24000
TTS_CHANNELS = 1
TTS_SAMPLE_WIDTH = 2          # 16-bit PCM
TTS_WAV_MIN_BYTES = 1000
TTS_MP3_MIN_BYTES = 1000
TTS_PCM_MIN_BYTES = 1

# No hardcoded fallback: set GEMINI_API_KEY in your environment.


class TTSFailed(Exception):
    pass


def gemini_api_key():
    key = (os.getenv("GEMINI_API_KEY", "") or "").strip()
    if not key:
        raise TTSFailed("GEMINI_API_KEY belum diset")
    return key


def tts_write_wav(path, pcm):
    import wave
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(TTS_CHANNELS)
        wf.setsampwidth(TTS_SAMPLE_WIDTH)
        wf.setframerate(TTS_SAMPLE_RATE)
        wf.writeframes(pcm)


def tts_wav_to_mp3(wav_file, mp3_file):
    """Copy kompatibilitas MP3 untuk stage hilir. Tidak memanggil API lagi."""
    cmd = ["ffmpeg", "-y", "-i", str(wav_file),
           "-codec:a", "libmp3lame", "-q:a", "2", str(mp3_file)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise TTSFailed(f"ffmpeg mp3 gagal exit={r.returncode}: "
                        f"{(r.stderr or '')[-300:]}")


def tts_extract_pcm(resp):
    """Cari inline audio di SEMUA part — jangan asumsikan parts[0]."""
    candidates = getattr(resp, "candidates", None) or []
    say(f"GEMINI_RESPONSE_CANDIDATES={len(candidates)}")

    for ci, cand in enumerate(candidates):
        content = getattr(cand, "content", None)
        parts = getattr(content, "parts", None) if content is not None else None
        parts = parts or []
        say(f"GEMINI_RESPONSE_CANDIDATE={ci} PARTS={len(parts)}")

        for pi, part in enumerate(parts):
            inline = getattr(part, "inline_data", None)
            if inline is None and isinstance(part, dict):
                inline = part.get("inline_data") or part.get("inlineData")
            if inline is None:
                say(f"GEMINI_RESPONSE_PART={pi} INLINE_DATA=False")
                continue

            data = getattr(inline, "data", None)
            if data is None and isinstance(inline, dict):
                data = inline.get("data")

            mime = getattr(inline, "mime_type", None)
            if mime is None and isinstance(inline, dict):
                mime = inline.get("mime_type") or inline.get("mimeType")

            say(f"GEMINI_RESPONSE_PART={pi} INLINE_DATA=True "
                f"MIME={mime or 'unknown'} "
                f"DATA_TYPE={type(data).__name__ if data is not None else 'None'}")

            if not data:
                continue
            if isinstance(data, str):
                import base64
                try:
                    data = base64.b64decode(data)
                except Exception as exc:
                    raise TTSFailed("GEMINI_TTS_AUDIO_BASE64_DECODE_FAILED") from exc
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)
            raise TTSFailed(
                f"GEMINI_TTS_AUDIO_UNSUPPORTED_DATA_TYPE={type(data).__name__}")

    raise TTSFailed("GEMINI_TTS_AUDIO_DATA_NOT_FOUND "
                    "(tidak ada inline audio di response Gemini)")


def tts_extract_interaction_audio(interaction):
    """Ambil audio dari Interactions API response.

    SDK: interaction.output_audio.data (base64). Fallback: jalanin
    steps[].content[] cari block type == "audio".
    Return bytes (WAV lengkap untuk model 3.8, atau raw PCM untuk
    model preview lama). Raise TTSFailed kalau tidak ketemu.
    """
    import base64

    out = getattr(interaction, "output_audio", None)
    data = getattr(out, "data", None) if out is not None else None
    if isinstance(data, str) and data:
        try:
            return base64.b64decode(data)
        except Exception as exc:
            raise TTSFailed("GEMINI_TTS_AUDIO_BASE64_DECODE_FAILED") from exc
    if isinstance(data, (bytes, bytearray)) and data:
        return bytes(data)

    steps = getattr(interaction, "steps", None) or []
    for step in steps:
        content = getattr(step, "content", None) or []
        if isinstance(step, dict):
            content = step.get("content", []) or []
        for block in content:
            btype = getattr(block, "type", None)
            if btype is None and isinstance(block, dict):
                btype = block.get("type")
            if btype != "audio":
                continue
            bdata = getattr(block, "data", None)
            if bdata is None and isinstance(block, dict):
                bdata = block.get("data")
            if isinstance(bdata, str) and bdata:
                return base64.b64decode(bdata)
            if isinstance(bdata, (bytes, bytearray)) and bdata:
                return bytes(bdata)

    raise TTSFailed("GEMINI_TTS_AUDIO_DATA_NOT_FOUND "
                    "(tidak ada audio block di Interactions response)")


def gemini_tts(proj):
    """Hasilkan audio/voiceover_gemini.wav + .mp3 dari script/voiceover.txt.

    Return dict hasil (durasi, ukuran, path). Raise TTSFailed kalau gagal.
    """
    project = Path(proj)
    vo_file = project / "script" / "voiceover.txt"
    wav_file = project / "audio" / "voiceover_gemini.wav"
    mp3_file = project / "audio" / "voiceover_gemini.mp3"

    if not vo_file.exists():
        raise TTSFailed("VOICEOVER_FILE_NOT_FOUND")
    text = vo_file.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise TTSFailed("VOICEOVER_EMPTY")

    (project / "audio").mkdir(parents=True, exist_ok=True)

    # Import di dalam fungsi: kalau google-genai belum terpasang, script
    # tetap bisa jalan untuk stage lain (--from VISUAL_GATE dsb).
    try:
        from google import genai
        from google.genai import types
    except Exception as e:
        raise TTSFailed(f"GEMINI_SDK_NOT_AVAILABLE ({type(e).__name__}: {e})") from e

    say(f"TTS_PROVIDER=GEMINI")
    say(f"TTS_MODEL={TTS_MODEL}")
    say(f"TTS_VOICE={TTS_VOICE}")
    say(f"TTS_LANGUAGE={TTS_LANGUAGE_CODE}")
    say(f"VOICEOVER_CHARS={len(text)}")
    say(f"VOICEOVER_WORDS={word_count(text)}")
    say("GENERATING_AUDIO=true")

    # TTS models (3.8 dsb.) hanya ada di v1beta — SDK default memanggil v1.
    client = genai.Client(
        api_key=gemini_api_key(),
        http_options={"api_version": "v1beta"},
    )
    try:
        # TTS Gemini sekarang lewat Interactions API (POST /v1beta/interactions).
        # generateContent + speechConfig sudah tidak diterima (400 INVALID_ARGUMENT).
        interaction = client.interactions.create(
            model=TTS_MODEL,
            input=[{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": text,
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": "clear, engaging documentary narration",
                    }],
                }],
            }],
            response_format={"type": "audio"},
            generation_config={
                "speech_config": [{"voice": TTS_VOICE}],
            },
        )
    except Exception as e:
        raise TTSFailed(f"GEMINI_TTS_REQUEST_FAILED ({type(e).__name__}: {e})") from e

    audio_bytes = tts_extract_interaction_audio(interaction)
    if not audio_bytes or len(audio_bytes) < TTS_PCM_MIN_BYTES:
        raise TTSFailed("GEMINI_TTS_AUDIO_EMPTY")
    say(f"GEMINI_TTS_AUDIO_BYTES={len(audio_bytes)}")

    if audio_bytes[:4] == b"RIFF":
        # Model 3.8 mengembalikan WAV lengkap (24 kHz mono 16-bit) — tulis langsung.
        wav_file.write_bytes(audio_bytes)
        say("GEMINI_TTS_AUDIO_FORMAT=WAV")
    else:
        # Model preview lama mengembalikan raw PCM — bungkus jadi WAV.
        tts_write_wav(wav_file, audio_bytes)
        say("GEMINI_TTS_AUDIO_FORMAT=RAW_PCM")
    if not wav_file.exists():
        raise TTSFailed("AUDIO_SAVE_FAILED")
    wav_size = wav_file.stat().st_size
    if wav_size < TTS_WAV_MIN_BYTES:
        raise TTSFailed(f"AUDIO_TOO_SMALL={wav_size}")

    wav_dur = probe_duration(wav_file)
    if wav_dur <= 0:
        raise TTSFailed("WAV_DURATION_UNREADABLE")

    # MP3 wajib: prerender/visual/final membaca voiceover_gemini.mp3.
    tts_wav_to_mp3(wav_file, mp3_file)
    if not mp3_file.exists() or mp3_file.stat().st_size < TTS_MP3_MIN_BYTES:
        raise TTSFailed("MP3_CONVERSION_FAILED")

    mp3_size = mp3_file.stat().st_size
    mp3_dur = probe_duration(mp3_file)

    say(f"AUDIO_WAV={wav_file}")
    say(f"AUDIO_MP3={mp3_file}")
    say(f"AUDIO_SIZE={wav_size}")
    say(f"AUDIO_MP3_SIZE={mp3_size}")
    say(f"AUDIO_DURATION={wav_dur:.3f}")
    say(f"AUDIO_MP3_DURATION={mp3_dur:.3f}")
    say("VOICE_STAGE_RESULT=SUCCESS")

    return {
        "audio_file": str(wav_file),
        "audio_wav": str(wav_file),
        "audio_mp3": str(mp3_file),
        "audio_duration": wav_dur,
        "mp3_duration": mp3_dur,
        "size": wav_size,
        "mp3_size": mp3_size,
        "provider": "gemini",
        "model": TTS_MODEL,
        "voice": TTS_VOICE,
    }


def tts_update_state(proj, result, config):
    """Tulis stage VOICE ke state.json — sama seperti voice_gate.py:309-318."""
    sf = Path(proj) / "state.json"
    st = state_of(proj)
    dur = float(result["audio_duration"])

    mn = float(config.get("target_min_seconds", 28) or 28)
    mx = float(config.get("target_max_seconds", 35) or 35)

    say(f"AUDIO_DURATION={dur:.2f}")
    if dur > mx:
        say("AUDIO_DURATION_OUTSIDE_TARGET=true")
        say("AUDIO_TOO_LONG=true")
        say("DURATION_POLICY=KEEP_ORIGINAL_VOICEOVER")
    elif dur < mn:
        say("AUDIO_DURATION_OUTSIDE_TARGET=true")
        say("AUDIO_TOO_SHORT=true")
        say("DURATION_POLICY=KEEP_ORIGINAL_VOICEOVER")
    else:
        say("AUDIO_DURATION_OUTSIDE_TARGET=false")

    st["stage"] = "VOICE"
    st["status"] = "RUNNING"
    st["audio_duration"] = dur
    st["error"] = None
    st.setdefault("artifacts", {})["audio"] = result["audio_file"]
    save_json(sf, st)

    say("AUDIO_HARD_GATE=PASS")
    say(f"FINAL_AUDIO_DURATION={dur:.2f}")
    say(f"FINAL_WORD_COUNT={st.get('word_count')}")
    say("VOICEOVER_REWRITE=false")
    say("NEXT_STAGE=VISUALS")
    return st



# ---------------------------------------------------------------------------
# Eksekusi stage
# ---------------------------------------------------------------------------

class StageFailed(Exception):
    pass


def run_stage(title, cmd, env, timeout=7200, extra_env=None):
    """Jalankan satu script stage. Return (exit_code, elapsed, output)."""
    section(title)
    say("CMD=" + " ".join(str(c) for c in cmd))
    started = time.time()
    e = dict(env)
    if extra_env:
        e.update(extra_env)

    try:
        proc = subprocess.run(
            cmd, cwd=str(BASE), env=e, timeout=timeout,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        code = proc.returncode
    except subprocess.TimeoutExpired as ex:
        out = (ex.stdout or "") if isinstance(ex.stdout, str) else ""
        code = -9
        say(f"TIMEOUT setelah {timeout}s")

    for line in out.splitlines():
        say("  | " + line)

    elapsed = time.time() - started
    say(f"[{title}] EXIT={code} ELAPSED={elapsed:.0f}s")
    return code, elapsed, out


def read_state_ready(proj, want_stage):
    st = state_of(proj)
    got = str(st.get("stage") or "").upper()
    if got != want_stage:
        raise StageFailed(
            f"stage tidak sesuai: harap {want_stage}, dapat {got or 'KOSONG'}"
        )
    return st


# ---------------------------------------------------------------------------
# Verifikasi per stage (berbasis artefak, bukan exit code)
# ---------------------------------------------------------------------------

def verify_project(proj):
    if not proj or not Path(proj).exists():
        raise StageFailed("project tidak dibuat (current_project.txt kosong)")
    if not (Path(proj) / "state.json").exists():
        raise StageFailed(f"state.json tidak ada di {proj}")


def verify_vo(proj, st):
    vo = Path(proj) / "script" / "voiceover.txt"
    if not vo.exists():
        raise StageFailed("script/voiceover.txt tidak ada")
    n = word_count(vo.read_text(encoding="utf-8", errors="replace"))
    if n < WORD_MIN:
        raise StageFailed(f"voiceover terlalu pendek: {n} kata (min {WORD_MIN})")
    if n > WORD_MAX:
        say(f"PERINGATAN voiceover {n} kata (ideal {WORD_IDEAL_MIN}-{WORD_IDEAL_MAX}, "
            f"hard max {WORD_MAX}) -> tetap lanjut")

    perf = Path(proj) / "script" / "performance_script.txt"
    if not perf.exists():
        raise StageFailed("script/performance_script.txt tidak ada "
                          "(prerender_scenes.py akan crash)")
    body = perf.read_text(encoding="utf-8", errors="replace")
    labels = re.findall(r"\[([A-Z][A-Z0-9 /-]+)\]", body)
    if len(labels) < SCENE_COUNT:
        raise StageFailed(
            f"performance_script hanya {len(labels)} label, butuh {SCENE_COUNT}"
        )
    say(f"VOICEOVER_WORDS={n} LABELS={labels[:SCENE_COUNT]}")


def verify_audio(proj):
    audio = Path(proj) / "audio" / "voiceover_gemini.mp3"
    if not audio.exists() or audio.stat().st_size < 10000:
        raise StageFailed("audio/voiceover_gemini.mp3 tidak ada / terlalu kecil")
    dur = probe_duration(audio)
    if dur <= 0:
        raise StageFailed("durasi audio tidak terbaca ffprobe")
    if not (AUDIO_MIN_SEC <= dur <= AUDIO_MAX_SEC):
        raise StageFailed(
            f"durasi audio {dur:.2f}s di luar batas {AUDIO_MIN_SEC}-{AUDIO_MAX_SEC}s"
        )
    say(f"AUDIO_DURATION={dur:.3f}s BYTES={audio.stat().st_size}")
    return dur


def verify_preplan(proj, audio_dur):
    """Sinkronisasi scene plan vs audio — sumber bug scene tidak sinkron."""
    plan = Path(proj) / "storyboard" / "preplan.json"
    if not plan.exists():
        raise StageFailed("storyboard/preplan.json tidak ada")
    data = load_json(plan)
    scenes = data.get("scenes") if isinstance(data, dict) else data
    if not scenes:
        raise StageFailed("preplan.json tidak berisi scenes")
    total = sum(float(s.get("duration_sec", 0) or 0) for s in scenes)
    if total <= 0:
        raise StageFailed("total duration_sec di preplan = 0 (TTS belum jalan?)")
    if audio_dur > 0 and abs(total - audio_dur) > PLAN_TOLERANCE:
        raise StageFailed(
            f"preplan {total:.3f}s tidak sinkron dengan audio {audio_dur:.3f}s "
            f"(toleransi {PLAN_TOLERANCE}s)"
        )
    say(f"PREPLAN_SCENES={len(scenes)} TOTAL={total:.3f}s AUDIO={audio_dur:.3f}s SYNC=OK")
    return scenes


def verify_images(proj):
    missing = []
    found = 0
    for i in range(1, SCENE_COUNT + 1):
        d = Path(proj) / "images" / f"scene_{i:02d}"
        png = d / "hcnsec.png"
        if png.exists() and png.stat().st_size > MIN_PNG_BYTES:
            found += 1
        else:
            missing.append(f"scene_{i:02d}")
    if missing:
        raise StageFailed(f"gambar kurang: {', '.join(missing)} ({found}/{SCENE_COUNT})")
    say(f"IMAGES={found}/{SCENE_COUNT} (semua hcnsec.png > {MIN_PNG_BYTES}B)")


def verify_visual(proj):
    st = state_of(proj)
    vp = st.get("visual_progress") or {}
    ok = vp.get("completed") or vp.get("done") or vp.get("passed")
    say(f"VISUAL_PROGRESS={json.dumps(vp, ensure_ascii=False)[:300]}")
    if not ok:
        try:
            ok = int(vp.get("count") or vp.get("scenes_done") or 0) >= SCENE_COUNT
        except Exception:
            ok = False
    if not ok and str(st.get("stage") or "").upper() not in ("VISUALS", "FINAL", "DONE"):
        raise StageFailed("visual_progress tidak menunjukkan 5/5 scene lolos")
    return st


def verify_final(proj):
    final = Path(proj) / "output" / "final.mp4"
    if not final.exists():
        raise StageFailed("output/final.mp4 tidak ada")
    size = final.stat().st_size
    if size < 1_000_000:
        raise StageFailed(f"final.mp4 terlalu kecil: {size} bytes")
    dur = probe_duration(final)
    say(f"FINAL_DURATION={dur:.3f}s BYTES={size}")
    return final, dur


def verify_caption(proj):
    cap = Path(proj) / "output" / "fb_caption.txt"
    if not cap.exists():
        raise StageFailed("output/fb_caption.txt tidak ada")
    text = cap.read_text(encoding="utf-8", errors="replace")
    tags = re.findall(r"#\w+", text)
    if not tags:
        raise StageFailed("caption tidak berisi hashtag")
    say(f"CAPTION_CHARS={len(text)} TAGS={len(tags)}")
    return cap, len(tags)


# ---------------------------------------------------------------------------
# Orkestrasi
# ---------------------------------------------------------------------------

def load_limits():
    global WORD_MIN, WORD_MAX, WORD_IDEAL_MIN, WORD_IDEAL_MAX
    global AUDIO_MIN_SEC, AUDIO_MAX_SEC
    if not CONFIG_FILE.exists():
        return
    try:
        cfg = load_json(CONFIG_FILE)
    except Exception:
        return
    WORD_IDEAL_MIN = int(cfg.get("ideal_words_min", WORD_IDEAL_MIN))
    WORD_IDEAL_MAX = int(cfg.get("ideal_words_max", WORD_IDEAL_MAX))
    WORD_MAX = int(cfg.get("hard_max_words", WORD_MAX))
    AUDIO_MIN_SEC = float(cfg.get("target_min_seconds", AUDIO_MIN_SEC)) - 10
    AUDIO_MAX_SEC = float(cfg.get("target_max_seconds", AUDIO_MAX_SEC)) + 15
    WORD_MIN = max(20, WORD_IDEAL_MIN - 15)


def write_log_header(args):
    LOGDIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = LOGDIR / f"run_pipeline_{stamp}.log"
    global _LOGFILE
    _LOGFILE = open(path, "w", encoding="utf-8")
    say(f"LOG={path}")
    say(f"ARGS={vars(args)}")
    say(f"PY={PY}")
    say(f"FFMPEG={shutil.which('ffmpeg')}")
    return path


def missing_scenes(proj):
    """scene_no yang belum punya images/scene_XX/hcnsec.png berukuran wajar."""
    root = Path(proj) / "images"
    plan_file = Path(proj) / "storyboard" / "preplan.json"
    if not plan_file.exists():
        return []
    data = load_json(plan_file)
    scenes = data.get("scenes", data) if isinstance(data, dict) else data
    missing = []
    for sc in scenes:
        no = int(sc["scene_no"])
        p = root / f"scene_{no:02d}" / "hcnsec.png"
        if not (p.exists() and p.stat().st_size > 5000):
            missing.append(f"scene_{no:02d}")
    return missing


# Frasa yang memicu false-positive filter Horde. Diganti dengan padanan
# yang maknanya tetap sama untuk visual ilmiah tapi tidak ambigu.
PROMPT_REPAIR = [
    ("black object", "dark matte sphere"),
    ("black, featureless surface", "dark matte coating surface"),
    ("featureless surface", "uniform matte surface"),
    ("delicate, fragile material", "thin laboratory sample on a metal tray"),
    ("delicate material", "thin laboratory sample"),
    ("fragile material", "thin laboratory sample"),
    ("emptiness", "clean background"),
    ("finality and conclusion", "calm closing composition"),
    ("sense of limitation", "sense of scale"),
    ("body", "structure"),
]

# Lead-in cadangan saat tak ada frasa dikenal yang bisa diganti. Dipakai
# bergiliran supaya tiap round benar-benar mengubah prompt.
PROMPT_LEADS = [
    "A clean, brightly lit scientific illustration, no people, no text. ",
    "A crisp studio product photograph with neutral lighting, no people. ",
    "An abstract 3D scientific render with soft even lighting. ",
]


def repair_prompts(proj, missing):
    """Sanitasi image_prompt scene yang gagal, tulis ulang preplan.json.

    Horde menandai `censored` untuk prompt tertentu dan retry prompt
    identik selalu gagal. Mengubah diksi prompt membuat job baru punya
    peluang lolos. Mengembalikan jumlah prompt yang berubah.
    """
    plan_file = Path(proj) / "storyboard" / "preplan.json"
    if not plan_file.exists():
        return 0
    data = load_json(plan_file)
    scenes = data["scenes"] if isinstance(data, dict) and "scenes" in data else data

    want = {int(m.split("_")[1]) for m in missing}
    changed = 0
    for sc in scenes:
        if int(sc["scene_no"]) not in want:
            continue
        prompt = sc.get("image_prompt") or ""
        new = prompt
        for bad, good in PROMPT_REPAIR:
            if bad in new:
                new = new.replace(bad, good)
        # kalau tak ada frasa dikenal, tetap ubah diksi agar job benar-benar
        # baru dan tidak mengulang prompt identik. Lead-in dipilih yang belum
        # dipakai supaya prefix tidak menumpuk di round berikutnya.
        if new == prompt:
            for lead in PROMPT_LEADS:
                if lead not in new:
                    new = lead + prompt
                    break
            else:
                new = prompt + " Clean composition, no people, no text."
        if new != prompt:
            sc["image_prompt"] = new
            changed += 1
            say(f"PROMPT_REPAIRED scene_{int(sc['scene_no']):02d} "
                f"chars {len(prompt)}->{len(new)}")

    if changed:
        save_json(plan_file, data)
    return changed


def force_topic(proj, topic):
    sf = Path(proj) / "state.json"
    st = load_json(sf)
    st["topic"] = topic
    st["forced_topic"] = True
    save_json(sf, st)
    say(f"FORCED_TOPIC={topic}")


def run_voice_tts(proj, args, env):
    """Stage 3. Return durasi audio MP3 (float).

    Mode:
      inline  -> gemini_tts() di proses ini (default, mandiri penuh)
      script  -> subprocess voice_gate.py (perilaku lama)
      auto    -> inline, gagal -> script
    """
    section("STEP 3/8  VOICE_TTS  (GEMINI)")
    started = time.time()
    cfg = load_json(CONFIG_FILE) if CONFIG_FILE.exists() else {}
    mode = (args.tts_mode or "inline").lower()
    say(f"TTS_MODE={mode}")

    reuse = Path(proj) / "audio" / "voiceover_gemini.mp3"
    if args.reuse_audio and reuse.exists() and reuse.stat().st_size > 10000:
        dur = probe_duration(reuse)
        say(f"REUSE_AUDIO=true DURATION={dur:.3f} BYTES={reuse.stat().st_size}")
        verify_audio(proj)
        return dur

    if mode == "script":
        return _tts_via_script(env, started)

    # --- inline ---
    try:
        result = gemini_tts(proj)
        st = tts_update_state(proj, result, cfg)
        say(f"STATE_STAGE={st.get('stage')}")
        dur = verify_audio(proj)
        say(f"[VOICE_TTS] ELAPSED={time.time() - started:.0f}s")
        return dur
    except TTSFailed as e:
        say(f"INLINE_TTS_FAILED={e}")
        if mode != "auto":
            raise StageFailed(f"gemini_tts inline gagal: {e}")
        say("FALLBACK=script (voice_gate.py)")
        return _tts_via_script(env, started)


def _tts_via_script(env, started):
    """Fallback: panggil voice_gate.py."""
    code, el, out = run_stage(
        "STEP 3/8  VOICE_TTS (voice_gate.py)", [PY, "-u", "voice_gate.py"], env,
    )
    proj = resolve_project()
    if "VOICE_GATE_RESULT=ERROR" in out:
        raise StageFailed("voice_gate melaporkan VOICE_GATE_RESULT=ERROR")
    if code != 0:
        raise StageFailed(f"voice_gate.py exit={code}")
    dur = verify_audio(proj)
    say(f"[VOICE_TTS/script] ELAPSED={time.time() - started:.0f}s")
    return dur


def run_pipeline(args, env):
    """Seluruh urutan stage. Return (proj, timings, audio_dur)."""
    timings = {}
    started = time.time()

    proj = resolve_project() if args.resume else None

    # ---- 1. CREATE_PROJECT ----
    if not args.resume and not args.from_stage:
        code, el, _ = run_stage(
            "STEP 1/8  CREATE_PROJECT",
            [PY, "-u", "pipeline_core.py", "new"], env,
        )
        timings["create"] = el
        proj = resolve_project()
        verify_project(proj)
        if code != 0:
            raise StageFailed(f"pipeline_core.py new exit={code}")
        say(f"PROJECT={proj}")
    else:
        proj = resolve_project()
        verify_project(proj)
        say(f"LANJUT_PROJECT={proj}")

    # Topik paksa HARUS sebelum stage TOPIC berjalan.
    if args.topic and not args.from_stage:
        force_topic(proj, args.topic)

    # ---- 2. TOPIC -> RESEARCH -> SCRIPT ----
    if not args.from_stage:
        code, el, _ = run_stage(
            "STEP 2/8  TOPIC_RESEARCH_SCRIPT",
            [PY, "-u", "pipeline_core.py", "resume"], env,
        )
        timings["script"] = el
        # PENTING: stage_topic() memanggil rename_project() yang MEMINDAHKAN
        # folder project (pending-topic -> slug topik). Path lama jadi basi,
        # jadi wajib resolve ulang dari current_project.txt (lihat
        # (same behavior as the legacy runner).
        new_proj = resolve_project()
        if new_proj and new_proj != proj:
            say(f"PROJECT_RENAMED={new_proj}")
            proj = new_proj
        st = read_state_ready(proj, "SCRIPT")
        verify_vo(proj, st)
        if code != 0:
            raise StageFailed(f"pipeline_core.py resume exit={code}")
        say(f"TOPIC={st.get('topic')}")
    else:
        st = state_of(proj)
        say(f"SKIP_SCRIPT stage={st.get('stage')}")

    # ---- 3. VOICE_TTS (inline Gemini, ditanam penuh) ----
    audio_dur = 0.0
    need_tts = (not args.from_stage
                or STAGES.index(args.from_stage) <= STAGES.index("VOICE_TTS"))
    if need_tts:
        audio_dur = run_voice_tts(proj, args, env)
    else:
        audio_dur = probe_duration(Path(proj) / "audio" / "voiceover_gemini.mp3")
        say(f"SKIP_TTS durasi audio={audio_dur:.3f}s")

    # ---- 4. PRERENDER_IMAGES ----
    # Retry adaptif: Horde menolak prompt tertentu dengan
    # HORDE_CENSORED_FALSE_POSITIVE secara DETERMINISTIK (retry prompt
    # identik = gagal lagi). Kalau itu terjadi, sanitasi prompt scene
    # yang gagal lalu jalankan stage sekali lagi sebelum menyerah.
    if not args.from_stage or STAGES.index(args.from_stage) <= STAGES.index("PRERENDER_IMAGES"):
        max_rounds = 1 if args.no_prompt_repair else 3
        for round_no in range(1, max_rounds + 1):
            code, el, _ = run_stage(
                f"STEP 4/8  PRERENDER_IMAGES (round {round_no}/{max_rounds})",
                [PY, "-u", "prerender_scenes.py", str(proj)], env,
            )
            timings.setdefault("images", 0)
            timings["images"] += el
            verify_preplan(proj, audio_dur)
            missing = missing_scenes(proj)
            if not missing:
                break
            if code == 0 and missing:
                raise StageFailed(
                    f"prerender_scenes.py exit=0 tapi gambar kurang: {missing}")
            if round_no == max_rounds:
                raise StageFailed(
                    f"prerender_scenes.py exit={code}; gambar kurang setelah "
                    f"{max_rounds} round: {missing}")
            say(f"RETRY_PRERENDER round={round_no} missing={missing}")
            repaired = repair_prompts(proj, missing)
            if not repaired:
                raise StageFailed(
                    f"gambar kurang: {missing} dan prompt tidak bisa diperbaiki")
        verify_images(proj)

    # ---- 5. VISUAL_GATE ----
    if not args.from_stage or STAGES.index(args.from_stage) <= STAGES.index("VISUAL_GATE"):
        code, el, _ = run_stage(
            "STEP 5/8  VISUAL_GATE", [PY, "-u", "visual_stage.py"],
            env, extra_env={"SAINS_USE_PREPLAN": "1"},
        )
        timings["visual"] = el
        verify_visual(proj)
        if code != 0:
            raise StageFailed(f"visual_stage.py exit={code}")

    # ---- 6. FINAL_RENDER ----
    if not args.from_stage or STAGES.index(args.from_stage) <= STAGES.index("FINAL_RENDER"):
        code, el, _ = run_stage(
            "STEP 6/8  FINAL_RENDER", [PY, "-u", "final_stage.py"], env,
        )
        timings["render"] = el
        verify_final(proj)
        if code != 0:
            raise StageFailed(f"final_stage.py exit={code}")

    # ---- 7. VERIFY_RENDER ----
    if not args.from_stage or STAGES.index(args.from_stage) <= STAGES.index("VERIFY_RENDER"):
        final = Path(proj) / "output" / "final.mp4"
        code, el, out = run_stage(
            "STEP 7/8  VERIFY_RENDER",
            [PY, "-u", "verify_video.py", str(final)], env,
        )
        timings["verify"] = el
        if "RENDER_VERIFY=PASS" not in out or code != 0:
            raise StageFailed("verify_video melaporkan RENDER_VERIFY≠PASS")

    # ---- 8. BUILD_CAPTION ----
    if not args.from_stage or STAGES.index(args.from_stage) <= STAGES.index("BUILD_CAPTION"):
        code, el, out = run_stage(
            "STEP 8/8  BUILD_CAPTION",
            [PY, "-u", "fb_caption.py", str(proj)], env,
        )
        timings["caption"] = el
        verify_caption(proj)
        if code != 0:
            raise StageFailed(f"fb_caption.py exit={code}")

    return proj, timings, audio_dur, time.time() - started


def final_report(proj, timings, audio_dur, total):
    final = Path(proj) / "output" / "final.mp4"
    cap = Path(proj) / "output" / "fb_caption.txt"
    st = state_of(proj)

    section("HASIL AKHIR")
    say(f"PROJECT={proj}")
    say(f"TOPIC={st.get('topic')}")
    say(f"STAGE={st.get('stage')} STATUS={st.get('status')}")
    say(f"WORDS={st.get('word_count')} AUDIO={audio_dur:.2f}s")
    say(f"FINAL_VIDEO={final}")
    say(f"FINAL_BYTES={final.stat().st_size if final.exists() else 0}")

    if final.exists():
        r = subprocess.run(
            ["ffprobe", "-v", "error",
             "-show_entries", "format=duration,size",
             "-show_entries", "stream=codec_name,width,height,r_frame_rate",
             "-of", "default=noprint_wrappers=1", str(final)],
            capture_output=True, text=True,
        )
        for line in r.stdout.strip().splitlines():
            say("  " + line)

    if cap.exists():
        say(f"CAPTION_FILE={cap}")
        say("--- CAPTION ---")
        for line in cap.read_text(encoding="utf-8", errors="replace").splitlines()[:6]:
            say("  " + line)

    say("\nTIMINGS(s): " + " ".join(f"{k}={v:.0f}" for k, v in timings.items())
        + f" total={total:.0f}")
    say("NEXT=UPLOAD (see youtube/ uploader, or publish manually)")
    say("READY_FOR_UPLOAD=true")


def build_parser():
    p = argparse.ArgumentParser(
        description="Fully automated faceless vertical video pipeline (research to final.mp4, no upload).",
    )
    p.add_argument("--topic", default=None, help="paksa topik")
    p.add_argument("--resume", action="store_true",
                   help="lanjutkan project di current_project.txt")
    p.add_argument("--from", dest="from_stage", default=None,
                   choices=STAGES, metavar="STAGE",
                   help="mulai dari stage tertentu: " + ", ".join(STAGES))
    p.add_argument("--no-prompt-repair", action="store_true",
                   help="jangan sanitasi image_prompt saat Horde menolak "
                        "(default: sanitasi + retry sampai 3 round)")
    p.add_argument("--full-chain", action="store_true", default=True,
                   help="rantai penuh Cloudflare->Gemini->Pollinations (default)")
    p.add_argument("--fast-chain", action="store_true",
                   help="skip Cloudflare & HCNSEC (lebih cepat, risiko kualitas)")
    p.add_argument("--tts-mode", dest="tts_mode", default="inline",
                   choices=["inline", "script", "auto"],
                   help="inline (default) = Gemini TTS di dalam script ini; "
                        "script = panggil voice_gate.py; auto = inline lalu fallback")
    p.add_argument("--reuse-audio", action="store_true",
                   help="pakai audio/voiceover_gemini.mp3 yang sudah ada, "
                        "hemat kuota Gemini")
    return p


def main():
    args = build_parser().parse_args()
    write_log_header(args)
    load_limits()
    env = base_env(full_chain=not args.fast_chain)

    say(f"SAINS_NO_UPLOAD={env.get('SAINS_NO_UPLOAD')}")
    say(f"SKIP_CLOUDFLARE={env.get('SAINS_SKIP_CLOUDFLARE', '0')} "
        f"SKIP_HCNSEC={env.get('SAINS_SKIP_HCNSEC', '0')}")
    say(f"TAVILY_KEY={'ada' if env.get('TAVILY_API_KEY') else 'TIDAK ADA'}")

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            say(f"FATAL: {tool} tidak ada di PATH")
            return 2

    try:
        proj, timings, audio_dur, total = run_pipeline(args, env)
        final_report(proj, timings, audio_dur, total)
        return 0
    except StageFailed as e:
        section("GAGAL")
        say(f"ERROR={e}")
        proj = resolve_project()
        if proj:
            st = state_of(proj)
            say(f"PROJECT={proj}")
            say(f"STAGE={st.get('stage')} STATUS={st.get('status')}")
            say(f"LANJUTKAN: --resume   atau   --from <STAGE>")
        say("READY_FOR_UPLOAD=false")
        return 1
    except KeyboardInterrupt:
        say("\nDIBATALKAN oleh user")
        return 130
    finally:
        if _LOGFILE:
            _LOGFILE.close()


if __name__ == "__main__":
    sys.exit(main())


