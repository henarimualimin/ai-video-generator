import os
import sys
import json
import subprocess
import wave
from pathlib import Path

from google import genai
from google.genai import types


# ==========================================================
# GEMINI TTS CONFIG
# ==========================================================

MODEL = "gemini-2.5-flash-preview-tts"
VOICE = "Charon"
LANGUAGE_CODE = "id-ID"
SAMPLE_RATE = 24000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit PCM

# The provider is Gemini TTS (voice: Charon).


def ffprobe_duration(path):
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=True,
    )

    return float(result.stdout.strip())


def write_wav(filename, pcm):
    """Save Gemini's raw 24 kHz / mono / 16-bit PCM as WAV."""
    with wave.open(str(filename), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)


def convert_to_mp3(wav_file, mp3_file):
    """
    Create an MP3 compatibility copy for downstream stages that still
    expect an MP3 audio artifact. This does NOT consume another Gemini
    request.
    """
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(wav_file),
        "-codec:a",
        "libmp3lame",
        "-q:a",
        "2",
        str(mp3_file),
    ]

    subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=True,
    )


def get_api_key():
    # Jalur 1: environment variable
    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    # No hardcoded fallback: set GEMINI_API_KEY in your environment.

    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY belum diset."
        )

    return api_key

def generate_voice(project_path):
    project = Path(project_path)

    voiceover_file = project / "script" / "voiceover.txt"

    # Canonical Gemini output.
    wav_file = project / "audio" / "voiceover_gemini.wav"

    # Compatibility output for any downstream stage that expects MP3.
    mp3_file = project / "audio" / "voiceover_gemini.mp3"

    if not voiceover_file.exists():
        raise RuntimeError("VOICEOVER_FILE_NOT_FOUND")

    text = voiceover_file.read_text(
        encoding="utf-8-sig"
    ).strip()

    if not text:
        raise RuntimeError("VOICEOVER_EMPTY")

    audio_dir = project / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    print(f"PROJECT={project}")
    print(f"VOICEOVER_CHARS={len(text)}")
    print(f"TTS_PROVIDER=GEMINI")
    print(f"TTS_MODEL={MODEL}")
    print(f"TTS_VOICE={VOICE}")
    print(f"TTS_LANGUAGE={LANGUAGE_CODE}")

    # One voice-generation API request for the whole voiceover.
    client = genai.Client(api_key=get_api_key())

    print("GENERATING_AUDIO=true")

    response = client.models.generate_content(
        model=MODEL,
        contents=text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                language_code=LANGUAGE_CODE,
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=VOICE,
                    )
                ),
            ),
        ),
    )

    # Do not assume the audio is always parts[0]. Search every response part.
    def extract_audio_pcm(resp):
        candidates = getattr(resp, "candidates", None) or []
        print(f"GEMINI_RESPONSE_CANDIDATES={len(candidates)}")

        for candidate_index, candidate in enumerate(candidates):
            content = getattr(candidate, "content", None)
            parts = getattr(content, "parts", None) if content is not None else None
            parts = parts or []
            print(f"GEMINI_RESPONSE_CANDIDATE={candidate_index} PARTS={len(parts)}")

            for part_index, part in enumerate(parts):
                inline_data = getattr(part, "inline_data", None)
                if inline_data is None and isinstance(part, dict):
                    inline_data = part.get("inline_data") or part.get("inlineData")

                if inline_data is None:
                    print(f"GEMINI_RESPONSE_PART={part_index} INLINE_DATA=False")
                    continue

                data = getattr(inline_data, "data", None)
                if data is None and isinstance(inline_data, dict):
                    data = inline_data.get("data")

                mime_type = getattr(inline_data, "mime_type", None)
                if mime_type is None and isinstance(inline_data, dict):
                    mime_type = inline_data.get("mime_type") or inline_data.get("mimeType")

                print(f"GEMINI_RESPONSE_PART={part_index} INLINE_DATA=True MIME={mime_type or 'unknown'} DATA_TYPE={type(data).__name__ if data is not None else 'None'}")

                if data:
                    if isinstance(data, str):
                        import base64
                        try:
                            data = base64.b64decode(data)
                        except Exception as exc:
                            raise RuntimeError("GEMINI_TTS_AUDIO_BASE64_DECODE_FAILED") from exc
                    if isinstance(data, (bytes, bytearray)):
                        return bytes(data)
                    raise RuntimeError(f"GEMINI_TTS_AUDIO_UNSUPPORTED_DATA_TYPE={type(data).__name__}")

        raise RuntimeError("GEMINI_TTS_AUDIO_DATA_NOT_FOUND (no inline audio data found in Gemini response)")

    pcm_data = extract_audio_pcm(response)

    if not pcm_data:
        raise RuntimeError("GEMINI_TTS_AUDIO_EMPTY")

    write_wav(wav_file, pcm_data)
    print(f"GEMINI_TTS_PCM_BYTES={len(pcm_data)}")

    if not wav_file.exists():
        raise RuntimeError("AUDIO_SAVE_FAILED")

    wav_size = wav_file.stat().st_size

    if wav_size < 1000:
        raise RuntimeError(f"AUDIO_TOO_SMALL={wav_size}")

    duration = ffprobe_duration(wav_file)

    # MP3 compatibility copy. If ffmpeg is unavailable, fail explicitly
    # rather than silently leaving a half-complete pipeline.
    convert_to_mp3(wav_file, mp3_file)

    if not mp3_file.exists() or mp3_file.stat().st_size < 1000:
        raise RuntimeError("MP3_CONVERSION_FAILED")

    mp3_size = mp3_file.stat().st_size

    print(f"AUDIO_WAV={wav_file}")
    print(f"AUDIO_MP3={mp3_file}")
    print(f"AUDIO_SIZE={wav_size}")
    print(f"AUDIO_MP3_SIZE={mp3_size}")
    print(f"AUDIO_DURATION={duration:.2f}")
    print("VOICE_STAGE_RESULT=SUCCESS")

    result = {
        "audio_file": str(wav_file),
        "audio_wav": str(wav_file),
        "audio_mp3": str(mp3_file),
        "audio_duration": duration,
        "size": wav_size,
        "mp3_size": mp3_size,
        "provider": "gemini",
        "model": MODEL,
        "voice": VOICE,
    }

    print(json.dumps(result, ensure_ascii=False))

    return result


def main():
    if len(sys.argv) != 2:
        print("Usage: python gemini_tts.py <PROJECT_PATH>")
        sys.exit(1)

    try:
        generate_voice(sys.argv[1])

    except Exception as e:
        print("VOICE_STAGE_RESULT=ERROR")
        print(f"ERROR={type(e).__name__}: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()