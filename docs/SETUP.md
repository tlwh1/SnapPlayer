# Install SnapPlayer on Windows

This guide covers installing, running, updating, and configuring SnapPlayer (`v0.5.2`) on Windows 10/11.  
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

- **Try Before Downloading Models (`0 GB`)**: Before downloading local AI weights, click **`Try Demo Sample (0 GB)`** (`샘플 체험 (0 GB)`) on the empty player canvas, drag and drop any local `.mp4`/`.mkv` with an existing `.srt` or `.smi` file next to it, or paste a YouTube URL with official captions to try dual subtitle overlays, sentence-click seeking, inline translation editing, `A-B` shadowing, and `.srt`/`.smi`/`.substream.json` export right away.
- **First-Run AI Model Setup**: With empty `data/models/`, SnapPlayer offers a **Model Bundle Onboarding** dialog (also reachable anytime via **More → Model management** / **더보기 → 모델 관리**):
  - **`standard` (Recommended, 10GB+ VRAM, ~11.75 GB)**: `VoxLingua107 LID`, `Parakeet-TDT v3`, `Faster-Whisper Large-v3`, `Qwen3-4B-Instruct` (summary sidecar), `Index-Translate 9B`.
  - **`lite` (4GB+ VRAM / Low-Spec, ~6.82 GB)**: `VoxLingua107 LID`, `Parakeet-TDT v3`, `Faster-Whisper Large-v3`, `TranslateGemma E2B`.
- Open **Settings (`Ctrl+,`) → Advanced → System information** (or **Program Info** / **프로그램 정보**) to verify CUDA availability, VRAM, FFmpeg readiness, app version (`v0.5.2`), and live UI/Server code revision.
- Model weights, SQLite caches, logs, and runtime binaries stay under `data/` (excluded from Git). Large local models can require several gigabytes of disk space.

---

## 4. Environment Configuration & Local Security

- Copy [`.env.example`](../.env.example) to `.env` only when overriding defaults (custom FFmpeg/yt-dlp paths, OpenAI-compatible LLM/VLM endpoints, buffer lengths, or cache limits).
- Keep the server bound to the default loopback host (`SNAPPLAYER_HOST=127.0.0.1`). The local API interacts with desktop resources such as the clipboard and local files and is designed for single-machine use only.
- Remote network requests occur only when using YouTube playback/subscriptions, downloading Hugging Face/external ONNX models, querying online dictionaries, using `Edge-TTS`, or targeting external OpenAI-compatible endpoints.
- Keep `.env`, `data/`, cookies, logs, and personal media out of version control.

---

## 5. Optional YouTube Account Connection

In a configured build, open **YouTube Explorer → Subscriptions → Connect Google Account** (**YouTube 탐색 → 내 구독 → Google 계정으로 연결**).

- OAuth 2.0 PKCE consent opens in your default browser using the read-only scope `https://www.googleapis.com/auth/youtube.readonly`.
- OAuth tokens stay local at `data/webview_profile/youtube-account.dpapi`, encrypted with Windows DPAPI (`CryptProtectData`).
- Open **Settings → General → Manage account connection** (**설정 → 일반 → 계정 연결 관리**) or click **Disconnect** anytime to delete the local token and revoke access.
- YouTube search, video/playlist playback, and local favorites work without signing in.

### For Release Maintainers (OAuth Client Bundling)

1. Enable **YouTube Data API v3** in Google Cloud Console, configure the OAuth consent screen, and create a **Desktop app** OAuth client JSON.
2. Place it at `data/youtube-oauth-client.json` (gitignored) or point `SNAPPLAYER_YOUTUBE_OAUTH_CLIENT_FILE` to it for local development.
3. [`scripts/build_dist.py`](https://github.com/tlwh1/SnapPlayer/blob/main/scripts/build_dist.py) automatically copies `data/youtube-oauth-client.json` into `resources/youtube-oauth-client.json` in clean desktop distributions (pass `--no-oauth` for public source archives).
4. Keep both `data/youtube-oauth-client.json` and `/resources/youtube-oauth-client.json` out of public Git commits (protected by [`.gitignore`](https://github.com/tlwh1/SnapPlayer/blob/main/.gitignore)). See [`OAUTH_VERIFICATION_GUIDE.md`](https://github.com/tlwh1/SnapPlayer/blob/main/docs/OAUTH_VERIFICATION_GUIDE.md) and [`DEPLOYMENT.md`](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md) for verification and release steps.

---

## 6. Applying Code Changes While Developing

Run `start_snapplayer.bat` again while the desktop window is open (`desktop_app.py --refresh`) to apply edits in the same window without losing your flow:

- Closes settings and YouTube Explorer modals cleanly and waits for active playback/subtitle tasks to pause or finish.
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
- [OAuth Verification Guide (GitHub)](https://github.com/tlwh1/SnapPlayer/blob/main/docs/OAUTH_VERIFICATION_GUIDE.md)
