# 🎬 AI Video Generator

**Results for Facebook Reels**

![Results for Facebook Reels](image.jpg)

follow me: https://www.facebook.com/profile.php?id=61596346831371

**Fully automated faceless vertical video pipeline** — from a single topic idea to a publish-ready Reel / Short: research, script, AI images, TTS narration, subtitles, thumbnails, and auto-publish to Facebook Reels & YouTube Shorts. Python + FFmpeg.

> **Keywords:** ai video generator · faceless video · text to video · reels automation · youtube shorts automation · ffmpeg · tts · ai images · auto subtitles

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![FFmpeg](https://img.shields.io/badge/ffmpeg-required-green.svg)](https://ffmpeg.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

## 🎬 Click Image To Play Video

[![▶️ Watch the demo on YouTube — Nebula Kepala Kuda, generated automatically by this tool](https://img.youtube.com/vi/wvX2qqoq0Xk/maxresdefault.jpg)](https://www.youtube.com/watch?v=wvX2qqoq0Xk)

This video was **100% generated automatically by this tool** — research → script → AI images → voiceover → subtitles → thumbnail, with zero manual editing.

📥 [Download the demo MP4 (Awan Morning Glory, 31 s)](https://raw.githubusercontent.com/henarimualimin/ai-video-generator/main/assets/demo.mp4)

## ✨ Features

- **🔍 Auto research** — Tavily web + YouTube search builds a verified fact pack for any micro-topic, with source links.
- **✍️ Auto script** — a fact-checked ~70-word narration script with a rotating hook opener (21 patterns) and a fixed closing line.
- **🖼️ AI images** — 5 portrait scenes per video from a free provider chain: Cloudflare Workers AI → Gemini → Stable Horde → HCNSEC → NASA public-domain archive.
- **🎙️ TTS narration** — Gemini text-to-speech (Charon voice), timed to the script and validated against the video length.
- **🎞️ Cinematic render** — FFmpeg zoom-pan motion, crossfade transitions, optional background music, and a 0.5-second thumbnail frame prepended to the video.
- **💬 Burned-in subtitles** — word-accurate karaoke subtitles (faster-whisper timings aligned to the true script), 2 words per line.
- **🖼️ Smart thumbnails** — 7 rotating layouts, 4 color pairs, curiosity-driven title + one specific fact, verified against the script.
- **📣 Auto captions & hashtags** — caption + ~20 topic-aware hashtags generated from the narration.
- **📤 YouTube Shorts uploader** — resumable upload, scheduling (`publishAt`), duplicate protection, and custom thumbnails.
- **🔁 Resumable pipeline** — every stage checkpoints to `state.json`; resume from any stage with `--from <STAGE>`.

## 🧠 How it works

```
topic → research → script → voiceover → AI images → visual gate
      → render → verify → subtitles → thumbnail → caption → publish
```

| Step | Script | What happens |
|------|--------|--------------|
| 1. Topic + research | `pipeline_core.py` | Picks a micro-topic, searches the web + YouTube via Tavily, fact-checks the findings |
| 2. Script | `pipeline_core.py` | Writes the narration script (~70 words, rotating opener) |
| 3. Voiceover | `voice_gate.py` / `gemini_tts.py` | Gemini TTS narration, duration-checked (20–45 s) |
| 4. Images | `prerender_scenes.py` + `visual_stage.py` | 5 AI scenes in parallel, hard-gated on quality |
| 5. Render | `final_stage.py` | FFmpeg: zoom-pan, crossfades, optional BGM, watermark |
| 6. Verify | `verify_video.py` | Full decode + frame sampling |
| 7. Subtitles | `subtitles/add_subtitles.py` | faster-whisper timings → karaoke ASS → burned in |
| 8. Thumbnail | `subtitles/make_thumb_general.py` + `prepend_thumb.py` | 0.5 s thumbnail frame prepended to the video |
| 9. Caption | `fb_caption.py` | Caption + hashtags |
| 10. Publish | `youtube/upload_reel_to_yt.py` | Upload / schedule as a YouTube Short |

Run everything with one command: `python3 run_pipeline.py`.

## 🛠️ Requirements

- **Python 3.10+**
- **FFmpeg + ffprobe** on your `PATH` ([download](https://ffmpeg.org/download.html))
- **API keys (all have free tiers)** — see [Configuration](#%EF%B8%8F-configuration)
  - [Tavily](https://tavily.com) — research (free tier)
  - [Google Gemini](https://aistudio.google.com/apikey) — text, images, TTS (free tier)
  - [Cloudflare Workers AI](https://dash.cloudflare.com) — text + images (10,000 free neurons/day)
  - [Stable Horde](https://stablehorde.net) — images (free, anonymous key works)
  - Optional: an HCNSEC-compatible API key for extra text/image capacity

## 📦 Installation

```bash
git clone https://github.com/henarimualimin/ai-video-generator.git
cd ai-video-generator
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

FFmpeg (Ubuntu/Debian):

```bash
sudo apt install ffmpeg
```

macOS:

```bash
brew install ffmpeg
```

## ⚙️ Configuration

```bash
cp .env.example .env
# edit .env with your own keys, then load it:
set -a; source .env; set +a
```

| Variable | Required | What it is |
|----------|----------|------------|
| `TAVILY_API_KEY` | ✅ | Tavily research API key |
| `GEMINI_API_KEY` | ✅ | Google Gemini API key (text, images, TTS) |
| `CLOUDFLARE_ACCOUNT_ID` | ✅ | Cloudflare account ID |
| `CLOUDFLARE_API_TOKEN` | ✅ | Cloudflare API token (Workers AI) |
| `STABLEHORDE_API_KEY` | — | Stable Horde key (default `0000000000` = anonymous) |
| `HCNSEC_API_KEY` / `HCNSEC_API_KEYS` | — | Optional HCNSEC-compatible API key(s) |
| `CHANNEL_NAME` | — | Your channel name (default `Science Channel`) |
| `BGM_FILE` | — | Optional royalty-free background music file |
| `VIDEO_WATERMARK` | — | Optional watermark text (e.g. `@yourchannel`) |

See `.env.example` for the full list. **Never commit `.env` or any file with real keys** — `.gitignore` already excludes them.

Optional: edit `config.json` (durations, word limits, work folders) and `channel_profile.json` (channel name, language, voice style).

## 🚀 Usage

### One command, full pipeline

```bash
python3 run_pipeline.py
python3 run_pipeline.py --topic "Why is the sky blue?"
python3 run_pipeline.py --resume
python3 run_pipeline.py --from VOICE_TTS
python3 run_pipeline.py --tts-mode script   # use voice_gate.py instead of inline TTS
```

The finished video lands in `work/projects/<timestamp>-<topic>/output/final_ready.mp4` (thumbnail prepended, subtitles burned in).

### Stage by stage

```bash
python3 pipeline_core.py new        # create an empty project
python3 pipeline_core.py resume     # topic -> research -> script
python3 voice_gate.py               # Gemini TTS narration
python3 prerender_scenes.py <project_dir>   # 5 AI images in parallel
python3 visual_stage.py             # visual hard gate
python3 final_stage.py              # render final.mp4
python3 verify_video.py <video.mp4> # full decode check
python3 fb_caption.py <project_dir> # caption + hashtags
```

### Subtitles & thumbnails

```bash
python3 subtitles/add_subtitles.py <project_dir> <out.mp4>
python3 subtitles/make_thumb_general.py <base.png> <thumb.png> \
    --title "TITLE LINE 1|LINE 2" --subtitle "One specific fact" --motif auto
python3 subtitles/prepend_thumb.py <thumb.png> <video.mp4> <out.mp4>
```

### Publish to YouTube Shorts

First authorize once (creates `youtube/token.json`, kept out of git):

```bash
python3 youtube/reauth.py gen        # open the printed URL, sign in
python3 youtube/reauth.py exchange <CODE>
```

Then upload or schedule a finished project:

```bash
python3 youtube/upload_reel_to_yt.py <project_dir> \
    --thumb-title "LINE1|LINE2" \
    --publish-at "2026-12-08T13:00:00+07:00"
```

If the scheduled time already passed, the video uploads as public immediately. Duplicate titles are skipped automatically.

## 📁 Project structure

```
ai-video-generator/
├── run_pipeline.py            # one-command orchestrator
├── pipeline_core.py           # topic, research (Tavily), script
├── voice_gate.py              # TTS stage driver
├── gemini_tts.py              # Gemini TTS engine (Charon voice)
├── prerender_scenes.py        # 5 AI images in parallel (Stable Horde)
├── visual_stage.py            # image provider chain + visual gate
├── final_stage.py             # FFmpeg render (motion, BGM, watermark)
├── verify_video.py            # decode + frame verification
├── fb_caption.py              # caption + hashtag generator
├── hcnsec.py                  # HCNSEC-compatible text provider
├── cloudflare_text.py         # Cloudflare Workers AI text provider
├── cloudflare_image.py        # Cloudflare Workers AI image provider
├── gemini_text.py             # Gemini text provider
├── gemini_image.py            # Gemini image provider (+ NASA archive)
├── pollinations_text.py       # Pollinations text provider (keyless)
├── stable_horde.py            # Stable Horde image client
├── subtitles/                 # subtitle burning + thumbnails
│   ├── add_subtitles.py       # faster-whisper -> karaoke ASS -> burn
│   ├── build_ass.py           # whisper transcription
│   ├── fix_ass.py             # align timings to the true script
│   ├── prepend_thumb.py       # prepend the 0.5 s thumbnail frame
│   └── make_thumb_general.py  # 7-motif thumbnail generator
├── youtube/                   # YouTube Shorts publishing
│   ├── upload_yt.py           # resumable upload + scheduling
│   ├── upload_reel_to_yt.py   # project -> Shorts wrapper
│   └── reauth.py              # OAuth re-authorization helper
├── assets/
│   └── demo.mp4               # demo Reel made by this tool
├── config.json                # durations, word limits, work folders
├── channel_profile.json       # channel + voice defaults
├── .env.example               # every env var (no real values)
└── requirements.txt
```

## 🔑 Providers & free tiers

The pipeline tries providers in order and falls back automatically, so a single provider outage never kills a run:

- **Text:** Cloudflare Workers AI → Gemini → Pollinations (keyless) → HCNSEC
- **Images:** Cloudflare Workers AI → Gemini → Stable Horde → HCNSEC → NASA public-domain archive
- **Voice:** Gemini TTS (`gemini-3.8-flash-tts`, voice `Charon`)

No paid API key is required to run the full pipeline — the free tiers above are enough for a few videos per day. Bring your own keys; **this repo contains no API keys, tokens, or credentials of any kind.**

## ⚠️ Disclaimer

- You are responsible for the content you publish. Always review the research, script, and images before posting.
- AI-generated media must be labeled as such where the platform requires it (e.g. Facebook's "Made with AI" label, YouTube's "altered or synthetic content" disclosure — `upload_yt.py` already sets `containsSyntheticMedia: true`).
- Use only royalty-free music you have the rights to (`BGM_FILE`). The demo video's music track is not included in this repo.
- Respect each provider's terms of service and rate limits. Image results from the NASA archive are public domain; AI-generated images follow their provider's terms.

## 📄 License

MIT License — see [LICENSE](LICENSE). Copyright (c) 2026 Henari Mualimin.
