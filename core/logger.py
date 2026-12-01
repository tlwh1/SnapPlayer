"""중앙 로깅 관리 모듈."""

from __future__ import annotations

import logging
from pathlib import Path
import sys


def ensure_utf8_stdio() -> None:
    """영문 Windows 콘솔(cp1252 등)에서 한글 출력 시 UnicodeEncodeError가 발생하지 않도록 UTF-8로 재설정합니다."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def get_logger(name: str = "substream", log_file: Path | None = None) -> logging.Logger:
    """표준화된 콘솔/파일 로거를 반환합니다."""
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    logger.propagate = False
    return logger
