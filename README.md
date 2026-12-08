# SnapPlayer

**v0.6.0 · Created by SnapSketch** · **English** · [한국어](README.ko.md) · [日本語](README.ja.md)

[![SnapPlayer CI](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml/badge.svg)](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/tlwh1/SnapPlayer?label=Download%20ZIP)](https://github.com/tlwh1/SnapPlayer/releases/latest)
![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6)
![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12-3776AB)
![UI](https://img.shields.io/badge/UI-English%20%7C%20%ED%95%9C%EA%B5%AD%EC%96%B4%20%7C%20%E6%97%A5%E6%9C%AC%E8%AA%9E-555)
![Status](https://img.shields.io/badge/Status-Active%20Development%20(Pre--1.0)-f59e0b)

> **Watch English, Japanese, and multilingual videos with dual AI subtitles, click any line in the feed to jump or edit translations live, and turn on Korean AI dubbing with background-music preservation — running locally on your Windows PC.**
>
> *Active Preview (`v0.6.x`): SnapPlayer is under active pre-1.0 development. Features, defaults, and model presets continue to evolve.*

**[Download Windows ZIP (Latest Release)](https://github.com/tlwh1/SnapPlayer/releases/latest)** · **[1-Minute Setup Guide](docs/SETUP.md)** · **[Product Page](https://tlwh1.github.io/SnapPlayer/)**

*Windows 10/11 · Python 3.11/3.12 · Edge WebView2 · Drop any local video + existing `.srt`/`.smi` (or open a YouTube URL with target-language official captions via the inline **`YouTube Home`** browser) right away with 0 GB downloaded; install optional local AI bundles (`Lite ~6.82 GB` / `Standard ~11.75 GB`) when you want offline ASR/translation on any uncaptioned video.*

![SnapPlayer live workflow demo: bilingual subtitles, click-to-seek feed, and inline live editing](docs/images/demo-workflow.gif)

---

## Why SnapPlayer?

Most tools stop at exporting a static `.srt` file. **SnapPlayer keeps watching, fixing, listening, and exporting in one desktop window:**

- **Watch & Navigate by Sentence**: Bilingual/monolingual subtitle overlays (`C` / `B`) with synced HUD & Settings background opacity (`0% Clear / 35% Soft / 65% Dark` presets + fine slider) and compact player popovers, unified 2-row responsive player deck (stays strictly 2 rows down to minimum window width with prioritized channel metadata), window drag-to-move directly from the video or empty canvas outside fullscreen, mouse-only fullscreen HUD reveal (keyboard shortcuts stay unobtrusive), floating fullscreen sidebar, middle-click fullscreen toggle, `A-B` shadowing loops (`[`/`]`/`N`), `Z`/`X`/`S` speed hotkeys, and persistent chapter timelines.
- **Edit Inline While Watching**: Fix a mistranslation or speaker tag right in the transcript panel with domain-aware terminology (astronomy, science, camera gear), Whisper split-token repair, mixed-script BPE bleed guards, and live cache sanitization. Edits save immediately to SQLite plus a portable `.substream.json` sidecar next to your video. Use **More → Export** to save `.srt` or `.smi` subtitles or mux them into an `.mp4`/`.mkv` without re-encoding.
- **Listen with AI Dubbing + Original BGM**: Turn on local Korean TTS dubbing (`Supertonic-3` CPU ONNX, `Edge-TTS`, `Qwen3-TTS`, or `IndexTTS 2.5`) backed by always-on adaptive buffer stabilization, closed-loop slot compression, WSOLA isochronous timing, alphanumeric designation spelling (`184JF` → Korean letter reading), and real-time WebAudio / `HTDemucs v4` BGM preservation.
- **Extract Hard-Coded Subtitles (30fps OCR)**: Turn burned-in video subtitles into dual-language `.smi` (`KRCC`+`ENCC`) or `.srt` tracks using local `RapidOCR` or a VLM endpoint.
- **Player and YouTube modes**. Use **Player** and **YouTube** at the top left to return to what you were watching in each view. To transfer the video and playback position, use **Continue with AI subtitles** or **Continue on YouTube** near the fullscreen button. For Shorts, use the blue icon alongside the video controls. YouTube keeps playing during preparation, and you can select **Cancel** next to the progress message. Official YouTube dubbing and captions apply automatically without interrupting playback (`auto` policy, with a 6s summary chip and 1-click independent audio/subtitle switching in the dubbing & source popovers; prompt mode remains configurable in Settings). Right-click a video in Player to open Picture-in-Picture, copy the current timestamp link or subtitle, or replay the current line. The embedded Edge WebView2 view supports YouTube browsing, local sign-in, and **Filter ON / Filter OFF** on watch pages. Copying a YouTube link can open a playback prompt with **Play** and **Dismiss**.
- **Playback controls & Seekbar Mini-Thumbnails**. In Player, scroll over the video or volume control to change the volume. On the timeline, blue marks subtitle-ready ranges, green marks the range being processed, and gray shows playback progress. Hover over the timeline to preview YouTube storyboards or local keyframe (`-skip_frame nokey`) mini-thumbnails alongside the timestamp and chapter title (`AI` badge for AI-generated chapters).

<details>
<summary><strong>Preview More Screens (Quick Profile · Settings · AI Dubbing · Saved Jobs)</strong></summary>

| Quick Profile Popover | AI Settings & Pipelines |
| :---: | :---: |
| ![Quick Profile](docs/images/02-quick-profile-popover.png) | ![Settings](docs/images/03-settings-quick.png) |
| **Korean AI Dubbing & BGM Preservation** | **Saved Videos & Per-Title Cleanup** |
| ![AI Dubbing](docs/images/04-settings-dubbing.png) | ![Saved Jobs](docs/images/05-saved-videos-modal.png) |

</details>

---

## Quick Start (Windows 10 / 11)

### Prerequisites
- **OS**: Windows 10 or Windows 11 (64-bit)
- **Python**: **3.11 or 3.12** ([python.org](https://www.python.org/downloads/windows/) or `uv`)
- **WebView2**: Microsoft Edge WebView2 Runtime (preinstalled on modern Windows)
- **Hardware**: NVIDIA CUDA GPU recommended for local Whisper/GGUF LLM acceleration; CPU/no-VRAM paths (`Parakeet v3`, `FireRedVAD`, `Supertonic-3`) also work.

### Option A — Download Release ZIP (Recommended)
1. Download the latest archive from **[GitHub Releases](https://github.com/tlwh1/SnapPlayer/releases/latest)** and extract it (e.g., `C:\SnapPlayer`).
2. Run **`install_snapplayer.bat`** once — it creates `.venv`, installs CUDA 12.4 or CPU PyTorch, installs Python dependencies, and prepares `ffmpeg`/`ffprobe`/`yt-dlp` under `data/runtime/bin/`.
3. Run **`start_snapplayer.bat`** to open the desktop app (`desktop_app.py`).

### Option B — Clone from GitHub
```powershell
git clone https://github.com/tlwh1/SnapPlayer.git
cd SnapPlayer
.\install_snapplayer.bat
.\start_snapplayer.bat
```

### Try Immediately Before Downloading Large AI Models
1. Drop any local `.mp4` / `.mkv` paired with an existing `.srt` or `.smi` file (or a YouTube URL with official captions) into SnapPlayer to test playback, dual overlays, inline editing, A-B shadowing, and dictionary lookup with **0 GB of AI weights**.
2. When ready for local transcription and translation, open **More → Model management** (or use the first-run prompt):
   - **Lite Bundle (~6.82 GB, 4GB+ VRAM)**: `VoxLingua107 LID`, `Parakeet-TDT 0.6B v3`, `Whisper Large-v3`, `TranslateGemma E2B`
   - **Standard Bundle (~11.75 GB, 10GB+ VRAM)**: `VoxLingua107 LID`, `Parakeet-TDT 0.6B v3`, `Whisper Large-v3`, `Index-Translate 9B`, `Qwen3-4B-Instruct` for summaries

See **[Windows Setup Guide](docs/SETUP.md)** for manual installation, UI language switching (`English` / `한국어` / `日本語`), Startup Screen (`Player` / `YouTube Home`), and `.env` options.

For Index-9B model selection and memory placement on smaller CUDA GPUs, see [Low-VRAM Index-9B](docs/SETUP.md#low-vram-index-9b).

---

<details>
<summary><strong>CLI Usage & Under-the-Hood AI Pipeline</strong></summary>

### CLI Commands
```powershell
# Check GPU, CUDA, FFmpeg, and runtime status
.venv\Scripts\python.exe cli.py --diagnose

# Batch generate SRT/SMI subtitles for a local video
.venv\Scripts\python.exe cli.py "D:\Videos\sample.mp4" --same-dir -f srt,smi
```

### Modular Local AI Stack
- **ASR & Routing**: `VoxLingua107 ONNX` language ID, `FireRedVAD ONNX`, `Parakeet-TDT v3` (CPU ONNX for 25 supported European languages, including English), `Faster-Whisper Large-v3`, `Qwen3-ASR`, `CrisperWhisper 2.0`, `VibeVoice-ASR`, `Moonshine v2`
- **Translation & Quality**: `llama.cpp` CUDA (`Index-Translate-9B`, `Gemma-3 12B`, `TranslateGemma E2B`), `Qwen3-4B-Instruct` summary sidecar, Selective Quality Gate, auto glossary extraction, keyframe `RapidOCR`/VLM context seeding
- **Dubbing & Audio Separation**: `Supertonic-3` (CPU ONNX), `Edge-TTS`, `Qwen3-TTS 0.6B`, `IndexTTS 2.5` + WSOLA time-fitting, `HTDemucs v4` / `BS-RoFormer` / WebAudio 3-band BGM preservation, `CAM++` / `w2v2-L` speaker gender matching

Model weights, SQLite caches, WebView2 browser profile (`data/webview_profile/`), and runtime tools stay inside `data/` and are excluded from Git and release builds. Note that optional features (YouTube streaming/inline home browsing, Hugging Face model downloads, `Edge-TTS`, online dictionaries, external OpenAI-compatible APIs) use the network.

</details>

---

## Documentation

| Document | Audience | Summary |
| :--- | :--- | :--- |
| [Windows Setup Guide](docs/SETUP.md) | Users · Developers | Prerequisites, ZIP & manual install, first-run model bundles, inline YouTube Home, `--refresh` workflow |
| [Changelog](CHANGELOG.md) | All | Version history and release notes (`v0.6.0`) |
| [Third-Party Notices](THIRD_PARTY_NOTICES.md) | Legal · Distribution | Licenses for bundled assets in `ui/vendor/` and upstream runtime components |
| [Architecture Guide](https://github.com/tlwh1/SnapPlayer/blob/main/docs/ARCHITECTURE.md) | Contributors · Architects | 5-layer architecture, End-to-End AI pipeline, ABC extension contracts, VRAM budget matrix |
| [Maintenance Handbook](https://github.com/tlwh1/SnapPlayer/blob/main/docs/MAINTENANCE.md) | Maintainers | Quality rules, option checklist, cross-locale/offline CI guards, troubleshooting |
| [Release & Deployment Guide](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md) | Release Maintainers | Clean distribution builder (`build_dist.py`), SemVer workflow, CI gates, GitHub Release & Pages |
| [Benchmarks & Reports](https://github.com/tlwh1/SnapPlayer/blob/main/docs/reports/README.md) | Researchers | Technical reviews, TTS/LLM benchmarks, and verification reports |

## License and Commercial Use

SnapPlayer's original code currently has **no open-source project license** (published as source-available for evaluation and personal use). Bundled and optional third-party components follow their own terms — see [Third-party notices](THIRD_PARTY_NOTICES.md).

The owner may offer a separate paid commercial license in the future. Contact [@tlwh1](https://github.com/tlwh1) or [tlwh11@gmail.com](mailto:tlwh11@gmail.com) for licensing inquiries.

## Contributing & Support

If SnapPlayer helped you watch or translate a video, consider giving the repository a **Star** on GitHub.  
Report bugs or suggest features via [GitHub Issues](https://github.com/tlwh1/SnapPlayer/issues) (include Windows version, active AI backend, and reproduction steps without personal paths, tokens, or private media).
