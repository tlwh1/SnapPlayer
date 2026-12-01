"""모델 저장소 및 용량 관리 서비스/API 단위 테스트."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.service.model_manager_service import (
    ModelBusyError,
    ModelStorageService,
)
import server


def _create_fake_hf_cache(models_dir: Path, model_id: str, payload: bytes = b"weights") -> Path:
    """테스트용 HuggingFace 캐시(models--owner--repo/snapshots/rev/model.bin)를 생성합니다."""
    owner, repo = model_id.split("/", 1)
    cache_dir = models_dir / f"models--{owner}--{repo}"
    snap_dir = cache_dir / "snapshots" / "abc123"
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / "model.bin").write_bytes(payload)
    lock_dir = models_dir / ".locks" / f"models--{owner}--{repo}"
    lock_dir.mkdir(parents=True, exist_ok=True)
    (lock_dir / "dl.lock").write_text("lock", encoding="utf-8")
    return cache_dir


def test_list_models_tracks_catalog_and_custom_cache(tmp_path: Path) -> None:
    """카탈로그 모델 + 사용자 추가 캐시 모델의 설치 여부 및 실용량 집계를 검증합니다."""
    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "Systran/faster-whisper-large-v3", b"a" * 1024)
    _create_fake_hf_cache(models_dir, "custom-org/extra-asr", b"b" * 2048)

    settings = AppSettings(models_cache_dir=str(models_dir))
    svc = ModelStorageService(settings)
    listing = svc.list_models()

    by_id = {item["model_id"]: item for item in listing["models"]}
    assert listing["total_used_bytes"] == 1024 + 2048

    default_asr = by_id["Systran/faster-whisper-large-v3"]
    assert default_asr["installed"] is True
    assert default_asr["is_active_default"] is True
    assert default_asr["recommended"] is True
    assert default_asr["installed_bytes"] == 1024

    parakeet = by_id["istupakov/parakeet-tdt-0.6b-v3-onnx"]
    assert parakeet["installed"] is False
    assert parakeet["preset_id"] == "english_fast"
    assert parakeet["recommended"] is True
    assert "Systran/faster-distil-whisper-large-v3" not in by_id

    assert by_id["deepdml/faster-whisper-large-v3-turbo-ct2"]["recommended"] is False
    assert "kotoba-tech/kotoba-whisper-v2.0-faster" not in by_id
    assert by_id["quantumcookie/anime-whisper-ct2-fp16"]["recommended"] is False
    assert by_id["Qwen/Qwen3-ASR-0.6B-hf"]["recommended"] is False
    assert by_id["Qwen/Qwen3-ASR-1.7B-hf"]["recommended"] is False
    assert by_id["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["category"] == "tts"
    assert by_id["Qwen/Qwen3-TTS-12Hz-0.6B-Base"]["category"] == "tts"

    custom = by_id["custom-org/extra-asr"]
    assert custom["installed"] is True
    assert custom["category"] == "other"
    assert custom["is_active_default"] is False


def test_cached_e2b_is_listed_as_selectable_translation_model(tmp_path: Path) -> None:
    model_id = "17slever17/translate-gemma-4-sub-e2b-GGUF"
    _create_fake_hf_cache(tmp_path / "models", model_id, b"gguf" * 1024)

    service = ModelStorageService(AppSettings(models_cache_dir=tmp_path / "models"))
    item = next(model for model in service.list_models()["models"] if model["model_id"] == model_id)

    assert item["installed"] is True
    assert item["category"] == "llm"
    assert item["preset_id"] == "llm_local"
    assert item["is_active_default"] is False


def test_start_download_and_duplicate_guard(tmp_path: Path) -> None:
    """백그라운드 온디맨드 다운로드 완료 전환 및 중복 요청 방어를 검증합니다."""
    models_dir = tmp_path / "models"
    settings = AppSettings(models_cache_dir=str(models_dir))
    started_evt = threading.Event()
    release_evt = threading.Event()

    def fake_downloader(model_id: str, category: str, cache_dir: Path) -> None:
        started_evt.set()
        assert release_evt.wait(timeout=3.0)
        _create_fake_hf_cache(cache_dir, model_id, b"dl" * 512)

    svc = ModelStorageService(settings, downloader_fn=fake_downloader)

    first = svc.start_download("istupakov/parakeet-tdt-0.6b-v3-onnx")
    assert first == {
        "model_id": "istupakov/parakeet-tdt-0.6b-v3-onnx",
        "state": "downloading",
        "started": True,
    }
    assert started_evt.wait(timeout=2.0)

    # 진행 중 중복 요청은 started=False
    second = svc.start_download("istupakov/parakeet-tdt-0.6b-v3-onnx")
    assert second["started"] is False
    assert second["state"] == "downloading"

    release_evt.set()

    deadline = time.monotonic() + 3.0
    final_item = None
    while time.monotonic() < deadline:
        listing = svc.list_models()
        by_id = {m["model_id"]: m for m in listing["models"]}
        item = by_id["istupakov/parakeet-tdt-0.6b-v3-onnx"]
        if item["download_state"] == "completed":
            final_item = item
            break
        time.sleep(0.02)

    assert final_item is not None
    assert final_item["installed"] is True
    assert final_item["installed_bytes"] == 1024


def test_delete_and_prune_respects_busy_check_and_unloads(tmp_path: Path) -> None:
    """실행 중 삭제 차단(ModelBusyError), 언로드 훅 호출, 기본 외 일괄 정리를 검증합니다."""
    models_dir = tmp_path / "models"
    default_dir = _create_fake_hf_cache(models_dir, "Systran/faster-whisper-large-v3", b"1" * 500)
    _create_fake_hf_cache(models_dir, "IndexTeam/Index-Translate-9B-GGUF", b"2" * 600)
    turbo_dir = _create_fake_hf_cache(models_dir, "deepdml/faster-whisper-large-v3-turbo-ct2", b"3" * 700)
    anime_dir = _create_fake_hf_cache(models_dir, "quantumcookie/anime-whisper-ct2-fp16", b"4" * 800)

    busy = True
    unloaded_calls = 0

    def unload_hook() -> None:
        nonlocal unloaded_calls
        unloaded_calls += 1

    settings = AppSettings(models_cache_dir=str(models_dir))
    svc = ModelStorageService(settings, unload_hook=unload_hook, busy_check=lambda: busy)

    with pytest.raises(ModelBusyError):
        svc.delete_model("deepdml/faster-whisper-large-v3-turbo-ct2")

    with pytest.raises(ModelBusyError):
        svc.prune_non_default_models()

    busy = False
    prune_res = svc.prune_non_default_models()
    assert set(prune_res["deleted_models"]) == {
        "deepdml/faster-whisper-large-v3-turbo-ct2",
        "quantumcookie/anime-whisper-ct2-fp16",
    }
    assert prune_res["freed_bytes"] == 700 + 800
    assert unloaded_calls == 2
    assert not turbo_dir.exists()
    assert not anime_dir.exists()
    # 기본 프리셋 2개는 유지됨
    assert default_dir.exists()
    assert (models_dir / "models--IndexTeam--Index-Translate-9B-GGUF").exists()

    with pytest.raises(FileNotFoundError):
        svc.delete_model("deepdml/faster-whisper-large-v3-turbo-ct2")

    with pytest.raises(ValueError):
        svc.delete_model("../invalid")


def test_models_api_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """FastAPI /api/models* 엔드포인트 계약을 검증합니다."""
    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "Systran/faster-whisper-large-v3", b"a" * 400)
    _create_fake_hf_cache(models_dir, "deepdml/faster-whisper-large-v3-turbo-ct2", b"b" * 900)

    busy_flag = False
    settings = AppSettings(models_cache_dir=str(models_dir))
    svc = ModelStorageService(
        settings,
        busy_check=lambda: busy_flag,
        downloader_fn=lambda mid, _cat, cdir: _create_fake_hf_cache(cdir, mid, b"z" * 128),
    )
    monkeypatch.setattr(server, "model_manager", svc)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    res = client.get("/api/models")
    assert res.status_code == 200
    data = res.json()
    assert data["total_used_bytes"] == 1300

    # invalid model_id -> 400
    bad_dl = client.post("/api/models/download", json={"model_id": "invalid"})
    assert bad_dl.status_code == 400

    # busy delete -> 409 Conflict
    busy_flag = True
    conflict_del = client.post(
        "/api/models/delete",
        json={"model_id": "deepdml/faster-whisper-large-v3-turbo-ct2"},
    )
    assert conflict_del.status_code == 409

    # unbusy prune -> 200
    busy_flag = False
    prune_res = client.post("/api/models/prune")
    assert prune_res.status_code == 200
    assert prune_res.json()["deleted_models"] == ["deepdml/faster-whisper-large-v3-turbo-ct2"]
    assert prune_res.json()["freed_bytes"] == 900


def test_model_manager_modal_category_tabs_ui_contract() -> None:
    """로컬 AI 모델 관리 모달의 전체/번역/음성인식/음성출력 탭 및 설치 필터 UI 계약을 검증."""
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    js = (ui_dir / "modules" / "model-manager.js").read_text(encoding="utf-8")
    css = (ui_dir / "style.css").read_text(encoding="utf-8")

    assert 'id="modelCategoryTabs"' in html
    for tab in ("all", "llm", "asr", "tts", "other"):
        assert f'data-model-tab="{tab}"' in html
        assert f'data-tab-count="{tab}"' in html
    assert 'id="modelInstalledOnlyChk"' in html
    assert "activeModelTab" in js
    assert "modelInstalledOnly" in js
    assert ".model-tabs" in css
    assert ".pill-cat-tts" in css


def test_list_models_reports_qwen3_tts_runtime_readiness(tmp_path: Path) -> None:
    """Qwen3-TTS 모델은 모델 캐시와 별개로 qwen_tts_venv 런타임 존재 여부를 runtime_ready로 보고해야 합니다."""
    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice", b"tts" * 256)
    fake_py = tmp_path / "qwen_tts_venv" / "Scripts" / "python.exe"

    svc_no_rt = ModelStorageService(AppSettings(models_cache_dir=str(models_dir), qwen_tts_python=fake_py))
    by_id_no_rt = {m["model_id"]: m for m in svc_no_rt.list_models()["models"]}
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["installed"] is True
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["runtime_ready"] is False
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-Base"]["installed"] is False
    assert by_id_no_rt["Qwen/Qwen3-TTS-12Hz-0.6B-Base"]["runtime_ready"] is False
    assert by_id_no_rt["Systran/faster-whisper-large-v3"]["runtime_ready"] is True

    fake_py.parent.mkdir(parents=True, exist_ok=True)
    fake_py.write_text("stub", encoding="utf-8")
    by_id_rt = {m["model_id"]: m for m in svc_no_rt.list_models()["models"]}
    assert by_id_rt["Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice"]["runtime_ready"] is True


def test_model_bundle_download_installs_missing_and_reports_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """기본 AI 패키지 일괄 설치가 미설치 모델만 순차 다운로드하고 완료 상태를 보고하는지 검증합니다."""
    import server

    models_dir = tmp_path / "models"
    _create_fake_hf_cache(models_dir, "christopherthompson81/voxlingua107-lid-onnx", b"lid" * 32)
    downloaded: list[str] = []

    def fake_downloader(model_id: str, category: str, cache_dir: Path) -> None:
        downloaded.append(model_id)
        _create_fake_hf_cache(cache_dir, model_id, b"w" * 128)

    svc = ModelStorageService(
        AppSettings(models_cache_dir=str(models_dir)),
        downloader_fn=fake_downloader,
    )
    monkeypatch.setattr(server, "model_manager", svc)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    bad = client.post("/api/models/download-bundle", json={"bundle_id": "unknown"})
    assert bad.status_code == 400

    res = client.post("/api/models/download-bundle", json={"bundle_id": "lite"})
    assert res.status_code == 200
    assert res.json()["started"] is True

    deadline = time.monotonic() + 5.0
    listing = client.get("/api/models").json()
    while listing["bundle_state"]["state"] == "downloading" and time.monotonic() < deadline:
        time.sleep(0.05)
        listing = client.get("/api/models").json()

    assert listing["bundle_state"]["state"] == "completed"
    # voxlingua107은 이미 설치되어 있었으므로 나머지 3개만 다운로드됨
    assert len(downloaded) == 3
    assert "christopherthompson81/voxlingua107-lid-onnx" not in downloaded
    lite_bundle = next(b for b in listing["bundles"] if b["bundle_id"] == "lite")
    assert lite_bundle["all_installed"] is True
    assert lite_bundle["installed_count"] == lite_bundle["total_models"]

