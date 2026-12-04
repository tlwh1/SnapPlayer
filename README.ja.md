# SnapPlayer

**v0.5.3 · 作者: SnapSketch** · [English](README.md) · [한국어](README.ko.md) · **日本語**

[![SnapPlayer CI](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml/badge.svg)](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/tlwh1/SnapPlayer?label=Windows%20ZIP%20Download)](https://github.com/tlwh1/SnapPlayer/releases/latest)
![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6)
![Status](https://img.shields.io/badge/Status-Active%20Development%20(Pre--1.0)-f59e0b)

> **海外動画をローカル AI による対訳字幕付きで視聴しながら、同じ画面でセリフをクリックして移動・修正でき、必要に応じて BGM 保持付きの韓国語 AI 吹き替えや 30fps ハードサブ OCR まで実行できる Windows デスクトッププレーヤーです。**
>
> *プレビュー開発中（`v0.5.x` Pre-1.0）: 正式リリースに向けて機能・設定・既定プリセットは継続的に改善されています。*

**[最新の Windows ZIP をダウンロード](https://github.com/tlwh1/SnapPlayer/releases/latest)** · **[セットアップガイド](docs/SETUP.md)** · **[公式サイト](https://tlwh1.github.io/SnapPlayer/)**

*Windows 10/11 · Python 3.11/3.12 · Edge WebView2 対応。大容量モデル（`Lite ~6.82 GB` / `Standard ~11.75 GB`）をダウンロードする前でも、既存の `.srt`/`.smi` 付きローカル動画やインライン **`YouTube ホーム`**（対象言語の公式字幕付き動画）からすぐに再生・編集・書き出しを試せます。*

![SnapPlayer デモワークフロー: 0 GB サンプル再生・対訳字幕・クリックシーク・リアルタイム字幕編集](docs/images/demo-workflow.gif)

## 主なできること

- **再生しながら字幕を確認・その場で修正**: 対訳／単一字幕オーバーレイ、非フルスクリーン時の映像・キャンバスドラッグによるウィンドウ移動、キーボード操作を邪魔しないマウス専用フルスクリーン HUD、最小幅対応の 2 段デッキ、`A-B` シャドーイング、SQLite + `.substream.json` 保存と `.srt`/`.smi`/無劣化 MP4 マージ書き出しに対応します。
- **ローカル AI 音声認識 & 文脈翻訳**: `Parakeet-TDT v3`（VRAM 不要 ONNX）、`Faster-Whisper Large-v3`、`Qwen3-ASR`、`CrisperWhisper 2.0`、`Moonshine v2` とローカル GGUF 翻訳（`Index-Translate-9B`、`Gemma-3 12B`、`TranslateGemma E2B`）を組み合わせ、専門用語・BPE 文字混入ガードで品質を安定化します。
- **AI 音声吹き替え & BGM 保持**: `Supertonic-3`・`Edge-TTS`・`Qwen3-TTS 0.6B`・`IndexTTS 2.5` に加え、常時有効な適応制御・閉ループ圧縮・WSOLA 等時性調整、天体符号などの英数字 TTS 読み補正、`HTDemucs v4`（20× 高速分離）による BGM 保持と `CAM++`/`w2v2-L` 話者性別マッチングを備えます。
- **インライン `YouTube ホーム ↔ プレーヤー` & クリップボード連携・ハードサブ OCR**: 内蔵 Edge WebView2（ローカル `data/webview_profile/` ログイン保持、1行統合ツールバー、内蔵広告フィルタ・初期再生遅延リカバリ・**`🛡 フィルタON`** / **`フィルタOFF`** 状態表示、モード往復時の自動再生再開、既定ブラウザ起動対応）で `youtube.com` の閲覧から再生までシームレスに行え、**`AI字幕で続きを見る`** ↔ **`YouTubeで続きを見る`** で再生位置を双方向に引き継ぎ、`Alt+←`/マウス戻るボタンで直前のスクロール位置へ復帰します。また 30fps ハードサブ OCR 抽出（`.smi` / `.srt`）、コピーした YouTube URL のサムネイル付きポップアップ（`再生` / `無視`）、公式吹き替え＋字幕選択、`hls.js` ストリーミング、起動画面・UI言語設定（`日本語` / `한국어` / `English`）に対応します。

## クイックスタート (Windows 10 / 11)

1. **[GitHub Releases](https://github.com/tlwh1/SnapPlayer/releases/latest)** から最新 ZIP をダウンロードして展開するか、`git clone https://github.com/tlwh1/SnapPlayer.git` で取得します。
2. `install_snapplayer.bat` を実行します（`.venv` 作成、CUDA 12.4 / CPU PyTorch、`ffmpeg`/`ffprobe`/`yt-dlp` を自動構成）。
3. `start_snapplayer.bat` でデスクトップアプリを起動します。詳細は [Windows セットアップガイド](docs/SETUP.md) を参照してください。

## ドキュメント

- [Windows セットアップガイド](docs/SETUP.md) · [変更履歴 (Changelog)](CHANGELOG.md) · [サードパーティのライセンス情報](THIRD_PARTY_NOTICES.md)
- GitHub 上の開発資料: [Architecture Guide](https://github.com/tlwh1/SnapPlayer/blob/main/docs/ARCHITECTURE.md) · [Maintenance Handbook](https://github.com/tlwh1/SnapPlayer/blob/main/docs/MAINTENANCE.md) · [Release & Deployment Guide](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md) · [Benchmarks & Reports](https://github.com/tlwh1/SnapPlayer/blob/main/docs/reports/README.md)

## ライセンスと商用利用

SnapPlayer 独自のコードには現在、**オープンソースライセンスが設定されていません**（評価・個人利用向けの source-available 公開）。同梱・任意コンポーネントには各ライセンスが適用されます（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。

商用ライセンスのご相談は [@tlwh1](https://github.com/tlwh1) または [tlwh11@gmail.com](mailto:tlwh11@gmail.com) までご連絡ください。役に立ったと感じたらぜひ **GitHub Star** で応援してください。
