from dataclasses import replace
from threading import Event, Thread

import pytest

from config import ASR_PRESETS, AppSettings
from core.domain.models import LivePlayerOptions, LiveSessionStatus, SubtitleSegment
from core.infra.repository.session_state_repo import build_live_state_key
from core.service.live_player_service import LivePlayerManager
from core.service.translation_helper import translation_cache_identity


def make_manager(tmp_path):
    settings = AppSettings(
        retained_player_sessions=2,
        cache_db_path=tmp_path / 'translation.db',
        session_state_db_path=tmp_path / 'states.db',
        temp_dir=tmp_path / 'tmp',
        models_cache_dir=tmp_path / 'models',
    )
    video = tmp_path / 'video.mp4'
    video.write_bytes(b'video')
    return LivePlayerManager(settings), LivePlayerOptions(video_path=video), settings


@pytest.mark.parametrize('changed', [
    {'apply_audio_filter': False}, {'enable_hallucination_filter': False},
    {'max_line_chars': 14}, {'translator_model': 'different/model'},
    {'prefer_existing_subtitles': True}, {'prefer_hardsub_ocr': True},
])
def test_saved_subtitles_do_not_restore_after_quality_settings_change(tmp_path, changed):
    manager, options, _ = make_manager(tmp_path)
    original = manager.create_session(options, auto_start=False)
    original.duration_sec = 10
    original._intervals.add(0, 10)
    original._segments = [SubtitleSegment(1, 0.1, 1.0, 'hello', '안녕')]
    original.status = LiveSessionStatus.COMPLETED
    original._persist_state()
    unchanged = manager.create_session(replace(options, buffer_mode='full', lookahead_sec=0), auto_start=False)
    assert unchanged.restored_from_save
    changed_session = manager.create_session(replace(options, **changed), auto_start=False)
    assert not changed_session.restored_from_save
    assert changed_session.get_segments_sorted() == []


def test_model_defaults_preset_parameters_and_remote_endpoint_affect_identity(tmp_path, monkeypatch):
    _, options, settings = make_manager(tmp_path)
    before = build_live_state_key(options, settings)
    monkeypatch.setitem(ASR_PRESETS[options.asr_preset], 'beam_size', 123)
    assert build_live_state_key(options, settings) != before
    remote = replace(options, translator_backend='openai_compat')
    endpoint_change = replace(remote, llm_base_url='http://localhost:12345/v1')
    assert build_live_state_key(remote, settings) != build_live_state_key(endpoint_change, settings)
    assert translation_cache_identity(remote, settings) != translation_cache_identity(endpoint_change, settings)
    assert build_live_state_key(remote, settings) != build_live_state_key(remote, settings.model_copy(update={'llm_model': 'new-model'}))


def test_repeated_sessions_are_bounded_and_latest_remains_exportable(tmp_path):
    manager, options, _ = make_manager(tmp_path)
    sessions = [manager.create_session(options, auto_start=False) for _ in range(12)]
    assert len(manager._sessions) == 2
    assert manager.get_session(sessions[0].session_id) is None
    assert manager.get_session(sessions[-1].session_id) is sessions[-1]
    assert manager.stop_session(sessions[-1].session_id)
    assert manager.get_session(sessions[-1].session_id) is sessions[-1]


def test_retention_does_not_release_running_workers_or_connected_sessions(tmp_path):
    manager, options, _ = make_manager(tmp_path)
    original = manager.create_session(options, auto_start=False)
    _, subscription = original.subscribe_with_snapshot()
    release = Event()
    original._worker = Thread(target=release.wait, daemon=True)
    original._worker.start()
    try:
        for _ in range(4):
            manager.create_session(options, auto_start=False)
        assert manager.get_session(original.session_id) is original
        original.unsubscribe(subscription)
        manager.create_session(options, auto_start=False)
        assert manager.get_session(original.session_id) is original
    finally:
        release.set()
        original._worker.join(timeout=2)
    manager.create_session(options, auto_start=False)
    assert manager.get_session(original.session_id) is None


def test_console_shutdown_saves_progress_before_workers_exit(tmp_path):
    manager, options, _ = make_manager(tmp_path)
    session = manager.create_session(options, auto_start=False)
    session.duration_sec = 10
    session._intervals.add(0, 5)
    session._segments = [SubtitleSegment(1, 0.1, 1.0, 'hello', '안녕')]
    assert manager.stop_all(timeout=0.2)
    assert session.stop_flag
    restored = manager._state_repo.load(session._state_key)
    assert restored is not None
    assert restored.intervals == [(0.0, 5.0)]
    assert restored.segments[0].translated_text == '안녕'


@pytest.mark.parametrize('changed', ['prefer_existing_subtitles', 'prefer_hardsub_ocr'])
def test_input_switch_ignores_even_edited_backup_and_keeps_previous_edits(tmp_path, changed):
    import json

    manager, options, _ = make_manager(tmp_path)
    original = manager.create_session(options, auto_start=False)
    original.duration_sec = 10
    original._intervals.add(0, 10)
    original._segments = [SubtitleSegment(1, 0, 1, 'old', '직접 교정')]
    original._has_user_edits = True
    original._user_edited_indices = {1}
    original.status = LiveSessionStatus.COMPLETED
    original._persist_state()
    backup = tmp_path / 'video.substream.json'
    previous = backup.read_bytes()

    changed_session = manager.create_session(replace(options, **{changed: True}), auto_start=False)
    assert not changed_session.restored_from_save
    assert not changed_session._preloaded_completed
    changed_session._segments = [SubtitleSegment(1, 0, 1, 'new', '새 입력 번역')]
    changed_session.duration_sec = 10
    changed_session._intervals.add(0, 10)
    changed_session.status = LiveSessionStatus.COMPLETED
    changed_session._persist_state()
    archived = list(tmp_path.glob('video.substream.saved-*.json'))
    assert len(archived) == 1
    assert archived[0].read_bytes() == previous
    assert json.loads(backup.read_text(encoding='utf-8'))['options']['subtitle_input'][changed]
    assert manager._state_repo.load(original._state_key).segments[0].translated_text == '직접 교정'


def test_legacy_edited_backup_restores_for_default_input_but_not_ocr(tmp_path):
    import json

    manager, options, _ = make_manager(tmp_path)
    backup = tmp_path / 'video.substream.json'
    backup.write_text(json.dumps({
        'media': {'source_lang': 'ja', 'target_lang': 'ko', 'duration_sec': 10},
        'has_user_edits': True, 'is_completed': True, 'intervals': [[0, 10]],
        'segments': [{'index': 1, 'start_sec': 0, 'end_sec': 1,
                      'source_text': 'source', 'translated_text': '옛 교정본', 'user_edited': True}],
    }), encoding='utf-8')
    loaded = manager.create_session(options, auto_start=False)
    assert loaded.restored_from_save
    assert loaded.get_segments_sorted()[0].translated_text == '옛 교정본'
    assert not manager.create_session(replace(options, prefer_hardsub_ocr=True), auto_start=False).restored_from_save


def test_explicit_ocr_runs_despite_existing_korean_sidecar(tmp_path, monkeypatch):
    from core.domain.models import AsrSegment
    from core.infra.subtitle.extractor import ExtractedSubtitles, extract_local_subtitle_segments

    video = tmp_path / 'video.mp4'
    video.touch()
    (tmp_path / 'video.ko.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\n이전 한국어\n', encoding='utf-8')
    fresh = ExtractedSubtitles([AsrSegment(1, 0, 1, 'fresh OCR')], 'en', 'OCR')
    calls = []
    def ocr(*args, **kwargs):
        calls.append(kwargs)
        return fresh
    monkeypatch.setattr('core.infra.subtitle.hardsub_ocr.extract_hardsub_subtitle_segments', ocr)
    assert extract_local_subtitle_segments(video, prefer_hardsub_ocr=True) is fresh
    assert len(calls) == 1
    normal = extract_local_subtitle_segments(video)
    assert normal.already_translated


def test_failed_translation_never_becomes_completed_player_state(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from core.domain.models import AsrSegment
    from core.infra.subtitle.extractor import ExtractedSubtitles

    manager, options, _ = make_manager(tmp_path)
    options = replace(options, source_lang='en', media_duration_sec=10, buffer_mode='full')
    session = manager.create_session(options, auto_start=False)
    tr = Mock()
    tr.translate_batch.return_value = ['']
    session._translator_registry = Mock()
    session._translator_registry.get_translator.return_value = tr
    monkeypatch.setattr(session, '_try_extract_existing_subtitles', lambda _: ExtractedSubtitles(
        [AsrSegment(1, 0, 2, 'We leave now.', language='en')], 'en', 'test source',
    ))
    session.start()
    session._worker.join(timeout=5)
    assert not session._worker.is_alive()
    assert session.status == LiveSessionStatus.FAILED
    assert '1번' in session.error
    assert session.get_segments_sorted() == []
    assert session._intervals.to_list() == []
    assert manager._cache.get_stats()['count'] == 0
    restored = manager.create_session(options, auto_start=False)
    assert not restored._preloaded_completed


def test_retranslate_only_rerun_and_ignore_sidecar(tmp_path) -> None:
    from unittest.mock import Mock
    from core.domain.models import SavedSessionState, SubtitleSegment
    from core.infra.subtitle.extractor import extract_local_subtitle_segments

    manager, options, _ = make_manager(tmp_path)
    video = options.video_path
    (tmp_path / 'video.ko.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\n옛 한국어\n', encoding='utf-8')
    assert extract_local_subtitle_segments(video, ignore_sidecar=True, prefer_existing_subtitles=False) is None

    # 완료된 기존 세션을 DB에 저장한 뒤, preferred_register='polite' 로 번역만 재실행
    orig_key = 'orig-state-key'
    manager._state_repo.save(
        SavedSessionState(
            state_key=orig_key,
            video_path=str(video.resolve()),
            duration_sec=10.0,
            playback_sec=5.0,
            detected_language='en',
            source_lang='en',
            target_lang='ko',
            intervals=[(0.0, 10.0)],
            segments=[
                SubtitleSegment(1, 0.5, 2.5, 'I think it is good.', '좋은 것 같아.', 'en', 'ko', speaker='S1'),
                SubtitleSegment(2, 3.0, 5.0, 'You need this cable.', '케이블이 필요해.', 'en', 'ko', speaker='S1'),
            ],
            is_completed=True,
        )
    )

    tr = Mock()
    tr.translate_batch.return_value = ['좋은 것 같아.', '이 케이블이 필요해.']
    manager._translator_registry = Mock()
    manager._translator_registry.get_translator.return_value = tr

    rerun_opts = replace(
        options,
        source_lang='en',
        buffer_mode='full',
        rerun_mode='retranslate_only',
        ignore_saved_state=True,
        preferred_register='polite',
        use_translation_cache=False,
    )
    rerun_session = manager.create_session(rerun_opts, auto_start=True)
    rerun_session._worker.join(timeout=5)
    assert not rerun_session._worker.is_alive()
    assert rerun_session.status == LiveSessionStatus.COMPLETED
    segs = rerun_session.get_segments_sorted()
    assert [s.translated_text for s in segs] == ['좋은 것 같아요.', '이 케이블이 필요해요.']
    assert [s.speaker for s in segs] == ['S1', 'S1']


def test_corrupted_glued_latin_saved_session_is_not_restored(tmp_path):
    """과거 띄어쓰기 유실 버그가 포함된 미편집 저장 세션은 자동 복원하지 않고 새로 생성해야 합니다."""
    manager, options, _ = make_manager(tmp_path)
    session = manager.create_session(options, auto_start=False)
    session.duration_sec = 20.0
    session._intervals.add(0.0, 20.0)
    session._segments = [
        SubtitleSegment(1, 0.5, 4.0, 'Afteralittlebreak,somescouting,andsomedinner,', '잠깐 쉬고 저녁을 먹었어.', 'en', 'ko'),
    ]
    session.status = LiveSessionStatus.COMPLETED
    session._persist_state()

    reopened = manager.create_session(options, auto_start=False)
    assert reopened.restored_from_save is False
    assert reopened.get_segments_sorted() == []
