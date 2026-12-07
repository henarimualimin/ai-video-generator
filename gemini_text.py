"""Provider teks Gemini untuk pipeline ini.

Dipakai ketika Cloudflare Workers AI kehabisan kuota neuron harian
(HTTP 429 "used up your daily free allocation of 10,000 neurons")
dan HCNSEC mengembalikan 503.

Kontrak fungsi sama dengan cloudflare_text.chat_json():
    chat_json(system_prompt, user_prompt) -> dict

Modul ini TIDAK menyimpan kredensial. Kunci diambil dari:
  1. environment GEMINI_API_KEY
  2. fallback gemini_tts.get_api_key() (environment GEMINI_API_KEY juga)
"""

import json
import os
import re
import time

MODEL = "gemini-flash-latest"
TIMEOUT = 180
MAX_RETRIES = 3

# Urutan model teks. Google sering mengembalikan 503 "high demand"
# pada satu model sementara model lain tetap sehat, jadi jatuhkan
# ke model berikutnya alih-alih menyerah.
TEXT_MODELS = [
    "gemini-3.5-flash",
    "gemini-flash-latest",
    "gemini-3-flash-preview",
    "gemini-flash-lite-latest",
]


def _api_key():
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key:
        return key
    try:
        from gemini_tts import get_api_key

        return get_api_key()
    except Exception as exc:  # pragma: no cover
        raise RuntimeError(
            f"GEMINI_API_KEY tidak tersedia untuk teks ({type(exc).__name__})"
        ) from exc


def credentials_available():
    try:
        return bool(_api_key())
    except Exception:
        return False


def _strip_fence(text):
    """Bersihkan markdown fence dan prefix 'json'."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    if text.lower().startswith("json"):
        text = text[4:].lstrip()
    return text


def _decode_json(text):
    """Parse JSON toleran terhadap teks pembungkus."""
    text = _strip_fence(text)

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # ambil objek/array JSON pertama yang seimbang
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        # raw_decode sebagai upaya terakhir
        try:
            return json.JSONDecoder().raw_decode(text[start:])[0]
        except json.JSONDecodeError:
            continue

    raise RuntimeError(f"GEMINI_TEXT_JSON_PARSE_FAILED: {text[:200]}")


def chat_json(system_prompt, user_prompt, model=None):
    """Kirim prompt ke Gemini dan kembalikan dict JSON.

    Mencoba tiap model di TEXT_MODELS sampai satu berhasil.
    """
    from google import genai
    from google.genai import types

    # Timeout WAJIB. Tanpa ini, Gemini 503 "high demand" bisa menggantung
    # bermenit-menit tanpa error, sehingga rantai fallback ke Pollinations
    # tidak pernah jalan dan pipeline terlihat macet di stage INIT.
    client = genai.Client(
        api_key=_api_key(),
        http_options=types.HttpOptions(timeout=45_000),  # milidetik
    )

    full_prompt = (
        f"{system_prompt.strip()}\n\n"
        "PENTING: balas HANYA JSON valid, tanpa markdown fence, "
        "tanpa penjelasan tambahan.\n\n"
        f"{user_prompt.strip()}"
    )

    candidates = [model] if model else TEXT_MODELS
    last_error = None

    for candidate_model in candidates:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                print(
                    f"[GEMINI_TEXT] Attempt {attempt}/{MAX_RETRIES} "
                    f"model={candidate_model}",
                    flush=True,
                )

                response = client.models.generate_content(
                    model=candidate_model,
                    contents=full_prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.7,
                        response_mime_type="application/json",
                    ),
                )

                text = getattr(response, "text", None) or ""

                if not text.strip():
                    raise RuntimeError("GEMINI_TEXT_EMPTY_RESPONSE")

                return _decode_json(text)

            except Exception as exc:
                last_error = exc
                message = str(exc)
                print(
                    f"[GEMINI_TEXT] ERROR {type(exc).__name__}: {message[:200]}",
                    flush=True,
                )

                upper = message.upper()

                # Kuota 429 = per PROJECT, bukan per model. Menunggu lalu
                # mencoba model lain hanya membuang ~2 menit (4 model x 3
                # attempt) dan tetap gagal. Langsung lempar supaya rantai
                # fallback (Pollinations) segera dipakai.
                if "429" in upper or "RESOURCE_EXHAUSTED" in upper:
                    quota_left = (
                        "PERDAY" in upper or "PER DAY" in upper
                        or "DAILY" in upper
                    )
                    if quota_left:
                        print(
                            "[GEMINI_TEXT] KUOTA_HARIAN_HABIS -> "
                            "berhenti, serahkan ke provider berikutnya",
                            flush=True,
                        )
                        raise RuntimeError(
                            f"GEMINI_TEXT_QUOTA_EXHAUSTED: {message[:160]}"
                        )
                    # rate limit sementara: satu kali tunggu, lalu serah
                    print(
                        "[GEMINI_TEXT] RATE_LIMIT -> berhenti, "
                        "serahkan ke provider berikutnya",
                        flush=True,
                    )
                    raise RuntimeError(
                        f"GEMINI_TEXT_RATE_LIMITED: {message[:160]}"
                    )

                # 503 UNAVAILABLE = server Gemini sedang penuh (bukan per
                # model). Mencoba 4 model x timeout hanya membuang ~3 menit
                # dan tetap gagal. Langsung serahkan ke provider berikutnya
                # (Pollinations) supaya pipeline tidak terlihat macet.
                if "503" in upper or "UNAVAILABLE" in upper:
                    print(
                        "[GEMINI_TEXT] 503_UNAVAILABLE -> berhenti, "
                        "serahkan ke provider berikutnya",
                        flush=True,
                    )
                    raise RuntimeError(
                        f"GEMINI_TEXT_UNAVAILABLE: {message[:160]}"
                    )

                # Model tidak ada -> pindah model, jangan retry.
                if "404" in upper or "NOT_FOUND" in upper:
                    print(
                        f"[GEMINI_TEXT] pindah model dari {candidate_model}",
                        flush=True,
                    )
                    break

                retryable = any(
                    token in upper
                    for token in ("TIMEOUT", "DEADLINE")
                )
                if attempt >= MAX_RETRIES or not retryable:
                    break

                time.sleep(min(2 ** attempt, 10))

    raise RuntimeError(
        f"GEMINI_TEXT_FAILED: {type(last_error).__name__}: {last_error}"
    )
