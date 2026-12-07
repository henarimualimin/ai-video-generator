import json
import os
import re
import sys
import time
from pathlib import Path

import requests

from hcnsec import chat_json

try:
    import cloudflare_image
except ImportError:  # pragma: no cover
    cloudflare_image = None

try:
    import gemini_image
except ImportError:  # pragma: no cover
    gemini_image = None

try:
    import stable_horde
except ImportError:  # pragma: no cover
    stable_horde = None

BASE = Path(__file__).resolve().parent
CURRENT_FILE = BASE / "current_project.txt"

HCNSEC_BASE_URL = "https://api.hcnsec.cn/v1"
HCNSEC_IMAGE_MODEL = "step-image-edit-2"

# API keys come from the environment (see .env.example).
# Provide one or more keys, comma-separated (HCNSEC_API_KEYS), or as
# HCNSEC_API_KEY_1 / HCNSEC_API_KEY_2 / HCNSEC_API_KEY_3.
def _hcnsec_keys():
    keys = []
    combined = (os.environ.get("HCNSEC_API_KEYS") or "").strip()
    if combined:
        keys.extend(k.strip() for k in combined.split(",") if k.strip())
    for i in (1, 2, 3):
        k = (os.environ.get(f"HCNSEC_API_KEY_{i}") or "").strip()
        if k:
            keys.append(k)
    return keys


HCNSEC_API_KEYS = _hcnsec_keys()

HCNSEC_REQUEST_TIMEOUT = 180

# HCNSEC can return 429 when account/provider concurrency is full.
# Use exponential backoff instead of hammering the API every 2 seconds.
HCNSEC_MAX_RETRIES_PER_SCENE = 6
HCNSEC_RETRY_WAIT_SECONDS = 10
HCNSEC_MAX_RETRY_WAIT_SECONDS = 120

# Final image size consumed by the motion/final stage.
# HCNSEC may return 1360x768 even when 768x1360 is requested,
# so the downloaded image is normalized here before motion rendering.
PORTRAIT_WIDTH = 768
PORTRAIT_HEIGHT = 1360

# Blurred background settings used only when HCNSEC returns landscape.
PORTRAIT_BACKGROUND_BLUR = 32
PORTRAIT_BACKGROUND_DARKEN = 0.42



def load_json(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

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
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        text.strip() + "\n",
        encoding="utf-8"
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


def ffprobe_duration(path):
    import subprocess

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "error",
            "-show_entries", "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path)
        ],
        capture_output=True,
        text=True,
        check=True
    )

    return float(result.stdout.strip())


def read_sections(path):
    text = Path(path).read_text(
        encoding="utf-8-sig"
    )

    labels = [
        "HOOK",
        "BUILD-UP",
        "TENSION",
        "TWIST / SCIENCE",
        "CLOSING"
    ]

    output = {}

    for label in labels:
        pattern = (
            r"\[" +
            re.escape(label) +
            r"\]\s*(.*?)(?=\n\[|$)"
        )

        m = re.search(
            pattern,
            text,
            flags=re.S | re.I
        )

        output[label] = (
            m.group(1).strip()
            if m else ""
        )

    return output


def build_visual_plan(
    topic,
    voiceover,
    sections,
    duration
):
    system = """
Kamu adalah visual director profesional untuk
YouTube Shorts Science Channel.

Return JSON valid saja.
Tanpa markdown.
"""

    prompt = f"""
TOPIK:
{topic}

VOICEOVER:
{voiceover}

DURASI AUDIO:
{duration:.2f} detik

SECTION:
{json.dumps(sections, ensure_ascii=False)}

Buat tepat 5 scene.

Visual harus cinematic, ilmiah, realistis,
dan cocok untuk image motion.

PENTING:
Visual akan dibuat langsung melalui HCNSEC Image Generation API,
bukan dicari dari web dan bukan melalui browser.

image_prompt wajib:
- bahasa Inggris
- photorealistic cinematic scientific imagery
- sangat spesifik tentang subjek, lingkungan, pencahayaan,
  kamera, atmosfer, skala, dan detail ilmiah
- designed for a 9:16 vertical crop even if the API returns a landscape canvas
- keep the MAIN SUBJECT large, centered, and fully inside the central vertical safe area
- keep important visual information away from the far left and far right edges
- use a strong vertical composition with clear foreground, middle ground, and background depth
- suitable for YouTube Shorts
- no text, caption, logo, watermark, UI
- tidak membuat klaim visual yang bertentangan dengan fakta research
- untuk luar angkasa gunakan visualisasi astronomi realistis
- untuk makhluk hidup gunakan anatomi yang masuk akal
- jangan membuat gambar seperti poster atau infografik

Gunakan visual_description sebagai dasar,
tetapi image_prompt harus lebih detail daripada
visual_description.

Setiap scene return:

scene_no
section
duration_sec
visual_description
image_prompt
motion

motion hanya salah satu:
slow_zoom_in
slow_zoom_out
pan_left_to_right
pan_right_to_left
push_in

Return JSON:

{{
  "title": "...",
  "scenes": [
    {{
      "scene_no": 1,
      "section": "HOOK",
      "duration_sec": 5,
      "visual_description": "...",
      "image_prompt": "...",
      "motion": "slow_zoom_in"
    }}
  ]
}}
"""

    result = chat_json(
        system,
        prompt
    )

    scenes = result.get(
        "scenes",
        []
    )

    # Provider gratis (Pollinations) kadang memotong JSON sehingga hanya
    # 3-4 scene yang terbaca. Minta ulang khusus scene yang kurang, lalu
    # gabungkan — jauh lebih andal daripada mengulang seluruh plan.
    if len(scenes) < 5:
        print(
            f"[VISUAL] SCENE_COUNT={len(scenes)} < 5 -> minta scene sisa",
            flush=True,
        )
        missing = 5 - len(scenes)
        retry_prompt = (
            f"{prompt}\n\n"
            f"PENTING: Hasil sebelumnya hanya berisi {len(scenes)} scene. "
            f"Sekarang balas HANYA JSON dengan tepat {missing} scene, "
            f"dimulai dari scene_no {len(scenes) + 1} sampai 5. "
            f"Format sama, tanpa penjelasan."
        )
        for attempt in range(1, 4):
            try:
                extra = chat_json(system, retry_prompt)
                add = extra.get("scenes", []) if isinstance(extra, dict) else []
                if add:
                    scenes = list(scenes) + list(add)
                    print(
                        f"[VISUAL] RETRY {attempt}: +{len(add)} scene "
                        f"-> total {len(scenes)}",
                        flush=True,
                    )
                if len(scenes) >= 5:
                    break
                missing = 5 - len(scenes)
                retry_prompt = (
                    f"{prompt}\n\n"
                    f"PENTING: Balas HANYA JSON dengan tepat {missing} scene, "
                    f"dimulai dari scene_no {len(scenes) + 1} sampai 5."
                )
            except Exception as exc:
                print(
                    f"[VISUAL] RETRY {attempt} gagal: "
                    f"{type(exc).__name__}: {str(exc)[:120]}",
                    flush=True,
                )
        scenes = scenes[:5]

    if len(scenes) != 5:
        raise RuntimeError(
            f"SCENE_COUNT_INVALID={len(scenes)}"
        )

    # Scene hasil sambungan bisa kehilangan field karena JSON terpotong
    # (image_prompt / motion hilang -> gambar kosong & render gagal).
    # Isi dari visual_description, atau minta ulang field itu saja.
    MOTIONS = ("slow_zoom_in", "slow_zoom_out", "pan_left_to_right",
               "pan_right_to_left", "push_in")
    for idx, scene in enumerate(scenes):
        need_prompt = not str(scene.get("image_prompt") or "").strip()
        need_motion = not str(scene.get("motion") or "").strip()
        if not (need_prompt or need_motion):
            continue

        print(
            f"[VISUAL] SCENE={scene.get('scene_no')} field kurang "
            f"(prompt={need_prompt} motion={need_motion}) -> perbaiki",
            flush=True,
        )

        # 1) coba turunkan prompt dari visual_description
        if need_prompt:
            desc = str(scene.get("visual_description") or "").strip()
            if desc:
                scene["image_prompt"] = (
                    f"Photorealistic cinematic underwater scene, 9:16 vertical, "
                    f"{desc}"
                )
            else:
                # 2) minta model membuatkan prompt khusus scene ini
                try:
                    one = chat_json(
                        "Kamu prompt engineer untuk image generator. "
                        "Balas JSON saja.",
                        f"Buat 1 image_prompt (Bahasa Inggris, 40-60 kata, "
                        f"photorealistic, 9:16 vertical) untuk scene "
                        f"{scene.get('scene_no')} yang bagiannya "
                        f"{scene.get('section')}. Balas: "
                        f'{{"image_prompt":"..."}}',
                    )
                    scene["image_prompt"] = str(
                        (one or {}).get("image_prompt") or ""
                    ).strip()
                except Exception as exc:
                    print(
                        f"[VISUAL] SCENE={scene.get('scene_no')} "
                        f"prompt fallback gagal: {type(exc).__name__}: "
                        f"{str(exc)[:100]}",
                        flush=True,
                    )

        if need_motion:
            scene["motion"] = MOTIONS[idx % len(MOTIONS)]

        if not str(scene.get("image_prompt") or "").strip():
            raise RuntimeError(
                f"SCENE_{scene.get('scene_no')}_PROMPT_EMPTY"
            )

    raw = []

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

        raw.append(
            max(0.5, d)
        )

    total = sum(raw)

    if total <= 0:
        raise RuntimeError(
            "INVALID_SCENE_DURATION"
        )

    factor = duration / total

    normalized = []

    for d in raw:
        normalized.append(
            round(
                d * factor,
                3
            )
        )

    difference = (
        duration -
        sum(normalized)
    )

    normalized[-1] = round(
        normalized[-1] + difference,
        3
    )

    for i, scene in enumerate(scenes):
        scene["duration_sec"] = normalized[i]

    return {
        "title": result.get(
            "title",
            topic
        ),
        "scenes": scenes
    }



def get_hcnsec_keys():
    return [
        key.strip()
        for key in HCNSEC_API_KEYS
        if isinstance(key, str) and key.strip()
    ]



def _retry_after_seconds(response):
    """Read Retry-After when the server provides it."""
    try:
        value = response.headers.get("Retry-After")
        if value:
            seconds = float(value)
            if seconds >= 0:
                return min(seconds, HCNSEC_MAX_RETRY_WAIT_SECONDS)
    except Exception:
        pass
    return None


def _backoff_seconds(attempt, retry_after=None):
    """Exponential backoff: 10, 20, 40, 80, 120... seconds."""
    if retry_after is not None:
        return max(0.0, retry_after)

    seconds = HCNSEC_RETRY_WAIT_SECONDS * (2 ** max(0, attempt - 1))
    return min(seconds, HCNSEC_MAX_RETRY_WAIT_SECONDS)


def _sleep_for_retry(scene_no, attempt, reason, response=None):
    retry_after = _retry_after_seconds(response) if response is not None else None
    wait = _backoff_seconds(attempt, retry_after)

    print(
        f"HCNSEC_SCENE_{scene_no:02d}_BACKOFF="
        f"{wait:.1f}s REASON={reason}"
    )
    time.sleep(wait)


def _existing_scene_image(scene_dir):
    """
    Return an already completed scene image if it is valid.
    This is critical for /resume: successful scenes must not be regenerated.
    """
    scene_dir = Path(scene_dir)
    image_path = scene_dir / "hcnsec.png"

    if not image_path.exists():
        return None

    try:
        if image_path.stat().st_size <= 10_000:
            return None

        from PIL import Image
        with Image.open(image_path) as image:
            image.verify()

        return image_path
    except Exception:
        return None


def generate_image_hcnsec(prompt, output_path, scene_no):
    """
    Generate one scene through HCNSEC only.

    429 handling:
      - Uses all configured keys in rotation.
      - Exponential backoff (10s -> 20s -> 40s -> 80s -> 120s).
      - Honors Retry-After when supplied.
      - Does not immediately hammer the same endpoint.
      - A 429 is retried as a transient rate-limit condition.

    Resume handling:
      - Existing valid hcnsec.png is reused by the caller.
    """
    keys = get_hcnsec_keys()

    if not keys:
        raise RuntimeError("HCNSEC_API_KEYS_EMPTY")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    clean_prompt = " ".join(str(prompt).split())

    print(
        f"HCNSEC_SCENE_{scene_no:02d}_PROMPT="
        f"{clean_prompt[:600]}"
    )
    print(
        f"HCNSEC_SCENE_{scene_no:02d}_KEYS_AVAILABLE={len(keys)}"
    )

    last_error = None

    for attempt in range(1, HCNSEC_MAX_RETRIES_PER_SCENE + 1):
        # Rotate keys on every retry. With two keys this alternates 1 -> 2 -> 1...
        key_index = (scene_no - 1 + attempt - 1) % len(keys)
        api_key = keys[key_index]

        print(
            f"HCNSEC_SCENE_{scene_no:02d}_ATTEMPT={attempt}"
        )
        print(
            f"HCNSEC_SCENE_{scene_no:02d}_KEY_INDEX={key_index + 1}"
        )

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        payload = {
            "model": HCNSEC_IMAGE_MODEL,
            "prompt": clean_prompt,
            "size": "768x1360",
            "n": 1,
            "response_format": "url",
        }

        try:
            response = requests.post(
                f"{HCNSEC_BASE_URL}/images/generations",
                headers=headers,
                json=payload,
                timeout=HCNSEC_REQUEST_TIMEOUT,
            )

            print(
                f"HCNSEC_SCENE_{scene_no:02d}_HTTP_STATUS="
                f"{response.status_code}"
            )

            try:
                data = response.json()
            except ValueError:
                data = {}

            # --------------------------------------------------------
            # 429 RATE LIMIT
            # --------------------------------------------------------
            if response.status_code == 429:
                message = (
                    data.get("error", {}).get("message")
                    if isinstance(data, dict)
                    else None
                )

                message = message or response.text[:500] or "429"

                print(
                    f"HCNSEC_SCENE_{scene_no:02d}_RATE_LIMIT="
                    f"{message}"
                )

                last_error = RuntimeError(
                    f"HCNSEC_429_KEY_{key_index + 1}: {message}"
                )

                if attempt < HCNSEC_MAX_RETRIES_PER_SCENE:
                    _sleep_for_retry(
                        scene_no,
                        attempt,
                        "HTTP_429",
                        response,
                    )
                    continue

                break

            # --------------------------------------------------------
            # OTHER TRANSIENT HTTP ERRORS
            # --------------------------------------------------------
            if response.status_code >= 400:
                message = (
                    data.get("error", {}).get("message")
                    if isinstance(data, dict)
                    else response.text[:500]
                )

                last_error = RuntimeError(
                    f"HCNSEC_HTTP_{response.status_code}: {message}"
                )

                if response.status_code in (
                    408, 409, 425, 500, 502, 503, 504
                ):
                    if attempt < HCNSEC_MAX_RETRIES_PER_SCENE:
                        _sleep_for_retry(
                            scene_no,
                            attempt,
                            f"HTTP_{response.status_code}",
                        )
                        continue
                    break

                # 401/403 are not automatically fixed by waiting.
                # Try the next configured key once if available.
                if response.status_code in (401, 403) and attempt < len(keys):
                    print(
                        f"HCNSEC_SCENE_{scene_no:02d}_AUTH_RETRY="
                        "trying_next_key"
                    )
                    continue

                raise last_error

            # --------------------------------------------------------
            # SUCCESS RESPONSE
            # --------------------------------------------------------
            items = data.get("data", []) if isinstance(data, dict) else []

            if not items:
                last_error = RuntimeError(
                    "HCNSEC_IMAGE_DATA_EMPTY"
                )

                if attempt < HCNSEC_MAX_RETRIES_PER_SCENE:
                    _sleep_for_retry(
                        scene_no,
                        attempt,
                        "EMPTY_IMAGE_DATA",
                    )
                    continue
                break

            first = items[0] if isinstance(items[0], dict) else {}

            image_url = first.get("url")
            image_b64 = first.get("b64_json")

            image_bytes = None
            source_url = None

            if image_url:
                source_url = image_url
                print(
                    f"HCNSEC_SCENE_{scene_no:02d}_IMAGE_URL=true"
                )

                img_response = requests.get(
                    image_url,
                    timeout=HCNSEC_REQUEST_TIMEOUT,
                )
                img_response.raise_for_status()
                image_bytes = img_response.content

            elif image_b64:
                import base64
                image_bytes = base64.b64decode(image_b64)

            else:
                last_error = RuntimeError(
                    "HCNSEC_IMAGE_RESULT_NO_URL_OR_BASE64"
                )

                if attempt < HCNSEC_MAX_RETRIES_PER_SCENE:
                    _sleep_for_retry(
                        scene_no,
                        attempt,
                        "NO_URL_OR_BASE64",
                    )
                    continue
                break

            if not image_bytes or len(image_bytes) <= 10_000:
                last_error = RuntimeError(
                    f"HCNSEC_IMAGE_TOO_SMALL={len(image_bytes or b'')}"
                )

                if attempt < HCNSEC_MAX_RETRIES_PER_SCENE:
                    _sleep_for_retry(
                        scene_no,
                        attempt,
                        "IMAGE_TOO_SMALL",
                    )
                    continue
                break

            output_path.write_bytes(image_bytes)

            print(
                f"HCNSEC_SCENE_{scene_no:02d}_DOWNLOAD=OK"
            )

            portrait_meta = normalize_to_portrait(
                output_path
            )

            print(
                f"HCNSEC_SCENE_{scene_no:02d}_BYTES="
                f"{output_path.stat().st_size}"
            )
            print(
                f"SCENE_{scene_no:02d}_IMAGE_SIZE="
                f"{portrait_meta['width']}x{portrait_meta['height']}"
            )

            return {
                "provider": "HCNSEC / Step Image",
                "model": HCNSEC_IMAGE_MODEL,
                "local_path": str(output_path),
                "bytes": output_path.stat().st_size,
                "source_url": source_url,
                "api_key_index": key_index + 1,
                "prompt": clean_prompt,
                "download_method": "HCNSEC_URL"
                    if image_url
                    else "HCNSEC_BASE64",
                "width": portrait_meta["width"],
                "height": portrait_meta["height"],
                "original_width": portrait_meta["original_width"],
                "original_height": portrait_meta["original_height"],
                "normalized": portrait_meta["normalized"],
                "normalize_method": portrait_meta["method"],
            }

        except requests.RequestException as exc:
            last_error = RuntimeError(
                f"HCNSEC_REQUEST_ERROR={type(exc).__name__}: {exc}"
            )

            print(
                f"HCNSEC_SCENE_{scene_no:02d}_REQUEST_ERROR="
                f"{type(exc).__name__}"
            )

            if attempt < HCNSEC_MAX_RETRIES_PER_SCENE:
                _sleep_for_retry(
                    scene_no,
                    attempt,
                    "REQUEST_EXCEPTION",
                )
                continue

            break

    raise last_error or RuntimeError(
        f"HCNSEC_SCENE_{scene_no:02d}_FAILED"
    )

def normalize_to_portrait(image_path):
    """
    Convert the actual HCNSEC output into a true full-frame 9:16 image.

    HCNSEC/Step Image can return 1360x768 even when 768x1360 is requested.
    A blurred letterbox is NOT used here because it makes the final video
    look like a landscape image placed inside a portrait frame.

    Strategy for landscape output:
      - scale the image until the portrait canvas is fully covered
      - center-crop to exactly 768x1360
      - never stretch the image
      - keep the main subject centered via the vertical-safe prompt

    This produces a genuine full-bleed portrait frame for the motion stage.
    """
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "PILLOW_NOT_INSTALLED. Run: python -m pip install Pillow"
        ) from exc

    image_path = Path(image_path)

    with Image.open(image_path) as source:
        source = source.convert("RGB")
        original_w, original_h = source.size

        print(
            f"HCNSEC_IMAGE_DIMENSIONS_SOURCE="
            f"{original_w}x{original_h}"
        )

        if (original_w, original_h) == (
            PORTRAIT_WIDTH,
            PORTRAIT_HEIGHT,
        ):
            print(
                f"HCNSEC_IMAGE_DIMENSIONS_OK="
                f"{original_w}x{original_h}"
            )
            return {
                "width": original_w,
                "height": original_h,
                "original_width": original_w,
                "original_height": original_h,
                "normalized": False,
                "method": "already_portrait",
            }

        # --------------------------------------------------------
        # FULL-BLEED COVER CROP
        # --------------------------------------------------------
        # Scale until BOTH portrait dimensions are covered.
        scale = max(
            PORTRAIT_WIDTH / original_w,
            PORTRAIT_HEIGHT / original_h,
        )

        scaled_w = max(1, round(original_w * scale))
        scaled_h = max(1, round(original_h * scale))

        scaled = source.resize(
            (scaled_w, scaled_h),
            Image.Resampling.LANCZOS,
        )

        # Center crop. Important: prompt generation explicitly keeps the
        # subject inside this central safe area.
        left = max(0, (scaled_w - PORTRAIT_WIDTH) // 2)
        top = max(0, (scaled_h - PORTRAIT_HEIGHT) // 2)

        right = left + PORTRAIT_WIDTH
        bottom = top + PORTRAIT_HEIGHT

        # Defensive bounds correction.
        if right > scaled_w:
            right = scaled_w
            left = max(0, right - PORTRAIT_WIDTH)
        if bottom > scaled_h:
            bottom = scaled_h
            top = max(0, bottom - PORTRAIT_HEIGHT)

        canvas = scaled.crop((left, top, right, bottom))

        if canvas.size != (
            PORTRAIT_WIDTH,
            PORTRAIT_HEIGHT,
        ):
            canvas = canvas.resize(
                (PORTRAIT_WIDTH, PORTRAIT_HEIGHT),
                Image.Resampling.LANCZOS,
            )

        canvas.save(
            image_path,
            format="PNG",
            optimize=True,
        )

        final_w, final_h = canvas.size

        print(
            f"HCNSEC_IMAGE_NORMALIZED="
            f"{final_w}x{final_h}"
        )
        print(
            f"HCNSEC_IMAGE_ORIGINAL="
            f"{original_w}x{original_h}"
        )
        print(
            "HCNSEC_IMAGE_NORMALIZE_METHOD="
            "FULL_BLEED_CENTER_CROP"
        )
        print(
            f"HCNSEC_IMAGE_CROP_SOURCE="
            f"{scaled_w}x{scaled_h}"
        )
        print(
            f"HCNSEC_IMAGE_CROP_BOX="
            f"{left},{top},{right},{bottom}"
        )

        if (final_w, final_h) != (
            PORTRAIT_WIDTH,
            PORTRAIT_HEIGHT,
        ):
            raise RuntimeError(
                f"HCNSEC_PORTRAIT_NORMALIZATION_FAILED="
                f"{final_w}x{final_h}"
            )

        return {
            "width": final_w,
            "height": final_h,
            "original_width": original_w,
            "original_height": original_h,
            "normalized": True,
            "method": "full_bleed_center_crop",
        }


def _cloudflare_ready():
    """Cloudflare dipakai hanya kalau modul + kredensial tersedia."""
    if os.environ.get("SAINS_SKIP_CLOUDFLARE", "").strip() == "1":
        return False
    return bool(
        cloudflare_image is not None
        and cloudflare_image.credentials_available()
    )


def generate_scene_with_hcnsec(scene, scene_dir):
    prompt = str(
        scene.get("image_prompt", "")
    ).strip()

    if not prompt:
        prompt = str(
            scene.get("visual_description", "")
        ).strip()

    if not prompt:
        raise RuntimeError(
            "HCNSEC_IMAGE_PROMPT_EMPTY"
        )

    scene_no = int(scene.get("scene_no", 0))

    output_path = (
        Path(scene_dir) / "hcnsec.png"
    )

    # ============================================================
    # PROVIDER PRIORITY
    # ============================================================
    # Urutan: CLOUDFLARE -> GEMINI -> NASA ARCHIVE -> HCNSEC
    #
    # Cloudflare Workers AI punya kuota harian 10.000 neuron yang
    # habis jauh sebelum 5 scene selesai (HTTP 429).
    # HCNSEC sudah tidak menyediakan model gambar (404).
    # GEMINI_IMAGE memakai model gambar Gemini bila kuota ada.
    # NASA ARCHIVE dipakai sebagai jaring terakhir: foto ilmiah
    # domain publik, tanpa watermark.
    if _cloudflare_ready():
        print(
            f"SCENE_{scene_no:02d}_PROVIDER=CLOUDFLARE"
        )

        try:
            meta = (
                cloudflare_image
                .generate_image_cloudflare(
                    prompt,
                    output_path,
                    scene_no,
                )
            )

            portrait_meta = normalize_to_portrait(
                output_path
            )

            meta.update({
                "width": portrait_meta["width"],
                "height": portrait_meta["height"],
                "original_width": portrait_meta["original_width"],
                "original_height": portrait_meta["original_height"],
                "normalized": portrait_meta["normalized"],
                "normalize_method": portrait_meta["method"],
            })

            return meta

        except Exception as exc:
            print(
                f"SCENE_{scene_no:02d}_CLOUDFLARE_FAILED="
                f"{type(exc).__name__}"
            )
            print(
                f"SCENE_{scene_no:02d}_FALLBACK=GEMINI_IMAGE"
            )

    if gemini_image is not None:
        print(
            f"SCENE_{scene_no:02d}_PROVIDER=GEMINI_IMAGE"
        )

        try:
            meta = gemini_image.generate_image(
                prompt,
                output_path,
                scene_no,
                subject=scene.get("visual_subject"),
            )

            portrait_meta = normalize_to_portrait(
                output_path
            )

            meta.update({
                "width": portrait_meta["width"],
                "height": portrait_meta["height"],
                "original_width": portrait_meta["original_width"],
                "original_height": portrait_meta["original_height"],
                "normalized": portrait_meta["normalized"],
                "normalize_method": portrait_meta["method"],
            })

            return meta

        except Exception as exc:
            print(
                f"SCENE_{scene_no:02d}_GEMINI_IMAGE_FAILED="
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )
            print(
                f"SCENE_{scene_no:02d}_FALLBACK=HORDE"
            )

    # Stable Horde: gambar AI gratis tanpa watermark, portrait native.
    # Dipakai setelah Gemini kena 429 kuota harian.
    if stable_horde is not None:
        print(
            f"SCENE_{scene_no:02d}_PROVIDER=HORDE"
        )

        try:
            meta = stable_horde.generate_image(
                prompt,
                output_path,
                scene_no,
                subject=scene.get("visual_subject"),
            )

            portrait_meta = normalize_to_portrait(
                output_path
            )

            meta.update({
                "width": portrait_meta["width"],
                "height": portrait_meta["height"],
                "original_width": portrait_meta["original_width"],
                "original_height": portrait_meta["original_height"],
                "normalized": portrait_meta["normalized"],
                "normalize_method": portrait_meta["method"],
            })

            return meta

        except Exception as exc:
            print(
                f"SCENE_{scene_no:02d}_HORDE_FAILED="
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )
            print(
                f"SCENE_{scene_no:02d}_FALLBACK=NASA"
            )

    # NASA / ESA archive: foto ilmiah domain publik, tanpa watermark.
    if gemini_image is not None:
        try:
            print(
                f"SCENE_{scene_no:02d}_PROVIDER=NASA_ARCHIVE"
            )
            meta = gemini_image._nasa_image(
                prompt,
                output_path,
                scene_no,
                subject=scene.get("visual_subject"),
            )

            portrait_meta = normalize_to_portrait(
                output_path
            )

            meta.update({
                "width": portrait_meta["width"],
                "height": portrait_meta["height"],
                "original_width": portrait_meta["original_width"],
                "original_height": portrait_meta["original_height"],
                "normalized": portrait_meta["normalized"],
                "normalize_method": portrait_meta["method"],
            })

            return meta

        except Exception as exc:
            print(
                f"SCENE_{scene_no:02d}_NASA_FAILED="
                f"{type(exc).__name__}: {str(exc)[:160]}"
            )
            print(
                f"SCENE_{scene_no:02d}_FALLBACK=HCNSEC"
            )

    print(
        f"SCENE_{scene_no:02d}_PROVIDER=HCNSEC"
    )

    if os.environ.get("SAINS_SKIP_HCNSEC", "").strip() == "1":
        raise RuntimeError(
            f"SCENE_{scene_no:02d}_ALL_IMAGE_PROVIDERS_EXHAUSTED "
            "(HCNSEC disabled via SAINS_SKIP_HCNSEC)"
        )

    return generate_image_hcnsec(
        prompt,
        output_path,
        scene_no,
    )


def create_visual_sources_file(
    project,
    scenes
):
    lines = []

    for scene in scenes:
        meta = scene.get(
            "download"
        )

        if not meta:
            continue

        lines.append(
            f"SCENE {scene['scene_no']}"
        )
        lines.append(
            "Provider: " +
            str(
                meta.get(
                    "provider",
                    "HCNSEC / Step Image"
                )
            )
        )
        lines.append(
            "Prompt: " +
            str(
                meta.get(
                    "prompt",
                    ""
                )
            )
        )
        lines.append(
            "Local path: " +
            str(
                meta.get(
                    "local_path",
                    ""
                )
            )
        )
        lines.append(
            "Bytes: " +
            str(
                meta.get(
                    "bytes",
                    ""
                )
            )
        )
        lines.append("")

    write_text(
        project /
        "research" /
        "visual_sources.txt",
        "\n".join(lines)
    )


def main():
    project = current_project()

    state_file = (
        project /
        "state.json"
    )

    state = load_json(
        state_file
    )

    topic = str(
        state.get(
            "topic",
            ""
        )
    ).strip()

    if not topic:
        raise RuntimeError(
            "TOPIC_NOT_FOUND"
        )

    voice_file = (
        project /
        "script" /
        "voiceover.txt"
    )

    performance_file = (
        project /
        "script" /
        "performance_script.txt"
    )

    # ============================================================
    # AUDIO INPUT
    # ============================================================
    # Pipeline sekarang memakai Gemini TTS.
    # Prioritas utama: voiceover_gemini.mp3
    # Fallback voiceover_gemini.wav dipakai bila MP3 belum ada.
    # voiceover_andra.mp3 dipertahankan hanya sebagai legacy fallback
    # agar project lama tetap bisa di-resume.
    audio_candidates = [
        project / "audio" / "voiceover_gemini.mp3",
        project / "audio" / "voiceover_gemini.wav",
        project / "audio" / "voiceover_andra.mp3",
    ]

    audio_file = next(
        (
            candidate
            for candidate in audio_candidates
            if candidate.exists() and candidate.stat().st_size > 1024
        ),
        None,
    )

    if not voice_file.exists():
        raise RuntimeError(
            "VOICEOVER_NOT_FOUND"
        )

    if not performance_file.exists():
        raise RuntimeError(
            "PERFORMANCE_SCRIPT_NOT_FOUND"
        )

    if audio_file is None:
        searched = " | ".join(str(p) for p in audio_candidates)
        raise RuntimeError(
            f"AUDIO_NOT_FOUND. Searched: {searched}"
        )

    print(
        f"AUDIO_FILE={audio_file}"
    )

    audio_duration = (
        ffprobe_duration(
            audio_file
        )
    )

    voiceover = (
        voice_file
        .read_text(
            encoding="utf-8-sig"
        )
        .strip()
    )

    sections = read_sections(
        performance_file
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

    if audio_file.name.startswith("voiceover_gemini"):
        print("AUDIO_PROVIDER=GEMINI")
    else:
        print("AUDIO_PROVIDER=LEGACY")

    print(
        "BUILDING_VISUAL_PLAN=true"
    )

    # Kalau preplan.json ada (dibuat prerender_scenes.py), pakai itu.
    # Tanpa ini, build_visual_plan dipanggil dua kali dengan hasil berbeda
    # sehingga prompt gambar dan durasi scene tidak cocok dengan render.
    preplan_file = (
        project /
        "storyboard" /
        "preplan.json"
    )

    if preplan_file.exists():
        try:
            plan = load_json(preplan_file)
            print(
                f"USING_PREPLAN={preplan_file}"
            )
        except Exception as e:
            print(
                f"PREPLAN_INVALID={e}"
            )
            plan = build_visual_plan(
                topic,
                voiceover,
                sections,
                audio_duration
            )
    else:
        plan = build_visual_plan(
            topic,
            voiceover,
            sections,
            audio_duration
        )

    images_dir = (
        project /
        "images"
    )

    storyboard_dir = (
        project /
        "storyboard"
    )

    images_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    storyboard_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    # Jangan hapus scene yang sudah berhasil.
    # /resume harus mempertahankan hasil SCENE_01, SCENE_02, dst.
    downloaded = 0

    scenes = plan["scenes"]

    # HCNSEC-only image generation.
    # No browser, Gemini tab, Playwright, or Google login is required.

    keys = get_hcnsec_keys()

    if not keys:
        raise RuntimeError(
            "HCNSEC_API_KEYS_EMPTY. "
            "Set HCNSEC_API_KEYS or HCNSEC_API_KEY_1 in your environment (see .env.example)"
        )

    print(
        f"HCNSEC_BASE_URL={HCNSEC_BASE_URL}"
    )
    print(
        f"HCNSEC_IMAGE_MODEL={HCNSEC_IMAGE_MODEL}"
    )
    print(
        f"HCNSEC_KEYS_AVAILABLE={len(keys)}"
    )

    for index, scene in enumerate(scenes):
        scene_no = int(
            scene["scene_no"]
        )

        scene_dir = (
            images_dir /
            f"scene_{scene_no:02d}"
        )

        scene_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        print(
            f"SCENE_{scene_no:02d}_START"
        )

        # ------------------------------------------------------------
        # RESUME CHECKPOINT
        # ------------------------------------------------------------
        # If this scene already has a valid image, do NOT regenerate it.
        existing_image = _existing_scene_image(scene_dir)

        if existing_image is not None:
            print(
                f"SCENE_{scene_no:02d}_RESUME_SKIP="
                f"EXISTING_IMAGE"
            )

            downloaded += 1

            existing_meta = scene.get("download") or {}
            existing_meta.update({
                "provider": existing_meta.get(
                    "provider",
                    "HCNSEC / Step Image"
                ),
                "model": existing_meta.get(
                    "model",
                    HCNSEC_IMAGE_MODEL
                ),
                "local_path": str(existing_image),
                "bytes": existing_image.stat().st_size,
                "resume_reused": True,
            })
            scene["download"] = existing_meta

            # Persist after every successful scene so a later 429
            # cannot make the completed scene disappear from state.
            state["stage"] = "VISUALS"
            state["status"] = "RUNNING"
            state["error"] = None
            state["visual_progress"] = {
                "completed": downloaded,
                "total": len(scenes),
                "last_scene": scene_no,
                "last_scene_status": "REUSED",
            }
            save_json(state_file, state)

            continue

        try:
            meta = generate_scene_with_hcnsec(
                scene,
                scene_dir
            )

            scene["download"] = meta
            scene.pop("download_error", None)
            downloaded += 1

            print(
                f"SCENE_{scene_no:02d}"
                "_HCNSEC_DOWNLOAD=OK"
            )

            print(
                f"SCENE_{scene_no:02d}"
                f"_BYTES={meta.get('bytes')}"
            )

            print(
                f"SCENE_{scene_no:02d}_IMAGE_SIZE="
                f"{meta.get('width')}x{meta.get('height')}"
            )

            # Persist successful scene immediately.
            state["stage"] = "VISUALS"
            state["status"] = "RUNNING"
            state["error"] = None
            state["visual_progress"] = {
                "completed": downloaded,
                "total": len(scenes),
                "last_scene": scene_no,
                "last_scene_status": "SUCCESS",
            }
            save_json(state_file, state)

        except Exception as e:
            scene[
                "download_error"
            ] = str(e)

            state["stage"] = "VISUALS"
            state["status"] = "ERROR"
            state["error"] = (
                f"VISUAL_SCENE_{scene_no:02d}_FAILED: {e}"
            )
            state["visual_progress"] = {
                "completed": downloaded,
                "total": len(scenes),
                "failed_scene": scene_no,
                "last_scene_status": "FAILED",
                "error": str(e),
            }
            save_json(state_file, state)

            print(
                f"SCENE_{scene_no:02d}"
                "_HCNSEC_DOWNLOAD=FAIL"
            )

            print(
                f"SCENE_{scene_no:02d}"
                f"_ERROR={e}"
            )

            # Strict sequential policy:
            # Scene N must succeed before Scene N+1 starts.
            raise RuntimeError(
                f"VISUAL_SCENE_{scene_no:02d}_FAILED"
            ) from e

        # Small pause prevents unnecessary burst traffic.
        if index < len(scenes) - 1:
            time.sleep(2.0)

    final_plan = {
        "title": plan.get(
            "title",
            topic
        ),
        "topic": topic,
        "audio_duration": (
            audio_duration
        ),
        "downloaded_count": (
            downloaded
        ),
        "scenes": scenes
    }

    plan_file = (
        storyboard_dir /
        "scene_plan.json"
    )

    save_json(
        plan_file,
        final_plan
    )

    create_visual_sources_file(
        project,
        scenes
    )

    # HARD GATE:
    # 0/5 atau 4/5 TIDAK BOLEH PASS.
    if downloaded != 5:

        state["status"] = "ERROR"

        state["error"] = (
            f"Visual hard gate failed: "
            f"{downloaded}/5"
        )

        save_json(
            state_file,
            state
        )

        print(
            "VISUAL_HARD_GATE=FAIL"
        )

        print(
            f"DOWNLOADED="
            f"{downloaded}/5"
        )

        raise RuntimeError(
            state["error"]
        )

    state["stage"] = (
        "VISUALS"
    )

    state["status"] = (
        "RUNNING"
    )

    state["visual_progress"] = {
        "completed": downloaded,
        "total": len(scenes),
        "last_scene_status": "ALL_SUCCESS",
    }

    state["error"] = None

    state.setdefault(
        "artifacts",
        {}
    )

    state[
        "artifacts"
    ][
        "scene_plan"
    ] = str(plan_file)

    state[
        "artifacts"
    ][
        "images_root"
    ] = str(images_dir)

    state[
        "artifacts"
    ][
        "visual_sources"
    ] = str(
        project /
        "research" /
        "visual_sources.txt"
    )

    save_json(
        state_file,
        state
    )

    print(
        "VISUAL_HARD_GATE=PASS"
    )

    print(
        "VISUAL_STAGE_RESULT=SUCCESS"
    )

    print(
        "DOWNLOADED=5/5"
    )

    print(
        f"SCENE_PLAN="
        f"{plan_file}"
    )

    print(
        "NEXT_STAGE=MOTION"
    )


if __name__ == "__main__":

    try:
        main()

    except Exception as e:

        print(
            "VISUAL_STAGE_RESULT=ERROR"
        )

        print(
            f"ERROR="
            f"{type(e).__name__}: "
            f"{e}"
        )

        sys.exit(1)