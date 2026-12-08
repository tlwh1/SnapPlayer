# SnapPlayer

**v0.6.0 · 作者: SnapSketch** · [English](README.md) · [한국어](README.ko.md) · **日本語**

[![SnapPlayer CI](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml/badge.svg)](https://github.com/tlwh1/SnapPlayer/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/tlwh1/SnapPlayer?label=Windows%20ZIP%20Download)](https://github.com/tlwh1/SnapPlayer/releases/latest)
![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011-0078D6)
![Status](https://img.shields.io/badge/Status-Active%20Development%20(Pre--1.0)-f59e0b)

> **海外動画をローカル AI による対訳字幕付きで視聴しながら、同じ画面でセリフをクリックして移動・修正でき、必要に応じて BGM 保持付きの韓国語 AI 吹き替えや 30fps ハードサブ OCR まで実行できる Windows デスクトッププレーヤーです。**
>
> *プレビュー開発中（`v0.6.x` Pre-1.0）: 正式リリースに向けて機能・設定・既定プリセットは継続的に改善されています。*

**[最新の Windows ZIP をダウンロード](https://github.com/tlwh1/SnapPlayer/releases/latest)** · **[セットアップガイド](docs/SETUP.md)** · **[公式サイト](https://tlwh1.github.io/SnapPlayer/)**

*Windows 10/11 · Python 3.11/3.12 · Edge WebView2 対応。大容量モデル（`Lite ~6.82 GB` / `Standard ~11.75 GB`）をダウンロードする前でも、既存の `.srt`/`.smi` 付きローカル動画やインライン **`YouTube ホーム`**（対象言語の公式字幕付き動画）からすぐに再生・編集・書き出しを試せます。*

![SnapPlayer デモワークフロー: 0 GB サンプル再生・対訳字幕・クリックシーク・リアルタイム字幕編集](docs/images/demo-workflow.gif)

## 主なできること

- **再生しながら字幕を確認・その場で修正**: 対訳／単一字幕オーバーレイ（HUD・設定連動の背景不透明度 `0% 透明 / 35% 半透明 / 65% 濃め` プリセット＋コンパクトポップオーバー）、非フルスクリーン時の映像・キャンバスドラッグによるウィンドウ移動、キーボード操作を邪魔しないマウス専用フルスクリーン HUD、最小幅対応の 2 段デッキ、`A-B` シャドーイング、SQLite と `.substream.json` への保存に対応します。**その他 → 書き出し**から `.srt`・`.smi` の保存や、再エンコードなしの MP4／MKV への字幕結合ができます。
- **ローカル AI 音声認識 & 文脈翻訳**: `Parakeet-TDT v3`（VRAM 不要 ONNX）、`Faster-Whisper Large-v3`、`Qwen3-ASR`、`CrisperWhisper 2.0`、`Moonshine v2` とローカル GGUF 翻訳（`Index-Translate-9B`、`Gemma-3 12B`、`TranslateGemma E2B`）を組み合わせ、専門用語・BPE 文字混入ガードで品質を安定化します。
- **AI 音声吹き替え & BGM 保持**: `Supertonic-3`・`Edge-TTS`・`Qwen3-TTS 0.6B`・`IndexTTS 2.5` に加え、常時有効な適応制御・閉ループ圧縮・WSOLA 等時性調整、天体符号などの英数字 TTS 読み補正、`HTDemucs v4`（20× 高速分離）による BGM 保持と `CAM++`/`w2v2-L` 話者性別マッチングを備えます。
- **プレーヤーと YouTube の切り替え**。左上の **プレーヤー** と **YouTube** で、それぞれの視聴画面に戻れます。動画と再生位置を引き継ぐには、全画面ボタンの近くにある **AI字幕で続きを見る** または **YouTube で続きを見る** を選びます。ショート動画では映像の横にある青いアイコンを使います。切り替えの準備中も YouTube は再生を続け、進捗表示の横にある **キャンセル** で中止できます。公式吹き替え・公式字幕がある動画もモーダルで遮らず自動で最適トラックを適用し（6 秒通知チップ＋HUD での音声・字幕ソース独立切替、設定で従来の確認モーダルも選択可）、プレーヤーでは右クリックから小窓（PiP）、現在時点のリンク／字幕コピー、セリフ再生を利用できます。
- **再生操作・タイムラインミニサムネイル**。プレーヤーの動画上や音量コントロール上でホイールを回すと音量を調整できます。タイムラインの青は字幕の準備が済んだ区間、緑は処理中の区間、グレーは再生の進み具合を示します。カーソルを合わせると YouTube ストーリーボードやローカルキーフレーム（`-skip_frame nokey`）のミニサムネイルプレビューと時刻・チャプタータイトル（AI チャプターは `AI` バッジ表示）を確認できます。
- **内蔵 YouTube、クリップボード、ハードサブ OCR**。Edge WebView2 で YouTube を閲覧でき、視聴ページで **フィルタON / フィルタOFF** を切り替えられます。ログイン状態は `data/webview_profile/` に保存されます。YouTube リンクのコピー時には **再生** ／ **無視** の確認を表示でき、30fps のハードサブ抽出（`.smi`・`.srt`）にも対応します。

## クイックスタート (Windows 10 / 11)

1. **[GitHub Releases](https://github.com/tlwh1/SnapPlayer/releases/latest)** から最新 ZIP をダウンロードして展開するか、`git clone https://github.com/tlwh1/SnapPlayer.git` で取得します。
2. `install_snapplayer.bat` を実行します（`.venv` 作成、CUDA 12.4 / CPU PyTorch、`ffmpeg`/`ffprobe`/`yt-dlp` を自動構成）。
3. `start_snapplayer.bat` でデスクトップアプリを起動します。詳細は [Windows セットアップガイド](docs/SETUP.md) を参照してください。

VRAM に余裕が少ない CUDA GPU で Index-9B を使う場合は、**モデル管理**から個別にインストールして選択できます。モデルの配置と検証範囲は [低 VRAM での Index-9B](docs/SETUP.md#low-vram-index-9b) を参照してください。

## ドキュメント

- [Windows セットアップガイド](docs/SETUP.md) · [変更履歴 (Changelog)](CHANGELOG.md) · [サードパーティのライセンス情報](THIRD_PARTY_NOTICES.md)
- GitHub 上の開発資料: [Architecture Guide](https://github.com/tlwh1/SnapPlayer/blob/main/docs/ARCHITECTURE.md) · [Maintenance Handbook](https://github.com/tlwh1/SnapPlayer/blob/main/docs/MAINTENANCE.md) · [Release & Deployment Guide](https://github.com/tlwh1/SnapPlayer/blob/main/docs/DEPLOYMENT.md) · [Benchmarks & Reports](https://github.com/tlwh1/SnapPlayer/blob/main/docs/reports/README.md)

## ライセンスと商用利用

SnapPlayer 独自のコードには現在、**オープンソースライセンスが設定されていません**（評価・個人利用向けの source-available 公開）。同梱・任意コンポーネントには各ライセンスが適用されます（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。

商用ライセンスのご相談は [@tlwh1](https://github.com/tlwh1) または [tlwh11@gmail.com](mailto:tlwh11@gmail.com) までご連絡ください。役に立ったと感じたらぜひ **GitHub Star** で応援してください。
