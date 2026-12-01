# SnapPlayer

**作者: SnapSketch**

**字幕生成、翻訳、AI 音声吹き替え、字幕抽出に対応するローカル AI メディアスタジオです。**

SnapPlayer は動画プレーヤーと一括処理機能を備えています。音声認識、文脈に応じた翻訳、韓国語 AI 音声吹き替え、任意のボーカル分離、焼き込み字幕の OCR、単語検索に対応します。ローカルモデルを利用できます。一部の機能にはインターネット接続が必要です。

## 言語

- [English](README.md)
- [한국어](README.ko.md)

## プレーヤー画面

![対訳字幕と文字起こしパネルを表示した SnapPlayer の標準画面](docs/images/01-player-main.png)

## 主な機能

- 再生位置に合わせた字幕、文字起こしフィード、字幕位置へのシーク
- 複数の音声認識・翻訳エンジンとローカルモデル設定
- 韓国語 AI 音声吹き替え、話者に応じた音声、音声ミキサー、任意の BGM 保存
- 焼き込み字幕の OCR と字幕ファイル出力
- 字幕・チャプター保存、用語集、単語帳
- Windows ランチャーとコマンドラインツール

## クイックスタート

Windows、Python 3.11 または 3.12、Microsoft Edge WebView2 Runtime、FFmpeg が必要です。YouTube の再生には yt-dlp も必要です。標準の音声認識プロファイルは NVIDIA CUDA を使用します。

[Windows セットアップガイド](docs/SETUP.md)に沿って依存関係をインストールし、`start_snapplayer.bat` を実行します。プレーヤーでローカル動画を開くか、YouTube の URL を貼り付けます。

## ライセンスと商用利用

SnapPlayer 独自のコードには現在、**プロジェクトライセンスがありません**。同梱およびオプションのサードパーティコンポーネントには、それぞれの利用条件が適用されます。[サードパーティのライセンス情報](THIRD_PARTY_NOTICES.md)

将来的に有料商用ライセンスを提供する場合があります。条件については [@tlwh1](https://github.com/tlwh1) または [tlwh11@gmail.com](mailto:tlwh11@gmail.com) までお問い合わせください。
