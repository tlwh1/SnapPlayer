"""Build the offline review report from measured results without republishing corpus text."""

from html import escape
import json
from pathlib import Path
from statistics import median
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BUILD = ROOT / "build" / "translation-audit"
GROUPS = {"heldout": "자체 검증용 대조", "mqm": "Park & Padó 영→한 MQM", "wmt25": "WMT25 영→한 MQM"}
METHODS = {"baseline_then_sample": "기존 신호 + 표본 추출", "metricx": "MetricX 우선순위",
           "rules_then_evidence": "기존 신호 + 독립 근거 검수"}
KINDS = {"role": "행위자·상대", "negation": "부정", "clock": "오전·오후", "quantity": "수치·단위", "entity": "고유명사",
         "omission": "누락", "register": "말투", "meaning": "의미·순서", "none": "—"}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def percent(value):
    return f"{100 * value:.1f}%"


def table(headers, rows, caption):
    header = "".join(f'<th scope="col">{escape(text)}</th>' for text in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    label = escape(caption, quote=True)
    return f'<div class="table-wrap" role="region" tabindex="0" aria-label="{label}"><table><caption>{label}</caption><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>'


def counts(value):
    return (f"{value['caught']} / {value['positives']}", str(value["missed"]),
            f"{value['false_alarms']} / {value['negatives']}", str(value["selected"]))


def combined_tables(summary):
    rows, flags = [], []
    for group, title in GROUPS.items():
        block = summary[group]
        for label, key in (("기존 규칙", "baseline"), ("독립 Qwen 검수", "judge")):
            flags.append((title, label, *counts(block[key])))
        for key, label in METHODS.items():
            rows.append((title, label, *counts(block["at_judge_budget"][key])))
    headers = ("평가 자료", "방식", "잡은 오류", "놓친 오류", "오탐 / 정상", "검수에 보낸 줄")
    return table(headers, flags, "각 방식이 직접 표시한 결과"), table(headers, rows, "검수 줄 수를 같게 맞춘 결과")


def examples_html(rows):
    by_id = {row["key"]: row for row in rows}
    blocks = []
    for case in ("h01", "h02", "h06", "h09", "h14", "h17", "h20", "h23", "h27"):
        good, bad = by_id[f"{case}-good"], by_id[f"{case}-bad"]
        finding = bad["finding"]
        evidence = {"suspect": "오류 표시", "pass": "통과", "uncertain": "보류", "unverified": "미검수"}[finding["status"]]
        evidence_quote = f"<q>{escape(finding['source_quote'])}</q> → <q>{escape(finding['target_quote'])}</q>" if finding["source_quote"] else "—"
        base = "오류 표시" if bad["baseline_risks"] else "통과"
        mx = f"{good['metricx']:.2f} / {bad['metricx']:.2f}"
        blocks.append(f"""<article class="example"><h3>{KINDS[bad['kind']]} · {escape(bad['domain'])}</h3>
          <p lang="{bad['source_lang']}">{escape(bad['source'])}</p><dl>
          <dt>맞는 뜻</dt><dd>{escape(good['translation'])}</dd><dt>틀린 후보</dt><dd>{escape(bad['translation'])}</dd>
          <dt>기존 / 독립</dt><dd>{base} / {evidence}</dd><dt>독립이 붙인 유형</dt><dd>{KINDS[finding['kind']]}</dd>
          <dt>독립 검수 인용</dt><dd>{evidence_quote}</dd>
          <dt>MetricX 정상 / 오류</dt><dd>{mx}</dd></dl></article>""")
    return "".join(blocks)


def by_kind_html(rows):
    held = [row for row in rows if row["group"] == "heldout" and row["expected"]]
    result = []
    for kind, label in KINDS.items():
        matches = [row for row in held if row["kind"] == kind]
        if matches:
            result.append((label, str(len(matches)), str(sum(bool(row["baseline_risks"]) for row in matches)),
                           str(sum(row["finding"]["status"] == "suspect" for row in matches))))
    return table(("오류 유형", "검증 사례", "기존이 찾음", "독립 검수가 찾음"), result, "유형별 오류 탐지")


def audio_tables(audio):
    stages = ("before", "after")
    rows = []
    for stage, label in zip(stages, ("기존 합성음", "개선된 합성음")):
        items = [row[stage] for row in audio]
        overlap = median(item["speech_iou"] for item in items if item["speech_iou"] is not None)
        end = median(abs(item["end_delta_sec"]) for item in items if item["end_delta_sec"] is not None)
        crossings = sum((item["speech_past_next_onset_sec"] or 0) > .04 for item in items)
        phrases = [item["expected_phrase_heard"] for item in items if "expected_phrase_heard" in item]
        rows.append((label, percent(overlap), f"{end * 1000:.0f}ms", str(crossings), f"{sum(phrases)} / {len(phrases)}"))
    examples = []
    for row in audio:
        if "heard" not in row["before"]:
            continue
        examples.append((escape(row["label"]), escape(row["before"]["heard"]), escape(row["after"]["heard"]),
                         f"{percent(row['before']['speech_iou'])} → {percent(row['after']['speech_iou'])}"))
    return table(("버전", "발화 구간 겹침 중앙값", "발화 끝 오차 중앙값", "다음 발화 침범", "지정 구절 재인식"), rows,
                 f"원음과 합성음을 비교한 {len(audio)}구간"), table(("확인 구절", "변경 전 재인식", "변경 후 재인식", "발화 겹침"),
                 examples, "별도 음성 인식기로 확인한 네 사례")


def main():
    comparison = load(BUILD / "comparison.json")
    audio = load(BUILD / "audio-results.json")
    summary, rows, time = comparison["summary"], comparison["rows"], comparison["time"]
    direct, same_budget = combined_tables(summary)
    audio_metrics, audio_examples = audio_tables(audio)
    held = summary["heldout"]
    direct_count = held["judge"]["caught"]
    prior_count = held["baseline"]["caught"]
    held_equal = held["at_judge_budget"]
    independent = held_equal["rules_then_evidence"]
    fixed = [row for row in rows if row["group"] == "heldout" and row["verified_repair"]]
    repairs = table(("원문", "기존", "검증 후"),
                    [(escape(r["source"]), escape(r["translation"]), escape(r["verified_repair"])) for r in fixed],
                    "검증 세트에서 실제로 바뀐 시간 표현")
    took = f"{time['judge_request_p50_sec']:.2f}초"
    pair_base = held["pair_correct_tie_wrong"]["baseline"]
    pair_metric = held["pair_correct_tie_wrong"]["metricx"]
    flagged_errors = [row for row in rows if row["group"] == "heldout" and row["expected"]
                      and row["finding"]["status"] == "suspect"]
    exact_kinds = sum(("quantity" if row["kind"] == "clock" else row["kind"]) == row["finding"]["kind"]
                      for row in flagged_errors)
    benchmark_size = sum(summary[group]["baseline"][count] for group in GROUPS for count in ("positives", "negatives"))
    summary_artifact = {"benchmark_rows_excluding_calibration": benchmark_size, "translation": summary, "seconds": time,
                        "audio_count": len(audio), "verified_clock_repairs": len(fixed),
                        "correct_kind_among_flagged_heldout": exact_kinds}
    (HERE / "metrics.json").write_text(json.dumps(summary_artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>SnapPlayer 자막·더빙 비교검수</title><style>
:root{{color-scheme:light;--ink:#172741;--muted:#496078;--edge:#d6e0e9;--paper:#f4f7fb;--accent:#115d57}}
*{{box-sizing:border-box}}html{{scroll-behavior:smooth}}body{{margin:0;background:var(--paper);color:var(--ink);font:16px/1.65 "Malgun Gothic",system-ui,sans-serif}}
main{{width:min(1120px,calc(100% - 48px));margin:44px auto}}header{{padding:35px 38px;background:#142740;color:#f4f8ff;border-radius:16px}}
header p{{max-width:70ch;margin-bottom:0;color:#d3e3f4}}h1,h2,h3{{line-height:1.28;margin-top:0}}h1{{font-size:clamp(2rem,5vw,3.3rem);margin-bottom:12px}}
h2{{font-size:clamp(1.35rem,3vw,1.85rem)}}h3{{font-size:1.05rem}}p{{margin:0 0 14px}}nav{{display:flex;flex-wrap:wrap;gap:6px 20px;margin:16px 0 23px}}
a{{color:#12544f;text-underline-offset:3px}}.kpis,.examples{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:13px}}
.kpis{{margin:0 0 21px}}.kpi,.example,section{{border:1px solid var(--edge);background:white;border-radius:13px;padding:20px}}
.kpi strong{{display:block;font-size:1.6rem;font-variant-numeric:tabular-nums;color:var(--accent)}}.kpi small{{color:var(--muted)}}
section{{margin:0 0 16px;padding:26px}}.table-wrap{{overflow-x:auto;margin:12px 0 18px}}table{{border-collapse:collapse;width:100%;min-width:590px}}
th,td{{padding:9px 12px;border-bottom:1px solid var(--edge);text-align:left;vertical-align:top}}th{{background:#eaf0f7}}caption{{text-align:left;font-weight:700;padding:2px 0 7px}}
.note{{background:#eaf5f3;border-left:3px solid #2f8278;padding:10px 13px;margin-top:12px}}.example{{padding:14px;overflow-wrap:anywhere}}
.example p{{font-size:.92rem;color:var(--muted)}}dl{{margin:0;display:grid;grid-template-columns:6.9em 1fr;gap:5px 6px;font-size:.9rem}}
dt{{font-weight:700}}dd{{margin:0}}details summary{{cursor:pointer;font-weight:700;margin:12px 0}}code{{overflow-wrap:anywhere}}footer{{color:var(--muted)}}
@media(max-width:800px){{.examples{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}
@media(max-width:560px){{main{{width:calc(100% - 22px);margin:12px auto}}header,section{{padding:17px}}.kpis,.examples{{grid-template-columns:1fr}}}}
@media print{{body{{background:white}}main{{width:100%;margin:0}}header{{color:var(--ink);background:white;border:1px solid var(--edge)}}header p{{color:var(--ink)}}
section{{break-inside:avoid-page}}}}
</style></head><body><main>
<header><h1>자막·더빙 비교검수</h1><p>2026년 12월 5일 · SnapPlayer<br>의미가 뒤집힌 대사를 얼마나 더 찾는지, 같은 검수량에서 오탐이 어떻게 달라지는지 비교했습니다.</p></header>
<nav aria-label="보고서 목차"><a href="#translation">번역 결과</a><a href="#examples">실패 사례</a><a href="#repair">자동 수정</a><a href="#audio">더빙</a><a href="#method">검증 조건</a></nav>
<div class="kpis"><div class="kpi"><strong>{prior_count} → {direct_count} / 28</strong><small>고정 검증에서 찾아낸 오류</small></div>
<div class="kpi"><strong>{held_equal['baseline_then_sample']['caught']} → {independent['caught']} / 28</strong><small>같은 27줄을 검수했을 때 찾아낸 오류</small></div>
<div class="kpi"><strong>{len(fixed)}건</strong><small>원문에서 확인돼 자동 수정 가능한 오전·오후 오류</small></div></div>

<section id="translation"><h2>번역 검수 결과</h2>
<p>기존 방식은 숫자나 부정 같은 규칙 신호를 사용합니다. 독립 Qwen 검수는 원문과 번역에서 짧은 인용을 가져와 문제를 표시합니다. MetricX 점수는 검수 순서를 정하는 후보로 비교했습니다.</p>
{direct}{same_budget}
<p>같은 양 비교에서는 독립 검수기가 표시한 줄 수만큼 각 방식을 살폈습니다. 기존 규칙이 그 수에 못 미치면 고정된 표본에서 나머지를 뽑았습니다. 이 표는 오류가 들어 있는 <strong>줄을 표시했는지</strong>를 집계합니다. 정확한 오류 유형과 위치는 별도의 평가 항목입니다.</p>
<p>정상 번역과 의미가 틀린 번역을 나란히 고르는 자체 검증 {pair_base[0]+pair_base[1]+pair_base[2]}쌍에서, 기존 후보 순위는 {pair_base[0]}쌍 정답·{pair_base[1]}쌍 동점·{pair_base[2]}쌍 오답이었습니다. MetricX는 {pair_metric[0]}쌍 정답·{pair_metric[1]}쌍 동점·{pair_metric[2]}쌍 오답이었습니다. 점수가 낮을수록 후보가 원문에 가깝다고 모델이 평가합니다.</p>
<p class="note"><strong>적용 판단</strong> 고정 대조에서는 같은 27줄에서 15건에서 25건으로 개선됐습니다. 공개 Park &amp; Padó 표본에서는 같은 10줄에서 9건으로 같았고, WMT25는 같은 7줄에서 5건에서 4건으로 감소했습니다. 독립 검수는 참고 목록으로 활용하고, 앱에서 대사를 곧바로 바꾸는 범위는 원문에서 확정되는 경우로 제한했습니다.</p></section>

<section id="examples"><h2>어떤 실수를 잡았나</h2><p>같은 원문에 정상 후보와 오류 후보를 따로 제시한 사례입니다. 독립 검수의 표시는 짧은 인용이 실제 입력에 들어 있을 때만 기록했습니다.</p>
{by_kind_html(rows)}
<p>독립 검수는 주체나 상대가 뒤바뀐 4줄을 모두 표시했지만, 네 줄 모두 다른 유형으로 분류했습니다. 표시한 오류 {len(flagged_errors)}줄 중 유형까지 맞은 경우는 {exact_kinds}줄이었습니다. 말투 오류 3건은 모두 놓쳤고, 정상 대사를 오류로 표시한 4건은 모두 말투로 판단했습니다. <strong>검수기 의견만으로 의미나 말투를 자동으로 고치면 정상 대사를 손상시킬 수 있습니다.</strong></p>
<div class="examples">{examples_html(rows)}</div></section>

<section id="repair"><h2>실제 자동 수정 범위</h2>
<p>영어 원문이 AM 또는 PM을 한 번 명시하고 한국어 후보의 시·분이 일치하는 경우, 오전·오후 표현만 고칩니다. 시간대 표기가 있는 대사와 포터블 백업의 사용자 교정본은 별도 검수로 다룹니다. 고정 세트의 정상 후보 40개에는 자동 수정이 발생하지 않았습니다.</p>
{repairs}<p>새 번역과 캐시 후처리에서 같은 규칙을 사용합니다. 최근 두 영상에서 뽑은 16줄과 교정 보호 확인용 2줄을 포터블 백업 형식으로 재실행했습니다. 설정한 독립 검수 예산 10줄을 지켰고, 수동 교정 표시는 자동 수정 대상에서 제외됐습니다.</p></section>

<section id="audio"><h2>더빙은 실제 합성음을 다시 확인했습니다</h2>
<p>최근 두 영상에서 보관한 원음과 전후 합성음을 같은 기준으로 재측정했습니다. 발화 겹침은 원음과 더빙이 동시에 말한 시간의 비율이며, 둘 중 하나라도 말한 전체 시간을 분모로 씁니다.</p>
{audio_metrics}{audio_examples}
<p class="note">발음과 뜻이 더 정확해진 사례에서도 타이밍 점수는 낮아질 수 있었습니다. 표기는 인식기가 고른 문자에 영향을 받습니다. 이 표는 음성 재인식과 구간 비교 결과이며, 전체 시청 자연스러움은 따로 측정해야 합니다.</p></section>

<section id="method"><h2>검증 조건과 재현 방법</h2>
<ul><li>실험 데이터는 조정용 12쌍, 별도 검증용 28쌍과 두 공개 주석의 표본입니다. 조정용을 제외한 입력은 {benchmark_size}줄입니다. 공개 자료는 심각한 의미 오류와 오류 주석이 없는 사례를 뽑았으며 출처마다 비율이 다릅니다.</li>
<li>독립 검수기는 Qwen3‑4B Instruct 2507 Q4, 점수 모델은 MetricX‑24 Hybrid Large BF16을 사용했습니다. 비교 쌍의 두 후보는 별도 요청으로 보냈습니다.</li>
<li>이 환경에서 MetricX 모델 로드는 {time['metricx_load_sec']:.2f}초, 본 실험의 점수 계산은 {time['metricx_score_sec']:.2f}초였습니다. 독립 검수 {time['judge_rows']}줄을 {time['judge_requests']}회로 나눴으며 요청당 중앙값은 {took}였습니다. 실제 첫 자막 표시 지연은 별도의 플레이어 계측 항목입니다.</li>
<li>음성은 동일한 Silero 검출 기준을 적용하고, 선택한 네 구절은 별도 Whisper large-v3로 재인식했습니다. 배경음·구간 경계가 측정에 영향을 줄 수 있습니다.</li></ul>
<details><summary>실행 파일과 평가 자료</summary><ul>
<li><a href="../../../scripts/translation_quality_audit.py">자막 검수 및 대조 실행기</a> · <a href="../../../scripts/dubbing_quality_audit.py">합성음 비교 실행기</a> · <a href="contrast.tsv">원본 대조 세트</a> · <a href="metrics.json">집계 원본 JSON</a></li>
<li><a href="https://github.com/DojunPark/multidimensional_MTE">Park &amp; Padó 영어→한국어 표본</a> · <a href="https://data.statmt.org/wmt25/metrics-qetask2/">WMT25 Task 2 공식 MQM 데이터</a> · <a href="https://huggingface.co/google/metricx-24-hybrid-large-v2p6-bfloat16">MetricX 모델</a></li>
</ul><p>읽기 전용으로 추출한 한국어 번역을 소량씩 독립 검수하려면 <code>python scripts/translation_quality_audit.py --input copy.substream.json --output review.json --judge --judge-budget 12</code>를 실행합니다. <code>--apply-verified</code>를 추가하면 결과 JSON에 검증된 시간 교정을 담은 한국어 대사 사본이 포함됩니다.</p></details></section><footer><p>SnapPlayer · 번역·더빙 품질 검증</p></footer></main></body></html>"""
    (HERE / "report.html").write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
