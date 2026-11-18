"""작업 상태 저장소·번역 캐시·선행 버퍼 조회 및 초기화 기능 테스트."""

from __future__ import annotations

import os
from pathlib import Path
import re
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from config import AppSettings, apply_runtime_prefs
from core.domain.models import LivePlayerOptions, SavedSessionState, SubtitleSegment
from core.infra.ffmpeg_audio import FfmpegAudioExtractor
from core.infra.media.preview_transcoder import MediaPreviewService
from core.infra.media.stream_proxy import UpstreamMediaStreamProxy
from core.infra.media.youtube_resolver import YouTubeResolver, YouTubeStreamInfo
from core.infra.repository.session_state_repo import SqliteSessionStateRepository
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import LivePlayerManager
from core.service.storage_cache_service import StorageCacheService


def _build_isolated_storage_stack(tmp_path: Path):
    settings = AppSettings(
        output_dir=tmp_path / "output",
        temp_dir=tmp_path / "tmp",
        cache_db_path=tmp_path / "translation_cache.db",
        session_state_db_path=tmp_path / "live_state.db",
        runtime_prefs_path=tmp_path / "runtime_prefs.json",
        youtube_cache_dir=tmp_path / "youtube_cache",
        models_cache_dir=tmp_path / "models",
    )
    settings.ensure_directories()

    state_repo = SqliteSessionStateRepository(settings.session_state_db_path)
    tr_cache = SqliteTranslationCache(settings.cache_db_path)
    audio_ext = FfmpegAudioExtractor()
    player_manager = LivePlayerManager(
        settings,
        audio_extractor=audio_ext,
        cache_repo=tr_cache,
        state_repo=state_repo,
    )
    proxy = UpstreamMediaStreamProxy(max_cache_bytes=16 * 1024 * 1024, block_bytes=256 * 1024)
    yt_resolver = YouTubeResolver(settings)
    preview_service = MediaPreviewService(settings.temp_dir / "preview_cache", audio_ext)
    return settings, state_repo, tr_cache, player_manager, proxy, yt_resolver, preview_service


def test_repo_and_stream_proxy_cache_stats_and_clear(tmp_path: Path):
    state_repo = SqliteSessionStateRepository(tmp_path / "state.db")
    state_repo.save(
        SavedSessionState(
            state_key="k1",
            video_path=str(tmp_path / "v1.mp4"),
            duration_sec=120.0,
            playback_sec=30.0,
            detected_language="ja",
            source_lang="ja",
            target_lang="ko",
            intervals=[(0.0, 60.0)],
            segments=[SubtitleSegment(1, 0.0, 2.0, "hello", "안녕", "ja", "ko")],
            is_completed=False,
        )
    )
    stats = state_repo.get_stats()
    assert stats["count"] == 1
    assert stats["completed_count"] == 0
    assert stats["segment_count"] == 1
    assert stats["compressed_bytes"] > 0
    assert state_repo.clear_all() == 1
    assert state_repo.get_stats()["count"] == 0

    tr_cache = SqliteTranslationCache(tmp_path / "tr.db")
    tr_cache.put("Good morning", "좋은 아침", "en", "ko", "gemma")
    assert tr_cache.get_stats()["count"] == 1
    assert tr_cache.clear_all() == 1
    assert tr_cache.get_stats()["count"] == 0

    proxy = UpstreamMediaStreamProxy(max_cache_bytes=16 * 1024 * 1024, block_bytes=256 * 1024)
    proxy._get_or_create_meta("s1", "video/mp4")
    epoch_before = proxy._cache_epoch
    proxy._put_cached_block("s1", 0, b"abc" * 1000, expected_epoch=epoch_before)
    assert proxy.get_cache_stats()["block_count"] == 1
    cleared = proxy.clear_cache()
    assert cleared["cleared_blocks"] == 1
    assert cleared["cleared_bytes"] == 3000
    assert proxy.get_cache_stats()["block_count"] == 0
    # clear 이전에 캡처된 epoch로는 늦게 도착한 블록이 다시 삽입되지 않아야 함
    proxy._put_cached_block("s1", 0, b"stale", expected_epoch=epoch_before)
    assert proxy.get_cache_stats()["block_count"] == 0


def test_storage_cache_service_scopes_and_active_protection(tmp_path: Path):
    settings, state_repo, tr_cache, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    state_repo.save(
        SavedSessionState(
            state_key="state-1",
            video_path=str(tmp_path / "sample.mp4"),
            duration_sec=90.0,
            playback_sec=15.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 90.0)],
            segments=[SubtitleSegment(1, 1.0, 3.0, "test", "테스트", "en", "ko")],
            is_completed=True,
        )
    )
    tr_cache.put("test", "테스트", "en", "ko", "m1")
    proxy._put_cached_block("yt:abc", 0, b"x" * 2048)
    yt_resolver._cache["vid1"] = YouTubeStreamInfo(
        video_id="vid1",
        webpage_url="https://www.youtube.com/watch?v=vid1",
        title="t",
        duration_sec=60.0,
        playback_url="https://example.com/v",
        audio_url="https://example.com/a",
    )
    (settings.youtube_cache_dir / "vid1.mp4").write_bytes(b"video-bytes")
    (settings.temp_dir / "preview_cache").mkdir(parents=True, exist_ok=True)
    (settings.temp_dir / "preview_cache" / "p1.mp4").write_bytes(b"preview-bytes")
    (settings.temp_dir / "orphan.wav").write_bytes(b"wav-bytes")
    (settings.temp_dir / "console_owner.json").write_text("{}", encoding="utf-8")
    active_sid_dir = settings.temp_dir / "live_activesid"
    active_sid_dir.mkdir(parents=True, exist_ok=True)
    (active_sid_dir / "chunk.wav").write_bytes(b"active")

    # 활성 세션 모의 (stop(persist=False) 호출 검증 및 live_activesid 폴더 보호 검증)
    active_session = player_manager.create_session(
        LivePlayerOptions(video_path=tmp_path / "sample.mp4"),
        auto_start=False,
    )
    active_session.session_id = "activesid"
    active_session.duration_sec = 90.0
    active_session._intervals.add(0.0, 10.0)
    with player_manager._lock:
        player_manager._sessions.clear()
        player_manager._sessions["activesid"] = active_session

    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
        active_job_ids_fn=lambda: {"activejob1"},
        busy_check_fn=lambda: True,
    )

    # 1) buffer 범위 초기화: 번역 캐시·프록시·유튜브·미리보기·유휴 tmp 비우고 작업 상태 및 활성/콘솔 파일은 유지
    res_buf = svc.clear("buffer", include_downloaded_media=True)
    assert res_buf["cleared_translation_entries"] == 1
    assert res_buf["cleared_proxy_blocks"] == 1
    assert res_buf["cleared_youtube_memory_entries"] == 1
    assert res_buf["cleared_media_files"] == 3  # p1.mp4 + orphan.wav + vid1.mp4
    assert state_repo.get_stats()["count"] == 1
    assert (settings.temp_dir / "console_owner.json").is_file()
    assert (active_sid_dir / "chunk.wav").is_file()

    # 2) state 범위 초기화: 활성 세션은 persist=False로 종료되어 재저장되지 않고 DB만 깨끗이 비워짐
    res_state = svc.clear("state")
    assert res_state["cleared_states"] == 1
    assert res_state["stopped_active_sessions"] is True
    assert active_session.stop_flag is True
    assert active_session._persistence_enabled is False
    assert state_repo.get_stats()["count"] == 0


def test_server_cache_endpoints_with_isolated_service(tmp_path: Path, monkeypatch):
    import server

    settings, state_repo, tr_cache, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    tr_cache.put("hi", "안녕", "en", "ko", "m1")
    proxy._put_cached_block("k", 0, b"123456")
    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
    )
    monkeypatch.setattr(server, "storage_cache_service", svc)

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/api/system/cache")
    assert resp.status_code == 200
    body = resp.json()
    assert body["translation_cache"]["count"] == 1
    assert body["stream_proxy"]["cached_bytes"] == 6

    bad = client.post("/api/system/cache/clear", json={"scope": "invalid"})
    assert bad.status_code == 422

    clr = client.post("/api/system/cache/clear", json={"scope": "all"})
    assert clr.status_code == 200
    clr_body = clr.json()
    assert clr_body["cleared_translation_entries"] == 1
    assert clr_body["cleared_proxy_blocks"] == 1
    assert clr_body["stats"]["stream_proxy"]["cached_bytes"] == 0


def test_settings_cache_reset_ui_wiring():
    root = Path(__file__).resolve().parent.parent
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    css = (root / "ui" / "style.css").read_text(encoding="utf-8")
    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [root / "ui" / "app.js", *sorted((root / "ui" / "modules").glob("*.js"))]
    )

    for elem_id in (
        "cacheStatsSummary",
        "refreshCacheStatsBtn",
        "youtubeCacheQuotaText",
        "youtubeCacheQuotaBar",
        "youtubeCacheLimitGb",
        "applyYoutubeCacheLimitBtn",
        "clearSavedStatesBtn",
        "clearBuffersBtn",
        "clearAllCacheBtn",
    ):
        assert f'id="{elem_id}"' in html

    assert ".settings-cache-box" in css
    assert ".settings-cache-actions" in css
    assert ".cache-quota-box" in css
    assert ".cache-quota-fill" in css
    assert "async function refreshSystemCacheStats()" in js
    assert "async function runSystemCacheClear(scope)" in js
    assert "async function applyYoutubeCacheLimit()" in js
    assert "/api/system/cache/clear" in js
    assert "/api/system/cache/config" in js
    assert re.search(r"\b(?:window\.)?(?:confirm|alert|prompt)\s*\(", js) is None


def test_youtube_disk_cache_lru_pruning_and_protected_entries(tmp_path: Path):
    settings, _, _, _, _, yt_resolver, _ = _build_isolated_storage_stack(tmp_path)
    assert settings.youtube_cache_max_mb == 1024  # 기본 1GB 제한

    cache_dir = settings.youtube_cache_dir
    now = time.time()

    # 오래된 영상 oldvid 세트 (총 3502 bytes)
    old_mp4 = cache_dir / "oldvid123.mp4"
    old_info = cache_dir / ".oldvid123.info.json"
    old_mp4.write_bytes(b"a" * 3500)
    old_info.write_text("{}", encoding="utf-8")
    os.utime(old_mp4, (now - 300, now - 300))
    os.utime(old_info, (now - 300, now - 300))

    # 보호 대상 영상 keepvid 세트 (가장 오래됐더라도 keep_video_ids로 보호되어야 함)
    keep_mp4 = cache_dir / "keepvid1.mp4"
    keep_mp4.write_bytes(b"k" * 3000)
    os.utime(keep_mp4, (now - 600, now - 600))

    # 최신 영상 newvid 세트 (총 3000 bytes)
    new_audio = cache_dir / "newvid99_audio_139.m4a"
    new_audio.write_bytes(b"n" * 3000)
    os.utime(new_audio, (now - 10, now - 10))

    # 진행 중인 임시 .part 파일 (삭제되면 안 됨)
    part_file = cache_dir / "oldvid123.part.m4a"
    part_file.write_bytes(b"p" * 2000)

    # 인메모리 캐시에 oldvid 경로 등록 후 정리 시 None으로 해제되는지 검증
    yt_resolver._cache["oldvid123"] = YouTubeStreamInfo(
        video_id="oldvid123",
        webpage_url="https://www.youtube.com/watch?v=oldvid123",
        title="old",
        duration_sec=10.0,
        playback_url="https://example.com/old",
        audio_url="https://example.com/old-a",
        local_fallback_path=old_mp4,
        info_json_path=old_info,
    )

    res = yt_resolver.prune_disk_cache(max_bytes=6500, keep_video_ids={"keepvid1"})
    assert res["pruned_files"] == 2
    assert res["freed_bytes"] == 3502
    assert not old_mp4.exists()
    assert not old_info.exists()
    assert keep_mp4.is_file()
    assert new_audio.is_file()
    assert part_file.is_file()
    assert yt_resolver._cache["oldvid123"].local_fallback_path is None
    assert yt_resolver._cache["oldvid123"].info_json_path is None

    # 0(무제한) 설정 시 추가 정리 없음
    res_unlim = yt_resolver.prune_disk_cache(max_bytes=0)
    assert res_unlim["pruned_files"] == 0


def test_runtime_prefs_persistence_and_cache_config_endpoint(tmp_path: Path, monkeypatch):
    import server

    settings, _, _, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    # 2GB 이상(예: 1.5 MiB 테스트용 최소 상한 256MB는 백엔드가 허용하는 최솟값) 검증을 위해 큰 파일 2개 작성 대신
    # 256MB 미만 오류(400), 무제한(0), 정상값(2048MB) + 영구 JSON 저장/재로드 검증
    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
    )
    monkeypatch.setattr(server, "storage_cache_service", svc)
    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))

    # 기본값 1024MB(1GB) 확인
    init_stats = client.get("/api/system/cache").json()
    assert init_stats["youtube_cache"]["limit_mb"] == 1024
    assert init_stats["youtube_cache"]["limit_bytes"] == 1024 * 1024 * 1024

    # 1~255 MB 잘못된 값 거부
    bad = client.post("/api/system/cache/config", json={"youtube_cache_max_mb": 100})
    assert bad.status_code == 400

    # 2048 MB(2 GB)로 수정 적용 + 영구 저장 파일 확인
    ok = client.post("/api/system/cache/config", json={"youtube_cache_max_mb": 2048})
    assert ok.status_code == 200
    ok_body = ok.json()
    assert ok_body["youtube_cache_max_mb"] == 2048
    assert ok_body["stats"]["youtube_cache"]["limit_mb"] == 2048

    # 새 AppSettings 인스턴스에 runtime_prefs 로드 시 2048MB가 그대로 복원되어야 함
    reloaded = AppSettings(runtime_prefs_path=settings.runtime_prefs_path)
    apply_runtime_prefs(reloaded)
    assert reloaded.youtube_cache_max_mb == 2048

    # 무제한(0) 적용 확인
    unlim = client.post("/api/system/cache/config", json={"youtube_cache_max_mb": 0})
    assert unlim.status_code == 200
    assert unlim.json()["stats"]["youtube_cache"]["limit_bytes"] == 0


def test_purge_video_files_and_slim_info_json(tmp_path: Path):
    settings, _, _, _, _, yt_resolver, _ = _build_isolated_storage_stack(tmp_path)
    cache_dir = settings.youtube_cache_dir

    mp4_stale = cache_dir / "abc123.mp4"
    mp4_keep = cache_dir / "keep99.mp4"
    m4a_audio = cache_dir / "abc123_audio_139.m4a"
    mp4_stale.write_bytes(b"v" * 2048)
    mp4_keep.write_bytes(b"k" * 1024)
    m4a_audio.write_bytes(b"a" * 512)

    res = yt_resolver.prune_disk_cache(purge_video_files=True, keep_video_ids={"keep99"})
    assert res["pruned_files"] == 1
    assert res["freed_bytes"] == 2048
    assert not mp4_stale.exists()
    assert mp4_keep.is_file()
    assert m4a_audio.is_file()

    # 100여 종 다국어 자동자막·히트맵 제거 경량화 검증
    payload = {
        "id": "abc123",
        "language": "fr",
        "formats": [{"format_id": "18", "url": "https://example.com/18"}],
        "heatmap": [{"start_time": 0, "end_time": 1, "value": 0.5}] * 100,
        "automatic_captions": {
            "fr-orig": [{"url": "https://example.com/fr-orig"}],
            "ko": [{"url": "https://example.com/ko"}],
            "en": [{"url": "https://example.com/en"}],
            **{f"lang{i}": [{"url": f"https://example.com/{i}"}] for i in range(40)},
        },
    }
    saved = yt_resolver._save_info_json("abc123", payload)
    assert saved is not None and saved.is_file()
    import json
    parsed = json.loads(saved.read_text(encoding="utf-8"))
    assert "heatmap" not in parsed
    assert set(parsed["automatic_captions"].keys()) == {"fr-orig", "ko", "en"}


def test_saved_videos_list_group_and_individual_delete_api(tmp_path: Path, monkeypatch):
    import server

    settings, state_repo, _, player_manager, proxy, yt_resolver, preview_service = (
        _build_isolated_storage_stack(tmp_path)
    )
    svc = StorageCacheService(
        settings=settings,
        player_manager=player_manager,
        stream_proxy=proxy,
        youtube_resolver=yt_resolver,
        preview_service=preview_service,
    )
    monkeypatch.setattr(server, "player_manager", player_manager)
    monkeypatch.setattr(server, "storage_cache_service", svc)

    seg1 = SubtitleSegment(
        index=1, start_sec=0.0, end_sec=2.0,
        source_text="hello", translated_text="안녕",
        source_lang="en", target_lang="ko",
    )
    # 동일 로컬 영상 2개 버전(E2B / 12B) + 유튜브 영상 1건 저장
    state_repo.save(SavedSessionState(
        state_key="k1_e2b", video_path=r"C:\Videos\movie_a.mp4",
        duration_sec=120.0, playback_sec=60.0, detected_language="en",
        source_lang="en", target_lang="ko", intervals=[(0.0, 60.0)],
        segments=[seg1], is_completed=False, media_title="Movie A",
    ))
    state_repo.save(SavedSessionState(
        state_key="k1_12b", video_path=r"C:\Videos\movie_a.mp4",
        duration_sec=120.0, playback_sec=90.0, detected_language="en",
        source_lang="en", target_lang="ko", intervals=[(0.0, 120.0)],
        segments=[seg1], is_completed=True, media_title="Movie A",
    ))
    state_repo.save(SavedSessionState(
        state_key="k2_yt", video_path="https://www.youtube.com/watch?v=vid_xyz",
        duration_sec=200.0, playback_sec=40.0, detected_language="ja",
        source_lang="ja", target_lang="ko", intervals=[(0.0, 40.0)],
        segments=[seg1], is_completed=False, media_title="YT Clip",
    ))

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    resp = client.get("/api/system/saved-videos")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert len(data["items"]) == 2
    by_path = {it["video_path"]: it for it in data["items"]}
    assert by_path[r"C:\Videos\movie_a.mp4"]["state_count"] == 2
    assert by_path[r"C:\Videos\movie_a.mp4"]["is_completed"] is True
    assert by_path["https://www.youtube.com/watch?v=vid_xyz"]["is_youtube"] is True

    # 개별 삭제 (Movie A 2개 버전 일괄 정리, YT Clip 보존)
    del_resp = client.post("/api/system/saved-videos/delete", json={"paths": [r"C:\Videos\movie_a.mp4"]})
    assert del_resp.status_code == 200
    del_body = del_resp.json()
    assert del_body["deleted_count"] == 2
    assert len(del_body["items"]) == 1
    assert del_body["items"][0]["video_path"] == "https://www.youtube.com/watch?v=vid_xyz"

    # 프론트 모달 ID/핸들러 와이어링 검증
    root = Path(__file__).resolve().parent.parent
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in [root / "ui" / "app.js", *sorted((root / "ui" / "modules").glob("*.js"))]
    )
    for elem_id in ("savedVideosModal", "savedVideosList", "savedVideosSearchInput", "savedVideosDeleteSelectedBtn", "openSavedVideosBtn"):
        assert f'id="{elem_id}"' in html
    assert "function openSavedVideosModal()" in js
    assert "/api/system/saved-videos" in js
