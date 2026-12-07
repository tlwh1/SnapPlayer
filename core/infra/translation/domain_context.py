"""영상 제목·설명·대사 맥락 기반 주제/도메인 추론 및 다의어 어휘 가이드 생성기.

ACL 2025 *Movie-meta Subtitle Translation* 및 *SubDocTrans* 연구에서 검증된
'전역 주제·장르 메타데이터 프롬프트 접지(Grounding)'를 0ms 휴리스틱으로 경량 구현해,
문장 단위 번역 시 문맥을 잃고 직역(fast lens->빠른 렌즈, glass->유리, stock->재고 등)하는 현상을 방지합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Optional, Sequence


@dataclass(frozen=True)
class WordSenseAnchor:
    """도메인 특화 다의어 원어-한국어 선택 힌트."""

    term: str
    ko_hint: str
    src_pattern: re.Pattern[str]


@dataclass(frozen=True)
class DomainProfile:
    """특정 영상 주제 도메인의 언어·어휘 가이드."""

    domain_id: str
    label_en: str
    label_ko: str
    keywords_re: re.Pattern[str]
    anchors: tuple[WordSenseAnchor, ...]
    style_hint_ko: str = ""


def _anchor(term: str, regex: str, ko_hint: str) -> WordSenseAnchor:
    return WordSenseAnchor(term=term, ko_hint=ko_hint, src_pattern=re.compile(regex, re.IGNORECASE))


DOMAIN_PROFILES: tuple[DomainProfile, ...] = (
    DomainProfile(
        domain_id="photography_video",
        label_en="Photography & Filmmaking",
        label_ko="사진·영상 촬영",
        keywords_re=re.compile(
            r"\b(?:camera|cameras|lens|lenses|prime\s+lens|wide[\s\-]+angle|telephoto|aperture|shutter|iso|exposure|"
            r"bokeh|fujifilm|fuji|leica|sony|canon|nikon|lightroom|photoshop|raw|cinematic|"
            r"wide\s+open|depth\s+of\s+field|full[-\s]?frame|focal\s+length|metering|"
            r"tripod|tripods|ball\s+head|center\s+column|lens\s+hood|lens\s+collar|lens\s+foot|"
            r"arca[\s\-]?swiss|base\s+plate|quick\s+release|image\s+stabiliz\w*|silent\s+mode|"
            r"electronic\s+shutter|release\s+cable|exif|post[\s\-]?processing|evf|mirrorless|dslr|"
            r"nd\s+filter|polarizing\s+filter|focus\s+stacking)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("fast lens", r"\bfast\s+(?:prime\s+)?lens(?:es)?\b|\bfast\s+prime\b", "밝은 렌즈(조리개 개방치가 큰 렌즈, NEVER '빠른 렌즈')"),
            _anchor("wide angle lens", r"\bwide[\s\-]+angle(?:\s+lens(?:es)?)?\b", "광각 렌즈(NEVER '넓은 각도 렌즈')"),
            _anchor("telephoto lens", r"\btele\s*photo(?:\s+lens(?:es)?)?\b", "망원 렌즈(NEVER '텔레포토 렌즈')"),
            _anchor("prime lens", r"\bprime\s+lens(?:es)?\b", "단렌즈(NEVER '주요 렌즈')"),
            _anchor("depth of field", r"\bdepth\s+of\s+field\b", "피사계 심도"),
            _anchor("glass", r"\bglass\b", "렌즈/렌즈군(NEVER '유리')"),
            _anchor("body", r"\b(?:full[-\s]?frame\s+)?bod(?:y|ies)\b", "카메라 바디(NEVER '몸체')"),
            _anchor("wide open", r"\bwide\s+open\b", "최대 개방으로"),
            _anchor("shot", r"\bshots?\b", "촬영/사진/컷(NEVER '총격/주사')"),
            _anchor("crush blacks", r"\bcrush(?:ing|ed)?\s+(?:the\s+)?blacks\b", "블랙(암부) 뭉개짐"),
            _anchor("stop", r"\bstops?\b", "스탑(노출 단위)"),
            _anchor("noise", r"\bnoise\b", "노이즈/입자감"),
            _anchor("tripod", r"\btri\s*pods?\b", "삼각대"),
            _anchor("knob", r"\bknobs?\b", "조절 노브/조임 노브(NEVER '조절 줄기')"),
            _anchor("hook", r"\bhook\b", "고리/가방 고리(NEVER '호크')"),
            _anchor("lens hood", r"\blens\s+hoods?\b", "렌즈 후드(NEVER '렌즈 헤드')"),
            _anchor("lens foot", r"\blens\s+(?:collar|foot)\b", "렌즈 칼라 / 렌즈 풋(NEVER '렌즈에 발')"),
            _anchor("retract", r"\bretract(?:s|ed|ing)?\b", "접다/집어넣다/길이를 줄이다(NEVER '거두어들이다')"),
            _anchor("silent mode", r"\bsil\s*ent\s+mode\b", "무음 모드(NEVER '실런트 모드')"),
            _anchor("image stabilization", r"\bimage\s+stabiliz\w*\b", "손떨림 방지(이미지 안정화)"),
            _anchor("EXIF", r"\bextended\s+ex(?:if|it)\s+data\b|\bexif\b", "EXIF 정보/데이터"),
            _anchor("Fuji / Fujifilm", r"\bfuji(?:film)?\b", "후지 / 후지필름(카메라 브랜드, NEVER '후지미/후지기' or untranslated 'Fuji')"),
            _anchor("mil focal length", r"\bmil\b", "mm(렌즈 초점거리 밀리미터, 예: 20 mil -> 20mm, NEVER '만 화소/밀리언')"),
            _anchor("walkaround lens", r"\bwalk[\s\-]?around\s+lens(?:es)?\b", "휴대용 렌즈/스냅용 렌즈(NEVER '보행용 렌즈')"),
            _anchor("medium format", r"\bmedium\s+format\b", "중형 포맷"),
            _anchor("miss (lens/aperture)", r"\bmiss(?:es|ed|ing)?\b", "아쉽다/그립다(기존 렌즈·조리개 성능을 아쉬워함, NEVER '놓치다')"),
            _anchor("post processing", r"\bpost[\s\-]+processing\b", "후보정/사진 보정"),
            _anchor("linear gradient", r"\blinear\s+gradients?\b", "선형 그라데이션(동일 명칭 일관 유지)"),
            _anchor("radial gradient", r"\bradial\s+gradients?\b", "방사형 그라데이션"),
            _anchor("texture", r"\btexture\b|\bbring\s+up\s+the\s+text\b", "텍스처(질감 슬라이더)"),
            _anchor("clarity", r"\bclar\s*ity\b", "명료도(클레어리티)"),
            _anchor("dehaze", r"\bde[\s\-]?haze\b|\bd\s+haze\b", "디헤이즈(안개 제거)"),
            _anchor("vibrance", r"\bvibranc?e\b|\bvibrants\b", "생동감(바이브런스)"),
        ),
        style_hint_ko="Prefer authentic photography/videography terminology (밝은 렌즈, 망원 렌즈, 삼각대, 조절 노브, 렌즈 후드, 손떨림 방지, 무음 모드).",
    ),
    DomainProfile(
        domain_id="science_physics",
        label_en="Physics, Astronomy & Science",
        label_ko="물리·천문·과학",
        keywords_re=re.compile(
            r"\b(?:physics|universe|galaxy|galaxies|cosmos|cosmic|astronomy|astrophysic\w*|quantum|relativity|"
            r"gravity|gravitational|dark\s+(?:matter|energy|halo)|proton|electron|neutron|"
            r"atom|atoms|particle|particles|photon|wavelength|spacetime|black\s+hole|milky\s+way|electromagnetic|"
            r"planet|planets|solar\s+system|neptune|uranus|saturn|jupiter|mars|venus|mercury|pluto|"
            r"ice\s+giant|gas\s+giant|dwarf\s+planet|orbit|methane|helium|hydrogen|oxygen|"
            r"super\s*critical|super\s*ionic|ions?|ionic|atmosphere|magnetic\s+field|magnetism|"
            r"spacecraft|telescope|magma|mantle|molten|nebula|comet|asteroids?)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("Neptune", r"\bneptune\b", "해왕성(천문 표준 명칭, NEVER '넵튠/네ptune/냅튠')"),
            _anchor("Pluto", r"\bpluto\b", "명왕성(NEVER '플루토')"),
            _anchor("Uranus/Saturn/Jupiter", r"\b(?:uranus|saturn|jupiter)\b", "천왕성 / 토성 / 목성(음차 금지)"),
            _anchor("Mercury/Venus/Mars", r"\b(?:mercury|venus|mars)\b", "수성 / 금성 / 화성(행성 문맥 음차 금지)"),
            _anchor("hydrogen", r"\bhydrogen\b", "수소(원소·과학 문맥, NEVER '하이드로젠')"),
            _anchor("supercritical", r"\bsuper\s*critical\b", "초임계(물질 상태, NEVER '완전 임계')"),
            _anchor("superionic ice", r"\bsuper\s*ionic(?:\s+ice)?\b", "초이온 / 초이온 얼음"),
            _anchor("rocky core", r"\brock(?:y)?\s+core\b", "암석 핵(NEVER '바위 핵심')"),
            _anchor("ice giant", r"\bice\s+giant\b", "얼음 행성/거대 얼음 행성"),
            _anchor("dwarf planet", r"\bdwar\s*f\s+planet\b", "왜소행성"),
            _anchor("educated speculation", r"\beducated\s+(?:speculation|guess)\b", "근거 있는 추측/합리적 추론(NEVER '교육된 추측')"),
            _anchor("normal matter", r"\bnormal\s+matter\b|\bordinary\s+matter\b", "일반 물질(한 영상 내 동일 명칭 일관 유지)"),
            _anchor("field", r"\bfields?\b", "장(중력장·전자기장·필드, 문맥 명확할 때 '힘' 대신 '장')"),
            _anchor("charge", r"\bcharg(?:e|es|ed)\b", "전하(NEVER '요금/충전/돌격')"),
            _anchor("mass", r"\bmass\b", "질량"),
            _anchor("state", r"\bstates?\b", "상태(양자/물리 상태)"),
            _anchor("core", r"\bcore\b", "중심핵/핵"),
            _anchor("disk", r"\bdisks?\b", "은하 원반"),
        ),
        style_hint_ko="Use standard Korean astronomical/physics terms (해왕성, 명왕성, 천왕성, 토성, 목성, 수소, 초임계, 암석 핵, 전하, 질량) — NEVER phonetic transliterations like 넵튠/플루토/하이드로젠.",
    ),
    DomainProfile(
        domain_id="software_ai",
        label_en="Software Engineering & AI",
        label_ko="소프트웨어·AI 개발",
        keywords_re=re.compile(
            r"\b(?:software|coding|programming|developer|agent|agents|subagents?|orchestrator|"
            r"llm|ai|token|tokens|prompt|kv\s*cache|latency|branch|worktree|git|repository|"
            r"vram|gpu|weights|gemini|claude|opus|sonnet|haiku|fable|anthropic|gpt|openai|"
            r"astra|cursor|antigravity|anti[\s\-]?gravity|mcp|nas|docker|context\d*|"
            r"hydrogen|carbon|neon|argon|model\s+card|lineup|flagship|three\.?js|three\s*js|"
            r"artificial\s+analysis|diff|stack|api|backend|frontend|compiler|algorithm|neural|benchmark|"
            r"database|databases|distributed\s+(?:sql|database|system)s?|sql|postgres\w*|cockroachdb|"
            r"raft|consensus|acid|serializable|replica|replication|partition\w*|kv\s*store|leaseholder|range)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("branch", r"\b(?:worktree\s+)?branch(?:es)?\b", "브랜치(NEVER '나뭇가지/지점')"),
            _anchor("weights", r"\b(?:model\s+)?weights?\b", "가중치/모델 웨이트(NEVER '무게')"),
            _anchor("agent", r"\b(?:sub)?agents?\b", "에이전트/서브에이전트(NEVER '요원')"),
            _anchor("Gemini", r"\bgemini(?:\s*[-_]?\s*\d+(?:\.\d+)?)?\b", "제미나이(NEVER '제미니')"),
            _anchor("Hydrogen/Carbon/Neon/Argon", r"\b(?:hydrogen|carbon|neon|argon|orgon)\b", "AI 모델 고유명사 음차: 하이드로젠 / 카본 / 네온 / 아르곤 (NEVER 화학 원소명 '수소/탄소')"),
            _anchor("Antigravity", r"\banti[\s\-]?gravity\b", "안티그래비티(제품·IDE 고유명사, NEVER '무중력')"),
            _anchor("Artificial Analysis", r"\bartificial\s+analysis\b", "아티피셜 어낼리시스(AI 벤치마크 기관 고유명사, NEVER '인공 분석')"),
            _anchor("Three.js / 3D", r"\b(?:three\.?js|three\s*js|three[\s\-]+d)\b", "Three.js / 3D(NEVER 'JS 세 개' 또는 'D자')"),
            _anchor("Opus / Anthropic / Claude", r"\b(?:opus|anthropic|claude)\b", "오푸스 / 앤트로픽 / 클로드(고유명사 일관 음차 유지)"),
            _anchor("effort mode", r"\beffort\s+mode\b", "작업 강도 모드/추론 강도 모드(NEVER '노력 모드')"),
            _anchor("model card", r"\bmodel\s+cards?\b", "모델 카드"),
            _anchor("latency", r"\blatency\b", "지연 시간/레이턴시"),
            _anchor("stack", r"\bstack\b", "스택/코드베이스"),
            _anchor("diff", r"\bdiffs?\b", "디프/변경 내역"),
            _anchor("commit", r"\bcommits?\b", "커밋/트랜잭션 확정(NEVER '저지르다')"),
            _anchor("node", r"\bnodes?\b", "노드(서버/분산 클러스터 구성원, NEVER '마디/매듭')"),
            _anchor("range", r"\branges?\b", "레인지(데이터 파티션 구간, NEVER '산맥')"),
            _anchor("partition", r"\bpartition(?:s|ed|ing)?\b", "파티션/데이터 분할(NEVER '칸막이')"),
            _anchor("Raft", r"\braft\b", "Raft(합의 알고리즘, NEVER '뗏목')"),
            _anchor("ACID", r"\b(?:acid|asset)\s+complian\w*|\bacid\s+transaction\w*", "ACID 준수 / ACID 트랜잭션(NEVER '자산 규정')"),
            _anchor("log", r"\blogs?\b", "로그(기록, NEVER '통나무')"),
        ),
        style_hint_ko="Use natural Korean developer/AI terminology and transliterate AI model/codenames phonetically (제미나이, 네온, 하이드로젠, 카본, 아르곤, 오푸스, 앤트로픽, 안티그래비티).",
    ),
    DomainProfile(
        domain_id="cooking_food",
        label_en="Cooking & Culinary Arts",
        label_ko="요리·레시피",
        keywords_re=re.compile(
            r"\b(?:cook|cooking|recipe|chef|steak|pan\s+sauce|simmer|saut[eé]|sear|boil|"
            r"reduce|stock|broth|season|butter|garlic|skillet|oven|bake|roast|marinate|dough)\b|"
            r"(?:だし巻き|玉子焼き|出汁|だし|料理|レシピ|フライパン|仕込み|中火|強火|弱火|油を|菜箸|お玉|卵焼き|天ぷら)",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("reduce", r"\breduc(?:e|es|ed|ing)\b", "졸이다(액체를 끓여 농축, NEVER '줄이다/감소시키다')"),
            _anchor("stock", r"\b(?:beef|chicken|fish|vegetable\s+)?stock\b", "육수(NEVER '재고/주식')"),
            _anchor("season", r"\bseason(?:ed|ing|s)?\b", "간하다/간을 맞추다/밑간하다"),
            _anchor("rest", r"\brest(?:ing|ed|s)?\b", "레스팅하다/그대로 두어 육즙 가두기(NEVER '휴식')"),
            _anchor("fold in", r"\bfold(?:\s+\w+){0,2}\s+in\b|\bfold\s+in\b", "거품·소스가 꺼지지 않게 살살 섞다"),
            _anchor("render", r"\brender(?:ing|ed|s)?\b", "기름을 녹여 빼다"),
            _anchor("だし巻き玉子", r"だし巻き(?:玉子|卵)?", "다시마키(일식 계란말이)"),
            _anchor("出汁", r"出汁", "다시(일식 육수)"),
            _anchor("油をひく", r"油(?:を)?(?:ひ|引)い?て", "기름을 두르다"),
        ),
        style_hint_ko="Use authentic Korean culinary phrasing (졸이다, 육수, 밑간/간하다, 레스팅).",
    ),
    DomainProfile(
        domain_id="finance_business",
        label_en="Finance, Markets & Business",
        label_ko="경제·금융·비즈니스",
        keywords_re=re.compile(
            r"\b(?:finance|investing|investment|stock\s+market|bond|bonds|yield|inflation|"
            r"federal\s+reserve|fed|interest\s+rate|margin|equity|portfolio|valuation|short\s+selling|dividend|"
            r"macroeconomics?|microeconomics?|econ|gdp|unemployment|scarcity|opportunity\s+cost|"
            r"aggregate\s+(?:demand|supply)|monetary\s+policy|fiscal\s+policy|phillips\s+curve|"
            r"lras|loanable\s+funds|reserve\s+requirement|quantitative\s+tightening)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("supply", r"\bsuppl(?:y|ies)\b", "공급(경제 개념, NEVER '물자/보급품')"),
            _anchor("demand", r"\bdemands?\b", "수요(경제 개념, NEVER '요구/요청')"),
            _anchor("aggregate", r"\baggregate(?:\s+(?:demand|supply))?\b", "총(총수요/총공급, NEVER '골재')"),
            _anchor("bond", r"\bbonds?\b", "채권(NEVER '유대/접착')"),
            _anchor("yield", r"\byields?\b", "수익률(NEVER '양보')"),
            _anchor("reserve", r"\breserves?\b", "지급준비금 / 준비금 / 연준(NEVER '예약/보존')"),
            _anchor("tightening", r"\btightening\b", "긴축(금융·통화 긴축, NEVER '조임')"),
            _anchor("short", r"\bshort(?:ing|ed|s)?\b", "공매도/숏 포지션"),
            _anchor("equity", r"\bequity\b", "자기자본/지분"),
            _anchor("margin", r"\bmargin\b", "증거금/마진/이익률"),
            _anchor("security", r"\bsecurities\b", "증권"),
        ),
        style_hint_ko="Use standard Korean economics & financial terminology (공급, 수요, 총수요/총공급, 채권, 수익률, 지급준비금, 통화·재정 정책, 긴축).",
    ),
    DomainProfile(
        domain_id="music_audio",
        label_en="Music & Audio Production",
        label_ko="음악·오디오 제작",
        keywords_re=re.compile(
            r"\b(?:music|song|melody|chord|tempo|bpm|pitch|track|mix|mixing|mastering|eq|"
            r"compressor|compression|reverb|synth|guitar|piano|vocals?|chorus|bridge|gain|"
            r"fader|faders|headroom|threshold|attack|release|masking|panning|lufs|daw|bus|ambience)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("pitch", r"\bpitch\b", "음정/피치"),
            _anchor("bridge", r"\bbridge\b", "브리지(곡 구간, NEVER '다리')"),
            _anchor("balance", r"\bbalance\b", "밸런스/음량 균형(NEVER '잔액/잔고')"),
            _anchor("bus", r"\bbus(?:es|ses)?\b", "버스(오디오 신호 묶음 채널, NEVER '대중교통')"),
            _anchor("headroom", r"\bhead\s*room\b", "헤드룸(신호 여유 폭, NEVER '머리 공간')"),
            _anchor("threshold", r"\bthreshold\b", "스레숄드/임계값(NEVER '문지방')"),
            _anchor("attack", r"\battack\b", "어택(컴프레서 반응 시간, NEVER '폭행')"),
            _anchor("release", r"\brelease\b", "릴리즈(복귀 시간, NEVER '석방/출시')"),
            _anchor("masking", r"\bmasking\b", "마스킹/주파수 차폐(NEVER '가면')"),
            _anchor("pan", r"\bpan(?:ning|ned|s)?\b", "패닝(좌우 정위, NEVER '프라이팬/냄비')"),
            _anchor("flat", r"\bflat\b", "플랫(반음 내려감/음이 처짐)"),
            _anchor("sharp", r"\bsharp\b", "샵(반음 올라감)"),
            _anchor("key", r"\bkey\b", "조/키(음계)"),
            _anchor("gain", r"\bgain\b", "게인/입력 음량"),
        ),
        style_hint_ko="Use Korean audio mixing/production terms consistently (믹싱, 밸런스, 페이더, 버스, 헤드룸, 스레숄드, 어택/릴리즈, 마스킹, 패닝, 게인).",
    ),
    DomainProfile(
        domain_id="medical_bio",
        label_en="Medicine, Biology & Neuroscience",
        label_ko="의학·생물·뇌과학",
        keywords_re=re.compile(
            r"\b(?:medical|doctor|patient|hospital|biology|anatomy|physiology|metabolism|"
            r"bacteria|virus|vaccine|cell|cells|tissue|tissues|organ|organs|heart|lungs|"
            r"brain|blood|muscle|muscles|bone\s+marrow|marrow|enzyme|enzymes|lactic\s+acid|"
            r"oxygen|glucose|death|dying|diagnosis|symptom|protein|dna|rna|mrna|gene|genes|"
            r"clinical|pathology|survival\s+program|sleep|circadian|melatonin|hypothalamus|"
            r"suprachiasmatic|scn|pineal|gaba|neurotransmitter|prefrontal|cortex|brainstem|"
            r"reticular|spindles?|alpha\s+waves?|delta\s+waves?|theta\s+waves?|rem)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("translating DNA", r"\btranslat(?:e|es|ed|ing)\s+(?:your\s+|the\s+)?(?:dna|rna|mrna|genes?)\b", "단백질 합성/유전자 발현(분자생물학 translation, NEVER '번역')"),
            _anchor("culture", r"\b(?:bacterial|cell|blood)?\s*culture\b", "배양/배양균(NEVER '문화')"),
            _anchor("strain", r"\bstrains?\b", "변종/균주 또는 근육 염좌(NEVER '긴장')"),
            _anchor("positive/negative", r"\b(?:tested?\s+)?(?:positive|negative)\b", "양성/음성 판정"),
            _anchor("degenerates", r"\bdegenerat(?:e|es|ed|ing)\b", "변성·손상되다/퇴화하다"),
            _anchor("stage (sleep)", r"\bstages?\b", "수면 단계(NEVER '무대/연극')"),
            _anchor("wave (EEG)", r"\b(?:brain\s*|alpha\s*|beta\s*|theta\s*|delta\s*)?waves?\b", "뇌파/파형(NEVER '손 흔들기/파도')"),
            _anchor("spindle", r"\b(?:sleep\s+)?spindles?\b", "수면 방추/방추파(NEVER '물레')"),
            _anchor("pineal", r"\bpineal(?:\s+gland)?\b", "송과체(한 영상 내 '송과체'로 일관 통일)"),
            _anchor("nucleus", r"\bnucleus\b", "신경핵/시교차상핵(NEVER '원자핵')"),
            _anchor("drive (sleep)", r"\bsleep\s+drive\b|\bdrive\b", "수면 압력/생리적 욕구(NEVER '운전')"),
            _anchor("GABA", r"\b(?:gaba|gabba)\b", "GABA(억제성 신경전달물질, NEVER '가바/옷/노래')"),
            _anchor("cell", r"\bcells?\b", "세포"),
            _anchor("carrier", r"\bcarriers?\b", "보균자/운반체"),
        ),
        style_hint_ko="Use accurate Korean medical/neuroscience terms (수면 단계, 뇌파, 수면 방추, 시교차상핵, 송과체, 시상하부, GABA, 신경전달물질, 세포).",
    ),
    DomainProfile(
        domain_id="gaming",
        label_en="Gaming & Esports",
        label_ko="게임·e스포츠",
        keywords_re=re.compile(
            r"\b(?:game|gaming|gameplay|boss|dps|nerf|buff|cooldown|meta|aggro|"
            r"mob|loot|spawn|esports|multiplayer|speedrun|quest|rpg|fps)\b|"
            r"(?:ビルド|中ボス|ボス戦|ダンジョン|攻略|拠点|ワープ|スキル|ダメージ|武器|装備|周回|解放)",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("build", r"\bbuilds?\b|ビルド", "빌드(스킬·장비 세팅)"),
            _anchor("nerf", r"\bnerf(?:ed|s|ing)?\b", "너프/하향"),
            _anchor("buff", r"\bbuff(?:ed|s|ing)?\b", "버프/상향"),
            _anchor("aggro", r"\baggro\b", "어그로"),
            _anchor("mob", r"\bmobs?\b", "몹/몬스터"),
            _anchor("居合", r"居合", "발도/거합(무기 스킬 문맥)"),
            _anchor("ワープポイント", r"ワープ|ワークポインター", "워프 포인트(거점 이동 지점)"),
        ),
        style_hint_ko="Use natural Korean gamer phrasing (빌드, 너프/버프, 쿨타임, 몹, 워프 포인트, 발도).",
    ),
    DomainProfile(
        domain_id="automotive_mechanical",
        label_en="Automotive Repair & Mechanics",
        label_ko="자동차·기계 정비",
        keywords_re=re.compile(
            r"\b(?:suspension|strut|struts|control\s+arm|ball\s+joint|pinch\s+bolt|hub\s+bearing|"
            r"knuckle|axle|torque|caliper|rotor|brake|wrench|ratchet|socket|breaker\s+bar|"
            r"slide\s+hammer|penetrating\s+fluid|fastener|fasteners|bushing|tie\s+rod|vise)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("penetrating fluid", r"\bpenetrating\s+(?:fluid|oil)\b", "침투 윤활유/방청 윤활제"),
            _anchor("break loose", r"\bbreak(?:ing|s)?\s+(?:it\s+|them\s+)?loose\b", "고착된 볼트를 처음 힘주어 풀다"),
            _anchor("strut", r"\bstruts?\b", "스트럿(서스펜션 쇼크 어셈블리)"),
            _anchor("sock/socket", r"\b(?:socket|sock)\b(?=\s+(?:that\s+fits|on\s+the|wrench))", "소켓(자동차 정비 공구 복스알)"),
            _anchor("fastener", r"\bfasteners?\b", "체결 부품/고정 볼트"),
            _anchor("seat", r"\bseat(?:s|ed|ing)?\b", "제자리에 밀착·안착시키다"),
        ),
        style_hint_ko="Use authentic Korean automotive workshop terminology (침투 윤활유, 스트럿, 로어 컨트롤 암, 소켓, 체결 볼트).",
    ),
    DomainProfile(
        domain_id="legal_courtroom",
        label_en="Law, Courtroom & Legal Analysis",
        label_ko="법률·재판 분석",
        keywords_re=re.compile(
            r"\b(?:cross[\s\-]?examination|defense\s+attorney|prosecutor|prosecution|plaintiff|"
            r"defendant|courtroom|judge|jury|jurors|witness|testimony|objection|sustained|"
            r"overruled|verdict|trial|affidavit|deposition|impeach|hearsay|evidence|murdered)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("cross-examination", r"\bcross[\s\-]?examination\b", "반대신문(NEVER '교차 검사')"),
            _anchor("sustained", r"\bsustained\b", "이의 인용/받아들임"),
            _anchor("overruled", r"\boverruled\b", "이의 기각"),
            _anchor("record", r"\b(?:the\s+)?record\b", "공판 조서/법정 기록"),
            _anchor("leading", r"\bleading(?:\s+question)?\b", "유도신문"),
            _anchor("solidified", r"\bsolidified\b", "확정되다/구체화되다"),
        ),
        style_hint_ko="Use accurate Korean courtroom/legal terms and consistent respectful tone for analysis (반대신문, 변호인, 공판 기록, 증언).",
    ),
    DomainProfile(
        domain_id="sports_climbing",
        label_en="Rock Climbing & Movement Sports",
        label_ko="클라이밍·스포츠 기술",
        keywords_re=re.compile(
            r"\b(?:climbing|rock\s+climbing|bouldering|footwork|hold|holds|foothold|smear|smearing|"
            r"edging|heel\s+hook|toe\s+hook|instep|power\s+point|climbing\s+shoe|rubber\s+contact|"
            r"drop\s+knee|flagging|wall|volume)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("tip (of toe/shoe)", r"\btips?\b(?=\s+(?:of|on))|\buse\s+that\s+tip\b", "암벽화 앞코/발가락 끝(NEVER '조언/팁')"),
            _anchor("smear", r"\bsmear(?:s|ing|ed)?\b", "스미어링(고무창 마찰로 디딤)"),
            _anchor("volume", r"\bvolumes?\b", "볼륨(대형 입체 홀드, NEVER '부피/음량')"),
            _anchor("hold / hole", r"\b(?:that|the|a)\s+(?:hold|hole)\b", "홀드(손·발 디딤돌)"),
            _anchor("power point", r"\bpower\s+point\b", "파워 포인트(발끝 힘점, NEVER '프레젠테이션 파워포인트')"),
            _anchor("rock in", r"\brock(?:ing|s)?\s+in\b", "발을 축으로 골반을 벽 쪽으로 밀어 넣다"),
            _anchor("rubber contact", r"\brubber\s+(?:contact|content)\b", "암벽화 고무창 접지면"),
            _anchor("sensitivity", r"\bsensitivity\b", "발끝 감각/접지 감각"),
        ),
        style_hint_ko="Use authentic Korean climbing terminology (홀드, 스미어링, 볼륨, 암벽화 앞코, 고무창 접지면, 발끝 감각).",
    ),
    DomainProfile(
        domain_id="aerospace_engineering",
        label_en="Aerospace & Rocket Propulsion Engineering",
        label_ko="항공우주·로켓 추진 공학",
        keywords_re=re.compile(
            r"\b(?:rocket|rockets|propulsion|propellant|oxidizer|turbopump|preburner|"
            r"combustion\s+chamber|combustion\s+cycle|staged\s+combustion|gas\s+generator|"
            r"expander\s+cycle|pressure[\s\-]?fed|injector|nozzle|thrust|specific\s+impulse|"
            r"exhaust\s+velocity|payload|booster|raptor|merlin|spacex|aerospace|launch\s+vehicle)\b",
            re.IGNORECASE,
        ),
        anchors=(
            _anchor("engine/combustion cycle", r"\b(?:engine|combustion|open|closed|expander|tap[\s\-]?off|staged)?\s*cycles?\b", "사이클(로켓 엔진 구동 방식: 개방/폐쇄/단계적 연소 사이클, NEVER '연소 순환/자전거')"),
            _anchor("stage", r"\b(?:first|second|upper|staged?)s?\b", "단 / 스테이지(로켓 단·다단 연소, NEVER '무대')"),
            _anchor("bell", r"\b(?:engine\s+|nozzle\s+)?bells?\b", "노즐 벨(엔진 배기 종 모양 노즐, NEVER '종소리/방울')"),
            _anchor("chamber", r"\b(?:combustion\s+|thrust\s+)?chambers?\b", "연소실/챔버(NEVER '방/회의실')"),
            _anchor("rich", r"\b(?:fuel|oxidizer|oxygen)?[\s\-]?rich\b", "과농/농후(연료·산화제 과잉 혼합비, NEVER '부자/풍부한')"),
            _anchor("exhaust", r"\bexhaust\b", "배기가스/배기류(NEVER '지치다/피곤하다')"),
            _anchor("preburner", r"\bpre[\s\-]?burners?\b", "프리버너/예연소기"),
            _anchor("turbopump", r"\bturbo\s*pumps?\b", "터보펌프"),
            _anchor("injector", r"\binjectors?\b", "인젝터/분사기"),
        ),
        style_hint_ko="Use authentic Korean aerospace/propulsion terminology (로켓 엔진 사이클, 연소 사이클, 연소실, 노즐 벨, 프리버너, 터보펌프, 산화제, 추진제, 추력, 과농).",
    ),
)

_CLEAN_TITLE_SPACE_RE = re.compile(r"\s+")


def _count_domain_hits(pattern: re.Pattern[str], text: str, *, weight: int) -> int:
    if not text:
        return 0
    # 동일 키워드 반복보다 다양한 개념 일치 수를 우선 평가해 단일 오탐을 줄인다
    distinct = {m.group(0).lower() for m in pattern.finditer(text)}
    return len(distinct) * weight


def classify_media_domain(
    *,
    title: str = "",
    media_context: str = "",
    sample_lines: Sequence[str] = (),
) -> Optional[DomainProfile]:
    """제목·설명·대사 표본에서 가장 적합한 주제 도메인을 O(1) 비용으로 추론합니다."""
    clean_title = _CLEAN_TITLE_SPACE_RE.sub(" ", str(title or "").strip())
    clean_ctx = _CLEAN_TITLE_SPACE_RE.sub(" ", str(media_context or "").strip())
    sample_blob = _CLEAN_TITLE_SPACE_RE.sub(
        " ", " ".join(str(line or "").strip() for line in sample_lines[:64] if line)
    )
    if not (clean_title or clean_ctx or sample_blob):
        return None

    best_profile: Optional[DomainProfile] = None
    best_score = 0
    for profile in DOMAIN_PROFILES:
        score = (
            _count_domain_hits(profile.keywords_re, clean_title, weight=3)
            + _count_domain_hits(profile.keywords_re, clean_ctx, weight=2)
            + _count_domain_hits(profile.keywords_re, sample_blob, weight=1)
        )
        if score > best_score:
            best_score = score
            best_profile = profile

    if best_profile is None or best_score < 3:
        return None
    return best_profile


def _match_dynamic_sense_in_text(term: str, src_blob: str) -> bool:
    clean = re.sub(r"\([^)]*\)", "", term).strip().lower()
    if not clean or not src_blob:
        return False
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", clean):
        return clean in src_blob
    return bool(re.search(rf"(?<!\w){re.escape(clean)}(?:s|es|ed|ing)?(?!\w)", src_blob, re.IGNORECASE))


def format_topic_context_block(
    *,
    video_title: str = "",
    media_context: str = "",
    sample_lines: Sequence[str] = (),
    source_lines: Iterable[str] = (),
    window_context_lines: Sequence[str] = (),
    target_lang: str = "Korean",
    topic_premise: str = "",
    dynamic_word_senses: Sequence[str] = (),
    max_anchors: int = 8,
) -> str:
    """번역 프롬프트에 삽입할 간결한 주제·도메인 다의어 가이드를 생성합니다."""
    clean_title = _CLEAN_TITLE_SPACE_RE.sub(" ", str(video_title or "").strip())[:140]
    clean_premise = _CLEAN_TITLE_SPACE_RE.sub(" ", str(topic_premise or "").strip())[:220]
    src_list = [str(line or "").strip() for line in source_lines if str(line or "").strip()]
    win_list = [str(line or "").strip() for line in window_context_lines if str(line or "").strip()]
    dyn_senses = [str(item or "").strip() for item in dynamic_word_senses if "=" in str(item or "")]

    merged_samples = tuple(
        dict.fromkeys([*(str(x or "").strip() for x in sample_lines[:32]), *win_list[:16], *src_list[:24]])
    )
    profile = classify_media_domain(
        title=clean_title,
        media_context=f"{clean_premise} {media_context or ''}".strip(),
        sample_lines=merged_samples,
    )
    if not clean_title and not clean_premise and not dyn_senses and profile is None:
        return ""

    tgt_low = str(target_lang or "ko").strip().lower()
    is_ko = tgt_low in {"ko", "kor", "korean", "한국어"} or tgt_low.startswith("ko-")

    parts: list[str] = ["[Video Topic & Domain Guide - READ-ONLY reference for word choice & tone]"]
    if clean_title:
        parts.append(f"- Title: {clean_title}")
    if clean_premise:
        parts.append(f"- Topic Brief: {clean_premise}")
    if profile is not None:
        parts.append(f"- Domain: {profile.label_en}")
        if is_ko and profile.style_hint_ko:
            parts.append(f"- Style: {profile.style_hint_ko}")

    if is_ko:
        src_blob = " ".join(src_list)
        win_blob = " ".join([*src_list, *win_list]).lower()
        combined_senses: list[str] = []
        seen_sense_keys: set[str] = set()

        # 1) 동적 다의어 가이드 중 현재 배치·윈도우에 등장한 항목 우선
        for entry in dyn_senses:
            k, _, v = entry.partition("=")
            k_clean, v_clean = k.strip(), v.strip()
            if not k_clean or not v_clean:
                continue
            low_k = k_clean.lower()
            if low_k in seen_sense_keys:
                continue
            if _match_dynamic_sense_in_text(k_clean, win_blob):
                seen_sense_keys.add(low_k)
                combined_senses.append(f"{k_clean}={v_clean}")

        # 2) 정적 도메인 앵커 중 현재 배치에 등장한 항목 추가
        if profile is not None:
            for anc in profile.anchors:
                if src_blob and anc.src_pattern.search(src_blob):
                    low_k = anc.term.lower()
                    if low_k not in seen_sense_keys:
                        seen_sense_keys.add(low_k)
                        combined_senses.append(f"{anc.term}={anc.ko_hint}")

        # 3) 현재 배치 직접 매칭이 적으면 동적 다의어 상위·정적 앵커 상위로 가볍게 보충
        if len(combined_senses) < 4:
            for entry in dyn_senses:
                k, _, v = entry.partition("=")
                k_clean, v_clean = k.strip(), v.strip()
                low_k = k_clean.lower()
                if k_clean and v_clean and low_k not in seen_sense_keys:
                    seen_sense_keys.add(low_k)
                    combined_senses.append(f"{k_clean}={v_clean}")
                    if len(combined_senses) >= 4:
                        break
        if profile is not None and not combined_senses:
            for anc in profile.anchors[:2]:
                combined_senses.append(f"{anc.term}={anc.ko_hint}")

        if combined_senses:
            parts.append("- Domain Word Sense: " + "; ".join(combined_senses[:max_anchors]))

    return "\n".join(parts) + "\n\n"
