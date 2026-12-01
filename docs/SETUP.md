# Install SnapPlayer on Windows

## Apply code changes while developing

Run `start_snapplayer.bat` again while the desktop app is open to reset the player view in the current window, even if no files changed. SnapPlayer closes settings and YouTube Explore automatically. It waits for playback and subtitle work to pause or finish and for other dialogs to close. Server Python changes restart the local server in the same window. The refreshed player does not start playback automatically.

Use `start_snapplayer.bat --restart` after changing the desktop launcher or to restart the entire app explicitly.

## Optional YouTube account connection

In a configured build, choose **YouTube 탐색 → 내 구독 → Google 계정으로 연결**. Consent opens in your default browser. SnapPlayer uses read-only YouTube access and saves the connection on Windows using the current user's Windows credential protection. Use **설정 → 일반 → 계정 연결 관리** to review or disconnect it. Search, playback, and local favorites work without an account.

### For release maintainers

Enable YouTube Data API v3 in the project's Google Cloud console, configure the OAuth consent screen, and create a **Desktop app** OAuth client. Include the client JSON as `resources/youtube-oauth-client.json` in configured desktop distributions. For local builds, use `data/youtube-oauth-client.json` or set `SNAPPLAYER_YOUTUBE_OAUTH_CLIENT_FILE` to its path. If the consent screen is in testing, register the test users in Google Cloud. Keep the file out of the public source tree.

SnapPlayer is a local desktop application distributed here as source code. Use Python 3.11 or 3.12, Microsoft Edge WebView2 Runtime, and FFmpeg with both `ffmpeg` and `ffprobe` on PATH. The default speech recognition profile uses NVIDIA CUDA. Model downloads can require several gigabytes.

From PowerShell in the repository folder, create the environment expected by the Windows launcher.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\python.exe cli.py --diagnose
.\start_snapplayer.bat
```

Use `py -3.11` if Python 3.11 is installed instead. For YouTube, install a current [yt-dlp](https://github.com/yt-dlp/yt-dlp#installation) and make it available on PATH. Check yt-dlp's requirements if YouTube streams fail to load.

Start with a local video. Open **More → Model management** to check installed runtimes and models, or **Settings → Advanced → System information** to check CUDA, VRAM, and FFmpeg. Select a speech recognition and translation backend that your hardware supports. Some audio separation, OCR, and dubbing backends require additional dependencies or models. Model weights and runtime data are stored under `data/`.

For custom executable paths or backends, copy [`.env.example`](../.env.example) to `.env` and edit the copy. Keep the server on the default loopback address (`127.0.0.1`). The local API can access desktop resources, including the clipboard, and is intended for use from the same machine.

Local processing depends on the selected backend. YouTube, model downloads, online dictionaries, Edge TTS, and configured remote AI endpoints use the network. Keep your `.env`, cookies, logs, and media out of commits.

[English README](../README.md) · [한국어](../README.ko.md) · [日本語](../README.ja.md)
