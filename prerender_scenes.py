"""Pra-render paralel semua scene ke Stable Horde.

Pipeline memproses scene secara seri (~13 menit/scene di antrian
publik). Script ini men-submit SEMUA scene sekaligus lalu menunggu
paralel, sehingga total waktu mendekati waktu satu scene.

Hasil disimpan ke images/scene_XX/hcnsec.png supaya checkpoint
resume di visual_stage.py melewatinya.
"""

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import stable_horde as SH

BASE = Path(__file__).parent
CURRENT_FILE = BASE / "current_project.txt"


def resolve_project():
    """Project aktif: argumen CLI > current_project.txt."""
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return Path(sys.argv[1])
    if CURRENT_FILE.exists():
        return Path(CURRENT_FILE.read_text(encoding="utf-8").strip())
    raise SystemExit("PROJECT_NOT_FOUND: isi current_project.txt atau beri path sebagai argumen")


PROJECT = resolve_project()


def submit_all(scenes):
    jobs = {}
    for scene in scenes:
        scene_no = int(scene["scene_no"])

        target = PROJECT / "images" / f"scene_{scene_no:02d}" / "hcnsec.png"
        if target.exists() and target.stat().st_size > 5000:
            print(f"SCENE {scene_no} sudah ada, skip", flush=True)
            continue

        for model in SH.MODELS:
            try:
                job_id = SH._submit(scene["image_prompt"], model)
                jobs[scene_no] = (job_id, model)
                print(
                    f"SCENE {scene_no} submitted model={model} job={job_id}",
                    flush=True,
                )
                break
            except Exception as exc:
                print(
                    f"SCENE {scene_no} submit {model} gagal "
                    f"{type(exc).__name__}: {str(exc)[:100]}",
                    flush=True,
                )

    return jobs


def worker(scene_no, job_id, model, prompt, attempts=3):
    """Tunggu job; kalau job mati (404/timeout) SUBMIT ULANG, bukan retry GET.

    Job Horde hilang dari antrean setelah ~20-25 menit menunggu, dan
    GET /generate/check/<id> lalu balas 404 selamanya. Retry GET ke id
    yang sudah mati tidak akan pernah berhasil.
    """
    target_dir = PROJECT / "images" / f"scene_{scene_no:02d}"
    target_dir.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, attempts + 1):
        try:
            data, _generation = SH._wait(job_id, scene_no)
            (target_dir / "hcnsec.png").write_bytes(data)
            print(
                f"SCENE {scene_no} SAVED bytes={len(data)} model={model} "
                f"attempt={attempt}",
                flush=True,
            )
            return True
        except Exception as exc:
            print(
                f"SCENE {scene_no} FAILED attempt {attempt}/{attempts} "
                f"{type(exc).__name__}: {str(exc)[:120]}",
                flush=True,
            )
            if attempt == attempts:
                break
            # job mati -> submit job baru
            resubmitted = False
            for m in SH.MODELS:
                try:
                    job_id = SH._submit(prompt, m)
                    model = m
                    print(
                        f"SCENE {scene_no} RESUBMIT model={m} job={job_id}",
                        flush=True,
                    )
                    resubmitted = True
                    break
                except Exception as sub_exc:
                    print(
                        f"SCENE {scene_no} resubmit {m} gagal "
                        f"{type(sub_exc).__name__}: {str(sub_exc)[:80]}",
                        flush=True,
                    )
            if not resubmitted:
                break

    print(f"SCENE {scene_no} GAVE_UP setelah {attempts} attempt", flush=True)
    return False


def load_or_build_plan():
    """pakai preplan.json kalau ada, kalau belum bangun dari voiceover."""
    plan_file = PROJECT / "storyboard" / "preplan.json"
    if plan_file.exists():
        return json.loads(plan_file.read_text(encoding="utf-8-sig"))

    import io

    import visual_stage as VS

    state = json.load(io.open(PROJECT / "state.json", encoding="utf-8-sig"))
    topic = str(state.get("topic") or "").strip()
    if not topic:
        raise SystemExit("TOPIC_NOT_FOUND")

    voiceover = (
        PROJECT / "script" / "voiceover.txt"
    ).read_text(encoding="utf-8-sig", errors="ignore").strip()
    sections = VS.read_sections(PROJECT / "script" / "performance_script.txt")
    audio = next(
        (p for p in [
            PROJECT / "audio" / "voiceover_gemini.mp3",
            PROJECT / "audio" / "voiceover_gemini.wav",
            PROJECT / "audio" / "voiceover_andra.mp3",
        ] if p.exists() and p.stat().st_size > 1024),
        None,
    )
    audio_duration = VS.ffprobe_duration(audio) if audio else 0.0

    print(f"BUILD_PREPLAN topic={topic} audio={audio_duration:.2f}s", flush=True)
    plan = VS.build_visual_plan(topic, voiceover, sections, audio_duration)
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"PREPLAN_SAVED={plan_file}", flush=True)
    return plan


def main():
    plan = load_or_build_plan()
    scenes = plan["scenes"]
    prompts = {}
    for s in scenes:
        prompt = str(s.get("image_prompt") or "").strip()
        if not prompt:
            desc = str(s.get("visual_description") or "").strip()
            if desc:
                prompt = (
                    "Photorealistic cinematic underwater scene, 9:16 vertical, "
                    + desc
                )
                print(
                    f"[PRERENDER] WARN scene {s.get('scene_no')} prompt kosong, "
                    f"dibangun dari visual_description",
                    flush=True,
                )
        if not prompt:
            raise RuntimeError(
                f"SCENE_{s.get('scene_no')}_PROMPT_EMPTY_IN_PREPLAN"
            )
        prompts[int(s["scene_no"])] = prompt

    jobs = submit_all(scenes)
    print(f"TOTAL_JOBS={len(jobs)}", flush=True)

    threads = [
        threading.Thread(
            target=worker,
            args=(no, jid, model, prompts[no]),
            daemon=True,
        )
        for no, (jid, model) in jobs.items()
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    done = sorted(
        p.parent.name
        for p in (PROJECT / "images").glob("scene_*/hcnsec.png")
        if p.stat().st_size > 5000
    )
    print(f"DONE_SCENES={done}", flush=True)
    print(f"DONE_COUNT={len(done)}/5", flush=True)
    if len(done) < 5:
        raise SystemExit(f"PRERENDER_INCOMPLETE {len(done)}/5")


if __name__ == "__main__":
    main()
