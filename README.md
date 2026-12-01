# SnapPlayer

**v0.3.1 · Created by SnapSketch**

**A local-first AI media studio for live subtitles, translation, voice dubbing, and hard-subtitle OCR.**

SnapPlayer combines a PyWebView Windows desktop player and batch CLI workflows for speech recognition, contextual translation, Korean AI dubbing, optional background-music preservation (HTDemucs v4 / BS-RoFormer / FFmpeg fallback), hard-subtitle OCR, and vocabulary lookup. Core AI processing runs locally on your PC; optional features such as YouTube playback/subscriptions, model downloads, `Edge-TTS`, online dictionaries, and remote OpenAI-compatible APIs use the network.

> SnapPlayer is under active development and verified by automated CI ([`SnapPlayer CI`](.github/workflows/ci.yml)). Hardware requirements and feature quality vary by selected model backend.

## Languages

- **English** (current) · [한국어 (Korean)](README.ko.md) · [日本語 (Japanese)](README.ja.md)

## Player Preview

![SnapPlayer in its standard layout, with bilingual subtitles and the transcript panel](docs/images/01-player-main.png)

## Highlights

- **Live Playback & Prioritized Analysis**: Real-time bilingual/monolingual subtitles, auto-scrolling transcript feed (`field-sizing: content`), seek-to-prioritize buffering (`lookahead_3m` / `full`), and persistent multi-language chapters.
- **Next-Gen ASR & Auto Language Routing**: `Parakeet-TDT v3` (no-VRAM CPU ONNX for English/25 European languages), `Faster-Whisper Large-v3`, `Qwen3-ASR`, `CrisperWhisper 2.0`, `VibeVoice-ASR`, `Moonshine v2`, plus `FireRedVAD ONNX` and `VoxLingua107 LID`.
- **Context-Aware Local Translation & Quality Gate**: One-click GGUF presets (`Index-Translate-9B`, `Gemma-3 12B`, `TranslateGemma E2B`), `Qwen3-4B-Instruct` summary sidecar, Selective Quality Gate, automatic glossary extraction, and `auto` speech-register policy.
- **AI Dubbing & BGM Preservation**: `Supertonic-3` (CPU ONNX), `Edge-TTS`, `Qwen3-TTS 0.6B`, and `IndexTTS 2.5`, paired with `HTDemucs v4` (20× real-time) / WebAudio double-buffered instrumental separation, CAM++/`w2v2-L` speaker gender matching, and custom pronunciation lexicon.
- **Visual Context & Hard-Subtitle OCR**: Background keyframe OCR/VLM term seeding (`RapidOCR` / `Qwen3-VL`) and 30fps hard-subtitle extraction to bilingual `.smi` (`KRCC`+`ENCC`) / `.srt`.
- **Multi-Language UI & Optional YouTube Subscriptions**: Automatic or manual **Korean / English** UI (`SnapI18n`), localized Program Info, YouTube `hls.js` streaming, one-shot Subscriptions feed, and optional read-only Google OAuth PKCE encrypted via Windows DPAPI.

## Quick Start (Windows)

On Windows 10/11, install **Python 3.11 or 3.12** and **Microsoft Edge WebView2 Runtime**.  
Run the one-click installer to configure `.venv` (CUDA 12.4 or CPU PyTorch), `ffmpeg`/`ffprobe`, and `yt-dlp`:

```powershell
git clone https://github.com/tlwh1/SnapPlayer.git
cd SnapPlayer
.\install_snapplayer.bat
.\start_snapplayer.bat
```

On first launch, choose an AI model bundle (**Standard** for 10GB+ VRAM or **Lite** for 4GB+ VRAM) or open a local video / paste a YouTube link right away.  
See the [Windows Setup Guide](docs/SETUP.md) for manual virtual environment setup, OAuth client configuration, and `.env` options.

### CLI Usage

```powershell
# Check GPU, CUDA, FFmpeg, and runtime status
.venv\Scripts\python.exe cli.py --diagnose

# Batch generate SRT/SMI subtitles for a local video
.venv\Scripts\python.exe cli.py "D:\Videos\sample.mp4" --same-dir -f srt,smi
```

Model weights, SQLite caches, and runtime tools live under `data/` and are excluded from Git.

## Documentation

| Document | Audience | Summary |
| :--- | :--- | :--- |
| [Windows Setup Guide](docs/SETUP.md) | Users · Developers | Prerequisites, one-click & manual installation, model onboarding, YouTube OAuth, `--refresh` dev workflow |
| [Architecture Guide](docs/ARCHITECTURE.md) | Contributors · Architects | 5-layer architecture, End-to-End AI pipeline, ABC extension contracts (OCP), VRAM budget matrix |
| [Maintenance Handbook](docs/MAINTENANCE.md) | Maintainers | Quality rule cheatsheet, option checklist, cross-locale/offline CI guards, DB cache & troubleshooting |
| [Release & Deployment Guide](docs/DEPLOYMENT.md) | Release Maintainers | Clean distribution builder (`build_dist.py`), versioning SSOT, CI gates, GitHub Release & Pages workflow |
| [Changelog](CHANGELOG.md) | All | Version history and notable changes (`v0.3.1`) |
| [Benchmarks & Reports](docs/reports/README.md) | Researchers | Technical reviews, TTS/LLM benchmarks, and E2E verification reports |
| [Third-Party Notices](THIRD_PARTY_NOTICES.md) | Legal · Distribution | Licenses for bundled assets in `ui/vendor/` and upstream runtime components |

## License and Commercial Use

SnapPlayer's original code currently has **no project license**. Bundled and optional third-party components follow their own terms. See [Third-party notices](THIRD_PARTY_NOTICES.md).

The owner may offer a separate paid commercial license in the future. Contact [@tlwh1](https://github.com/tlwh1) or [tlwh11@gmail.com](mailto:tlwh11@gmail.com) to discuss licensing.

## Contributing & Support

Use [GitHub Issues](https://github.com/tlwh1/SnapPlayer/issues) for bug reports and feature requests. Include your Windows version, active backend, and reproduction steps, and remove personal paths, API keys, cookies, or private media before sharing logs or screenshots.
