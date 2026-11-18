"""meizhong986/WhisperJAV CLI 직접 연동 어댑터.

로컬 시스템에 WhisperJAV가 설치되어 있을 경우(whisperjav 실행 바이너리),
원본 WhisperJAV 파이프라인으로 일본어/원문 SRT를 추출한 뒤
SubStream Studio의 한국어 번역 및 후처리 파이프라인으로 연결합니다.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Iterator, Optional

from core.domain.interfaces import AsrEngineInterface
from core.domain.models import AsrSegment, PipelineOptions
from core.infra.subtitle.writers import parse_srt_to_asr_segments
from core.logger import get_logger


logger = get_logger("substream.asr.whisperjav_cli")


class WhisperJavCliAsrAdapter(AsrEngineInterface):
    """외부 WhisperJAV CLI 프로세스를 호출하는 어댑터."""

    engine_id = "whisperjav_cli"

    def __init__(self, whisperjav_bin: str = "whisperjav") -> None:
        self._bin = whisperjav_bin

    def is_available(self) -> bool:
        """WhisperJAV CLI 실행 파일 존재 여부를 확인합니다."""
        candidate = Path(self._bin)
        if candidate.is_file():
            return True
        return shutil.which(self._bin) is not None

    def transcribe_stream(
        self,
        audio_path: Path,
        options: PipelineOptions,
        *,
        on_detected_language: Optional[Callable[[str, float], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[AsrSegment]:
        if not self.is_available():
            raise RuntimeError(
                "시스템에서 'whisperjav' 실행 파일을 찾을 수 없습니다. "
                "https://github.com/meizhong986/WhisperJAV 설치 후 .env의 WHISPERJAV_BIN을 지정하거나, "
                "내장 'WhisperJAV 노이즈 억제(faster_whisper)' 백엔드를 사용해 주세요."
            )

        target_input = options.video_path if options.video_path.exists() else audio_path
        detected_lang = options.source_lang if options.source_lang != "auto" else "ja"
        if on_detected_language is not None:
            on_detected_language(detected_lang, 1.0)

        with tempfile.TemporaryDirectory(prefix="wjav_") as tmp_dir:
            out_dir = Path(tmp_dir)
            cmd = [
                self._bin,
                str(target_input),
                "--output-dir",
                str(out_dir),
            ]
            logger.info("WhisperJAV CLI 실행: %s", " ".join(cmd))
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

            assert proc.stdout is not None
            for line in proc.stdout:
                if cancel_check is not None and cancel_check():
                    proc.terminate()
                    raise RuntimeError("작업이 사용자에 의해 취소되었습니다.")
                cleaned = line.strip()
                if cleaned:
                    logger.info("[WhisperJAV] %s", cleaned)

            return_code = proc.wait()
            if return_code != 0:
                raise RuntimeError(f"WhisperJAV CLI 실행 실패 (exit={return_code})")

            srt_files = sorted(out_dir.rglob("*.srt"))
            if not srt_files:
                raise RuntimeError("WhisperJAV 실행이 완료되었으나 출력 SRT 파일을 찾지 못했습니다.")

            segments = parse_srt_to_asr_segments(srt_files[0], language=detected_lang)
            for seg in segments:
                yield seg
