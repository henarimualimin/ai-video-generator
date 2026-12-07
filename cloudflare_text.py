"""
Cloudflare Workers AI — text generation provider.

Pengganti HCNSEC chat. Dipakai oleh hcnsec.chat_json() sebagai
provider utama, sehingga pipeline_core.py dan visual_stage.py
tidak perlu diubah importnya.

Kredensial dibaca dari environment variable (see .env.example):
  CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN

Format request Workers AI:
  POST /client/v4/accounts/{account_id}/ai/run/{model}
  {"messages":[{"role":"system",...},{"role":"user",...}], "max_tokens": N}

Format response berbeda per model:
  - llama / mistral / qwen: {"result": {"response": "text"}}
  - gpt-oss (OpenAI-compatible): {"result": {"choices":[{"message":{"content":...}}]}}
Keduanya ditangani di _extract_text().
"""

import json
import os
import time
from pathlib import Path

import requests


CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"

# Model teks dicoba berurutan. Yang pertama tersedia & sukses dipakai.
CLOUDFLARE_TEXT_MODELS = [
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "@cf/openai/gpt-oss-120b",
    "@cf/meta/llama-4-scout-17b-16e-instruct",
    "@cf/qwen/qwen2.5-coder-32b-instruct",
    "@cf/mistralai/mistral-small-3.1-24b-instruct",
    "@cf/meta/llama-3.1-8b-instruct",
]

REQUEST_TIMEOUT = 300
MAX_ATTEMPTS_PER_MODEL = 3
RETRY_WAIT_SECONDS = 8
MAX_RETRY_WAIT_SECONDS = 90

# Pipeline minta JSON panjang (riset + naskah). Default token kecil
# akan memotong output, jadi dinaikkan.
MAX_TOKENS = 8192

# Percobaan pertama pakai 70B (kualitas), kalau gagal turun ke model
# berikutnya. Set env CLOUDFLARE_TEXT_MODEL untuk override.
PRIMARY_MODEL = os.environ.get("CLOUDFLARE_TEXT_MODEL", "").strip()


def _clean(value):
    """Buang spasi + tanda kutip pembungkus.

    Env var CLOUDFLARE_ACCOUNT_ID may contain literal wrapping quotes
    (e.g. '"<account-id>"'), which would break the request URL.
    .strip() alone is not enough, so quotes are unwrapped here.
    """
    text = str(value or "").strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def load_credentials():
    """Ambil (account_id, api_token). Raise RuntimeError kalau kosong."""
    account_id = _clean(os.environ.get("CLOUDFLARE_ACCOUNT_ID"))
    api_token = _clean(os.environ.get("CLOUDFLARE_API_TOKEN"))

    # Credentials come from the environment only (see .env.example).
    if not account_id:
        raise RuntimeError("CLOUDFLARE_ACCOUNT_ID_MISSING")
    if not api_token:
        raise RuntimeError("CLOUDFLARE_API_TOKEN_MISSING")

    return account_id, api_token


def credentials_available():
    """True kalau kredensial lengkap. Tidak pernah raise."""
    try:
        account_id, api_token = load_credentials()
    except RuntimeError:
        return False
    return bool(account_id and api_token)


def _extract_text(data):
    """
    Ambil teks dari response Workers AI apa pun bentuknya.
    Return None kalau tidak ada teks.
    """
    if not isinstance(data, dict):
        return None

    result = data.get("result")

    # Bentuk OpenAI-compatible (gpt-oss-120b): result.choices[0].message.content
    if isinstance(result, dict):
        choices = result.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0]
            if isinstance(first, dict):
                msg = first.get("message")
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if isinstance(content, str) and content.strip():
                        return content.strip()
                text = first.get("text")
                if isinstance(text, str) and text.strip():
                    return text.strip()

        # Bentuk llama/mistral/qwen: result.response
        response = result.get("response")
        if isinstance(response, str) and response.strip():
            return response.strip()

    # Kadang top-level choices
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict):
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()

    return None


def _strip_json_fence(text):
    """Buang ```json ... ``` kalau model membungkus output."""
    content = text.strip()

    if content.startswith("```"):
        lines = content.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        content = "\n".join(lines).strip()

    if content.lower().startswith("json\n"):
        content = content[5:].strip()

    return content


def _parse_json_lenient(text):
    """
    Parse JSON dengan toleransi kesalahan umum model:
      - markdown fence
      - teks pembuka/penutup di luar objek JSON
      - trailing comma
    Raise ValueError kalau tetap gagal.
    """
    content = _strip_json_fence(text)

    try:
        return json.loads(content)
    except ValueError:
        pass

    # Ambil objek JSON terluar
    start = content.find("{")
    end = content.rfind("}")

    if start != -1 and end != -1 and end > start:
        candidate = content[start:end + 1]

        try:
            return json.loads(candidate)
        except ValueError:
            pass

        # Buang trailing comma sebelum ] atau }
        import re
        cleaned = re.sub(r",(\s*[}\]])", r"\1", candidate)

        try:
            return json.loads(cleaned)
        except ValueError:
            pass

    raise ValueError(
        f"JSON_PARSE_FAILED. Raw head: {content[:200]}"
    )


def _error_message(response):
    """Ringkas error Cloudflare jadi satu baris."""
    try:
        data = response.json()
    except ValueError:
        return (response.text or "")[:300]

    if isinstance(data, dict):
        errors = data.get("errors")
        if isinstance(errors, list) and errors:
            parts = []
            for item in errors:
                if isinstance(item, dict):
                    code = item.get("code")
                    msg = item.get("message")
                    parts.append(f"{code}:{msg}" if code else str(msg))
                else:
                    parts.append(str(item))
            return " | ".join(parts)[:300]
        if data.get("message"):
            return str(data["message"])[:300]

    return (response.text or "")[:300]


def _models_in_order():
    """Urutan model yang akan dicoba."""
    if PRIMARY_MODEL:
        rest = [m for m in CLOUDFLARE_TEXT_MODELS if m != PRIMARY_MODEL]
        return [PRIMARY_MODEL] + rest
    return list(CLOUDFLARE_TEXT_MODELS)


def chat_json(system_prompt, user_prompt, max_tokens=MAX_TOKENS):
    """
    Setara hcnsec.chat_json(): kirim system+user, balikkan dict JSON.

    Selalu mengembalikan dict hasil parse. Raise RuntimeError kalau
    semua model gagal atau output bukan JSON valid setelah retry.
    """
    account_id, api_token = load_credentials()

    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    last_error = None

    for model in _models_in_order():
        payload = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0.7,
        }

        for attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
            print(
                f"[CLOUDFLARE] Attempt {attempt}/{MAX_ATTEMPTS_PER_MODEL} "
                f"model={model}",
                flush=True,
            )

            try:
                response = requests.post(
                    f"{CLOUDFLARE_API_BASE}/accounts/{account_id}"
                    f"/ai/run/{model}",
                    headers=headers,
                    json=payload,
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException as exc:
                last_error = RuntimeError(
                    f"CLOUDFLARE_REQUEST_ERROR {model}: "
                    f"{type(exc).__name__}"
                )
                print(f"[CLOUDFLARE] {last_error}", flush=True)
                break

            if response.status_code == 429:
                detail = _error_message(response)
                last_error = RuntimeError(
                    f"CLOUDFLARE_429 {model}: {detail}"
                )

                # Kuota neuron HARIAN habis: retry & ganti model tidak
                # akan pernah berhasil, hanya membuang ~10 menit.
                # Langsung lempar supaya pemanggil jatuh ke provider
                # berikutnya (Gemini).
                if "daily free allocation" in detail.lower() or "neuron" in detail.lower():
                    print(
                        f"[CLOUDFLARE] KUOTA_HARIAN_HABIS {model} -> "
                        f"lewati semua model Cloudflare",
                        flush=True,
                    )
                    raise last_error

                wait = min(
                    RETRY_WAIT_SECONDS * (2 ** (attempt - 1)),
                    MAX_RETRY_WAIT_SECONDS,
                )
                print(
                    f"[CLOUDFLARE] rate limit, wait {wait}s", flush=True
                )
                if attempt < MAX_ATTEMPTS_PER_MODEL:
                    time.sleep(wait)
                    continue
                break

            if response.status_code in (400, 403, 404):
                last_error = RuntimeError(
                    f"CLOUDFLARE_{response.status_code} {model}: "
                    f"{_error_message(response)}"
                )
                print(f"[CLOUDFLARE] {last_error}", flush=True)
                # Model tidak tersedia untuk akun ini -> model berikutnya
                break

            if response.status_code in (408, 409, 425, 500, 502, 503, 504):
                last_error = RuntimeError(
                    f"CLOUDFLARE_{response.status_code} {model}: "
                    f"{_error_message(response)}"
                )
                if attempt < MAX_ATTEMPTS_PER_MODEL:
                    wait = min(
                        RETRY_WAIT_SECONDS * (2 ** (attempt - 1)),
                        MAX_RETRY_WAIT_SECONDS,
                    )
                    time.sleep(wait)
                    continue
                break

            if response.status_code >= 400:
                last_error = RuntimeError(
                    f"CLOUDFLARE_{response.status_code} {model}: "
                    f"{_error_message(response)}"
                )
                break

            try:
                data = response.json()
            except ValueError:
                last_error = RuntimeError(
                    f"CLOUDFLARE_NON_JSON {model}"
                )
                break

            text = _extract_text(data)

            if not text:
                last_error = RuntimeError(
                    f"CLOUDFLARE_EMPTY_TEXT {model}: "
                    f"{str(data)[:200]}"
                )
                # Coba model lain — mungkin model ini tidak mendukung
                # format messages yang diminta.
                break

            try:
                parsed = _parse_json_lenient(text)
            except ValueError as exc:
                last_error = RuntimeError(
                    f"CLOUDFLARE_BAD_JSON {model}: {exc}"
                )
                print(
                    f"[CLOUDFLARE] output bukan JSON valid, "
                    f"retry model lain",
                    flush=True,
                )
                break

            if not isinstance(parsed, dict):
                last_error = RuntimeError(
                    f"CLOUDFLARE_JSON_NOT_DICT {model}: "
                    f"{type(parsed).__name__}"
                )
                break

            print(
                f"[CLOUDFLARE] OK model={model} "
                f"keys={list(parsed.keys())[:8]}",
                flush=True,
            )
            return parsed

    raise RuntimeError(
        f"CLOUDFLARE gagal setelah semua model dicoba: {last_error}"
    )


def probe(log=print):
    """Cek model teks mana yang hidup untuk akun ini."""
    try:
        account_id, api_token = load_credentials()
    except RuntimeError as exc:
        log(f"PROBE_CREDENTIALS_FAIL: {exc}")
        return {}

    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    results = {}

    for model in CLOUDFLARE_TEXT_MODELS:
        try:
            r = requests.post(
                f"{CLOUDFLARE_API_BASE}/accounts/{account_id}"
                f"/ai/run/{model}",
                headers=headers,
                json={
                    "messages": [
                        {"role": "user",
                         "content": 'Reply JSON only: {"ok":true}'}
                    ],
                    "max_tokens": 40,
                },
                timeout=90,
            )
        except requests.RequestException as exc:
            results[model] = f"ERR {type(exc).__name__}"
            log(f"PROBE {model} -> {results[model]}")
            continue

        if r.status_code != 200:
            results[model] = f"HTTP{r.status_code} {_error_message(r)}"[:150]
        else:
            try:
                text = _extract_text(r.json())
                results[model] = (
                    f"OK {text[:50]}" if text else "200_NO_TEXT"
                )
            except ValueError:
                results[model] = "200_NON_JSON"

        log(f"PROBE {model} -> {results[model]}")

    return results


if __name__ == "__main__":
    print("=== Cloudflare Workers AI text provider ===")
    if credentials_available():
        print("CREDENTIALS=OK")
        probe()
    else:
        print("CREDENTIALS=MISSING")
        print("Set env CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN (see .env.example)")
