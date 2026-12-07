"""Provider teks gratis tanpa API key: Pollinations (OpenAI-compatible).

Dipakai sebagai fallback terakhir ketika Cloudflare (kuota 10k neurons habis)
dan Gemini (429 kuota) sama-sama menolak.

Endpoint: POST https://text.pollinations.ai/openai
Tidak butuh key. Rate limit longgar, cukup untuk 3-5 call per video
(topik, riset, skrip).

Output: mengembalikan teks mentah / dict hasil parse JSON, sama seperti
modul provider lain (cloudflare_text / gemini_text) supaya bisa dipasang
di rantai hcnsec.chat_json().
"""

import json
import re
import time
import urllib.error
import urllib.request

ENDPOINT = "https://text.pollinations.ai/openai"
MODELS = ["openai"]
TIMEOUT = 120
MAX_ATTEMPTS = 6

# Pollinations gratis: 1 balasan per 45 detik per IP (error 402 FREE_LIMIT).
# Pipeline memanggil beberapa kali berturut-turut (topik -> riset -> skrip ->
# plan visual), jadi tanpa throttle panggilan ke-2 dan seterusnya PASTI
# ditolak 402 dan seluruh tahap gagal. Kita jaga jarak minimum sendiri.
MIN_INTERVAL = 46.0
_last_call_ts = 0.0


def _throttle():
    """Pastikan jarak antar panggilan >= MIN_INTERVAL detik."""
    global _last_call_ts
    if _last_call_ts:
        elapsed = time.time() - _last_call_ts
        if elapsed < MIN_INTERVAL:
            wait = MIN_INTERVAL - elapsed
            print(f"[POLLINATIONS] throttle tunggu {wait:.0f}s "
                  f"(limit 1 balasan/{MIN_INTERVAL:.0f}s)", flush=True)
            time.sleep(wait)
    _last_call_ts = time.time()


def credentials_available():
    """Pollinations tidak butuh kredensial — selalu tersedia."""
    return True


def _post(payload, timeout=TIMEOUT):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        ENDPOINT,
        data=data,
        headers={
            "Content-Type": "application/json",
            # Pollinations menolak User-Agent default Python-urllib
            # dengan HTTP 402 Payment Required. UA browser -> 200.
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/131.0.0.0 Safari/537.36"),
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return raw


def _extract_text(raw):
    """Ambil content dari respons OpenAI-compatible."""
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()
    if isinstance(obj, dict):
        choices = obj.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") or {}
            if isinstance(msg, dict) and msg.get("content"):
                return str(msg["content"]).strip()
        if obj.get("content"):
            return str(obj["content"]).strip()
    return raw.strip()


def _strip_fence(text):
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _repair_truncated(text):
    """Tutup JSON yang terpotong di tengah (output kena batas token).

    Strategi: buang sisa yang tidak lengkap sampai koma terakhir yang aman,
    lalu tutup semua string/array/objek yang masih terbuka.
    """
    text = _strip_fence(text)
    # buang ekor yang jelas tidak lengkap: kunci tanpa nilai, dsb.
    # Cari titik potong terakhir yang berada di luar string dan setelah
    # koma / '{' / '[' -> lebih aman memotong tepat sebelum elemen rusak.
    depth_stack = []
    in_str = False
    esc = False
    last_safe = None
    for i, ch in enumerate(text):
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
        elif ch in "{[":
            depth_stack.append(ch)
        elif ch in "}]":
            if depth_stack:
                depth_stack.pop()
        elif ch == "," and depth_stack:
            last_safe = i

    if not depth_stack:
        return text  # sudah seimbang

    if last_safe is None:
        return text

    head = text[:last_safe]
    # hitung ulang stack untuk head
    stack = []
    in_str = False
    esc = False
    for ch in head:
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
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()

    closing = ""
    for opener in reversed(stack):
        closing += "}" if opener == "{" else "]"
    return head + closing


def _parse_json_lenient(text):
    """Parse JSON walau model menambah prosa atau output terpotong."""
    text = _strip_fence(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # cari objek/array JSON pertama yang seimbang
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
                    chunk = text[start:i + 1]
                    try:
                        return json.loads(chunk)
                    except json.JSONDecodeError:
                        break

    # terakhir: coba perbaiki JSON yang terpotong
    repaired = _repair_truncated(text)
    if repaired != text:
        try:
            obj = json.loads(repaired)
            print("[POLLINATIONS] JSON_TRUNCATED_REPAIRED", flush=True)
            return obj
        except json.JSONDecodeError:
            pass

    raise ValueError(f"POLLINATIONS_JSON_PARSE_FAILED: {text[:200]}")


def chat(system_prompt, user_prompt, model=None, timeout=TIMEOUT):
    """Kembalikan teks jawaban mentah."""
    models = [model] if model else MODELS
    last_err = None
    for m in models:
        payload = {
            "model": m,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.8,
            "stream": False,
            # JANGAN kirim max_tokens. Model "openai" di Pollinations adalah
            # model reasoning: token dipakai dulu untuk berpikir, sehingga
            # batas 4000 habis sebelum jawaban keluar dan server membalas
            # HTTP 400 "output_token_limit_exceeded". Tanpa max_tokens,
            # server memakai default yang cukup besar.
        }
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                print(f"[POLLINATIONS] model={m} attempt {attempt}/{MAX_ATTEMPTS}",
                      flush=True)
                _throttle()
                raw = _post(payload, timeout=timeout)
                text = _extract_text(raw)
                if text:
                    return text
                last_err = RuntimeError("EMPTY_RESPONSE")
            except urllib.error.HTTPError as exc:
                last_err = exc
                # 402 FREE_LIMIT = kena rate limit IP, bukan error permanen.
                # Ambil "Retry after Ns" dari body dan tunggu selama itu.
                if exc.code == 402:
                    body = ""
                    try:
                        body = exc.read().decode("utf-8", "replace")
                    except Exception:
                        pass
                    m2 = re.search(r"retry after\s+(\d+)\s*s", body, re.I)
                    wait = int(m2.group(1)) + 3 if m2 else 48
                    print(f"[POLLINATIONS] 402 FREE_LIMIT -> tunggu {wait}s",
                          flush=True)
                    # jangan hitung percobaan ini sebagai attempt gagal
                    time.sleep(wait)
                    _last_call_ts = 0.0
                    continue
                body = ""
                try:
                    body = exc.read().decode("utf-8", "replace")
                except Exception:
                    pass
                print(f"[POLLINATIONS] attempt {attempt} FAILED "
                      f"HTTPError: HTTP Error {exc.code}: Bad Request "
                      f"snippet={body[:300]}", flush=True)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_err = exc
                print(f"[POLLINATIONS] attempt {attempt} FAILED "
                      f"{type(exc).__name__}: {str(exc)[:160]}", flush=True)
    raise RuntimeError(f"POLLINATIONS_FAILED: {last_err}")


def chat_json(system_prompt, user_prompt, model=None, timeout=TIMEOUT):
    """Kembalikan dict hasil parse JSON."""
    sys_p = system_prompt + "\n\nBalas HANYA dengan JSON valid, tanpa prosa."
    text = chat(sys_p, user_prompt, model=model, timeout=timeout)
    return _parse_json_lenient(text)


if __name__ == "__main__":
    r = chat_json("Kamu kurator sains.", 'Beri 1 topik sains. {"topic":"..."}')
    print(json.dumps(r, ensure_ascii=False, indent=2))
