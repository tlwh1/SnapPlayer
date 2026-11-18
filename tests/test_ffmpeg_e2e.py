"""실제 FFmpeg를 이용한 합성 영상 생성 -> 오디오 추출 -> 파이프라인 E2E 테스트."""

import shutil
import subprocess
from pathlib import Path

import pytest

from config import AppSettings
from core.domain.models import PipelineOptions
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.service.pipeline_service import PipelineService
from tests.test_pipeline_mock import CountingTranslator, FakeAsrRegistry, FakeTranslatorRegistry


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg 미설치 환경")
def test_real_ffmpeg_probe_and_wav_extraction_e2e(tmp_path: Path) -> None:
    sample_mp4 = tmp_path / "synth_test.mp4"
    # 2초짜리 검은 화면 + 440Hz 사인파 오디오 MP4 생성
    gen_cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x240:d=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        str(sample_mp4),
    ]
    proc = subprocess.run(gen_cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and sample_mp4.is_file()

    extractor = FfmpegAudioExtractor()
    info = extractor.probe(sample_mp4)
    assert info.has_audio is True
    assert info.duration_sec >= 1.8
    assert info.width == 320

    settings = AppSettings(
        output_dir=tmp_path / "out",
        cache_db_path=tmp_path / "cache.db",
        jobs_dir=tmp_path / "jobs",
        temp_dir=tmp_path / "tmp",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    service = PipelineService(
        settings,
        audio_extractor=extractor,
        asr_registry=FakeAsrRegistry(),  # type: ignore[arg-type]
        translator_registry=FakeTranslatorRegistry(CountingTranslator()),  # type: ignore[arg-type]
    )
    res = service.run(
        PipelineOptions(
            video_path=sample_mp4,
            output_dir=sample_mp4.parent,
            output_formats=["srt", "smi"],
        )
    )
    assert res.output_files["srt"].is_file()
    assert res.output_files["smi"].is_file()
    assert "처음 뵙겠습니다." in res.output_files["smi"].read_text(encoding="utf-8-sig")
