"""Provider gambar Stable Horde (AI diffusion gratis, tanpa watermark).

Kenapa dipakai: Cloudflare Workers AI kehabisan kuota neuron harian
dan model gambar Gemini kena 429. Stable Horde menghasilkan gambar
AI asli TANPA watermark, gratis, dan mendukung rasio portrait 9:16.

Model dipilih yang fotorealistis (Juggernaut XL, AlbedoBase XL,
AbsoluteReality) supaya cocok untuk dokumenter sains.

Kontrak:
    generate_image(prompt, output_path, scene_no, subject=None) -> dict
"""

import base64
import json
import os
import time
import urllib.error
import urllib.request

API = "https://stablehorde.net/api/v2"

# Anonim (0000000000) boleh untuk ukuran <= 891x891 dan model dengan
# budget sampler rendah. Juggernaut XL terbukti menerima 768x1344.
API_KEY = os.getenv("STABLEHORDE_API_KEY", "0000000000").strip() or "0000000000"

WIDTH = 768
HEIGHT = 1344
STEPS = 30

# Urutan model: fotorealistis dulu, lalu cadangan yang lebih ringan.
MODELS = [
    "Juggernaut XL",
    "AlbedoBase XL (SDXL)",
    "AbsoluteReality",
    "Deliberate",
    "stable_diffusion",
]

NEGATIVE = (
    "text, watermark, logo, signature, caption, subtitle, ui, frame, "
    "border, low quality, blurry, deformed, extra limbs, cartoon, "
    "anime, oversaturated, jpeg artifacts"
)

# Batas tunggu per job (detik). Antrian publik bisa 10-15 menit.
POLL_INTERVAL = 10
MAX_WAIT = 1500

USER_AGENT = "ai-video-generator/1.0 (faceless video pipeline)"


def _request(path, data=None, method=None, retries=4):
    url = f"{API}{path}"
    headers = {
        "apikey": API_KEY,
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"

    last_error = None
    for attempt in range(1, retries + 1):
        request = urllib.request.Request(
            url, data=body, headers=headers, method=method or ("POST" if body else "GET")
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                return json.loads(response.read().decode("utf-8", "replace"))
        except Exception as exc:
            last_error = exc
            message = f"{type(exc).__name__}: {exc}"
            network = any(
                token in message
                for token in (
                    "getaddrinfo",
                    "10053",
                    "10054",
                    "ConnectionReset",
                    "ConnectionError",
                    "timed out",
                    "Temporary failure",
                    "RemoteDisconnected",
                )
            )
            print(
                f"[HORDE] request {path} attempt {attempt}/{retries} "
                f"FAILED {message[:120]}",
                flush=True,
            )
            if attempt < retries:
                # jaringan putus sebentar: tunggu lalu ulangi
                time.sleep(min(3 * attempt, 15) if network else 2)
                continue
            break

    raise RuntimeError(f"HORDE_REQUEST_FAILED {path}: {type(last_error).__name__}: {last_error}")


def credentials_available():
    """Horde selalu bisa dipakai (slot anonim)."""
    return True


def _submit(prompt, model):
    payload = {
        "prompt": f"{prompt}\n\n###\nNegative prompt: {NEGATIVE}",
        "params": {
            "width": WIDTH,
            "height": HEIGHT,
            "steps": STEPS,
            "n": 1,
            "sampler_name": "k_euler",
            "cfg_scale": 7.0,
        },
        "nsfw": False,
        "models": [model],
        "r2": True,
    }
    result = _request("/generate/async", payload)
    job_id = result.get("id")
    if not job_id:
        raise RuntimeError(f"HORDE_NO_JOB_ID: {result}")
    return job_id


def _wait(job_id, scene_no):
    started = time.time()

    while time.time() - started < MAX_WAIT:
        time.sleep(POLL_INTERVAL)

        check = _request(f"/generate/check/{job_id}")

        if check.get("faulted"):
            raise RuntimeError(f"HORDE_FAULTED: {check}")

        if check.get("done"):
            return _fetch(job_id, scene_no)

        print(
            f"[HORDE] scene={scene_no} waiting "
            f"pos={check.get('queue_position')} "
            f"eta={check.get('wait_time')}s "
            f"elapsed={int(time.time() - started)}s",
            flush=True,
        )

    raise RuntimeError(f"HORDE_TIMEOUT after {MAX_WAIT}s")


def _fetch(job_id, scene_no):
    status = _request(f"/generate/status/{job_id}")
    generations = status.get("generations") or []
    if not generations:
        raise RuntimeError(f"HORDE_NO_GENERATION: {status}")

    generation = generations[0]

    if generation.get("censored"):
        # false positive NSFW; tetap tolak karena gambar disensor
        raise RuntimeError("HORDE_CENSORED_FALSE_POSITIVE")

    url = generation.get("img")
    if not url:
        raise RuntimeError("HORDE_NO_IMAGE_URL")

    # Download tahan gangguan jaringan: URL R2 hanya hidup ~30 menit,
    # jadi kalau koneksi putus sesaat gambar bisa hilang permanen.
    data = None
    last_error = None
    for attempt in range(1, 5):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=180) as response:
                data = response.read()
            if len(data) >= 5000:
                break
            last_error = RuntimeError(f"bytes={len(data)}")
        except Exception as exc:
            last_error = exc
            print(
                f"[HORDE] scene={scene_no} download attempt "
                f"{attempt}/4 gagal {type(exc).__name__}: {str(exc)[:100]}",
                flush=True,
            )
            time.sleep(3 * attempt)

    if data is None or len(data) < 5000:
        raise RuntimeError(f"HORDE_IMAGE_TOO_SMALL / DOWNLOAD_FAILED: {last_error}")

    return data, generation


def generate_image(prompt, output_path, scene_no, subject=None):
    """Kirim prompt ke Stable Horde dan simpan hasilnya."""
    errors = []

    for model in MODELS:
        try:
            print(f"[HORDE] scene={scene_no} submit model={model}", flush=True)
            job_id = _submit(prompt, model)
            print(f"[HORDE] scene={scene_no} job={job_id}", flush=True)

            data, generation = _wait(job_id, scene_no)

            with open(output_path, "wb") as handle:
                handle.write(data)

            print(
                f"[HORDE] scene={scene_no} OK model={model} bytes={len(data)}",
                flush=True,
            )

            return {
                "provider": f"stablehorde/{model}",
                "model": model,
                "job_id": job_id,
                "seed": generation.get("seed"),
                "prompt": prompt,
                "source_url": generation.get("img", "").split("?")[0],
            }

        except Exception as exc:
            errors.append(f"{model}: {type(exc).__name__}: {exc}")
            print(
                f"[HORDE] scene={scene_no} model={model} FAILED "
                f"{type(exc).__name__}: {str(exc)[:160]}",
                flush=True,
            )
            continue

    raise RuntimeError("HORDE_ALL_MODELS_FAILED :: " + " | ".join(errors))
