"""다국어 TTS 비교 벤치마크 결과를 선택 청취 가능한 인터랙티브 HTML 리포트로 생성합니다."""

from __future__ import annotations

import html
import json
import shutil
from pathlib import Path

REPORT_DIR = Path(__file__).resolve().parent
REPO_ROOT = REPORT_DIR.parents[2]
AUDIO_DIR = REPORT_DIR / "audio"
esc = html.escape


def _load_json(name: str) -> dict:
    path = REPORT_DIR / name
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    cases_meta = json.loads((REPORT_DIR / "cases.json").read_text(encoding="utf-8"))
    ref_src = REPO_ROOT / cases_meta["ref_audio"]
    ref_dst = AUDIO_DIR / "ref_prompt.wav"
    if ref_src.is_file():
        AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ref_src, ref_dst)

    engines: dict[str, dict] = {}
    engines.update(_load_json("results_baseline.json"))
    engines.update(_load_json("results_edge_tts.json"))
    engines.update(_load_json("results_cosyvoice3.json"))

    if not engines:
        raise RuntimeError("벤치마크 결과 JSON을 찾을 수 없습니다.")

    engine_order = [
        k
        for k in (
            "edge_tts",
            "supertonic3",
            "qwen3_custom",
            "qwen3_clone",
            "cosyvoice3_stream",
            "cosyvoice3_full",
        )
        if k in engines
    ]

    summary_rows = []
    for key in engine_order:
        eng = engines[key]
        c_list = eng.get("cases", [])
        avg_wall = sum(c["wall_sec"] for c in c_list) / max(1, len(c_list))
        avg_first = sum(c["first_chunk_ms"] for c in c_list) / max(1, len(c_list))
        avg_rtf = sum(c["rtf"] for c in c_list) / max(1, len(c_list))
        ko_cases = [c for c in c_list if c["lang"] == "ko"]
        ko_rtf = sum(c["rtf"] for c in ko_cases) / max(1, len(ko_cases))
        vram = eng.get("peak_vram_mb")
        vram_txt = "0 MB (CPU)" if vram == 0 else (f"{vram:.0f} MB" if vram is not None else "별도 워커(VRAM 점유)")
        summary_rows.append(
            {
                "key": key,
                "label": eng["label"],
                "device": eng["device"],
                "load_sec": eng["load_sec"],
                "warmup_sec": eng.get("warmup_sec", 0.0),
                "avg_first_ms": round(avg_first, 1),
                "avg_wall_sec": round(avg_wall, 3),
                "avg_rtf": round(avg_rtf, 3),
                "ko_rtf": round(ko_rtf, 3),
                "vram_txt": vram_txt,
            }
        )

    max_rtf = max([r["avg_rtf"] for r in summary_rows] + [0.1])

    summary_html = []
    for row in summary_rows:
        bar_w = min(100, round((row["avg_rtf"] / max_rtf) * 100, 1))
        rtf_cls = "good" if row["avg_rtf"] <= 0.4 else ("warn" if row["avg_rtf"] <= 1.0 else "slow")
        summary_html.append(
            f"""
            <tr data-engine-row="{esc(row['key'])}">
              <td><strong>{esc(row['label'])}</strong><br><small class="muted">{esc(row['device'])}</small></td>
              <td>{row['load_sec']:.2f}s</td>
              <td><strong>{row['avg_first_ms']:.0f} ms</strong></td>
              <td>{row['avg_wall_sec']:.3f}s</td>
              <td>
                <div class="rtf-wrap">
                  <span class="badge {rtf_cls}">RTF {row['avg_rtf']:.3f}</span>
                  <small class="muted">한국어 {row['ko_rtf']:.3f}</small>
                </div>
                <div class="bar-track"><div class="bar-fill {rtf_cls}" style="width:{bar_w}%"></div></div>
              </td>
              <td>{esc(row['vram_txt'])}</td>
            </tr>
            """
        )

    engine_toggles_html = "".join(
        f"""
        <label class="chip active">
          <input type="checkbox" class="engine-filter" value="{esc(k)}" checked>
          <span>{esc(engines[k]['label'])}</span>
        </label>
        """
        for k in engine_order
    )

    case_blocks = []
    for case in cases_meta["cases"]:
        cid = case["id"]
        cards = []
        for key in engine_order:
            match = next((c for c in engines[key]["cases"] if c["case_id"] == cid), None)
            if not match:
                continue
            rtf = match["rtf"]
            rtf_cls = "good" if rtf <= 0.4 else ("warn" if rtf <= 1.0 else "slow")
            note_html = ""
            if match.get("note"):
                note_html = f'<div class="sub-note">{esc(match["note"])}</div>'
            elif match.get("input_text_used") and match["input_text_used"] != case["text"]:
                note_html = f'<div class="sub-note">변환 입력: {esc(match["input_text_used"])}</div>'
            cards.append(
                f"""
                <div class="engine-card" data-engine="{esc(key)}">
                  <div class="card-head">
                    <span class="eng-name">{esc(engines[key]['label'])}</span>
                    <span class="badge {rtf_cls}">RTF {rtf:.3f}</span>
                  </div>
                  <div class="metrics-row">
                    <span>첫 소리: <b>{match['first_chunk_ms']:.0f}ms</b></span>
                    <span>합성: <b>{match['wall_sec']:.3f}s</b></span>
                    <span>길이: <b>{match['audio_sec']:.2f}s</b></span>
                  </div>
                  {note_html}
                  <audio controls preload="metadata" src="{esc(match['wav'])}" data-case="{esc(cid)}" data-engine-audio="{esc(key)}"></audio>
                </div>
                """
            )

        case_blocks.append(
            f"""
            <section class="case-section" data-lang="{esc(case['lang'])}" data-case-id="{esc(cid)}">
              <div class="case-header">
                <div>
                  <span class="lang-pill">{esc(case['lang'].upper())} · {esc(case['lang_label'])}</span>
                  <h3>{esc(case['text'])}</h3>
                </div>
                <button type="button" class="btn-seq" onclick="playSequence('{esc(cid)}')">▶ 선택 엔진 순서대로 비교 재생</button>
              </div>
              <div class="cards-grid">
                {''.join(cards)}
              </div>
            </section>
            """
        )

    html_doc = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SnapPlayer TTS 다국어 비교 벤치마크 (Edge-TTS vs Supertonic-3 vs Qwen3 vs CosyVoice3)</title>
<style>
  :root {{
    --bg: #0b1120; --panel: #111827; --card: #162033; --border: #263552;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #38bdf8;
    --good: #22c55e; --warn: #f59e0b; --slow: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: "Malgun Gothic", "Pretendard", system-ui, sans-serif; background: var(--bg); color: var(--text); padding: 24px; line-height: 1.5; }}
  .wrap {{ max-width: 1280px; margin: 0 auto; }}
  header {{ background: linear-gradient(135deg, #131f38, #0f172a); border: 1px solid var(--border); border-radius: 14px; padding: 20px 24px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; color: #f8fafc; }}
  .subtitle {{ color: var(--muted); font-size: 13.5px; margin: 0; }}
  .panel {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; margin-bottom: 18px; }}
  h2 {{ margin: 0 0 12px; font-size: 16px; color: #f1f5f9; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ text-align: left; padding: 10px 10px; border-bottom: 1px solid #1e293b; vertical-align: middle; }}
  th {{ color: var(--muted); font-weight: 600; font-size: 12px; }}
  .muted {{ color: var(--muted); }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 700; }}
  .badge.good {{ background: rgba(34,197,94,.16); color: #86efac; border: 1px solid rgba(34,197,94,.4); }}
  .badge.warn {{ background: rgba(245,158,11,.16); color: #fcd34d; border: 1px solid rgba(245,158,11,.4); }}
  .badge.slow {{ background: rgba(239,68,68,.16); color: #fca5a5; border: 1px solid rgba(239,68,68,.4); }}
  .rtf-wrap {{ display: flex; align-items: center; gap: 8px; }}
  .bar-track {{ height: 5px; background: #1e293b; border-radius: 4px; margin-top: 5px; overflow: hidden; }}
  .bar-fill {{ height: 100%; border-radius: 4px; }}
  .bar-fill.good {{ background: var(--good); }}
  .bar-fill.warn {{ background: var(--warn); }}
  .bar-fill.slow {{ background: var(--slow); }}
  .filter-bar {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }}
  .filter-group {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .lang-btn {{ border: 1px solid var(--border); background: var(--card); color: var(--text); padding: 6px 12px; border-radius: 8px; cursor: pointer; font-size: 12.5px; font-weight: 600; }}
  .lang-btn.active {{ border-color: var(--accent); background: rgba(56,189,248,.18); color: #e0f2fe; }}
  .chip {{ display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--border); background: var(--card); padding: 5px 10px; border-radius: 999px; font-size: 12px; cursor: pointer; }}
  .ref-box {{ display: flex; flex-wrap: wrap; align-items: center; gap: 14px; background: #0e1729; border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; margin-top: 12px; }}
  .case-section {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; margin-bottom: 16px; }}
  .case-header {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px; }}
  .case-header h3 {{ margin: 6px 0 0; font-size: 15.5px; color: #f8fafc; }}
  .lang-pill {{ display: inline-block; font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 6px; background: rgba(56,189,248,.15); color: #7dd3fc; border: 1px solid rgba(56,189,248,.35); }}
  .btn-seq {{ border: 1px solid #3b82f6; background: rgba(59,130,246,.2); color: #eff6ff; padding: 7px 12px; border-radius: 8px; cursor: pointer; font-size: 12.5px; font-weight: 600; }}
  .btn-seq:hover {{ background: rgba(59,130,246,.35); }}
  .cards-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }}
  .engine-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 8px; }}
  .engine-card.playing {{ border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }}
  .card-head {{ display: flex; align-items: center; justify-content: space-between; gap: 8px; }}
  .eng-name {{ font-weight: 700; font-size: 13px; color: #f8fafc; }}
  .metrics-row {{ display: flex; gap: 10px; flex-wrap: wrap; font-size: 12px; color: var(--muted); }}
  .metrics-row b {{ color: #e2e8f0; }}
  .sub-note {{ font-size: 11px; color: #93c5fd; background: rgba(30,58,138,.25); padding: 4px 7px; border-radius: 6px; }}
  audio {{ width: 100%; height: 34px; }}
  .hidden {{ display: none !important; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>TTS 엔진 다국어 비교 벤치마크 (Edge-TTS vs Supertonic-3 vs Qwen3 0.6B vs CosyVoice3)</h1>
    <p class="subtitle">동일한 한·영·일·중 5개 문장에 대해 실제 실행 속도(첫 패킷/전체 합성/RTF)와 음질을 선택적으로 비교 청취할 수 있습니다. (RTF &lt; 1.0 = 실시간보다 빠름)</p>
    <div class="ref-box">
      <div><strong>제로샷 원음 클론 공통 참조 음성</strong><br><small class="muted">원문: {esc(cases_meta['ref_text'])}</small></div>
      <audio controls preload="metadata" src="audio/ref_prompt.wav" style="max-width:340px;"></audio>
    </div>
  </header>

  <section class="panel">
    <h2>1. 속도 · 리소스 요약 비교</h2>
    <div class="sub-note" style="margin-bottom: 12px; font-size: 12.5px; line-height: 1.55;">
      <strong>실측 환경:</strong> NVIDIA RTX 4080 (16 GB) · 측정 당시 백그라운드 SnapPlayer 서버(Whisper + Gemma-3)가 VRAM 13,847 MB를 점유 중(여유 VRAM 2,202 MB).<br>
      • <strong>Edge-TTS (클라우드 WebSocket · SunHi 등):</strong> 로컬 GPU VRAM <code>0 MB</code> · CPU 부담 거의 없음. 한국어 기준 첫 소리 <code>430~557ms</code>, 전체 <code>0.87~1.27s</code> (<code>RTF 0.121~0.232</code>). 단 <code>en_short(AvaMultilingual)</code>에서 일시적 네트워크 지연(<code>13.47s</code>) 관측 → 실서비스 적용 시 <strong>타임아웃/오프라인 → Supertonic-3 자동 폴백</strong> 필수.<br>
      • <strong>Supertonic-3 (CPU ONNX):</strong> GPU VRAM 0 MB 사용, 평균 <code>RTF 0.123</code> (약 0.69s/문장). 단, 중국어(zh)는 공식 미지원으로 <code>na</code> 폴백 처리됨.<br>
      • <strong>Qwen3 0.6B (Faster-Qwen3-TTS + CUDA Graph):</strong> 성우 모드 평균 <code>RTF 0.261</code>, 원음 클론 평균 <code>RTF 0.266</code> (약 1.0~2.0s/문장, 초기 로드·CUDA Graph 캡처 12~30s).<br>
      • <strong>Fun-CosyVoice3-0.5B (폐기 · PyTorch fp16):</strong> 피크 VRAM <code>4,990 MB</code>로 여유 VRAM 초과·메모리 스필 발생 (<code>RTF 2.04~2.32</code>).
    </div>
    <table>
      <thead>
        <tr>
          <th>엔진 / 장치</th>
          <th>모델 로드</th>
          <th>평균 첫 소리 지연</th>
          <th>평균 전체 합성</th>
          <th>평균 RTF (한국어 RTF)</th>
          <th>피크 VRAM</th>
        </tr>
      </thead>
      <tbody>
        {''.join(summary_html)}
      </tbody>
    </table>
  </section>

  <section class="panel">
    <div class="filter-bar">
      <div class="filter-group">
        <strong style="font-size:13px;">언어 필터:</strong>
        <button type="button" class="lang-btn active" data-lang-filter="all">전체</button>
        <button type="button" class="lang-btn" data-lang-filter="ko">한국어 (KO)</button>
        <button type="button" class="lang-btn" data-lang-filter="en">영어 (EN)</button>
        <button type="button" class="lang-btn" data-lang-filter="ja">일본어 (JA)</button>
        <button type="button" class="lang-btn" data-lang-filter="zh">중국어 (ZH)</button>
      </div>
      <div class="filter-group">
        <strong style="font-size:13px;">엔진 선택:</strong>
        {engine_toggles_html}
      </div>
    </div>
  </section>

  <main>
    {''.join(case_blocks)}
  </main>
</div>

<script>
const langBtns = document.querySelectorAll(".lang-btn");
const engineChks = document.querySelectorAll(".engine-filter");

function applyFilters() {{
  const activeLang = document.querySelector(".lang-btn.active")?.dataset.langFilter || "all";
  const enabledEngines = new Set(Array.from(engineChks).filter((c) => c.checked).map((c) => c.value));

  document.querySelectorAll(".case-section").forEach((sec) => {{
    const matchLang = activeLang === "all" || sec.dataset.lang === activeLang;
    sec.classList.toggle("hidden", !matchLang);
  }});
  document.querySelectorAll(".engine-card").forEach((card) => {{
    card.classList.toggle("hidden", !enabledEngines.has(card.dataset.engine));
  }});
  document.querySelectorAll("tr[data-engine-row]").forEach((tr) => {{
    tr.classList.toggle("hidden", !enabledEngines.has(tr.dataset.engineRow));
  }});
}}

langBtns.forEach((btn) => {{
  btn.addEventListener("click", () => {{
    langBtns.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    applyFilters();
  }});
}});
engineChks.forEach((chk) => chk.addEventListener("change", applyFilters));

let seqToken = 0;
function playSequence(caseId) {{
  seqToken += 1;
  const myToken = seqToken;
  document.querySelectorAll("audio").forEach((a) => {{
    a.pause();
    a.currentTime = 0;
    a.closest(".engine-card")?.classList.remove("playing");
  }});
  const audios = Array.from(document.querySelectorAll(`audio[data-case="${{caseId}}"]`))
    .filter((a) => !a.closest(".engine-card")?.classList.contains("hidden"));
  let idx = 0;
  function next() {{
    if (myToken !== seqToken || idx >= audios.length) return;
    const cur = audios[idx++];
    const card = cur.closest(".engine-card");
    card?.classList.add("playing");
    cur.onended = () => {{
      card?.classList.remove("playing");
      next();
    }};
    cur.play().catch(() => next());
  }}
  next();
}}
</script>
</body>
</html>
"""
    out_html = REPORT_DIR / "tts-comparison-report.html"
    out_html.write_text(html_doc, encoding="utf-8")
    print(f"[OK] Interactive HTML report generated -> {out_html}")


if __name__ == "__main__":
    main()
