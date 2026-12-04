"""파이프라인 서비스 통합 테스트 (Mock ASR + Mock Translator + SQLite 캐시 검증)."""

from pathlib import Path
from typing import Callable, Iterator, Optional

from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import AsrSegment, JobStage, MediaInfo, PipelineOptions, ProgressEvent
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.pipeline_service import PipelineService


class FakeAudioExtractor(AudioExtractorInterface):
    def probe(self, media_path: Path) -> MediaInfo:
        return MediaInfo(
            path=media_path,
            duration_sec=10.0,
            has_audio=True,
            audio_codec="aac",
            video_codec="h264",
        )

    def extract_wav(
        self,
        media_path: Path,
        output_wav_path: Path,
        *,
        sample_rate: int = 16000,
        audio_filter: Optional[str] = None,
        start_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> Path:
        output_wav_path.parent.mkdir(parents=True, exist_ok=True)
        output_wav_path.write_bytes(b"RIFFfakewav")
        return output_wav_path


class FakeAsrEngine(AsrEngineInterface):
    engine_id = "fake_asr"

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        if on_detected_language:
            on_detected_language("ja", 0.99)
        yield AsrSegment(index=1, start_sec=0.5, end_sec=2.0, text="はじめまして。", language="ja")
        yield AsrSegment(index=2, start_sec=2.1, end_sec=3.0, text="ご視聴ありがとうございました。", language="ja")
        yield AsrSegment(index=3, start_sec=3.2, end_sec=5.5, text="よろしくお願いします。", language="ja")


class FakeAsrRegistry:
    def __init__(self) -> None:
        self.engine = FakeAsrEngine()

    def get_engine(self, backend_id: str) -> AsrEngineInterface:
        return self.engine


class CountingTranslator(TranslatorInterface):
    translator_id = "counting"

    def __init__(self) -> None:
        self.call_count = 0
        self.following_lines: list[list[str]] = []

    def translate_batch(
        self,
        texts: list[str],
        *,
        source_lang: str,
        target_lang: str,
        context_before: Optional[list[str]] = None,
        context_after: Optional[list[str]] = None,
    ) -> list[str]:
        self.call_count += len(texts)
        self.following_lines.append(list(context_after or []))
        mapping = {
            "はじめまして。": "처음 뵙겠습니다.",
            "よろしくお願いします。": "잘 부탁드립니다.",
        }
        return [mapping.get(t, f"[KO]{t}") for t in texts]


class FakeTranslatorRegistry:
    def __init__(self, translator: TranslatorInterface) -> None:
        self.translator = translator

    def get_translator(self, options: PipelineOptions) -> TranslatorInterface:
        return self.translator


def test_pipeline_filters_hallucinations_generates_srt_smi_and_uses_cache(tmp_path: Path) -> None:
    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    video_file = tmp_path / "demo_ja.mp4"
    video_file.write_bytes(b"fake_video")

    translator = CountingTranslator()
    cache = SqliteTranslationCache(settings.cache_db_path)
    service = PipelineService(
        settings,
        audio_extractor=FakeAudioExtractor(),
        asr_registry=FakeAsrRegistry(),  # type: ignore[arg-type]
        translator_registry=FakeTranslatorRegistry(translator),  # type: ignore[arg-type]
        cache_repo=cache,
    )

    events: list[ProgressEvent] = []
    options = PipelineOptions(
        video_path=video_file,
        output_dir=tmp_path / "sub_out",
        output_formats=["srt", "smi"],
        translate_batch_size=2,
    )

    result1 = service.run(options, on_event=events.append)
    assert result1.detected_language == "ja"
    assert len(result1.segments) == 2  # 환각 1개 제거됨
    assert result1.stats["hallucination_dropped"] == 1
    assert translator.call_count == 2
    assert (tmp_path / "sub_out" / "demo_ja.srt").is_file()
    assert (tmp_path / "sub_out" / "demo_ja.smi").is_file()
    assert any(e.stage == JobStage.COMPLETED for e in events)

    # 동일 영상 재실행 시 SQLite 캐시 히트로 번역기 추가 호출 0회
    result2 = service.run(options)
    assert len(result2.segments) == 2
    assert translator.call_count == 2

    # 전체 전사가 준비된 경로에서는 다음 배치의 원문을 참고용으로만 제공한다.
    options.unload_asr_before_translate = True
    options.translate_batch_size = 1
    options.use_translation_cache = False
    translator.following_lines.clear()
    result = service.run(options)
    assert translator.following_lines == [["よろしくお願いします。"], []]
    assert [sub.source_text for sub in result.segments] == ["はじめまして。", "よろしくお願いします。"]
