# SnapPlayer

**Created by SnapSketch.**

**A local-first AI media studio for live subtitles, translation, voice dubbing, and subtitle extraction.**

SnapPlayer combines a video player and batch workflows for speech recognition, contextual translation, Korean AI dubbing, optional vocal separation, hard-subtitle OCR, and vocabulary lookup. Processing can use local models on your computer. Some optional services, including Edge TTS and online dictionary lookups, require an internet connection.

> SnapPlayer is under active development. This repository provides the source code for the Windows desktop app. Hardware requirements and feature quality vary by workflow.

## Languages

- [한국어 안내](README.ko.md)
- [日本語の概要](README.ja.md)

## Player preview

![SnapPlayer in its standard layout, with bilingual subtitles and the transcript panel](docs/images/01-player-main.png)

## Highlights

- Live playback with translated subtitles, a transcript feed, and seek-to-prioritize analysis.
- Multiple speech-recognition and translation backends, with configurable local model profiles.
- Korean text-to-speech dubbing, speaker-aware voice selection, audio mixing, and optional background-music preservation.
- Hard-subtitle OCR with subtitle export workflows.
- Saved subtitle work, chapters, glossary, and vocabulary tools.
- Windows desktop launcher and command-line tools.

## Quick start

On Windows, install Python 3.11 or 3.12, Microsoft Edge WebView2 Runtime, and FFmpeg. YouTube playback also requires yt-dlp. The default speech recognition profile uses NVIDIA CUDA. See the [Windows setup guide](docs/SETUP.md) for model and backend setup.

```powershell
git clone https://github.com/tlwh1/SnapPlayer.git
cd SnapPlayer
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\python.exe cli.py --diagnose
.\start_snapplayer.bat
```

Open a local video or paste a YouTube link in the player.

Generate subtitles for a video:

```powershell
.venv\Scripts\python.exe cli.py "D:\Videos\sample.mp4" --same-dir -f srt,smi
```

Model files and runtime data are managed under `data/` and excluded from Git. They may require substantial disk space and may have their own download and use conditions.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Windows setup](docs/SETUP.md)
- [Maintenance](docs/MAINTENANCE.md)
- [Benchmarks and reports](docs/reports/README.md)

## License and commercial use

SnapPlayer's original code currently has **no project license**. Bundled and optional third-party components follow their own terms. See [Third-party notices](THIRD_PARTY_NOTICES.md).

The owner may offer a separate paid commercial license in the future. Contact [@tlwh1](https://github.com/tlwh1) or [tlwh11@gmail.com](mailto:tlwh11@gmail.com) to discuss licensing.

## Contributing

Use [GitHub Issues](https://github.com/tlwh1/SnapPlayer/issues) for bug reports and feature requests. Include the Windows version, relevant backend, and steps to reproduce. Remove paths, credentials, cookies, and personal media before sharing logs or screenshots.
