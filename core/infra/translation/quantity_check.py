"""Compare explicit time and quantity expressions before selective translation review."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
import re
import unicodedata

from core.infra.financial_identifiers import retirement_plan_ids
from core.infra.tts.korean_number_reader import int_to_native_ko, int_to_sino_ko


def _choices(values: Iterable[str]) -> str:
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


_EN_WORDS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_EN = {word: n for n, word in enumerate(_EN_WORDS)}
for tens, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2):
    _EN[word] = tens * 10
    _EN.update({f"{word} {one}": tens * 10 + n for n, one in enumerate(_EN_WORDS[1:10], 1)})
_KO_NATIVE_NUMBERS = {int_to_native_ko(n) for n in range(1, 100)}
_KO = {form(n): n for n in range(100) for form in (int_to_native_ko, int_to_sino_ko)}
_DIGITS = r"[+-]?(?:\d{1,3}(?:[.,\s]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
_EN_NUM = rf"(?:{_DIGITS}|{_choices(_EN).replace(re.escape(' '), '[ -]')})"
_KO_NUM = rf"(?:{_DIGITS}|{_choices(_KO)})"
# All aliases within a dimension share a base unit.
_UNITS = {}
for kind, factor, aliases in (
    ("duration", 1, "seconds second sec secs 초 秒 segundos segundo secondes seconde sekunden sekunde"),
    ("duration", 60, "minutes minute min mins 분 分 minutos minuto minuten"),
    ("duration", 3600, "hours hour hr hrs 시간 小时 小時 時間 horas hora heures heure stunden stunde"),
    ("mass", 1, "grams gram g 그램 克 グラム gramos gramo grammes gramme gramm"),
    ("mass", 1000, "kilograms kilogram kg 킬로그램 公斤 キログラム kilogramos kilogramo kilos kilo kilogrammes kilogramme kilogramm"),
    ("length", 1, "meters meter metres metre m 미터 米 メートル metros metro metern"),
    ("length", 1000, "kilometers kilometer kilometres kilometre km 킬로미터 公里 キロメートル kilómetros kilometro kilómetros kilomètres kilomètre kilometer"),
    ("length", Decimal("0.01"), "centimeters centimeter cm 센티미터 厘米 センチメートル centímetros centimetro centimètres centimètre zentimeter"),
    ("percent", 1, "% percent 퍼센트 프로 パーセント porciento prozent"),
    ("count", 1, "items item pieces piece 개 個 个"),
    ("people", 1, "people person persons 명 사람 人 personas persona personnes personne personen"),
    ("clicks", 1, "click clicks"),
):
    _UNITS.update({alias: (kind, factor) for alias in aliases.split()})

_UNIT = _choices(_UNITS)
# Do not extract suffixes from identifiers, fractions or partially understood compound numerals.
_LEFT = r"(?<![A-Za-z0-9.,/+가-힣])"
_EN_Q = re.compile(rf"{_LEFT}({_EN_NUM})\s*({_UNIT})(?![a-z])")
_KO_Q = re.compile(rf"{_LEFT}({_KO_NUM})\s*({_UNIT})(?![a-z]|(?<=개)월)")
_EN_CALENDAR_DURATION = re.compile(
    rf"{_LEFT}({_EN_NUM})\s+(?:(?:more|extra|whole|full|long|short|hard|grueling|gruelling|"
    r"consecutive|straight|solid)\s+){0,2}(years?|months?)\b(?!\s+old\b)"
)
_KO_CALENDAR_DURATION = re.compile(rf"{_LEFT}({_KO_NUM})\s*(년|해|개월|달)(?!생|도|식|님|력)")
_KO_CLICK_COUNT = re.compile(rf"{_LEFT}({_KO_NUM})\s*(?:번|회)?\s*(?:클릭|눌러|누르|누른|눌렀)")
_EU_NUM_MAP: dict[str, int] = {
    "uno": 1, "una": 1, "un": 1, "une": 1, "eins": 1, "eine": 1,
    "dos": 2, "deux": 2, "zwei": 2, "tres": 3, "trois": 3, "drei": 3,
    "cuatro": 4, "quatre": 4, "vier": 4, "cinco": 5, "cinq": 5, "fünf": 5,
    "seis": 6, "six": 6, "sechs": 6, "siete": 7, "sept": 7, "sieben": 7,
    "ocho": 8, "huit": 8, "acht": 8, "nueve": 9, "neuf": 9, "neun": 9,
    "diez": 10, "dix": 10, "zehn": 10, "veinte": 20, "vingt": 20, "zwanzig": 20,
    "treinta": 30, "trente": 30, "dreißig": 30, "cuarenta": 40, "quarante": 40, "vierzig": 40,
    "cincuenta": 50, "cinquante": 50, "fünfzig": 50,
}
_EU_NUM = rf"(?:{_DIGITS}|{_choices(_EU_NUM_MAP)})"
_EU_Q = re.compile(rf"{_LEFT}({_EU_NUM})\s*({_UNIT})(?![a-z])")
_EU_CLOCK = re.compile(r"(?<![\w:])(\d{1,2}):(\d{2})(?:\s*(?:h|uhr))?")
_EAST = {"零": 0, "〇": 0, "两": 2, "兩": 2}
for n in range(1, 100):
    tens, ones = divmod(n, 10)
    glyphs = "零一二三四五六七八九"
    spelling = glyphs[tens] if tens > 1 else ""
    if tens:
        spelling += "十"
    if ones:
        spelling += glyphs[ones]
    _EAST[spelling] = n
_EAST_NUM = rf"(?:{_DIGITS}|{_choices(_EAST)})"
_EAST_LEFT = r"(?<![\d.,/点點零一二两兩三四五六七八九十百千万萬])"
_EAST_Q = re.compile(rf"{_EAST_LEFT}({_EAST_NUM})\s*({_UNIT})(?![a-z])")
_EN_CLOCK = re.compile(
    rf"(?<![\w:])(?:(?:by|at|until|before|after|around)\s+({_EN_NUM})(?=:\d{{2}}|\s+(?:today|tomorrow|tonight|yesterday|o'clock|[ap]\.?m)\b|[.?!,]?$)"
    rf"|({_EN_NUM})(?=:\d{{2}}\b|\s*(?:[ap]\.?m\.?|o'clock)\b))(?::(\d{{2}}))?\s*(?:o'clock\s*)?([ap]\.?m\.?)?"
)
_KO_CLOCK = re.compile(rf"{_LEFT}(?:(오전|오후|아침|점심|낮|저녁|밤|새벽)\s*)?({_KO_NUM})\s*시(?!간)(?:\s*({_KO_NUM})\s*분|\s*(반))?")
_EN_PERIOD_MARKER = re.compile(r"(?<![a-z])[ap]\.?m\b", re.IGNORECASE)
_TIME_ZONE_MARKER = re.compile(
    r"\b(?:time\s*zones?|local\s+time|(?:UTC|GMT|PST|PDT|MST|MDT|CST|CDT|EST|EDT|KST|JST|CET|CEST|IST|AEST|AEDT|NZST|NZDT))\b"
    r"|시간대|현지\s*(?:시각|시간)|표준시|(?:한국|미국|영국|일본)\s*(?:시각|시간)", re.IGNORECASE,
)
_EAST_CLOCK = re.compile(rf"{_EAST_LEFT}({_EAST_NUM})\s*(?:時(?!間)|时(?!间)|点|點)(?:\s*({_EAST_NUM})\s*分|\s*(半))?(?![零一二两兩三四五六七八九十\d])")
_COMPLEX_PREFIX = re.compile(r"(?:hundred|thousand|million|billion|point|minus|negative)(?:\s+and)?[\s-]+$")


_PARSERS = {
    "ko": (_KO, _KO_CLOCK, _KO_Q),
    "en": (_EN, _EN_CLOCK, _EN_Q),
    "ja": (_EAST, _EAST_CLOCK, _EAST_Q),
    "zh": (_EAST, _EAST_CLOCK, _EAST_Q),
    "es": (_EU_NUM_MAP, _EU_CLOCK, _EU_Q),
    "fr": (_EU_NUM_MAP, _EU_CLOCK, _EU_Q),
    "de": (_EU_NUM_MAP, _EU_CLOCK, _EU_Q),
}


def _number(raw: str, words: dict[str, int], *, lang: str = "") -> Decimal | None:
    if raw[0].isalpha():
        return Decimal(words[raw.replace("-", " ")])
    cleaned = re.sub(r"\s+", "", raw.strip())
    is_eu = lang in {"es", "fr", "de"}
    if "," in cleaned and "." not in cleaned:
        parts = cleaned.split(",")
        # 다중 쉼표("1,200,000")는 천단위 구분자로 제거; 유럽권(fr/de/es) 단일 쉼표("1,250", "0,125") 및 비-3자리 소수는 '.'으로 정규화
        if len(parts) > 2 and all(len(p) == 3 for p in parts[1:]):
            cleaned = cleaned.replace(",", "")
        elif len(parts) == 2 and (is_eu or len(parts[1]) != 3):
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "." in cleaned and "," not in cleaned:
        parts = cleaned.split(".")
        # 다중 마침표("1.234.567")나 유럽권 3자리 천단위("1.500")는 구분자 제거
        if len(parts) > 2 and all(len(p) == 3 for p in parts[1:]):
            cleaned = cleaned.replace(".", "")
        elif is_eu and len(parts) == 2 and len(parts[1]) == 3 and parts[0].lstrip("+-") != "0":
            cleaned = cleaned.replace(".", "")
    elif "." in cleaned and "," in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _quantities(text: str, lang: str, *, expect_people: bool = False) -> dict[str, list[Decimal]]:
    text = unicodedata.normalize("NFKC", text).lower().replace("−", "-")
    quantities: dict[str, list[Decimal]] = defaultdict(list)
    words, clock, pattern = _PARSERS[lang]
    for match in clock.finditer(text):
        if lang == "en":
            hour = _number(match[1] or match[2], words)
            minute = _number(match[3], words) if match[3] else Decimal(0)
            period = (match[4] or "").lower().replace(".", "")
        elif lang == "ko":
            hour = _number(match[2], words)
            minute = _number(match[3], words) if match[3] else (Decimal(30) if match[4] else Decimal(0))
            daypart = match[1]
            if daypart == "밤":
                period = "am" if hour is not None and (hour < 6 or hour == 12) else "pm"
            else:
                period = {
                    "오전": "am", "아침": "am", "새벽": "am",
                    "오후": "pm", "점심": "pm", "낮": "pm", "저녁": "pm",
                }.get(daypart, "")
        elif lang in {"es", "fr", "de"}:
            hour = _number(match[1], words, lang=lang)
            minute = _number(match[2], words, lang=lang)
            period = ""
        else:
            hour = _number(match[1], words)
            minute = _number(match[2], words) if match[2] else (Decimal(30) if match[3] else Decimal(0))
            period = ""
        if hour is None or minute is None:
            continue
        if 0 <= hour < 24 and 0 <= minute < 60:
            value = (hour % 12) * 60 + minute
            quantities["clock"].append(value)
            if period or hour > 12 or hour == 0:
                quantities["clock24"].append(value + (720 if period == "pm" or hour > 12 else 0))

    if "clock" in quantities:
        text = clock.sub(" ", text)
    for match in pattern.finditer(text):
        if lang == "en" and _COMPLEX_PREFIX.search(text[:match.start()]):
            continue
        kind, factor = _UNITS[match[2]]
        if lang == "ko" and expect_people and match[2] == "분" and match[1] in _KO_NATIVE_NUMBERS:
            kind, factor = "people", 1
        number = _number(match[1], words, lang=lang)
        if number is None:
            continue
        if lang == "ko" and kind == "duration" and text[match.end():].lstrip().startswith("반"):
            number += Decimal("0.5")
        quantities[kind].append(number * factor)
    halves = ()
    if lang == "ko":
        halves = re.findall(r"(?<![가-힣])반\s*시간", text)
    elif lang == "en":
        halves = re.findall(r"\bhalf (?:an? )?hour\b", text)
    if halves:
        quantities["duration"].extend([Decimal(1800)] * len(halves))
    if lang == "ko":
        for match in _KO_CLICK_COUNT.finditer(text):
            amount = _number(match[1], words)
            if amount is not None:
                quantities["clicks"].append(amount)
    return quantities


def correct_explicit_en_ko_clock_period(source: str, translation: str) -> str | None:
    """Correct the day period of one unambiguous clock time without rewriting the line."""
    if not _EN_PERIOD_MARKER.search(source) or _TIME_ZONE_MARKER.search(source) or _TIME_ZONE_MARKER.search(translation):
        return None
    source_times = list(_EN_CLOCK.finditer(unicodedata.normalize("NFKC", source).lower()))
    target_times = list(_KO_CLOCK.finditer(translation))
    if len(source_times) != 1 or len(target_times) != 1:
        return None
    src, dst = source_times[0], target_times[0]
    source_period = (src[4] or "").replace(".", "")
    if source_period not in {"am", "pm"} or not dst[1]:
        return None
    # Limit automatic edits to 12-hour expressions with the same hour and minute.
    source_hour = _number(src[1] or src[2], _EN)
    target_hour = _number(dst[2], _KO)
    if source_hour is None or not (1 <= source_hour <= 12) or source_hour != target_hour:
        return None
    original = _quantities(source, "en")
    translated = _quantities(translation, "ko")
    if original["clock"] != translated["clock"] or original["clock24"] == translated["clock24"]:
        return None
    replacement = "오전" if source_period == "am" else "오후"
    fixed = translation[:dst.start(1)] + replacement + translation[dst.end(1):]
    if not has_quantity_mismatch(source, translation, "en", "ko") or has_quantity_mismatch(source, fixed, "en", "ko"):
        return None
    return fixed


def has_quantity_mismatch(source: str, translation: str, source_lang: str, target_lang: str = "ko") -> bool:
    """Flag contradictory comparable quantities across supported source/target language pairs."""
    src_base = (source_lang or "").lower().split("-")[0].strip()
    tgt_base = (target_lang or "ko").lower().split("-")[0].strip()
    if src_base == tgt_base or src_base not in _PARSERS or tgt_base not in _PARSERS:
        return False
    source_plans = retirement_plan_ids(source)
    if source_plans and source_plans != retirement_plan_ids(translation):
        return True
    if src_base == "ko":
        translated = _quantities(translation, tgt_base)
        original = _quantities(source, src_base, expect_people=bool(translated.get("people")))
    else:
        original = _quantities(source, src_base)
        translated = _quantities(translation, tgt_base, expect_people=bool(original.get("people")))
    if {src_base, tgt_base} == {"en", "ko"}:
        for text, lang, quantities in ((source, src_base, original), (translation, tgt_base, translated)):
            english = lang == "en"
            pattern = _EN_CALENDAR_DURATION if english else _KO_CALENDAR_DURATION
            words = _EN if english else _KO
            for match in pattern.finditer(unicodedata.normalize("NFKC", text).lower()):
                amount = _number(match[1], words, lang=lang)
                if amount is not None and 0 <= amount < 200:
                    is_year = match[2] in {"year", "years", "년", "해"}
                    quantities["calendar_duration"].append(amount * (12 if is_year else 1))
    if not original:
        return False
    physical = {"mass", "length"}
    source_units = physical.intersection(original)
    target_units = physical.intersection(translated)
    if len(source_units) == len(target_units) == 1 and source_units != target_units:
        return True
    if any(
        sorted(values) != sorted(translated.get(kind, ()))
        for kind, values in original.items()
    ):
        return True
    return any(
        bool(values) and kind not in original
        for kind, values in translated.items()
    )
