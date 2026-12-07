"""
Cloudflare Workers AI — image generation provider.

Dipasang sebagai pengganti HCNSEC Image, karena HCNSEC tidak lagi
menyediakan model gambar (semua images/generations -> 404 model is not found).

Kredensial dibaca dari environment variable (see .env.example):
  CLOUDFLARE_ACCOUNT_ID
  CLOUDFLARE_API_TOKEN

Endpoint resmi:
  POST https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}
  Header: Authorization: Bearer <api_token>
  Body:   {"prompt": "..."}

Model text-to-image yang didukung Workers AI (dicoba berurutan):
  @cf/black-forest-labs/flux-1-schnell   -> {"result": {"image": "<b64>"}}
  @cf/leonardo/lucid-origin              -> {"result": {"image": "<b64>"}}
  @cf/leonardo/phoenix-1.0               -> {"result": {"image": "<b64>"}}
  @cf/stabilityai/stable-diffusion-xl-base-1.0 -> raw image bytes
  @cf/bytedance/stable-diffusion-xl-lightning  -> raw image bytes
"""

import base64
import json
import os
import time
from pathlib import Path

import requests

CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4"

# Model dicoba berurutan sampai ada yang menghasilkan gambar valid.
# Urutan penting: model yang mendukung width/height portrait 9:16
# ditempatkan lebih dulu supaya tidak perlu crop besar.
#   - leonardo/*  -> menerima width & height, output native 768x1344
#   - stabilityai / bytedance -> menerima width & height
#   - flux-1-schnell -> HANYA 1024x1024 (menolak width/height), ditaruh akhir
CLOUDFLARE_IMAGE_MODELS = [
    "@cf/leonardo/phoenix-1.0",
    "@cf/leonardo/lucid-origin",
    "@cf/stabilityai/stable-diffusion-xl-base-1.0",
    "@cf/bytedance/stable-diffusion-xl-lightning",
    "@cf/black-forest-labs/flux-1-schnell",
]

REQUEST_TIMEOUT = 240
MAX_ATTEMPTS_PER_MODEL = 3
RETRY_WAIT_SECONDS = 8
MAX_RETRY_WAIT_SECONDS = 90

# Workers AI membatasi ukuran. 768x1360 tidak selalu didukung model,
# jadi kita minta kanvas portrait yang aman lalu normalisasi ke 9:16
# lewat normalize_to_portrait() di visual_stage.
REQUEST_WIDTH = 768
REQUEST_HEIGHT = 1360


def load_credentials():
    """Ambil (account_id, api_token). Raise RuntimeError kalau kosong."""
    account_id = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    api_token = (os.environ.get("CLOUDFLARE_API_TOKEN") or "").strip()

    # Credentials come from the environment only (see .env.example).
    # Never commit API tokens to the repo.
    if not account_id:
        raise RuntimeError(
            "CLOUDFLARE_ACCOUNT_ID_MISSING. Set env CLOUDFLARE_ACCOUNT_ID"
        )

    if not api_token:
        raise RuntimeError(
            "CLOUDFLARE_API_TOKEN_MISSING. Set env CLOUDFLARE_API_TOKEN"
        )

    return account_id, api_token


def credentials_available():
    """True kalau kredensial Cloudflare lengkap. Tidak pernah raise."""
    try:
        account_id, api_token = load_credentials()
    except RuntimeError:
        return False
    return bool(account_id and api_token)


def _model_url(account_id, model):
    return f"{CLOUDFLARE_API_BASE}/accounts/{account_id}/ai/run/{model}"


def _extract_image_bytes(response):
    """
    Workers AI mengembalikan format berbeda per model:
      - JSON {"result":{"image":"<base64>"}}
      - JSON {"result":{"images":[{"b64":"..."}]}} (beberapa model)
      - raw image bytes (SD / Lightning)
    Fungsi ini menormalkan semuanya jadi bytes gambar.
    """
    content_type = (response.headers.get("content-type") or "").lower()

    # Raw image (SD XL base / Lightning mengembalikan image/png langsung)
    if content_type.startswith("image/"):
        return response.content, "RAW_BYTES"

    # Selain itu harus JSON
    try:
        data = response.json()
    except ValueError:
        # Body bukan JSON dan bukan image -> bukan gambar
        return None, "NON_JSON"

    result = data.get("result") if isinstance(data, dict) else None

    if isinstance(result, str):
        # result bisa langsung base64 image
        try:
            return base64.b64decode(result), "RESULT_BASE64"
        except (ValueError, TypeError):
            return None, "RESULT_STRING_NOT_BASE64"

    if isinstance(result, dict):
        image = result.get("image")
        if isinstance(image, str) and image:
            # bisa data URL: data:image/png;base64,XXXX
            if image.startswith("data:"):
                image = image.split(",", 1)[-1]
            try:
                return base64.b64decode(image), "RESULT_IMAGE_BASE64"
            except (ValueError, TypeError):
                return None, "RESULT_IMAGE_NOT_BASE64"

        images = result.get("images")
        if isinstance(images, list) and images:
            first = images[0]
            if isinstance(first, str):
                try:
                    return base64.b64decode(first), "RESULT_IMAGES_BASE64"
                except (ValueError, TypeError):
                    return None, "RESULT_IMAGES_NOT_BASE64"
            if isinstance(first, dict):
                for key in ("b64", "image", "base64"):
                    val = first.get(key)
                    if isinstance(val, str) and val:
                        try:
                            return base64.b64decode(val), f"RESULT_IMAGES_{key}"
                        except (ValueError, TypeError):
                            return None, f"RESULT_IMAGES_{key}_INVALID"

    return None, "NO_IMAGE_IN_RESPONSE"


def _error_message(response):
    """Ringkas pesan error Cloudflare jadi satu baris."""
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


def generate_image_cloudflare(prompt, output_path, scene_no=1, log=print):
    """
    Generate satu gambar lewat Cloudflare Workers AI.

    Mengembalikan dict metadata (kompatibel dengan format HCNSEC) atau
    raise RuntimeError kalau semua model gagal.

    Metadata yang dikembalikan TIDAK menormalisasi ukuran — itu tugas
    normalize_to_portrait() di visual_stage.py.
    """
    account_id, api_token = load_credentials()

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    clean_prompt = " ".join(str(prompt).split())
    if not clean_prompt:
        raise RuntimeError("CLOUDFLARE_IMAGE_PROMPT_EMPTY")

    log(f"CLOUDFLARE_SCENE_{scene_no:02d}_PROMPT={clean_prompt[:600]}")

    headers = {
        "Authorization": f"Bearer {api_token}",
        "Content-Type": "application/json",
    }

    last_error = None

    for model in CLOUDFLARE_IMAGE_MODELS:
        payload = {
            "prompt": clean_prompt,
            "width": REQUEST_WIDTH,
            "height": REQUEST_HEIGHT,
        }

        for attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
            log(
                f"CLOUDFLARE_SCENE_{scene_no:02d}_MODEL={model} "
                f"ATTEMPT={attempt}"
            )

            try:
                response = requests.post(
                    _model_url(account_id, model),
                    headers=headers,
                    json=payload,
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException as exc:
                last_error = RuntimeError(
                    f"CLOUDFLARE_REQUEST_ERROR {model}: "
                    f"{type(exc).__name__}"
                )
                log(f"CLOUDFLARE_{scene_no:02d}_REQUEST_ERROR="
                    f"{type(exc).__name__}")
                break

            log(
                f"CLOUDFLARE_SCENE_{scene_no:02d}_HTTP="
                f"{response.status_code}"
            )

            # ---------- RATE LIMIT ----------
            if response.status_code == 429:
                retry_after = response.headers.get("retry-after")
                wait = RETRY_WAIT_SECONDS * (2 ** (attempt - 1))
                try:
                    if retry_after:
                        wait = max(wait, int(float(retry_after)))
                except (TypeError, ValueError):
                    pass
                wait = min(wait, MAX_RETRY_WAIT_SECONDS)

                last_error = RuntimeError(
                    f"CLOUDFLARE_429 {model}: {_error_message(response)}"
                )
                log(f"CLOUDFLARE_{scene_no:02d}_RATE_LIMIT wait={wait}s")

                if attempt < MAX_ATTEMPTS_PER_MODEL:
                    time.sleep(wait)
                    continue
                break

            # ---------- MODEL TIDAK TERSEDIA / PARAMETER DITOLAK ----------
            # 400/403/404/410 sering berarti model tidak aktif untuk
            # akun ini atau parameter width/height tidak didukung.
            # Coba sekali tanpa width/height, lalu pindah model.
            if response.status_code in (400, 403, 404, 410):
                msg = _error_message(response)

                if "width" in payload or "height" in payload:
                    log(
                        f"CLOUDFLARE_{scene_no:02d}_RETRY_NO_SIZE "
                        f"model={model}"
                    )
                    payload = {"prompt": clean_prompt}
                    last_error = RuntimeError(
                        f"CLOUDFLARE_{response.status_code} {model}: {msg}"
                    )
                    continue

                last_error = RuntimeError(
                    f"CLOUDFLARE_{response.status_code} {model}: {msg}"
                )
                log(
                    f"CLOUDFLARE_{scene_no:02d}_MODEL_UNUSABLE "
                    f"{model} -> {msg[:160]}"
                )
                break

            # ---------- TRANSIENT SERVER ERROR ----------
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

            # ---------- SUKSES HTTP, VALIDASI GAMBAR ----------
            image_bytes, method = _extract_image_bytes(response)

            if not image_bytes:
                last_error = RuntimeError(
                    f"CLOUDFLARE_NO_IMAGE {model}: {method}"
                )
                log(
                    f"CLOUDFLARE_{scene_no:02d}_NO_IMAGE "
                    f"{model} method={method}"
                )
                break

            if len(image_bytes) <= 10_000:
                last_error = RuntimeError(
                    f"CLOUDFLARE_IMAGE_TOO_SMALL {model}: "
                    f"{len(image_bytes)}"
                )
                log(
                    f"CLOUDFLARE_{scene_no:02d}_TOO_SMALL "
                    f"{len(image_bytes)}"
                )
                break

            output_path.write_bytes(image_bytes)

            log(
                f"CLOUDFLARE_SCENE_{scene_no:02d}_DOWNLOAD=OK "
                f"method={method} bytes={len(image_bytes)}"
            )

            return {
                "provider": "Cloudflare Workers AI",
                "model": model,
                "local_path": str(output_path),
                "bytes": len(image_bytes),
                "source_url": None,
                "prompt": clean_prompt,
                "download_method": method,
            }

    raise last_error or RuntimeError(
        f"CLOUDFLARE_SCENE_{scene_no:02d}_FAILED"
    )


def probe_models(log=print):
    """
    Cek model mana yang benar-benar menghasilkan gambar untuk akun ini.
    Dipakai untuk diagnosis cepat tanpa menjalankan pipeline penuh.
    """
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

    for model in CLOUDFLARE_IMAGE_MODELS:
        try:
            response = requests.post(
                _model_url(account_id, model),
                headers=headers,
                json={"prompt": "a simple grey sphere in space"},
                timeout=REQUEST_TIMEOUT,
            )
        except requests.RequestException as exc:
            results[model] = f"REQUEST_ERROR {type(exc).__name__}"
            log(f"PROBE {model} -> REQUEST_ERROR {type(exc).__name__}")
            continue

        if response.status_code == 200:
            image_bytes, method = _extract_image_bytes(response)
            if image_bytes and len(image_bytes) > 10_000:
                results[model] = f"OK {method} {len(image_bytes)}b"
            else:
                results[model] = f"200_BUT_NO_IMAGE {method}"
        else:
            results[model] = (
                f"HTTP_{response.status_code} {_error_message(response)}"
            )

        log(f"PROBE {model} -> {results[model][:180]}")

    return results


if __name__ == "__main__":
    print("=== Cloudflare Workers AI image provider ===")
    if credentials_available():
        print("CREDENTIALS=OK")
        probe_models()
    else:
        print("CREDENTIALS=MISSING")
        print("Set env CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN (see .env.example)")
