"""Wheel 패키징 무결성 및 핵심 플레이어 API E2E 스모크 테스트."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from core.domain.models import MediaInfo
from core.infra.repository.session_state_repo import SqliteSessionStateRepository


ROOT_DIR = Path(__file__).resolve().parent.parent


def _remove_build_dir_if_new(existed_before: bool, path: Path) -> None:
    if not existed_before and path.exists():
        shutil.rmtree(path, ignore_errors=True)


def test_wheel_package_includes_runtime_and_serves_ui_isolated(tmp_path: Path) -> None:
    """setuptools wheel 빌드에 api·desktop_app·ui 정적 자산과 엔트리포인트가 포함되고 격리 경로에서 기동된다."""
    from setuptools import build_meta

    wheel_out = tmp_path / "wheel_out"
    unpack_dir = tmp_path / "wheel_unpack"
    wheel_out.mkdir(parents=True, exist_ok=True)
    unpack_dir.mkdir(parents=True, exist_ok=True)

    build_existed = (ROOT_DIR / "build").exists()
    egg_existed = (ROOT_DIR / "snapplayer.egg-info").exists()
    orig_cwd = os.getcwd()
    try:
        os.chdir(ROOT_DIR)
        wheel_name = build_meta.build_wheel(str(wheel_out))
    finally:
        os.chdir(orig_cwd)
        _remove_build_dir_if_new(build_existed, ROOT_DIR / "build")
        _remove_build_dir_if_new(egg_existed, ROOT_DIR / "snapplayer.egg-info")

    wheel_path = wheel_out / wheel_name
    assert wheel_path.is_file()

    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())
        zf.extractall(unpack_dir)

    required_members = {
        "cli.py",
        "config.py",
        "console_launcher.py",
        "desktop_app.py",
        "server.py",
        "api/__init__.py",
        "api/schemas.py",
        "api/routers/__init__.py",
        "api/routers/media.py",
        "api/routers/player.py",
        "api/routers/youtube_account.py",
        "core/__init__.py",
        "core/logger.py",
        "core/service/live_player_service.py",
        "core/infra/subtitle/writers.py",
        "ui/index.html",
        "ui/app.js",
        "ui/style.css",
        "ui/tokens.css",
        "ui/channel-library.css",
        "ui/modules/channel-library.js",
        "ui/vendor/hls.min.js",
    }
    missing = sorted(required_members - names)
    assert not missing, f"wheel 누락 파일: {missing}"

    dist_info_dirs = list(unpack_dir.glob("*.dist-info"))
    assert len(dist_info_dirs) == 1
    entry_points = (dist_info_dirs[0] / "entry_points.txt").read_text(encoding="utf-8")
    assert "snapplayer = cli:main" in entry_points
    assert "snapplayer-desktop = desktop_app:main" in entry_points

    probe_code = """
import os, sys
from pathlib import Path
from fastapi.testclient import TestClient

unpack = Path(sys.argv[1])
expected_data_root = Path(sys.argv[2]).resolve()
os.chdir(unpack)
sys.path.insert(0, str(unpack))

import cli, config, console_launcher, desktop_app, server, api
assert Path(server.__file__).resolve().parent == unpack.resolve()
assert server.UI_DIR.is_dir()
assert config.IS_SOURCE_CHECKOUT is False
assert config.APP_DATA_ROOT == expected_data_root
assert desktop_app.WEBVIEW_PROFILE_DIR == config.DATA_DIR / "webview_profile"

try:
    desktop_app.main(["--help"])
except SystemExit as exc:
    assert exc.code == 0

with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
    for path in ("/", "/static/app.js", "/static/tokens.css", "/static/modules/channel-library.js", "/static/channel-library.css", "/api/health"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} -> {resp.status_code}"
    health = client.get("/api/health").json()
    assert health["ok"] is True
    assert health["app"] == "snapplayer"

assert (expected_data_root / "data").is_dir()
assert not (unpack / "data").exists()
assert not (unpack / "output").exists()
"""
    local_appdata = tmp_path / "local_appdata"
    expected_data_root = local_appdata / "SnapPlayer"
    env = os.environ.copy()
    env["HF_HUB_OFFLINE"] = "1"
    env["LOCALAPPDATA"] = str(local_appdata)
    env["XDG_DATA_HOME"] = str(local_appdata)
    env.pop("SNAPPLAYER_DATA_DIR", None)
    env.pop("SUBSTREAM_DATA_DIR", None)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [sys.executable, "-c", probe_code, str(unpack_dir), str(expected_data_root)],
        cwd=str(unpack_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"


def test_resolve_app_data_root_handles_checkout_wheel_and_env_override(tmp_path: Path, monkeypatch) -> None:
    """소스 체크아웃, 일반 wheel 설치 경로, SNAPPLAYER_DATA_DIR 환경변수를 정확히 구분한다."""
    import config

    monkeypatch.delenv("SNAPPLAYER_DATA_DIR", raising=False)
    monkeypatch.delenv("SUBSTREAM_DATA_DIR", raising=False)

    assert config.resolve_app_data_root(ROOT_DIR) == ROOT_DIR.resolve()

    site_pkg = tmp_path / "site_pkg"
    site_pkg.mkdir()
    local_base = tmp_path / "local_app"
    monkeypatch.setenv("LOCALAPPDATA", str(local_base))
    monkeypatch.setenv("XDG_DATA_HOME", str(local_base))
    assert config.resolve_app_data_root(site_pkg) == (local_base / "SnapPlayer").resolve()

    explicit_dir = tmp_path / "custom_snap_data"
    monkeypatch.setenv("SNAPPLAYER_DATA_DIR", str(explicit_dir))
    assert config.resolve_app_data_root(site_pkg) == explicit_dir.resolve()


def test_core_player_subtitle_load_edit_persist_and_export_e2e(tmp_path: Path, monkeypatch) -> None:
    """로컬 파일·외부 자막 열기 -> 자막 교정 PATCH -> 세션 중지/재오픈 복원 -> SRT·SMI 내보내기 E2E 검증."""
    import server

    media_path = tmp_path / "e2e_sample.mp4"
    media_path.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")

    srt_path = tmp_path / "e2e_sample_sub.srt"
    srt_path.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHello world\n\n"
        "2\n00:00:04,000 --> 00:00:06,500\nSecond line\n",
        encoding="utf-8",
    )

    repo = SqliteSessionStateRepository(tmp_path / "e2e_session_states.db")
    monkeypatch.setattr(server.player_manager, "_state_repo", repo)
    monkeypatch.setattr(server.settings, "output_dir", tmp_path / "output")

    import time

    # ffprobe 바이너리 없이도 외부 자막 기반 세션 워커가 실제 파싱·저장을 완결하도록 메타데이터 프로브만 모의 처리
    monkeypatch.setattr(
        server.player_manager.audio_extractor,
        "probe",
        lambda path: MediaInfo(path=Path(path), duration_sec=10.0, has_audio=True, audio_codec="aac", video_codec="h264"),
    )

    with TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        # 1) 로컬 미디어 스트리밍 프리뷰 확인 및 세션 생성 (외부 자막 파일 실제 로드)
        preview_resp = client.get("/api/media/preview", params={"path": str(media_path)})
        assert preview_resp.status_code == 200
        assert preview_resp.content == media_path.read_bytes()

        create_resp = client.post(
            "/api/player/sessions",
            json={
                "video_path": str(media_path),
                "source_lang": "en",
                "target_lang": "ko",
                "translator_backend": "passthrough",
                "custom_subtitle_path": str(srt_path),
            },
        )
        assert create_resp.status_code == 200
        session_id = create_resp.json()["session_id"]

        session = server.player_manager.get_session(session_id)
        assert session is not None
        deadline = time.monotonic() + 5.0
        segs = []
        while time.monotonic() < deadline:
            segs = session.get_segments_sorted()
            if len(segs) >= 2:
                break
            time.sleep(0.05)
        assert len(segs) == 2
        assert segs[0].source_text == "Hello world"

        # 2) 인라인 자막 교정 PATCH 및 SQLite 영구 저장 확인
        patch_resp = client.patch(
            f"/api/player/sessions/{session_id}/segments",
            json={
                "edits": [{"index": 1, "translated_text": "안녕하세요 세상"}],
                "sync_sidecars": False,
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["updated_count"] == 1

        # 3) 하트비트 재생 위치 저장 후 중지 -> 재오픈 시 상태 복원 검증
        hb_resp = client.post(f"/api/player/sessions/{session_id}/heartbeat", json={"position_sec": 3.5})
        assert hb_resp.status_code == 200

        stop_resp = client.post(f"/api/player/sessions/{session_id}/stop")
        assert stop_resp.status_code == 200

        reopen_resp = client.post(
            "/api/player/sessions",
            json={
                "video_path": str(media_path),
                "source_lang": "en",
                "target_lang": "ko",
                "translator_backend": "passthrough",
                "use_saved_state": True,
            },
        )
        assert reopen_resp.status_code == 200
        reopen_body = reopen_resp.json()
        assert reopen_body["restored_from_save"] is True
        reopened_id = reopen_body["session_id"]
        reopened_sess = server.player_manager.get_session(reopened_id)
        assert reopened_sess is not None
        assert reopened_sess.get_segments_sorted()[0].translated_text == "안녕하세요 세상"

        # 4) SRT / SMI 내보내기 및 다운로드 검증
        export_resp = client.post(
            f"/api/player/sessions/{reopened_id}/export",
            json={"formats": ["srt", "smi"], "bilingual": True, "save_next_to_video": True},
        )
        assert export_resp.status_code == 200
        saved = export_resp.json()["saved"]
        assert Path(saved["srt"]).is_file()
        assert Path(saved["smi"]).is_file()
        assert "안녕하세요 세상" in Path(saved["srt"]).read_text(encoding="utf-8")
        smi_text = Path(saved["smi"]).read_text(encoding="utf-8")
        assert "<SAMI>" in smi_text and "안녕하세요 세상" in smi_text

        dl_srt = client.get(f"/api/player/sessions/{reopened_id}/download/srt", params={"bilingual": "true"})
        assert dl_srt.status_code == 200
        assert "안녕하세요 세상" in dl_srt.text

        client.post(f"/api/player/sessions/{reopened_id}/stop")
