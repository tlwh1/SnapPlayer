"""FastAPI 웹 스튜디오 API · 적응형 정책 · GPU VRAM 생명주기 · 런타임 계측 테스트."""

from __future__ import annotations

# ══════════════════════════════════════════════════════════════════════════════
# [test_server_api.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path

from fastapi.testclient import TestClient

from server import app


client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def test_file_and_model_apis_reject_remote_or_foreign_site_requests(tmp_path):
    remote = TestClient(app, base_url="http://127.0.0.1", client=("192.168.1.20", 50000))
    assert remote.get('/api/health').status_code == 403
    assert remote.post('/api/models/delete', json={'model_id': 'owner/model'}).status_code == 403
    assert client.get('/api/health', headers={'Host': 'malicious.example'}).status_code == 403
    assert client.post('/api/models/delete', json={'model_id': 'owner/model'}, headers={'Origin': 'https://malicious.example'}).status_code == 403
    assert client.get('/api/health', headers={'Origin': 'http://127.0.0.1'}).status_code == 200
    private_file = tmp_path / '.env'
    private_file.write_text('private')
    assert client.get('/api/media/preview', params={'path': str(private_file)}).status_code == 400
    media = tmp_path / 'video.mp4'
    media.write_bytes(b'0123456789')
    response = client.get('/api/media/preview', params={'path': str(media)}, headers={'Range': 'bytes=2-5'})
    assert response.status_code == 206
    assert response.content == b'2345'


def test_console_restart_requires_owner_token_and_requests_graceful_exit(monkeypatch):
    import server
    from types import SimpleNamespace

    running_server = SimpleNamespace(should_exit=False)
    monkeypatch.setattr(server, 'ACTIVE_UVICORN_SERVER', running_server)
    monkeypatch.setenv('SUBSTREAM_RESTART_TOKEN', 'owner-secret')
    assert client.post('/api/admin/restart').status_code == 403
    response = client.post(
        '/api/admin/restart',
        headers={'X-Substream-Restart-Token': 'owner-secret'},
    )
    assert response.status_code == 202
    assert response.json() == {'ok': True, 'restarting': True}
    assert running_server.should_exit is True
    monkeypatch.delenv('SUBSTREAM_RESTART_TOKEN')
    assert client.post('/api/admin/restart').status_code == 404


def test_completed_job_retention_and_summary_replay(tmp_path, monkeypatch):
    import server
    from core.domain.models import JobStage, PipelineOptions

    jobs = {}
    monkeypatch.setattr(server, 'JOBS', jobs)
    monkeypatch.setattr(server.settings, 'retained_batch_jobs', 2)
    options = PipelineOptions(video_path=tmp_path / 'video.mp4')
    for i in range(12):
        job = server.JobState(str(i), options.video_path, options, stage=JobStage.COMPLETED)
        job.publish({'stage': 'transcribing', 'message': 'intermediate'})
        summary = {'stage': 'result_summary', 'segments': [{'source_text': 'hello'}]}
        job.publish(summary)
        job.close_subscribers()
        assert job.events_history == [summary]
        jobs[str(i)] = job
        with server.JOBS_LOCK:
            server._prune_finished_jobs_locked()
    assert list(jobs) == ['10', '11']
    subscription = jobs['11'].add_subscriber()
    assert subscription.get_nowait() == summary
    assert subscription.get_nowait() is None
    # A connected completed job and an active job must survive pruning.
    jobs['active'] = server.JobState('active', options.video_path, options)
    jobs['extra'] = server.JobState('extra', options.video_path, options, stage=JobStage.COMPLETED)
    with server.JOBS_LOCK:
        server._prune_finished_jobs_locked()
    assert '11' in jobs and 'active' in jobs and 'extra' in jobs


def test_server_lifespan_saves_sessions_and_unloads_models(monkeypatch):
    import server
    events = []
    monkeypatch.setattr(server, 'JOBS', {})
    monkeypatch.setattr(server.player_manager, 'stop_all', lambda **kw: events.append('saved') or True)
    monkeypatch.setattr(server, '_unload_all_cached_models', lambda: events.append('unloaded'))
    with TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000)) as scoped_client:
        assert scoped_client.get('/api/health').status_code == 200
    assert events == ['saved', 'unloaded']


def test_index_serves_html() -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert "SnapPlayer" in resp.text
    assert 'id="tabBatchBtn"' not in resp.text
    assert 'id="batchWorkspace"' not in resp.text
    assert 'id="liveVideoStage"' in resp.text
    assert 'id="liveEmptyState"' in resp.text
    assert 'id="liveInlineFullscreenBtn"' in resp.text
    assert 'id="liveSubtitleOverlay"' in resp.text
    assert 'id="bufferTimeline"' in resp.text
    assert 'id="tabSettingsBtn"' in resp.text
    assert 'id="settingsModal"' in resp.text
    assert 'data-settings-tab="general"' in resp.text
    assert 'data-settings-tab="dubbing"' in resp.text
    assert 'data-settings-tab="advanced"' in resp.text
    assert 'data-settings-tab="shortcuts"' in resp.text
    assert 'id="settingsPipelineStrip"' in resp.text
    assert 'id="settingsPipeAsrCard"' in resp.text
    assert 'id="settingsPipeTransCard"' in resp.text
    assert 'id="settingsPipeTtsCard"' in resp.text
    assert 'id="settingsTtsEngine"' in resp.text
    assert 'id="playerOpenMenuBtn"' in resp.text
    assert 'id="playerBrowseFolderBtn"' in resp.text
    assert 'settings-storage-grid' in resp.text
    assert 'data-sub-outline="none"' in resp.text
    assert 'data-sub-outline="strong"' in resp.text
    assert 'data-sub-size-preset="115"' in resp.text
    assert 'data-translation-profile="e2b_fast"' in resp.text
    assert 'id="playerQuickProfileBtn"' in resp.text
    assert 'id="quickPlayerSourceLang"' in resp.text
    assert 'id="playerTargetLang"' in resp.text
    assert 'id="quickTtsEnabledChk"' in resp.text
    assert 'id="quickTtsPreserveBgmChk"' in resp.text
    assert 'id="liveHudTtsPreserveBgmChk"' in resp.text
    assert 'id="settingsTtsPreserveBgmChk"' in resp.text
    assert 'data-bgm-mode="bgm_only"' in resp.text
    assert 'id="quickTtsVoiceSelect"' in resp.text
    assert 'id="quickOpenFullSettingsBtn"' in resp.text
    assert 'id="quickOpenAdvancedSettingsBtn"' in resp.text
    assert 'data-lang-profile="en"' not in resp.text
    assert 'data-batch-lang-profile="en"' not in resp.text
    assert 'data-lang-profile="ja"' not in resp.text
    assert 'data-batch-lang-profile="ja"' not in resp.text
    assert 'id="playerAutoLangPreset"' in resp.text
    assert 'id="resetPlayerSettingsBtn"' in resp.text
    assert 'id="wjavPill"' not in resp.text
    assert 'id="playerSettingSummaryBtn"' in resp.text
    assert 'id="liveStageMuteBtn"' in resp.text
    assert 'id="liveVideoContextMenu"' in resp.text
    assert 'id="livePipMenuBtn"' in resp.text
    assert 'id="liveSearchToggleBtn"' in resp.text
    assert 'id="liveSearchBar"' in resp.text
    assert 'id="liveHudCaptionGroup"' in resp.text
    assert 'id="liveHudCaptionModeBtn"' in resp.text
    assert 'id="liveHudCaptionPopover"' in resp.text
    assert 'id="liveHudTtsGroup"' in resp.text
    assert 'id="liveHudTtsPopover"' in resp.text
    viewport_block = resp.text.split('id="liveStageViewport"', 1)[1].split('id="livePlayerHud"', 1)[0]
    assert 'id="liveSubtitleOverlay"' in viewport_block
    assert 'id="liveHudCaptionPopover"' in viewport_block
    assert 'id="liveHudTtsPopover"' in viewport_block
    assert 'id="fullscreenTranscriptDock"' in viewport_block
    assert 'id="fullscreenTranscriptResizeHandle"' in viewport_block
    hud_block = resp.text.split('id="livePlayerHud"', 1)[1].split('id="playerSplitHandle"', 1)[0]
    assert 'id="liveHudSeekBar"' in hud_block
    assert 'id="bufferTimeline"' in hud_block
    assert 'id="liveWorkProgressWrap"' in hud_block
    assert 'id="liveHeaderTitle"' in hud_block
    assert 'id="liveStatusMessage"' in hud_block
    assert 'id="liveBgmStatusChip"' in hud_block
    assert 'id="liveQualityWrap"' in hud_block
    assert 'id="liveHudCaptionGroup"' in hud_block
    assert 'id="liveHudTtsGroup"' in hud_block
    assert 'id="playerBottomToolbar"' in hud_block
    row1_block = hud_block.split('id="liveStageActions"', 1)[1].split('id="playerBottomToolbar"', 1)[0]
    tts_capsule = row1_block.split('id="liveHudTtsGroup"', 1)[1].split('id="liveQualityWrap"', 1)[0]
    assert 'id="liveBgmStatusChip"' in tts_capsule
    assert 'id="liveChapterWrap"' not in row1_block
    assert 'id="fullscreenTranscriptToggleBtn"' not in row1_block
    toolbar_block = hud_block.split('id="playerBottomToolbar"', 1)[1]
    assert "cp-deck-subrow" in toolbar_block
    assert "preview-row-single" in toolbar_block
    assert 'id="liveMediaMetaBar"' in toolbar_block
    assert 'id="liveChapterWrap"' in toolbar_block
    assert 'class="study-ctrl-bar"' in toolbar_block
    assert 'class="cp-deck-panel-slot"' in toolbar_block
    assert 'id="playerTranscriptToggleBtn"' in toolbar_block
    assert 'id="fullscreenTranscriptToggleBtn"' in toolbar_block
    assert 'id="liveBgmStatusChip"' not in toolbar_block
    assert 'id="liveQualityWrap"' not in toolbar_block
    assert 'id="liveOverlayMode"' not in toolbar_block
    assert 'id="liveTtsGroup"' not in toolbar_block
    assert 'nofullscreen' not in resp.text
    assert 'id="liveBatchPill"' not in resp.text
    assert "스마트 처리 단위" not in resp.text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "no-store" in js_resp.headers.get("cache-control", "")
    assert "syncSubtitleOverlay" in js_resp.text
    assert "startLiveSession" in js_resp.text

    css_resp = client.get("/static/style.css")
    assert css_resp.status_code == 200
    assert "no-store" in css_resp.headers.get("cache-control", "")
    assert ".subtitle-overlay" in css_resp.text
    assert ".buffer-timeline" in css_resp.text

    logo_resp = client.get("/static/logo.svg")
    assert logo_resp.status_code == 200
    assert "<svg" in logo_resp.text


def test_system_status_returns_gpu_and_presets() -> None:
    resp = client.get("/api/system/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["app_version"] == app.version
    assert "gpu" in data
    assert "presets" in data
    assert "accurate_v3" in data["presets"]
    assert "english_fast" in data["presets"]
    assert "realtime_turbo" in data["presets"]
    assert "jav_noise_robust" not in data["presets"]
    recommended_keys = [k for k, v in data["presets"].items() if v.get("recommended") is True]
    assert recommended_keys == ["accurate_v3", "english_fast"]
    assert data["recommended_preset_by_lang"]["ja"] == "accurate_v3"
    assert data["recommended_preset_by_lang"]["en"] == "english_fast"
    assert data["defaults"]["asr_preset"] == "accurate_v3"
    assert data["defaults"]["translator"] == "llm_local"
    assert data["defaults"]["local_llm_model"] == "IndexTeam/Index-Translate-9B-GGUF"


def test_create_job_rejects_missing_video_file() -> None:
    resp = client.post(
        "/api/jobs",
        json={"video_path": "Z:/non_existent_video_12345.mp4"},
    )
    assert resp.status_code == 400


def test_health_and_favicon() -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    payload = health.json()
    assert payload["ok"] is True
    assert payload["app"] == "snapplayer"
    assert isinstance(payload["port"], int)

    fav = client.get("/favicon.ico")
    assert fav.status_code == 204


def test_player_session_endpoints_reject_missing_inputs() -> None:
    bad = client.post(
        "/api/player/sessions",
        json={"video_path": "Z:/non_existent_live_video_999.mp4"},
    )
    assert bad.status_code == 400

    assert client.post("/api/player/sessions/unknown_sid/seek", json={"position_sec": 10}).status_code == 404
    assert client.post("/api/player/sessions/unknown_sid/heartbeat", json={"position_sec": 10}).status_code == 404
    assert client.post("/api/player/sessions/unknown_sid/stop").status_code == 404


def test_player_recent_endpoints_and_repo(tmp_path, monkeypatch) -> None:
    import server
    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository

    repo = SqliteSessionStateRepository(tmp_path / "recent_states.db")
    monkeypatch.setattr(server.player_manager, "_state_repo", repo)

    repo.save(
        SavedSessionState(
            state_key="k_yt",
            video_path="https://www.youtube.com/watch?v=MW_OU5duS3w",
            media_title="Tester Video Title",
            duration_sec=973.0,
            playback_sec=84.2,
            detected_language="en",
            source_lang="auto",
            target_lang="ko",
            intervals=[(0.0, 120.0)],
            segments=[
                SubtitleSegment(
                    index=1,
                    start_sec=0.5,
                    end_sec=2.0,
                    source_text="hello",
                    translated_text="안녕하세요",
                )
            ],
            is_completed=False,
        )
    )
    repo.save(
        SavedSessionState(
            state_key="k_local",
            video_path=r"C:\videos\sample.mp4",
            media_title="sample.mp4",
            duration_sec=180.0,
            playback_sec=180.0,
            detected_language="ja",
            source_lang="ja",
            target_lang="ko",
            intervals=[(0.0, 180.0)],
            segments=[],
            is_completed=True,
        )
    )

    list_resp = client.get("/api/player/recent?limit=10")
    assert list_resp.status_code == 200
    items = list_resp.json()["items"]
    assert len(items) == 2
    yt_item = next(i for i in items if "youtube.com" in i["video_path"])
    assert yt_item["title"] == "Tester Video Title"
    assert yt_item["is_youtube"] is True
    assert round(yt_item["playback_sec"], 1) == 84.2
    assert yt_item["segment_count"] == 1

    del_one = client.delete(
        "/api/player/recent",
        params={"path": "https://www.youtube.com/watch?v=MW_OU5duS3w"},
    )
    assert del_one.status_code == 200
    assert del_one.json()["deleted"] == 1
    assert len(client.get("/api/player/recent").json()["items"]) == 1

    del_all = client.delete("/api/player/recent", params={"clear_all": "true"})
    assert del_all.status_code == 200
    assert del_all.json()["deleted"] == 1
    assert client.get("/api/player/recent").json()["items"] == []


def test_recent_thumbnail_survives_reopen_and_is_removed_with_history(tmp_path, monkeypatch) -> None:
    import server
    from api.routers import media
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository

    db = tmp_path / "recent.db"
    repo = SqliteSessionStateRepository(db)
    monkeypatch.setattr(server.player_manager, "_state_repo", repo)
    watch_url = "https://www.youtube.com/watch?v=MW_OU5duS3w"
    shorts_url = "https://www.youtube.com/shorts/MW_OU5duS3w"
    thumbnail_url = "/api/media/recent-thumbnail"
    image = b"\xff\xd8cached thumbnail"
    fetched = []

    large_image = b"\xff\xd8larger thumbnail"

    def fetch_thumbnail(video_id, *, preview=False):
        fetched.append((video_id, preview))
        return large_image if preview else image

    monkeypatch.setattr(media, "_fetch_recent_youtube_thumbnail", fetch_thumbnail)
    assert client.get(thumbnail_url, params={"path": watch_url}).status_code == 404
    saved = client.get(thumbnail_url, params={"path": shorts_url, "prepare": True, "uploader": "Test channel"})
    assert saved.content == image
    assert saved.headers["cache-control"] == "no-store"

    reopened = SqliteSessionStateRepository(db)
    monkeypatch.setattr(server.player_manager, "_state_repo", reopened)
    assert client.get(thumbnail_url, params={"path": watch_url, "prepare": True}).content == image
    assert fetched == [("MW_OU5duS3w", False)]
    assert client.get(thumbnail_url, params={"path": watch_url, "prepare": True, "preview": True}).content == large_image
    assert client.get(thumbnail_url, params={"path": shorts_url}).content == large_image
    assert client.get(thumbnail_url, params={"path": shorts_url, "prepare": True, "preview": True}).content == large_image
    assert fetched == [("MW_OU5duS3w", False), ("MW_OU5duS3w", True)]
    assert client.delete("/api/player/recent", params={"path": watch_url}).status_code == 200
    assert client.get(thumbnail_url, params={"path": shorts_url}).status_code == 404

    def build_while_deleted():
        reopened.delete_by_video_path(watch_url)
        return image

    assert reopened.get_recent_thumbnail(shorts_url, build_while_deleted) is None
    assert reopened.get_recent_thumbnail(watch_url) is None

    local = tmp_path / "local.mp4"
    local.touch()
    monkeypatch.setattr(media, "_capture_recent_local_thumbnail", lambda path, ffmpeg, **kwargs: image)
    assert client.get(thumbnail_url, params={"path": str(local), "prepare": True}).content == image
    assert client.delete("/api/player/recent", params={"clear_all": True}).status_code == 200
    assert client.get(thumbnail_url, params={"path": str(local)}).status_code == 404


def test_fullscreen_buttons_and_keyf_shortcut_sync() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    js = (root / "ui" / "app.js").read_text(encoding="utf-8")

    # 플레이어 HUD 전체화면 버튼이 enter/exit 아이콘 토글 요소를 갖추어야 함
    for btn_id in ('id="liveInlineFullscreenBtn"',):
        assert btn_id in html
        snippet = html.split(btn_id, 1)[1].split("</button>", 1)[0]
        assert "ico-fs-enter" in snippet
        assert "ico-fs-exit" in snippet

    # F 키(한글 IME 포함 KeyF) 및 fullscreenchange가 공용 버튼 아이콘 동기화 함수를 호출해야 함
    assert "syncFullscreenButtonIcons" in js
    assert 'code === "KeyF"' in js
    assert "webkitfullscreenchange" in js


def test_patch_player_segments_persists_speaker_and_subtitles_over_sidecar(
    tmp_path,
    monkeypatch,
) -> None:
    import server
    from config import AppSettings
    from core.domain.models import LivePlayerOptions, SubtitleSegment
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.service.live_player_service import LivePlayerSession

    video_file = tmp_path / "padfoot_clip.mp4"
    video_file.write_bytes(b"fake-video")
    ko_smi = tmp_path / "padfoot_clip.ko.smi"
    ko_smi.write_text(
        "<SAMI><BODY><SYNC Start=393000><P Class=KRCC>옛 번역</P></BODY></SAMI>",
        encoding="utf-8",
    )

    repo = SqliteSessionStateRepository(tmp_path / "states.db")
    settings = AppSettings(temp_dir=tmp_path / "tmp")
    sess = LivePlayerSession(
        session_id="sess_patch_1",
        options=LivePlayerOptions(video_path=video_file, use_saved_state=True, source_lang="en", target_lang="ko"),
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
        state_repo=repo,
    )
    sess.duration_sec = 420.0
    sess._segments = [
        SubtitleSegment(
            index=1,
            start_sec=10.0,
            end_sec=12.0,
            source_text="Harry",
            translated_text="해리",
            source_lang="en",
            target_lang="ko",
            speaker="S1",
            speaker_gender="male",
            voice_id="M3",
        ),
        SubtitleSegment(
            index=2,
            start_sec=393.0,
            end_sec=394.2,
            source_text="PADFOOT",
            translated_text="— 패드풋으로부터",
            source_lang="en",
            target_lang="ko",
            speaker="S2",
            speaker_gender="female",
            voice_id="F1",
        ),
    ]
    sess._speaker_cluster_refs = {
        "S2": [
            {
                "emb": None,
                "anchor_start": 393.0,
                "scene_windows": [[393.0, 394.2]],
                "path": str(tmp_path / "fake.wav"),
                "info": {"path": str(tmp_path / "fake.wav"), "text": "PADFOOT", "cache_key": "k:S2:c1"},
            }
        ]
    }

    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: sess if sid == "sess_patch_1" else None)
    resp = client.patch(
        "/api/player/sessions/sess_patch_1/segments",
        json={
            "edits": [
                {
                    "index": 2,
                    "speaker": "S1",
                    "speaker_gender": "male",
                    "source_text": "From Padfoot.",
                    "translated_text": "패드풋이 보냈어.",
                }
            ],
            "sync_sidecars": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["updated_count"] == 1
    assert body["segments"][0]["speaker"] == "S1"
    assert body["segments"][0]["speaker_gender"] == "male"
    assert body["segments"][0]["voice_id"] == "M3"
    assert body["segments"][0]["source_text"] == "From Padfoot."
    assert body["segments"][0]["translated_text"] == "패드풋이 보냈어."
    assert str(ko_smi) in body["synced_files"]
    assert "패드풋이 보냈어." in ko_smi.read_text(encoding="utf-8")
    # 기존 오분류 화자(S2)의 씬 클러스터 윈도우도 함께 무효화되어야 함
    assert "S2" not in sess._speaker_cluster_refs

    # 재열람 시 같은 폴더 .ko.smi 존재 여부와 무관하게 사용자 교정 상태가 우선 복원되어야 함
    reopened = LivePlayerSession(
        session_id="sess_patch_2",
        options=LivePlayerOptions(video_path=video_file, use_saved_state=True, source_lang="en", target_lang="ko"),
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
        state_repo=repo,
    )
    assert reopened.restored_from_save is True
    assert reopened._has_user_edits is True
    assert reopened._segments[1].speaker == "S1"
    assert reopened._segments[1].speaker_gender == "male"
    assert reopened._segments[1].translated_text == "패드풋이 보냈어."
    assert reopened._segments[1].source_text == "From Padfoot."


def test_speaker_donor_recovery_and_inline_toggle_ui_contract(tmp_path) -> None:
    from pathlib import Path
    from config import AppSettings
    from core.domain.models import LivePlayerOptions, SavedSessionState, SubtitleSegment
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.infra.repository.session_state_repo import (
        SqliteSessionStateRepository,
        build_live_state_key,
    )
    from core.service.live_player_service import LivePlayerSession

    video_file = tmp_path / "draco_scene.mp4"
    video_file.write_bytes(b"fake-video")
    repo = SqliteSessionStateRepository(tmp_path / "states.db")
    settings = AppSettings(temp_dir=tmp_path / "tmp")

    # 화자 분리 ON 상태로 저장된 기존 상태 (모든 대사에 화자·성별 존재)
    opts_with_spk = LivePlayerOptions(
        video_path=video_file,
        use_saved_state=True,
        source_lang="en",
        target_lang="ko",
        enable_speaker_diarization=True,
    )
    key_with_spk = build_live_state_key(opts_with_spk)
    repo.save(
        SavedSessionState(
            state_key=key_with_spk,
            video_path=str(video_file),
            duration_sec=120.0,
            playback_sec=20.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 120.0)],
            segments=[
                SubtitleSegment(
                    index=1,
                    start_sec=5.0,
                    end_sec=7.0,
                    source_text="Wait.",
                    translated_text="잠깐.",
                    speaker="S1",
                    speaker_gender="male",
                    voice_id="M3",
                ),
                SubtitleSegment(
                    index=2,
                    start_sec=8.0,
                    end_sec=9.5,
                    source_text="Come on.",
                    translated_text="어서 가자.",
                    speaker="S2",
                    speaker_gender="female",
                    voice_id="F1",
                ),
                SubtitleSegment(
                    index=3, start_sec=11.0, end_sec=13.0, source_text="Take care.",
                    translated_text="잘 지내.", speaker="S2", speaker_gender="female", voice_id="F1",
                ),
            ],
            is_completed=True,
        )
    )

    # 화자 분리 OFF 키로 사용자 자막만 먼저 교정된 상태 (화자 공백)
    opts_no_spk = LivePlayerOptions(
        video_path=video_file,
        use_saved_state=True,
        source_lang="en",
        target_lang="ko",
        enable_speaker_diarization=False,
    )
    key_no_spk = build_live_state_key(opts_no_spk)
    repo.save(
        SavedSessionState(
            state_key=key_no_spk,
            video_path=str(video_file),
            duration_sec=120.0,
            playback_sec=10.0,
            detected_language="en",
            source_lang="en",
            target_lang="ko",
            intervals=[(0.0, 120.0)],
            segments=[
                SubtitleSegment(
                    index=1,
                    start_sec=5.0,
                    end_sec=7.0,
                    source_text="Wait.",
                    translated_text="잠깐만.",
                ),
                SubtitleSegment(
                    index=2,
                    start_sec=8.0,
                    end_sec=9.5,
                    source_text="Come on.",
                    translated_text="어서 가자니까.",
                ),
                SubtitleSegment(
                    index=3, start_sec=11.0, end_sec=13.0, source_text="Take care.",
                    translated_text="몸조심해.", speaker="S3", speaker_gender="male", voice_id="M3",
                ),
            ],
            is_completed=True,
            has_user_edits=True,
        )
    )

    reopened = LivePlayerSession(
        session_id="sess_donor_heal",
        options=opts_no_spk,
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
        state_repo=repo,
    )
    assert reopened._has_user_edits is True
    assert reopened._segments[0].translated_text == "잠깐만."
    assert reopened._segments[1].translated_text == "어서 가자니까."
    assert reopened._segments[0].speaker == "S1"
    assert reopened._segments[0].speaker_gender == "male"
    assert reopened._segments[1].speaker == "S2"
    assert reopened._segments[1].speaker_gender == "female"
    assigned = reopened._segments[2]
    assert (assigned.speaker, assigned.speaker_gender, assigned.voice_id) == ("S3", "male", "M3")

    # 팝업 제거, 인라인 화자/성별 토글, 되돌리기 버튼 및 Enter/blur 커밋 확인
    root = Path(__file__).resolve().parents[1]
    html = (root / "ui" / "index.html").read_text(encoding="utf-8")
    js = (root / "ui" / "app.js").read_text(encoding="utf-8")
    assert 'id="liveSpeakerPopover"' not in html
    assert 'id="liveUndoEditBtn"' in html
    assert 'id="playerMoreMenuBtn"' in html
    more_menu = html.split('id="playerMoreMenu"', 1)[1].split('class="toolbar-end-anchor"', 1)[0]
    assert 'id="playerExportSrtBtn"' in more_menu
    assert 'id="playerReprocessBtn"' in more_menu
    assert "inlineSpeakerToggleCtrl" in js
    assert "closeAllToolbarDropdowns" in js
    assert "speakerPopoverCtrl" not in js
    assert "undoLastLiveEdit" in js
    assert "is-edit-pending" in js


def test_portable_substream_json_backup_and_restore_across_db_reset_and_move(tmp_path) -> None:
    import shutil
    from config import AppSettings
    from core.domain.models import LivePlayerOptions, SubtitleSegment
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.service.live_player_service import LivePlayerSession

    src_dir = tmp_path / "downloads_old"
    src_dir.mkdir(parents=True, exist_ok=True)
    video_old = src_dir / "harry_scene.mp4"
    video_old.write_bytes(b"fake-video-content")
    # 동일 폴더에 .ko.smi 도 함께 있는 상황 (과거에는 이 경우 화자 정보가 누락되었음)
    (src_dir / "harry_scene.ko.smi").write_text(
        "<SAMI><BODY><SYNC Start=1000><P Class=KRCC>예전 번역</P></BODY></SAMI>",
        encoding="utf-8",
    )

    repo1 = SqliteSessionStateRepository(tmp_path / "db1.sqlite")
    settings = AppSettings(temp_dir=tmp_path / "tmp")
    sess = LivePlayerSession(
        session_id="sess_bk_1",
        options=LivePlayerOptions(
            video_path=video_old,
            use_saved_state=True,
            source_lang="en",
            target_lang="ko",
            enable_speaker_diarization=True,
        ),
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
        state_repo=repo1,
    )
    sess.duration_sec = 30.0
    sess._segments = [
        SubtitleSegment(
            index=1,
            start_sec=1.0,
            end_sec=3.2,
            source_text="Wait a moment.",
            translated_text="잠시만 기다려.",
            source_lang="en",
            target_lang="ko",
            speaker="S1",
            speaker_gender="male",
            voice_id="M3",
            speech_onset_sec=1.18,
        ),
        SubtitleSegment(
            index=2,
            start_sec=4.0,
            end_sec=6.0,
            source_text="Hold on!",
            translated_text="거기 서!",
            source_lang="en",
            target_lang="ko",
            speaker="S2",
            speaker_gender="female",
            voice_id="F1",
            speech_onset_sec=4.12,
        ),
    ]
    sess._intervals.add(0.0, 30.0)
    patch_res = sess.patch_segments(
        [{"index": 2, "speaker": "S1", "speaker_gender": "male", "translated_text": "거기 멈춰!"}],
        sync_sidecars=False,
    )
    backup_file = src_dir / "harry_scene.substream.json"
    assert backup_file.is_file()
    assert patch_res["backup_file"] == str(backup_file.resolve())

    # 영상+자막+백업 파일을 완전히 다른 폴더로 이동 + 중앙 DB 완전 초기화 시뮬레이션
    dst_dir = tmp_path / "moved_archive"
    dst_dir.mkdir(parents=True, exist_ok=True)
    video_new = dst_dir / "harry_scene.mp4"
    shutil.copy2(video_old, video_new)
    shutil.copy2(src_dir / "harry_scene.ko.smi", dst_dir / "harry_scene.ko.smi")
    shutil.copy2(backup_file, dst_dir / "harry_scene.substream.json")

    repo_fresh = SqliteSessionStateRepository(tmp_path / "db_fresh.sqlite")
    restored = LivePlayerSession(
        session_id="sess_bk_2",
        options=LivePlayerOptions(
            video_path=video_new,
            use_saved_state=True,
            source_lang="en",
            target_lang="ko",
            enable_speaker_diarization=False,
        ),
        settings=settings,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
        state_repo=repo_fresh,
    )
    assert restored.restored_from_save is True
    assert restored._has_user_edits is True
    assert len(restored._segments) == 2
    assert restored._segments[0].speaker == "S1"
    assert restored._segments[0].speech_onset_sec == 1.18
    assert restored._segments[1].speaker == "S1"
    assert restored._segments[1].speaker_gender == "male"
    assert restored._segments[1].voice_id == "M3"
    assert restored._segments[1].translated_text == "거기 멈춰!"
    # 새 DB에도 자동 재등록되어야 함
    assert repo_fresh.load(restored._state_key) is not None


def test_player_path_rich_display_ui_contract() -> None:
    """상단 주소 입력창이 비편집 시 한 줄 안에서 여유 폭에 따라 타이틀 / 타이틀+주소로 반응형 표시되는지 검증."""
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    css = (ui_dir / "style.css").read_text(encoding="utf-8")
    js = (ui_dir / "app.js").read_text(encoding="utf-8")

    for elem_id in ("playerPathWrap", "playerPathDisplay", "playerPathBadge", "playerPathTitle", "playerPathSub"):
        assert f'id="{elem_id}"' in html

    assert ".player-path-wrap.has-rich-display:not(.is-editing) input[type=\"text\"]" in css
    assert ".player-path-display" in css
    assert ".player-path-title" in css
    assert ".player-path-sub" in css

    assert "function resolvePlayerPathDisplayInfo(rawPath)" in js
    assert "function syncPlayerPathDisplay()" in js
    assert "ResizeObserver" in js
    assert 'addEventListener("blur"' in js


def test_player_wide_mode_and_transcript_sidebar_ui_contract() -> None:
    """하단 공용 조작줄의 버튼으로 자막 패널을 열고 닫을 수 있는지 검증."""
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    css = (ui_dir / "style.css").read_text(encoding="utf-8")
    js = (ui_dir / "app.js").read_text(encoding="utf-8")

    for elem_id in ("playerGrid", "playerTranscriptPanel", "playerTranscriptToggleBtn"):
        assert f'id="{elem_id}"' in html
    assert 'id="liveWideModeBtn"' not in html
    assert 'id="liveFullscreenBtn"' not in html
    assert 'id="liveTranscriptCloseBtn"' not in html
    assert 'id="liveTranscriptOpenHandle"' not in html

    assert 'id="liveHudWideBtn"' not in html
    assert 'id="wideExitBtn"' not in html
    assert html.index('id="playerBottomToolbar"') < html.index('id="playerTranscriptToggleBtn"') < html.index('id="fullscreenTranscriptToggleBtn"') < html.index('id="playerSplitHandle"')
    toggle_snippet = html.split('id="playerTranscriptToggleBtn"', 1)[1].split("</button>", 1)[0]
    assert 'aria-controls="playerTranscriptPanel"' in toggle_snippet
    assert 'aria-expanded="true"' in toggle_snippet
    assert "<span>" not in toggle_snippet
    panel_slot = html.split('class="cp-deck-panel-slot"', 1)[1].split('id="playerSplitHandle"', 1)[0]
    assert 'id="playerTranscriptToggleBtn"' in panel_slot
    assert 'id="fullscreenTranscriptToggleBtn"' in panel_slot

    assert ".player-grid.is-wide-mode" in css
    assert ".player-grid.is-wide-mode > .player-transcript-panel" in css
    assert ".player-grid.is-wide-mode .live-video-stage" in css
    assert '.player-transcript-toggle[aria-expanded="true"]' in css

    assert "PLAYER_WIDE_MODE_STORAGE_KEY" in js
    assert "function setPlayerWideMode(" in js
    assert "function togglePlayerWideMode()" in js
    assert 'code === "KeyT"' in js


def test_custom_player_hud_and_fullscreen_sync_contract() -> None:
    """독자적 자체 영상 플레이어 HUD, 빈 스테이지 호버 HUD, 중복 툴바 라인 제거, 전체화면 아이콘 동기화 검증."""
    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    css = (ui_dir / "style.css").read_text(encoding="utf-8")
    js = (ui_dir / "app.js").read_text(encoding="utf-8")

    # 실시간 플레이어는 네이티브 controls 및 하단 중복 skip/view 라인 대신 자체 HUD 사용
    assert '<video id="liveVideo" preload="metadata" playsinline tabindex="0"></video>' in html
    assert "skip-btn-group" not in html
    assert "stage-view-actions" not in html
    for elem_id in (
        "livePlayerHud",
        "liveHudSeekBar",
        "liveHudPlayBtn",
        "liveHudTime",
        "liveHudCaptionBtn",
        "liveHudCaptionCloseBtn",
        "liveHudTtsCloseBtn",
        "liveTtsMixerCloseBtn",
        "liveHudSpeedBtn",
        "liveHudSpeedPopover",
        "liveHudSpeedSlider",
        "liveHudSpeedDownBtn",
        "liveHudSpeedUpBtn",
        "liveHudSpeedResetBtn",
        "liveHudSpeedCloseBtn",
        "liveVideoContextMenu",
        "livePipMenuBtn",
        "playerTranscriptToggleBtn",
        "fullscreenTranscriptToggleBtn",
        "fullscreenTranscriptDock",
        "liveStagePlayBurst",
        "liveInlineFullscreenBtn",
        "appShell",
        "wideBrandBtn",
        "lexiconModalBtn",
        "lexiconModal",
        "lexTtsTestBtn",
        "lexSaveBtn",
        "lexPreviewSubtitleOut",
        "lexPreviewTtsOut",
        "lexExportJsonBtn",
        "lexImportJsonBtn",
        "shortcutsSearchInput",
        "shortcutsSearchClearBtn",
        "shortcutsEmptyMsg",
    ):
        assert f'id="{elem_id}"' in html
    assert "modules/lexicon-modal.js" in html
    for grp in ("playback", "view", "caption", "study", "system"):
        assert f'data-shortcut-group="{grp}"' in html
    assert "휠 클릭" in html
    assert ".shortcut-filter-chip" in css
    assert ".shortcut-item kbd.is-mouse" in css

    assert ".app-shell.is-wide-mode .topbar" in css
    assert ".cp-hud" in css
    assert ".live-video-stage:fullscreen.is-empty:not(.is-fs-transcript-visible, .is-resizing-fs-transcript):hover .cp-hud" in css
    assert ".live-video-stage:fullscreen.is-fs-transcript-visible .cp-hud" in css
    assert ".cp-hud > #liveStageActions {\n  display: none" not in css.replace("\r\n", "\n")
    assert ".cp-seek-buffer-overlay" in css
    assert ".cp-tts-split .live-bgm-chip" in css
    assert ".fullscreen-transcript-resize-handle" in css
    assert "z-index: 2147483610;" in css
    assert "z-index: 2147483635;" in css
    assert "z-index: 2147483647;" in css
    assert ".buffer-panel.is-completed .live-work-head" in css
    assert "liveBufferedPill" not in html
    assert "liveWorkElapsed" not in html
    assert "GPU 음성인식" not in html
    assert "Gemma-3 번역" not in html
    assert "syncBufferHoverTooltip" in js
    assert ".is-fullscreen-active .ico-fs-enter" in css

    assert "function setupCustomPlayerHud(" in js
    assert "if (stateKey === lastFsUiKey) return;" not in js
    assert 'toggle("is-completed"' in js


def test_clipboard_paste_start_and_tts_ducking_options(monkeypatch) -> None:
    """원클릭 클립보드 붙여넣기·실행 버튼/API 및 AI 더빙 원음(0, 5, 15, 30%) 옵션을 검증."""
    import server

    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    js = (ui_dir / "app.js").read_text(encoding="utf-8")

    # 1. 스마트 통합 열기·붙여넣기 파란 버튼 & 드롭다운/JS 핸들러 계약
    assert 'id="playerSmartOpenBtn"' in html
    assert 'id="playerPastePlayBtn"' in html
    assert 'id="playerBrowseBtn"' in html
    assert 'data-smart-open-mode="smart"' in html
    assert "async function smartOpenOrPasteLiveVideo()" in js
    assert "async function pasteAndStartLiveVideo()" in js
    assert "/api/system/clipboard" in js

    # 2. 시스템 클립보드 API 로컬/원격 보안 및 반환 테스트
    monkeypatch.setattr(server, "_read_clipboard_text", lambda: "  https://www.youtube.com/watch?v=abc123xyz00  ")
    res = client.get("/api/system/clipboard")
    assert res.status_code == 200
    assert res.json() == {"ok": True, "text": "https://www.youtube.com/watch?v=abc123xyz00"}

    remote = TestClient(app, base_url="http://127.0.0.1", client=("192.168.1.20", 50000))
    assert remote.get("/api/system/clipboard").status_code == 403

    # 3. 모던 AI 더빙 듀얼 오디오 믹서 (더빙 음량 0~200% · 원음 덕킹 0~100% + 프리셋)
    assert 'id="liveTtsDucking"' not in html
    assert 'id="settingsTtsDucking"' not in html
    assert 'id="liveTtsMixerPopover"' in html
    assert 'id="liveTtsMixerBtn"' in html
    assert 'id="settingsPipeTtsCard"' in html
    for range_id, expected_max in (
        ('id="liveTtsVolumeRange"', 'max="200"'),
        ('id="settingsTtsVolumeRange"', 'max="200"'),
        ('id="liveTtsDuckingRange"', 'max="100"'),
        ('id="settingsTtsDuckingRange"', 'max="100"'),
    ):
        assert range_id in html
        range_tag = html.split(range_id, 1)[1].split(">", 1)[0]
        assert expected_max in range_tag
    for preset_key in ("dub_only", "balanced", "blend", "study"):
        assert f'data-tts-preset="{preset_key}"' in html
    assert "TTS_MIXER_PRESETS" in js
    assert "TTS_MIXER_DEFAULT_VOLUME = 1.3" in js


def test_subtitle_source_probe_upload_and_ui_contract(tmp_path: Path) -> None:
    """자막 출처 조회/파일 업로드 대체 API 및 우측 피드 UI 계약 검증."""
    video = tmp_path / "sample_show.mp4"
    video.write_bytes(b"video-bytes")
    sub = tmp_path / "sample_show.srt"
    sub.write_text("1\n00:00:01,000 --> 00:00:03,000\n테스트 자막\n", encoding="utf-8")

    probe_res = client.get(f"/api/player/subtitle-sources?video_path={video}")
    assert probe_res.status_code == 200
    pdata = probe_res.json()
    assert pdata["is_local_file"] is True
    assert any(item["filename"] == "sample_show.srt" for item in pdata["sidecars"])

    up_ok = client.post(
        "/api/player/upload-subtitle",
        files={"file": ("override.srt", b"1\n00:00:01,000 --> 00:00:02,000\nHello\n", "text/plain")},
    )
    assert up_ok.status_code == 200
    assert up_ok.json()["filename"] == "override.srt"
    assert Path(up_ok.json()["path"]).is_file()

    up_bad = client.post(
        "/api/player/upload-subtitle",
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
    )
    assert up_bad.status_code == 400

    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    js = (ui_dir / "app.js").read_text(encoding="utf-8")
    for elem_id in (
        'id="liveSourceSwitchBtn"',
        'id="liveSourcePopover"',
        'id="liveRevertSourceBtn"',
        'id="liveSubDropOverlay"',
        'id="liveCustomSubFileInput"',
    ):
        assert elem_id in html
    assert "async function replaceLiveSubtitleWithFile(" in js
    assert "sourceOverride" in js


def test_clipboard_copy_link_api_and_ui_contract(monkeypatch) -> None:
    """로드된 유튜브 링크·경로 복사 버튼, 타임스탬프 링크 조합, POST 클립보드 폴백 계약을 검증."""
    import server

    written: list[str] = []
    monkeypatch.setattr(server, "_write_clipboard_text", lambda txt: (written.append(txt), True)[1])

    res = client.post("/api/system/clipboard", json={"text": "https://www.youtube.com/watch?v=abc123xyz00&t=78s"})
    assert res.status_code == 200
    assert res.json() == {"ok": True}
    assert written == ["https://www.youtube.com/watch?v=abc123xyz00&t=78s"]

    bad_res = client.post("/api/system/clipboard", json={"text": ""})
    assert bad_res.status_code == 422

    remote = TestClient(app, base_url="http://127.0.0.1", client=("192.168.1.20", 50000))
    assert remote.post("/api/system/clipboard", json={"text": "https://www.youtube.com/watch?v=abc123xyz00"}).status_code == 403

    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    css = (ui_dir / "style.css").read_text(encoding="utf-8")
    core_js = (ui_dir / "modules" / "core-state.js").read_text(encoding="utf-8")
    app_js = (ui_dir / "app.js").read_text(encoding="utf-8")

    assert 'id="playerCopyPathBtn"' in html
    assert ".path-copy-btn" in css
    assert ".recent-item-copy" in css
    assert "async function copyTextToClipboard(text)" in core_js
    assert "function buildShareableMediaLink(" in core_js
    assert "async function copyMediaLinkWithFeedback(" in app_js
    assert "recent-item-copy" in app_js


def test_quality_gate_and_auto_glossary_api_and_ui_contract(tmp_path, monkeypatch) -> None:
    """auto_glossary 및 selective_reflection API 스키마/옵션 전달과 UI 계약을 검증."""
    import api.routers.jobs as jobs_router
    import api.routers.player as player_router
    from types import SimpleNamespace
    from api.schemas import CreateJobRequest, CreatePlayerSessionRequest

    media = tmp_path / "demo.mp4"
    media.write_bytes(b"0123")

    captured_player_opts = []

    class DummySession:
        def __init__(self, opts):
            self.session_id = "sess_qgate"
            self.restored_from_save = False
            self.subtitle_source_kind = "asr"
            self.subtitle_source_label = "AI 음성인식"
            self.playback_sec = 0.0
            self.status = SimpleNamespace(value="loading")
            self.saved_compressed_bytes = 0
            self.duration_sec = 60.0
            self.options = opts

        def get_auto_glossary_state(self):
            return {
                "auto_glossary_text": "RapidMask=래피드 마스크",
                "auto_glossary_hotwords": "RapidMask",
                "auto_glossary_count": 1,
            }

    import server

    monkeypatch.setattr(
        server,
        "_resolve_media_input",
        lambda *_a, **_kw: SimpleNamespace(
            video_path=media,
            source_url=None,
            media_key="k1",
            media_title="Demo",
            media_context="Demo",
            media_duration_sec=60.0,
            audio_source_url=None,
            asr_hotwords="",
            is_live=False,
            audio_source_resolver=None,
            chunk_audio_extractor=None,
            subtitle_extractor=None,
        ),
    )

    monkeypatch.setattr(
        server.player_manager,
        "create_session",
        lambda opts: (captured_player_opts.append(opts), DummySession(opts))[1],
    )

    req_player = CreatePlayerSessionRequest(
        video_path=str(media),
        auto_glossary=False,
        selective_reflection=False,
    )
    assert req_player.auto_glossary is False
    assert req_player.selective_reflection is False

    res = client.post(
        "/api/player/sessions",
        json={
            "video_path": str(media),
            "auto_glossary": True,
            "selective_reflection": False,
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["auto_glossary"] is True
    assert body["selective_reflection"] is False
    assert body["auto_glossary_count"] == 1
    assert captured_player_opts[-1].auto_glossary is True
    assert captured_player_opts[-1].selective_reflection is False

    job_req = CreateJobRequest(
        video_path=str(media),
        auto_glossary=False,
        selective_reflection=True,
    )
    job, _ = jobs_router._create_registered_job(job_req)
    assert job.options.auto_glossary is False
    assert job.options.selective_reflection is True
    with server.JOBS_LOCK:
        server.JOBS.pop(job.job_id, None)

    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    app_js = (ui_dir / "app.js").read_text(encoding="utf-8")
    batch_js = (ui_dir / "modules" / "batch-studio.js").read_text(encoding="utf-8")
    for elem_id in (
        'id="playerSelectiveReflection"',
        'id="playerAutoGlossary"',
        'id="playerApplyAutoGlossaryBtn"',
        'id="reprocessSelectiveReflection"',
        'id="reprocessAutoGlossary"',
        'id="reprocessSourceMode"',
        'id="reprocessHardsubBand"',
        'id="reprocessTtsEnabled"',
        'id="reprocessPreserveBgm"',
        'id="reprocessRefreshSummary"',
    ):
        assert elem_id in html
    assert 'id="playerStartBtn" type="button" class="btn btn-primary btn-sm hidden"' in html
    assert "reprocessPreserveBgm" in app_js
    assert "livePendingRefreshSummary" in app_js
    assert "auto_glossary_ready" in app_js
    assert "selective_reflection:" in app_js
    assert "selective_reflection:" in batch_js
    assert "auto_glossary:" in batch_js


def test_dubbing_optimization_defaults_true_and_ui_options_removed(tmp_path, monkeypatch) -> None:
    from config import AppSettings
    from core.domain.models import LivePlayerOptions
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.service.live_player_service import LivePlayerSession
    import server

    defaults = AppSettings(_env_file=None)
    assert defaults.enable_adaptive_degradation is True
    assert defaults.enable_closed_loop_dubbing is True
    assert defaults.enable_isochronous_dubbing is True

    ui_dir = Path(__file__).resolve().parent.parent / "ui"
    html = (ui_dir / "index.html").read_text(encoding="utf-8")
    # 3종 최적화는 상시 활성화되고 UI 체크박스는 제거됨(진단 영역만 유지)
    for removed_id in (
        "settingsOptAdaptiveDegradation",
        "settingsOptClosedLoopDubbing",
        "settingsOptIsochronousDubbing",
        "settingsOptClosedLoopNotice",
    ):
        assert f'id="{removed_id}"' not in html
    assert 'id="settingsDevDiagnosticsDetails"' in html

    video_file = tmp_path / "opt_toggle.mp4"
    video_file.write_bytes(b"00")
    sess = LivePlayerSession(
        session_id="sess_opt_1",
        options=LivePlayerOptions(video_path=video_file, media_duration_sec=120.0),
        settings=defaults,
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
    )
    gen_init = sess.generation_id
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: sess if sid == "sess_opt_1" else None)

    resp = client.post(
        "/api/player/sessions/sess_opt_1/dubbing-options",
        json={"enable_closed_loop_dubbing": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["changed"] is True
    tel = body["telemetry"]
    assert tel["adaptive_enabled"] is True
    assert tel["closed_loop_dubbing"] is False
    assert tel["isochronous_dubbing"] is True
    assert tel["generation_id"] == gen_init + 1

    # 나머지 2종도 독립 토글 API 하위 호환 확인
    resp2 = client.post(
        "/api/player/sessions/sess_opt_1/dubbing-options",
        json={"enable_adaptive_degradation": False, "enable_closed_loop_dubbing": True, "enable_isochronous_dubbing": False},
    )
    assert resp2.status_code == 200
    tel2 = resp2.json()["telemetry"]
    assert tel2["adaptive_enabled"] is False
    assert tel2["closed_loop_dubbing"] is True
    assert tel2["isochronous_dubbing"] is False
    assert tel2["generation_id"] == gen_init + 2


def test_player_audio_mode_update_and_saved_state_roundtrip(tmp_path, monkeypatch) -> None:
    from config import AppSettings
    from core.domain.models import LivePlayerOptions, SavedSessionState, SubtitleSegment
    from core.infra.ffmpeg_audio import FfmpegAudioExtractor
    from core.infra.repository.session_state_repo import SqliteSessionStateRepository
    from core.service.live_player_service import LivePlayerSession
    import server

    repo = SqliteSessionStateRepository(tmp_path / "states.db")
    saved = SavedSessionState(
        state_key="yt_audio_mode_k1",
        video_path="https://www.youtube.com/watch?v=dubTrack11",
        duration_sec=90.0,
        playback_sec=12.5,
        detected_language="en",
        source_lang="en",
        target_lang="ko",
        intervals=[(0.0, 90.0)],
        segments=[SubtitleSegment(index=1, start_sec=0.0, end_sec=3.0, source_text="Hello", translated_text="안녕하세요")],
        is_completed=True,
        audio_mode="yt_dub:ko",
    )
    repo.save(saved)
    loaded = repo.load("yt_audio_mode_k1")
    assert loaded is not None
    assert loaded.audio_mode == "yt_dub:ko"

    video_file = tmp_path / "audio_mode.mp4"
    video_file.write_bytes(b"00")
    sess = LivePlayerSession(
        session_id="sess_am_1",
        options=LivePlayerOptions(video_path=video_file, media_duration_sec=90.0, audio_mode="yt_dub:ko"),
        settings=AppSettings(_env_file=None),
        audio_extractor=FfmpegAudioExtractor("ffmpeg", "ffprobe"),
        asr_registry=None,
        translator_registry=None,
        cache_repo=None,
    )
    assert sess.audio_mode == "yt_dub:ko"
    monkeypatch.setattr(server.player_manager, "get_session", lambda sid: sess if sid == "sess_am_1" else None)

    resp = client.post("/api/player/sessions/sess_am_1/audio-mode", json={"audio_mode": ""})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["audio_mode"] == ""
    assert body["changed"] is True
    assert sess.audio_mode == ""


# ══════════════════════════════════════════════════════════════════════════════
# [test_adaptive_policy.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
from typing import Any

from config import AppSettings
from core.domain.adaptive_policy import (
    LIFECYCLE_PAUSED,
    LIFECYCLE_PLAYING,
    LIFECYCLE_SEEKING,
    LIFECYCLE_STARTUP,
    STATE_CAUTION,
    STATE_CRITICAL,
    STATE_EMERGENCY,
    STATE_NORMAL,
    AdaptiveDegradationController,
    AdaptiveThresholds,
)
from core.domain.models import AsrSegment, LivePlayerOptions
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.service.live_player_service import LivePlayerSession
from core.service.translation_helper import translate_chunk_with_cache


def test_adaptive_controller_hysteresis_emergency_and_stepwise_recovery() -> None:
    th = AdaptiveThresholds(
        caution_buffer_sec=16.0,
        caution_t_empty_sec=60.0,
        critical_buffer_sec=8.0,
        critical_t_empty_sec=30.0,
        emergency_buffer_sec=3.0,
        emergency_t_empty_sec=10.0,
        recovery_buffer_margin_sec=4.0,
        recovery_t_empty_margin_sec=15.0,
        degrade_consecutive_hits=3,
        min_hold_sec=5.0,
        recovery_stable_sec=10.0,
    )
    ctrl = AdaptiveDegradationController(th)

    # 1) 초기 샘플: NORMAL
    d0 = ctrl.evaluate(25.0, 120.0, 100.0, generation_id=1)
    assert d0.state == STATE_NORMAL
    assert d0.defer_low_risk_reflection is False

    # 2) T_empty 기반 위험 1·2회차에는 아직 NORMAL 유지 (3회 연속 + min_hold 필요)
    assert ctrl.evaluate(12.0, 40.0, 102.0, generation_id=1).state == STATE_NORMAL
    assert ctrl.evaluate(12.0, 40.0, 104.0, generation_id=1).state == STATE_NORMAL
    # 3회 연속 + min_hold(5초) 경과 시 CAUTION 강등
    d_caut = ctrl.evaluate(12.0, 40.0, 106.0, generation_id=1)
    assert d_caut.state == STATE_CAUTION
    assert d_caut.defer_low_risk_reflection is True
    assert d_caut.defer_background_enrichment is True
    assert d_caut.emergency_essential_only is False

    # 3) EMERGENCY는 min_hold/3회 대기 없이 즉시 강등
    d_emg = ctrl.evaluate(2.5, 8.0, 107.0, generation_id=1)
    assert d_emg.state == STATE_EMERGENCY
    assert d_emg.emergency_essential_only is True

    # 4) 일시정지/만충 idle은 상태를 흔들지 않음
    assert ctrl.evaluate(2.0, 5.0, 108.0, generation_id=1, paused=True).state == STATE_EMERGENCY
    assert ctrl.evaluate(30.0, None, 109.0, generation_id=1, buffer_full=True).state == STATE_EMERGENCY

    # 5) 복구 마진(+4s / +15s) 미달(B=5.0)로는 복구 시작 안 됨
    assert ctrl.evaluate(5.0, 20.0, 115.0, generation_id=1).state == STATE_EMERGENCY
    # B >= 7.0, T_empty >= 25.0 충족해도 10초 안정화 전에는 EMERGENCY 유지
    assert ctrl.evaluate(25.0, 120.0, 116.0, generation_id=1).state == STATE_EMERGENCY
    assert ctrl.evaluate(25.0, 120.0, 125.0, generation_id=1).state == STATE_EMERGENCY
    # 10초 연속 안정 충족 시 한 단계씩(EMERGENCY -> CRITICAL) 복구
    assert ctrl.evaluate(25.0, 120.0, 126.5, generation_id=1).state == STATE_CRITICAL
    # 다시 10초 안정 후 CAUTION으로 한 단계 복구
    assert ctrl.evaluate(25.0, 120.0, 127.0, generation_id=1).state == STATE_CRITICAL
    assert ctrl.evaluate(25.0, 120.0, 137.5, generation_id=1).state == STATE_CAUTION
    # 다시 10초 안정 후 NORMAL 복귀
    assert ctrl.evaluate(25.0, 120.0, 138.0, generation_id=1).state == STATE_CAUTION
    assert ctrl.evaluate(25.0, 120.0, 148.5, generation_id=1).state == STATE_NORMAL

    # 6) generation_id 변경(Seek) 시 즉시 NORMAL 초기화
    ctrl.evaluate(2.0, 5.0, 150.0, generation_id=1)
    assert ctrl.state == STATE_EMERGENCY
    assert ctrl.evaluate(25.0, 100.0, 151.0, generation_id=2).state == STATE_NORMAL


def test_defer_low_risk_reflection_keeps_mandatory_checks(tmp_path: Path) -> None:
    calls: list[str] = []

    class Translator:
        def translate_batch(self, texts: list[str], **_kwargs: Any) -> list[str]:
            out = []
            for t in texts:
                if "minutes" in t:
                    out.append("20분 기다려 줘.")  # quantity_mismatch (필수)
                elif "not" in t:
                    out.append("그것은 사실이야.")  # missing_negation (필수)
                else:
                    out.append("당신이 그것을 보게 될 것입니다.")  # stiff_calque (저위험)
            return out

        def refine_batch(self, texts: list[str], drafts: list[str], **_kwargs: Any) -> list[str]:
            calls.extend(texts)
            return [
                "30분 기다려 줘." if "minutes" in t else "그것은 사실이 아니야."
                for t in texts
            ]

    segs = [
        AsrSegment(1, 0.0, 2.0, "Wait thirty minutes.", language="en"),
        AsrSegment(2, 2.0, 4.0, "I am sure this is not going to work.", language="en"),
        AsrSegment(3, 4.0, 6.0, "You will see it soon.", language="en"),
    ]
    res = translate_chunk_with_cache(
        segs,
        Translator(),  # type: ignore[arg-type]
        SqliteTranslationCache(tmp_path / "adaptive.db"),
        source_lang="en",
        target_lang="ko",
        model_cache_key="adaptive-test",
        use_cache=False,
        reflection_pass=False,
        selective_reflection=True,
        defer_low_risk_reflection=True,
        context_before=[],
    )
    assert set(calls) == {"Wait thirty minutes.", "I am sure this is not going to work."}
    assert "You will see it soon." not in calls
    assert "30분" in res[0].translated_text
    assert "아니야" in res[1].translated_text


def test_live_session_adaptive_feature_flag_and_heartbeat_transitions(tmp_path: Path) -> None:
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"00")

    class _NoopExtractor:
        def get_media_duration(self, _p: Path) -> float:
            return 120.0

        def extract_pcm16_wav(self, *_args: Any, **_kwargs: Any) -> Path:
            raise AssertionError("not called")

    class _NoopCache:
        def get(self, *_a: Any, **_kw: Any) -> None:
            return None

        def put(self, *_a: Any, **_kw: Any) -> None:
            return None

    # 1) 기본값(True)에서는 상시 활성화, 명시적 False 지정 시에만 비활성
    assert AppSettings(_env_file=None).enable_adaptive_degradation is True
    sess_off = LivePlayerSession(
        session_id="adaptive_off",
        options=LivePlayerOptions(
            video_path=video,
            media_duration_sec=120.0,
            enable_adaptive_degradation=False,
        ),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    hb_off = sess_off.heartbeat(10.0, paused=False, tts_active=True, tts_buffer_sec=1.5, tts_production_rate=0.2)
    assert hb_off["telemetry"]["adaptive_enabled"] is False
    assert hb_off["telemetry"]["adaptive_state"] == STATE_NORMAL

    # 2) 세션 기본 활성 시 TTS 버퍼 위급(B=1.5s)에 즉시 EMERGENCY 진입 후 Seek 시 복귀
    sess_on = LivePlayerSession(
        session_id="adaptive_on",
        options=LivePlayerOptions(
            video_path=video,
            media_duration_sec=120.0,
        ),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    with sess_on._cond:
        sess_on._intervals.add(0.0, 25.0)
    hb_on = sess_on.heartbeat(10.0, paused=False, tts_active=True, tts_buffer_sec=1.5, tts_production_rate=0.2)
    assert hb_on["telemetry"]["adaptive_enabled"] is True
    assert hb_on["telemetry"]["adaptive_state"] == STATE_EMERGENCY
    seek_res = sess_on.seek(60.0)
    assert seek_res["telemetry"]["adaptive_state"] == STATE_NORMAL


def test_p31b_startup_seeking_paused_lifecycle_separation(tmp_path: Path) -> None:
    ctrl = AdaptiveDegradationController()
    # 1) STARTUP에서는 B=0.0s여도 EMERGENCY로 강등하지 않고 startup_fast_path 반환
    d_startup = ctrl.evaluate(0.0, 0.0, 10.0, generation_id=1, lifecycle=LIFECYCLE_STARTUP)
    assert d_startup.state == STATE_NORMAL
    assert d_startup.lifecycle == LIFECYCLE_STARTUP
    assert d_startup.startup_fast_path is True
    assert d_startup.reason == "startup_fast_path"
    assert d_startup.prioritize_near_playback is True
    assert d_startup.defer_low_risk_reflection is True
    assert d_startup.emergency_essential_only is False

    # 2) SEEKING에서도 B=0.0s만으로 EMERGENCY 진입하지 않음
    d_seek = ctrl.evaluate(0.0, 0.0, 12.0, generation_id=2, lifecycle=LIFECYCLE_SEEKING)
    assert d_seek.state == STATE_NORMAL
    assert d_seek.lifecycle == LIFECYCLE_SEEKING
    assert d_seek.reason == "seeking_fast_path"
    assert d_seek.emergency_essential_only is False

    # 3) 실제 PLAYING 중 B=0.0s 버퍼 고갈만 EMERGENCY 진입 허용
    d_play_emg = ctrl.evaluate(0.0, 0.0, 14.0, generation_id=2, lifecycle=LIFECYCLE_PLAYING)
    assert d_play_emg.state == STATE_EMERGENCY
    assert d_play_emg.lifecycle == LIFECYCLE_PLAYING
    assert d_play_emg.emergency_essential_only is True

    # 4) PAUSED 상태 전환 시 상태 고착/오작동 방지
    d_paused = ctrl.evaluate(0.0, 0.0, 15.0, generation_id=2, paused=True, lifecycle=LIFECYCLE_PLAYING)
    assert d_paused.lifecycle == LIFECYCLE_PAUSED
    assert d_paused.reason == "paused"

    # 5) LivePlayerSession 단위 검증: 첫 자막 도착 전 position=0.0 heartbeat는 STARTUP 유지
    video = tmp_path / "sample2.mp4"
    video.write_bytes(b"00")

    class _NoopExtractor:
        def get_media_duration(self, _p: Path) -> float:
            return 120.0

    class _NoopCache:
        def get(self, *_a: Any, **_kw: Any) -> None:
            return None

        def put(self, *_a: Any, **_kw: Any) -> None:
            return None

    sess = LivePlayerSession(
        session_id="startup_sep",
        options=LivePlayerOptions(video_path=video, media_duration_sec=120.0, enable_adaptive_degradation=True),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    hb_start = sess.heartbeat(0.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_start["telemetry"]["lifecycle"] == LIFECYCLE_STARTUP
    assert hb_start["telemetry"]["adaptive_state"] == STATE_NORMAL
    assert hb_start["telemetry"]["startup_fast_path"] is True
    assert hb_start["telemetry"]["deferred_low_risk_reflection_count"] == 0

    # 6) 재생 진행(position > 0.5) 또는 STARTUP 장기 대기(25s 초과) 시 startup_fast_path 고착 방지
    hb_prog = sess.heartbeat(1.2, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_prog["telemetry"]["lifecycle"] == LIFECYCLE_PLAYING
    assert hb_prog["telemetry"]["startup_fast_path"] is False

    sess.options.playback_handoff = True
    hb_handoff = sess.heartbeat(60.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_handoff["telemetry"]["lifecycle"] == LIFECYCLE_STARTUP
    assert hb_handoff["telemetry"]["startup_fast_path"] is True

    sess_stall = LivePlayerSession(
        session_id="startup_timeout",
        options=LivePlayerOptions(video_path=video, media_duration_sec=120.0, enable_adaptive_degradation=True),
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    sess_stall.heartbeat(0.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    sess_stall._startup_entered_mono = 1.0  # type: ignore[attr-defined]
    hb_after_25s = sess_stall.heartbeat(0.0, paused=False, tts_active=True, tts_buffer_sec=0.0, tts_production_rate=None)
    assert hb_after_25s["telemetry"]["lifecycle"] == LIFECYCLE_PLAYING
    assert hb_after_25s["telemetry"]["startup_fast_path"] is False


# ══════════════════════════════════════════════════════════════════════════════
# [test_phase3_gpu_lifecycle.py]
# ══════════════════════════════════════════════════════════════════════════════

from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from config import AppSettings
from core.domain.interfaces import AsrEngineInterface, AudioExtractorInterface, TranslatorInterface
from core.domain.models import AsrSegment, LivePlayerOptions, MediaInfo
from core.infra.asr.registry import AsrEngineRegistry
from core.infra.repository.sqlite_cache import SqliteTranslationCache
from core.infra.translation.registry import TranslatorRegistry
from core.infra.translation.scheduling import ScheduledTranslator, TranslationScheduler
from core.service.gpu_idle_reclaimer import GpuIdleReclaimer
from core.service.live_player_service import LivePlayerSession


class _FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = float(initial)

    def __call__(self) -> float:
        return self.now

    def advance(self, delta: float) -> float:
        self.now += float(delta)
        return self.now


class _DummySched:
    def __init__(self, *, active: bool = False, waiting: int = 0, last_activity_at: float = 1000.0) -> None:
        self._active = active
        self._waiting = waiting
        self._last = last_activity_at

    def snapshot(self) -> dict:
        return {
            "active": self._active,
            "waiting": self._waiting,
            "last_activity_at": self._last,
        }


class _DummyTranslator:
    def __init__(self, scheduler, *, model_name: str = "IndexTeam/Index-Translate-9B-GGUF", group_size: int = 4, parallel_groups: int = 6) -> None:
        self.scheduler = scheduler
        self._model_name = model_name
        self._group_size = group_size
        self._parallel_groups = parallel_groups
        self.is_loaded = True
        self.unload_calls = 0

    def unload(self) -> None:
        self.unload_calls += 1
        self.is_loaded = False


def test_gpu_idle_reclaimer_evicts_aux_then_primary_after_ttl() -> None:
    clock = _FakeClock(1000.0)
    main_sched = _DummySched(last_activity_at=1000.0)
    sidecar_sched = _DummySched(last_activity_at=1000.0)
    main_tr = _DummyTranslator(main_sched)
    sidecar_tr = _DummyTranslator(
        sidecar_sched,
        model_name="unsloth/Qwen3-4B-Instruct-2507-GGUF",
        group_size=1,
        parallel_groups=1,
    )
    tr_registry = SimpleNamespace(
        scheduler=main_sched,
        _sidecar_scheduler=sidecar_sched,
        get_loaded_instances=lambda: [main_tr, sidecar_tr],
    )

    class _FakeAsr:
        def __init__(self, engine_id: str, has_model: bool = True) -> None:
            self.engine_id = engine_id
            self._model = object() if has_model else None
            self.unload_calls = 0

        def unload(self) -> None:
            self.unload_calls += 1
            self._model = None

    cuda_asr = _FakeAsr("faster_whisper", has_model=True)
    parakeet_asr = _FakeAsr("parakeet_onnx", has_model=True)
    asr_registry = SimpleNamespace(get_loaded_instances=lambda: [cuda_asr, parakeet_asr])

    class _FakeVocalReg:
        def __init__(self) -> None:
            self.loaded = True
            self.unload_calls = 0

        def has_loaded_models(self) -> bool:
            return self.loaded

        def unload_all(self) -> None:
            self.unload_calls += 1
            self.loaded = False

    vocal_reg = _FakeVocalReg()
    vocal_svc = SimpleNamespace(
        has_active_jobs=lambda: False,
        last_activity_monotonic=lambda: 1000.0,
    )

    class _FakeTtsReg:
        def __init__(self) -> None:
            self.loaded = True
            self.unload_calls = 0

        def has_gpu_loaded(self) -> bool:
            return self.loaded

        def unload_gpu(self) -> None:
            self.unload_calls += 1
            self.loaded = False

    tts_reg = _FakeTtsReg()
    tts_svc = SimpleNamespace(
        has_active_gpu_work=lambda: False,
        last_gpu_activity_monotonic=lambda: 1000.0,
    )
    player_mgr = SimpleNamespace(
        should_keep_gpu_warm=lambda: False,
        last_activity_monotonic=lambda: 1000.0,
    )

    reclaimer = GpuIdleReclaimer(
        translator_registry=tr_registry,
        asr_registry=asr_registry,
        tts_registry=tts_reg,
        tts_service=tts_svc,
        vocal_separator_registry=vocal_reg,
        vocal_separation_service=vocal_svc,
        player_manager=player_mgr,
        busy_check=lambda: False,
        primary_ttl_sec=180.0,
        aux_ttl_sec=60.0,
        clock=clock,
    )

    with patch("core.service.gpu_idle_reclaimer.release_cuda_memory") as rel_mock:
        assert reclaimer.sweep_once() == []
        assert rel_mock.call_count == 0

        clock.advance(65.0)
        reclaimed_aux = reclaimer.sweep_once()
        assert set(reclaimed_aux) == {"vocal_separator", "sidecar"}
        assert vocal_reg.unload_calls == 1
        assert sidecar_tr.unload_calls == 1
        assert main_tr.unload_calls == 0
        assert cuda_asr.unload_calls == 0
        assert tts_reg.unload_calls == 0
        assert rel_mock.call_count == 1

        clock.advance(120.0)
        reclaimed_pri = reclaimer.sweep_once()
        assert set(reclaimed_pri) == {"translator", "asr", "tts_gpu"}
        assert main_tr.unload_calls == 1
        assert cuda_asr.unload_calls == 1
        assert parakeet_asr.unload_calls == 0  # ONNX CPU 모델은 건드리지 않음
        assert tts_reg.unload_calls == 1
        assert rel_mock.call_count == 2

        # 모두 해제된 뒤 추가 sweep은 GPU 해제 호출을 반복하지 않아야 함
        assert reclaimer.sweep_once() == []
        assert rel_mock.call_count == 2


def test_gpu_idle_reclaimer_respects_active_locks_and_zero_ttl() -> None:
    clock = _FakeClock(2000.0)
    main_sched = _DummySched(last_activity_at=1000.0)
    sidecar_sched = _DummySched(last_activity_at=1000.0)
    main_tr = _DummyTranslator(main_sched)
    tr_registry = SimpleNamespace(
        scheduler=main_sched,
        _sidecar_scheduler=sidecar_sched,
        get_loaded_instances=lambda: [main_tr],
    )
    tts_reg = SimpleNamespace(has_gpu_loaded=lambda: True, unload_gpu=lambda: None)
    tts_svc = SimpleNamespace(has_active_gpu_work=lambda: True, last_gpu_activity_monotonic=lambda: 1000.0)
    reclaimer_busy = GpuIdleReclaimer(
        translator_registry=tr_registry,
        asr_registry=SimpleNamespace(get_loaded_instances=lambda: []),
        tts_registry=tts_reg,
        tts_service=tts_svc,
        player_manager=SimpleNamespace(should_keep_gpu_warm=lambda: True, last_activity_monotonic=lambda: 1000.0),
        busy_check=lambda: True,
        primary_ttl_sec=60.0,
        aux_ttl_sec=30.0,
        clock=clock,
    )
    assert reclaimer_busy.sweep_once() == []
    assert main_tr.unload_calls == 0

    reclaimer_disabled = GpuIdleReclaimer(
        translator_registry=tr_registry,
        asr_registry=SimpleNamespace(get_loaded_instances=lambda: []),
        busy_check=lambda: False,
        primary_ttl_sec=0.0,
        aux_ttl_sec=0.0,
        clock=clock,
    )
    assert reclaimer_disabled.sweep_once() == []
    assert main_tr.unload_calls == 0


def test_translation_scheduler_records_last_activity_at() -> None:
    sched = TranslationScheduler()
    t0 = sched.snapshot()["last_activity_at"]
    time.sleep(0.01)
    with sched.acquire():
        assert sched.snapshot()["active"] is True
    t1 = sched.snapshot()["last_activity_at"]
    assert t1 >= t0
    assert sched.snapshot()["active"] is False


def _run_lazy_warmup_probe(
    tmp_path: Path,
    *,
    source_lang: str,
    target_lang: str,
    detected_lang: str,
    asr_segments: list[AsrSegment],
) -> tuple[bool, int]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    video = tmp_path / "probe.mp4"
    video.write_bytes(b"fake")

    class _DummyAudio(AudioExtractorInterface):
        def probe(self, media_path):
            return MediaInfo(path=Path(media_path), duration_sec=6.0, has_audio=True)

        def extract_wav(self, media_path, output_wav_path, **kwargs):
            output_wav_path.write_bytes(b"RIFF")
            return output_wav_path

    class _DummyAsr(AsrEngineInterface):
        engine_id = "dummy"

        def transcribe_stream(self, audio_path, options, *, on_detected_language=None, cancel_check=None):
            if on_detected_language and detected_lang:
                on_detected_language(detected_lang, 0.99)
            for seg in asr_segments:
                yield seg

    warmup_called = threading.Event()
    translate_calls = 0

    class _ProbeTranslator(TranslatorInterface):
        translator_id = "llm_local"

        @property
        def is_loaded(self) -> bool:
            return warmup_called.is_set()

        def warmup(self) -> None:
            warmup_called.set()

        def translate_batch(
            self,
            texts,
            *,
            source_lang,
            target_lang,
            context_before=None,
            glossary=None,
            on_group_translated=None,
        ):
            nonlocal translate_calls
            translate_calls += 1
            return [f"번역:{t}" for t in texts]

    settings = AppSettings(
        models_cache_dir=tmp_path / "models",
        temp_dir=tmp_path / "temp",
        cache_db_path=tmp_path / "cache.db",
    )
    asr_reg = AsrEngineRegistry(settings.models_cache_dir)
    dummy_asr = _DummyAsr()
    asr_reg.get_engine = lambda _backend: dummy_asr  # type: ignore[method-assign]
    tr_reg = TranslatorRegistry(settings)
    tr_inst = _ProbeTranslator()
    tr_reg.get_translator = lambda _opts: tr_inst  # type: ignore[method-assign]

    opts = LivePlayerOptions(
        video_path=video,
        asr_backend="dummy",
        translator_backend="llm_local",
        source_lang=source_lang,
        target_lang=target_lang,
        chunk_sec=8.0,
        reflection_pass=False,
        device="cpu",
    )
    session = LivePlayerSession(
        f"sess_lazy_{tmp_path.name}",
        opts,
        settings,
        _DummyAudio(),
        asr_reg,
        tr_reg,
        SqliteTranslationCache(tmp_path / "tr_cache.db"),
    )
    _, q = session.subscribe_with_snapshot()
    session.start()
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        item = q.get(timeout=2.0)
        if item is None:
            break
    return warmup_called.is_set(), translate_calls


def test_lazy_llm_spawn_skips_same_language_silent_and_short_bypass_clips(tmp_path: Path) -> None:
    # 1) auto 감지가 한국어 원어(ko -> ko)로 확정되면 LLM 기동·번역 모두 건너뜀
    warm_ko, tr_ko = _run_lazy_warmup_probe(
        tmp_path / "ko",
        source_lang="auto",
        target_lang="ko",
        detected_lang="ko",
        asr_segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=2.0, text="안녕하세요 여러분", language="ko"),
        ],
    )
    assert warm_ko is False
    assert tr_ko == 0

    # 2) 무발화(음악 전용) 클립은 LLM을 기동하지 않음
    warm_silent, tr_silent = _run_lazy_warmup_probe(
        tmp_path / "silent",
        source_lang="en",
        target_lang="ko",
        detected_lang="en",
        asr_segments=[],
    )
    assert warm_silent is False
    assert tr_silent == 0

    # 3) O(1) 단문 바이패스만 있는 클립("Yes.", "Thank you.")은 9B LLM을 기동하지 않음
    warm_bypass, tr_bypass = _run_lazy_warmup_probe(
        tmp_path / "bypass",
        source_lang="en",
        target_lang="ko",
        detected_lang="en",
        asr_segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=0.7, text="Yes.", language="en"),
            AsrSegment(index=2, start_sec=1.1, end_sec=1.7, text="Thank you.", language="en"),
        ],
    )
    assert warm_bypass is False
    assert tr_bypass == 0

    # 4) 실제 외국어 문장에는 지연 기동 + 번역 정상 수행
    warm_en, tr_en = _run_lazy_warmup_probe(
        tmp_path / "en",
        source_lang="en",
        target_lang="ko",
        detected_lang="en",
        asr_segments=[
            AsrSegment(index=1, start_sec=0.2, end_sec=2.4, text="Welcome back to another benchmark video.", language="en"),
        ],
    )
    assert warm_en is True
    assert tr_en >= 1


def test_low_vram_warmup_after_asr_requires_headroom_and_never_spawns_cpu(monkeypatch):
    from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator
    from core.service import live_player_service

    session = LivePlayerSession.__new__(LivePlayerSession)
    session.session_id = "low-vram-warmup"
    session.stop_flag = False
    session.options = SimpleNamespace(source_lang="en", device="cuda")
    session._effective_target_lang = lambda _source: "ko"
    session._warmup_lock = threading.Lock()
    session._warmup_thread = None
    gpu = SimpleNamespace(cuda_available=True, total_vram_mb=6144, free_vram_mb=3500)
    monkeypatch.setattr(live_player_service, "get_gpu_status", lambda **_kwargs: gpu)
    monkeypatch.setattr(live_player_service, "get_system_ram_mb", lambda: (16000, 8000))
    monkeypatch.setattr(live_player_service, "is_gpu_tts_preferred", lambda: False)
    delegate = LlamaCppTranslator()
    calls = []
    monkeypatch.setattr(delegate, "warmup", lambda *, allow_cpu_fallback=True: calls.append(allow_cpu_fallback))
    translator = ScheduledTranslator(delegate, TranslationScheduler(), lambda: None)

    assert not session._maybe_start_lazy_warmup(translator, source_lang_hint="en", after_asr_ready=True)
    gpu.free_vram_mb = 4500
    assert not session._maybe_start_lazy_warmup(translator, source_lang_hint="en")
    assert not session._maybe_start_lazy_warmup(translator, source_lang_hint="ko", after_asr_ready=True)
    assert session._maybe_start_lazy_warmup(translator, source_lang_hint="en", after_asr_ready=True)
    session._warmup_thread.join(2)
    assert calls == [False]


def test_audio_separation_router_passes_completed_speech_intervals(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    import server as srv

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"mp4")
    captured: dict = {}

    class _FakeSess:
        options = SimpleNamespace(source_url="", video_path=video, audio_source_url="")
        _segments = [
            SimpleNamespace(start_sec=1.0, end_sec=2.5),
            SimpleNamespace(start_sec=4.0, end_sec=6.0),
        ]

        @staticmethod
        def _active_audio_source():
            return str(video)

        @staticmethod
        def get_status():
            return {"status": "completed"}

    def _fake_start_separation(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return {"stem_id": "test_stem", "status": "queued"}

    with (
        patch.object(srv.player_manager, "get_session", return_value=_FakeSess()),
        patch.object(srv.vocal_separation_service, "start_separation", side_effect=_fake_start_separation),
    ):
        client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        resp = client.post(
            "/api/audio/separation/start",
            json={"session_id": "done_sess", "backend": "htdemucs"},
        )
        assert resp.status_code == 200
        assert captured["kwargs"]["speech_intervals"] == [(1.0, 2.5), (4.0, 6.0)]


# ══════════════════════════════════════════════════════════════════════════════
# [test_runtime_metrics.py]
# ══════════════════════════════════════════════════════════════════════════════

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from config import AppSettings
from core.domain.interfaces import TtsEngineInterface
from core.domain.models import LivePlayerOptions
from core.domain.runtime_metrics import (
    LatencyWindowStats,
    ProductionRateTracker,
    compute_buffer_seconds,
    contiguous_ready_until,
    estimate_depletion_seconds,
)
from core.infra.tts.registry import TtsEngineRegistry
from core.service.live_player_service import LivePlayerSession
from core.service.tts_dubbing_service import TtsDubbingService


def _sine_wave(duration_sec: float, sr: int = 24000, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(duration_sec * sr), dtype=np.float32) / float(sr)
    return (0.35 * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)


class _DummyTtsEngine(TtsEngineInterface):
    engine_id = "supertonic"
    supports_native_speed = False
    supports_duration_control = False

    def __init__(self, duration_sec: float = 3.0, sr: int = 24000) -> None:
        self._dur = duration_sec
        self._sr = sr

    def list_voices(self) -> list[dict[str, str]]:
        return [{"id": "F1", "label": "F1", "gender": "female"}]

    def synthesize_waveform(self, text: str, **kwargs: Any) -> tuple[np.ndarray, int]:
        return _sine_wave(self._dur, sr=self._sr), self._sr


def test_contiguous_ready_until_buffer_and_depletion_math() -> None:
    intervals = [(0.0, 14.0), (20.0, 30.0)]
    assert contiguous_ready_until(intervals, 5.0) == 14.0
    assert compute_buffer_seconds(14.0, 5.0) == 9.0
    # 끊긴 틈(14~20)에 들어가면 연속 준비 끝은 현재 재생 위치로 제한
    assert contiguous_ready_until(intervals, 16.0) == 16.0
    assert compute_buffer_seconds(16.0, 16.0) == 0.0

    # P=1.0, R=0.8, B=8.0 -> T_empty = 40.0
    assert estimate_depletion_seconds(8.0, 1.0, 0.8) == 40.0
    # P=1.0, R=1.5 -> 고갈되지 않음(None)
    assert estimate_depletion_seconds(8.0, 1.0, 1.5) is None
    # 일시정지 / 배속 0 -> None
    assert estimate_depletion_seconds(8.0, 1.0, 0.2, paused=True) is None
    assert estimate_depletion_seconds(8.0, 0.0, 0.2) is None


def test_production_rate_tracker_handles_seek_and_intentional_idle() -> None:
    tracker = ProductionRateTracker(alpha=0.5, min_dt_sec=0.25)
    assert tracker.observe(10.0, 100.0, generation_id=1, is_working=True) is None
    # 2초 동안 타임라인 3.0초 전진 -> R = 1.5
    r1 = tracker.observe(13.0, 102.0, generation_id=1, is_working=True)
    assert r1 == pytest.approx(1.5, abs=0.01)

    # 버퍼 만충으로 의도적 idle(0초 전진) 시 R을 0으로 훼손하지 않음
    r2 = tracker.observe(13.0, 110.0, generation_id=1, is_working=False, buffer_full=True)
    assert r2 == pytest.approx(1.5, abs=0.01)

    # generation_id 변경(Seek) 시 기준 리셋
    r3 = tracker.observe(50.0, 112.0, generation_id=2, is_working=True)
    assert r3 is None
    r4 = tracker.observe(52.0, 114.0, generation_id=2, is_working=True)
    assert r4 == pytest.approx(1.0, abs=0.01)


def test_latency_window_stats_computes_last_and_p95() -> None:
    stats = LatencyWindowStats(maxlen=20)
    assert stats.snapshot() == {"last_ms": None, "p95_ms": None, "count": 0}
    for v in range(10, 210, 10):  # 10..200 (20개)
        stats.record(float(v))
    snap = stats.snapshot()
    assert snap["last_ms"] == 200.0
    assert snap["p95_ms"] == 190.0
    assert snap["count"] == 20


def test_tts_dubbing_service_and_api_expose_raw_duration_before_wsola(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = AppSettings(_env_file=None)
    registry = TtsEngineRegistry(settings)
    dummy = _DummyTtsEngine(duration_sec=2.8)
    monkeypatch.setattr(registry, "get", lambda _e="supertonic": dummy)

    svc = TtsDubbingService(registry)
    clip = svc.synthesize_clip(
        "길이 비교용 원시 길이 측정 문장입니다.",
        engine_id="supertonic",
        target_duration_sec=2.1,
        isochronous_mode=True,
    )
    assert clip is not None
    assert clip.isochronous_applied is True
    assert clip.raw_duration_sec == pytest.approx(2.8, abs=0.05)
    assert clip.duration_sec < clip.raw_duration_sec
    assert clip.synth_elapsed_ms >= 0.0

    # 동일 키 캐시 히트 시 raw_duration_sec는 유지되고 synth_elapsed_ms는 0.0
    cached = svc.synthesize_clip(
        "길이 비교용 원시 길이 측정 문장입니다.",
        engine_id="supertonic",
        target_duration_sec=2.1,
        isochronous_mode=True,
    )
    assert cached is not None
    assert cached.cached is True
    assert cached.raw_duration_sec == clip.raw_duration_sec
    assert cached.synth_elapsed_ms == 0.0

    import server as srv

    monkeypatch.setattr(srv.tts_registry, "get", lambda _e="supertonic": dummy)
    client = TestClient(srv.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001))
    resp = client.post(
        "/api/tts/synthesize",
        json={
            "text": "헤더 원시 길이 노출 통합 검증 문장입니다.",
            "engine": "supertonic",
            "target_duration_sec": 2.0,
            "isochronous_mode": True,
        },
    )
    assert resp.status_code == 200
    raw_hdr = float(resp.headers["X-Substream-TTS-Raw-Duration"])
    dur_hdr = float(resp.headers["X-Substream-TTS-Duration"])
    synth_hdr = float(resp.headers["X-Substream-TTS-Synth-Ms"])
    assert raw_hdr == pytest.approx(2.8, abs=0.05)
    assert dur_hdr < raw_hdr
    assert synth_hdr >= 0.0


def test_live_session_heartbeat_exposes_stage_telemetry_and_backward_compat(tmp_path: Path) -> None:
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"00")
    opts = LivePlayerOptions(video_path=video, media_duration_sec=120.0)

    class _NoopExtractor:
        def get_media_duration(self, _p: Path) -> float:
            return 120.0

        def extract_pcm16_wav(self, *_args: Any, **_kwargs: Any) -> Path:
            raise AssertionError("not called")

    class _NoopCache:
        def get(self, *_a: Any, **_kw: Any) -> None:
            return None

        def put(self, *_a: Any, **_kw: Any) -> None:
            return None

    session = LivePlayerSession(
        session_id="test_metrics",
        options=opts,
        settings=AppSettings(_env_file=None),
        audio_extractor=_NoopExtractor(),
        asr_registry=None,  # type: ignore[arg-type]
        translator_registry=None,  # type: ignore[arg-type]
        cache_repo=_NoopCache(),
    )
    with session._cond:
        session._asr_intervals.add(0.0, 45.0)
        session._intervals.add(0.0, 28.0)

    # 구버전 호출(position_sec, paused만 전달) 하위 호환 유지
    hb_legacy = session.heartbeat(10.0, paused=False)
    tel_legacy = hb_legacy["telemetry"]
    assert tel_legacy["contiguous_asr_ready_until"] == 45.0
    assert tel_legacy["contiguous_translation_ready_until"] == 28.0
    assert tel_legacy["asr_buffer_sec"] == 35.0
    assert tel_legacy["translation_buffer_sec"] == 18.0
    assert tel_legacy["contiguous_tts_ready_until"] is None
    assert tel_legacy["tts_active"] is False

    # 확장 호출(프론트엔드 TTS 버퍼·배속 전달)
    hb_full = session.heartbeat(
        10.0,
        paused=False,
        playback_rate=1.25,
        tts_ready_until_sec=22.0,
        tts_buffer_sec=12.0,
        tts_production_rate=0.75,
        tts_active=True,
    )
    tel_full = hb_full["telemetry"]
    assert tel_full["playback_rate"] == 1.25
    assert tel_full["contiguous_tts_ready_until"] == 22.0
    assert tel_full["tts_buffer_sec"] == 12.0
    assert tel_full["tts_production_rate"] == 0.75
    # 12.0 / (1.25 - 0.75) = 24.0
    assert tel_full["tts_t_empty_sec"] == 24.0
