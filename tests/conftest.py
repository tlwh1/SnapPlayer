"""Isolate application data before integration tests import the server."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


_test_app_data = TemporaryDirectory(prefix="snapplayer-pytest-", ignore_cleanup_errors=True)
os.environ["SNAPPLAYER_DATA_DIR"] = _test_app_data.name
# 빈 임시 데이터 루트에서도 로컬에 이미 캐시된 ONNX/TTS 모델을 재사용해 네트워크 다운로드 지연과 E2E 타임아웃을 방지
_repo_models_dir = Path(__file__).resolve().parent.parent / "data" / "models"
if _repo_models_dir.is_dir():
    os.environ.setdefault("MODELS_CACHE_DIR", str(_repo_models_dir))


@pytest.fixture(autouse=True)
def isolate_session_storage(monkeypatch: pytest.MonkeyPatch, tmp_path):
    monkeypatch.setenv("SESSION_STATE_DB_PATH", str(tmp_path / "session_states.db"))
