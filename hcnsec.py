import json
import os
import time
import urllib.request
import urllib.error

# Text provider: HCNSEC-compatible OpenAI-style chat API.
# Credentials come from the environment ONLY (see .env.example):
#   HCNSEC_API_KEY  - API key for the chat endpoint
#   HCNSEC_BASE_URL - base URL (default https://api.hcnsec.cn/v1)
# Never commit API keys to the repo.

DEFAULT_MODEL = "auto"

# Timeout request HCNSEC: 10 menit
TIMEOUT = 600

# Maksimal 4 percobaan
MAX_RETRIES = 4


def _load_provider():
    api_key = (os.environ.get("HCNSEC_API_KEY") or "").strip()
    base_url = (
        (os.environ.get("HCNSEC_BASE_URL") or "").strip()
        or "https://api.hcnsec.cn/v1"
    )

    if not api_key:
        raise RuntimeError(
            "HCNSEC_API_KEY not set. Set HCNSEC_API_KEY in your environment "
            "(see .env.example)."
        )

    return api_key, base_url.rstrip("/")


def _clean_json_text(content):
    """Bersihkan markdown fence dari jawaban model lalu parse JSON."""
    content = content.strip()
    if content.startswith("```"):
        lines = content.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        content = "\n".join(lines).strip()
    if content.lower().startswith("json\n"):
        content = content[5:].strip()
    return json.loads(content)


def chat_json(system_prompt, user_prompt, model=DEFAULT_MODEL):
    """
    Provider teks.

    Default sekarang Cloudflare Workers AI lewat cloudflare_text.py,
    karena HCNSEC tidak lagi menyediakan model Kimi-K2.6 (404).

    Set SAINS_TEXT_PROVIDER=hcnsec untuk memaksa jalur HCNSEC lama.
    """
    provider = os.environ.get("SAINS_TEXT_PROVIDER", "").strip().lower()
    skip_cloudflare = os.environ.get("SAINS_SKIP_CLOUDFLARE", "").strip() == "1"

    if provider != "hcnsec" and not skip_cloudflare:
        try:
            import cloudflare_text

            if cloudflare_text.credentials_available():
                print(
                    "[TEXT] PROVIDER=CLOUDFLARE",
                    flush=True,
                )
                try:
                    return cloudflare_text.chat_json(
                        system_prompt,
                        user_prompt,
                    )
                except Exception as exc:
                    print(
                        f"[TEXT] CLOUDFLARE_FAILED="
                        f"{type(exc).__name__}: {str(exc)[:160]}",
                        flush=True,
                    )
                    print(
                        "[TEXT] FALLBACK=GEMINI",
                        flush=True,
                    )
            else:
                print(
                    "[TEXT] Cloudflare credentials missing, "
                    "fallback ke GEMINI",
                    flush=True,
                )
        except ImportError as exc:
            print(
                f"[TEXT] cloudflare_text tidak bisa diimport ({exc}), "
                f"fallback ke GEMINI",
                flush=True,
            )

    # Gemini jadi provider teks kedua: kuota Cloudflare harian
    # (10.000 neuron) habis jauh sebelum pipeline selesai, dan
    # HCNSEC sudah 503.
    try:
        import gemini_text

        if gemini_text.credentials_available():
            print("[TEXT] PROVIDER=GEMINI", flush=True)
            return gemini_text.chat_json(
                system_prompt,
                user_prompt,
            )
    except Exception as exc:
        print(
            f"[TEXT] GEMINI_FAILED={type(exc).__name__}: {str(exc)[:160]}",
            flush=True,
        )

    # Pollinations: provider gratis tanpa API key. Dipakai saat Cloudflare
    # (kuota 10k neurons habis) DAN Gemini (429) sama-sama menolak.
    # Tidak butuh kredensial, jadi tidak ada gate credentials_available().
    if provider != "hcnsec":
        try:
            import pollinations_text

            print("[TEXT] PROVIDER=POLLINATIONS", flush=True)
            return pollinations_text.chat_json(system_prompt, user_prompt)
        except Exception as exc:
            print(
                f"[TEXT] POLLINATIONS_FAILED="
                f"{type(exc).__name__}: {str(exc)[:160]}",
                flush=True,
            )

    print("[TEXT] PROVIDER=HCNSEC", flush=True)

    # API key comes from HCNSEC_API_KEY (see .env.example).
    api_key, base_url = _load_provider()

    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": system_prompt,
            },
            {
                "role": "user",
                "content": user_prompt,
            },
        ],
        "temperature": 0.7,
        "stream": False,
    }

    raw = json.dumps(payload).encode("utf-8")

    last_error = None

    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            base_url + "/chat/completions",
            data=raw,
            method="POST",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )

        try:
            print(
                f"[HCNSEC] Attempt {attempt}/{MAX_RETRIES} "
                f"model={model} timeout={TIMEOUT}s",
                flush=True,
            )

            with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
                result = json.loads(response.read().decode("utf-8"))

            content = result["choices"][0]["message"]["content"].strip()

            # Bersihkan markdown fence jika model membungkus JSON.
            if content.startswith("```"):
                lines = content.splitlines()

                if lines and lines[0].startswith("```"):
                    lines = lines[1:]

                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]

                content = "\n".join(lines).strip()

            # Jika model menulis "json" di depan.
            if content.lower().startswith("json\n"):
                content = content[5:].strip()

            return json.loads(content)

        except Exception as e:
            last_error = e

            print(
                f"[HCNSEC] Attempt {attempt}/{MAX_RETRIES} failed: {e}",
                flush=True,
            )

            if attempt < MAX_RETRIES:
                wait_time = 10 * (2 ** (attempt - 1))

                print(
                    f"[HCNSEC] Retrying in {wait_time}s...",
                    flush=True,
                )

                time.sleep(wait_time)

    raise RuntimeError(
        f"HCNSEC gagal setelah {MAX_RETRIES} percobaan: {last_error}"
    )