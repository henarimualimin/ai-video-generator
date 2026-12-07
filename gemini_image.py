"""Provider gambar untuk pipeline Science Channel.

Rantai yang dipakai, berurutan:

  1. GEMINI IMAGE   - model gambar Gemini (bila kuota masih ada)
  2. NASA / ESA     - arsip foto ilmiah domain publik, TANPA watermark
  3. (gagal)        - lempar error jujur, jangan pakai gambar ber-watermark

Kenapa bukan Pollinations: hasilnya selalu membawa watermark
"pollinations.ai" di pojok kanan bawah, jadi tidak layak untuk
video yang dipublikasikan.

Kontrak fungsi:
    generate_image(prompt, output_path, scene_no, subject=None) -> dict
"""

import io
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

# Model gambar Gemini, dari yang paling baru ke paling kompatibel.
GEMINI_IMAGE_MODELS = [
    "gemini-3.1-flash-image",
    "gemini-3-pro-image",
    "gemini-2.5-flash-image",
]

TIMEOUT = 120
MAX_RETRIES = 2

USER_AGENT = "ai-video-generator/1.0 (faceless video pipeline)"


def _api_key():
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key:
        return key
    try:
        from gemini_tts import get_api_key

        return get_api_key()
    except Exception:
        return ""


def credentials_available():
    return bool(_api_key())


# ---------------------------------------------------------------
# 1. GEMINI IMAGE
# ---------------------------------------------------------------
def _gemini_image(prompt, output_path, scene_no):
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=_api_key())
    last_error = None

    for model in GEMINI_IMAGE_MODELS:
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                print(
                    f"[GEMINI_IMG] scene={scene_no} model={model} "
                    f"attempt={attempt}",
                    flush=True,
                )
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_modalities=["IMAGE"],
                    ),
                )

                for candidate in (response.candidates or []):
                    content = getattr(candidate, "content", None)
                    if not content or not content.parts:
                        continue
                    for part in content.parts:
                        blob = getattr(part, "inline_data", None)
                        if blob is not None and getattr(blob, "data", None):
                            with open(output_path, "wb") as fh:
                                fh.write(blob.data)
                            return {
                                "provider": f"gemini/{model}",
                                "model": model,
                                "prompt": prompt,
                            }
                raise RuntimeError("GEMINI_IMG_NO_INLINE_DATA")

            except Exception as exc:
                last_error = exc
                message = str(exc)
                print(
                    f"[GEMINI_IMG] scene={scene_no} model={model} "
                    f"FAILED {type(exc).__name__}: {message[:160]}",
                    flush=True,
                )
                # 429 = kuota habis; pindah model, bukan retry model sama
                if "429" in message or "RESOURCE_EXHAUSTED" in message.upper():
                    break
                if attempt < MAX_RETRIES:
                    time.sleep(min(2 ** attempt, 8))

    raise RuntimeError(
        f"GEMINI_IMG_ALL_FAILED: {type(last_error).__name__}: {last_error}"
    )


# ---------------------------------------------------------------
# 2. NASA / ESA ARCHIVE
# ---------------------------------------------------------------
def _http_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def _download(url, output_path):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        data = response.read()
    if len(data) < 5000:
        raise RuntimeError(f"NASA_DOWNLOAD_TOO_SMALL bytes={len(data)}")
    with open(output_path, "wb") as fh:
        fh.write(data)
    return len(data)


def _nasa_search(query, limit=20):
    """Cari aset gambar di NASA Image and Video Library."""
    url = (
        "https://images-api.nasa.gov/search?"
        + urllib.parse.urlencode({"q": query, "media_type": "image"})
    )
    data = _http_json(url)
    items = (
        data.get("collection", {}).get("items", [])
    )
    results = []
    for item in items[:limit]:
        links = item.get("links") or []
        meta = (item.get("data") or [{}])[0]
        best = _pick_best_link(links)
        if not best:
            continue
        results.append(
            {
                "href": best,
                "title": meta.get("title", ""),
                "nasa_id": meta.get("nasa_id", ""),
                "width": best_width(links),
            }
        )
    # utamakan resolusi besar
    results.sort(key=lambda r: r["width"], reverse=True)
    return results


def best_width(links):
    widest = 0
    for link in links:
        try:
            widest = max(widest, int(link.get("width") or 0))
        except (TypeError, ValueError):
            continue
    return widest


def _pick_best_link(links):
    """Pilih URL gambar terbesar dari daftar links NASA.

    NASA sudah menyediakan URL siap pakai di links[] dengan
    rel 'canonical' (resolusi penuh) dan 'preview' (thumb).
    Tidak perlu parsing manifest JSON.
    """
    best_url = None
    best_area = -1

    for link in links:
        href = link.get("href")
        if not href:
            continue
        if not href.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        if "~thumb" in href.lower() or "~small" in href.lower():
            continue
        try:
            area = int(link.get("width") or 0) * int(link.get("height") or 0)
        except (TypeError, ValueError):
            area = 0
        if area > best_area:
            best_area = area
            best_url = href

    return best_url


def _nasa_image(prompt, output_path, scene_no, subject=None):
    """Ambil foto ilmiah asli (domain publik) sebagai ganti generate."""
    queries = []
    if subject:
        queries.append(subject)
    # potongan prompt sebagai query cadangan
    words = [w for w in prompt.replace(",", " ").split() if len(w) > 3]
    if words:
        queries.append(" ".join(words[:5]))

    last_error = None
    for query in queries:
        try:
            print(f"[NASA_IMG] scene={scene_no} query={query!r}", flush=True)
            candidates = _nasa_search(query)
            if not candidates:
                print(
                    f"[NASA_IMG] scene={scene_no} nol hasil untuk {query!r}",
                    flush=True,
                )
                continue
            for candidate in candidates:
                try:
                    size = _download(candidate["href"], output_path)
                    print(
                        f"[NASA_IMG] scene={scene_no} OK "
                        f"{candidate['nasa_id']} {candidate['width']}px "
                        f"bytes={size}",
                        flush=True,
                    )
                    return {
                        "provider": "nasa",
                        "nasa_id": candidate["nasa_id"],
                        "title": candidate["title"],
                        "source_url": candidate["href"],
                        "width_source": candidate["width"],
                        "prompt": prompt,
                        "query": query,
                    }
                except Exception as exc:
                    last_error = exc
                    continue
        except Exception as exc:
            last_error = exc
            print(
                f"[NASA_IMG] scene={scene_no} query gagal "
                f"{type(exc).__name__}: {str(exc)[:120]}",
                flush=True,
            )

    raise RuntimeError(
        f"NASA_IMG_FAILED: {type(last_error).__name__}: {last_error}"
    )


# ---------------------------------------------------------------
# PUBLIC ENTRY
# ---------------------------------------------------------------
def generate_image(prompt, output_path, scene_no, subject=None):
    """Coba Gemini dulu, lalu arsip NASA.

    Mengembalikan dict metadata. Melempar RuntimeError bila semua
    provider gagal - tidak pernah mengembalikan gambar palsu atau
    ber-watermark.
    """
    errors = []

    if credentials_available():
        try:
            return _gemini_image(prompt, output_path, scene_no)
        except Exception as exc:
            errors.append(f"gemini: {type(exc).__name__}: {exc}")
            print(
                f"[IMG] scene={scene_no} gemini gagal, coba NASA",
                flush=True,
            )
    else:
        errors.append("gemini: kredensial tidak tersedia")

    try:
        return _nasa_image(prompt, output_path, scene_no, subject=subject)
    except Exception as exc:
        errors.append(f"nasa: {type(exc).__name__}: {exc}")

    raise RuntimeError(
        f"ALL_IMAGE_PROVIDERS_FAILED scene={scene_no} :: " + " | ".join(errors)
    )
