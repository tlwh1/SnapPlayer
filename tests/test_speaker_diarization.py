"""실시간 경량 화자 분리(옵션) 단위·통합·직렬화 검증 테스트."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from config import AppSettings
from core.domain.models import AsrSegment, LivePlayerOptions, PipelineOptions, SavedSessionState, SubtitleSegment
from core.infra.asr.speaker_diarizer import (
    OnlineSpeakerClusterer,
    assign_speakers_to_segments,
    extract_speaker_embedding,
    has_multiple_speakers,
    read_wav_slice_float32,
)
from core.infra.repository.session_state_repo import (
    SqliteSessionStateRepository,
    build_live_state_key,
)
from core.infra.subtitle.postprocessor import postprocess_subtitle_segments
from core.infra.subtitle.writers import (
    AssSubtitleWriter,
    SmiSubtitleWriter,
    SrtSubtitleWriter,
    VttSubtitleWriter,
)
from server import CreateJobRequest, CreatePlayerSessionRequest


def _synth_voice(
    duration_sec: float,
    *,
    f0_hz: float,
    formant_peaks_hz: tuple[float, float, float],
    sr: int = 16000,
    amp: float = 0.45,
) -> np.ndarray:
    """기본 주파수와 포만트 에너지 분포가 다른 합성 음성을 생성합니다."""
    n = int(round(duration_sec * sr))
    t = np.arange(n, dtype=np.float32) / float(sr)
    # 미세한 자연 억양(vibrato/prosody) 추가
    inst_f0 = f0_hz * (1.0 + 0.03 * np.sin(2.0 * np.pi * 2.1 * t))
    phase = np.cumsum(2.0 * np.pi * inst_f0 / float(sr))

    sig = np.zeros(n, dtype=np.float32)
    max_harm = min(22, int((sr * 0.45) // max(f0_hz, 60.0)))
    f1, f2, f3 = formant_peaks_hz
    for k in range(1, max_harm + 1):
        freq = f0_hz * k
        # 가우시안 포만트 포락선으로 성도 공명 차이 모사
        env = (
            1.2 * np.exp(-0.5 * ((freq - f1) / 140.0) ** 2)
            + 0.85 * np.exp(-0.5 * ((freq - f2) / 220.0) ** 2)
            + 0.45 * np.exp(-0.5 * ((freq - f3) / 320.0) ** 2)
            + 0.15 / k
        )
        sig += float(env) * np.sin(k * phase)

    # 음절 리듬 포락선
    syllable_env = 0.55 + 0.45 * np.sin(2.0 * np.pi * 3.4 * t)
    sig *= syllable_env.astype(np.float32)
    peak = float(np.max(np.abs(sig))) or 1.0
    return (sig / peak * float(amp)).astype(np.float32)


def _write_pcm16_wav(path: Path, samples: np.ndarray, sr: int = 16000) -> Path:
    pcm = np.clip(samples * 32767.0, -32768.0, 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def test_extract_speaker_embedding_silence_and_gain_invariance() -> None:
    assert extract_speaker_embedding(np.zeros(8000, dtype=np.float32), 16000) is None
    assert extract_speaker_embedding(np.ones(1200, dtype=np.float32) * 0.1, 16000) is None

    male_loud = _synth_voice(1.8, f0_hz=115.0, formant_peaks_hz=(520.0, 1080.0, 2350.0), amp=0.6)
    male_quiet = male_loud * 0.25
    female = _synth_voice(1.8, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0), amp=0.55)

    emb_m1 = extract_speaker_embedding(male_loud, 16000)
    emb_m2 = extract_speaker_embedding(male_quiet, 16000)
    emb_f = extract_speaker_embedding(female, 16000)

    assert emb_m1 is not None and emb_m2 is not None and emb_f is not None
    assert abs(float(np.linalg.norm(emb_m1)) - 1.0) < 1e-4

    same_sim = float(np.dot(emb_m1, emb_m2))
    diff_sim = float(np.dot(emb_m1, emb_f))
    assert same_sim >= 0.96
    assert diff_sim < 0.85
    assert same_sim > diff_sim + 0.12


def test_online_clusterer_alternating_speakers_without_oversplitting() -> None:
    male_a = _synth_voice(1.6, f0_hz=112.0, formant_peaks_hz=(500.0, 1050.0, 2300.0))
    female_a = _synth_voice(1.6, f0_hz=235.0, formant_peaks_hz=(830.0, 1820.0, 2980.0))
    male_b = _synth_voice(1.5, f0_hz=118.0, formant_peaks_hz=(540.0, 1100.0, 2380.0))
    short_noise = _synth_voice(0.32, f0_hz=175.0, formant_peaks_hz=(700.0, 1450.0, 2600.0))
    female_b = _synth_voice(1.5, f0_hz=228.0, formant_peaks_hz=(810.0, 1760.0, 2920.0))

    clusterer = OnlineSpeakerClusterer()
    s1 = clusterer.assign_from_audio(male_a)
    s2 = clusterer.assign_from_audio(female_a)
    s_short = clusterer.assign_from_audio(short_noise, duration_sec=0.32)
    s3 = clusterer.assign_from_audio(male_b)
    s4 = clusterer.assign_from_audio(female_b)

    assert s1 == "S1"
    assert s2 == "S2"
    assert s_short in {"S1", "S2"}  # 0.65초 미만 추임새는 새 화자 S3 생성 금지
    assert s3 == "S1"
    assert s4 == "S2"
    assert clusterer.speaker_count == 2


def test_wav_slice_and_segment_assignment_with_time_offset(tmp_path: Path) -> None:
    male = _synth_voice(2.0, f0_hz=115.0, formant_peaks_hz=(520.0, 1080.0, 2350.0))
    female = _synth_voice(2.0, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0))
    wav_path = _write_pcm16_wav(tmp_path / "dialog.wav", np.concatenate([male, female, male]))

    sl, sr = read_wav_slice_float32(wav_path, 2.0, 4.0)
    assert sr == 16000
    assert len(sl) == 32000

    # 청크 오프셋(+100초)이 반영된 ASR 세그먼트 시뮬레이션
    segs = [
        AsrSegment(index=1, start_sec=100.1, end_sec=101.9, text="男の話です"),
        AsrSegment(index=2, start_sec=102.1, end_sec=103.9, text="女の話です"),
        AsrSegment(index=3, start_sec=104.1, end_sec=105.9, text="また男の話です"),
    ]
    assigned = assign_speakers_to_segments(segs, wav_path, time_offset_sec=100.0)
    assert [s.speaker for s in assigned] == ["S1", "S2", "S1"]


def test_optional_default_off_in_options_requests_and_state_key() -> None:
    p_opts = PipelineOptions(video_path=Path("sample.mp4"))
    l_opts = LivePlayerOptions(video_path=Path("sample.mp4"))
    assert p_opts.enable_speaker_diarization is False
    assert l_opts.enable_speaker_diarization is False
    assert p_opts.include_speaker_labels is False
    assert p_opts.speaker_diarization_mode == "gender_fixed"
    assert l_opts.speaker_diarization_mode == "gender_fixed"

    job_req = CreateJobRequest(video_path="sample.mp4")
    player_req = CreatePlayerSessionRequest(video_path="sample.mp4")
    assert job_req.enable_speaker_diarization is False
    assert player_req.enable_speaker_diarization is False
    assert job_req.include_speaker_labels is False
    assert job_req.speaker_diarization_mode == "gender_fixed"
    assert player_req.speaker_diarization_mode == "gender_fixed"

    settings = AppSettings()
    key_off = build_live_state_key(l_opts, settings)
    key_on = build_live_state_key(
        LivePlayerOptions(video_path=Path("sample.mp4"), enable_speaker_diarization=True),
        settings,
    )
    key_multi = build_live_state_key(
        LivePlayerOptions(
            video_path=Path("sample.mp4"),
            enable_speaker_diarization=True,
            speaker_diarization_mode="multi_speaker",
        ),
        settings,
    )
    assert key_off != key_on
    assert key_on != key_multi


def test_writers_and_postprocessor_speaker_visibility(tmp_path: Path) -> None:
    single = [
        SubtitleSegment(index=1, start_sec=0.5, end_sec=2.0, source_text="A", translated_text="가", speaker="S1"),
        SubtitleSegment(index=2, start_sec=2.5, end_sec=4.0, source_text="B", translated_text="나", speaker="S1"),
    ]
    assert has_multiple_speakers(single) is False
    srt_single = SrtSubtitleWriter().write(single, tmp_path / "single.srt")
    assert "[화자" not in srt_single.read_text(encoding="utf-8-sig")

    multi = [
        SubtitleSegment(index=1, start_sec=0.5, end_sec=2.0, source_text="A", translated_text="안녕하세요", speaker="S1"),
        SubtitleSegment(index=2, start_sec=2.5, end_sec=4.0, source_text="B", translated_text="반갑습니다", speaker="S2"),
    ]
    multi_post = postprocess_subtitle_segments(multi)
    assert [s.speaker for s in multi_post] == ["S1", "S2"]
    assert has_multiple_speakers(multi_post) is True

    srt_txt = SrtSubtitleWriter().write(multi_post, tmp_path / "multi.srt").read_text(encoding="utf-8-sig")
    vtt_txt = VttSubtitleWriter().write(multi_post, tmp_path / "multi.vtt").read_text(encoding="utf-8")
    smi_txt = SmiSubtitleWriter().write(multi_post, tmp_path / "multi.smi").read_text(encoding="utf-8-sig")
    ass_txt = AssSubtitleWriter().write(multi_post, tmp_path / "multi.ass").read_text(encoding="utf-8-sig")

    assert "[화자 1] 안녕하세요" in srt_txt
    assert "[화자 2] 반갑습니다" in srt_txt
    assert "[화자 1] 안녕하세요" in vtt_txt
    assert "[화자 2]" in smi_txt and "font color=" in smi_txt
    assert "Style: Speaker1" in ass_txt and ",Speaker2,화자 2," in ass_txt

    # include_speaker=False 지정 시 다중 화자 세그먼트여도 자막 파일에 화자 라벨을 출력하지 않음
    srt_no_spk = SrtSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.srt", include_speaker=False).read_text(encoding="utf-8-sig")
    vtt_no_spk = VttSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.vtt", include_speaker=False).read_text(encoding="utf-8")
    smi_no_spk = SmiSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.smi", include_speaker=False).read_text(encoding="utf-8-sig")
    ass_no_spk = AssSubtitleWriter().write(multi_post, tmp_path / "multi_nospk.ass", include_speaker=False).read_text(encoding="utf-8-sig")

    assert "[화자" not in srt_no_spk and "안녕하세요" in srt_no_spk
    assert "[화자" not in vtt_no_spk and "안녕하세요" in vtt_no_spk
    assert "[화자" not in smi_no_spk and "font color=" not in smi_no_spk
    assert "Style: Speaker1" not in ass_no_spk and "[화자" not in ass_no_spk


def test_export_edited_subtitles_respects_include_speaker_labels_flag(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    import server

    vid = tmp_path / "batch_spk_export.mp4"
    vid.write_bytes(b"video")

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    from api.routers.jobs import _create_registered_job

    job, _ = _create_registered_job(
        CreateJobRequest(video_path=str(vid), output_dir=str(tmp_path), save_next_to_video=False)
    )
    segs_payload = [
        {"index": 1, "start_sec": 0.5, "end_sec": 2.0, "source_text": "Hi", "translated_text": "안녕", "speaker": "S1"},
        {"index": 2, "start_sec": 2.5, "end_sec": 4.0, "source_text": "Hey", "translated_text": "야", "speaker": "S2"},
    ]
    res_off = client.post(
        f"/api/jobs/{job.job_id}/export",
        json={"segments": segs_payload, "formats": ["smi", "srt"], "bilingual": False, "save_next_to_video": False},
    )
    assert res_off.status_code == 200
    smi_off = Path(res_off.json()["saved"]["smi"]).read_text(encoding="utf-8-sig")
    srt_off = Path(res_off.json()["saved"]["srt"]).read_text(encoding="utf-8-sig")
    assert "[화자" not in smi_off
    assert "[화자" not in srt_off

    res_on = client.post(
        f"/api/jobs/{job.job_id}/export",
        json={
            "segments": segs_payload,
            "formats": ["smi", "srt"],
            "bilingual": False,
            "save_next_to_video": False,
            "include_speaker_labels": True,
        },
    )
    assert res_on.status_code == 200
    smi_on = Path(res_on.json()["saved"]["smi"]).read_text(encoding="utf-8-sig")
    srt_on = Path(res_on.json()["saved"]["srt"]).read_text(encoding="utf-8-sig")
    assert "[화자 1]" in smi_on
    assert "[화자 2]" in srt_on


def test_session_state_repo_preserves_speaker_roundtrip(tmp_path: Path) -> None:
    repo = SqliteSessionStateRepository(tmp_path / "state.db")
    state = SavedSessionState(
        state_key="spk-test-key",
        video_path="demo.mp4",
        duration_sec=30.0,
        playback_sec=5.0,
        detected_language="ja",
        source_lang="ja",
        target_lang="ko",
        intervals=[(0.0, 10.0)],
        segments=[
            SubtitleSegment(
                index=1,
                start_sec=0.5,
                end_sec=2.0,
                source_text="A",
                translated_text="가",
                speaker="S1",
                speaker_gender="female",
                voice_id="F1",
                speech_onset_sec=0.82,
            ),
            SubtitleSegment(
                index=2,
                start_sec=2.5,
                end_sec=4.0,
                source_text="B",
                translated_text="나",
                speaker="S2",
                speaker_gender="male",
                voice_id="M4",
            ),
        ],
        is_completed=False,
    )
    repo.save(state)
    loaded = repo.load("spk-test-key")
    assert loaded is not None
    assert [s.speaker for s in loaded.segments] == ["S1", "S2"]
    assert [s.speaker_gender for s in loaded.segments] == ["female", "male"]
    assert [s.voice_id for s in loaded.segments] == ["F1", "M4"]
    assert [s.speech_onset_sec for s in loaded.segments] == [0.82, None]


def test_gender_classification_and_distinct_voice_assignment() -> None:
    from core.infra.asr.speaker_diarizer import select_voice_for_cluster
    from core.infra.asr.speaker_gender_classifier import VoiceGenderClassifier, extract_active_speech_samples

    # 1) 무음 여백 트리밍 후 정규화 확인
    pad = np.zeros(8000, dtype=np.float32)
    female_raw = _synth_voice(1.5, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0), amp=0.15)
    male_raw = _synth_voice(1.5, f0_hz=110.0, formant_peaks_hz=(510.0, 1060.0, 2320.0), amp=0.15)
    trimmed = extract_active_speech_samples(np.concatenate([pad, female_raw, pad]), 16000)
    assert 0.8 <= trimmed.size / 16000.0 <= 1.8

    # 2) 음향 폴백(오프라인) 성별 구분 검증
    acoustic_clf = VoiceGenderClassifier(enable_onnx=False)
    pred_f = acoustic_clf.predict(female_raw, 16000)
    pred_m = acoustic_clf.predict(male_raw, 16000)
    assert pred_f.gender == "female"
    assert pred_m.gender == "male"

    # 3) 같은 성별 다중 화자 시 미사용 성우 자동 순환 배정 및 첫 화자 기본 F2/M3 검증
    v1 = select_voice_for_cluster("female", 238.0, used_voices=set(), speaker_label="S1")
    v2 = select_voice_for_cluster("female", 235.0, used_voices={v1}, speaker_label="S3")
    assert v1 == "F2"
    assert v1 != v2
    assert v1.startswith("F") and v2.startswith("F")

    m1 = select_voice_for_cluster("male", 104.0, used_voices=set(), speaker_label="S2")
    m2 = select_voice_for_cluster("male", 142.0, used_voices={m1}, speaker_label="S4")
    assert m1 == "M3"
    assert m1 != m2
    assert m1.startswith("M") and m2.startswith("M")


def test_real_speech_onnx_gender_and_multi_speaker_separation() -> None:
    from core.infra.tts.supertonic_adapter import SupertonicTtsAdapter, has_supertonic_weights

    model_dir = Path("data/models/supertonic3")
    if not has_supertonic_weights(model_dir):
        return

    tts = SupertonicTtsAdapter(model_dir=model_dir, auto_download=False)
    clusterer = OnlineSpeakerClusterer(enable_gender=True, enable_neural_embedding=True)

    turns = [
        ("F1", "안녕하세요, 오늘 회의 시작하겠습니다."),
        ("M4", "네, 자료 준비는 다 끝났습니다."),
        ("F2", "잠깐만요, 저도 질문 하나 있습니다!"),
        ("M4", "네 말씀하세요."),
        ("F1", "다음 주에 다시 조율하죠."),
    ]
    # Supertonic-3 ONNX 내부 latent 노이즈가 전역 numpy RNG 를 사용하므로 테스트 순서 간 재현성을 고정
    prev_rng_state = np.random.get_state()
    np.random.seed(0)
    results = []
    try:
        for vid, txt in turns:
            wav, sr = tts.synthesize_waveform(txt, voice_id=vid, lang="ko")
            n16 = int(len(wav) * 16000 / sr)
            wav16 = np.interp(np.linspace(0, len(wav) - 1, n16), np.arange(len(wav)), wav).astype(np.float32)
            results.append(clusterer.assign_profile_from_audio(wav16, sample_rate=16000))
    finally:
        np.random.set_state(prev_rng_state)

    assert results[0].gender == "female"
    assert results[1].gender == "male"
    assert results[2].gender == "female"
    assert results[3].gender == "male"
    assert results[4].gender == "female"
    # 동일 화자는 같은 클러스터 유지, 다른 화자는 구분
    assert results[0].speaker == results[4].speaker
    assert results[1].speaker == results[3].speaker
    assert len({results[0].speaker, results[1].speaker, results[2].speaker}) == 3
    assert results[0].voice_id != results[2].voice_id
    assert results[0].voice_id.startswith("F") and results[1].voice_id.startswith("M")


def test_w2v2_gender_no_f0_octave_contamination_and_short_pad() -> None:
    from core.infra.asr.speaker_gender_classifier import VoiceGenderClassifier

    w2v2_file = Path("data/models/w2v2_age_gender_6/model.onnx")
    if not w2v2_file.is_dir() and not w2v2_file.is_file():
        return

    clf = VoiceGenderClassifier(models_cache_dir=w2v2_file.parents[1], auto_download=False)
    male_raw = _synth_voice(1.4, f0_hz=112.0, formant_peaks_hz=(500.0, 1050.0, 2320.0))
    pred_m = clf.predict(male_raw, 16000)
    assert pred_m.source == "onnx-w2v2"
    assert pred_m.gender == "male"
    assert pred_m.p_female < 0.25

    female_raw = _synth_voice(1.4, f0_hz=230.0, formant_peaks_hz=(820.0, 1780.0, 2950.0))
    pred_f = clf.predict(female_raw, 16000)
    assert pred_f.source == "onnx-w2v2"
    assert pred_f.gender == "female"
    assert pred_f.p_female > 0.70

    # 짧은 0.22s (< 1600? 아니 3520샘플) 및 8kHz 입력 리샘플·패딩 안전성 검증
    short_8k = male_raw[: int(8000 * 0.16)]
    pred_short = clf.predict(short_8k, 8000)
    assert pred_short.source in {"onnx-w2v2", "onnx-ecapa", "acoustic"}


def test_cross_gender_guard_prevents_merge_on_alternating_dialogue() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    rng = np.random.default_rng(7)
    base_vec = rng.normal(size=512).astype(np.float32)
    base_vec /= np.linalg.norm(base_vec)

    clusterer = OnlineSpeakerClusterer(enable_gender=True, enable_neural_embedding=False)
    # 비슷한 임베딩이 입력되더라도 성별 확신도가 반대면 별도 클러스터로 분리되어야 함
    r1 = clusterer._assign_embedding_internal(
        base_vec,
        duration_sec=1.5,
        gender_pred=GenderPrediction("male", 0.04, 0.96, 118.0, 0.92, "onnx-w2v2"),
    )
    r2 = clusterer._assign_embedding_internal(
        base_vec,
        duration_sec=0.45,
        gender_pred=GenderPrediction("female", 0.94, 0.06, 235.0, 0.88, "onnx-w2v2"),
    )
    assert r1.gender == "male" and r1.voice_id.startswith("M")
    assert r2.gender == "female" and r2.voice_id.startswith("F")
    assert r1.speaker != r2.speaker


def test_saturated_male_clusters_ignore_short_noisy_female_blips_without_contaminating_speaker() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        max_speakers=6,
        similarity_threshold=0.72,
        enable_gender=True,
        enable_neural_embedding=False,
    )
    rng = np.random.default_rng(101)
    vecs: list[np.ndarray] = []
    for i in range(6):
        v = rng.normal(size=512).astype(np.float32)
        v /= np.linalg.norm(v)
        vecs.append(v)
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=2.0,
            gender_pred=GenderPrediction("male", 0.01, 0.99, 112.0, 0.98, "onnx-w2v2"),
        )
        assert r.speaker == f"S{i + 1}"
        assert r.gender == "male"

    # 6화자가 모두 남성으로 확립된 뒤 6번째 화자 벡터와 유사한 짧은/중간 신뢰도 여성 오인식 유입 시
    # S6 라벨에 female/F*가 섞이거나 S6가 여성으로 오염되지 않고 원래 남성 성별·음성을 유지해야 함
    noisy_s6 = (vecs[5] + 0.05 * rng.normal(size=512).astype(np.float32)).astype(np.float32)
    noisy_s6 /= np.linalg.norm(noisy_s6)
    r_blip = clusterer._assign_embedding_internal(
        noisy_s6,
        duration_sec=0.64,
        gender_pred=GenderPrediction("female", 0.88, 0.12, 165.0, 0.76, "onnx-w2v2"),
    )
    assert r_blip.speaker == "S6"
    assert r_blip.gender == "male"
    assert r_blip.voice_id.startswith("M")

    # 1.38s / conf 0.70(pF=0.85) 수준 오인식도 기존 확립된 S6 화자를 여성으로 뒤집으면 안 됨
    r_med = clusterer._assign_embedding_internal(
        noisy_s6,
        duration_sec=1.38,
        gender_pred=GenderPrediction("female", 0.85, 0.15, 130.0, 0.70, "onnx-w2v2"),
    )
    assert r_med.speaker == "S6"
    assert r_med.gender == "male"
    assert r_med.voice_id.startswith("M")

    # 정말 길고(>1.5s) 극고신뢰도(>=0.78) 반대 성별 발화가 max_speakers 포화 상태에서 와도 S6 라벨에 여성을 섞지 않음
    r_guest = clusterer._assign_embedding_internal(
        noisy_s6,
        duration_sec=2.5,
        gender_pred=GenderPrediction("female", 0.97, 0.03, 240.0, 0.94, "onnx-w2v2"),
    )
    assert r_guest.gender == "female"
    assert r_guest.speaker == ""
    profiles = clusterer.get_speaker_profiles()
    assert profiles["S6"]["gender"] == "male"


def test_player_enable_speaker_analysis_endpoint(tmp_path: Path) -> None:
    import time
    from fastapi.testclient import TestClient
    import server

    vid = tmp_path / "dummy.mp4"
    vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    male = _synth_voice(1.8, f0_hz=112.0, formant_peaks_hz=(500.0, 1050.0, 2300.0))
    female = _synth_voice(1.8, f0_hz=232.0, formant_peaks_hz=(820.0, 1780.0, 2950.0))
    dialog_wav = _write_pcm16_wav(tmp_path / "backfill.wav", np.concatenate([male, female]))

    client = TestClient(server.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50001))

    # 화자 정보 없이 완료된 기존 세션에서 enable-speaker-analysis 호출 시 소급 추론·SSE 발행 검증
    opts = LivePlayerOptions(
        video_path=vid,
        enable_speaker_diarization=False,
        chunk_audio_extractor=lambda dst, _f, _s, _d: (dst.write_bytes(dialog_wav.read_bytes()), dst)[1],
    )
    # 백그라운드 ASR/LLM 실모델 자동 다운로드를 일으키지 않고 소급 화자 분석 엔드포인트만 격리 검증
    sess = server.player_manager.create_session(opts, auto_start=False)
    try:
        sess._segments = [
            SubtitleSegment(index=1, start_sec=0.1, end_sec=1.7, source_text="男1", translated_text="남자1"),
            SubtitleSegment(index=2, start_sec=1.9, end_sec=3.5, source_text="女1", translated_text="여자1"),
        ]
        _snap, sub_q = sess.subscribe_with_snapshot()
        assert sess.options.enable_speaker_diarization is False

        resp = client.post(f"/api/player/sessions/{sess.session_id}/enable-speaker-analysis")
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is True
        assert body["backfill_scheduled"] is True
        assert body["pending_segments"] == 2
        assert sess.options.enable_speaker_diarization is True
        assert sess._speaker_clusterer is not None

        deadline = time.time() + 10.0
        while time.time() < deadline:
            state_resp = client.get(f"/api/player/sessions/{sess.session_id}/speakers")
            assert state_resp.status_code == 200
            st = state_resp.json()
            if not st["backfill_running"] and st["pending_segments"] == 0:
                break
            time.sleep(0.08)

        assert sess._segments[0].speaker_gender == "male"
        assert sess._segments[1].speaker_gender == "female"
        assert sess._segments[0].voice_id.startswith("M")
        assert sess._segments[1].voice_id.startswith("F")

        emitted = []
        while not sub_q.empty():
            evt = sub_q.get_nowait()
            if evt and evt.get("type") == "subtitle_update":
                emitted.append(evt["segment"]["index"])
        assert set(emitted) >= {1, 2}
    finally:
        sess.stop(persist=False)


def test_gender_fixed_mode_locks_1_male_1_female_and_rescues_short_female() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        speaker_mode="gender_fixed",
        max_speakers=6,
        enable_gender=True,
        enable_neural_embedding=True,
        auto_download_models=False,
    )
    rng = np.random.default_rng(202)
    # 동일 남성의 발음·노이즈 편차로 코사인 유사도가 낮더라도 성별 고정 모드에서는 화자 1(S1) 유지
    male_voices = set()
    for _ in range(6):
        v = rng.normal(size=512).astype(np.float32)
        v /= np.linalg.norm(v)
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=1.3,
            gender_pred=GenderPrediction("male", 0.04, 0.96, 110.0, 0.92, "onnx-w2v2"),
        )
        assert r.speaker == "S1"
        assert r.gender == "male"
        male_voices.add(r.voice_id)
    assert len(male_voices) == 1
    assert clusterer.speaker_count == 1

    # 0.40s 고신뢰 여성 발화는 즉시 S2 여성 대표 화자로 분리
    vf1 = rng.normal(size=512).astype(np.float32)
    vf1 /= np.linalg.norm(vf1)
    rf1 = clusterer._assign_embedding_internal(
        vf1,
        duration_sec=0.40,
        gender_pred=GenderPrediction("female", 0.86, 0.14, 240.0, 0.72, "onnx-w2v2"),
    )
    assert rf1.speaker == "S2"
    assert rf1.gender == "female"
    assert rf1.voice_id.startswith("F")
    assert clusterer.speaker_count == 2

    # 이후 다른 임베딩의 여성 발화도 동일 여성 성우(S2)로 통합
    vf2 = rng.normal(size=512).astype(np.float32)
    vf2 /= np.linalg.norm(vf2)
    rf2 = clusterer._assign_embedding_internal(
        vf2,
        duration_sec=2.2,
        gender_pred=GenderPrediction("female", 0.94, 0.06, 225.0, 0.88, "onnx-w2v2"),
    )
    assert rf2.speaker == "S2"
    assert rf2.voice_id == rf1.voice_id
    assert clusterer.speaker_count == 2


def test_multi_speaker_mode_suppresses_short_neural_oversplit_and_reserves_opposite_gender() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        speaker_mode="multi_speaker",
        max_speakers=6,
        enable_gender=True,
        enable_neural_embedding=True,
        auto_download_models=False,
    )
    rng = np.random.default_rng(303)

    # < 2.4s 짧은 남성 발화는 CAM++ 임베딩이 달라도 동성 과분할 차단
    for _ in range(4):
        v = rng.normal(size=512).astype(np.float32)
        v /= np.linalg.norm(v)
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=1.5,
            gender_pred=GenderPrediction("male", 0.02, 0.98, 108.0, 0.96, "onnx-w2v2"),
        )
        assert r.speaker == "S1"
    assert clusterer.speaker_count == 1

    # 충분히 긴(>=2.4s) 명확히 다른 남성 화자는 최대 3명(per_gender_cap=3)까지 허용하고 그 이상은 병합
    for i in range(4):
        v = np.zeros(512, dtype=np.float32)
        v[(i + 1) * 40] = 1.0
        r = clusterer._assign_embedding_internal(
            v,
            duration_sec=3.0,
            gender_pred=GenderPrediction("male", 0.02, 0.98, 108.0, 0.96, "onnx-w2v2"),
        )
        assert r.speaker in ("S1", "S2", "S3")
    assert clusterer.speaker_count == 3

    # 남성 슬롯 상한(3) 이후에도 여성 슬롯이 남아 있어 여성 발화는 즉시 S4로 분리됨
    vf = rng.normal(size=512).astype(np.float32)
    vf /= np.linalg.norm(vf)
    rf = clusterer._assign_embedding_internal(
        vf,
        duration_sec=1.1,
        gender_pred=GenderPrediction("female", 0.95, 0.05, 240.0, 0.90, "onnx-w2v2"),
    )
    assert rf.speaker == "S4"
    assert rf.gender == "female"


def test_yin_f0_prevents_harmonic_octave_doubling_and_grey_zone_ecapa_promotion() -> None:
    from core.infra.asr.speaker_gender_classifier import (
        VoiceGenderClassifier,
        estimate_f0_hz_and_tilt,
    )

    # 강한 2차 배음(216Hz)이 섞인 108Hz 남성음에서 YIN CMNDF가 옥타브 튐(216Hz) 없이 기본주파수를 추적해야 함
    sr = 16000
    t = np.arange(int(sr * 1.5), dtype=np.float32) / sr
    male_harmonic = (
        0.45 * np.sin(2.0 * np.pi * 108.0 * t)
        + 0.70 * np.sin(2.0 * np.pi * 216.0 * t)
        + 0.25 * np.sin(2.0 * np.pi * 324.0 * t)
    ).astype(np.float32)
    f0_hz, _tilt = estimate_f0_hz_and_tilt(male_harmonic, sr)
    assert 95.0 <= f0_hz <= 125.0

    # w2v2 경계 구간(0.25~0.55)에서 ECAPA>=0.85 & YIN F0>=195Hz 합의 시에만 여성 승격
    class _FakeOut:
        def __init__(self, name: str) -> None:
            self.name = name

    class _FakeSess:
        def __init__(self, logits: list[float]) -> None:
            self._logits = np.array([logits], dtype=np.float32)

        def run(self, *_args: object, **_kwargs: object) -> list[np.ndarray]:
            return [self._logits]

    clf = VoiceGenderClassifier(auto_download=False, enable_onnx=True)
    clf._model_kind = "w2v2"
    clf._load_attempted = True
    clf._aux_ecapa_attempted = True

    fem_sig = _synth_voice(1.2, f0_hz=215.0, formant_peaks_hz=(780.0, 1750.0, 2900.0))
    # w2v2 p_fem ~ 0.39, child ~ 0.02
    clf._session = _FakeSess([0.55, 1.00, -2.50])
    # ECAPA p_fem ~ 0.89 (>=0.85) -> 여성 승격
    clf._aux_ecapa_session = _FakeSess([-1.05, 1.05])
    promoted = clf.predict(fem_sig, sample_rate=sr)
    assert promoted.source == "onnx-w2v2"
    assert promoted.gender == "female"
    assert promoted.p_female >= 0.65

    # ECAPA p_fem ~ 0.73 (<0.85) -> 과민 승격 차단, 남성 유지
    clf._aux_ecapa_session = _FakeSess([-0.50, 0.50])
    blocked = clf.predict(fem_sig, sample_rate=sr)
    assert blocked.gender == "male"


def test_micro_unvoiced_or_low_conf_fragments_do_not_flip_active_speaker_gender() -> None:
    from core.infra.asr.speaker_gender_classifier import GenderPrediction

    clusterer = OnlineSpeakerClusterer(
        max_speakers=6,
        speaker_mode="gender_fixed",
        enable_neural_embedding=True,
    )
    rng = np.random.default_rng(7)
    base_fem = rng.normal(size=512).astype(np.float32)
    base_fem /= np.linalg.norm(base_fem)
    base_male = rng.normal(size=512).astype(np.float32)
    base_male /= np.linalg.norm(base_male)

    # S1 여성 모더레이터 -> S2 남성 발표자 전환
    assert clusterer._assign_embedding_internal(
        base_fem,
        duration_sec=3.0,
        gender_pred=GenderPrediction("female", 0.94, 0.06, 225.0, 0.88, "onnx-w2v2"),
    ).gender == "female"
    assert clusterer._assign_embedding_internal(
        base_male,
        duration_sec=3.0,
        gender_pred=GenderPrediction("male", 0.05, 0.95, 112.0, 0.90, "onnx-w2v2"),
    ).gender == "male"

    # 0.52s 저신뢰 파편(conf=0.44)은 과거 S1 여성 클러스터로 섣불리 플립되지 않고 활성 남성 유지
    frag = rng.normal(size=512).astype(np.float32)
    frag /= np.linalg.norm(frag)
    res_low = clusterer._assign_embedding_internal(
        frag,
        duration_sec=0.52,
        gender_pred=GenderPrediction("female", 0.72, 0.28, 260.0, 0.44, "onnx-w2v2"),
    )
    assert res_low.gender == "male"

    # 단일 남성 화자 모드에서 0.40s 무성(f0=0.0) 단어는 유령 S2 여성 생성 금지
    mono_clusterer = OnlineSpeakerClusterer(
        max_speakers=6,
        speaker_mode="gender_fixed",
        enable_neural_embedding=True,
    )
    assert mono_clusterer._assign_embedding_internal(
        base_male,
        duration_sec=3.0,
        gender_pred=GenderPrediction("male", 0.05, 0.95, 112.0, 0.90, "onnx-w2v2"),
    ).gender == "male"
    res_unvoiced = mono_clusterer._assign_embedding_internal(
        frag,
        duration_sec=0.40,
        gender_pred=GenderPrediction("female", 0.96, 0.04, 0.0, 0.92, "onnx-w2v2"),
    )
    assert res_unvoiced.gender == "male"
    assert mono_clusterer.speaker_count == 1
