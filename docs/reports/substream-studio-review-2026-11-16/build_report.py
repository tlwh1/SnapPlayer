"""Build a self-contained Korean engineering/research review using only stdlib."""
from __future__ import annotations

import html
import base64
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP = ROOT / "apps" / "substream-studio"
EVIDENCE = json.loads((HERE / "audit-evidence.json").read_text(encoding="utf-8"))
esc = html.escape

SOURCES = [
    ("llplayer", "LLPlayer · 공식 저장소", "https://github.com/umlx5h/LLPlayer", "가장 가까운 재생·학습 비교 대상. 기능과 GPL-3.0 확인."),
    ("videolingo", "VideoLingo · 공식 저장소", "https://github.com/Huanshere/VideoLingo", "Qwen3-ASR/정렬·분할·번역·더빙 제작 흐름과 Apache-2.0 확인."),
    ("videotrans", "pyVideoTrans · 공식 저장소", "https://github.com/jianchang512/pyvideotrans", "다중 엔진·단계별 수동 검수와 GPL-3.0 확인."),
    ("asbplayer", "asbplayer · 공식 저장소", "https://github.com/asbplayer/asbplayer", "자막 학습·Anki 연계·재생 모드와 AGPL-3.0-or-later 확인."),
    ("subtitleedit", "Subtitle Edit · 공식 저장소", "https://github.com/SubtitleEdit/subtitleedit", "자막 편집 도구 및 현재 저장소의 MIT 표기 확인."),
    ("se-asr", "Subtitle Edit · Speech-to-text 문서", "https://github.com/SubtitleEdit/subtitleedit/blob/main/docs/features/speech-to-text.md", "다양한 ASR 설치·선택 경로 참고."),
    ("fw", "faster-whisper · 공식 벤치마크", "https://github.com/SYSTRAN/faster-whisper", "동일 ASR의 정밀도·배치 크기별 속도/VRAM 비교. 본 앱 실측과 구분."),
    ("ct2", "CTranslate2 · Quantization", "https://opennmt.net/CTranslate2/quantization.html", "compute_type과 장치별 암묵적 정밀도 전환 확인."),
    ("qwen-asr", "Qwen3-ASR · 공식 저장소", "https://github.com/QwenLM/Qwen3-ASR", "2026-01-29 모델 공개, 2026-06-26 Transformers 네이티브 지원 공지 확인."),
    ("qwen-tts", "Qwen3-TTS · 공식 저장소", "https://github.com/QwenLM/Qwen3-TTS", "0.6B/1.7B, 한국어, 고정 화자·복제 기능 및 Apache-2.0 확인."),
    ("supertonic", "Supertonic · 공식 보관 저장소", "https://github.com/supertone-oss-archive/supertonic", "2026-09-09 archive 표시, 개발/지원 종료 안내, 코드 MIT·모델 OpenRAIL-M 확인."),
    ("supertonic-model", "Supertonic-3 · 보관 모델 카드", "https://huggingface.co/supertone-oss-archive/supertonic-3", "로컬 ONNX 모델·31개 언어·모델 라이선스 확인."),
    ("translategemma", "Google · TranslateGemma 발표", "https://blog.google/innovation-and-ai/technology/developers-tools/translategemma/", "2026-01-15 공개, 4B/12B/27B 및 번역 평가 설명 확인."),
    ("gemma4", "Google · Gemma 4 model card", "https://ai.google.dev/gemma/docs/core/model_card_4", "현재 세대의 작은 모델·음성 입력·다국어 기능과 Apache-2.0 확인."),
    ("wcpp", "whisper.cpp · 공식 저장소", "https://github.com/ggml-org/whisper.cpp", "Vulkan 등 다른 하드웨어 경로 확인. Windows 배포물은 별도 검증 필요."),
    ("sherpa", "sherpa-onnx · 공식 저장소", "https://github.com/k2-fsa/sherpa-onnx", "오프라인 ASR·VAD·TTS·화자 처리와 여러 플랫폼 지원 확인."),
    ("sensevoice", "SenseVoice · 공식 저장소", "https://github.com/QwenAudio/SenseVoice", "일·영·한 포함 경량 다국어 후보. 코드와 모델 조건을 분리 확인해야 함."),
    ("sensevoice-model", "SenseVoiceSmall · 공식 모델 카드", "https://huggingface.co/FunAudioLLM/SenseVoiceSmall", "모델 라이선스가 별도 model-license임을 확인."),
    ("simul", "UFAL · SimulStreaming", "https://github.com/ufal/SimulStreaming", "AlignAtt/LocalAgreement와 실제 동시 통역의 확정 정책 참고."),
    ("pyannote", "pyannote · community-1 model card", "https://huggingface.co/pyannote/speaker-diarization-community-1", "exclusive diarization, 오프라인 사용, 접근 동의 및 CC-BY-4.0 확인."),
    ("whisperx", "WhisperX · 공식 저장소", "https://github.com/m-bain/whisperX", "강제 정렬 및 겹침 발화·숫자 정렬 한계 확인."),
    ("stablets", "stable-ts · 공식 저장소", "https://github.com/jianfch/stable-ts", "Whisper 타이밍 보정·정렬 대조 후보."),
    ("ort", "ONNX Runtime · Thread management", "https://onnxruntime.ai/docs/performance/tune-performance/threading.html", "스레드 풀 간 경합 및 spinning의 CPU/전력 비용 확인."),
    ("gender", "audEERING · age/gender model card", "https://huggingface.co/audeering/wav2vec2-large-robust-6-ft-age-gender", "모델의 CC-BY-NC-SA-4.0 표기 및 ONNX 원본 연결 확인."),
    ("gender-onnx", "Zenodo · 실제 다운로드 ONNX 모델", "https://zenodo.org/records/7761387", "코드에 지정된 6-layer ZIP(332.9MB)과 모델 출처 확인. 최종 배포 조건은 해당 패키지 확인 필요."),
    ("ytdlp", "yt-dlp · 공식 저장소", "https://github.com/yt-dlp/yt-dlp", "다운로더 외부 의존성과 릴리스 관리 참고."),
    ("seamless", "Meta · SeamlessStreaming model card", "https://huggingface.co/facebook/seamless-streaming", "직접 스트리밍 번역 기능과 CC-BY-NC-4.0 확인."),
    ("hibiki", "Kyutai · Hibiki", "https://github.com/kyutai-labs/hibiki", "직접 음성 번역 구조. 공개 README의 프랑스어→영어 제한 확인."),
]
SOURCE_MAP = {s[0]: s for s in SOURCES}


def cite(key, label=None):
    source = SOURCE_MAP[key]
    return f'<a class="cite" href="{source[2]}" target="_blank" rel="noopener noreferrer">{esc(label or source[1])} ↗</a>'


def code_ref(file, start, end=None):
    p = APP / file
    lines = p.read_text(encoding="utf-8").splitlines()
    end = min(end or start + 5, len(lines))
    excerpt = "\n".join(f"{i:>4}  {lines[i-1]}" for i in range(start, end + 1))
    href = "../../apps/substream-studio/" + file
    return f'<details class="code"><summary>코드 근거 · <a href="{href}">{esc(file)}</a> · L{start}–{end}</summary><pre><code>{esc(excerpt)}</code></pre></details>'


FINDINGS = [
    dict(id="F01", p="P1", kind="재현", category="정확성", title="이름과 크기가 같으면 다른 영상을 원본으로 선택한다", impact="드래그해서 올린 B 영상 대신 Downloads 등의 A 영상을 열 수 있습니다. 자막·번역·저장 대상이 모두 틀어지는 데이터 무결성 문제입니다.", evidence="upload_video는 업로드를 끝낸 뒤 같은 파일명과 바이트 수만으로 원본 후보를 판정하고 업로드 사본을 지웁니다. 임시 폴더에서 AAAA와 BBBB를 같은 이름의 4바이트 파일로 만들자, BBBB를 올려도 AAAA 경로를 반환했습니다. 실제 영상 코덱과 무관한 경로 선택 로직 재현입니다.", action="안전한 기본은 업로드한 파일을 그대로 사용. 중복 제거를 원하면 먼저 크기·샘플 해시로 후보를 거른 뒤 전체 해시로 동일성을 확정합니다. 로컬 파일 열기는 경로 전달로 복사를 줄이되 브라우저 업로드와 구분합니다.", check="동일 이름·동일 크기·다른 내용 두 파일을 넣었을 때 업로드 콘텐츠가 유지되어야 합니다. 취소·디스크 부족 시 부분 파일도 정리합니다.", refs=[("server.py",872,896)], effort="작음"),
    dict(id="F02", p="P1", kind="재현", category="품질", title="문맥·시간 예산이 달라도 문장 캐시를 공유한다", impact="Right. 같은 짧은 대사가 ‘오른쪽’과 ‘맞아요’ 사이에서 잘못 재사용됩니다. 4초 대사에 만든 긴 번역이 0.6초 슬롯에도 재사용될 수 있습니다.", evidence="모델·엔드포인트·언어·용어집·reflection 여부는 키에 반영되지만, context_before와 line_hints의 발화 길이·화자/말투는 빠져 있습니다. 문맥과 길이를 바꾸어 두 번 호출한 모형 번역기는 한 번만 실행되고 두 출력이 같았습니다. 실제 LLM 번역 품질 실험은 아닙니다.", action="문서/장면 단위 정확 캐시를 기본으로 만들고, 문장 재사용은 문맥 해시·말투·시간 예산 버킷·프롬프트/모델 리비전을 포함합니다. 아주 짧거나 다의적인 문장의 전역 캐시는 제한합니다. 의미 번역과 화면 줄바꿈 캐시도 분리합니다.", check="동일 원문·상이한 의미 문맥과 0.6초/4초 슬롯을 구분. 같은 조건의 반복 조회는 계속 적중. 사용자 교정이 다른 작품에 자동 전파되지 않도록 범위를 명시합니다.", refs=[("core/service/translation_helper.py",24,52),("core/infra/repository/sqlite_cache.py",46,56)], effort="중간"),
    dict(id="F03", p="P1", kind="코드 확인", category="실행", title="중복 실행이 단순 열기를 넘어 서버 재시작을 요청한다", impact="배치 파일을 다시 누른 사용자는 기존 작업을 유지한다고 기대할 수 있는데, 관리 중인 서버라면 재시작·워커 종료가 시작됩니다. 제공된 AGENTS.md의 already_running → URL 열기·exit 0 규칙과 다릅니다.", evidence="console_launcher.run_console에서 소유 잠금을 못 잡고 기존 앱이 발견되면 owner token으로 /api/admin/restart를 호출합니다. test_duplicate_launch_requests_restart_for_managed_owner도 이 동작을 기대합니다. 포트·ASCII/CRLF 테스트 통과만으로 이 의미 충돌은 잡히지 않습니다. 실제 실행 중인 서버는 재시작하지 않았습니다.", action="기본 더블클릭은 기존 대시보드 열기. 재시작은 명시적 --restart 옵션이나 별도 UI 동작으로 제공하고, 작업 중이면 진행 상태 저장·작업 상태 안내를 둡니다. 테스트의 기대값도 워크스페이스 규칙과 맞춥니다.", check="작업 도중 런처를 두 번 실행해도 PID와 세션이 유지되고 URL만 열림. 명시적 재시작 경로는 저장 및 자식 프로세스 회수 확인.", refs=[("console_launcher.py",223,263),("tests/test_console_launcher.py",28,60)], effort="작음"),
    dict(id="F04", p="P2", kind="재현", category="자원", title="느린 SSE 구독자와 Tier-2 큐의 메모리 상한이 없다", impact="응답이 느린 탭이나 검수 지연이 장시간 이어지면 이벤트/번역 작업이 적체됩니다. 메모리를 제한한 스트리밍·TTS 캐시의 장점을 다른 큐가 상쇄할 수 있습니다.", evidence="구독 큐와 검수 큐 모두 Queue()의 maxsize=0입니다. 소비하지 않는 구독자에게 진행 이벤트 5,000개를 발행하자 5,000개가 그대로 남았습니다. 누수 발생 시간이나 실제 RAM 증가량은 이 실험으로 측정하지 않았습니다.", action="진행률은 최신 값으로 합치고, 자막 변경은 세그먼트 ID/버전으로 합칩니다. 큐 초과 시 연결을 종료한 뒤 스냅샷으로 복구합니다. Tier-2는 현재 위치·실패/저신뢰 구간 우선, stale 세대 즉시 폐기. 단순 bounded put을 세션 락 안에 넣으면 서버를 멈출 수 있으므로 비차단 정책이 필요합니다.", check="느린 소비자·끊긴 탭·대량 검수 조건에서 큐 길이/RSS가 정한 상한 안에 수렴. 이벤트 유실 시 최종 스냅샷은 일치.", refs=[("core/service/live_player_service.py",606,612),("core/service/live_player_service.py",2061,2074),("core/service/live_player_service.py",2381,2387)], effort="중간"),
    dict(id="F05", p="P2", kind="재현", category="실행", title="번역기 인스턴스 키가 장치와 인증 변경을 구분하지 않는다", impact="같은 모델로 CPU 모드를 요청해도 기존 CUDA 어댑터를 계속 쓸 수 있습니다. 외부 서버의 API 키를 바꾸어도 이전 키를 지닌 인스턴스를 재사용할 여지가 있습니다.", evidence="TranslatorRegistry 키는 (backend, model, remote base_url)입니다. 생성자만 모형으로 바꾸고 실제 팩토리를 실행했을 때 CUDA→CPU 요청에서 같은 객체를 얻었고 device는 cuda였습니다. 실제 GPU에서 모델 전환을 시험한 것은 아닙니다.", action="장치·양자화·실행 프로필을 자원 식별자에 포함하거나 명시적으로 reconfigure합니다. 인증 변경은 어댑터 갱신으로 처리하고 키 원문을 로그/캐시에 남기지 않습니다. 팩토리 생성도 락/단일 생성으로 보호합니다.", check="CPU/CUDA·인증 변경·동시 첫 접근에서 의도한 실행 설정을 사용하며 중복 모델 서버가 생기지 않음.", refs=[("core/infra/translation/registry.py",34,72)], effort="작음"),
    dict(id="F06", p="P2", kind="코드 추론", category="재생", title="병렬 번역의 뒷문장이 먼저 끝나면 버퍼가 과대 표시될 수 있다", impact="앞 문장이 아직 번역되지 않았는데 해당 시간대까지 ‘확보됨’으로 표시될 수 있습니다. 이어서 실패하거나 그 사이 탐색하면 빠진 구간을 완료로 취급할 가능성이 있습니다.", evidence="llama 파형 작업은 as_completed 순으로 부분 콜백을 보냅니다. ASR 경로의 _emit_batch_subs는 완료한 세그먼트의 최대 종료점을 이용해 plan.chunk_start부터 trans_done_sec까지 연속 구간을 추가합니다. 기존 자막 경로에는 done_indices 기반 연속 구간 계산이 따로 있습니다. 실제 탐색/실패 결합 시나리오는 미재현입니다.", action="청크 내 처리할 큐 목록·완료 집합을 유지하고 ‘연속으로 완료된 전선’만 올립니다. ASR 분석 완료 범위와 번역 준비 범위를 나눕니다. 기존 자막 경로의 개념을 공통 상태로 추출할 수 있습니다.", check="첫 그룹을 지연하고 뒤 그룹을 먼저 완료시킨 뒤 예외/seek. 앞 공백이 버퍼 완료나 저장 완료 구간에 포함되면 안 됩니다.", refs=[("core/infra/translation/llama_cpp_adapter.py",830,844),("core/service/live_player_service.py",4184,4199)], effort="중간"),
    dict(id="F07", p="P2", kind="코드 확인", category="지연", title="백그라운드 검수도 같은 번역 락을 잡고, 기존 자막 경로는 인라인 검수다", impact="Reflection을 켠 경우 낮은 우선순위 검수가 새 위치의 초벌 번역을 기다리게 할 수 있습니다. ASR 스킵의 빠른 경로에서도 검수 끝까지 첫 결과를 기다릴 수 있습니다.", evidence="LlamaCppTranslator.translate_batch와 refine_batch가 같은 _translate_lock을 잡습니다. ASR 경로에는 Tier-2 큐가 있지만 _run_preextracted_subtitles_loop는 reflection_pass를 직접 넘깁니다. 별도 스레드가 생겨도 공유 추론 자원을 선점하지 못한다는 구조입니다.", action="실시간 초벌 > 현재 더빙 > 선행 자막 > 검수/백필 우선순위로 작업을 조율합니다. 검수는 충분한 버퍼·유휴 예산이 있을 때 짧은 단위로만 수행. 기존 자막도 초벌/검수 이벤트 모델을 일관되게 적용합니다.", check="검수 중 미처리 위치로 seek했을 때 첫 번역의 p95가 허용 범위 안에 유지. Reflection off/on의 지연·품질 증가를 함께 기록.", refs=[("core/infra/translation/llama_cpp_adapter.py",914,925),("core/infra/translation/llama_cpp_adapter.py",990,1005),("core/service/live_player_service.py",3416,3429)], effort="중간"),
    dict(id="F08", p="P2", kind="코드 확인", category="지연", title="세대 취소는 있지만 FFmpeg·HTTP 요청 자체를 빠르게 끊지는 못한다", impact="새 위치로 점프해도 오래 걸리는 디코딩/원격 요청이 끝날 때까지 이전 작업이 자원을 붙들 수 있습니다. ‘결과를 무시하는 취소’와 ‘계산을 멈추는 취소’는 다릅니다.", evidence="세대 ID 검사와 ASR cancel_check는 이미 장점입니다. 다만 FfmpegAudioExtractor.extract_wav의 subprocess.run에는 timeout/취소 콜백이 없고, 번역 _chat_complete는 동기 HTTP 응답을 기다립니다. 전체 워커를 항상 즉시 선점한다고 보장하기는 어렵습니다.", action="FFmpeg는 소유 Popen 핸들·시간 제한·cancel event를 연결하고, 추론 요청은 취소 가능한 작업 ID/연결 수명을 둡니다. 현재 프로세스 관리와 세대 검사를 유지하면서 단계 간 취소 전파를 완성합니다.", check="손상 파일·응답 없는 미디어·느린 번역에서 취소/seek 후 낡은 작업의 CPU/GPU 시간이 제한됨. 자식 프로세스가 남지 않음.", refs=[("core/infra/ffmpeg_audio.py",117,128),("core/infra/translation/llama_cpp_adapter.py",482,503),("core/service/live_player_service.py",2592,2594)], effort="중간"),
    dict(id="F09", p="P2", kind="코드 추론", category="자원", title="실시간·배치·언어 프로브의 모델 소유자가 나뉘어 있다", impact="단일 플레이어 세션 보호만으로는 배치와 프로브를 포함한 전체 GPU 중복 상주를 막지 못할 수 있습니다. 모델을 바꿀 때 별도 번역기 인스턴스도 남습니다.", evidence="server는 PipelineService, LivePlayerManager, asr_probe_registry를 각각 만들고 기본 생성자는 각자 ASR/번역 레지스트리를 만듭니다. 플레이어는 이전 플레이어를 stop하지만 전체 워크로드의 단일 자원 예산을 표현하지는 않습니다. 실제 중복 할당/OOM은 이번 리뷰에서 유발하지 않았습니다.", action="프로세스 전체 ModelPool/ResourceGovernor를 두어 모델별 상주·최대 동시 추론·유휴 해제를 공유합니다. GPU 메모리 예약과 취소 완료를 확인한 뒤 다음 작업을 받습니다. 처음부터 별도 분산 서버로 나눌 필요는 없습니다.", check="플레이어+배치+자동 감지·모델 전환을 겹쳐 peak VRAM, 생성 서버 수, 이전 워커 잔존 시간을 측정.", refs=[("server.py",167,200),("core/service/pipeline_service.py",88,100),("core/service/live_player_service.py",4586,4607)], effort="큼"),
    dict(id="F10", p="P2", kind="설계 제안", category="자원", title="저사양 지원을 위한 자동 선택이 아직 4080 중심의 상수에 가깝다", impact="12B 번역·large-v3를 기본으로 시작하면 CPU/소형 GPU에서 초기 비용이 큽니다. VRAM 부족 시 오프로딩은 가능해도 RAM 대역폭·CPU·영상 디코더와 경합합니다.", evidence="현재 코드는 INT8 전환, 작은 ASR batch, 하이브리드 offload, GPU TTS 양보를 이미 구현합니다. 그러나 GPU 레이어 38/40·슬롯 2/3·컨텍스트 1536 등은 서버에 고정 정책으로 들어 있습니다. 다른 모델의 레이어 수와 장치에서는 재튜닝이 필요합니다.", action="모델 메타데이터와 짧은 교정 실행으로 프로필을 선택합니다. ‘절약/균형/정밀’을 기본 경험으로 제공하고, 배치/슬롯/선행 길이를 버퍼 여유와 처리율로 조절합니다. 숫자 기반 장치 등급은 성능 검증 후 확정합니다.", check="CPU-only, 6–8GB, 12–16GB에서 콜드/웜 지연과 피크 RAM/VRAM·품질을 모두 비교. 자동 저하 이유를 화면에 표시.", refs=[("config.py",44,68),("server.py",120,164),("core/service/live_player_service.py",3484,3493)], effort="큼"),
    dict(id="F11", p="P2", kind="코드 확인", category="화자", title="기본 gender_fixed는 남성 여러 명을 개별 화자로 유지하지 않는다", impact="같은 성별의 서로 다른 인물이 같은 화자·성우로 합쳐질 수 있습니다. ‘남녀 음색 매칭’에는 합리적이지만 다인물 작품의 ‘누가 말했는가’와는 다른 목표입니다.", evidence="speaker_mode=gender_fixed일 때 consolidate_clusters가 성별별 최대 한 명으로 통합하도록 구현돼 있습니다. 독립 화자 모드와 음향/신경 임베딩은 이미 있지만 기본값과 이름이 사용자의 기대를 결정합니다. 성별 분류 오차가 화자 병합 금지 규칙에도 영향을 줍니다.", action="‘남녀 매칭(가벼움)’과 ‘인물별 분리(정밀)’를 명확히 구분. 성별 추정을 확정 정체성처럼 쓰지 말고 unknown/수동 음색 선택을 유지합니다. 임베딩 신뢰도와 장면 경계를 중심으로 ID를 안정화합니다.", check="동성 3명·아동·속삭임·연기·중첩 발화 표본에서 화자 혼동률과 성우 전환 횟수를 평가. 전체 gender 정확도 하나로 대체하지 않음.", refs=[("core/infra/asr/speaker_diarizer.py",419,445),("server.py",517,521)], effort="중간"),
    dict(id="F12", p="P2", kind="코드 추론", category="화면", title="자막 피드는 장편에서 전수 탐색·정렬·DOM 누적 비용이 커진다", impact="ASR/LLM이 빨라도 몇 천 개의 편집기·단어 토큰·이벤트 처리 때문에 재생 UI가 버벅일 수 있습니다. GPU 모델만 줄여서는 이 비용이 줄지 않습니다.", evidence="upsertLiveTranscriptCard는 findIndex, 새 항목마다 전체 sort, 화자별 전체 순회, 카드별 토큰 렌더/높이 측정을 수행합니다. 재생 오버레이의 이진 탐색·200ms 스로틀은 이미 좋은 개선입니다. 이번에는 실제 장편 브라우저 프로파일을 측정하지 못했습니다.", action="ID→세그먼트 Map과 정렬 인덱스를 분리하고, 화면 근처 100–200개 카드만 렌더하는 가상 목록을 검토합니다. 여러 SSE 변경은 프레임 단위로 묶고, 편집 중 카드·키보드 포커스는 가상화 밖에서도 보존합니다.", check="2시간/10,000큐 합성 자료에서 DOM 수·Long Task·입력 지연·드롭 프레임·검색/편집 포커스를 비교. 무조건적인 프레임워크 전면 교체는 불필요합니다.", refs=[("ui/app.js",5056,5085),("ui/app.js",5308,5346)], effort="중간"),
    dict(id="F13", p="P2", kind="코드 확인", category="저장", title="문장별 SQLite 연결·커밋과 세션 락 안 I/O가 누적된다", impact="캐시 적중이 많아질수록 추론 대신 연결/트랜잭션·파일 대기 시간이 커질 수 있습니다. 느린 디스크에서 heartbeat/seek가 공유 락을 기다릴 여지도 있습니다.", evidence="SqliteTranslationCache는 매 get/put마다 connect하고 put마다 commit합니다. Tier-2는 self._cond를 잡은 상태에서 캐시 put과 세그먼트 전수 검색을 합니다. 세션 DB는 이미 WAL을 사용하므로 ‘WAL이 전혀 없다’는 진단은 부정확합니다.", action="get_many/put_many, 쓰기 배치, 스레드 소유 연결 수명, WAL/busy_timeout 정책을 명시합니다. 세션 락에서는 필요한 변경만 수집하고 I/O는 밖에서 처리하되 버전 검사로 교정을 보호합니다. 데이터 무결성을 속도보다 우선합니다.", check="1,000/10,000문장 hit/miss에서 DB 시간과 lock hold time을 측정. 강제 종료 후 마지막 완료 구간과 수동 교정 보존.", refs=[("core/infra/repository/sqlite_cache.py",26,28),("core/infra/repository/sqlite_cache.py",63,90),("core/service/live_player_service.py",2790,2828)], effort="중간"),
    dict(id="F14", p="P1", kind="코드·자료 확인", category="배포", title="재설치 재현성과 기본 TTS의 장기 공급을 고정해야 한다", impact="지금 PC에서는 잘 돌아가도 신규 PC·몇 달 뒤 재설치에서 다른 패키지/API·모델 파일을 받으면 같은 품질과 동작을 재현하기 어렵습니다.", evidence="pyproject는 대부분 하한 버전만 지정하고 앱 전용 Python lock은 발견하지 못했습니다. Qwen ASR는 최신 네이티브 Transformers 클래스를 사용하며, Qwen TTS는 별도 venv의 faster_qwen3_tts를 요구합니다. 기본 TTS 상류는 2026-09-09 보관 처리됐습니다. yt-dlp는 본 venv 패키지 대신 이웃 앱의 exe/PATH 경로도 지원합니다.", action="검증된 Python 패키지 lock, 모델 리비전/해시, llama 바이너리·FFmpeg·yt-dlp 버전, Qwen 별도 런타임 명세를 manifest로 관리합니다. Supertonic은 검증 아카이브 snapshot을 로컬 보관하고 대체 어댑터 계약을 유지합니다. 최신 버전 일괄 업데이트를 자동 해결책으로 삼지 않습니다.", check="비어 있는 Windows 환경에서 다운로드/오프라인 재설치·한국어 합성 smoke test. 기존 설치 업그레이드/롤백과 캐시 호환성 확인.", refs=[("pyproject.toml",9,28),("core/infra/asr/qwen3_asr_adapter.py",118,132),("core/infra/tts/qwen3_worker.py",29,32),("core/infra/media/youtube_resolver.py",822,844)], effort="중간", sources=["supertonic","qwen-asr"]),
    dict(id="F15", p="P1", kind="배포 시 확인", category="배포", title="코드 라이선스와 모델 가중치 조건을 따로 관리해야 한다", impact="공개 배포·유료화로 발전시킬 때 모델별 조건이 제품 선택을 제한할 수 있습니다. 현재 개인 로컬 사용에 대한 일괄적인 금지 판단은 아닙니다.", evidence="audEERING 공식 모델 카드는 CC-BY-NC-SA-4.0을 표기하고 코드가 받는 ONNX 패키지로 연결합니다. Supertonic 예제 코드 MIT와 모델 OpenRAIL-M도 서로 다릅니다. 커뮤니티 GGUF·CAM++·성별 폴백·Faster-Qwen 및 FFmpeg 빌드까지 각 아티팩트의 조건/출처를 확인해야 합니다. 참고했다는 README만으로 코드 복사나 위반을 단정할 수는 없습니다.", action="모델/런타임 BOM에 출처 URL·리비전·실제 LICENSE·재배포 조건을 기록합니다. 비상업 모델은 제품용 프로필에서 분리/교체 후보를 두고, GPL/AGPL 프로젝트는 설계 참고와 직접 코드 통합을 구분해 배포 검토합니다.", check="배포 패키지의 파일별 출처·라이선스가 누락 없이 추적되며, 개인용/배포용 프로필이 정리되어야 합니다. 법률 결론보다 먼저 실제 파일과 이용 범위를 확인합니다.", refs=[("config.py",109,126)], effort="중간", sources=["gender","gender-onnx","supertonic"]),
    dict(id="F16", p="P2", kind="코드 추론", category="저장", title="포터블 백업의 매칭은 미디어 내용 지문보다 이름에 의존한다", impact="같은 폴더에서 영상 내용이 바뀌거나 같은 stem을 가진 다른 파일로 교체되면 과거 자막 백업이 연결될 여지가 있습니다. 중앙 DB의 경로·크기·mtime 키는 별도로 잘 구현되어 있습니다.", evidence=".substream.json 탐색은 stem/업로드 접두 제거/제목을 사용합니다. 백업의 media에는 filename·duration 등이 있지만 파일 콘텐츠 지문이 없습니다. quality_signature는 ASR/번역 옵션의 서명입니다. 사용자 교정이 있으면 품질 설정 차이를 허용하는 정책도 있어 재연결 범위를 구분해야 합니다.", action="전체 복사를 강제하지 않는 파일 크기+헤더/중간/꼬리 샘플 해시 또는 선택적 전체 해시를 저장합니다. 불일치는 자동 적용하지 말고 ‘이 백업 연결’ 동작으로 확인합니다. 교정본은 보존하면서 새 모델 결과와 비교할 수 있게 합니다.", check="동일 stem의 교체 파일·드라이브 이동·이름 변경·교정 백업·구버전 백업을 구분해 복원 회귀 테스트.", refs=[("core/infra/subtitle/portable_backup.py",76,102),("core/infra/subtitle/portable_backup.py",173,191),("core/infra/subtitle/portable_backup.py",234,245)], effort="중간"),
    dict(id="F17", p="P2", kind="코드 추론", category="저장", title="DB만 복원할 때 문장별 수동 교정 보호 정보가 부족하다", impact="포터블 백업이 없는 YouTube 세션 등에서는 ‘교정한 적 있음’은 알아도 어떤 문장을 보호해야 하는지 잃을 수 있습니다. 이후 화자 backfill 같은 자동 갱신이 교정 필드를 덮는지 확인해야 합니다.", evidence="세션 DB의 복원 모델은 has_user_edits boolean을 되살리지만 개별 user_edited_indices는 포터블 백업에서만 채웁니다. 자동 처리에서는 이 인덱스 집합으로 보호합니다. 최종 덮어쓰기 피해까지 재현하지 않았으므로 위험으로 분류합니다.", action="불변 segment_id와 필드별 edit mask/revision을 DB에 영속화합니다. 원문 교정·번역 교정·화자 교정을 분리하고, 자동 결과는 해당 필드가 편집되지 않은 버전에만 병합합니다.", check="YouTube 세션에서 한 문장 화자/번역 교정 → 종료/복원 → 화자 분석/검수 후 교정 필드 보존. 다른 미편집 필드는 계속 개선.", refs=[("core/infra/repository/session_state_repo.py",140,177),("core/service/live_player_service.py",729,738),("core/service/live_player_service.py",1759,1768)], effort="중간"),
    dict(id="F18", p="P3", kind="코드 확인", category="유지보수", title="거대한 상태 파일과 중복 요청 모델이 변경 비용을 높인다", impact="재생·번역·더빙을 개선할 때 다른 기능의 부작용을 예측하기 어려워집니다. 원인별 진단보다 조건문과 폴백이 계속 늘어날 위험이 있습니다.", evidence="핵심 세 파일은 각각 수천 줄입니다. server.py에 MuxJobRequest·ExpandBatchSourcesRequest·BatchQueueItemInput·CreateBatchQueueRequest·AppendBatchQueueRequest가 재정의됩니다. 후자의 클래스가 앞의 정의를 가리므로 스키마 수정 위치도 혼동하기 쉽습니다.", action="동작을 바꾸지 않는 작은 단계로 API schemas/routers, 세션 상태, 스케줄러, 화자 참조, persistence를 나눕니다. 프런트는 transcript store/player lifecycle/TTS controller 경계를 먼저 고정합니다. 성능 측정 전에 전체 재작성하지 않습니다.", check="기존 251+24 회귀를 유지하고 공개 SSE/JSON 계약을 고정. 중복 정의 제거 후 OpenAPI 스키마와 호출부가 일치.", refs=[("server.py",425,460),("server.py",539,572)], effort="중간"),
    dict(id="F19", p="P3", kind="코드·문서 확인", category="사용성", title="구현 수준과 안내 문구·접근성 계약을 맞춰야 한다", impact="사용자는 어느 모드가 얼마나 무겁고 무엇을 기다리는지 이해하기 어렵습니다. 문서에 없는 Qwen 더빙·원음 복제도 있고, ‘항상 완독’ 같은 설명은 실제 지연 제한 정책을 충분히 설명하지 못합니다.", evidence="Qwen3 어댑터·GPU 메모리 guard와 더빙 지연/오래된 큐 폐기 테스트는 이미 있습니다. README의 CPU 중심 설명은 현 코드 전체를 설명하지 않습니다. 탭 컨테이너 role=tablist는 있지만 탭 버튼에 role=tab/aria-selected 연결이 보이지 않습니다. 색 대비·반응형·화면 리더 실사용은 미검증입니다.", action="사용 목적 중심 프리셋과 실제 실행 엔진/원격 전송 여부를 표시합니다. ‘화자 매칭/인물 분리’, ‘진행률/준비된 버퍼’, ‘내보내기 형식’을 쉬운 말로 구분합니다. 탭 키보드·포커스 복원·aria 관계를 검증합니다.", check="처음 쓰는 사람이 1분 안에 영상 열기/절약 모드/저장 완료를 설명할 수 있는지 관찰. 키보드만으로 탭·모달·피드 교정·더빙 제어 확인.", refs=[("ui/index.html",34,51),("core/infra/tts/qwen3_adapter.py",26,37),("tests/test_tts_dubber.cjs",1,10)], effort="중간"),
    dict(id="F20", p="P2", kind="브라우저 재현", category="화면", title="390px 화면에서 상태 문장이 세로로 눌리고 일부 HUD 버튼이 잘린다", impact="좁은 창에서 안내 문장을 읽기 어렵고 와이드/전체화면 버튼이 영역 밖으로 나갑니다. 페이지 전체 가로 스크롤 유무만 검사하면 놓치는 내부 컨트롤 잘림입니다.", evidence="실제 앱을 390×844로 열었을 때 진행 안내 span은 폭 약 43.8px, 높이 160px로 측정됐습니다. liveHudWideBtn과 liveInlineFullscreenBtn의 오른쪽 경계가 viewport를 넘었습니다. 실제 screenshot을 본문에 포함했습니다. 데스크톱 1440px에서는 주요 재생/피드 배치가 유지됐습니다.", action="좁은 breakpoint에서 상태 문장은 flex-basis:100%로 별도 행을 주고 통계 pill을 다음 행으로 내립니다. HUD는 우선 버튼과 더보기로 나누거나 wrap/축약 정책을 명시합니다. overflow:hidden만으로 숨기지 않습니다.", check="390/600/960/1440px에서 안내 문장의 읽을 수 있는 폭과 모든 필수 제어 접근성 확인. 큰 글꼴/확대·키보드 포커스도 검사.", refs=[("ui/style.css",448,451),("ui/style.css",696,712),("ui/style.css",2239,2247)], effort="작음"),
    dict(id="F21", p="P2", kind="브라우저·코드 확인", category="사용성", title="4B 모델 다운로드와 로컬 실행 모델 선택이 연결되지 않는다", impact="사용자가 가벼운 TranslateGemma4B를 받아도 설정 화면에서는 로컬 Gemma-3 12B만 보입니다. 저사양 개선 기능이 코드/환경 설정을 아는 사용자에게만 열려 있는 상태입니다.", evidence="실제 모델 모달에는 TranslateGemma4B/12B 다운로드 항목이 있지만 플레이어 번역 선택은 로컬 Gemma-3 12B·외부 LLM·원문 세 가지입니다. localLlmModel은 기본 state와 /api/system/status의 defaults에서만 지정되며 시작 요청은 그 값을 보냅니다. 모델 관리자에 실행 모델 선택 제어가 보이지 않습니다. 환경 변수로 기본값을 바꾸는 경로와 UI 부재는 구분합니다.", action="로컬 설치 모델 목록에서 ‘사용할 번역 모델’을 선택하고, 예상 RAM/VRAM·지원 모드·현재 적용 상태를 표시합니다. 다운로드/선택/실제 모델 로드가 다른 단계임을 보여 줍니다. 진행 중 변경은 다음 작업부터 적용하거나 명시적으로 전환합니다.", check="4B 다운로드→선택→다음 세션 요청의 translator_model→실제 로드 모델이 일치. 배치와 플레이어 설정의 적용 범위가 명확.", refs=[("ui/app.js",1998,2007),("ui/app.js",5743,5750),("ui/app.js",7983,7995)], effort="중간"),
    dict(id="F22", p="P2", kind="브라우저 재현", category="접근성", title="모델 모달이 열려도 키보드 포커스가 배경 화면에 남는다", impact="화면에는 모달이 있지만 Tab은 배경의 ‘기본값 초기화’로 이동했습니다. 키보드 사용자에게 현재 작업 범위가 혼란스럽고, 배경의 예상하지 못한 제어를 실행할 여지가 있습니다.", evidence="모달 자체에는 role=dialog와 aria-modal=true가 있습니다. 다만 열기 직후 activeElement는 modelManagerBtn이고, Tab 한 번 뒤 resetPlayerSettingsBtn으로 이동해 모두 모달 밖이었습니다. Escape로 닫히는 동작은 정상입니다. 스크린 리더 실사용은 별도로 검증해야 합니다.", action="모달을 열 때 제목 또는 첫 안전한 제어로 포커스를 옮기고 Tab/Shift+Tab 범위를 모달 안으로 제한합니다. 배경 inert와 닫기 후 원래 버튼 포커스 복원을 적용합니다. 공통 appDialog의 포커스 처리와 모달 계약을 통일합니다.", check="Tab/Shift+Tab/Escape로 배경 제어에 빠지지 않으며, 닫은 후 호출 버튼으로 돌아옴. 삭제·정리 동작은 검증 중 실행하지 않음.", refs=[("ui/app.js",7983,7995),("ui/app.js",8122,8131)], effort="작음"),
]

FINDINGS[18]["kind"] = "브라우저·코드 확인"
FINDINGS[18]["evidence"] = FINDINGS[18]["evidence"].replace("탭 컨테이너 role=tablist는 있지만 탭 버튼에 role=tab/aria-selected 연결이 보이지 않습니다. 색 대비·반응형·화면 리더 실사용은 미검증입니다.", "탭 컨테이너 role=tablist는 있지만 탭 버튼에 role=tab/aria-selected가 없다는 점은 실제 DOM에서도 확인했습니다. 반응형·모달은 F20/F22에서 직접 검증했고, 색 대비 전수·화면 리더 실사용은 미검증입니다.")


def screenshot_figure(filename, caption, mobile=False):
    data = base64.b64encode((HERE / "assets" / filename).read_bytes()).decode("ascii")
    return f'<figure class="screenshot {"mobile-shot" if mobile else ""}"><img src="data:image/jpeg;base64,{data}" alt="{esc(caption)}" loading="lazy"><figcaption>{caption}</figcaption></figure>'


def finding_card(f):
    source_links = " ".join(cite(k) for k in f.get("sources", []))
    refs = "".join(code_ref(*r) for r in f["refs"])
    return f'''<article class="finding searchable" id="{f['id']}" data-priority="{f['p']}" data-kind="{f['kind']}" data-category="{f['category']}">
    <div class="finding-meta"><span class="severity {f['p']}">{f['p']}</span><span class="badge">{f['kind']}</span><span class="category">{f['category']}</span><span class="fid">{f['id']}</span></div>
    <h3>{f['title']}</h3><p>{f['impact']}</p><details class="finding-detail" {'open' if f['id'] in ['F01','F02','F03','F04'] else ''}><summary>근거 · 개선 방법 · 통과 기준</summary>
    <div class="detail-body"><p><b>확인한 근거</b> {f['evidence']}</p>{source_links}<p><b>개선 방법</b> {f['action']}</p><p><b>통과 기준</b> {f['check']}</p><p class="small">상대 구현 규모: {f['effort']} · 일정/성능 보장치가 아닌 설계 판단</p>{refs}</div></details></article>'''


def table(headers, rows, cls=""):
    return '<div class="table-scroll"><table class="'+cls+'"><thead><tr>'+''.join(f'<th scope="col">{h}</th>' for h in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(f'<td>{v}</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'


def card(title, content, eyebrow=""):
    return f'<article class="card">'+(f'<span class="eyebrow">{eyebrow}</span>' if eyebrow else '')+f'<h3>{title}</h3><p>{content}</p></article>'


def section(id, number, title, subtitle, body):
    return f'<section id="{id}" class="report-section"><header class="section-head"><span class="section-no">{number}</span><div><h2>{title}</h2><p>{subtitle}</p></div></header>{body}</section>'


CSS = r'''
:root{--bg:#f3f5f5;--paper:#fff;--ink:#162a31;--muted:#53666d;--line:#d9e2e3;--green:#087e70;--mint:#b8f0df;--navy:#132e36;--red:#ab3444;--amber:#8d5c0b;--radius:16px}*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:28px}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.85 'Malgun Gothic','Noto Sans KR',Arial,sans-serif;word-break:keep-all;overflow-wrap:anywhere}a{color:var(--green);text-underline-offset:4px}button,input,select{font:inherit}button,select{cursor:pointer}button:focus-visible,a:focus-visible,summary:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #df8c22;outline-offset:4px}button{border:1px solid var(--line);border-radius:9px;background:var(--paper);color:var(--ink);padding:9px 15px}button:hover{background:#eaf2ef}.skip{position:absolute;top:-100px;left:10px;background:white;padding:10px;z-index:9}.skip:focus{top:10px}.layout{display:grid;grid-template-columns:232px minmax(0,1fr);max-width:1640px;margin:0 auto}.sidebar{height:100vh;position:sticky;top:0;padding:34px 24px;border-right:1px solid var(--line);overflow:auto}.wordmark{font-size:17px;font-weight:800;line-height:1.45;letter-spacing:-.5px}.wordmark span{display:block;color:var(--green);font-size:12px;letter-spacing:2px;margin-top:8px}.nav{margin-top:32px;display:grid;gap:5px}.nav a{display:flex;gap:10px;padding:8px 10px;text-decoration:none;border-radius:8px;color:var(--muted);font-size:13px}.nav a span{font-size:11px;color:var(--green)}.nav a:hover,.nav a.active{background:#deebe5;color:var(--ink)}.sidebar-note{font-size:11px;line-height:1.8;color:var(--muted);margin-top:28px}.sidebar button{width:100%;font-size:12px;margin-top:15px}main{min-width:0;padding:32px 44px 80px}.hero{background:var(--navy);border-radius:22px;padding:44px 44px 38px;color:white;position:relative;overflow:hidden}.hero:after{content:'';position:absolute;right:-95px;top:-90px;width:300px;height:300px;border:1px solid #78c0aa44;border-radius:50%;pointer-events:none}.hero .eyebrow{color:var(--mint)}.hero h1{font-size:clamp(30px,3.5vw,48px);line-height:1.35;letter-spacing:-2px;margin:22px 0 18px;max-width:850px}.hero h1 em{font-style:normal;color:#a7edcf}.hero p{color:#c6d8dc;max-width:850px;font-size:16px;line-height:1.9}.hero-meta{margin-top:30px;font-size:12px;color:#a5c4c7;display:flex;gap:18px;flex-wrap:wrap}.eyebrow{display:block;text-transform:uppercase;font-size:11px;font-weight:800;letter-spacing:2px;color:var(--green)}.intro-take{font-size:19px;line-height:1.9;font-weight:600;margin:30px 0}.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:20px}.metric{background:white;padding:21px 20px;border:1px solid var(--line);border-radius:12px}.metric b{font-size:32px;line-height:1.3;display:block;color:var(--green);letter-spacing:-1px}.metric span{font-size:12px;color:var(--muted)}.report-section{padding-top:60px}.section-head{display:flex;align-items:flex-start;gap:17px;border-top:2px solid var(--ink);padding-top:23px;margin-bottom:24px}.section-no{font-size:13px;letter-spacing:1px;font-weight:700;color:var(--green);padding-top:7px}.section-head h2{font-size:27px;letter-spacing:-.8px;margin:0;line-height:1.5}.section-head p{color:var(--muted);font-size:14px;margin:6px 0 0}.grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}.grid3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}.card{border:1px solid var(--line);border-radius:var(--radius);background:white;padding:23px 24px}.card h3{font-size:18px;margin:5px 0 10px;line-height:1.55;letter-spacing:-.4px}.card p{font-size:14px;margin:0;line-height:1.95;color:#3c535b}.callout{padding:22px 24px;background:#e2f1eb;border-left:4px solid var(--green);border-radius:0 12px 12px 0;margin:22px 0}.callout.warn{background:#fff2df;border-color:#bb7a18}.callout.critical{background:#fbe9eb;border-color:var(--red)}.callout h3{margin:0 0 7px;font-size:17px}.callout p{margin:0;font-size:14px}.small{font-size:12px;color:var(--muted)}.table-scroll{max-width:100%;overflow-x:auto;border:1px solid var(--line);border-radius:12px;background:white;margin:20px 0}table{border-collapse:collapse;width:100%;min-width:640px;font-size:13px;line-height:1.85}th,td{padding:15px 16px;vertical-align:top;text-align:left;border-bottom:1px solid var(--line)}th{background:#e8eeed;color:#28454b;font-weight:700}tr:last-child td{border-bottom:0}td:first-child{font-weight:600}table.compact td,table.compact th{padding:11px 14px}.cite{font-size:12px;display:inline-block;margin:6px 8px 4px 0;line-height:1.7}.flow{background:var(--navy);color:white;border-radius:18px;padding:26px}.flow-grid{display:grid;grid-template-columns:1.05fr .24fr 1.3fr .24fr 1.25fr;align-items:center;gap:8px}.flow-node{border:1px solid #6c969c;border-radius:12px;padding:18px;font-size:14px;line-height:1.8;min-height:115px}.flow-node b{display:block;color:var(--mint);margin-bottom:6px}.flow-arrow{text-align:center;color:#a7edcf}.flow-bottom{margin-top:16px;border-top:1px solid #537479;padding-top:14px;font-size:12px;color:#b7d0d3}.filters{display:flex;gap:10px;flex-wrap:wrap;margin:20px 0 10px;align-items:center}.filters input{flex:1 1 250px;min-width:180px;padding:10px 13px;border:1px solid #aebfc1;background:white;border-radius:9px}.filters select{padding:10px 11px;border:1px solid #aebfc1;border-radius:9px;background:white;color:var(--ink)}.finding-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}.finding{padding:22px;border:1px solid var(--line);background:white;border-radius:14px;scroll-margin-top:24px;min-width:0}.finding h3{font-size:18px;line-height:1.6;margin:12px 0 10px;letter-spacing:-.3px}.finding>p{font-size:14px;line-height:1.9;margin:0 0 14px;color:#3d535b}.finding-meta{display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-size:11px}.severity,.badge{display:inline-block;padding:2px 8px;border-radius:5px;font-weight:700}.P1{background:#fbe3e7;color:#9f2d3d}.P2{background:#fff0d2;color:#855500}.P3{background:#e8edef;color:#4a5b66}.badge{background:#e7f3ed;color:#1c6951}.category{color:var(--muted)}.fid{margin-left:auto;color:#7b8b90;font:11px Consolas,monospace}summary{cursor:pointer;color:var(--green);font-size:13px;font-weight:600}.detail-body{padding-top:6px;font-size:13px;line-height:1.95}.detail-body p{margin:12px 0}.detail-body b{display:block;color:var(--ink)}.code{margin-top:13px;border-top:1px dashed var(--line);padding-top:10px}.code summary{font-size:11px;color:#566c73}.code pre{background:#eff3f3;color:#304950;padding:12px;border-radius:8px;overflow:auto;font:11px/1.75 Consolas,monospace;white-space:pre;word-break:normal}.source-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;list-style:none;padding:0;counter-reset:source}.source-list li{counter-increment:source;border:1px solid var(--line);background:white;border-radius:10px;padding:15px 18px;font-size:12px}.source-list li:before{content:counter(source,decimal-leading-zero);color:var(--green);font-weight:bold;margin-right:7px}.source-list p{margin:6px 0 0;color:var(--muted)}.tech-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}.tech-card{background:white;border:1px solid var(--line);border-radius:14px;padding:23px}.tech-card h3{font-size:18px;margin:9px 0}.tech-card p{font-size:13px;line-height:1.95;margin:10px 0}.tech-card b{color:var(--ink)}.chip{display:inline-block;background:#e7eeec;border-radius:30px;font-size:11px;padding:2px 10px}.chip.keep{background:#d9f3e7;color:#145b44}.chip.experiment{background:#e4edf9;color:#305b8c}.chip.watch{background:#f7eaca;color:#7d5b18}.plan{list-style:none;padding:0;display:grid;gap:14px}.plan li{background:white;border:1px solid var(--line);border-radius:14px;padding:23px 24px;display:grid;grid-template-columns:26px 1fr;gap:12px}.plan input{width:19px;height:19px;margin-top:7px;accent-color:var(--green)}.plan h3{font-size:18px;margin:0 0 7px}.plan p{font-size:13px;margin:0;color:#3d535b}.plan-progress{height:7px;border-radius:9px;background:#dce7e2;overflow:hidden;margin:10px 0}.plan-progress div{height:100%;background:var(--green);width:0;transition:width .2s}.footer{margin-top:50px;border-top:1px solid var(--line);padding-top:25px;font-size:12px;color:var(--muted)}.formula{font-family:Consolas,monospace;background:#e7eeeb;border-radius:9px;padding:13px 16px;font-size:13px;overflow:auto;word-break:normal}.legend{display:flex;gap:14px;font-size:12px;color:var(--muted);flex-wrap:wrap;margin:16px 0}.no-results{padding:28px;background:white;border-radius:12px;border:1px solid var(--line)}[hidden]{display:none!important}.mini-bars{padding:20px 0 0}.bar-row{display:grid;grid-template-columns:165px 1fr 60px;gap:12px;align-items:center;margin-bottom:14px;font-size:12px}.bar-track{background:#e0e8e6;height:13px;border-radius:10px;overflow:hidden}.bar-fill{background:#168877;height:100%;border-radius:10px}.mini-bars .small{margin:12px 0}.config-panel{background:var(--navy);color:#ecf8f3;border-radius:16px;padding:26px;margin:20px 0}.config-panel label{font-size:13px;display:block;margin-bottom:10px}.config-panel select{background:white;border:0;border-radius:8px;padding:9px 12px;width:100%;color:#142e35}.config-output{margin-top:18px;font-size:14px;line-height:2}.config-output strong{color:var(--mint)}.config-output p{margin:6px 0}.config-panel .small{color:#b8d0d3}.config-controls{display:grid;grid-template-columns:1fr 1fr;gap:15px}.tagline{font-size:22px;line-height:1.8;font-weight:700;padding:25px 0}.text-list{padding-left:23px;font-size:14px;line-height:2}.text-list li{margin-bottom:9px}.readline{color:var(--muted);font-size:13px;margin:10px 0}.focus-quote{border-top:1px solid #8db9ad;border-bottom:1px solid #8db9ad;padding:23px 0;margin:24px 0;font-size:22px;font-weight:700;line-height:1.8}.verdict{font-size:18px;line-height:2}.inline-badge{background:#daeae4;padding:2px 7px;border-radius:5px;font-size:11px}.noscript{background:#fff2df;padding:14px;margin:12px 0;border-radius:10px;font-size:13px}@media(min-width:1450px){main{padding-left:56px;padding-right:56px}}@media(max-width:1150px){.layout{grid-template-columns:195px 1fr}.sidebar{padding:28px 15px}main{padding:25px}.hero{padding:32px}.grid3{grid-template-columns:1fr}.metric-grid{grid-template-columns:repeat(2,1fr)}.finding-grid{grid-template-columns:1fr}.bar-row{grid-template-columns:130px 1fr 50px}}@media(max-width:760px){.layout{display:block}.sidebar{height:auto;position:static;border:0;padding:21px}.wordmark{font-size:15px}.wordmark span{display:inline;margin-left:12px}.nav{display:flex;overflow-x:auto;margin-top:15px;white-space:nowrap;gap:6px}.nav a{flex-shrink:0}.sidebar-note{display:none}.sidebar button{width:auto;font-size:11px;margin-top:10px}.hero{border-radius:16px;padding:26px 24px}.hero h1{font-size:33px;letter-spacing:-1.2px}.hero p{font-size:14px}main{padding:0 17px 60px}.intro-take{font-size:17px}.grid2,.tech-grid,.source-list{grid-template-columns:1fr}.section-head h2{font-size:23px}.report-section{padding-top:42px}.flow-grid{grid-template-columns:1fr}.flow-arrow{transform:rotate(90deg);font-size:20px}.flow-node{min-height:0;padding:14px}.metric{padding:17px}.metric b{font-size:27px}.config-controls{grid-template-columns:1fr}.card,.tech-card,.finding{padding:20px}.bar-row{grid-template-columns:115px 1fr 45px;font-size:11px}.tagline{font-size:19px}.table-scroll{border-radius:8px}table{min-width:700px}.focus-quote{font-size:19px}}@media print{body{background:white;color:black;font-size:10pt;line-height:1.65}.layout{display:block}.sidebar,.filters,.config-panel,.print-hide{display:none!important}main{padding:0}.hero{background:#17363c!important;color:white!important;padding:24px;border-radius:0;print-color-adjust:exact;-webkit-print-color-adjust:exact}.hero h1{font-size:26pt}.hero p{color:#e5eeee!important}.hero-meta{color:#def1e6!important}.report-section{padding-top:26px}.section-head{padding-top:12px;margin-bottom:15px}.section-head h2{font-size:19pt}.grid2,.grid3,.finding-grid,.tech-grid,.source-list{display:block}.card,.finding,.tech-card,.source-list li{break-inside:avoid;margin-bottom:12px;border-radius:0;padding:15px}.metric-grid{grid-template-columns:repeat(4,1fr)}.code pre{white-space:pre-wrap;font-size:7.5pt}.table-scroll{overflow:visible;border-radius:0}table{min-width:0;font-size:8pt}th,td{padding:8px}tr{break-inside:avoid}a{color:#164b40;text-decoration:none}.flow{print-color-adjust:exact;-webkit-print-color-adjust:exact}.hero:after{display:none}.section-head{break-after:avoid}.callout{break-inside:avoid}.source-list{columns:2}.source-list li{font-size:8pt}.code{break-inside:avoid}.detail-body{font-size:9pt}.small,.cite{font-size:8pt}details>summary{list-style:none}details:not([open])>*:not(summary){display:block!important}.finding h3{font-size:13pt}.finding>p{font-size:10pt}.footer{font-size:8pt}.config-output{display:none}}
'''


CSS += r'''
.screenshot{margin:20px 0;padding:12px;border:1px solid var(--line);border-radius:14px;background:white;min-width:0;break-inside:avoid}.screenshot img{display:block;max-width:100%;width:100%;height:auto;border-radius:8px}.screenshot figcaption{font-size:12px;line-height:1.85;color:var(--muted);padding:12px 5px 3px}.mobile-shot img{max-width:390px;margin:0 auto}.grid2>.screenshot{margin:0}@media print{.screenshot img{max-height:210mm;object-fit:contain}.mobile-shot img{max-height:180mm}.screenshot{border-radius:0}}
'''


def build():
    frontend = json.loads((HERE / "frontend-evidence.json").read_text(encoding="utf-8"))
    browser_gallery = screenshot_figure("studio-synthetic-cues.jpg", "1440px 데스크톱 · 실제 앱 프런트에 합성 영상/SSE 자막 3개를 넣어 편집·탐색·오버레이·내보내기 활성화를 확인했습니다. 실제 AI 추론 결과가 아닙니다.")
    browser_gallery += '<div class="grid2">' + screenshot_figure("studio-mobile.jpg", "390px 좁은 화면 · 상태 문장의 폭이 약 43.8px로 눌리고 HUD의 와이드/전체화면 버튼이 화면 경계를 넘는 문제를 확인했습니다.", True) + '<div class="card"><h3>실제 화면에서 확인한 결과</h3><p>플레이어/일괄 자막/설정 전환, 빈 입력 안내, 모델 목록, Escape 닫기: 정상.<br>합성 자막 3개 렌더·번역문 수정·수정 표식·6초 탐색·내보내기 활성화: 정상.<br>모델 모달 초기 포커스/Tab 제한, 작은 화면, 로컬 모델 선택 연결: 개선 필요.<br>검사한 경로의 브라우저 pageerror·console warning/error: 0건.<br><br>모델 다운로드·삭제·캐시 초기화·실제 AI 작업은 실행하지 않았습니다. 별도 테스트 컨텍스트의 모든 비GET API를 가로채 사용자 작업/저장 상태를 보호했습니다.</p><p class="small"><a href="frontend-evidence.json">원시 측정·조작 내역</a> / <a href="frontend_qa.cjs">브라우저 재현 스크립트</a></p></div></div>'
    source_files = EVIDENCE["source_files"]
    lines = {x["file"].removeprefix("apps/substream-studio/"): x["lines"] for x in source_files}
    core_files = [x for x in source_files if "/tests/" not in x["file"]]
    test_files = [x for x in source_files if "/tests/" in x["file"]]
    nav = [("verdict","01","핵심 판단"),("scope","02","검증 범위"),("architecture","03","구조·보존할 강점"),("perspectives","04","여덟 가지 시선"),("findings","05","문제와 근거"),("performance","06","속도·저사양 전략"),("quality","07","품질의 기준"),("comparison","08","유사 앱 비교"),("technology","09","기술 선택"),("roadmap","10","개선 로드맵"),("experiments","11","검증 실험"),("sources","12","출처·재현 자료")]
    nav_html = ''.join(f'<a href="#{id}"><span>{no}</span>{name}</a>' for id,no,name in nav)
    body = []

    body.append(section("verdict","01","다음 진보는 자원 배분과 신뢰성에 있다","더 큰 모델을 붙이는 것만으로는 빠르고 가벼운 앱이 되기 어렵습니다.",f'''
    <p class="verdict">SubStream Studio는 이미 <b>로컬 영상·YouTube를 보면서 자막과 한국어 더빙을 얻는 통합 플레이어</b>로서 강한 토대를 갖췄습니다. 기존 자막 우회, 재생 위치 우선 처리, CPU TTS, 자막 교정·복원은 좋은 방향입니다. 다음 단계는 모델 목록을 늘리기보다 <b>무엇을 계산하지 않을지, 언제 어떤 모델을 쓸지, 결과를 어디까지 믿고 재사용할지</b>를 정교하게 만드는 일입니다.</p>
    <div class="grid3">{card("① 먼저 결과의 신뢰성", "잘못된 파일 선택과 문맥 캐시를 고치고, 탐색 중 준비된 구간·사용자 교정·복원 상태를 정확하게 관리해야 합니다.","TRUST")}{card("② 그다음 전체 자원 조율", "실시간 초벌·더빙·검수·배치가 같은 GPU/CPU를 어떻게 나눌지 중앙에서 결정해야 합니다. 스레드 증가만으로는 우선순위가 생기지 않습니다.","SCHEDULING")}{card("③ 작은 모델은 선택적으로", "4B 번역·INT8 ASR·필요 구간 재검수로 비용을 낮추되, 일본어 대화와 한국어 더빙 표본에서 실제 품질을 확인한 뒤 기본값을 바꿉니다.","ADAPTATION")}</div>
    <div class="callout critical"><h3>우선 손볼 네 가지</h3><p><a href="#F01">다른 파일 오인</a> · <a href="#F02">문맥 없는 캐시 재사용</a> · <a href="#F03">중복 실행 시 재시작</a> · <a href="#F14">설치 재현성·TTS 상류 보관 처리</a>. 속도 튜닝 전에 결과와 실행의 기본 계약을 지키는 작업입니다.</p></div>
    <div class="callout"><h3>권장 제품 방향</h3><p>“내 PC 성능에 맞춰 필요한 구간부터 이해 가능한 자막과 더빙을 준비하는 로컬 플레이어.” 일반 시청은 가볍게 시작하고, 학습·교정·정밀 제작은 같은 자막 자산 위에서 단계적으로 확장하는 구성이 적합합니다.</p></div>
    <p class="small">이 판단은 소스·격리 테스트·공식 문서에 근거한 리뷰입니다. 상용 앱 대비 품질 우위나 실제 처리 속도 향상률을 측정한 보고서는 아닙니다.</p>
    '''))

    versions = EVIDENCE["versions"]
    version_rows = [[esc(k),esc(v)] for k,v in versions.items()]
    body.append(section("scope","02","무엇을 확인했고, 무엇은 아직 모르는가","검증한 사실과 앞으로 시험할 가설을 구분합니다.",f'''
    <div class="metric-grid"><div class="metric"><b>251</b><span>Python 기존 테스트 통과</span></div><div class="metric"><b>24</b><span>Node 오디오·더빙 테스트 통과</span></div><div class="metric"><b>4</b><span>포트·BAT 규격 테스트 통과</span></div><div class="metric"><b>4</b><span>격리 프로브로 문제 동작 재현</span></div></div>
    <div class="grid2" style="margin-top:18px">{card("읽은 범위",f"루트 BAT → 앱 BAT → 콘솔 런처 → FastAPI → 실시간/배치 서비스 → ASR·번역·더빙·미디어 프록시·저장소·프런트·테스트를 추적했습니다. 근거 manifest에는 소스 {len(core_files)}개와 테스트 {len(test_files)}개가 기록돼 있습니다. 전체 파일을 동일한 깊이로 줄 단위 감사한 것은 아니며, 핵심 경로와 위험 지점을 집중 검토했습니다.")}{card("실행 상태", "기존 서버의 GET /api/health 응답에서 app=substream-studio, port=4900을 확인했습니다. RTX 4080 16,376MiB 장치가 있었고 llama-server의 부모가 앱 서버인 점도 확인했습니다. GPU 전체 사용량은 두 순간에 약 10,199MiB → 6,952MiB로 달랐습니다. 타 앱 사용량과 시간 변화가 섞인 스냅샷이므로 본 앱의 피크·유휴 기준값으로 사용하지 않습니다.")}</div>
    <h3>브라우저를 직접 열어 프런트도 검증했습니다</h3><p>처음 Windows 창 확인 경로가 실패한 뒤 앱 내 브라우저로 실제 로컬 앱에 접속했습니다. 이어 별도 Chrome 테스트 컨텍스트에서 1440px/390px 레이아웃과 입력 안내·탭·모달을 확인하고, 합성 미디어/세션으로 자막 렌더·편집·탐색까지 재현했습니다. 보고서의 이미지는 직접 캡처한 화면입니다.</p>{browser_gallery}
    <div class="callout warn"><h3>남은 검증 한계</h3><p>사용자 실제 영상의 장시간 재생·청취 평가, GPU 추론 벤치마크, 실제 YouTube 네트워크 장애, 저사양 PC 실측, 장편 브라우저 Long Task·메모리, 화면 리더·색 대비 전수 검사는 수행하지 않았습니다. 합성 자막 화면 검증은 실제 ASR/번역/TTS의 품질 검증과 다릅니다. 기존 앱을 재시작하거나 사용자의 영상을 외부로 전송하지 않았고, 앱 코드/모델/설정을 수정하지 않았습니다.</p></div>
    <div class="legend"><span><b>재현</b> 임시 파일·모형 엔진으로 동작 확인</span><span><b>코드 확인</b> 구현이 직접 보여 주는 사실</span><span><b>코드 추론</b> 조건 조합 시 위험, 실사용 피해 미확인</span><span><b>설계 제안</b> 도입 전 실험 필요</span></div>
    <p class="small">기존 Python 테스트: 251 passed / 43.46s. 포트 테스트: 4 passed / 0.68s. Node: 24 pass, 0 fail, 0 skipped. 이 시간은 테스트 실행 시간이며 영상 처리 성능이 아닙니다. 격리 환경에서 정지 상태였던 첫 테스트 시도는 종료하고, 정상 실행 가능한 환경에서 위 결과를 얻었습니다.</p>
    <details><summary>실제 설치된 주요 패키지 보기</summary>{table(["패키지","본 venv에서 확인한 버전"],version_rows,"compact")}<p class="small">yt-dlp가 Python 패키지로 없다는 사실은 기능 부재를 뜻하지 않습니다. 이 앱은 이웃 youtube-downloader의 exe 또는 PATH도 조회합니다. Qwen TTS 전용 venv 패키지는 이 표의 범위 밖입니다.</p></details>
    '''))

    strengths = [
        ("기존 자막이 있으면 계산을 생략", "로컬/내장 자막·YouTube CC를 먼저 쓰고, 이미 번역된 자막은 번역도 생략하는 경로가 있습니다. 저사양에서 가장 큰 개선은 같은 품질의 입력을 다시 ASR하지 않는 것입니다."),
        ("시청 위치 중심의 처리", "선행 버퍼·미처리 구간·세대 ID·첫 청크 축소·탐색 우선순위를 갖췄습니다. 전체 파일 완성만 기다리는 제작 도구와 구별되는 기반입니다."),
        ("CPU/GPU를 나누는 기본 전략", "CPU ONNX TTS/화자 처리와 GPU ASR/번역의 역할 분리는 유지할 가치가 큽니다. Qwen GPU 더빙은 별도 워커·메모리 guard까지 구현돼 있습니다."),
        ("재생 품질도 직접 다룬다", "HLS/Range/ETag·호환 리먹스·미리보기 캐시·오디오 동기화·더킹은 단순 AI 호출 래퍼보다 깊습니다. 오버레이 이진 탐색, TTS 동일 요청 합치기, 503 폭주 방지 테스트도 있습니다."),
        ("실패와 재개를 의식한 저장", "세션 SQLite+zlib, WAL, 원자적 포터블 백업, 용어집/모델을 반영한 저장 키가 있습니다. 사용자 교정 보호와 undo도 이미 제품의 중요한 자산입니다."),
        ("작은 기능에도 회귀 근거가 있다", "VAD/분할·기존 자막·YouTube/HLS·Range·TTS·화자·저장·프로세스 수명 테스트를 갖췄습니다. 대체 엔진 실험을 할 때 현재 동작을 지켜 줄 기반입니다."),
    ]
    bars = ''.join(f'<div class="bar-row"><span>{esc(file)}</span><div class="bar-track"><div class="bar-fill" style="width:{lines[file]/max(lines[x] for x in ["ui/app.js","core/service/live_player_service.py","server.py"])*100:.1f}%"></div></div><span>{lines[file]:,}줄</span></div>' for file in ["ui/app.js","core/service/live_player_service.py","server.py"])
    body.append(section("architecture","03","현재 구조와 보존해야 할 강점","동작 흐름을 이해해야 최적화가 회귀를 만들지 않습니다.",f'''
    <div class="flow" role="img" aria-label="입력에서 기존 자막 우회 또는 ASR, 문맥 번역, 자막 이벤트와 더빙을 거쳐 재생 및 저장으로 이어지는 앱 구조"><div class="flow-grid"><div class="flow-node"><b>미디어 입력</b>로컬 경로 / 업로드<br>YouTube → yt-dlp<br>미리보기·HLS·Range</div><div class="flow-arrow">→</div><div class="flow-node"><b>선택적 인식·번역</b>기존 자막 있으면 ASR 우회<br>VAD → ASR → 분할·화자<br>캐시 → LLM → 선택적 검수</div><div class="flow-arrow">→</div><div class="flow-node"><b>시청·더빙·자산</b>SSE → 자막 피드·오버레이<br>CPU/GPU TTS → Web Audio<br>자막 / 무손실 병합 / 학습</div></div><div class="flow-bottom">공통 기반: 세대 ID·구간 추적 / 모델 레지스트리 / SQLite+zlib / 디스크·메모리 LRU / Windows Job Object / 공용 포트 헬퍼</div></div>
    <div class="grid2" style="margin-top:20px">{''.join(card(t,p) for t,p in strengths)}</div>
    <h3>구조적 비용은 핵심 파일에 집중돼 있다</h3><div class="mini-bars">{bars}<p class="small">실제 줄 수 비교입니다. 길이 자체가 버그나 저성능의 증거는 아닙니다. 기능이 한 상태 공간을 공유하기 때문에 변경 위험을 분리할 근거로 봐야 합니다.</p></div>
    {code_ref("core/service/live_player_service.py",3028,3039)}{code_ref("core/service/tts_dubbing_service.py",166,192)}
    '''))

    perspectives = [
        ("시청자", "‘내가 보고 있는 장면’이 가장 중요", "전체 완료율보다 지금부터 연속으로 준비된 자막·음성 길이, 탐색 후 복귀 시간, 들리는 원음/더빙 비율이 중요합니다. ‘영상은 재생되는데 말이 이해되지 않는 시간’을 줄여야 합니다."),
        ("저사양 사용자", "초기 다운로드·메모리·전력도 성능", "모델을 여러 개 켜지 않고 먼저 CC·번역 자막을 활용해야 합니다. CPU에서 조용히 동작하는 모드와, 처리 속도가 재생을 못 따라갈 때 미리 준비하는 모드가 필요합니다."),
        ("번역가·자막 편집자", "맞는 의미를 고칠 수 있어야 한다", "ASR 확신과 번역 초안/검수를 구분하고 숫자·고유명사·생략·존댓말을 검수할 수 있어야 합니다. 모델이 ‘검수됨’이라고 해서 사람이 확인한 상태로 읽혀서는 안 됩니다."),
        ("더빙 청취자", "목소리보다 먼저 시간과 가독성", "대사를 끝까지 읽는 것과 영상에 맞춰 말하는 것은 충돌할 수 있습니다. 지연이 늘면 짧게 다시 번역하거나 의도적인 누락/지연 정책을 선택해야 합니다. 성우 복제는 그다음입니다."),
        ("언어 학습자", "사전에서 복습으로 연결", "단어 저장과 Anki/CSV 내보내기·쉐도잉·A-B 반복이 이미 있습니다. 다음 가치는 장면 오디오/이미지, 발음·원문·문맥이 붙은 카드, 알고 있는 단어 반영처럼 학습 루프를 연결하는 데 있습니다."),
        ("성능 엔지니어", "처리율과 마감 시간은 별개", "토큰/초나 총 RTF가 좋아도 첫 자막·seek p95가 나쁘면 플레이어는 느립니다. 작업별 대기 시간·낡은 작업에 쓴 연산·중복 모델 상주·CPU 스레드 경합을 함께 계측해야 합니다."),
        ("유지보수자", "폴백마다 비용과 계약이 생긴다", "현재의 여러 어댑터·재시도·회복 로직을 한 번에 재작성하지 말고, 이벤트/세그먼트 계약부터 고정해야 합니다. 작은 회귀를 막을 수 있는 상태 모델·로그·버전 관리가 우선입니다."),
        ("배포자", "로컬과 오프라인·배포 가능은 다르다", "로컬 합성이라도 최초 모델 다운로드·YouTube·사전 API·선택적 원격 번역은 네트워크를 씁니다. 외부 전송 범위, 설치 용량, 모델 조건, 상류 중단 시 재설치가 설명되어야 제품이 됩니다."),
    ]
    body.append(section("perspectives","04","여덟 가지 시선으로 본 제품","동일한 기능도 사용 목적에 따라 가치와 비용이 바뀝니다.",'<div class="grid2">'+''.join(card(t,p,e) for e,t,p in perspectives)+'</div>'))

    findings_html = ''.join(finding_card(f) for f in FINDINGS)
    body.append(section("findings","05",f"{len(FINDINGS)}개 발견 사항과 개선 기준","P1은 우선 해결, P2는 핵심 경험·확장성 개선, P3는 구조·안내 정리입니다. 배포 조건은 별도 표기했습니다.",f'''
    <div class="filters"><label class="sr-label" for="findingSearch">발견 사항 검색</label><input id="findingSearch" type="search" placeholder="예: 캐시, CPU, 화자, 탐색, 라이선스" aria-label="발견 사항 검색"><select id="priorityFilter" aria-label="우선순위 필터"><option value="all">모든 우선순위</option><option>P1</option><option>P2</option><option>P3</option></select><select id="evidenceFilter" aria-label="검증 유형 필터"><option value="all">모든 검증 유형</option><option value="재현">재현한 문제</option><option value="코드">코드 확인·추론</option><option value="제안">설계 제안</option></select><button id="resetFilters" type="button">초기화</button></div>
    <p id="findingCount" class="readline" role="status" aria-live="polite">전체 {len(FINDINGS)}개 표시</p><div class="finding-grid">{findings_html}</div><p id="noFindings" class="no-results" hidden>조건에 맞는 항목이 없습니다. 검색어나 필터를 바꿔 주세요.</p>
    '''))

    budget_rows = [
        ["첫 번역 자막", "입력 준비 + 필요한 오디오 + 언어 판별/ASR + 초벌 번역", "냉시작 모델 로드와 다운로드를 웜 처리와 분리. 기존 자막은 ASR 비용 제거. 초기 짧은 청크와 적은 그룹."],
        ["탐색 후 자막", "낡은 작업 종료 + 새 위치 추출/ASR/번역", "세대 ID만으로 해결되지 않는 FFmpeg·HTTP·모델 락 대기. 위치 우선 작업 큐와 취소 전파."],
        ["끊김 없는 시청", "생산 속도와 재생 소비 속도의 균형", "버퍼 부족 시 검수·백필·무거운 화자 분석을 유예. 여유 시 배치와 정확도 향상."],
        ["첫 더빙과 동기", "번역 확정 + 합성 + 다운로드/디코드 + 재생 예약", "TTS RTF, 문장 길이, 큐 지연. 변한 자막/성우의 캐시 무효화. 시작 지연과 말끝 초과를 별도 측정."],
        ["장편의 가벼움", "모델 상주 + 브라우저 DOM/오디오 + 큐 + 디스크", "GPU만이 아니라 프로세스/브라우저별 peak RAM, 누적 큐, SSD 쓰기, 디코더 점유와 에너지 확인."],
    ]
    tier_rows = [
        ["절약", "CPU-only / 작은 GPU에서 검증할 후보", "CC/기존 번역 우선 → 필요 시 small/int8 또는 SenseVoice/sherpa 실험. 4B 번역, CPU 고정 성우. 짧은 선행·검수/클론 기본 유예.", "처리율이 재생보다 느리면 짧은 사전 준비를 안내. 일본어 잡음·연기 품질 하한 확인."],
        ["균형", "6–8GB 이상 장치에서 시작해 교정", "기존 자막 우선, turbo/언어별 ASR+INT8 혼합 정밀도. 4B 번역, CPU TTS. 동시 슬롯 1–2부터 실측.", "4B가 더빙 길이·존댓말에서 실패한 문장만 상위 모델로 재처리. 실제 VRAM에 맞춰 결정."],
        ["정밀", "12–16GB 이상 장치에서 시작해 교정", "large-v3 또는 Qwen1.7B 후보, 12B 번역, 중요 구간 검수/정렬. GPU TTS는 자막 여유가 있을 때 선택.", "큰 모델도 겹침 발화·환각을 해결하지 못할 수 있음. 항상 모델 상주보다 메모리 여유·일정 준수 우선."],
    ]
    body.append(section("performance","06","더 빠르고 사양을 덜 타게 만드는 순서","수치 목표를 만들기 전에 시간을 어디에 쓰는지 나눠야 합니다.",f'''
    {table(["사용자가 느끼는 속도","주요 비용","먼저 바꿀 부분"],budget_rows)}
    <div class="formula">RTF = 처리 wall time / 처리한 미디어 길이<br>버퍼 변화율 ≈ 처리율(미디어 초/실제 초) − 재생 배속<br>첫 자막 지연 ≠ 전체 파일 처리 시간 ≠ 첫 더빙 지연</div>
    <p>오디오 추출·모델 warmup은 병렬화할 수 있어도, 같은 GPU에서 ASR·번역·TTS를 무제한 겹치면 메모리와 연산을 다툽니다. 단일 단계가 빨라진 것과 <b>영상이 덜 끊기는 것</b>을 같은 결과로 보고하면 안 됩니다.</p>
    <div class="grid2">{card("1. 계산을 생략", "기존 번역 → 믿을 수 있는 CC/내장 자막 → ASR 순으로 선택합니다. 사용자가 ASR로 다시 듣기를 원하면 원클릭으로 전환. 이미 구현한 빠른 경로를 자동 추천과 입력 신뢰도 판정으로 확장합니다.")}{card("2. 마감 시간이 있는 자원 배분", "현재 위치 초벌/더빙을 지연시키지 않도록 배치·검수를 줄입니다. 현재 처리율과 버퍼 길이를 보고 우선순위·배치 크기를 조절하고, 길게 독점하는 작업은 작은 단위로 끊습니다.")}{card("3. 모델을 필요한 만큼", "INT8·4B 후보는 전체 언어/콘텐츠 코퍼스로 비교합니다. 작은 모델 결과의 길이 초과·숫자 손실·빈 번역 같은 신호에만 상위 모델을 호출합니다. 신뢰 점수를 정답 확률로 오인하지 않습니다.")}{card("4. 메모리·브라우저·디스크까지", "레지스트리 단일화, 큐 상한, 피드 가상화, SQLite 배치, 프리뷰/영상/PCM 캐시 통합 용량 표시를 진행합니다. 현재 프리뷰 캐시는 별도로 최대 16GiB이며, ‘YouTube 캐시 1GB’가 앱 전체 상한은 아닙니다.")}</div>
    <h3>세 가지 실행 경험 제안</h3>{table(["프로필","후보 환경","초기 정책 제안","적용 전 확인"],tier_rows)}
    <div class="config-panel print-hide"><span class="eyebrow" style="color:#b8f0df">DECISION EXPLORER</span><h3>내 상황에서 먼저 줄일 비용</h3><div class="config-controls"><div><label for="hardware">하드웨어 상황</label><select id="hardware"><option value="cpu">CPU 또는 작은 GPU</option><option value="mid">6–8GB급 GPU</option><option value="high" selected>12–16GB 이상 GPU</option></select></div><div><label for="intent">주요 사용 목적</label><select id="intent"><option value="watch">자막으로 즉시 시청</option><option value="dub">한국어 더빙 청취</option><option value="finish">교정·내보내기 품질</option></select></div></div><div id="configOutput" class="config-output" role="status" aria-live="polite"></div><p class="small">정책 제안 도구입니다. 실제 장치를 측정하거나 설정을 바꾸지 않으며, 지원/속도 보장이 아닙니다.</p></div>
    <div class="callout warn"><h3>공식 벤치마크를 내 앱 숫자로 바꾸지 말 것</h3><p>faster-whisper 공식 표는 같은 Large-v2 작업에서 정밀도·배치가 VRAM/시간에 영향을 줌을 보여 줍니다. 이 앱의 large-v3+번역+더빙, 현재 GPU·언어·청크 설정과는 다릅니다. INT8이나 batch 증가를 ‘무조건 몇 배’라고 약속할 근거는 없습니다. {cite("fw")}{cite("ct2")}</p></div>
    '''))

    quality_rows = [
        ["ASR 원문", "en WER / ja·ko CER, 무음 분당 환각, 인명·숫자 오류", "재생 가능한 실제 표본과 사람이 정리한 정답. 대사·배경음·속삭임·연기·혼합 언어를 구분."],
        ["자막 타이밍", "시작/끝 오차 p50/p95, 단어 잘림, 누락·중복, 읽기 속도", "단어 정렬 정확도와 문장 노출 편안함을 분리. 고정 최대 글자 수만으로 합격시키지 않음."],
        ["번역 의미", "중대한 의미 오류/100큐, 누락·추가·숫자·용어·말투 일관성", "두 조건을 가린 한국어 사람 평가 + 자동 경고. COMET/MetricX 같은 참고 지표는 선택하되 자막 호흡을 대체하지 않음."],
        ["더빙", "TTS RTF, 첫 오디오, 시작 지연/말끝 초과, 잘림/누락/속도 상승률", "30초·5분·장편에서 누적 지연과 청취 피로 평가. 원본 연기와 목소리 유사성은 별도 점수."],
        ["화자", "DER/JER 참고, 같은 사람 ID 변경·다른 사람 병합·성우 오배정", "개별 인물 모드와 성별당 고정 모드를 별도 평가. 겹침 발화를 억지로 한 명에 정답 처리하지 않음."],
        ["사용자 교정", "편집 보존, 자동 업데이트 충돌, 복원·내보내기 일치", "원문/번역/타이밍/화자 필드별 버전과 ‘사람이 확정’ 상태를 유지."],
    ]
    body.append(section("quality","07","좋은 품질은 모델 이름 하나로 표현되지 않는다","원문 → 의미 → 시간 → 목소리 → 사람의 교정까지 이어지는 품질 계약이 필요합니다.",f'''
    {table(["품질 층","기록할 지표","평가 방식"],quality_rows)}
    <div class="grid2">{card("자막용 문장과 더빙용 문장을 분리", "이미 화면 텍스트와 TTS 낭독 정규화를 나눈 점은 좋습니다. 다음에는 같은 의미의 화면 번역·짧은 발화 번역을 따로 저장하고, 시간 초과 시 음성 배속만 올리기 전에 의미를 보존해 다시 짧게 쓰는 실험이 유효합니다.")}{card("재생에 들어간 결과는 함부로 바꾸지 않기", "draft → machine-refined → human-edited 상태에 세그먼트/필드 revision을 붙입니다. 현재 말하는 대사를 검수가 바꾸면 화면·음성은 기존 버전을 끝내고, 다음 합성·내보내기에 새 버전을 적용하는 정책이 필요합니다.")}{card("검수는 모든 문장보다 어려운 문장에", "Reflection 기본값은 이미 off입니다. 켠 경우에도 빈 번역·숫자 불일치·길이 초과·용어 충돌·저신뢰 ASR만 고르면 비용을 낮출 수 있습니다. 검수가 오히려 의미를 바꾸는 경우도 A/B로 기록합니다.")}{card("품질 경고는 사용자 행동과 연결", "‘검수 필요’ 큐를 클릭하면 원음 구간 반복·대안 번역·용어집 수정으로 이어지게 합니다. 정확하지 않은 단일 신뢰도 %보다 ‘숫자 차이/화자 불확실/말끝 초과’처럼 원인을 보여 주는 쪽이 유용합니다.")}</div>
    <div class="callout"><h3>두 개의 시간 기준을 제공할 것</h3><p>더빙 발화 기준 자막 잠금은 청취 일치에 좋지만 영상 장면과 점점 어긋날 수도 있습니다. ‘영상에 맞춤’과 ‘더빙에 맞춤’을 구분하고 지연량을 제한해야 합니다. TTS 테스트에는 과도한 지연 절단·오래된 큐 폐기가 이미 있습니다. 따라서 ‘모든 대사를 항상 완독하면서 지연도 0’이라는 동시 보장은 피해야 합니다.</p></div>
    <p>원문 인식과 화자 분리가 망가진 구간은 번역 LLM만 키워도 복구하기 어렵습니다. WhisperX도 겹침 발화·정렬 사전 밖 숫자/기호·화자 분리 한계를 명시합니다. 강제 정렬이나 분리 모델은 품질 도구이지만 정답 생성기는 아닙니다. {cite("whisperx")}{cite("pyannote")}</p>
    '''))

    comparisons = [
        ["SubStream Studio<br><span class='small'>현재 구현 기준</span>", "로컬/YouTube 시청 + 한국어 자막·더빙 + 일괄 제작·학습", "재생 위치 우선 처리, CPU TTS 기본, 교정/복원/다중 포맷과 통합", "자원 예산·재현성·정량 품질 평가를 제품 수준으로 고정", "앱 전체 라이선스 선언·포함 모델 BOM 정리 필요"],
        [cite("llplayer","LLPlayer"), "Windows 학습용 미디어 플레이어", "이중 자막·Whisper 양 엔진·문맥 번역·OCR·사전/사이드바", "가장 가까운 경쟁/사용성 기준. 재생 안정성·탐색·사전 흐름을 같은 영상으로 비교", "GPL-3.0; 직접 코드 통합 전 조건 검토"],
        [cite("videolingo","VideoLingo"), "번역 자막·더빙 제작 파이프라인", "문장 분할·용어집·번역/반영·Qwen ASR/정렬의 제작 흐름", "제작 품질과 분할 평가를 배울 대상. 매 순간 seek 반응성의 직접 비교 대상과는 범위 차이", "Apache-2.0 코드; 사용하는 모델/API는 별도"],
        [cite("videotrans","pyVideoTrans"), "동영상 언어 변환·더빙 제작", "여러 ASR/번역/TTS 및 단계별 수동 교정", "초벌에서 사람이 확정하고 내보내는 검수 UX·복구 흐름 참고", "GPL-3.0; 클라우드 엔진 선택 시 비용/외부 전송"],
        [cite("asbplayer","asbplayer"), "브라우저/확장 기반 자막 학습", "멀티미디어 카드·Anki/Yomitan·단어 상태·반복/자동 정지", "이미 있는 사전/단어장을 ‘복습까지 이어지는 경험’으로 연결할 기준", "AGPL-3.0-or-later, 일부 MIT; 서비스/통합 방식 검토"],
        [cite("subtitleedit","Subtitle Edit"), "정밀 자막 편집·ASR/OCR 작업", "편집 작업과 다양한 ASR 선택·설치 경로", "자동 생성 후 품질 확인, 형식별 내보내기와 오류 수정의 기준", "현재 공식 저장소 MIT. 외부 구성요소/모델은 별도"],
    ]
    body.append(section("comparison","08","유사 앱과 비교하면 어디에 서 있는가","공식 기능·구조 비교이며 동일 조건의 속도/품질 순위표는 아닙니다.",f'''
    {table(["대상","주요 목적","확인한 강점","내 앱에 적용할 관점","코드 조건/주의"],comparisons)}
    <div class="focus-quote">LLPlayer를 재생 경험의 기준으로,<br>VideoLingo·pyVideoTrans를 제작 품질의 기준으로,<br>asbplayer를 학습 루프의 기준으로 삼는 조합이 좋습니다.</div>
    <div class="grid2">{card("현재 차별점을 더 선명하게", "실시간 시청 중 한국어 더빙을 붙이면서 CPU 자원을 활용하고, 필요한 장면부터 자막을 준비하는 흐름을 더 매끈하게 만드는 것이 좋습니다. 기능 조합의 가치가 있다는 판단이지, 다른 앱이 그 기능을 절대 제공하지 않는다는 주장이나 시장 독점성 증명은 아닙니다.")}{card("비교할 때 결과 단위를 맞추기", "같은 영상/언어/모델/정밀도에서 재생형은 첫 자막·seek 지연·버퍼 부족 시간, 제작형은 완료 시간·편집량·최종 결과 품질, 학습형은 조회→저장→복습까지의 행동 수를 비교합니다. 지원 목록의 길이나 GitHub 별 개수로 승자를 정하지 않습니다.")}</div>
    <p class="small">대상 앱을 설치하거나 실제 처리 작업을 실행하지 않았습니다. 문서에 확인되지 않은 기능은 ‘없음’으로 단정하지 않았으며, 오픈소스 코드는 참고·프로토콜 연동·직접 복사에 따라 검토 범위가 달라집니다.</p>
    '''))

    techs = [
        ("keep","기존·유지/강화","faster-whisper + CTranslate2", "현재 GPU 경로는 계속 기준선으로 유지. INT8, turbo/영어 distil, beam/batch 조절을 같은 코퍼스에서 분리 평가합니다. INT8은 코드에 부분 적용돼 있으므로 ‘새로 붙일 기술’보다 자동 정책을 개선할 대상입니다.", "언어·장치별 품질 저하와 batch VRAM 증가. CPU 최적화는 다른 실행 경로로 계측.", ["fw","ct2"]),
        ("keep","기존·활용 확대","TranslateGemma 4B / 12B", "이미 GGUF 매핑과 번역 프롬프트 경로가 있습니다. 새 어댑터보다 Gemma-3 12B 기준선과 4B의 문맥·구어체·시간 예산 준수 비교를 먼저 권합니다. 작은 모델로 빠르게 초벌, 어려운 문장만 상위 모델 재처리 실험.", "공식 일반 번역 평가 우위가 한국어 영상 대사·배속 더빙 우위를 보장하지 않음. 전용 템플릿/용어집/다문장 출력 적합성 검증.", ["translategemma"]),
        ("keep","기존·검증 확대","Qwen3-ASR 0.6B / 1.7B + Aligner", "현재 -hf 모델과 Transformers 네이티브 어댑터가 있습니다. 2026-06-26 네이티브 지원 이후 경로를 실제 환경과 맞춰 검증하고, 0.6B의 속도/인식 품질 및 필요한 구간만 정렬하는 정책을 실험합니다.", "추가 aligner 상주·혼합 언어·컴파일 초기 비용·패키지 요구 버전. 논문 숫자를 본 앱 수치로 대체하지 않음.", ["qwen-asr"]),
        ("keep","기존·공급 고정","Supertonic-3 CPU ONNX", "현재 기본 TTS의 가벼운 방향은 타당합니다. 공식 상류는 보관 상태이므로 검증된 코드·가중치 snapshot과 음성 파일을 고정하고, 실제 한국어 숫자/약어/장문 낭독의 품질 회귀 세트를 갖추는 일이 먼저입니다.", "보관 처리 자체가 설치된 모델의 즉시 고장을 뜻하지 않음. 샘플 코드와 모델 조건이 다르며 장기 버그 수정은 스스로 책임질 수 있어야 함.", ["supertonic","supertonic-model"]),
        ("keep","기존·정밀 옵션","Qwen3-TTS / Faster-Qwen3 워커", "이미 고정 성우와 원음 클론, 전용 venv·공유 워커·VRAM guard를 구현했습니다. CPU TTS와 청취 A/B 후 정밀 모드·완성 후 렌더에 우선 적용하고, 실시간에서는 일정 여유에 따라 사용합니다.", "GPU ASR/LLM와 경쟁·모델 교체 지연·커뮤니티 가속 런타임 버전 고정. 새로 도입했다고 쓰지 않고 현재 구현의 성숙도를 평가해야 함.", ["qwen-tts"]),
        ("experiment","우선 실험","ONNX Runtime 스레드·spinning 제어", "TTS는 이미 코어 수에 따라 2–6개, 화자 모델은 2개 스레드 등 제한이 있습니다. 개별 제한에서 더 나아가 전체 CPU 예산·세션별 스레드 풀·유휴 spinning을 점검하면 영상 디코딩과 경합/전력을 줄일 여지가 있습니다.", "spinning을 끄면 응답 지연이 늘 수도 있음. 현재 ORT/SDK가 노출하는 옵션만 적용하고 저전력/최저 지연 프로필을 따로 계측.", ["ort"]),
        ("experiment","우선 실험","sherpa-onnx + SenseVoiceSmall", "NVIDIA 의존을 줄이는 CPU/ONNX 경로 후보. 작은 다국어 ASR을 별도 어댑터로 붙여 일·영·한 실제 콘텐츠를 비교합니다. 배포 시 대형 torch 없이 쓸 수 있는 경로의 설치 크기도 평가합니다.", "모델별 단어 타이밍·구두점·음악/연기·혼합 발화 품질 확인. sherpa 런타임의 조건과 SenseVoice 가중치의 별도 조건을 혼동하지 않음.", ["sherpa","sensevoice","sensevoice-model"]),
        ("experiment","우선 실험","whisper.cpp · Vulkan / CPU", "AMD·Intel 등 다른 GPU/CPU를 위한 하드웨어 폭 확장 후보. 기존 AsrEngineInterface 아래 CLI/라이브러리 어댑터를 두면 현재 GPU 기준선을 유지하며 시험할 수 있습니다.", "Windows 빌드·배포 파일·드라이버·단어 정렬·양자화 품질을 실제로 검증해야 함. Vulkan 지원이 특정 PC에서 빠르다는 증거는 아님.", ["wcpp"]),
        ("experiment","표적 품질 실험","WhisperX / stable-ts / pyannote community-1", "전체 실시간 경로 교체보다 타이밍/화자 문제가 큰 구간의 오프라인 검수 기준 또는 선택적 후처리로 사용합니다. community-1의 exclusive diarization은 텍스트-화자 매핑을 단순하게 하는 참고점입니다.", "추가 모델/VRAM·언어별 정렬 모델·겹침 발화 한계. community-1 접근 동의와 CC-BY-4.0 확인. exclusive 출력은 실제 동시 발화를 없애는 기술이 아님.", ["whisperx","stablets","pyannote"]),
        ("experiment","최신 세대 탐색","Gemma 4 작은 모델 / 음성 입력", "현재 공식 모델 카드는 E2B/E4B/12B 계열의 음성 입력과 다국어 기능을 설명합니다. 작은 텍스트 번역 모델로 기존 엔진과 A/B하거나, 음성→번역 텍스트 연구 경로로 제한 실험할 가치가 있습니다.", "기존 Gemma-3용 고정 llama 바이너리·템플릿에 자동 호환된다고 가정할 수 없음. 한국어 자막 품질·단어 타이밍·기동 비용·생각 토큰 출력을 검증한 뒤 채택.", ["gemma4"]),
        ("watch","중장기 연구","SimulStreaming · AlignAtt / LocalAgreement", "마이크·생방송처럼 미래 음성을 알 수 없는 진짜 스트리밍을 목표로 할 때, ‘얼마나 듣고 언제 텍스트를 확정할지’ 정책을 배울 수 있습니다. 현재 VOD 선행 버퍼와 목적이 달라 별도 실험 가지가 적합합니다.", "Whisper 자체 번역 경로가 한국어 목표를 바로 해결한다고 가정하지 않음. 원문 확정 정책과 별도 한국어 번역 결합·지연/품질 곡선을 평가.", ["simul"]),
        ("watch","중장기 연구","SeamlessStreaming / Hibiki 직접 음성 번역", "ASR→번역→TTS의 일부 오류 누적과 지연을 줄일 미래 구조 참고. 발화 내용과 타이밍을 한 흐름에서 다루는 연구 방향은 중요합니다.", "SeamlessStreaming 모델은 CC-BY-NC-4.0. Hibiki README는 프랑스어→영어만 명시하므로 한국어 앱의 즉시 대체 후보가 아닙니다. 편집 가능한 자막·용어집·정밀 타임코드 유지도 미해결.", ["seamless","hibiki"]),
    ]
    tech_html=''
    for status,label,title,benefit,caution,refs in techs:
        tech_html+=f'<article class="tech-card" data-tech="{status}"><span class="chip {status}">{label}</span><h3>{title}</h3><p>{benefit}</p><p><b>도입 조건·비용</b> {caution}</p>{" ".join(cite(s) for s in refs)}</article>'
    body.append(section("technology","09","기술을 늘리기보다 채택 기준을 분명하게","2026-11-16 조회한 공식 자료 기준. 이미 앱에 있는 기술과 신규 후보를 구분했습니다.",f'''
    <div class="callout warn"><h3>가장 중요한 최신 변화: 기본 TTS 상류의 지원 종료</h3><p>기존 supertone-inc/supertonic 주소는 보관 조직으로 이동하며, 공식 저장소는 2026-09-09 archive와 개발·지원 종료를 명시합니다. 설치된 CPU TTS를 곧바로 버릴 이유는 아니지만, 재설치 가능한 snapshot·해시·모델 보관과 교체 가능한 계약은 우선순위가 높습니다. {cite("supertonic")}</p></div>
    <div class="filters print-hide"><label for="techFilter">기술 목록</label><select id="techFilter"><option value="all">전체 12개 묶음</option><option value="keep">기존 기술 · 유지/강화</option><option value="experiment">도입/개선 실험</option><option value="watch">중장기 연구</option></select><span id="techCount" class="small" role="status" aria-live="polite">12개 표시</span></div><div class="tech-grid">{tech_html}</div>
    <div class="callout"><h3>선택 기준</h3><p>현재 기준선보다 <b>한국어 의미 품질·타이밍·처리율·피크 RAM/VRAM·설치 용량·유지보수</b> 중 무엇이 좋아지는지 선언하고 시작해야 합니다. 최신 모델을 모두 동시에 붙이는 계획보다, 작은 후보 2–3개를 동일 실험으로 탈락시키는 방식이 효율적입니다.</p></div>
    '''))

    steps = [
        ("A · 신뢰성 기반 정리", "F01 파일 오인, F02 문맥 캐시, F03 중복 실행, F05 장치 전환을 먼저 수정. 모델/런타임 manifest와 라이선스 목록을 정리합니다.", "출구: 4개 재현 프로브가 의도한 안전 동작으로 바뀌고, 기존 회귀 279개 유지. 기존 서버 PID/작업을 보존하는 중복 실행 확인."),
        ("B · 계측과 상태 계약", "단계별 span/대기 시간·peak 메모리·이벤트 큐 길이·버퍼 고갈을 기록. segment_id/revision/edit mask·연속 완료 구간·복원 스키마를 정합니다.", "출구: 동일 입력/설정의 결과를 비교할 수 있고, seek/교정/재시작 이후 상태가 설명 가능. 개인정보 없는 진단 묶음 생성."),
        ("C · 자원 조율과 가벼운 화면", "공유 모델 풀·우선순위/취소·bounded 큐·검수 유예·피드 가상화·DB 배치로 낡은 작업과 누적 비용을 줄입니다.", "출구: 장편/느린 소비자/반복 seek에서 RAM·큐·취소 지연이 상한에 수렴. 저사양 후보에서도 재생 지연이 감소."),
        ("D · 모델·품질의 선택적 향상", "TranslateGemma4B, INT8/turbo, Qwen0.6B, CPU/ONNX 후보를 A/B. 어려운 구간만 재인식/정렬/상위 번역. 더빙은 길이 재작성과 교정 고정 정책을 검증합니다.", "출구: 사전 정한 의미 오류/타이밍 하한을 유지하며 성능/메모리 개선 확인. 결과가 나쁜 후보는 기본값에 넣지 않음."),
        ("E · 배포 가능한 제품 경험", "절약/균형/정밀 자동 추천, 읽기 쉬운 상태·외부 전송 안내·초기 설치·업데이트/롤백·진단을 정리합니다. 기존 단어장/학습 루프를 다듬습니다.", "출구: 빈 Windows 설치 및 오프라인 재실행 성공, 선택한 하드웨어 등급에 대한 지원표·검증 결과·제약을 함께 제공."),
    ]
    plan=''.join(f'<li><input type="checkbox" class="plan-check" id="plan-{i}" aria-label="{esc(t)} 완료 표시"><div><h3><label for="plan-{i}">{t}</label></h3><p>{p}</p><p style="margin-top:9px"><b>{gate}</b></p></div></li>' for i,(t,p,gate) in enumerate(steps,1))
    body.append(section("roadmap","10","다음 다섯 단계와 완료 조건","일정은 개발 인원과 실험 결과에 따라 달라집니다. 순서와 출구 기준을 우선 제안합니다.",f'''
    <p class="readline print-hide" id="planText">0 / 5 단계 검토 완료 표시 · 이 체크는 현재 문서 안에서만 동작합니다.</p><div class="plan-progress print-hide" aria-hidden="true"><div id="planProgress"></div></div><ol class="plan">{plan}</ol>
    <div class="grid2">{card("가장 먼저 구현할 한 묶음", "파일 동일성·캐시 문맥·중복 실행·장치 변경을 묶은 ‘결과 신뢰성’ 수정과 최소 성능 로그를 권합니다. 이 작업은 새로운 대형 모델 없이도 잘못된 결과·재처리·예상하지 못한 종료를 줄입니다.")}{card("지금 뒤로 미룰 것", "플레이어 전체 프레임워크 교체, 모든 모델 동시 탑재, 기본 GPU 음성 복제, 모든 문장 Reflection, 직접 음성 번역으로 전면 교체는 먼저 증명할 비용이 큽니다. 실험 가지로 유지하고 기본 시청 경로는 단순하게 만듭니다.")}</div>
    '''))

    experiment_rows = [
        ["E1 · 현 기준선", "같은 12개 클립: en 강의/대화, ja 강의/연기, ko 검증용·혼합 언어·잡음·침묵·동성 다인물. 30초/3분/10분을 섞고 별도로 2시간 장편.", "cold/warm 분리, 미디어와 모델 해시·디바이스·정밀도·버전·캐시 상태 고정. 사용자 동의 없는 외부 영상 전송 없음."],
        ["E2 · 작은 번역", "Gemma-3 12B 기준 vs TranslateGemma4B/12B. ASR 원문·타이밍을 고정해 번역만 바꾸기.", "한국어 중대 의미 오류·숫자·용어·존댓말·길이 초과와 첫/seek 지연·RAM/VRAM을 함께 비교. 상대 개선과 신뢰 구간 제시."],
        ["E3 · ASR 비용", "large-v3 FP16/INT8, turbo, 영어 distil, Qwen0.6B 후보. 번역은 끄거나 동일 결과 재사용.", "언어별 CER/WER·환각/누락·단어 타이밍 및 단계 RTF. 빔/배치/정렬을 한 번에 다 바꾸지 않음."],
        ["E4 · 자원 경쟁", "플레이어+배치+프로브, CPU TTS vs Qwen TTS, Reflection off/on, 반복 seek.", "peak VRAM·프로세스 RSS·생성 서버 수·GPU 대기·CPU threads·낡은 작업의 계산 시간. 작업은 마감 기준으로 평가."],
        ["E5 · 장편·장애", "10,000큐 피드·느린 SSE·빠른 장면 이동·네트워크 끊김/403·손상 미디어·디스크 부족·갑작스러운 종료.", "스냅샷 복구, 누락/중복, 교정 보존, 자식 프로세스 회수, 큐/RAM 상한, UI Long Task, 정확한 미완료 상태 표시."],
        ["E6 · 더빙 청취", "같은 번역의 CPU/GPU TTS, 정규화·steps·속도·문장 길이 정책 비교. 조건을 숨긴 한국어 청취.", "읽기 정확도·자연스러움·시작/끝 오차·30분 누적 drift·잘림/누락/과속 빈도. 음색 유사성은 별도 기록."],
        ["E7 · 설치와 학습 UX", "깨끗한 Windows/오프라인, CPU-only 프로필, 키보드만 사용, 파일 열기→더빙→교정→저장→단어 복습.", "첫 실행 성공률·설치 크기·총 다운로드·복구 시간·설명 없이 완료한 행동 수. 사양별 실제 지원표 작성."],
    ]
    targets = [
        ["정확성", "잘못된 파일 선택 0건 / 편집 필드 자동 덮어쓰기 0건 / 완료 구간의 숨은 공백 0건", "출시 기본 계약. 합성 자료와 실제 샘플로 모두 확인."],
        ["체감 지연", "기준선 대비 warm 첫 자막·seek p95 개선, 동시에 중대 의미 오류 증가 없음", "절대 몇 초 목표는 기준선 수집 후 장치 등급별 확정."],
        ["낮은 사양", "동일 품질 하한에서 peak RAM/VRAM 감소와 처리율 개선 중 적어도 하나 증명", "양자화만 켜고 품질/메모리 증거 없이 성공으로 처리하지 않음."],
        ["지속성", "장편에서 메모리·큐가 제한 안에 수렴하고, 종료/복원 후 자산 일치", "측정 시간·사전 warm 상태·브라우저 프로세스 범위를 명시."],
    ]
    body.append(section("experiments","11","개선이 실제로 좋아졌는지 증명하는 실험","새 모델이나 설계를 채택하기 전에 비교 표본과 통과 조건을 고정합니다.",f'''
    {table(["실험","통제할 비교","판정 근거"],experiment_rows)}
    <h3>성능 숫자보다 먼저 정할 합격선</h3>{table(["구분","제안하는 합격 방향","해석"],targets)}
    <p>표본당 warm 5회 이상 반복으로 시작하되 순서를 섞고 평균뿐 아니라 p50/p95·최악 사례를 남깁니다. 사람 평가는 가능하면 언어를 이해하는 평가자 둘 이상이 조건을 가린 채 비교합니다. 작은 표본의 승패를 전체 언어·장치에 일반화하지 않습니다.</p>
    <div class="formula">권장 로그 필드: run_id, media_hash, model_revision, profile,<br>stage, queue_wait_ms, compute_ms, generation_id, cancelled,<br>buffer_ahead_sec, peak_ram_mb, peak_vram_mb, cue_revision,<br>cache_hit_scope, tts_start_drift_ms, overrun_ms</div>
    <p class="small">로그에는 API 키·원격 토큰·사용자 영상 전체 경로·대사 원문을 기본으로 남기지 않습니다. 필요 시 사용자가 확인할 수 있는 로컬 진단 파일로 분리합니다.</p>
    '''))

    source_html=''.join(f'<li id="source-{key}"><a href="{url}" target="_blank" rel="noopener noreferrer">{title} ↗</a><p>{desc}</p></li>' for key,title,url,desc in SOURCES)
    commands = r'''# Workspace root
apps/substream-studio/.venv/Scripts/python.exe -m pytest tools/port-registry/test_port_registry.py -v
node --test apps/substream-studio/tests/test_overlay_speaker.cjs apps/substream-studio/tests/test_tts_dubber.cjs apps/substream-studio/tests/test_player_audio.cjs

# apps/substream-studio working directory
.venv/Scripts/python.exe -m pytest -q --disable-warnings --tb=short

# Synthetic review probes / report rebuild (workspace root)
apps/substream-studio/.venv/Scripts/python.exe reports/substream-studio-review-2026-11-16/review_probes.py
apps/substream-studio/.venv/Scripts/python.exe reports/substream-studio-review-2026-11-16/build_report.py'''
    body.append(section("sources","12","공식 출처와 로컬 재현 자료","외부 자료 조회일: 2026-11-16, Asia/Seoul. 확인되지 않은 출시일·성능·기능 부재는 확정하지 않았습니다.",f'''
    <div class="callout"><h3>이 보고서의 근거 수준</h3><p>로컬 코드와 테스트는 현재 워크스페이스 스냅샷, 외부 기술/유사 앱은 아래 1차 출처에 근거합니다. 공개 벤치마크는 저자의 환경 결과이며, 이 PC에서 비교 실측한 결과가 아닙니다. 설계 권고와 예상 효과는 보고서 작성자의 추론입니다.</p></div>
    <div class="grid2">{card("로컬 근거 파일", '<a href="audit-evidence.json">audit-evidence.json</a>: 검토 파일 107개의 줄 수·SHA-256·설치 버전과 4개 프로브 결과.<br><a href="review_probes.py">review_probes.py</a>: 임시 파일·모형 엔진으로 동작 재현.<br><a href="frontend-evidence.json">frontend-evidence.json</a> / <a href="frontend_qa.cjs">frontend_qa.cjs</a>: 실제 화면·합성 자막 검증.<br><a href="build_report.py">build_report.py</a>: HTML 생성 소스. 스크린샷도 내장되어 보고서 단독으로 열립니다.')}{card("코드 스냅샷", "확인 당시 Git HEAD: 1f4a0b2. 시작 시 워킹트리는 깨끗했고 산출물은 reports 아래에만 작성했습니다. 보고서의 코드 근거는 파일명·줄 번호·발췌를 함께 싣습니다. 파일 이동/후속 수정으로 줄 번호가 바뀌면 manifest 해시와 비교하세요.")}</div>
    <details style="margin:20px 0"><summary>테스트·프로브 재현 명령</summary><pre class="formula"><code>{esc(commands)}</code></pre></details>
    <ol class="source-list">{source_html}</ol>
    <div class="callout warn"><h3>배포 전에 확인할 자료</h3><p>audEERING의 비상업 조건, Supertonic 모델 조건, 커뮤니티 변환본·가속 런타임의 조건과 실제 배포 방식은 구체 아티팩트 기준으로 확인해야 합니다. GPL/AGPL 표기는 직접 통합 시 검토 사항이며, 같은 기능을 자체 구현하거나 아이디어를 참고했다는 사실만으로 위반을 뜻하지 않습니다.</p></div>
    '''))

    js = r'''
    (()=>{
      const $=id=>document.getElementById(id);
      const cards=[...document.querySelectorAll('.finding')];
      function applyFindings(){
        const q=$('findingSearch').value.trim().toLocaleLowerCase();
        const p=$('priorityFilter').value,k=$('evidenceFilter').value;
        let n=0;
        cards.forEach(card=>{
          const kind=card.dataset.kind;
          const evidenceOk=k==='all'||(k==='재현'?kind==='재현':k==='코드'?kind.includes('코드'):kind.includes('제안'));
          const show=(!q||card.textContent.toLocaleLowerCase().includes(q))&&(p==='all'||card.dataset.priority===p)&&evidenceOk;
          card.hidden=!show;if(show)n++;
        });
        $('findingCount').textContent=`전체 ${cards.length}개 중 ${n}개 표시`;
        $('noFindings').hidden=n>0;
      }
      ['findingSearch','priorityFilter','evidenceFilter'].forEach(id=>$(id).addEventListener('input',applyFindings));
      $('resetFilters').addEventListener('click',()=>{$('findingSearch').value='';$('priorityFilter').value='all';$('evidenceFilter').value='all';applyFindings();});
      function revealAnchor(){
        const target=document.getElementById(location.hash.slice(1));
        if(target?.classList.contains('finding')&&target.hidden){$('resetFilters').click();target.scrollIntoView();}
      }
      window.addEventListener('hashchange',revealAnchor);
      $('techFilter').addEventListener('change',()=>{let n=0;document.querySelectorAll('[data-tech]').forEach(c=>{c.hidden=$('techFilter').value!=='all'&&c.dataset.tech!==$('techFilter').value;if(!c.hidden)n++;});$('techCount').textContent=`${n}개 표시`;});
      document.querySelectorAll('.plan-check').forEach(c=>c.addEventListener('change',()=>{const n=[...document.querySelectorAll('.plan-check')].filter(c=>c.checked).length;$('planText').textContent=`${n} / 5 단계 검토 완료 표시 · 현재 문서에만 반영됩니다.`;$('planProgress').style.width=`${n*20}%`;}));
      const hardware={cpu:['절약','기존 자막 활용 → 작은 ASR/INT8 후보 → 4B 번역 → CPU 고정 성우.','재생을 따라가지 못하면 짧게 사전 처리하는 경험을 먼저 제공합니다.'],mid:['균형','INT8/turbo 후보와 4B 번역, CPU TTS부터 시험하고 슬롯·배치를 제한합니다.','ASR와 LLM의 동시 상주보다 남은 VRAM과 현재 버퍼를 우선합니다.'],high:['정밀 선택 가능','large-v3/12B 기준선을 유지하면서 어려운 구간만 정밀 처리합니다.','16GB에서도 ASR·LLM·GPU TTS 전부의 무조건 동시 실행은 검증이 필요합니다.']};
      const intent={watch:'시청 목적: 첫 자막과 seek 복귀가 우선입니다. 검수·백필은 버퍼가 충분할 때 실행합니다.',dub:'더빙 목적: 한국어 문장 길이·TTS 준비 시간·누적 지연을 먼저 봅니다. GPU 클론은 자막 여유가 있을 때 선택합니다.',finish:'제작 목적: 전체 처리율과 최종 의미/타이밍·교정 보존을 우선합니다. 정밀 정렬과 Reflection은 선택적으로 사용합니다.'};
      function updateConfig(){const h=hardware[$('hardware').value];$('configOutput').replaceChildren();const strong=document.createElement('strong');strong.textContent=`권장 시작점: ${h[0]}`;const a=document.createElement('p');a.textContent=h[1];const b=document.createElement('p');b.textContent=intent[$('intent').value];const c=document.createElement('p');c.textContent=h[2];$('configOutput').append(strong,a,b,c);}
      ['hardware','intent'].forEach(id=>$(id).addEventListener('change',updateConfig));updateConfig();
      let printDetails=[],printHidden=[];
      function beforePrint(){printDetails=[...document.querySelectorAll('details')].map(d=>[d,d.open]);printDetails.forEach(([d])=>d.open=true);printHidden=[...document.querySelectorAll('.finding[hidden],[data-tech][hidden]')];printHidden.forEach(c=>c.hidden=false);}
      function afterPrint(){printDetails.forEach(([d,open])=>d.open=open);printHidden.forEach(c=>c.hidden=true);printDetails=[];printHidden=[];}
      window.addEventListener('beforeprint',beforePrint);window.addEventListener('afterprint',afterPrint);
      $('printButton').addEventListener('click',()=>window.print());
      if('IntersectionObserver' in window){const observer=new IntersectionObserver(entries=>{entries.forEach(e=>{if(e.isIntersecting){document.querySelectorAll('.nav a').forEach(a=>a.classList.toggle('active',a.hash===`#${e.target.id}`));}});},{rootMargin:'-10% 0px -65% 0px'});document.querySelectorAll('.report-section').forEach(s=>observer.observe(s));}
      applyFindings();revealAnchor();
    })();
    '''
    result=f'''<!DOCTYPE html>
    <html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="color-scheme" content="light"><meta name="description" content="SubStream Studio 소스·검증·유사 앱·최신 기술에 근거한 심층 리뷰와 개선 로드맵"><title>SubStream Studio · 심층 리뷰와 진화 로드맵</title><style>{CSS}.sr-label{{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}}</style></head>
    <body><a class="skip" href="#main">본문으로 건너뛰기</a><div class="layout"><aside class="sidebar"><div class="wordmark">SUBSTREAM<br>STUDIO<span>DEEP REVIEW / 2026</span></div><nav class="nav" aria-label="보고서 목차">{nav_html}</nav><button type="button" id="printButton">전체 인쇄 · PDF 저장</button><p class="sidebar-note">2026.11.16 · Asia/Seoul<br>소스 리뷰 + 격리 검증 + 기술 조사<br>오프라인 단일 HTML<br><br>앱 수정 없이 리뷰 산출물만 작성<br>실측·추론·제안을 분리</p></aside><main id="main"><header class="hero"><span class="eyebrow">ENGINEERING × PRODUCT × RESEARCH</span><h1>더 빠르게, 더 가볍게.<br><em>좋은 자막과 더빙을</em><br>지속해서 만드는 앱으로.</h1><p>start_substream_studio.bat에서 시작해 처리 파이프라인·재생·저장·배포까지 살펴본 SubStream Studio 심층 리뷰. 현재의 강점, 재현한 문제, 비교할 앱, 채택할 기술과 실험 우선순위를 연결했습니다.</p><div class="hero-meta"><span>검토 기준일 2026.11.16</span><span>{len(FINDINGS)}개 발견 사항</span><span>유사 앱 5개 + 현재 앱</span><span>12개 기술 묶음</span></div></header><p class="intro-take">지금의 앱은 기능이 부족해서만 느려지는 구조가 아닙니다.<br>필요한 계산부터 하고, 결과를 정확히 재사용하고, 작업끼리 기다리는 시간을 줄일 때 더 크게 진보할 수 있습니다.</p><noscript><p class="noscript">JavaScript가 꺼져 있어 검색·필터·정책 선택 도구는 사용할 수 없습니다. 본문·근거·출처는 모두 HTML에 포함돼 있으며 읽을 수 있습니다.</p></noscript>{''.join(body)}<footer class="footer">SubStream Studio deep review · 2026-11-16 · 로컬 코드와 공식 출처에 근거한 독립 검토.<br>성능 개선률·한국어 품질 순위·저사양 지원은 후속 실험으로 확정해야 합니다. 보고서에는 사용자 미디어/대사·비밀키를 포함하지 않았습니다.</footer></main></div><script>{js}</script></body></html>'''
    output=HERE / "substream-studio-deep-review.html"
    output.write_text(result,encoding="utf-8")
    print(json.dumps({"html":str(output),"bytes":output.stat().st_size,"findings":len(FINDINGS),"sources":len(SOURCES),"sections":len(nav),"source_file_lines":{k:lines[k] for k in ['ui/app.js','core/service/live_player_service.py','server.py']}},ensure_ascii=False))


if __name__=="__main__":
    build()
