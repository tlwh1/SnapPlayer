from io import BytesIO
import shutil
import subprocess

import numpy as np
import pytest

from core.infra.subtitle import hardsub_ocr as ocr


def test_parallel_rapidocr_recovers_short_captions_at_varied_frame_phases(tmp_path):
    cv2 = pytest.importorskip("cv2")
    pytest.importorskip("rapidocr_onnxruntime")
    if not shutil.which("ffmpeg") or not ocr.DEFAULT_EN_MODEL_CACHE.is_file():
        pytest.skip("requires FFmpeg and the locally installed English recognizer")

    fps, width, height = 24, 640, 192
    labels = ["WAIT HERE", "COME BACK", "LOOK UP", "HOLD ON", "STAY SAFE",
              "STEP BACK", "KEEP GOING", "TURN LEFT", "RIGHT NOW", "WELCOME HOME"]
    spans = []
    for i, label in enumerate(labels):
        start = (6 + i * 11) * fps + (i * 5) % 12
        duration = 2 * fps if i == 9 else 3 + i % 5
        spans.append((start, start + duration, label))
    path = tmp_path / "captions.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    if not writer.isOpened():
        pytest.skip("OpenCV MPEG-4 encoder unavailable")
    blank = np.zeros((height, width, 3), np.uint8)
    try:
        for frame in range(125 * fps):
            image = blank
            for first, stop, label in spans:
                if first <= frame < stop:
                    image = blank.copy()
                    size = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 1.1, 2)[0]
                    cv2.putText(image, label, ((width - size[0]) // 2, 157), cv2.FONT_HERSHEY_SIMPLEX,
                                1.1, (245, 245, 245), 2, cv2.LINE_AA)
                    break
            writer.write(image)
    finally:
        writer.release()
    engine = ocr.HardsubOcrEngine("en")
    options = dict(crop=ocr.HardsubCropConfig(30, 116, 610, 181), chunk_sec=60, parallel_workers=2)
    sparse = engine.extract_segments(path, scan_fps=2, **options)
    dense = engine.extract_segments(path, **options)
    assert len(sparse) < len(dense)
    assert [cue.text for cue in dense] == labels
    for cue, (first, stop, _) in zip(dense, spans):
        assert abs(cue.start_sec - first / fps) <= 1 / 12
        assert abs(cue.end_sec - stop / fps) <= 1 / 12



def test_dense_scan_preserves_short_cues_and_retries_uncertain_frames(monkeypatch):
    # Odd dimensions also exercise the raw-pipe frame stride.
    width, height, fps = 15, 9, 12
    frames = [np.full((height, width, 3), v, np.uint8) for v in (0, 1, 2, 0, 0, 3, 3, 3, 0)]
    class Decoder:
        def __init__(self, command, **kwargs):
            assert any("crop=15:9:0:0:exact=1" in arg for arg in command)
            self.stdout = BytesIO(b"".join(f.tobytes() for f in frames))
            self.returncode = 0
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def wait(self): return self.returncode
        def poll(self): return self.returncode

    monkeypatch.setattr(subprocess, "Popen", Decoder)
    monkeypatch.setattr(ocr, "_get_worker_ocr", lambda lang: (None, None))
    monkeypatch.setattr(ocr, "compute_text_stroke_mask", lambda f: (f[:, :, 0] > 0, int(f[0, 0, 0] > 0)))
    calls = []
    def recognize(primary, multi, frame, w, lang):
        value = int(frame[0, 0, 0])
        calls.append(value)
        return ("", 0) if value == 2 else ("HELLO", .99)
    monkeypatch.setattr(ocr, "_recognize_crop_with_engine", recognize)
    task = dict(video_path="test", ffmpeg_bin="ffmpeg", crop_x=0, crop_y=0, crop_w=width, crop_h=height,
                t_start=10, t_dur=len(frames)/fps, scan_fps=fps, min_stroke=1, lang="en", chunk_idx=1)
    cues = ocr._process_hardsub_chunk_worker(task)["cues"]
    assert [(c["start_sec"], c["end_sec"], c["text"]) for c in cues] == [
        (10.083, 10.25, "HELLO"), (10.417, 10.667, "HELLO")]
    assert calls == [2, 1, 3]


def test_worker_rejects_incomplete_frame(monkeypatch):
    class Decoder:
        stdout = BytesIO(b"abc")
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def poll(self): return 1
    monkeypatch.setattr(subprocess, "Popen", Decoder)
    monkeypatch.setattr(ocr, "_get_worker_ocr", lambda lang: (None, None))
    with pytest.raises(RuntimeError, match="Incomplete"):
        ocr._process_hardsub_chunk_worker(dict(video_path="test", ffmpeg_bin="ffmpeg",
            crop_x=0, crop_y=0, crop_w=4, crop_h=2, t_start=0, t_dur=1,
            scan_fps=12, min_stroke=1, lang="en", chunk_idx=0))
