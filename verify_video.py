"""Verifikasi video final benar-benar utuh sebelum dinyatakan siap upload.

Alasan file ini ada: orkestrator lama cuma cek `duration` + `size` dari ffprobe,
sehingga video yang korup / frame hitam / kepotong tetap lolos dan baru ketahuan
saat user tanya "videonya mana?".

Yang diperiksa:
  1. File ada dan ukuran > 1 MB
  2. ffprobe: resolusi, fps, durasi video vs audio (selisih < 0.5 s)
  3. Full decode (ffmpeg -f null) -> exit 0, nol error  => tidak korup
  4. Frame count == fps * durasi (toleransi 2 frame)
  5. Sampling 5 titik (awal, 25%, 50%, 75%, akhir): setiap frame harus
     punya variasi piksel cukup (bukan frame hitam/polos)

Pakai:
  python verify_video.py <path-final.mp4>
Exit 0 = PASS, exit 1 = FAIL (alasan dicetak).
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

MIN_BYTES = 1_000_000
DUR_TOLERANCE = 0.5
FRAME_TOLERANCE = 2
MIN_STDDEV = 8.0  # frame hitam/polos punya stddev ~0


def sh(cmd, timeout=600):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def probe(video):
    r = sh([
        "ffprobe", "-v", "error",
        "-show_entries",
        "format=duration,size,bit_rate:"
        "stream=index,codec_type,codec_name,width,height,r_frame_rate,nb_frames,duration",
        "-of", "json", str(video),
    ])
    if r.returncode != 0:
        raise RuntimeError(f"FFPROBE_FAILED: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout)


def decode_clean(video):
    """Full decode. Return list error (kosong = bersih)."""
    r = sh(["ffmpeg", "-v", "error", "-i", str(video), "-f", "null", "-"],
           timeout=900)
    errs = [ln for ln in (r.stderr or "").splitlines() if ln.strip()]
    return r.returncode, errs


def frame_stats(video, ts, tmpdir):
    """Ekstrak 1 frame di detik `ts`, ukur mean & stddev piksel sungguhan via PIL.

    Frame hitam/polos: mean sangat rendah atau stddev ~0.
    Frame normal: mean 20-240 dan stddev > 10.
    """
    out = Path(tmpdir) / f"f_{str(ts).replace('.', '_')}.png"
    r = sh([
        "ffmpeg", "-v", "error", "-ss", str(ts), "-i", str(video),
        "-frames:v", "1", "-vf", "scale=270:-1", str(out), "-y",
    ], timeout=180)
    if r.returncode != 0 or not out.exists():
        return None, f"FRAME_EXTRACT_FAILED@{ts}"

    try:
        from PIL import Image, ImageStat
    except ImportError:
        # tanpa PIL, pakai ukuran file sebagai bukti kasar
        return {"bytes": out.stat().st_size, "mean": None, "stddev": None}, None

    with Image.open(out) as im:
        g = im.convert("L")
        st = ImageStat.Stat(g)
        return {
            "bytes": out.stat().st_size,
            "mean": round(st.mean[0], 2),
            "stddev": round(st.stddev[0], 2),
        }, None


def check(video):
    p = Path(video)
    problems = []
    info = {}

    # 1. ada + ukuran
    if not p.exists():
        return {"pass": False, "problems": [f"FILE_NOT_FOUND: {p}"]}
    size = p.stat().st_size
    info["bytes"] = size
    if size < MIN_BYTES:
        problems.append(f"TOO_SMALL: {size} bytes (< {MIN_BYTES})")

    # 2. probe
    try:
        meta = probe(p)
    except RuntimeError as e:
        return {"pass": False, "problems": [str(e)]}

    vstream = next((s for s in meta.get("streams", [])
                    if s.get("codec_type") == "video"), None)
    astream = next((s for s in meta.get("streams", [])
                    if s.get("codec_type") == "audio"), None)
    if not vstream:
        return {"pass": False, "problems": ["NO_VIDEO_STREAM"]}

    width = vstream.get("width")
    height = vstream.get("height")
    num, _, den = (vstream.get("r_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    vdur = float(vstream.get("duration") or meta["format"]["duration"])
    nb = int(vstream.get("nb_frames") or 0)
    adur = float(astream["duration"]) if astream and astream.get("duration") else None

    info.update(width=width, height=height, fps=round(fps, 3),
                duration=round(vdur, 3), frames=nb,
                video_codec=vstream.get("codec_name"),
                audio_codec=(astream or {}).get("codec_name"),
                audio_duration=round(adur, 3) if adur else None,
                bit_rate=meta["format"].get("bit_rate"))

    if width != 1080 or height != 1920:
        problems.append(f"WRONG_RESOLUTION: {width}x{height} (harus 1080x1920)")
    if not (25 <= fps <= 60):
        problems.append(f"SUSPECT_FPS: {fps}")
    if not astream:
        problems.append("NO_AUDIO_STREAM")
    elif adur is not None and abs(vdur - adur) > DUR_TOLERANCE:
        problems.append(
            f"AUDIO_VIDEO_MISMATCH: video={vdur:.2f}s audio={adur:.2f}s")

    expect = int(round(fps * vdur))
    info["frames_expected"] = expect
    if nb and abs(nb - expect) > FRAME_TOLERANCE:
        problems.append(f"FRAME_COUNT_OFF: {nb} vs expected {expect}")

    # 3. decode bersih
    rc, errs = decode_clean(p)
    info["decode_errors"] = len(errs)
    info["decode_exit"] = rc
    if errs:
        problems.append(f"DECODE_ERRORS({len(errs)}): {errs[0][:160]}")
    if rc != 0:
        problems.append(f"DECODE_EXIT={rc}")

    # 4. sampling frame tidak hitam
    samples = []
    with tempfile.TemporaryDirectory() as td:
        for frac in (0.02, 0.25, 0.5, 0.75, 0.97):
            ts = max(0.0, min(vdur - 0.1, vdur * frac))
            st, err = frame_stats(p, round(ts, 2), td)
            if err:
                problems.append(err)
                continue
            samples.append({"t": round(ts, 2), **st})
            mean = st.get("mean")
            sd = st.get("stddev")
            if mean is None:
                # fallback: ukuran PNG sebagai bukti ada isi
                if st["bytes"] < 3000:
                    problems.append(
                        f"BLANK_FRAME@{ts}: png hanya {st['bytes']} bytes")
                continue
            if mean < 6:
                problems.append(f"BLACK_FRAME@{ts}: mean={mean}")
            elif sd is not None and sd < MIN_STDDEV:
                problems.append(f"FLAT_FRAME@{ts}: stddev={sd}")
    info["samples"] = samples

    return {"pass": not problems, "problems": problems, "info": info}


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: verify_video.py <final.mp4>")
    res = check(sys.argv[1])
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["pass"]:
        print("\nRENDER_VERIFY=PASS")
        return 0
    print("\nRENDER_VERIFY=FAIL")
    for p in res["problems"]:
        print(" -", p)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
