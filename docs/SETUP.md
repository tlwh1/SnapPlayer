# Install SnapPlayer on Windows

This guide covers installing, running, updating, and configuring SnapPlayer (`v0.5.3`) on Windows 10/11.  
Language: [English README](../README.md) · [한국어 README](../README.ko.md) · [日本語 README](../README.ja.md) · [Download Latest ZIP](https://github.com/tlwh1/SnapPlayer/releases/latest)

---

## 1. Prerequisites

- **OS**: Windows 10 or Windows 11 (64-bit)
- **Python**: Python **3.11 or 3.12** (recommended: 3.12 via python.org or `uv`)
- **UI Runtime**: **Microsoft Edge WebView2 Runtime** (preinstalled on most Windows 10/11 systems)
- **GPU (Recommended)**: NVIDIA GPU with CUDA drivers for local speech recognition (`Faster-Whisper`) and GGUF translation (`llama.cpp`). CPU/no-VRAM paths (`Parakeet v3`, `FireRedVAD`, `Supertonic-3`) also work without dedicated VRAM.
- **Media Tools**: **FFmpeg** (`ffmpeg` + `ffprobe`) and **yt-dlp** — automatically installed into `data/runtime/bin/` by `install_snapplayer.bat` if not already on `PATH`.

---

## 2. Quick Setup (Recommended: One-Click Installer)

1. Clone the repository or extract a clean distribution archive (see [`docs/DEPLOYMENT.md`](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md)).
2. Double-click **`install_snapplayer.bat`** (or run it from PowerShell):
   - Detects `uv` (or falls back to `py -3.12` / `py -3.11`) and creates `.venv`.
   - Checks `nvidia-smi`: installs **CUDA 12.4 PyTorch (`torch`, `torchaudio`)** when an NVIDIA GPU is detected, or CPU PyTorch otherwise.
   - Installs SnapPlayer (`pip install -e .`) including FastAPI, PyWebView, OpenCV headless, and RapidOCR.
   - Runs [`scripts/setup_runtime.py`](../scripts/setup_runtime.py) to ensure `ffmpeg.exe`, `ffprobe.exe`, and `yt-dlp.exe` exist on `PATH` or in `data/runtime/bin/`.
3. Launch the desktop window with **`start_snapplayer.bat`** (if `.venv` does not exist yet, `start_snapplayer.bat` automatically runs `install_snapplayer.bat --no-pause` first).

```powershell
# Or install & diagnose from PowerShell
.\install_snapplayer.bat
.venv\Scripts\python.exe cli.py --diagnose
.\start_snapplayer.bat
```

### Manual Setup (Advanced / Developers)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip setuptools
.venv\Scripts\python.exe -m pip install -e .[dev]
.venv\Scripts\python.exe scripts\setup_runtime.py
.venv\Scripts\python.exe cli.py --diagnose
```

---

## 3. Try in 1 Minute & Optional AI Model Bundles

- **Try Before Downloading Models (`0 GB`)**: Before downloading local AI weights, drag and drop any local `.mp4`/`.mkv` with an existing `.srt` or `.smi` file next to it, or click **`YouTube Home`** (`YouTube 홈`) / paste a YouTube URL with official captions to try dual subtitle overlays, sentence-click seeking, inline translation editing, `A-B` shadowing, and `.srt`/`.smi`/`.substream.json` export right away.
- **First-Run AI Model Setup**: With empty `data/models/`, SnapPlayer offers a **Model Bundle Onboarding** dialog (also reachable anytime via **More → Model management** / **더보기 → 모델 관리**):
  - **`standard` (Recommended, 10GB+ VRAM, ~11.75 GB)**: `VoxLingua107 LID`, `Parakeet-TDT v3`, `Faster-Whisper Large-v3`, `Qwen3-4B-Instruct` (summary sidecar), `Index-Translate 9B`.
  - **`lite` (4GB+ VRAM / Low-Spec, ~6.82 GB)**: `VoxLingua107 LID`, `Parakeet-TDT v3`, `Faster-Whisper Large-v3`, `TranslateGemma E2B`.
- Open **Settings (`Ctrl+,`) → Advanced → System information** (or **Program Info** / **프로그램 정보**) to verify CUDA availability, VRAM, FFmpeg readiness, app version (`v0.5.3`), and live UI/Server code revision.
- Switch the UI language anytime under **Settings (`Ctrl+,`) → General → Language & Region** (`auto` / `한국어` / `English` / `日本語`), and choose your preferred startup view under **Settings (`Ctrl+,`) → General → Startup Screen** (**`Player Standby (Default)`** or **`YouTube Home Screen`**).
- Model weights, SQLite caches, logs, and runtime binaries stay under `data/` (excluded from Git). Large local models can require several gigabytes of disk space.

---

## 4. Environment Configuration & Local Security

- Copy [`.env.example`](../.env.example) to `.env` only when overriding defaults (custom FFmpeg/yt-dlp paths, OpenAI-compatible LLM/VLM endpoints, buffer lengths, or cache limits).
- Keep the server bound to the default loopback host (`SNAPPLAYER_HOST=127.0.0.1`). The local API interacts with desktop resources such as the clipboard and local files and is designed for single-machine use only.
- Remote network requests occur only when using YouTube playback/subscriptions, downloading Hugging Face/external ONNX models, querying online dictionaries, using `Edge-TTS`, or targeting external OpenAI-compatible endpoints.
- Keep `.env`, `data/`, cookies, logs, and personal media out of version control.

---

## 5. Inline YouTube Home & Startup Screen

SnapPlayer integrates a live embedded Edge WebView2 **YouTube Home** view (`youtube.com`) directly inside the main player stage (`#youtubeHomeView`):

- Click the red YouTube icon in the top bar (or **`YouTube Home`** on the empty canvas) to browse your YouTube home feed, subscriptions, and search inside SnapPlayer.
- Videos play directly inside the embedded YouTube player in a clean single-row top bar with built-in ad filtering and initial playback delay recovery (plus **`🛡 Filter ON`** / **`Filter OFF`** on watch pages), and automatically resume when switching back to YouTube after a temporary hop to Player mode. Click **`Continue with AI subtitles`** / **`Continue on YouTube`** to hand off playback position and play/pause state in either direction, or press **`Alt+←`** / mouse back to return to your preserved scroll position.
- Signing in directly on `youtube.com` inside the app stores your browser session locally under `data/webview_profile/` (with automatic password/2FA fallback so Windows Hello passkey dialogs do not interrupt login). Clear `data/webview_profile/` anytime to reset the session.
- Under **Settings (`Ctrl+,`) → General → Startup Screen**, choose whether the app opens on **`Player Standby (Default)`** or **`YouTube Home Screen`**.

---

## 6. Applying Code Changes While Developing

Run `start_snapplayer.bat` again while the desktop window is open (`desktop_app.py --refresh`) to apply edits in the same window without losing your flow:

- Closes settings modals cleanly and waits for active playback/subtitle tasks to pause or finish.
- If only UI or backend Python files changed, restarts the local server automatically in the same window.
- If `desktop_app.py` itself changed, `_launcher_changed_for_refresh()` detects the launcher update and hands off cleanly to a fresh launcher window automatically without prompting for a manual restart.
- Use `start_snapplayer.bat --restart` (or `desktop_app.py --restart`) to force a full restart anytime, or `start_snapplayer.bat --console` to run with an attached console (`console_launcher.py`).

---

## Related Documentation

- [Changelog](../CHANGELOG.md)
- [Third-Party Notices](../THIRD_PARTY_NOTICES.md)
- [Architecture Guide (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/ARCHITECTURE.md)
- [Maintenance Handbook (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/MAINTENANCE.md)
- [Release & Deployment Guide (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md)
