# Install SnapPlayer on Windows

This guide covers installing, running, updating, and configuring SnapPlayer (`v0.6.0`) on Windows 10/11.  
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

- **Try Before Downloading Models**. Open an `.mp4` or `.mkv` with a matching `.srt` or `.smi` file, or paste a YouTube URL with official captions into Player mode. You can try dual subtitles, sentence-click seeking, inline editing, and A–B shadowing before installing AI models.
- **First-Run AI Model Setup**. With empty `data/models/`, SnapPlayer offers a **Model Bundle Onboarding** dialog. You can also open **More → Model Manager** / **더보기 → 모델 관리**.
  - **`standard` (Recommended, 10GB+ VRAM, ~11.75 GB)**: `VoxLingua107 LID`, `Parakeet-TDT v3`, `Faster-Whisper Large-v3`, `Qwen3-4B-Instruct` (summary sidecar), `Index-Translate 9B`.
  - **`lite` (4GB+ VRAM / Low-Spec, ~6.82 GB)**: `VoxLingua107 LID`, `Parakeet-TDT v3`, `Faster-Whisper Large-v3`, `TranslateGemma E2B`.
- Open **Settings (`Ctrl+,`) → Advanced → System information** (or **Program Info** / **프로그램 정보**) to verify CUDA availability, VRAM, FFmpeg readiness, app version (`v0.6.0`), and live UI/Server code revision.
- Switch the UI language anytime under **Settings (`Ctrl+,`) → General → Language & Region** (`auto` / `한국어` / `English` / `日本語`), and choose your preferred startup view under **Settings (`Ctrl+,`) → General → Startup Screen** (**`Player Standby (Default)`** or **`YouTube Home Screen`**).
- Model weights, SQLite caches, logs, and runtime binaries stay under `data/` (excluded from Git). Large local models can require several gigabytes of disk space.

### Low-VRAM Index-9B

The VRAM figures above are bundle recommendations. To use the same translation model on a CUDA GPU with less free VRAM, install **Index-Translate 9B GGUF** from **Model Manager** and select it under **Local AI (GGUF/CUDA)**. SnapPlayer adjusts concurrent translation requests and lets llama.cpp place model layers in VRAM and system RAM. **Supertonic-3** runs dubbing on the CPU. With **Auto Smart** speech recognition, English uses **Parakeet** when available, and Japanese uses **Large-v3** by default.

Physical 6GB and 8GB GPUs can differ in playback speed. The development comparison used an RTX 4080 with a restricted translation memory budget and short English and Japanese runs.

---

## 4. Environment Configuration & Local Security

- Copy [`.env.example`](../.env.example) to `.env` only when overriding defaults (custom FFmpeg/yt-dlp paths, OpenAI-compatible LLM/VLM endpoints, buffer lengths, or cache limits).
- Keep the server bound to the default loopback host (`SNAPPLAYER_HOST=127.0.0.1`). The local API interacts with desktop resources such as the clipboard and local files and is designed for single-machine use only.
- Remote network requests occur only when using YouTube playback/subscriptions, downloading Hugging Face/external ONNX models, querying online dictionaries, using `Edge-TTS`, or targeting external OpenAI-compatible endpoints.
- Keep `.env`, `data/`, cookies, logs, and personal media out of version control.

---

## 5. Switch Modes, Continue Playback, and Export

- **Switch views** with **Player** or **YouTube** at the top left. Each view keeps its own video and position. In **YouTube**, Edge WebView2 handles the home feed, subscriptions, and search. Watch pages show **Filter ON** or **Filter OFF**.
- **Continue the same video** with **Continue with AI subtitles** in YouTube mode or **Continue on YouTube** in Player mode. On standard videos, both controls sit immediately left of the fullscreen button. In Shorts, the blue icon appears in the action column to the right of the video. These actions transfer the video, playback position, and play/pause state. When continuing with AI subtitles, YouTube keeps playing until the Player is ready at the matching position. Playback starts with the original audio. Captions, dubbing, and vocal removal join as they become available. The buttons appear for supported YouTube videos. In a narrow video, the button displays only its icon. If YouTube uses a different control layout, the button sits just above the lower-right controls. When SnapPlayer cannot place the control inside the video, it appears beside the title in the top bar. Use `Alt+←` or the mouse Back button to return to your previous YouTube browsing position.
- **Modeless YouTube official dubbing & caption policy**. When YouTube exposes target-language official dubbing or captions, the default **`auto`** policy starts immediately without blocking playback—resuming saved subtitles/track preferences right away or pairing official dubbing with local AI subtitles when only auto-captions exist—shows a brief auto-dismissing status chip, and lets you switch audio (`Original` / `YouTube Official` / `App AI`) and subtitle source independently in 1 click from the HUD dubbing and source popovers (switchable to `ai` or `prompt` under **Settings (`Ctrl+,`) → Advanced**).
- **Seekbar mini-thumbnails & chapters**. On the Player timeline, blue marks subtitle-ready segments, green marks in-progress ranges, and gray tracks playback progress. Hover over the timeline to preview YouTube storyboard or local keyframe (`-skip_frame nokey`) mini-thumbnails with timestamps and chapter titles (`AI` badge for AI-generated chapters).
- **Subtitle size** uses one setting across the default window, resized and maximized windows, Wide, and Full Screen. The text grows with the height of the displayed image, with a minimum and maximum size. Subtitle position can still be adjusted independently in Full Screen.
- **Wheel volume** works over the video in Player mode. Scroll over subtitle text on the video to resize it, over playback speed to adjust speed, or over the transcript panel to browse lines. The embedded YouTube page keeps its normal scrolling.
- **Video actions** are available by right-clicking the video in Player mode or focusing the video and pressing `Shift+F10`. Use the menu for Picture-in-Picture, copying a YouTube link at the current position, copying an active subtitle, or replaying the active line. `P` also toggles Picture-in-Picture.
- **Reprocess or export subtitles** from **More** in Player mode. Choose **Reprocess subtitles…** to open the reprocessing dialog. Under **Export**, choose `.SMI`, `.SRT`, or lossless video muxing. Open **More → Downloads & Exports** to see queued jobs and results, open saved files' folders in the desktop app, or download files in the browser.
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
