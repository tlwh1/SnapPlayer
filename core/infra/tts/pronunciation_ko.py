"""한국어 더빙(TTS) 전용 발음 정규화(G2P 전처리) 및 실시간 비동기 고유명사 발음 사전.

화면 자막 텍스트(예: "니콘 Z9 II 8.3K 60fps")는 그대로 유지한 채,
TTS 합성 직전 텍스트만 자연스러운 한국어 구어체 발음("니콘 지나인 투 8.3케이 60프레임")으로
0ms 지연으로 치환합니다.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Callable, Mapping, Optional

from core.logger import get_logger

logger = get_logger("substream.tts.pronunciation_ko")

_ALPHA_KO_MAP: dict[str, str] = {
    "A": "에이",
    "B": "비",
    "C": "씨",
    "D": "디",
    "E": "이",
    "F": "에프",
    "G": "지",
    "H": "에이치",
    "I": "아이",
    "J": "제이",
    "K": "케이",
    "L": "엘",
    "M": "엠",
    "N": "엔",
    "O": "오",
    "P": "피",
    "Q": "큐",
    "R": "알",
    "S": "에스",
    "T": "티",
    "U": "유",
    "V": "브이",
    "W": "더블유",
    "X": "엑스",
    "Y": "와이",
    "Z": "지",
}

_SINGLE_DIGIT_EN_MAP: dict[str, str] = {
    "0": "제로",
    "1": "원",
    "2": "투",
    "3": "쓰리",
    "4": "포",
    "5": "파이브",
    "6": "식스",
    "7": "세븐",
    "8": "에이트",
    "9": "나인",
}

_ROMAN_NUMERAL_MAP: dict[str, str] = {
    "I": "원",
    "II": "투",
    "III": "쓰리",
    "IV": "포",
    "V": "파이브",
    "VI": "식스",
    "VII": "세븐",
    "VIII": "에이트",
    "IX": "나인",
    "X": "텐",
}

# 대문자 약어 -> 한국어 관용 발음 (단독 토큰일 때만 치환)
_ACRONYM_KO_MAP: dict[str, str] = {
    "AI": "에이아이",
    "UI": "유아이",
    "UX": "유엑스",
    "API": "에이피아이",
    "CPU": "씨피유",
    "GPU": "지피유",
    "VRAM": "브이램",
    "RAM": "램",
    "ROM": "롬",
    "SSD": "에스에스디",
    "HDD": "에이치디디",
    "OLED": "올레드",
    "AMOLED": "아몰레드",
    "QLED": "큐엘이디",
    "LCD": "엘씨디",
    "LED": "엘이디",
    "HDR": "에이치디알",
    "SDR": "에스디알",
    "RAW": "로우",
    "RGB": "알지비",
    "HSL": "에이치에스엘",
    "LUT": "러트",
    "EVF": "이브이에프",
    "IBIS": "아이비스",
    "AF": "에이에프",
    "MF": "엠에프",
    "ND": "엔디",
    "CPL": "씨피엘",
    "FPS": "에프피에스",
    "HDMI": "에이치디엠아이",
    "USB": "유에스비",
    "URL": "유알엘",
    "PDF": "피디에프",
    "TTS": "티티에스",
    "ASR": "에이에스알",
    "LLM": "엘엘엠",
    "OCR": "오씨알",
    "CEO": "씨이오",
    "SNS": "에스엔에스",
    "BGM": "비지엠",
    "SFX": "에스에프엑스",
    "MP4": "엠피포",
    "MKV": "엠케이브이",
    "SRT": "에스알티",
    "SMI": "에스엠아이",
    "VTT": "브이티티",
    "ISO": "아이에스오",
    "DX": "디엑스",
    "FX": "에프엑스",
    "VR": "브이알",
    "AR": "에이알",
    "PC": "피씨",
    "TV": "티비",
    "OS": "오에스",
    "RTX": "알티엑스",
    "GTX": "지티엑스",
    "EOS": "이오에스",
    "OMD": "오엠디",
    "GFX": "지에프엑스",
    "XCD": "엑스씨디",
    "CF": "씨에프",
    "SD": "에스디",
}

# 대소문자 무관 자주 등장하는 브랜드·고유명사·기술 용어 사전
_BRAND_TERM_KO_MAP: dict[str, str] = {
    "nikon": "니콘",
    "canon": "캐논",
    "sony": "소니",
    "fujifilm": "후지필름",
    "fuji": "후지",
    "leica": "라이카",
    "sigma": "시그마",
    "tamron": "탐론",
    "lumix": "루믹스",
    "panasonic": "파나소닉",
    "olympus": "올림푸스",
    "hasselblad": "핫셀블라드",
    "pentax": "펜탁스",
    "kodak": "코닥",
    "ricoh": "리코",
    "dji": "디제이아이",
    "gopro": "고프로",
    "insta360": "인스타 360",
    "cfexpress": "씨에프익스프레스",
    "squarespace": "스퀘어스페이스",
    "lightroom": "라이트룸",
    "photoshop": "포토샵",
    "premiere": "프리미어",
    "davinci": "다빈치",
    "resolve": "리졸브",
    "youtube": "유튜브",
    "google": "구글",
    "apple": "애플",
    "iphone": "아이폰",
    "ipad": "아이패드",
    "macbook": "맥북",
    "windows": "윈도우",
    "nvidia": "엔비디아",
    "intel": "인텔",
    "amd": "에이엠디",
    "prores": "프로레스",
    "expeed": "엑스피드",
    "nikkor": "니코르",
    "bokeh": "보케",
    "alpha": "알파",
    "mark": "마크",
    "snapplayer": "스냅플레이어",
}

# 영문/기호 토큰 경계 (앞은 비영문숫자, 뒤는 공백/문장부호/한글조사/끝)
_TOKEN_BOUNDARY_RIGHT = r"(?=$|[\s.,?!~·:;/()\[\]가-힣])"
_TOKEN_BOUNDARY_LEFT = r"(?:(?<=^)|(?<=[\s(\[/·~가-힣]))"

_USB_TYPE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}USB[\-\s]?([A-C]){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_WIFI_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}Wi[\-\s]?Fi(?:\s*(\d+[A-Za-z]?))?{_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_LOG_PROFILE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}([NSCV])[\-\s]?Log(\d*){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_CODEC_H26X_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}H\.?(264|265){_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_SHUTTER_FRAC_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}1\s*/\s*(\d+)\s*(?:s|sec|초)?{_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_APERTURE_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}[fF]\s*/?\s*(\d+(?:\.\d+)?){_TOKEN_BOUNDARY_RIGHT}")
_RESOLUTION_K_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d+(?:\.\d+)?)\s*[Kk]{_TOKEN_BOUNDARY_RIGHT}")
_RESOLUTION_P_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(24|25|30|48|50|60|100|120|240|360|480|720|1080|1440|2160)\s*p{_TOKEN_BOUNDARY_RIGHT}")
_FPS_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}(\d+(?:\.\d+)?)\s*fps{_TOKEN_BOUNDARY_RIGHT}", re.IGNORECASE)
_RANGE_UNIT_RE = re.compile(rf"(\d+(?:\.\d+)?)\s*[\-~–—]\s*(\d+(?:\.\d+)?)\s*(mm|cm|km|m|kg|g|GB|TB|MB|Hz|fps|%)?(?=$|[\s.,?!가-힣])", re.IGNORECASE)
_UNIT_RE = re.compile(
    rf"(\d+(?:\.\d+)?)\s*(mm|cm|km|GB|TB|MB|KB|Mbps|Gbps|GHz|MHz|Hz|MP|dB|kg|ml|mg)(?=$|[\s.,?!~·/()가-힣])",
    re.IGNORECASE,
)
_DIM_G_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}([2-5])\s*([DG]){_TOKEN_BOUNDARY_RIGHT}")

# 모델명: 대문자 1~2자 + 숫자 (예: Z9, Z8, A7R, M4, S25, X100, X100VI)
_MODEL_ROMAN_ATTACHED_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Z]{{1,3}})(\d{{1,3}})(VIII|VII|VI|IV|IX|III|II|X|V)(?=$|[\s.,?!가-힣])"
)
_MODEL_ALNUM_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}([A-Z]{{1,3}})[\- ]?(\d{{1,4}})([A-Z])?(?=$|[\s.,?!~·/()가-힣])"
)
# 로마 숫자 단독 (II~X: 안전하게 항상 변환)
_ROMAN_MULTI_RE = re.compile(
    rf"{_TOKEN_BOUNDARY_LEFT}(VIII|VII|VI|IV|IX|III|II)(?=$|[\s.,?!가-힣])"
)
# 문맥 기반 로마 숫자 I, V, X (앞에 모델/시리즈 단어가 있을 때만)
_ROMAN_CONTEXT_RE = re.compile(
    r"((?:마크|파트|페이즈|시즌|챕터|시리즈|세대|모델|지[원투쓰리포파이브식스세븐에이트나인]|에이[원투쓰리포파이브식스세븐에이트나인]|엠[원투쓰리포파이브식스세븐에이트나인]|알[원투쓰리포파이브식스세븐에이트나인]|엑스\s*\d+|알파|니콘|캐논|소니|후지|[A-Za-z가-힣]+\d+|\d+)\s+)(I|V|X)(?=$|[\s.,?!가-힣])"
)

_ASCII_WORD_RE = re.compile(rf"{_TOKEN_BOUNDARY_LEFT}([A-Za-z][A-Za-z0-9'\-]{{1,28}})(?=$|[\s.,?!~·/()가-힣])")
_LATIN_EXTRACT_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9'\-]{1,28}\b")

# 받침 유무에 따라 형태가 바뀌는 한국어 조사 (긴 형태 우선 매칭)
_JOSA_SUFFIX_RE = re.compile(
    r"^(이에요|예요|이라는|라는|이라고|라고|이라도|라도|이라서|라서|이라면|라면|이란|란|이라|라|이면|면|이며|며|이나|나|이랑|랑|으로|로|을|를|은|는|이|가|과|와)(?=$|[\s.,?!~·:;/()\[\]'\"”’])"
)

_JOSA_PAIR_TABLE: dict[str, tuple[str, str]] = {
    # key -> (받침 있을 때, 받침 없을 때)
    "이": ("이", "가"),
    "가": ("이", "가"),
    "을": ("을", "를"),
    "를": ("을", "를"),
    "은": ("은", "는"),
    "는": ("은", "는"),
    "과": ("과", "와"),
    "와": ("과", "와"),
    "이나": ("이나", "나"),
    "나": ("이나", "나"),
    "이랑": ("이랑", "랑"),
    "랑": ("이랑", "랑"),
    "이에요": ("이에요", "예요"),
    "예요": ("이에요", "예요"),
    "이라는": ("이라는", "라는"),
    "라는": ("이라는", "라는"),
    "이라고": ("이라고", "라고"),
    "라고": ("이라고", "라고"),
    "이라도": ("이라도", "라도"),
    "라도": ("이라도", "라도"),
    "이라서": ("이라서", "라서"),
    "라서": ("이라서", "라서"),
    "이라면": ("이라면", "라면"),
    "라면": ("이라면", "라면"),
    "이란": ("이란", "란"),
    "란": ("이란", "란"),
    "이라": ("이라", "라"),
    "라": ("이라", "라"),
    "이면": ("이면", "면"),
    "면": ("이면", "면"),
    "이며": ("이며", "며"),
    "며": ("이며", "며"),
}


def detect_korean_batchim(stem: str) -> tuple[bool, bool]:
    """문자열 마지막 음절의 한글 받침 여부와 ㄹ 받침 여부를 반환합니다: (has_batchim, is_rieul)."""
    clean = str(stem or "").rstrip()
    if not clean:
        return False, False
    last = clean[-1]
    code = ord(last)
    if 0xAC00 <= code <= 0xD7A3:
        jong = (code - 0xAC00) % 28
        return jong != 0, jong == 8
    if last.isdigit():
        if last in {"1", "7", "8"}:
            return True, True  # 일, 칠, 팔 (ㄹ 받침)
        if last in {"3", "6"}:
            return True, False  # 삼, 육
        if last == "0":
            # 단독 0(영) 또는 10(십)/100(백)/1000(천)/10000(만) 등
            return True, False
        return False, False  # 2(이), 4(사), 5(오), 9(구)
    return False, False


def fix_korean_josa(stem: str, josa: str) -> str:
    """치환된 한국어 발음(stem) 끝음절 받침에 맞게 조사(josa)를 자동 보정합니다."""
    has_batchim, is_rieul = detect_korean_batchim(stem)
    if josa in ("으로", "로"):
        return "으로" if (has_batchim and not is_rieul) else "로"
    pair = _JOSA_PAIR_TABLE.get(josa)
    if pair is None:
        return josa
    return pair[0] if has_batchim else pair[1]


def sub_with_korean_josa(
    pattern: re.Pattern[str],
    repl_fn: Callable[[re.Match[str]], str],
    text: str,
) -> str:
    """패턴 치환 시 바로 뒤에 붙은 한국어 조사를 치환 결과의 받침에 맞춰 함께 보정합니다."""
    if not text:
        return ""
    out_parts: list[str] = []
    pos = 0
    for m in pattern.finditer(text):
        start, end = m.span()
        if start < pos:
            continue
        out_parts.append(text[pos:start])
        replaced = repl_fn(m)
        out_parts.append(replaced)
        pos = end
        # 치환된 텍스트가 원본과 다르고 직후에 조사가 붙어 있으면 받침 기준 자동 보정
        if replaced != m.group(0):
            tail = text[pos:]
            jm = _JOSA_SUFFIX_RE.match(tail)
            if jm:
                orig_josa = jm.group(1)
                fixed_josa = fix_korean_josa(replaced, orig_josa)
                out_parts.append(fixed_josa)
                pos += len(orig_josa)
    if pos < len(text):
        out_parts.append(text[pos:])
    return "".join(out_parts)

_UNIT_KO_MAP: dict[str, str] = {
    "mm": "미리",
    "cm": "센티미터",
    "km": "킬로미터",
    "gb": "기가바이트",
    "tb": "테라바이트",
    "mb": "메가바이트",
    "kb": "킬로바이트",
    "mbps": "메가비피에스",
    "gbps": "기가비피에스",
    "ghz": "기가헤르츠",
    "mhz": "메가헤르츠",
    "hz": "헤르츠",
    "mp": "메가픽셀",
    "db": "데시벨",
    "kg": "킬로그램",
    "ml": "밀리리터",
    "mg": "밀리그램",
}


def _spell_letters_ko(letters: str) -> str:
    return "".join(_ALPHA_KO_MAP.get(ch.upper(), ch) for ch in letters)


def _format_model_code_ko(prefix: str, digits: str, suffix: str = "") -> str:
    pref_ko = _spell_letters_ko(prefix)
    if len(digits) == 1 and digits in _SINGLE_DIGIT_EN_MAP:
        num_ko = _SINGLE_DIGIT_EN_MAP[digits]
        core = f"{pref_ko}{num_ko}"
    else:
        core = f"{pref_ko} {digits}"
    if suffix:
        suf_ko = _ALPHA_KO_MAP.get(suffix.upper(), suffix)
        return f"{core} {suf_ko}"
    return core


def _apply_custom_pronunciations(text: str, custom_map: Optional[Mapping[str, str]]) -> str:
    if not custom_map:
        return text
    # 긴 키부터 우선 치환 ("Z9 II" -> "지나인 투"가 "Z9"보다 먼저 매칭되도록)
    items = sorted(
        ((str(k).strip(), str(v).strip()) for k, v in custom_map.items() if str(k).strip() and str(v).strip()),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    out = text
    for src, dst in items:
        if src.lower() == dst.lower():
            continue
        pattern = re.compile(
            rf"(?<![A-Za-z0-9]){re.escape(src)}(?=$|[\s.,?!~·:;/()\[\]가-힣])",
            re.IGNORECASE,
        )
        out = sub_with_korean_josa(pattern, lambda _m, d=dst: d, out)
    return out


def normalize_ko_tts_pronunciation(
    text: str,
    *,
    custom_pronunciations: Optional[Mapping[str, str]] = None,
) -> str:
    """한국어 TTS 합성 직전 영문 모델명·로마 숫자·단위·약어를 자연스러운 구어체 한국어 발음과 받침 조사로 변환합니다."""
    if not text:
        return ""

    out = _apply_custom_pronunciations(text, custom_pronunciations)

    # 1) 복합 표기 (USB-C, Wi-Fi, N-Log, H.264, 2D/3D/5G)
    out = sub_with_korean_josa(
        _USB_TYPE_RE,
        lambda m: f"유에스비 {_ALPHA_KO_MAP.get(m.group(1).upper(), m.group(1))}",
        out,
    )
    out = sub_with_korean_josa(
        _WIFI_RE,
        lambda m: f"와이파이 {m.group(1)}".strip() if m.group(1) else "와이파이",
        out,
    )
    out = sub_with_korean_josa(
        _LOG_PROFILE_RE,
        lambda m: f"{_ALPHA_KO_MAP.get(m.group(1).upper(), m.group(1))}로그{(' ' + m.group(2)) if m.group(2) else ''}",
        out,
    )
    out = sub_with_korean_josa(
        _CODEC_H26X_RE,
        lambda m: "에이치 이육사" if m.group(1) == "264" else "에이치 이육오",
        out,
    )
    out = sub_with_korean_josa(
        _DIM_G_RE,
        lambda m: f"{_SINGLE_DIGIT_EN_MAP.get(m.group(1), m.group(1))}{'디' if m.group(2) == 'D' else '지'}",
        out,
    )

    # 2) 카메라·영상 단위 (셔터 분수, 조리개 f/1.4, 해상도 K/p, fps, 범위 단위)
    out = sub_with_korean_josa(_SHUTTER_FRAC_RE, lambda m: f"{m.group(1)}분의 1초", out)
    out = sub_with_korean_josa(_APERTURE_RE, lambda m: f"에프 {m.group(1)}", out)
    out = sub_with_korean_josa(
        _RESOLUTION_K_RE,
        lambda m: (
            f"{_SINGLE_DIGIT_EN_MAP[m.group(1)]}케이"
            if m.group(1) in _SINGLE_DIGIT_EN_MAP and m.group(1) in {"2", "4"}
            else f"{m.group(1)}케이"
        ),
        out,
    )
    out = sub_with_korean_josa(_RESOLUTION_P_RE, lambda m: f"{m.group(1)}피", out)
    out = sub_with_korean_josa(_FPS_RE, lambda m: f"{m.group(1)}프레임", out)
    out = sub_with_korean_josa(
        _RANGE_UNIT_RE,
        lambda m: (
            f"{m.group(1)}에서 {m.group(2)}"
            + (
                "퍼센트"
                if (m.group(3) or "") == "%"
                else ("프레임" if (m.group(3) or "").lower() == "fps" else _UNIT_KO_MAP.get((m.group(3) or "").lower(), m.group(3) or ""))
            )
        ),
        out,
    )
    out = sub_with_korean_josa(
        _UNIT_RE,
        lambda m: f"{m.group(1)}{_UNIT_KO_MAP.get(m.group(2).lower(), m.group(2))}",
        out,
    )

    # 3) 모델명 + 붙은 로마숫자 (X100VI -> 엑스 100 식스) / 일반 모델명 (Z9 -> 지나인, A7R -> 에이세븐 알)
    out = sub_with_korean_josa(
        _MODEL_ROMAN_ATTACHED_RE,
        lambda m: f"{_format_model_code_ko(m.group(1), m.group(2))} {_ROMAN_NUMERAL_MAP.get(m.group(3), m.group(3))}",
        out,
    )
    out = sub_with_korean_josa(
        _MODEL_ALNUM_RE,
        lambda m: _format_model_code_ko(m.group(1), m.group(2), m.group(3) or ""),
        out,
    )

    # 4) 로마 숫자 세대 표기 (Z9 II -> 지나인 투, Mark IV -> 마크 포)
    out = sub_with_korean_josa(
        _ROMAN_MULTI_RE,
        lambda m: _ROMAN_NUMERAL_MAP.get(m.group(1), m.group(1)),
        out,
    )
    out = sub_with_korean_josa(
        _ROMAN_CONTEXT_RE,
        lambda m: f"{m.group(1)}{_ROMAN_NUMERAL_MAP.get(m.group(2), m.group(2))}",
        out,
    )

    # 5) 대문자 약어 및 내장 브랜드·용어 사전 치환
    def _replace_word(match: re.Match[str]) -> str:
        word = match.group(1)
        if word in _ACRONYM_KO_MAP:
            return _ACRONYM_KO_MAP[word]
        low = word.lower()
        if low in _BRAND_TERM_KO_MAP:
            return _BRAND_TERM_KO_MAP[low]
        # 2~4자 순수 대문자 약어 폴백 (예: EV, AF 등)
        if word.isupper() and 2 <= len(word) <= 4 and word.isalpha() and word not in {"IS", "IN", "ON", "AT", "TO", "OF", "OR", "BY", "IT", "WE", "HE", "NO", "OK"}:
            return " ".join(_ALPHA_KO_MAP.get(ch, ch) for ch in word) if len(word) == 2 and word in {"AI"} else "".join(_ALPHA_KO_MAP.get(ch, ch) for ch in word)
        return word

    out = sub_with_korean_josa(_ASCII_WORD_RE, _replace_word, out)
    return out


def extract_unhandled_latin_tokens(normalized_text: str) -> list[str]:
    """1계층 정규화 이후에도 남아 있는 3자 이상 영문 고유명사·외래어 토큰을 추출합니다."""
    if not normalized_text:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in _LATIN_EXTRACT_RE.findall(normalized_text):
        clean = tok.strip("'-")
        if len(clean) < 3:
            continue
        low = clean.lower()
        if low in seen or low in _BRAND_TERM_KO_MAP or clean in _ACRONYM_KO_MAP:
            continue
        seen.add(low)
        tokens.append(clean)
    return tokens


def parse_pronunciation_pairs(raw_output: str) -> dict[str, str]:
    """LLM이 반환한 `Term=한글발음` 라인을 정제된 발음 사전으로 파싱합니다."""
    mapping: dict[str, str] = {}
    for raw_line in (raw_output or "").splitlines():
        line = re.sub(r"^\s*(?:[-*•]+|\d+[.)])\s*", "", raw_line).strip()
        if not line or "=" not in line:
            continue
        src, dst = line.split("=", 1)
        src_c = src.strip().strip("`\"'")
        dst_c = dst.strip().strip("`\"'")
        if not src_c or not dst_c:
            continue
        if not re.search(r"[가-힣]", dst_c):
            continue
        if len(src_c) <= 40 and len(dst_c) <= 60:
            mapping[src_c] = dst_c
    return mapping


def seed_pronunciation_from_glossary(glossary: str) -> dict[str, str]:
    """사용자 용어집에서 TTS 발음 치환에 바로 쓸 수 있는 `영문=한글발음` 및 `원어=표기|발음` 항목을 추출합니다."""
    seeded: dict[str, str] = {}
    for raw_line in (glossary or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        left, right = line.split("=", 1)
        src = left.strip()
        rhs = right.strip()
        if "|" in rhs:
            display_part, tts_part = rhs.split("|", 1)
            if display_part.strip() and tts_part.strip():
                seeded[display_part.strip()] = tts_part.strip()
            if src and tts_part.strip():
                seeded[src] = tts_part.strip()
        elif src and rhs and re.search(r"[A-Za-z]", src) and re.search(r"[가-힣]", rhs):
            # 괄호 주석 제거 ("캔지 (반말)" -> "캔지")
            clean_ko = re.sub(r"\s*\([^)]*\)\s*", "", rhs).strip()
            if clean_ko and clean_ko.lower() != src.lower():
                seeded[src] = clean_ko
    return seeded


class SessionPronunciationResolver:
    """세션별 비동기 영문 고유명사 발음 사전 관리자 (TTS 합성 경로 0ms 무지연)."""

    def __init__(self, translator_getter: Optional[Callable[[Any], Any]] = None) -> None:
        self._lock = threading.Lock()
        self._session_maps: dict[str, dict[str, str]] = {}
        self._inflight_tokens: dict[str, set[str]] = {}
        self._translator_getter = translator_getter

    def seed_session(self, session_id: str, glossary: str = "") -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        seeded = seed_pronunciation_from_glossary(glossary)
        if not seeded:
            return
        with self._lock:
            bucket = self._session_maps.setdefault(sid, {})
            for k, v in seeded.items():
                bucket.setdefault(k, v)

    def get_session_map(self, session_id: Optional[str]) -> dict[str, str]:
        sid = str(session_id or "").strip()
        if not sid:
            return {}
        with self._lock:
            return dict(self._session_maps.get(sid) or {})

    def clear_session(self, session_id: Optional[str]) -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        with self._lock:
            self._session_maps.pop(sid, None)
            self._inflight_tokens.pop(sid, None)

    def maybe_enqueue_unknown_tokens(
        self,
        session_id: Optional[str],
        normalized_text: str,
        *,
        session: Any = None,
    ) -> None:
        """1계층 정규화 후 남은 미등록 영문 토큰이 있으면 백그라운드 스레드에서 발음을 채웁니다."""
        sid = str(session_id or "").strip()
        if not sid or session is None or self._translator_getter is None:
            return

        unknown = extract_unhandled_latin_tokens(normalized_text)
        if not unknown:
            return

        opts = getattr(session, "options", None)
        if opts is None:
            return
        backend = str(getattr(opts, "translator_backend", "") or "").strip().lower()
        if backend == "passthrough":
            return

        to_fetch: list[str] = []
        with self._lock:
            existing = {k.lower() for k in (self._session_maps.get(sid) or {})}
            inflight = self._inflight_tokens.setdefault(sid, set())
            for tok in unknown:
                low = tok.lower()
                if low in existing or low in inflight:
                    continue
                inflight.add(low)
                to_fetch.append(tok)
                if len(to_fetch) >= 10:
                    break

        if not to_fetch:
            return

        thread = threading.Thread(
            target=self._resolve_tokens_worker,
            args=(sid, opts, to_fetch),
            daemon=True,
        )
        thread.start()

    def _resolve_tokens_worker(self, sid: str, opts: Any, tokens: list[str]) -> None:
        try:
            translator = self._translator_getter(opts)
            if translator is None:
                return
            # E2B/TranslateGemma 번역 특화 모델은 translate_batch로 단어 음역을 요청하고, 일반 LLM은 complete_chat 활용
            model_name = str(getattr(opts, "translator_model", "") or "")
            low_model = model_name.lower()
            if "translategemma" in low_model.replace("-", "") or "sub-e2b" in low_model:
                tb_kwargs: dict[str, Any] = {"source_lang": "en", "target_lang": "ko"}
                if getattr(translator, "scheduler", None) is not None:
                    from core.infra.translation.scheduling import BACKGROUND

                    tb_kwargs["work_priority"] = BACKGROUND
                translated = translator.translate_batch(tokens, **tb_kwargs)
                parsed = {
                    tok: re.sub(r"[.,?!\"']", "", str(ko or "")).strip()
                    for tok, ko in zip(tokens, translated or [])
                    if re.search(r"[가-힣]", str(ko or ""))
                }
            else:
                sys_prompt = (
                    "Convert each English/foreign brand, camera/tech term, or name into its natural Korean Hangul pronunciation (외래어 표기/구어체 발음) for Korean TTS. "
                    "Output strictly one per line as Term=한글발음. No commentary."
                )
                user_prompt = "\n".join(tokens)
                raw = translator.complete_chat(sys_prompt, user_prompt, max_tokens=160)
                parsed = parse_pronunciation_pairs(raw)

            if parsed:
                with self._lock:
                    bucket = self._session_maps.setdefault(sid, {})
                    for k, v in parsed.items():
                        bucket[k] = v
        except Exception as exc:
            logger.debug("백그라운드 TTS 발음 사전 보강 생략: %s", exc)
        finally:
            with self._lock:
                inflight = self._inflight_tokens.get(sid)
                if inflight:
                    for tok in tokens:
                        inflight.discard(tok.lower())
