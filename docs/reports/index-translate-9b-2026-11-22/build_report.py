"""benchmark-results.json + quality-evaluation.json -> HTML 비교 보고서 생성기."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


OUT_DIR = Path(__file__).resolve().parent
MODEL_ORDER = [
    "gemma3_12b_q4",
    "translategemma_e2b",
    "index_9b_q4_k_m",
    "index_9b_q8_0",
]
LANG_LABELS = {"ja": "일본어 (JA)", "en": "영어 (EN)", "zh": "중국어 (ZH)"}


def esc(val: Any) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def fmt_gib(num_bytes: int | None) -> str:
    if not num_bytes:
        return "-"
    return f"{num_bytes / (1024 ** 3):.2f} GiB"


def fmt_mb(val: float | int | None) -> str:
    if not val:
        return "-"
    return f"{val:,.1f} MB" if isinstance(val, float) and not val.is_integer() else f"{int(val):,} MB"


def build_html(results: dict[str, Any], quality: dict[str, Any]) -> str:
    models = results["models"]
    eval_items = quality["items"]  # {lang: {idx_str: {model_key: {status, note}}}}
    native_eval = quality.get("native", {})  # {lang: {idx_str: {model_key: {status, note}}}}
    summary_notes = quality.get("summary_notes", [])

    # 모델별 통과율 집계
    pass_stats: dict[str, dict[str, dict[str, int]]] = {}
    for mk in MODEL_ORDER:
        pass_stats[mk] = {"total": {"pass": 0, "warn": 0, "fail": 0, "count": 0}}
        for lang in ("ja", "en", "zh"):
            pass_stats[mk][lang] = {"pass": 0, "warn": 0, "fail": 0, "count": 0}
            for idx_str, per_model in eval_items.get(lang, {}).items():
                st = per_model.get(mk, {}).get("status", "pass")
                pass_stats[mk][lang][st] = pass_stats[mk][lang].get(st, 0) + 1
                pass_stats[mk][lang]["count"] += 1
                pass_stats[mk]["total"][st] = pass_stats[mk]["total"].get(st, 0) + 1
                pass_stats[mk]["total"]["count"] += 1

    native_stats: dict[str, dict[str, int]] = {}
    for mk in ("index_9b_q4_k_m", "index_9b_q8_0"):
        native_stats[mk] = {"pass": 0, "warn": 0, "fail": 0, "count": 0}
        for lang in ("ja", "en", "zh"):
            for idx_str, per_model in native_eval.get(lang, {}).items():
                st = per_model.get(mk, {}).get("status", "pass")
                native_stats[mk][st] = native_stats[mk].get(st, 0) + 1
                native_stats[mk]["count"] += 1

    base_12b = models["gemma3_12b_q4"]
    idx_q4 = models["index_9b_q4_k_m"]
    idx_q8 = models["index_9b_q8_0"]
    e2b = models["translategemma_e2b"]

    ratio_q4_vs_12b = idx_q4["aggregate_cues_per_sec"] / max(0.001, base_12b["aggregate_cues_per_sec"])
    ratio_q8_vs_12b = idx_q8["aggregate_cues_per_sec"] / max(0.001, base_12b["aggregate_cues_per_sec"])

    # KPI 카드
    kpi_html = "".join(
        [
            f'<div class="metric"><b>{base_12b["aggregate_cues_per_sec"]:.2f} <small>문장/초</small></b><span>Gemma-3 12B · 통과 {pass_stats["gemma3_12b_q4"]["total"]["pass"]}/{pass_stats["gemma3_12b_q4"]["total"]["count"]}</span></div>',
            f'<div class="metric"><b>{e2b["aggregate_cues_per_sec"]:.2f} <small>문장/초</small></b><span>TranslateGemma E2B · 통과 {pass_stats["translategemma_e2b"]["total"]["pass"]}/{pass_stats["translategemma_e2b"]["total"]["count"]}</span></div>',
            f'<div class="metric"><b>{idx_q4["aggregate_cues_per_sec"]:.2f} <small>문장/초 ({ratio_q4_vs_12b:.2f}×)</small></b><span>Index-Translate-9B Q4_K_M · 통과 {pass_stats["index_9b_q4_k_m"]["total"]["pass"]}/{pass_stats["index_9b_q4_k_m"]["total"]["count"]}</span></div>',
            f'<div class="metric"><b>{idx_q8["aggregate_cues_per_sec"]:.2f} <small>문장/초 ({ratio_q8_vs_12b:.2f}×)</small></b><span>Index-Translate-9B Q8_0 · 통과 {pass_stats["index_9b_q8_0"]["total"]["pass"]}/{pass_stats["index_9b_q8_0"]["total"]["count"]}</span></div>',
        ]
    )

    # 속도 및 자원 비교표
    headers_th = "".join(f"<th>{esc(models[mk]['label'])}</th>" for mk in MODEL_ORDER)

    def row(title: str, fn) -> str:
        cells = "".join(f"<td>{fn(mk, models[mk])}</td>" for mk in MODEL_ORDER)
        return f"<tr><td>{esc(title)}</td>{cells}</tr>"

    def _pass_summary(mk: str) -> str:
        tot = pass_stats[mk]["total"]
        pct = (tot["pass"] / max(1, tot["count"])) * 100
        parts = [
            f"{lang.upper()} {pass_stats[mk][lang]['pass']}/{pass_stats[mk][lang]['count']}"
            for lang in ("ja", "en", "zh")
        ]
        return f"<strong>{tot['pass']}/{tot['count']} ({pct:.1f}%)</strong><small>{' · '.join(parts)}<br>아쉬움 {tot['warn']} · 실패 {tot['fail']}</small>"

    perf_rows = "\n".join(
        [
            row("GGUF 파일명 / 크기", lambda mk, m: f"<code>{esc(m['filename'])}</code><small>{fmt_gib(m['gguf_bytes'])}</small>"),
            row("실행 프로파일 (그룹/슬롯)", lambda mk, m: f"{m['production_runtime_profile']['group_size']}줄 그룹 · -np {m['production_runtime_profile']['parallel_groups']}<small>ctx {m['production_runtime_profile']['context_per_slot']} · hybrid={m['production_runtime_profile']['hybrid_offload']}</small>"),
            row("llama-server 시작 시간", lambda mk, m: f"{m['model_server_startup_sec']:.2f}초"),
            row("일본어 (JA) 12문장 중앙값", lambda mk, m: f"{m['timings']['ja']['median_sec']:.2f}초 · <b>{m['timings']['ja']['cues_per_sec']:.2f}문장/초</b><small>첫 자막 {m['timings']['ja']['median_first_cue_sec']:.2f}초 · 3회: {m['timings']['ja']['runs_sec']}</small>"),
            row("영어 (EN) 12문장 중앙값", lambda mk, m: f"{m['timings']['en']['median_sec']:.2f}초 · <b>{m['timings']['en']['cues_per_sec']:.2f}문장/초</b><small>첫 자막 {m['timings']['en']['median_first_cue_sec']:.2f}초 · 3회: {m['timings']['en']['runs_sec']}</small>"),
            row("중국어 (ZH) 12문장 중앙값", lambda mk, m: f"{m['timings']['zh']['median_sec']:.2f}초 · <b>{m['timings']['zh']['cues_per_sec']:.2f}문장/초</b><small>첫 자막 {m['timings']['zh']['median_first_cue_sec']:.2f}초 · 3회: {m['timings']['zh']['runs_sec']}</small>"),
            row("전체 108건 합산 처리량", lambda mk, m: f"<strong>{m['aggregate_cues_per_sec']:.2f}문장/초</strong>"),
            row("프로세스 트리 RSS 최고", lambda mk, m: fmt_mb(m["sampled_resource_peaks"].get("inference", {}).get("peak_process_tree_rss_mb"))),
            row("nvidia-smi GPU 메모리 최고", lambda mk, m: fmt_mb(m["sampled_resource_peaks"].get("inference", {}).get("peak_gpu_used_mb"))),
            row("품질 검수 통과율 (36문장)", lambda mk, m: _pass_summary(mk)),
            row(
                "네이티브 단문 프롬프트 (참고)",
                lambda mk, m: (
                    f"{sum(m['native_single_prompt'][l]['elapsed_sec'] for l in ('ja','en','zh')):.2f}초 (36문장)"
                    f"<small>통과 {native_stats[mk]['pass']}/{native_stats[mk]['count']} · "
                    f"JA {m['native_single_prompt']['ja']['cues_per_sec']:.2f} / EN {m['native_single_prompt']['en']['cues_per_sec']:.2f} / ZH {m['native_single_prompt']['zh']['cues_per_sec']:.2f} 문장/초</small>"
                    if m.get("native_single_prompt")
                    else "<span class='muted'>해당 없음</span>"
                ),
            ),
        ]
    )

    # 문장별 비교표 (SnapPlayer 파이프라인 출력)
    sentence_rows: list[str] = []
    for lang in ("ja", "en", "zh"):
        ja_items = models[MODEL_ORDER[0]]["outputs_first_run"][lang]
        for idx, base_item in enumerate(ja_items):
            idx_str = str(idx + 1)
            row_has_issue = False
            cells_html = []
            for mk in MODEL_ORDER:
                tr_text = models[mk]["outputs_first_run"][lang][idx]["translation"]
                ev = eval_items.get(lang, {}).get(idx_str, {}).get(mk, {"status": "pass", "note": ""})
                st = ev.get("status", "pass")
                if st in ("warn", "fail"):
                    row_has_issue = True
                cls = {"pass": "good", "warn": "warn", "fail": "bad"}.get(st, "")
                badge = {"pass": "통과", "warn": "아쉬움", "fail": "실패"}.get(st, st)
                note = ev.get("note", "")
                native_extra = ""
                if models[mk].get("native_single_prompt"):
                    nat_txt = models[mk]["native_single_prompt"][lang]["outputs"][idx]["translation"]
                    nat_ev = native_eval.get(lang, {}).get(idx_str, {}).get(mk, {})
                    nat_st = nat_ev.get("status", "")
                    nat_note = nat_ev.get("note", "")
                    native_extra = (
                        f'<div class="native-box hidden" data-native-box>'
                        f'<span class="native-tag">네이티브 ({esc(nat_st)})</span> {esc(nat_txt)}'
                        f'{f"<small>{esc(nat_note)}</small>" if nat_note else ""}'
                        f"</div>"
                    )
                cells_html.append(
                    f'<td class="{cls}">'
                    f'<div class="tr-main">{esc(tr_text)}</div>'
                    f'<small><b>[{badge}]</b> {esc(note)}</small>'
                    f"{native_extra}"
                    f"</td>"
                )
            issue_attr = "1" if row_has_issue else "0"
            row_cls = "issue" if row_has_issue else ""
            sentence_rows.append(
                f'<tr class="{row_cls}" data-lang="{lang}" data-issue="{issue_attr}">'
                f'<td>{esc(LANG_LABELS[lang])}<small>#{idx + 1:02d}</small></td>'
                f'<td><div class="src-txt">{esc(base_item["source"])}</div>'
                f'<small><b>기준:</b> {esc(base_item["reference"])}<br><b>검수기준:</b> {esc(base_item["criteria"])}</small></td>'
                + "".join(cells_html)
                + "</tr>"
            )

    notes_html = "".join(f"<div class='note'>{esc(n)}</div>" for n in summary_notes)
    hw = results["hardware"]

    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Index-Translate-9B (Q4_K_M / Q8_0) vs Gemma-3 12B · E2B 벤치마크</title>
<style>
:root{{--ink:#182b34;--teal:#087e70;--muted:#5a6c70;--line:#dce4e0;--bg:#f3f6f4;--bad-bg:#fff1f2;--bad-ink:#9f1239;--warn-bg:#fffbeb;--warn-ink:#92400e;--good-ink:#0f5132}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:14.5px/1.7 'Malgun Gothic','Apple SD Gothic Neo',sans-serif}}
main{{max-width:1480px;margin:auto;padding:28px 22px 72px}}
header{{background:linear-gradient(135deg,#102530,#1b3b48);color:#fff;padding:30px 32px;border-radius:18px}}
header .eyebrow{{font-size:12px;letter-spacing:.08em;opacity:.8;text-transform:uppercase}}
header h1{{margin:8px 0 10px;font-size:29px;line-height:1.35}}
header p{{margin:0;color:#d6e4e7;font-size:14px}}
.metrics{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:16px 0}}
.metric,section{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px 20px}}
.metric b{{display:block;color:var(--teal);font-size:25px;line-height:1.25}}
.metric b small{{font-size:14px;font-weight:600;color:#27525e}}
.metric span{{display:block;margin-top:6px;font-size:12.5px;color:var(--muted)}}
section{{margin-top:20px}}
h2{{font-size:20px;margin:0 0 12px}}
.note{{padding:13px 16px;background:#fff7e6;border-left:4px solid #c2821c;border-radius:0 10px 10px 0;margin:10px 0;font-size:13.5px}}
.controls{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0 14px}}
.filter-btn{{border:1px solid #c6d3cf;background:#f8fbfa;color:var(--ink);padding:6px 12px;border-radius:999px;cursor:pointer;font-size:13px;font-weight:600}}
.filter-btn.is-active{{background:var(--teal);border-color:var(--teal);color:#fff}}
.toggle-pill{{margin-left:auto;display:inline-flex;align-items:center;gap:6px;font-size:13px;cursor:pointer;padding:6px 12px;border:1px solid #c6d3cf;border-radius:999px;background:#f8fbfa}}
.scroll{{overflow:auto;border:1px solid var(--line);border-radius:10px;max-height:76vh}}
.scroll-short{{max-height:none}}
table{{border-collapse:collapse;width:100%;min-width:1120px}}
th,td{{text-align:left;vertical-align:top;padding:10px 12px;border-bottom:1px solid var(--line);font-size:13.5px}}
th{{background:#e6eeeb;position:sticky;top:0;z-index:2;font-weight:700}}
tr:last-child td{{border-bottom:0}}
td:first-child{{white-space:nowrap;font-weight:700}}
.good{{color:var(--good-ink)}}
.warn{{background:var(--warn-bg);color:var(--warn-ink)}}
.bad{{background:var(--bad-bg);color:var(--bad-ink)}}
tr.issue td:first-child{{border-left:3px solid #dc2626}}
small{{display:block;color:var(--muted);font-size:11.8px;margin-top:4px;line-height:1.5}}
.src-txt{{font-weight:600;color:#111827}}
.tr-main{{font-weight:500}}
.native-box{{margin-top:8px;padding:7px 9px;background:#f1f5f9;border-left:3px solid #475569;border-radius:0 6px 6px 0;font-size:12.5px;color:#1e293b}}
.native-tag{{display:inline-block;font-size:11px;font-weight:700;color:#334155;margin-right:4px}}
.hidden{{display:none !important}}
code{{background:#eef2f6;padding:2px 5px;border-radius:4px;font-size:12px}}
@media(max-width:900px){{.metrics{{grid-template-columns:1fr 1fr}}.toggle-pill{{margin-left:0}}}}
</style>
</head>
<body>
<main>
  <header>
    <div class="eyebrow">SNAPPLAYER · TRANSLATION BENCHMARK · {esc(results['date'])}</div>
    <h1>Index-Translate-9B (Q4_K_M · Q8_0) vs 기존 설치 모델 비교</h1>
    <p>{esc(hw['device_name'])} (VRAM {hw['total_vram_mb']:,} MB · 시작 전 사용 {hw['baseline_used_vram_mb']:,} MB) · {esc(results['method'])}</p>
  </header>

  <div class="metrics">{kpi_html}</div>

  <section>
    <h2>1. 속도 · 메모리 · 통과율 요약</h2>
    <div class="scroll scroll-short">
      <table>
        <thead><tr><th>측정 항목</th>{headers_th}</tr></thead>
        <tbody>{perf_rows}</tbody>
      </table>
    </div>
    {notes_html}
  </section>

  <section>
    <h2>2. 문장별 번역 품질 비교 (총 36문장: JA 12 · EN 12 · ZH 12)</h2>
    <p class="muted">각 셀은 1회차 실행 출력과 의미·어조·용어집·목표언어 검수 결과입니다. <code>[아쉬움]</code>은 어투 불일치·직역투·미세 뉘앙스 손실, <code>[실패]</code>는 오역·누락·언어 이탈·용어집 위반을 뜻합니다.</p>
    <div class="controls">
      <button type="button" class="filter-btn is-active" data-lang-filter="all">전체 (36)</button>
      <button type="button" class="filter-btn" data-lang-filter="ja">일본어 JA (12)</button>
      <button type="button" class="filter-btn" data-lang-filter="en">영어 EN (12)</button>
      <button type="button" class="filter-btn" data-lang-filter="zh">중국어 ZH (12)</button>
      <button type="button" class="filter-btn" id="issueOnlyBtn">오류·아쉬움 포함만</button>
      <label class="toggle-pill">
        <input type="checkbox" id="toggleNativeChk">
        <span>Index-Translate 네이티브 단문 프롬프트 결과 함께 보기</span>
      </label>
    </div>
    <div class="scroll">
      <table>
        <thead><tr><th>구분</th><th>원문 · 기준 번역 · 검수 포인트</th>{headers_th}</tr></thead>
        <tbody id="corpusBody">{''.join(sentence_rows)}</tbody>
      </table>
    </div>
    <p><small>데이터 파일: <a href="benchmark-corpus.json">benchmark-corpus.json</a> · <a href="benchmark-results.json">benchmark-results.json</a> · <a href="quality-evaluation.json">quality-evaluation.json</a> · <a href="run_benchmark.py">run_benchmark.py</a></small></p>
  </section>
</main>
<script>
(function() {{
  let activeLang = "all";
  let issueOnly = false;
  const rows = Array.from(document.querySelectorAll("#corpusBody tr"));
  const langBtns = Array.from(document.querySelectorAll("[data-lang-filter]"));
  const issueBtn = document.getElementById("issueOnlyBtn");
  const nativeChk = document.getElementById("toggleNativeChk");

  function applyFilters() {{
    rows.forEach((tr) => {{
      const matchLang = activeLang === "all" || tr.dataset.lang === activeLang;
      const matchIssue = !issueOnly || tr.dataset.issue === "1";
      tr.classList.toggle("hidden", !(matchLang && matchIssue));
    }});
  }}

  langBtns.forEach((btn) => {{
    btn.addEventListener("click", () => {{
      activeLang = btn.dataset.langFilter;
      langBtns.forEach((b) => b.classList.toggle("is-active", b === btn));
      applyFilters();
    }});
  }});

  issueBtn.addEventListener("click", () => {{
    issueOnly = !issueOnly;
    issueBtn.classList.toggle("is-active", issueOnly);
    applyFilters();
  }});

  nativeChk.addEventListener("change", () => {{
    document.querySelectorAll("[data-native-box]").forEach((box) => {{
      box.classList.toggle("hidden", !nativeChk.checked);
    }});
  }});
}})();
</script>
</body>
</html>
"""


def main() -> None:
    results = json.loads((OUT_DIR / "benchmark-results.json").read_text(encoding="utf-8"))
    quality = json.loads((OUT_DIR / "quality-evaluation.json").read_text(encoding="utf-8"))
    out_html = OUT_DIR / "index-translate-9b-comparison.html"
    out_html.write_text(build_html(results, quality), encoding="utf-8")
    print(f"Generated {out_html} ({out_html.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
