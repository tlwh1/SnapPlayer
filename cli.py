"""SnapPlayer CLI 진입점.

터미널이나 배치 스크립트에서 단일 영상 또는 폴더 내 모든 일본어/외국어 영상을
한국어 자막(.smi, .srt, .ass, .vtt, .json)으로 일괄 변환합니다.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from config import ASR_PRESETS, load_settings, resolve_asr_backend
from core.domain.models import PipelineOptions, ProgressEvent
from core.logger import ensure_utf8_stdio
from core.runtime_env import get_gpu_status
from core.service.pipeline_service import PipelineService


VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".ts", ".m4v", ".webm", ".flv"}


def _print_diagnosis() -> None:
    settings = load_settings()
    gpu = get_gpu_status()
    ffmpeg_ok = shutil.which(settings.ffmpeg_bin) is not None
    ffprobe_ok = shutil.which(settings.ffprobe_bin) is not None
    whisperjav_ok = shutil.which(settings.whisperjav_bin) is not None

    report = {
        "cuda_available": gpu.cuda_available,
        "gpu_name": gpu.device_name,
        "total_vram_mb": gpu.total_vram_mb,
        "free_vram_mb": gpu.free_vram_mb,
        "torch": gpu.torch_version,
        "ctranslate2_cuda_count": gpu.ctranslate2_cuda_count,
        "ffmpeg_available": ffmpeg_ok,
        "ffprobe_available": ffprobe_ok,
        "whisperjav_cli_available": whisperjav_ok,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


def _collect_videos(target: Path) -> list[Path]:
    if target.is_file():
        return [target]
    if target.is_dir():
        return sorted(
            p for p in target.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
        )
    raise FileNotFoundError(f"대상 경로를 찾을 수 없습니다: {target}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="substream",
        description="RTX 4080 최적화 일본어/다국어 영상 -> 한국어 자막(.smi, .srt) 생성기",
    )
    parser.add_argument("input_path", nargs="?", help="대상 영상 파일 또는 폴더 경로")
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=None,
        help="자막 출력 폴더 (미지정 시 --same-dir 여부에 따라 결정)",
    )
    parser.add_argument(
        "--same-dir",
        action="store_true",
        help="원본 영상과 같은 폴더에 자막 파일(.smi, .srt 등) 저장",
    )
    parser.add_argument(
        "-f",
        "--formats",
        default="srt,smi",
        help="출력 자막 포맷 쉼표 구분 (기본: srt,smi / 가능: srt,smi,ass,vtt,json)",
    )
    parser.add_argument(
        "--asr-backend",
        choices=["faster_whisper", "qwen3_asr", "whisperjav_cli"],
        default="faster_whisper",
        help="음성 인식 백엔드 (기본: faster_whisper, Qwen3-ASR 프리셋 선택 시 자동 전환)",
    )
    parser.add_argument(
        "--preset",
        choices=list(ASR_PRESETS.keys()),
        default="accurate_v3",
        help="ASR 프리셋 (기본: accurate_v3)",
    )
    parser.add_argument("--asr-model", default=None, help="사용자 지정 ASR 모델 ID 또는 로컬 경로")
    parser.add_argument("--source-lang", default="ja", help="원본 음성 언어 코드 (기본: ja, 자동감지: auto)")
    parser.add_argument(
        "--target-lang",
        default="auto",
        help="번역 목표 언어 코드 (기본: auto - OS 시스템 언어 자동, 지정 가능: ko/en/ja/zh)",
    )
    parser.add_argument(
        "--translator",
        choices=["llm_local", "openai_compat", "passthrough"],
        default="llm_local",
        help="번역 엔진 (기본: llm_local)",
    )
    parser.add_argument("--translator-model", default=None, help="번역 모델 ID (예: unsloth/gemma-3-12b-it-GGUF, qwen2.5:14b)")
    parser.add_argument("--llm-base-url", default=None, help="OpenAI 호환 LLM API URL (예: http://localhost:11434/v1)")
    parser.add_argument("--llm-api-key", default=None, help="LLM API 키")
    parser.add_argument("--bilingual", action="store_true", help="한국어 + 원문 이중 자막 출력")
    parser.add_argument("--glossary", default="", help="용어집/인명 사전 텍스트 또는 UTF-8 파일 경로")
    parser.add_argument("--reflection", action="store_true", help="2단계 Reflection 문맥 검수 활성화")
    parser.add_argument(
        "--prefer-subtitles",
        action="store_true",
        help="유튜브 CC 또는 로컬 내장 텍스트 자막이 있으면 ASR을 생략하고 즉시 번역",
    )
    parser.add_argument("--no-cache", action="store_true", help="SQLite 번역 캐시 미사용")
    parser.add_argument("--start-sec", type=float, default=None, help="구간 테스트용 시작 초")
    parser.add_argument("--duration-sec", type=float, default=None, help="구간 테스트용 길이(초)")
    parser.add_argument("--diagnose", action="store_true", help="GPU/CUDA/FFmpeg/WhisperJAV 환경 진단 출력")
    return parser


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.diagnose:
        _print_diagnosis()
        return 0

    if not args.input_path:
        parser.print_help()
        return 1

    settings = load_settings()
    service = PipelineService(settings)
    videos = _collect_videos(Path(args.input_path))
    if not videos:
        print("처리할 영상 파일을 찾지 못했습니다.", file=sys.stderr)
        return 1

    formats = [f.strip().lower() for f in args.formats.split(",") if f.strip()]
    glossary_text = str(args.glossary or "")
    if glossary_text:
        glossary_path = Path(glossary_text)
        if glossary_path.is_file():
            glossary_text = glossary_path.read_text(encoding="utf-8")

    for idx, video in enumerate(videos, start=1):
        print(f"\n=== [{idx}/{len(videos)}] 처리 시작: {video.name} ===")
        out_dir = video.parent if args.same_dir else args.output_dir

        def on_event(evt: ProgressEvent) -> None:
            if evt.segment is not None:
                print(
                    f"  [{evt.segment.start_sec:6.1f}s -> {evt.segment.end_sec:6.1f}s] "
                    f"{evt.segment.source_text}  ==>  {evt.segment.translated_text}"
                )
            elif evt.stage.value in {"probing", "extracting_audio", "loading_asr", "loading_translator", "completed"}:
                print(f"[{evt.percent:5.1f}%] {evt.message}")

        options = PipelineOptions(
            video_path=video,
            output_dir=out_dir,
            output_formats=formats,
            asr_backend=resolve_asr_backend(args.asr_backend, args.preset),
            asr_preset=args.preset,
            asr_model=args.asr_model,
            source_lang=args.source_lang,
            target_lang=args.target_lang,
            translator_backend=args.translator,
            translator_model=args.translator_model,
            llm_base_url=args.llm_base_url,
            llm_api_key=args.llm_api_key,
            bilingual=args.bilingual,
            use_translation_cache=not args.no_cache,
            start_sec=args.start_sec,
            duration_sec=args.duration_sec,
            glossary=glossary_text,
            reflection_pass=bool(args.reflection),
            prefer_existing_subtitles=bool(args.prefer_subtitles),
        )
        result = service.run(options, on_event=on_event)
        print(f"생성 완료 ({result.elapsed_sec}초, 배속 {result.stats.get('speed_ratio')}x):")
        for fmt, path in result.output_files.items():
            print(f"  - {fmt.upper()}: {path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
