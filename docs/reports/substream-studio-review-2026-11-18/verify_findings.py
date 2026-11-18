"""Recheck the review against this checkout, using disposable media and databases."""
from __future__ import annotations

import argparse
import gc
import json
import subprocess
import sys
import tempfile
import tracemalloc
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

APP = Path(__file__).resolve().parents[2] / "apps" / "substream-studio"
sys.path.insert(0, str(APP))

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, SavedSessionState, SubtitleSegment
from core.infra.repository.session_state_repo import SqliteSessionStateRepository, build_live_state_key
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.batch_queue_service import BatchQueueState
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache


def probe_cache(directory: Path) -> dict:
    translator = Mock()
    cache = SqliteTranslationCache(directory / "translations.db")
    cue = AsrSegment(1, 0.0, 2.0, "We leave now.", language="en")

    def translate(use_cache: bool) -> str:
        rows = translate_chunk_with_cache(
            [cue], translator, cache, source_lang="en", target_lang="ko",
            model_cache_key="review", use_cache=use_cache, context_before=[],
        )
        return rows[0].translated_text

    translator.translate_batch.return_value = [""]
    first = translate(True)
    translator.translate_batch.return_value = ["지금 출발해요."]
    retry = translate(True)
    bypass = translate(False)
    return {"empty_response": first, "recovered_cache_on": retry,
            "recovered_cache_off": bypass, "adapter_calls": translator.translate_batch.call_count}


def probe_restore(directory: Path, toggle: str) -> dict:
    directory.mkdir()
    media = directory / "fixture.mp4"
    media.touch()
    settings = AppSettings(_env_file=None)
    old = LivePlayerOptions(video_path=media, source_lang="en")
    new = replace(old, **{toggle: True})
    key = build_live_state_key(old, settings)
    states = SqliteSessionStateRepository(directory / "states.db")
    states.save(SavedSessionState(
        state_key=key, video_path=str(media), duration_sec=10, playback_sec=0,
        detected_language="en", source_lang="en", target_lang="ko",
        intervals=[(0.0, 10.0)], is_completed=True,
        segments=[SubtitleSegment(1, 0.2, 2.0, "Old line.", "이전 자막입니다.", source_lang="en")],
    ))
    session = LivePlayerSession(
        "review", new, settings, Mock(), Mock(), Mock(),
        SqliteTranslationCache(directory / "translations.db"), states,
    )
    # Observe whether the normal start method schedules any new work.
    session._worker_loop = Mock()
    session.start()
    if session._worker is not None:
        session._worker.join(timeout=2)
    return {"same_key": key == build_live_state_key(new, settings),
            "restored": session.restored_from_save, "status": session.status.value,
            "worker_calls": session._worker_loop.call_count,
            "captions": [row.translated_text for row in session.get_segments_sorted()]}


def probe_batch() -> dict:
    state = BatchQueueState(queue_id="review", payload_template={})
    subscriber = state.add_subscriber()
    for _ in range(500):
        state.publish()
    return {"unconsumed_snapshots": subscriber.qsize(), "maxsize": subscriber.maxsize}


def probe_ocr(directory: Path) -> list[dict]:
    import cv2
    import numpy as np
    from core.infra.subtitle.hardsub_ocr import DEFAULT_EN_MODEL_CACHE, HardsubOcrEngine

    if not DEFAULT_EN_MODEL_CACHE.is_file():
        raise FileNotFoundError(f"Offline OCR probe requires the cached model at {DEFAULT_EN_MODEL_CACHE}")
    engine = HardsubOcrEngine(en_model_path=DEFAULT_EN_MODEL_CACHE)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    label = "We leave now."
    font = cv2.FONT_HERSHEY_SIMPLEX
    (width, _), _ = cv2.getTextSize(label, font, 1, 2)
    cv2.putText(frame, label, ((1280 - width) // 2, 696), font, 1, (255, 255, 255), 2, cv2.LINE_AA)
    image = directory / "frame.png"
    if not cv2.imwrite(str(image), frame):
        raise RuntimeError("Could not write synthetic frame")
    engine.recognize_crop(frame[658:712, 106:1172], 1066)
    results = []
    for seconds in (5, 20):
        clip = directory / f"ocr-{seconds}.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-loop", "1", "-framerate", "30",
            "-i", str(image), "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", str(clip),
        ], check=True)
        gc.collect()
        tracemalloc.start()
        try:
            cues = engine.extract_segments(clip)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        results.append({"duration_s": seconds, "traced_peak_mib": round(peak / 2**20, 2),
                        "captions": [[s.start_sec, s.end_sec, s.text] for s in cues]})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ocr", action="store_true", help="Also run the cached English OCR engine on synthetic clips.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        try:
            result = {"translation": probe_cache(directory), "batch": probe_batch()}
            for toggle in ("prefer_existing_subtitles", "prefer_hardsub_ocr"):
                result[toggle] = probe_restore(directory / toggle, toggle)
            if args.ocr:
                result["ocr"] = probe_ocr(directory)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            gc.collect()


if __name__ == "__main__":
    main()
