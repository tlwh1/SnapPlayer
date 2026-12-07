"""영→한 도메인 전문용어(외래어·관용표현) 자동 힌트 주입 및 직역 오역 교정 엔진.

경량·중형 로컬 번역 모델(E2B / 4B / 12B / TranslateGemma 등)이
'leaf shutter -> 잎 셔터', 'open gate -> 열린 문', 'hot shoe -> 뜨거운 신발'처럼
단어 대 단어 직역(calque)을 생성하는 현상을 2단계로 방지·교정합니다:

1. Tier 1 (프롬프트 힌트 자동 주입):
   현재 번역 배치 원문에 등장하는 도메인 용어만 O(1) 수준으로 추출해
   유저 메시지(KV Prefix Cache 비파괴 영역)에 용어 가이드를 주입합니다.
2. Tier 2 (이중언어 직역 후처리 + 조사 자동 보정):
   원문(source_text)과 번역문(translated_text)에 각각 원어 용어와 직역 오역 패턴이
   동시에 존재할 때만 결정적으로 표준 한국어 용어로 치환하고, 뒤따르는 한국어 조사를
   어말 종성에 맞춰 자동 교정합니다.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable, Optional

from core.infra.korean_josa import sub_with_korean_josa
from core.infra.translation.quantity_check import correct_explicit_en_ko_clock_period
from core.infra.translation.script_bleed_ko import sanitize_korean_mixed_script_bleed


@dataclass(frozen=True)
class TerminologyRule:
    """도메인 용어 힌트 및 이중언어 직역 교정 규칙."""

    term: str
    preferred_ko: str
    src_pattern: re.Pattern[str]
    calque_pattern: Optional[re.Pattern[str]] = None
    src_context_pattern: Optional[re.Pattern[str]] = None
    negative_src_context_pattern: Optional[re.Pattern[str]] = None
    prompt_note: str = ""
    consistent_product_name: bool = False


_CAMERA_CTX_RE = re.compile(
    r"\b(?:camera|cameras|lens|lenses|shutter|shutters|sensor|sensors|fps|raw|iso|"
    r"autofocus|af|nikon|canon|sony|fuji|fujifilm|leica|hasselblad|lumix|panasonic|"
    r"olympus|pentax|exposure|aperture|frame|shooting|shoot|video|cinema|photo|photography|"
    r"tripods?|ball\s+head|center\s+column|lens\s+hoods?|lens\s+collar|arca[\s\-]?swiss|"
    r"quick\s+release|image\s+stabiliz\w*|silent\s+mode|mirrorless|dslr|release\s+cable)\b",
    re.IGNORECASE,
)
_TRIPOD_CTX_RE = re.compile(
    r"\b(?:tripods?|tri\s*pods?|ball\s+head|center\s+column|camera\s+legs?|tripod\s+legs?)\b",
    re.IGNORECASE,
)
_WEAPON_CTX_RE = re.compile(
    r"\b(?:gun|guns|rifle|rifles|pistol|bullet|bullets|ammo|weapon|weapons|military|sniper|archery|target practice)\b",
    re.IGNORECASE,
)
_TECH_CTX_RE = re.compile(
    r"\b(?:pc|computer|windows|mac|macos|linux|cpu|gpu|ram|ssd|app|software|"
    r"game|gaming|monitor|display|screen|code|coding|bug|crash|error|system|device|model)\b",
    re.IGNORECASE,
)


_COLOR_PHOTO_CTX_RE = re.compile(
    r"\b(?:color|colors|colour|hue|saturation|luminosity|contrast|tone|tones|lightroom|photoshop|camera|photo|photos|photography|photographer|image|images|white\s+balance|exposure|shadow|shadows|highlight|highlights|raw|mask|masks|dodge|dodging|burn|burning)\b",
    re.IGNORECASE,
)
_EDITING_DEVELOP_CTX_RE = re.compile(
    r"\b(?:lightroom|photoshop|capture\s*one|camera\s*raw|raw\s*files?|image|images|photo|photos|photography|photographer|exposure|white\s+balance|luminosity|mask|masks|tonal|contrast|saturation|highlight|highlights|shadow|shadows|dodge|dodging|burn|burning|crop|lens|workflow)\b",
    re.IGNORECASE,
)
_SOFTWARE_DEV_CTX_RE = re.compile(
    r"\b(?:software|app|apps|web|website|code|coding|programming|developer|api|backend|frontend|server|database|ai|llm|game|react|python|javascript)\b",
    re.IGNORECASE,
)
_PHOTO_EDIT_PLUGIN_CTX_RE = re.compile(
    r"\b(?:photoshop|lightroom|tk9|tk\d+|actions?|panel|module|gradients?|dodging|burning|chromatic\s+aberration|luminosity|blending|exposure)\b",
    re.IGNORECASE,
)
_PHYSICS_MASS_NEG_CTX_RE = re.compile(
    r"\b(?:physics|gravity|weight|kilogram|kg|body\s+mass|muscle|black\s+hole|star|planet)\b",
    re.IGNORECASE,
)
_ASTROLOGY_NEG_CTX_RE = re.compile(
    r"\b(?:zodiac|horoscope|astrology|constellation|birth\s+chart|twins|observatory)\b",
    re.IGNORECASE,
)
_AI_MODEL_CTX_RE = re.compile(
    r"\b(?:gemini|claude|opus|sonnet|haiku|fable|gpt|openai|anthropic|llm|ai|subagents?|"
    r"agents?|orchestrator|model\s*cards?|benchmarks?|lineup|flagship|ide|tokens?|"
    r"coding\s*agents?|mid[\s\-]?tier|context\s*window|three\.?js|antigravity)\b",
    re.IGNORECASE,
)
_CHATGPT_DOT_CTX_RE = re.compile(r"\b(?:chatgpt\s+dots?|dots?\s+(?:inside|in|for|from)\s+chatgpt)\b", re.IGNORECASE)
_CODEX_CONTEXT_RE = re.compile(r"\b(?:chatgpt|openai|codex)\b", re.IGNORECASE)
_CODEX_ALIAS_RE = re.compile(
    r"(?:(?P<app>\b(?:chatgpt|openai)(?:\s*[,/]\s*|\s+(?:and|or)\s+))\bcodec\b"
    r"|(?<!audio )(?<!video )\bcodec\b(?=\s+(?:sessions?|workspaces?|cli|agent)\b))",
    re.IGNORECASE,
)
_SPLIT_MCP_RE = re.compile(r"\bM(?:\s+C\s*P|C\s+P)\b")
_DOT_NAME_RE = (
    r"(?<!connect the )(?<!connecting the )(?<!red )(?<!blue )(?<!dotted )\bdots?\b"
    r"(?![ -]+(?:product|matrix|notation|com|files?|pattern|plot)\b)"
)
_CHEMISTRY_NEG_CTX_RE = re.compile(
    r"\b(?:atom|atoms|atomic|molecule|molecules|molecular|chemistry|chemical|"
    r"periodic\s+table\s+of\s+(?:the\s+)?elements|co2|h2o|climate\s+change|"
    r"photosynthesis|proton|neutron|electron|isotope|electrolysis|"
    r"planet|planets|solar\s+system|neptune|uranus|saturn|jupiter|mars|venus|mercury|pluto|"
    r"ice\s+giant|gas\s+giant|dwarf\s+planet|helium|methane|oxygen|ions?|ionic|"
    r"super\s*critical|atmosphere|magma|mantle|cosmos|universe|galaxy|star|stars|nebula|orbit|magnetic\s+field|"
    r"hydrogen\s+(?:atom|atoms|bond|fuel|cell|gas|bomb|peroxide|ion|ions|sulfide|helium)|"
    r"carbon\s+(?:footprint|dioxide|monoxide|fiber|dating|emissions?|capture|cycle|tax))\b",
    re.IGNORECASE,
)
_SPACE_ASTRO_CTX_RE = re.compile(
    r"\b(?:planet|planets|solar\s+system|orbit|orbits|dwarf\s+planet|ice\s+giant|gas\s+giant|"
    r"atmosphere|gravity|gravitational|spacecraft|telescope|galaxy|galaxies|cosmos|universe|"
    r"stars?|moons?|comet|asteroids?|methane|helium|super\s*critical|magnetic\s+field|"
    r"neptune|uranus|saturn|jupiter|pluto|mercury|venus|mars)\b",
    re.IGNORECASE,
)
_NEPTUNE_NEG_CTX_RE = re.compile(
    r"\b(?:spongebob|king\s+neptune|trident|poseidon|greek\s+god|roman\s+god|mythology|"
    r"neptune\.ai|aws|amazon|database|databases|db|graph\s*db|graph\s*database|gremlin|"
    r"sparql|cypher|opencypher|neptunedb|cluster|clusters|endpoint|cloud|serverless|"
    r"api|sdk|query|queries|schema|software|project)\b",
    re.IGNORECASE,
)
_PLUTO_NEG_CTX_RE = re.compile(
    r"\b(?:disney|mickey|goofy|cartoon|dog|puppy|pluto\s+tv)\b",
    re.IGNORECASE,
)
_MARS_NEG_CTX_RE = re.compile(
    r"\b(?:bruno\s+mars|chocolate|candy|bar|roman\s+god|greek\s+god|mythology)\b",
    re.IGNORECASE,
)
_VENUS_NEG_CTX_RE = re.compile(
    r"\b(?:serena|williams|flytrap|goddess|statue|milo|botticelli|mythology|gillette)\b",
    re.IGNORECASE,
)
_MERCURY_NEG_CTX_RE = re.compile(
    r"\b(?:freddie|queen|thermometer|liquid\s+mercury|poisoning|metal|element|barometer|ford)\b",
    re.IGNORECASE,
)
_SATURN_NEG_CTX_RE = re.compile(
    r"\b(?:sega|apollo|rocket|saturn\s+v|booster|car|gm|mythology)\b",
    re.IGNORECASE,
)
_NEON_SIGN_NEG_CTX_RE = re.compile(
    r"\bneon\s+(?:sign|signs|lights?|lighting|glow|color|colour|bulb|tube|green|pink|blue)\b",
    re.IGNORECASE,
)
_MOUNT_FUJI_NEG_CTX_RE = re.compile(
    r"\b(?:mount|mt\.?|volcano|mountain|peak|summit|hakone|kawaguchiko)\b|후지\s*산",
    re.IGNORECASE,
)
_LENS_FOCAL_MIL_CTX_RE = re.compile(
    r"\b(?:camera|cameras|lens|lenses|focal|wide[\s\-]+angle|telephoto|zoom|prime|gfx|nikon|sony|canon|fuji|fujifilm|"
    r"f\s*(?:1\.\d|2(?:\.\d)?|4(?:\.\d)?|5\.6|8|11)|mm)\b",
    re.IGNORECASE,
)


def _rule(
    term: str,
    preferred_ko: str,
    src_regex: str,
    calque_regex: Optional[str] = None,
    *,
    src_context_pattern: Optional[re.Pattern[str]] = None,
    negative_src_context_pattern: Optional[re.Pattern[str]] = None,
    prompt_note: str = "",
    consistent_product_name: bool = False,
) -> TerminologyRule:
    return TerminologyRule(
        term=term,
        preferred_ko=preferred_ko,
        src_pattern=re.compile(src_regex, re.IGNORECASE),
        calque_pattern=re.compile(calque_regex) if calque_regex else None,
        src_context_pattern=src_context_pattern,
        negative_src_context_pattern=negative_src_context_pattern,
        prompt_note=prompt_note,
        consistent_product_name=consistent_product_name,
    )


_BUILTIN_EN_KO_RULES: tuple[TerminologyRule, ...] = (
    _rule(
        "Dot",
        "닷",
        _DOT_NAME_RE,
        r"(?<![A-Za-z가-힣])(?:[\"'“‘]?(?i:dots?)[\"'”’]?|도트|도츠|닷츠)(?![A-Za-z])",
        src_context_pattern=_CHATGPT_DOT_CTX_RE,
        prompt_note="ChatGPT's agent feature; keep one name throughout",
        consistent_product_name=True,
    ),
    _rule(
        "Slack",
        "슬랙",
        r"\b(?:Slack\s+(?:messages?|channels?|workspace)|(?:read|check|on|in|from|via)\s+(?:the\s+)?Slack)\b",
        r"(?<![A-Za-z])Slack(?![A-Za-z])",
        prompt_note="the workplace chat application",
        consistent_product_name=True,
    ),
    _rule(
        "401(k)",
        "401(k) 퇴직연금",
        r"(?<![A-Za-z0-9])401\s*\(\s*k\s*\)",
        r"401\s*(?:\(\s*k\s*\)|k|케이)\s+플랜",
        prompt_note="US employer retirement savings plan; retain the identifier",
    ),
    _rule(
        "Tesla coil",
        "테슬라 코일",
        r"\bTesla\s+coils?\b",
        r"고환\s*코일",
    ),
    _rule(
        "electronic zapping",
        "지지직거리는",
        r"\belectronic\s+zapping\b",
        r"전자적인\s+지지직(?:거리는|하는)",
        prompt_note="use a natural Korean sound description",
    ),
    _rule(
        "cleverly secured from",
        "용케 구해 낸",
        r"\bcleverly\s+secured\s+from\b",
        r"영리하게\s*구한",
        prompt_note="they managed to obtain it from somewhere",
    ),
    _rule(
        "army surplus store",
        "군용품점",
        r"\b(?:army|military)\s+surplus\s+(?:store|shop)s?\b",
        r"(?:군대|군용|군)\s*(?:surplus|서플러스|잉여(?:품)?)\s*(?:가게|매장|상점)",
    ),
    _rule(
        "footage aside",
        "일단 제쳐 두고",
        r"\b(?:footage|shots?|clips?|scenes?)\s+aside\b",
        r"(?:(?:일단|잠깐)\s*)?(?<![A-Za-z])aside\s*(?:하고|해\s*두고)",
    ),
    _rule(
        "epic footage",
        "멋진",
        r"\bepic\s+(?:(?:slow[ -]mo(?:tion)?|action)\s+)?(?:footage|shots?|clips?)\b",
        r"에픽한(?=\s)",
        prompt_note="praise the shots naturally, e.g. 엄청 멋진 장면",
    ),
    _rule(
        "empty hook",
        "관심을 끌려고 하는 빈말",
        r"\bempty\s+hook\b",
        r"빈\s*말장난",
        prompt_note="a line said only to grab attention",
    ),
    _rule(
        "Sleeping Beauty",
        "잠자는 미녀",
        r"\bsleeping\s+beaut(?:y)?\b",
        r"슬리핑\s*뷰티",
        src_context_pattern=re.compile(r"\b(?:experiment|probabilit\w*|coin|heads|tails)\b", re.IGNORECASE),
        prompt_note="character in the probability thought experiment",
    ),
    _rule(
        "leetcode",
        "리트코드",
        r"\b(?:leetcode|leet\s+code|lee\s+code|leak\s+code)(?=\s+(?:problem|challenge|number\s*\d|#\s*\d|\d))",
        r"(?<![가-힣])(?:이\s*코드|리크\s*코드|리\s*코드)(?=\s*(?:문제|number\s*\d|\d+\s*번|#))",
        src_context_pattern=re.compile(r"\b(?:primes?|coding|programming|algorithms?|leetcode)\b", re.IGNORECASE),
        prompt_note="LeetCode programming challenge",
    ),
    _rule(
        "monolingual",
        "한 언어만 쓰는",
        r"\bmonolingual(?=\s+(?:friends?|speakers?|people|children|learners?))",
        r"(?:한\s+)?단어만\s*쓰는",
        prompt_note="describes a person who uses one language (not one word)",
    ),
    _rule(
        "the twenty twenties",
        "2020년대",
        r"\bthe\s+(?:twenty[-\s]+twenties|2020s)\b",
        r"(?:20|이십)\s*대\s*(?:20|이십)\s*분대",
        prompt_note="calendar decade",
    ),
    _rule(
        "instant gratification monkey",
        "즉각 만족 원숭이",
        r"\binsta(?:nt)?\s*gratification\s+monkey\b",
        r"인스타\s*만족\s*원숭이",
        prompt_note="speaker's named metaphor for instant gratification",
    ),
    _rule(
        "print gallery",
        "판화 갤러리",
        r"\bprint\s+galler(?:y|ies)\b",
        r"(?:프린트|인쇄(?:물)?)\s*갤러리",
        src_context_pattern=re.compile(
            r"\b(?:escher|esher|printmaking|etchings?|lithographs?|woodcuts?|engravings?)\b",
            re.IGNORECASE,
        ),
        prompt_note="printmaking or fine-art context",
    ),
    # ── 카메라 · 사진 · 영상 제작 ──
    _rule(
        "leaf shutter",
        "리프 셔터",
        r"\bleaf[\s-]?shutters?\b",
        r"(?:나뭇)?잎\s*셔터",
        prompt_note="NOT 잎 셔터",
    ),
    _rule(
        "rolling shutter",
        "롤링 셔터",
        r"\brolling[\s-]?shutters?\b",
        r"(?:굴러가는|구르는|회전하는|말리는)\s*셔터",
        prompt_note="NOT 구르는 셔터",
    ),
    _rule(
        "global shutter",
        "글로벌 셔터",
        r"\bglobal[\s-]?shutters?\b",
        r"(?:전역|세계적|전\s*세계)\s*셔터",
        prompt_note="NOT 전역 셔터",
    ),
    _rule(
        "focal plane shutter",
        "포컬 플레인 셔터",
        r"\bfocal[\s-]?plane[\s-]?shutters?\b",
        r"초점\s*(?:평)?면\s*셔터",
    ),
    _rule(
        "open gate",
        "오픈 게이트",
        r"\bopen[\s-]?gate\b",
        r"(?:열린|개방형)\s*(?:문|게이트)",
        prompt_note="NOT 열린 문",
    ),
    _rule(
        "hot shoe",
        "핫슈",
        r"\bhot[\s-]?shoes?\b",
        r"(?:뜨거운|더운|열)\s*신발",
        prompt_note="NOT 뜨거운 신발",
    ),
    _rule(
        "fast lens",
        "밝은 렌즈",
        r"\bfast\s+(?:prime\s+)?lens(?:es)?\b|\bfast\s+prime\b",
        r"(?:빠른|고속)\s*(?:단)?렌즈",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="wide-aperture lens -> 밝은 렌즈 (NEVER 빠른 렌즈)",
    ),
    _rule(
        "wide angle lens",
        "광각 렌즈",
        r"(?<![A-Za-z0-9])wide[\s\-]+angle\s+lens(?:es)?(?![A-Za-z0-9])",
        r"(?:(?:넓은|폭넓은|와이드)\s*(?:각도|화각|앵글)?\s*렌즈|(?<![A-Za-z0-9])wide[\s\-]+angle\s+lens(?:es)?(?![A-Za-z0-9]))",
        prompt_note="wide angle lens -> 광각 렌즈 (NEVER 넓은 각도 렌즈)",
    ),
    _rule(
        "telephoto lens",
        "망원 렌즈",
        r"\btele\s*photo\s+lens(?:es)?\b",
        r"(?:텔레\s*포토|전화\s*사진)\s*렌즈",
        prompt_note="telephoto lens -> 망원 렌즈 (NEVER 텔레포토 렌즈)",
    ),
    _rule(
        "prime lens",
        "단렌즈",
        r"\bprime\s+lens(?:es)?\b",
        r"(?:주요|프라임|기본)\s*렌즈",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="prime lens -> 단렌즈",
    ),
    _rule(
        "macro lens",
        "접사 렌즈",
        r"\bmacro\s+lens(?:es)?\b",
        r"(?:거시|큰)\s*렌즈",
        src_context_pattern=_CAMERA_CTX_RE,
    ),
    _rule(
        "fisheye lens",
        "어안 렌즈",
        r"\bfisheye\s+lens(?:es)?\b",
        r"(?:물고기\s*눈|피쉬아이)\s*렌즈",
    ),
    _rule(
        "focal length",
        "초점 거리",
        r"\bfocal\s+lengths?\b",
        r"초점\s*길이",
        src_context_pattern=_CAMERA_CTX_RE,
    ),
    _rule(
        "depth of field",
        "피사계 심도",
        r"\bdepth\s+of\s+field\b",
        r"(?:필드|들판|분야)의\s*깊이",
        src_context_pattern=_CAMERA_CTX_RE,
    ),
    _rule(
        "Gemini",
        "제미나이",
        r"(?<![A-Za-z0-9])gemini(?=(?:\s*[-_]?\s*\d)|(?![A-Za-z0-9]))",
        r"(?<![가-힣])(?:제미니|게미니)(?=\s*[-_]?\s*\d|(?=$|[\s.,?!~·:;/()\[\]가-힣]))|(?<![A-Za-z0-9])Gemini(?=(?:\s*[-_]?\s*\d)|(?![A-Za-z0-9]))",
        negative_src_context_pattern=_ASTROLOGY_NEG_CTX_RE,
        prompt_note="Google Gemini AI -> 제미나이 (NEVER 제미니/게미니)",
    ),
    _rule(
        "Hydrogen (AI codename)",
        "하이드로젠",
        r"\bhydrogen\b",
        r"(?<![가-힣])수소(?![화물전방기차폭원])(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        negative_src_context_pattern=_CHEMISTRY_NEG_CTX_RE,
        prompt_note="AI model codename in tech/AI context -> 하이드로젠 (NEVER 화학 원소 '수소')",
    ),
    _rule(
        "Carbon (AI codename)",
        "카본",
        r"\bcarbon\b",
        r"(?<![가-힣])탄소(?![배섬중산화방원])(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        negative_src_context_pattern=_CHEMISTRY_NEG_CTX_RE,
        prompt_note="AI model codename in tech/AI context -> 카본 (NEVER 화학 원소 '탄소')",
    ),
    _rule(
        "Argon (AI codename)",
        "아르곤",
        r"\b(?:argon|orgon)\b",
        r"(?<![가-힣])아르고(?=$|[\s.,?!~·:;/()\[\]가-힣])|(?<![A-Za-z0-9])(?:Argon|Orgon)(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        negative_src_context_pattern=_CHEMISTRY_NEG_CTX_RE,
        prompt_note="AI model codename -> 아르곤 (NEVER '아르고')",
    ),
    _rule(
        "Neon (AI codename)",
        "네온",
        r"\b(?:neon|ne\s+on|neo)\b",
        r"(?<![A-Za-z0-9])(?:Neon|Ne\s+on|NEO)(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        negative_src_context_pattern=_NEON_SIGN_NEG_CTX_RE,
        prompt_note="AI model codename -> 네온 (consistent transliteration)",
    ),
    _rule(
        "Antigravity",
        "안티그래비티",
        r"\banti[\s\-]?gravity\b",
        r"무중력(?=\s*(?:IDE|아이디이|에디터|앱|도구))|(?<![A-Za-z0-9])anti[\s\-]?gravity(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        prompt_note="Google Antigravity IDE/product -> 안티그래비티 (NEVER '무중력')",
    ),
    _rule(
        "Artificial Analysis",
        "아티피셜 어낼리시스",
        r"\bartificial\s+analysis\b",
        r"인공\s*분석|(?<![A-Za-z0-9])artificial\s+analysis(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        prompt_note="AI benchmark organization -> 아티피셜 어낼리시스 (NEVER '인공 분석')",
    ),
    _rule(
        "Three.js",
        "Three.js",
        r"\b(?:three\.?js|three\s*js|3\s*js)\b",
        r"JS\s*세\s*개|(?<![A-Za-z0-9])(?:three|3)\s*JS(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        prompt_note="JavaScript 3D library Three.js (NEVER 'JS 세 개')",
    ),
    _rule(
        "3D horse calque",
        "3D 말",
        r"\b(?:3D|three[\s\-]+d)\s+horse\b",
        r"D자\s*모양\s*말\s*세\s*마리",
        src_context_pattern=re.compile(r"\b(?:three\.?js|three\s*js|3\s*js|draw|create|render|model)\b", re.IGNORECASE),
        prompt_note="3D horse (NEVER 'D자 모양 말 세 마리')",
    ),
    _rule(
        "3D",
        "3D",
        r"\b(?:3D|three[\s\-]+d)\b",
        r"D자\s*모양(?=\s*(?:세\s*개|모델))|D자\s*세\s*개",
        src_context_pattern=re.compile(r"\b(?:three\.?js|three\s*js|3\s*js|model|horse|render|draw|create|print|graphic)\b", re.IGNORECASE),
        prompt_note="3D graphics (NEVER 'D자 모양')",
    ),
    _rule(
        "Claude",
        "클로드",
        r"(?<![A-Za-z0-9])claude(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])Claude(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        prompt_note="Anthropic Claude -> 클로드",
    ),
    _rule(
        "Opus",
        "오푸스",
        r"(?<![A-Za-z0-9])opus(?![A-Za-z0-9])",
        r"(?<![가-힣])오퍼스(?=$|[\s.,?!~·:;/()\[\]가-힣])|(?<![A-Za-z0-9])Opus(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        src_context_pattern=_AI_MODEL_CTX_RE,
        prompt_note="Anthropic Claude Opus -> 오푸스 (consistent Korean transliteration)",
    ),
    _rule(
        "Anthropic",
        "앤트로픽",
        r"(?<![A-Za-z0-9])anthropics?(?![A-Za-z0-9])",
        r"(?<![A-Za-z0-9])Anthropics?(?=$|[\s.,?!~·:;/()\[\]가-힣])",
        prompt_note="Anthropic AI -> 앤트로픽",
    ),
    _rule(
        "cold shoe",
        "콜드슈",
        r"\bcold[\s-]?shoes?\b",
        r"(?:차가운|추운)\s*신발",
        prompt_note="NOT 차가운 신발",
    ),
    _rule(
        "bayonet mount",
        "바요넷 마운트",
        r"\bbayonet[\s-]?mounts?\b",
        r"총검\s*마운트",
    ),
    _rule(
        "full frame",
        "풀프레임",
        r"\bfull[\s-]?frame\b",
        r"(?:전체|완전한|꽉\s*찬)\s*프레임",
        prompt_note="NOT 전체 프레임",
    ),
    _rule(
        "medium format",
        "중형 포맷",
        r"\bmedium[\s-]?format\b",
        r"(?:중간|보통)\s*(?:형식|포맷)",
        prompt_note="NOT 중간 형식",
    ),
    _rule(
        "large format",
        "대형 포맷",
        r"\blarge[\s-]?format\b",
        r"큰\s*형식",
    ),
    _rule(
        "crop sensor",
        "크롭 센서",
        r"\bcrop[\s-]?sensors?\b",
        r"(?:자르기|작물|수확)\s*센서",
    ),
    _rule(
        "crop factor",
        "크롭 팩터",
        r"\bcrop[\s-]?factors?\b",
        r"(?:자르기|작물|수확)\s*(?:계수|요소|인자|배율)",
    ),
    _rule(
        "crop mode",
        "크롭 모드",
        r"\bcrop[\s-]?mode\b",
        r"(?:자르기|작물|수확)\s*모드",
    ),
    _rule(
        "prime lens",
        "단렌즈",
        r"\bprime\s+lens(?:es)?\b",
        r"(?:소수|으뜸)\s*렌즈",
        prompt_note="단렌즈 or 프라임 렌즈",
    ),
    _rule(
        "kit lens",
        "번들 렌즈",
        r"\bkit\s+lens(?:es)?\b",
        r"도구(?:\s*상자)?\s*렌즈",
    ),
    _rule(
        "fisheye",
        "어안 렌즈",
        r"\bfish[\s-]?eye(?:\s+lens(?:es)?)?\b",
        r"물고기\s*눈(?:\s*렌즈)?",
    ),
    _rule(
        "tilt-shift",
        "틸트 시프트",
        r"\btilt[\s-]?shift\b",
        r"기울기[\s-]?(?:이동|전환|변환)",
    ),
    _rule(
        "depth of field",
        "피사계 심도",
        r"\bdepth\s+of\s+field\b",
        r"(?:들판|필드|분야|현장)의\s*깊이",
    ),
    _rule(
        "dynamic range",
        "다이나믹 레인지",
        r"\bdynamic\s+range\b",
        r"(?:동적|역동적)\s*범위",
    ),
    _rule(
        "white balance",
        "화이트 밸런스",
        r"\bwhite\s+balance\b",
        r"(?:하얀|흰색|백색)\s*(?:균형|밸런스)",
    ),
    _rule(
        "color science",
        "컬러 사이언스",
        r"\bcolor\s+science\b",
        r"(?:색상|색채|색|컬러)\s*과학",
    ),
    _rule(
        "color grading",
        "컬러 그레이딩",
        r"\bcolor\s+grad(?:e|ing)\b",
        r"(?:색상|색채)\s*(?:등급|채점)",
    ),
    _rule(
        "complementary color",
        "보색",
        r"\bcompl[ei]mentary\s+colou?rs?\b",
        r"보완\s*색",
        prompt_note="NOT 보완색",
    ),
    _rule(
        "saturation",
        "채도",
        r"\bsaturation\b",
        r"포화도",
        src_context_pattern=_COLOR_PHOTO_CTX_RE,
        prompt_note="NOT 포화도 (color/photo context)",
    ),
    _rule(
        "desaturate",
        "채도 낮추기",
        r"\bdesaturat(?:e|ed|ing)\b",
        prompt_note="채도를 빼다/낮추다 (NOT 탈포화)",
    ),
    _rule(
        "focus breathing",
        "포커스 브리딩",
        r"\bfocus\s+breathing\b",
        r"초점\s*(?:호흡|숨쉬기)",
    ),
    _rule(
        "focus peaking",
        "포커스 피킹",
        r"\bfocus\s+peaking\b",
        r"초점\s*엿보기",
    ),
    _rule(
        "focus hunting",
        "포커스 헌팅",
        r"\bfocus\s+hunting\b",
        r"초점\s*사냥",
    ),
    _rule(
        "weather sealing",
        "방진방적",
        r"\bweather[\s-]?seal(?:ed|ing)\b",
        r"(?:날씨|기상)\s*(?:밀봉|차단|실링)",
    ),
    _rule(
        "lens flare",
        "렌즈 플레어",
        r"\blens\s+flares?\b",
        r"렌즈\s*(?:불꽃|섬광|신호탄)",
    ),
    _rule(
        "lens barrel",
        "배럴",
        r"\b(?:lens\s+)?barrels?\b",
        r"(?:바(?:レル|레르|렐|랠)|배렐|통)",
        src_context_pattern=_CAMERA_CTX_RE,
        negative_src_context_pattern=_WEAPON_CTX_RE,
    ),
    _rule(
        "dual native ISO",
        "듀얼 네이티브 ISO",
        r"\bdual\s+native\s+iso\b",
        r"이중\s*(?:원주민|토착|고유)\s*ISO",
    ),
    _rule(
        "zebra pattern",
        "지브라 패턴",
        r"\bzebra\s+patterns?\b",
        r"얼룩말\s*패턴",
    ),
    _rule(
        "false color",
        "폴스 컬러",
        r"\bfalse\s+color\b",
        r"(?:거짓|가짜)\s*(?:색상|컬러)",
    ),
    _rule(
        "readout speed",
        "리드아웃 속도",
        r"\bread[\s-]?out\s+speeds?\b",
        r"(?:읽기|낭독)\s*속도",
        src_context_pattern=_CAMERA_CTX_RE,
    ),
    _rule(
        "mirrorless",
        "미러리스",
        r"\bmirror[\s-]?less\b",
        r"거울(?:이)?\s*없는",
    ),
    _rule(
        "viewfinder",
        "뷰파인더",
        r"\bview[\s-]?finders?\b",
        r"(?:보기|전망)\s*찾기",
    ),
    _rule(
        "rangefinder",
        "레인지파인더",
        r"\brange[\s-]?finders?\b",
        r"거리\s*측정기",
        src_context_pattern=_CAMERA_CTX_RE,
    ),
    _rule(
        "burst shooting",
        "연사 촬영",
        r"\bburst\s+shooting\b",
        r"(?:폭발|버스트)\s*사격",
        negative_src_context_pattern=_WEAPON_CTX_RE,
    ),
    _rule(
        "fast/continuous shooting",
        "연사 촬영",
        r"\b(?:fast|rapid|continuous|high[\s-]?speed)\s+shooting\b",
        r"(?:빠른|고속|연속)\s*사격",
        src_context_pattern=_CAMERA_CTX_RE,
        negative_src_context_pattern=_WEAPON_CTX_RE,
    ),
    _rule(
        "shooting",
        "촬영",
        r"\b(?:shooting|shoot)\b",
        r"(?<![가-힣])사격",
        src_context_pattern=_CAMERA_CTX_RE,
        negative_src_context_pattern=_WEAPON_CTX_RE,
        prompt_note="NOT 사격 (camera context)",
    ),
    _rule(
        "form factor",
        "폼 팩터",
        r"\bform\s+factors?\b",
        r"(?:형태|형식|양식)\s*(?:요소|요인|인자)",
    ),
    _rule(
        "flagship",
        "플래그십",
        r"\bflagship\b",
        r"(?:주력선|기함)",
        src_context_pattern=re.compile(r"\b(?:camera|phone|smartphone|device|model|body|sensor|tech|series|nikon|sony|canon|apple|samsung)\b", re.IGNORECASE),
    ),
    # ── 사진 보정 · Lightroom · Photoshop (ASR 동음이의어 'mass'→마스크, 'developing'→보정) ──
    _rule(
        "luminosity mask",
        "휘도 마스크",
        r"\bluminosity\s+(?:masks?|mass)\b",
        r"(?:광도|휘도|발광|조도)\s*(?:질량|덩어리|매스)",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        prompt_note="휘도 마스크/루미노시티 마스크 (NOT 광도 질량)",
    ),
    _rule(
        "rapid mask",
        "래피드 마스크",
        r"\brapid\s+(?:mask|mass)(?:\s*\d+)?\b",
        r"래피드\s*(?:매스|질량)",
        src_context_pattern=_PHOTO_EDIT_PLUGIN_CTX_RE,
        prompt_note="래피드 마스크 (NOT 래피드 매스)",
    ),
    _rule(
        "mask (ASR mass)",
        "마스크",
        r"\b(?:refining|modifying|calculating|making|creating)\s+mass\b|\bmass\s+calculations?\b",
        r"(?<![가-힣])질량(?=(?:\s*(?:을|를|이|가|의|에|계산|수정|조정|생성|정교)|$|\s|[.,?!]))",
        src_context_pattern=_PHOTO_EDIT_PLUGIN_CTX_RE,
        negative_src_context_pattern=_PHYSICS_MASS_NEG_CTX_RE,
        prompt_note="마스크 (Whisper 'mask' 인식오류 보정, NOT 질량)",
    ),
    _rule(
        "image developing",
        "이미지 보정",
        r"\bimage\s+develop(?:ing|ment)\b",
        r"이미지\s*개발",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        negative_src_context_pattern=_SOFTWARE_DEV_CTX_RE,
        prompt_note="이미지 현상/보정 (NOT 개발)",
    ),
    _rule(
        "developing process/portion/steps",
        "보정",
        r"\bdeveloping\s+(?:process|portion|steps?|workflow|stage)\b",
        r"개발(?=\s*(?:과정|단계|부분|절차|스텝|워크플로우))",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        negative_src_context_pattern=_SOFTWARE_DEV_CTX_RE,
        prompt_note="보정/현상 (NOT 개발)",
    ),
    _rule(
        "creative developing",
        "창의적인 보정",
        r"\bcreative\s+developing\b",
        r"창작\s*개발|창의적(?:인)?\s*개발",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        negative_src_context_pattern=_SOFTWARE_DEV_CTX_RE,
        prompt_note="창의적인 보정/현상 (NOT 창작 개발)",
    ),
    _rule(
        "develop image/photo",
        "사진 보정",
        r"\bdevelop(?:s|ed|ing)?\s+(?:their\s+|my\s+|your\s+)?(?:images?|photos?|raw\s+files?)\b",
        r"(?:이미지|사진|원본\s*파일)(?:을|를|들)?\s*개발",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        negative_src_context_pattern=_SOFTWARE_DEV_CTX_RE,
        prompt_note="사진 현상/보정 (NOT 개발)",
    ),
    # ── IT · AI · 소프트웨어 · 게임 ──
    _rule(
        "dark mode",
        "다크 모드",
        r"\bdark\s+mode\b",
        r"(?:어두운|어둠|암흑)\s*모드",
    ),
    _rule(
        "light mode",
        "라이트 모드",
        r"\blight\s+mode\b",
        r"(?:밝은|빛)\s*모드",
        src_context_pattern=_TECH_CTX_RE,
    ),
    _rule(
        "open source",
        "오픈소스",
        r"\bopen[\s-]?source\b",
        r"(?:열린|개방된)\s*(?:출처|원천|소스)",
    ),
    _rule(
        "pull request",
        "풀 리퀘스트",
        r"\bpull\s+requests?\b",
        r"(?:당기기|끌어오기)\s*요청",
    ),
    _rule(
        "dead pixel",
        "데드 픽셀",
        r"\bdead\s+pixels?\b",
        r"(?:죽은|사망한)\s*픽셀",
    ),
    _rule(
        "hot pixel",
        "핫 픽셀",
        r"\bhot\s+pixels?\b",
        r"(?:뜨거운|더운)\s*픽셀",
    ),
    _rule(
        "ray tracing",
        "레이 트레이싱",
        r"\bray[\s-]?tracing\b",
        r"(?:광선|빛줄기)\s*추적",
    ),
    _rule(
        "refresh rate",
        "주사율",
        r"\brefresh\s+rates?\b",
        r"(?:새로\s*고침|갱신)\s*(?:속도|비율|율)",
    ),
    _rule(
        "motherboard",
        "메인보드",
        r"\bmother[\s-]?boards?\b",
        r"(?:어머니|엄마|모체)\s*보드",
    ),
    _rule(
        "overclocking",
        "오버클럭",
        r"\bover[\s-]?clock(?:ing|ed|s)?\b",
        r"(?:과도한|초과)\s*시계|과클럭",
    ),
    _rule(
        "blue screen",
        "블루스크린",
        r"\bblue\s+screens?\b",
        r"파란\s*화면",
        src_context_pattern=_TECH_CTX_RE,
    ),
    _rule(
        "frame drop",
        "프레임 드랍",
        r"\bframe[\s-]?drops?\b",
        r"프레임\s*(?:낙하|떨어짐|하락)",
    ),
    _rule(
        "easter egg",
        "이스터 에그",
        r"\beaster\s+eggs?\b",
        r"부활절\s*(?:달걀|계란)",
        src_context_pattern=_TECH_CTX_RE,
    ),
    _rule(
        "B-roll",
        "B롤",
        r"\bb[\s-]?rolls?\b",
        r"B[\s-]?(?:빵|두루마리|롤빵)",
    ),
    _rule(
        "noise canceling",
        "노이즈 캔슬링",
        r"\bnoise[\s-]?cancell?(?:ing|ation)\b",
        r"소음\s*(?:취소|해지)",
    ),
    # ── 사진·삼각대·촬영 액세서리 보완 (BPE 혼입 및 직역 방지) ──
    _rule(
        "tripod",
        "삼각대",
        r"\btri\s*pods?\b",
        r"(?:트립|트라이)\s*odal",
        prompt_note="tripod -> 삼각대",
    ),
    _rule(
        "silent mode",
        "무음 모드",
        r"\bsil\s*ent\s+mode\b",
        r"(?:실런트|사일런트)\s*모드",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="camera silent shooting mode -> 무음 모드",
    ),
    _rule(
        "lens hood",
        "렌즈 후드",
        r"\blens\s+hoods?\b",
        r"렌즈\s*헤드",
        prompt_note="lens hood -> 렌즈 후드 (NEVER 렌즈 헤드)",
    ),
    _rule(
        "lens foot",
        "렌즈 풋",
        r"\b(?:lens\s+(?:comes\s+with\s+(?:one|a)\s+)?foot|lens\s+foot|tripod\s+foot|collar\s+foot|its\s+foot)\b",
        r"렌즈(?:에|의)\s*발",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="telephoto lens tripod foot -> 렌즈 풋 (NEVER 렌즈에 발; do not convert 'foot of')",
    ),
    _rule(
        "Fujifilm",
        "후지필름",
        r"\bfujifilm\b",
        r"(?<![가-힣])후지\s*필름\s*[미기]|후지필름[미기]|(?<![A-Za-z0-9])Fujifilm(?![A-Za-z0-9])",
        src_context_pattern=_CAMERA_CTX_RE,
        negative_src_context_pattern=_MOUNT_FUJI_NEG_CTX_RE,
        prompt_note="Fujifilm camera brand -> 후지필름",
        consistent_product_name=True,
    ),
    _rule(
        "Fuji",
        "후지",
        r"\bfuji\b",
        r"(?<![가-힣])후지(?:미|기|사)(?=$|[^가-힣]|로|으로|에|에서|가|는|를|와|과|랑|도|만|의|부터|까지)|(?<![A-Za-z0-9\-])Fuji(?![A-Za-z0-9\-]|산|필름)",
        src_context_pattern=_CAMERA_CTX_RE,
        negative_src_context_pattern=_MOUNT_FUJI_NEG_CTX_RE,
        prompt_note="Fuji camera brand -> 후지 (NEVER 후지미/후지기 or untranslated Fuji)",
        consistent_product_name=True,
    ),
    _rule(
        "walkaround lens",
        "휴대용 렌즈",
        r"\bwalk[\s\-]?around\s+lens(?:es)?\b",
        r"(?:보행용|산책용|걷기용)\s*렌즈",
        prompt_note="walkaround lens -> 휴대용 렌즈/스냅용 렌즈 (NEVER 보행용 렌즈)",
    ),
    _rule(
        "Laowa",
        "라오와",
        r"\blao(?:wa|ua|uwa)\b",
        r"(?<![A-Za-z0-9])Lau?[wu]?a(?![A-Za-z0-9])",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="Laowa lens brand -> 라오와",
        consistent_product_name=True,
    ),
    _rule(
        "effort mode",
        "작업 강도 모드",
        r"\beffort\s+mode\b",
        r"노력\s*모드",
        src_context_pattern=_AI_MODEL_CTX_RE,
        prompt_note="AI effort mode -> 작업 강도 모드/추론 강도 모드 (NEVER 노력 모드)",
    ),
    _rule(
        "tripod knobs",
        "조절 노브",
        r"\bknobs?\b",
        r"조절\s*줄기",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="tripod/camera tightening knob -> 조절 노브/노브 (NEVER 조절 줄기)",
    ),
    _rule(
        "tripod hook",
        "고리",
        r"\bhook\b",
        r"(?<![가-힣])호크(?:\s*메커니즘)?",
        src_context_pattern=_TRIPOD_CTX_RE,
        prompt_note="tripod center-column weight hook -> 고리 (NEVER 호크)",
    ),
    _rule(
        "retract tripod",
        "접다/집어넣다",
        r"\bretract(?:s|ed|ing)?\b",
        None,
        src_context_pattern=_TRIPOD_CTX_RE,
        prompt_note="retract tripod legs/column -> 접다/집어넣다 (NEVER 거두다)",
    ),
    _rule(
        "wet environment",
        "습한 환경",
        r"\bwet\s+environment\b",
        r"(?<![A-Za-z0-9])wet\s*환경",
        prompt_note="wet environment -> 습한 환경 (NEVER untranslated 'wet 환경')",
    ),
    _rule(
        "extended EXIF data",
        "확장 EXIF 데이터",
        r"\bextended\s+ex(?:if|it)\s+data\b",
        r"확장(?:된)?\s*출력\s*데이터",
        src_context_pattern=_CAMERA_CTX_RE,
        prompt_note="photography metadata EXIF -> EXIF 데이터 (ASR 'exit' error guard)",
    ),
    # ── 천문 · 행성 · 과학 · 화학 표준 명칭 ──
    _rule(
        "Neptune",
        "해왕성",
        r"\bneptune\b",
        r"(?<![가-힣])(?:(?:네|냅|넵)\s*ptune|넵튠|냅튠)|(?<![A-Za-z0-9])Neptune(?![A-Za-z0-9])",
        negative_src_context_pattern=_NEPTUNE_NEG_CTX_RE,
        prompt_note="planet Neptune -> 해왕성 (NEVER 넵튠/네ptune)",
    ),
    _rule(
        "Pluto",
        "명왕성",
        r"\bpluto\b",
        r"(?<![가-힣])플루토|(?<![A-Za-z0-9])Pluto(?![A-Za-z0-9])",
        negative_src_context_pattern=_PLUTO_NEG_CTX_RE,
        prompt_note="dwarf planet Pluto -> 명왕성 (NEVER 플루토)",
    ),
    _rule(
        "Uranus",
        "천왕성",
        r"\buranus\b",
        r"(?<![가-힣])(?:우라누스|유라너스)|(?<![A-Za-z0-9])Uranus(?![A-Za-z0-9])",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        prompt_note="planet Uranus -> 천왕성",
    ),
    _rule(
        "Saturn",
        "토성",
        r"\bsaturn\b",
        r"(?<![가-힣])(?:새턴|사턴)|(?<![A-Za-z0-9])Saturn(?![A-Za-z0-9])",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        negative_src_context_pattern=_SATURN_NEG_CTX_RE,
        prompt_note="planet Saturn -> 토성",
    ),
    _rule(
        "Jupiter",
        "목성",
        r"\bjupiter\b",
        r"(?<![가-힣])(?:주피터|유피테르)|(?<![A-Za-z0-9])Jupiter(?![A-Za-z0-9])",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        prompt_note="planet Jupiter -> 목성",
    ),
    _rule(
        "Mars",
        "화성",
        r"\bmars\b",
        r"(?<![가-힣])마르스|(?<![A-Za-z0-9])Mars(?![A-Za-z0-9])",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        negative_src_context_pattern=_MARS_NEG_CTX_RE,
        prompt_note="planet Mars -> 화성",
    ),
    _rule(
        "Venus",
        "금성",
        r"\bvenus\b",
        r"(?<![가-힣])비너스|(?<![A-Za-z0-9])Venus(?![A-Za-z0-9])",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        negative_src_context_pattern=_VENUS_NEG_CTX_RE,
        prompt_note="planet Venus -> 금성",
    ),
    _rule(
        "Mercury (planet)",
        "수성",
        r"\bmercury\b",
        r"(?<![가-힣])머큐리|(?<![A-Za-z0-9])Mercury(?![A-Za-z0-9])",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        negative_src_context_pattern=_MERCURY_NEG_CTX_RE,
        prompt_note="planet Mercury -> 수성",
    ),
    _rule(
        "hydrogen (element)",
        "수소",
        r"\bhydrogen\b",
        r"(?<![가-힣])하이드로젠",
        src_context_pattern=_CHEMISTRY_NEG_CTX_RE,
        negative_src_context_pattern=_AI_MODEL_CTX_RE,
        prompt_note="chemical element/astronomy hydrogen -> 수소 (NEVER 하이드로젠)",
    ),
    _rule(
        "supercritical",
        "초임계",
        r"\bsuper\s*critical\b",
        r"(?:완전|슈퍼)\s*임계",
        prompt_note="supercritical fluid/state -> 초임계 (NEVER 완전 임계)",
    ),
    _rule(
        "superionic ice",
        "초이온 얼음",
        r"\bsuper\s*ionic\s+ice\b",
        r"슈퍼\s*이온\s*(?:아이스|얼음)",
        prompt_note="superionic ice -> 초이온 얼음",
    ),
    _rule(
        "rocky core",
        "암석 핵",
        r"\brock(?:y)?\s+core\b",
        r"(?:바위|돌)\s*핵심",
        src_context_pattern=_SPACE_ASTRO_CTX_RE,
        prompt_note="planetary rocky core -> 암석 핵 (NEVER 바위 핵심)",
    ),
    _rule(
        "educated speculation",
        "근거 있는 추측",
        r"\beducated\s+(?:speculation|guess(?:es)?)\b",
        r"교육(?:된|받은)\s*추측",
        prompt_note="educated speculation/guess -> 근거 있는 추측 (NEVER 교육된 추측)",
    ),
    _rule(
        "mm-hmm filler",
        "음...",
        r"^\s*(?:mm-?hmm|mhm|hmm+)\s*[.!]?\s*$",
        r"^(?:음음+|응응+|흠흠+)[.!]?$",
        prompt_note="spoken humming interjection -> 음... (single sustained sound for dubbing)",
    ),
    _rule(
        "penetrating fluid",
        "침투 윤활유",
        r"\bpenetrating\s+(?:fluid|oil)\b",
        r"침투성\s*(?:유액|유체|액체)",
        src_context_pattern=re.compile(r"\b(?:bolt|nut|wrench|breaker\s+bar|rust|rusted|suspension|hub|bearing|strut|car|truck)\b", re.IGNORECASE),
        prompt_note="침투 윤활유 / 방청 윤활제 (automotive maintenance, NOT 침투성 유체/유액)",
    ),
    _rule(
        "socket (ASR sock)",
        "소켓",
        r"\bsock\b(?=\s+(?:that\s+fits|on\s+the|for\s+the)\b)",
        r"(?<![가-힣])양말",
        src_context_pattern=re.compile(r"\b(?:hub|bearing|bolt|nut|wrench|ratchet|hammer|strut|vise|suspension)\b", re.IGNORECASE),
        prompt_note="소켓 (Whisper 'socket' misrecognition in workshop context, NOT 양말)",
    ),
    _rule(
        "smear (climbing)",
        "스미어링",
        r"\bflat\s+smear(?:\s+working)?\b|\bsmear\s+on\s+it\b",
        r"(?:바르는\s*느낌|문질러\s*붙이)",
        src_context_pattern=re.compile(r"\b(?:climb|climbing|hold|holds|heel|toe|rubber|volume|wall|footwork)\b", re.IGNORECASE),
        prompt_note="스미어링 (rock climbing footwork, NOT 바르다)",
    ),
    _rule(
        "linear gradient",
        "선형 그라데이션",
        r"\blinear\s+gradients?\b",
        r"선형\s*그라디언트",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        prompt_note="선형 그라데이션 (consistent Lightroom/Photoshop gradient term)",
    ),
    _rule(
        "dehaze (ASR D Haze)",
        "디헤이즈",
        r"\b(?:de[\s\-]?haze|d\s+haze)\b",
        r"D\s*헤이즈",
        src_context_pattern=_EDITING_DEVELOP_CTX_RE,
        prompt_note="디헤이즈 (Lightroom Dehaze slider, NOT D 헤이즈)",
    ),
    _rule(
        "texture (ASR text in Lightroom)",
        "텍스처",
        r"\b(?:bring\s+up|increase|add|adjust)\s+(?:the\s+)?text(?:ure)?\b",
        r"(?<![가-힣])텍스트(?=(?:를|을|가|이|도|\s|$))",
        src_context_pattern=re.compile(r"\b(?:lightroom|sharpness|clarity|dehaze|vibrance|highlights|shadows)\b", re.IGNORECASE),
        prompt_note="텍스처 (Lightroom Texture slider, NOT 텍스트)",
    ),
)


_BUILTIN_JA_KO_RULES: tuple[TerminologyRule, ...] = (
    _rule(
        "何とかして",
        "좀 어떻게 해",
        r"何とかして",
        r"좀\s+어떻게\s+좀\s+해",
        prompt_note="a single colloquial request",
    ),
    _rule(
        "腕を上げたので",
        "실력이 늘었으니",
        r"腕を上げ(?:た|ました)ので",
        r"팔을\s*(?:들었|올렸)으니",
        src_context_pattern=re.compile(r"上手|うまく|練習|成長|スキル|実力"),
        prompt_note="skill improvement",
    ),
)


def is_korean_target_lang(target_lang: Optional[str]) -> bool:
    clean = str(target_lang or "ko").strip().lower()
    return clean in ("ko", "kor", "korean", "한국어") or clean.startswith("ko-")


def is_english_or_auto_source(source_lang: Optional[str]) -> bool:
    clean = str(source_lang or "").strip().lower()
    return (
        not clean
        or clean == "auto"
        or clean == "the source language"
        or clean in ("en", "eng", "english", "영어")
        or clean.startswith("en-")
    )


def _builtin_rules_for_source(source_lang: Optional[str]) -> tuple[TerminologyRule, ...]:
    if is_english_or_auto_source(source_lang):
        return _BUILTIN_EN_KO_RULES
    clean = str(source_lang or "").strip().lower()
    if clean in ("ja", "jpn", "japanese", "일본어") or clean.startswith("ja-"):
        return _BUILTIN_JA_KO_RULES
    return ()


def repair_contextual_asr_terms(text: str, *, source_lang: str, context: str) -> str:
    """Correct ambiguous English product homophones only when the source supports that reading."""
    if not is_english_or_auto_source(source_lang):
        return text
    recovered = text
    if re.search(r"\b(?:lightroom|photoshop|highlights|shadows|white\s+balance|exposure|clarity|sharpness)\b", context, re.IGNORECASE):
        recovered = re.sub(r"\bAduby\b", "Adobe", recovered)
        recovered = re.sub(r"\brawfire\b", "RAW file", recovered, flags=re.IGNORECASE)
        recovered = re.sub(r"\bD\s+Haze\b", "Dehaze", recovered)
        recovered = re.sub(r"\bclar\s+ity\b", "clarity", recovered, flags=re.IGNORECASE)
        recovered = re.sub(r"\bvibrants\b", "vibrance", recovered, flags=re.IGNORECASE)
        recovered = re.sub(r"\b(bring\s+up\s+the\s+)text\b", r"\1texture", recovered, flags=re.IGNORECASE)
    if re.search(r"\b(?:database|distributed|sql|postgres\w*|cockroach\w*|transactions?|isolation|raft)\b", context, re.IGNORECASE):
        recovered = re.sub(r"\basset\s+compliant\b", "ACID compliant", recovered, flags=re.IGNORECASE)
        recovered = re.sub(r"\basset\s+transactions?\b", "ACID transactions", recovered, flags=re.IGNORECASE)
    if re.search(r"\b(?:brain|sleep|neuron\w*|neurotransmitter|hypothalamus|melatonin|cortex)\b", context, re.IGNORECASE):
        recovered = re.sub(r"\bgabba\b", "GABA", recovered, flags=re.IGNORECASE)
    if not _CODEX_CONTEXT_RE.search(context):
        return recovered
    recovered = _CODEX_ALIAS_RE.sub(lambda match: (match["app"] or "") + "Codex", recovered)
    if _CHATGPT_DOT_CTX_RE.search(context) or re.search(r"\b(?:agents?|codex|tools?|skills?)\b", context, re.IGNORECASE):
        recovered = _SPLIT_MCP_RE.sub("MCP", recovered)
    return recovered


def extract_custom_glossary_keys(glossary: Optional[str]) -> set[str]:
    """사용자 용어집(`원어=번역`)에서 소문자 키 집합을 추출합니다."""
    keys: set[str] = set()
    for raw_line in str(glossary or "").replace("\r\n", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if "=" in line:
            key = line.split("=", 1)[0].strip().lower()
        elif ":" in line:
            key = line.split(":", 1)[0].strip().lower()
        else:
            key = line.lower()
        if key:
            keys.add(key)
    return keys


def _is_overridden_by_glossary(rule: TerminologyRule, custom_keys: set[str]) -> bool:
    if not custom_keys:
        return False
    term_low = rule.term.lower()
    if term_low in custom_keys:
        return True
    return any(rule.src_pattern.search(k) is not None for k in custom_keys)


def _rule_context_matches(rule: TerminologyRule, combined_source: str) -> bool:
    if rule.negative_src_context_pattern is not None and rule.negative_src_context_pattern.search(combined_source):
        return False
    if rule.src_context_pattern is not None and not rule.src_context_pattern.search(combined_source):
        return False
    return True


def prefer_contextual_product_glossary(
    lines: list[str],
    *,
    source_lang: str,
    target_lang: str,
    context: str,
    glossary: str,
    explicit_glossary: Optional[str],
) -> str:
    """Put verified names in the translation prompt before a model can omit or paraphrase them."""
    if not is_korean_target_lang(target_lang):
        return glossary
    source = "\n".join(lines)
    explicit_keys = extract_custom_glossary_keys(glossary if explicit_glossary is None else explicit_glossary)
    candidates = [(rule, match.group()) for rule in _builtin_rules_for_source(source_lang)
                  if rule.consistent_product_name and _rule_context_matches(rule, context)
                  and not _is_overridden_by_glossary(rule, explicit_keys)
                  and (match := rule.src_pattern.search(source))]
    if not candidates:
        return glossary

    from core.service.lexicon_service import get_default_lexicon_service

    lexicon = get_default_lexicon_service()
    if lexicon is not None:
        hints, _ = lexicon.extract_prompt_hints(lines, source_lang=source_lang, target_lang=target_lang, max_entries=16)
        lexicon_keys = extract_custom_glossary_keys("\n".join(hints))
        candidates = [(rule, term) for rule, term in candidates if not _is_overridden_by_glossary(rule, lexicon_keys)]
    if not candidates:
        return glossary

    # Retain other entries and replace only generated aliases for the matched products.
    retained = [line for line in glossary.splitlines() if not any(
        _is_overridden_by_glossary(rule, {line.partition("=")[0].strip().casefold()}) for rule, _ in candidates
    )]
    preferred = [f"{rule.term}={rule.preferred_ko}" for rule, _ in candidates]
    preferred.extend(f"{term}={rule.preferred_ko}" for rule, term in candidates
                     if term.isalpha() and term.casefold() != rule.term.casefold())
    return "\n".join([*preferred, *retained])


def extract_matching_terminology_hints(
    lines: Iterable[str],
    *,
    source_lang: Optional[str] = "en",
    target_lang: Optional[str] = "ko",
    existing_glossary: Optional[str] = None,
    max_entries: int = 12,
) -> list[str]:
    """현재 배치 원문에 등장한 사용자 통합 사전(Lexicon) 및 내장 도메인 용어만 골라 프롬프트용 힌트를 반환합니다."""
    line_list = [str(x or "").strip() for x in lines if str(x or "").strip()]
    if not line_list:
        return []
    combined_source = " ".join(line_list)
    custom_keys = extract_custom_glossary_keys(existing_glossary)

    hints: list[str] = []
    seen_terms: set[str] = set()

    # 1) 사용자 통합 사전(Lexicon) 최우선 주입 (모든 언어쌍 지원, 배치 원문 매칭 항목만 O(1) 추출)
    try:
        from core.service.lexicon_service import get_default_lexicon_service

        lex_svc = get_default_lexicon_service()
    except Exception:
        lex_svc = None
    if lex_svc is not None:
        lex_hints, _ = lex_svc.extract_prompt_hints(
            line_list,
            source_lang=source_lang,
            target_lang=target_lang,
            max_entries=max_entries,
        )
        for lh in lex_hints:
            term_part = lh.split("=", 1)[0].strip()
            low = term_part.lower()
            if not term_part or low in seen_terms:
                continue
            seen_terms.add(low)
            custom_keys.add(low)
            hints.append(lh)
            if len(hints) >= max_entries:
                return hints

    # 2) 사용자 용어집·Lexicon에 없는 내장 규칙만 보충
    if not is_korean_target_lang(target_lang):
        return hints

    for rule in _builtin_rules_for_source(source_lang):
        if rule.term.lower() in seen_terms:
            continue
        if _is_overridden_by_glossary(rule, custom_keys):
            continue
        if not rule.src_pattern.search(combined_source):
            continue
        if not _rule_context_matches(rule, combined_source):
            continue
        seen_terms.add(rule.term.lower())
        note_suffix = f" ({rule.prompt_note})" if rule.prompt_note else ""
        hints.append(f"{rule.term}={rule.preferred_ko}{note_suffix}")
        if len(hints) >= max_entries:
            break
    return hints


def format_terminology_hints_block(
    lines: Iterable[str],
    *,
    source_lang: Optional[str] = "en",
    target_lang: Optional[str] = "ko",
    existing_glossary: Optional[str] = None,
    max_entries: int = 12,
) -> str:
    """KV Prefix Cache를 깨지 않고 유저 프롬프트에 삽입할 도메인·사용자 사전 용어 힌트 블록을 생성합니다."""
    hints = extract_matching_terminology_hints(
        lines,
        source_lang=source_lang,
        target_lang=target_lang,
        existing_glossary=existing_glossary,
        max_entries=max_entries,
    )
    if not hints:
        return ""
    rows = "\n".join(f"- {entry}" for entry in hints)
    if is_korean_target_lang(target_lang):
        return (
            "[Domain Terminology Hints - use these natural Korean terms, NEVER literal calques]\n"
            f"{rows}\n\n"
        )
    return (
        "[Custom Lexicon & Terminology Hints - MUST follow these preferred translations]\n"
        f"{rows}\n\n"
    )


def correct_korean_translation_calques(
    source_text: str,
    translated_text: str,
    *,
    source_lang: Optional[str] = "en",
    target_lang: Optional[str] = "ko",
    batch_source_context: str = "",
    custom_glossary: Optional[str] = None,
    explicit_glossary: Optional[str] = None,
) -> str:
    """원문과 번역문을 대조해 사용자 사전과 내장 한국어 직역 교정 규칙을 적용합니다."""
    src = str(source_text or "").strip()
    tgt = str(translated_text or "").strip()
    if not src or not tgt:
        return tgt

    fixed = (
        sanitize_korean_mixed_script_bleed(tgt, target_lang=target_lang or "ko")
        if is_korean_target_lang(target_lang)
        else tgt
    )
    custom_keys = extract_custom_glossary_keys(custom_glossary)
    explicit_keys = custom_keys if explicit_glossary is None else extract_custom_glossary_keys(explicit_glossary)

    # 1) 사용자 통합 사전(Lexicon) 결정적 교정 최우선 적용 (모든 언어쌍 지원)
    try:
        from core.service.lexicon_service import get_default_lexicon_service

        lex_svc = get_default_lexicon_service()
    except Exception:
        lex_svc = None
    if lex_svc is not None:
        fixed, _ = lex_svc.apply_subtitle_corrections(
            src,
            fixed,
            source_lang=source_lang,
            target_lang=target_lang,
            record_hits=True,
        )
        lex_hints, _ = lex_svc.extract_prompt_hints(
            [src],
            source_lang=source_lang,
            target_lang=target_lang,
            max_entries=16,
        )
        for lh in lex_hints:
            key = lh.split("=", 1)[0].strip().lower()
            if key:
                custom_keys.add(key)
                explicit_keys.add(key)

    if not is_korean_target_lang(target_lang):
        return fixed

    if re.search(r"\bmegapixels?\b", src, re.IGNORECASE) and "메가픽셀" in fixed:
        fixed = re.sub(
            r"\b(\d+)\s*메가픽셀",
            lambda m: f"{int(m.group(1)) * 100:,}만 화소",
            fixed,
        )
    if (
        re.search(r"\bmil\b", src, re.IGNORECASE)
        and not re.search(r"\b(?:million|megapixels?|pixels?)\b", src, re.IGNORECASE)
        and _LENS_FOCAL_MIL_CTX_RE.search(f"{batch_source_context} {src}")
        and "만 화소" in fixed
    ):
        # 구어체 렌즈 초점거리 "20 mil / 35 mil"을 million(화소)으로 오인한 '2000만에서 3500만 화소' -> '20mm에서 35mm' 교정
        def _mil_to_mm(num_str: str) -> Optional[str]:
            val = int(num_str.replace(",", ""))
            if val >= 800 and val % 100 == 0:
                return f"{val // 100}mm"
            return None

        fixed = re.sub(
            r"(\d[\d,]*)\s*만(\s*(?:에서|부터|~|-|–)\s*)(\d[\d,]*)\s*만\s*화소(?:\s*정도)?",
            lambda m: (
                f"{a}{m.group(2)}{b}"
                if (a := _mil_to_mm(m.group(1))) and (b := _mil_to_mm(m.group(3)))
                else m.group(0)
            ),
            fixed,
        )
        fixed = re.sub(
            r"(\d[\d,]*)\s*만\s*화소(?:\s*정도)?",
            lambda m: _mil_to_mm(m.group(1)) or m.group(0),
            fixed,
        )
    if re.search(r"\bwho\s+are\s+you\b", src, re.IGNORECASE):
        fixed = re.sub(r"당신은\s+누구(?:죠|세요|인가요)\??", "누구세요?", fixed)

    combined_ctx = f"{batch_source_context} {src}".strip() if batch_source_context else src
    if re.search(r"\brocket|propulsion|turbopump|preburner|combustion\s+cycle\b", combined_ctx, re.IGNORECASE):
        fixed = re.sub(r"연소\s*순환", "연소 사이클", fixed)
    if re.search(r"\bpineal\b", src, re.IGNORECASE) and re.search(r"\b(?:sleep|melatonin|brain|hypothalamus|circadian)\b", combined_ctx, re.IGNORECASE):
        fixed = re.sub(r"송과선", "송과체", fixed)
    if re.search(r"\bretract(?:s|ed|ing)?\b", src, re.IGNORECASE) and _TRIPOD_CTX_RE.search(combined_ctx):
        fixed = re.sub(r"거두(?:어들)?일(?=\s|$)", "접을", fixed)
        fixed = re.sub(r"거두(?:어들)?는(?=\s|$)", "접는", fixed)
        fixed = re.sub(r"거두(?:어들)?[어여](?=\s|$)", "접어", fixed)
    for rule in _builtin_rules_for_source(source_lang):
        if rule.calque_pattern is None:
            continue
        if _is_overridden_by_glossary(rule, explicit_keys if rule.consistent_product_name else custom_keys):
            continue
        if not rule.src_pattern.search(src):
            continue
        if not _rule_context_matches(rule, combined_ctx):
            continue
        if rule.calque_pattern.search(fixed):
            fixed = sub_with_korean_josa(
                rule.calque_pattern,
                lambda _m, rep=rule.preferred_ko: rep,
                fixed,
            )
    if str(source_lang or "").strip().lower().split("-")[0] in {"en", "eng", "english"}:
        fixed = correct_explicit_en_ko_clock_period(src, fixed) or fixed
    return fixed
