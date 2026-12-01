# SnapPlayer

**v0.3.0 · 作者: SnapSketch**

**リアルタイム AI 字幕生成・文脈翻訳・韓国語 AI 音声吹き替え・ハードサブ OCR 抽出に対応した Windows ローカル AI メディアスタジオです。**

SnapPlayer は PyWebView ベースのデスクトップ動画プレーヤーとバッチ CLI を統合しています。音声認識、ローカル GGUF LLM 翻訳、韓国語 AI 吹き替え、ボーカル分離による BGM 保持、焼き込み字幕の 30fps OCR、単語帳検索をローカル PC 上で実行します（YouTube 連携・モデル取得・`Edge-TTS`・オンライン辞書・外部 API 利用時はネットワークを使用します）。

## 言語

- [English](README.md) · [한국어](README.ko.md) · **日本語**

## プレーヤー画面

![対訳字幕と文字起こしパネルを表示した SnapPlayer の標準画面](docs/images/01-player-main.png)

## 主な機能

- **リアルタイム字幕・優先解析**: 対訳／単一字幕オーバーレイ、自動追従フィード、シーク位置優先処理（`lookahead_3m` / `full`）、多言語チャプター保存。
- **次世代 ASR & 自動言語ルーティング**: `Parakeet-TDT v3`（VRAM 不要 ONNX）・`Faster-Whisper Large-v3`・`Qwen3-ASR`・`CrisperWhisper 2.0`・`VibeVoice-ASR`・`Moonshine v2`、`FireRedVAD ONNX` による境界安定化。
- **文脈翻訳・品質ゲート**: `Index-Translate-9B`・`Gemma-3 12B`・`TranslateGemma E2B` プリセット、`Qwen3-4B` 要約サイドカー、Selective Quality Gate、自動用語集・文体統一ポリシー。
- **AI 音声吹き替え・BGM 保持**: `Supertonic-3`・`Edge-TTS`・`Qwen3-TTS 0.6B`・`IndexTTS 2.5` に加え、`HTDemucs v4`（20× 高速分離）／WebAudio 3バンドフィルタによる BGM 保持と `CAM++`/`w2v2-L` 話者性別マッチング。
- **多言語 UI & YouTube 登録チャンネル連携**: 韓国語・英語 UI 切り替え（`SnapI18n`）、`hls.js` 適応ストリーミング、登録チャンネル一括フィード、Windows DPAPI ローカル暗号化を用いた任意の Google OAuth 読み取り専用連携。
- **ワンクリック環境構築・クリーン配布**: `install_snapplayer.bat` による CUDA/CPU・FFmpeg・yt-dlp 自動セットアップおよび `scripts/build_dist.py` によるクリーン配布パッケージ生成。

## クイックスタート (Windows)

Windows 10 / 11 に **Python 3.11 または 3.12** と **Microsoft Edge WebView2 Runtime** を用意し、ワンクリックインストーラーを実行します。

```powershell
git clone https://github.com/tlwh1/SnapPlayer.git
cd SnapPlayer
.\install_snapplayer.bat
.\start_snapplayer.bat
```

初回起動時のモデルバンドル導入（`Standard` / `Lite`）で推奨モデルを取得するか、ローカル動画・YouTube URL を直接開いて再生できます。手動設定や OAuth 設定の詳細は [Windows セットアップガイド](docs/SETUP.md) を参照してください。

## ドキュメント

- [Windows セットアップガイド](docs/SETUP.md)
- [アーキテクチャガイド](docs/ARCHITECTURE.md)
- [メンテナンスハンドブック](docs/MAINTENANCE.md)
- [リリース・配布管理ガイド](docs/DEPLOYMENT.md)
- [変更履歴 (Changelog)](CHANGELOG.md)
- [技術レポート・ベンチマーク](docs/reports/README.md)
- [サードパーティのライセンス情報](THIRD_PARTY_NOTICES.md)

## ライセンスと商用利用

SnapPlayer 独自のコードには現在、**プロジェクトライセンスがありません**。同梱およびオプションのサードパーティコンポーネントには、それぞれの利用条件が適用されます（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。

将来的に有料商用ライセンスを提供する場合があります。条件については [@tlwh1](https://github.com/tlwh1) または [tlwh11@gmail.com](mailto:tlwh11@gmail.com) までお問い合わせください。
