"""Compare translation review methods or audit exported lines without changing SnapPlayer state."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path
import random
import re
import statistics
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.infra.translation.independent_review import Finding, ReviewLine, baseline_risks, review_lines, verified_repair
from core.infra.translation.quality_gate import score_translation_candidate


DEFAULT_CONTRAST = ROOT / "docs" / "reports" / "translation-quality-2026-12-05" / "contrast.tsv"
DEFAULT_MODEL = "unsloth/Qwen3-4B-Instruct-2507-GGUF"


@dataclass(frozen=True)
class Example:
    line: ReviewLine
    group: str
    expected: bool | None = None
    pair: str = ""
    kind: str = ""
    domain: str = ""
    user_edited: bool = False


class MetricX:
    """Offline MetricX-24 QE using the upstream input format and regression logit."""

    def __init__(self, model_dir: Path, device: str) -> None:
        import torch
        from transformers import AutoTokenizer, MT5ForConditionalGeneration

        self.torch = torch
        self.device = torch.device(device)
        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir), local_files_only=True)
        self.model = MT5ForConditionalGeneration.from_pretrained(
            str(model_dir), local_files_only=True, use_safetensors=False, dtype=torch.float32 if device == "cpu" else "auto",
        ).to(self.device).eval()
        # The official model reads a fixed regression logit, independent of tokenizer aliases.
        if self.model.config.vocab_size <= 250089 or self.tokenizer.vocab_size < 250000:
            raise ValueError("MetricX requires the mT5 vocabulary")

    def score(self, lines: list[ReviewLine], batch_size: int = 16) -> dict[str, float]:
        values: dict[str, float] = {}
        for offset in range(0, len(lines), batch_size):
            batch = lines[offset:offset + batch_size]
            texts = [f"source: {line.source} candidate: {line.translation}" for line in batch]
            tokens = self.tokenizer(texts, padding=True, truncation=True, max_length=1024,
                                    add_special_tokens=False, return_tensors="pt").to(self.device)
            start = self.torch.full((len(batch), 1), self.model.config.decoder_start_token_id,
                                   device=self.device, dtype=self.torch.long)
            with self.torch.inference_mode():
                output = self.model(**tokens, decoder_input_ids=start, use_cache=False)
                predictions = output.logits[:, 0, 250089].float().clamp(0, 25).tolist()
            values.update((line.key, round(score, 5)) for line, score in zip(batch, predictions) if math.isfinite(score))
        return values


def read_contrast(path: Path) -> list[Example]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        return [Example(ReviewLine(f"{r['id']}-{side}", r["source"], r[side], r["lang"]),
                        r["split"], side == "bad", r["id"], r["kind"], r["domain"])
                for r in csv.DictReader(file, delimiter="\t") for side in ("good", "bad")]


def read_mqm(path: Path) -> list[Example]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        result = []
        for index, row in enumerate(csv.DictReader(file, delimiter="\t"), 1):
            source, text, annotation = row["en_source"].strip(), row["ko_target"].strip(), row["annotation"]
            if row["type"].strip().casefold() != "test" or not source or not text:
                continue
            # Compare major accuracy defects to lines without any annotated errors.
            accuracy = annotation.partition("\n")[0].casefold()
            major = accuracy.startswith("accuracy:") and bool(re.search(r"/\s*(?:major|critical)\)", accuracy))
            if not major and float(row["total"]) != 0:
                continue
            result.append(Example(ReviewLine(f"mqm-{index}", source, text, "en"), "mqm", major,
                                  kind="major_accuracy" if major else "clean", domain=row["corpus"]))
        return result


def read_wmt(path: Path) -> list[Example]:
    data = json.loads(path.read_text(encoding="utf-8"))
    buckets: dict[tuple[str, str, str], list[bool | None]] = {}
    for key, source in data["source_segment"].items():
        if data["lp"][key] != "en-ko_KR":
            continue
        source = source.strip()
        target = data["hypothesis_segment"][key].strip()
        if not (source and target) or max(len(source), len(target)) > 500:
            continue
        errors = data["error_spans"][key]
        if not isinstance(errors, list):
            continue
        major = any(str(error.get("severity", "")).lower() in {"major", "critical"}
                    and str(error.get("error_type", "")).lower().startswith(("accuracy", "non-translation"))
                    for error in errors)
        grade = True if major else None if errors else False
        buckets.setdefault((source, target, data["domain_name"][key]), []).append(grade)
    result = []
    for index, ((source, target, domain), ratings) in enumerate(buckets.items(), 1):
        if ratings[0] is None or any(rating != ratings[0] for rating in ratings):
            continue
        result.append(Example(ReviewLine(f"wmt-{index}", source, target, "en"), "wmt25", ratings[0],
                              kind="major_accuracy" if ratings[0] else "clean", domain=domain))
    return result


def balanced_sample(examples: list[Example], per_class: int) -> list[Example]:
    """Use each source sentence once and fix the sample independently of model scores."""
    shuffled = examples.copy()
    random.Random(12).shuffle(shuffled)
    count = {False: 0, True: 0}
    sources: set[str] = set()
    selected = []
    for example in shuffled:
        label = example.expected
        if label is None or count[label] >= per_class or example.line.source in sources:
            continue
        sources.add(example.line.source)
        count[label] += 1
        selected.append(example)
    return selected


def binary_metrics(rows: list[dict], selected: set[str]) -> dict:
    true_positive = sum(row["expected"] is True and row["key"] in selected for row in rows)
    false_positive = sum(row["expected"] is False and row["key"] in selected for row in rows)
    positives = sum(row["expected"] is True for row in rows)
    return {"selected": len(selected), "caught": true_positive, "missed": positives - true_positive,
            "false_alarms": false_positive, "positives": positives, "negatives": len(rows) - positives}


def assess_groups(rows: list[dict]) -> dict:
    summary = {}
    for group in sorted({row["group"] for row in rows}):
        items = [row for row in rows if row["group"] == group and row["expected"] is not None]
        if not items:
            continue
        baseline = {row["key"] for row in items if row["baseline_risks"]}
        judge = {row["key"] for row in items if row["finding"]["status"] == "suspect"}
        entry = {"baseline": binary_metrics(items, baseline), "judge": binary_metrics(items, judge),
                 "undecided": sum(row["finding"]["status"] in {"uncertain", "unverified"} for row in items)}
        metric_available = all(row["metricx"] is not None for row in items)
        if metric_available:
            ordered = sorted(items, key=lambda row: (-row["metricx"], row["tie_break"]))
            selected = {row["key"] for row in ordered[:len(baseline)]}
            entry["metricx_equal_budget"] = binary_metrics(items, selected)
            # Quantifies prioritization independently of the threshold used for automatic review.
            positive = [row["metricx"] for row in items if row["expected"]]
            negative = [row["metricx"] for row in items if not row["expected"]]
            if positive and negative:
                entry["metricx_auc"] = sum((a > b) + 0.5 * (a == b) for a in positive for b in negative) / (len(positive)*len(negative))
        if judge:
            # Keep the existing findings first, then fill a fixed review budget with independent evidence.
            budget = len(judge)
            base_order = sorted(items, key=lambda row: (not row["baseline_risks"], row["tie_break"]))
            combined_order = sorted(items, key=lambda row: (
                not row["baseline_risks"], row["finding"]["status"] != "suspect",
                -(row["metricx"] or 0), row["tie_break"],
            ))
            entry["at_judge_budget"] = {
                "baseline_then_sample": binary_metrics(items, {row["key"] for row in base_order[:budget]}),
                "rules_then_evidence": binary_metrics(items, {row["key"] for row in combined_order[:budget]}),
            }
            if metric_available:
                entry["at_judge_budget"]["metricx"] = binary_metrics(items, {row["key"] for row in ordered[:budget]})
        pairs = {row["pair"]: [] for row in items if row["pair"]}
        for row in items:
            if row["pair"]:
                pairs[row["pair"]].append(row)
        if pairs:
            rank = {"baseline": [0, 0, 0], "metricx": [0, 0, 0]}
            for good_bad in pairs.values():
                good, bad = sorted(good_bad, key=lambda row: row["expected"])
                comparisons = [("baseline", good["baseline_pair_score"], bad["baseline_pair_score"])]
                if good["metricx"] is not None and bad["metricx"] is not None:
                    comparisons.append(("metricx", -good["metricx"], -bad["metricx"]))
                for name, left, right in comparisons:
                    rank[name][0 if left > right else 1 if left == right else 2] += 1
            entry["pair_correct_tie_wrong"] = rank
        summary[group] = entry
    return summary


def read_export(path: Path) -> tuple[list[Example], list[dict]]:
    raw = path.read_text(encoding="utf-8-sig")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError:
        document = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if isinstance(document, dict) and isinstance(document.get("segments"), list):
        media = document.get("media", {})
        rows = [{"id": seg.get("index", i), "source": seg["source_text"], "translation": seg["translated_text"],
                 "source_lang": seg.get("source_lang", media.get("source_lang", "auto")),
                 "target_lang": seg.get("target_lang", media.get("target_lang", "ko")),
                 "start_sec": seg.get("start_sec"), "end_sec": seg.get("end_sec"),
                 "user_edited": bool(seg.get("user_edited"))}
                for i, seg in enumerate(document["segments"], 1)]
    else:
        rows = document if isinstance(document, list) else [document]
    examples = []
    korean_rows = []
    for i, row in enumerate(rows, 1):
        if str(row.get("target_lang", "ko")).lower().split("-")[0] not in {"ko", "kor", "korean"}:
            continue
        source, text = row["source"].strip(), row["translation"].strip()
        if not (source and text):
            continue
        examples.append(Example(ReviewLine(str(row.get("id", i)), source, text, str(row["source_lang"]),
                                          str(row.get("context", ""))), "export", user_edited=bool(row.get("user_edited"))))
        korean_rows.append(row)
    return examples, korean_rows


def run(args: argparse.Namespace) -> dict:
    started = perf_counter()
    export_rows = []
    if args.input:
        examples, export_rows = read_export(args.input)
    else:
        examples = read_contrast(args.contrast)
        if args.mqm:
            examples += balanced_sample(read_mqm(args.mqm), args.per_class)
        if args.wmt:
            examples += balanced_sample(read_wmt(args.wmt), args.per_class)
    lines = [example.line for example in examples]
    if not lines or len({line.key for line in lines}) != len(lines):
        raise ValueError("Input requires at least one row and unique IDs")

    results = []
    pairs: dict[str, list[str]] = {}
    for example in examples:
        if example.pair:
            pairs.setdefault(example.pair, []).append(example.line.translation)
    start = perf_counter()
    for example in examples:
        line = example.line
        score, _ = score_translation_candidate(line.source, line.translation, source_lang=line.source_lang,
                                               all_candidates=pairs.get(example.pair, ()))
        results.append({**asdict(line), "group": example.group, "expected": example.expected, "kind": example.kind,
                        "pair": example.pair, "domain": example.domain, "baseline_risks": baseline_risks(line),
                        "baseline_pair_score": score, "tie_break": hashlib.sha256(line.key.encode()).hexdigest(),
                        "verified_repair": None if example.user_edited else verified_repair(line),
                        "user_edited": example.user_edited, "metricx": None, "finding": asdict(Finding())})
    timing = {"baseline_and_repair_sec": round(perf_counter() - start, 4)}

    if args.metricx:
        start = perf_counter()
        metric = MetricX(args.metricx, args.device)
        timing["metricx_load_sec"] = round(perf_counter() - start, 4)
        start = perf_counter()
        scores = metric.score(lines)
        for result in results:
            result["metricx"] = scores.get(result["key"])
        timing["metricx_score_sec"] = round(perf_counter() - start, 4)
        del metric

    if args.judge:
        from core.infra.translation.llama_cpp_adapter import LlamaCppTranslator

        model = LlamaCppTranslator(args.judge, device=args.device, cache_dir=args.models, runtime_dir=args.llama,
                                   parallel_groups=1, ctx_per_slot=4096)
        eligible = [example for example in examples if args.judge_public or example.group not in {"mqm", "wmt25"}]
        if args.judge_budget is not None:
            by_key = {row["key"]: row for row in results}
            eligible.sort(key=lambda item: (not by_key[item.line.key]["baseline_risks"],
                                            -(by_key[item.line.key]["metricx"] or 0),
                                            by_key[item.line.key]["tie_break"]))
            eligible = eligible[:args.judge_budget]
        eligible.sort(key=lambda item: hashlib.sha256(("judge" + item.line.key).encode()).digest())
        primary: list[ReviewLine] = []
        secondary: list[ReviewLine] = []
        seen_pairs: set[str] = set()
        for example in eligible:
            (secondary if example.pair in seen_pairs else primary).append(example.line)
            if example.pair:
                seen_pairs.add(example.pair)
        # No request contains both alternatives or any answer key.
        judged: dict[str, Finding] = {}
        latencies = []
        try:
            for batch in (primary, secondary):
                for offset in range(0, len(batch), args.judge_batch):
                    start = perf_counter()
                    judged.update(review_lines(batch[offset:offset + args.judge_batch], model.complete_chat))
                    latencies.append(perf_counter() - start)
        finally:
            model.unload()
        timing.update(judge_requests=len(latencies), judge_rows=len(eligible), judge_sec=round(sum(latencies), 4),
                      judge_request_p50_sec=round(statistics.median(latencies), 4) if latencies else None)
        for result in results:
            if result["key"] in judged:
                result["finding"] = asdict(judged[result["key"]])
    if args.apply_verified:
        for row, result in zip(export_rows, results):
            if result["verified_repair"] is not None:
                row["translation"] = result["verified_repair"]
    timing["total_sec"] = round(perf_counter() - started, 4)
    return {"summary": assess_groups(results), "time": timing, "rows": results,
            "reviewed_export": export_rows if args.apply_verified else None}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contrast", type=Path, default=DEFAULT_CONTRAST)
    parser.add_argument("--input", type=Path, help="Read-only SnapPlayer .substream.json or source/translation JSONL")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--apply-verified", action="store_true", help="Return proved clock edits in the report's export copy")
    parser.add_argument("--mqm", type=Path, help="Public Park & Padó EN-KO MQM TSV")
    parser.add_argument("--wmt", type=Path, help="Official Task 2 mqm_generalMT2025_en-ko_KR_with_errors.json")
    parser.add_argument("--per-class", type=int, default=40)
    parser.add_argument("--metricx", type=Path, help="Local directory with MetricX weights, config and mT5 spiece.model")
    parser.add_argument("--judge", nargs="?", const=DEFAULT_MODEL, help="Run a local independent evidence reviewer")
    parser.add_argument("--judge-public", action="store_true", help="Also send the public benchmark samples to the local reviewer")
    parser.add_argument("--judge-batch", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--judge-budget", type=int, help="Maximum number of lines to send to the independent reviewer")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cuda")
    parser.add_argument("--models", type=Path, default=ROOT / "data" / "models")
    parser.add_argument("--llama", type=Path, default=ROOT / "data" / "runtime" / "llama_cpp")
    args = parser.parse_args()
    if args.apply_verified and args.input is None:
        parser.error("--apply-verified requires --input")
    if args.judge_budget is not None and args.judge_budget < 1:
        parser.error("--judge-budget must be at least one line")
    for source in (args.input, args.contrast, args.mqm, args.wmt):
        if source and source.resolve() == args.output.resolve():
            parser.error("--output must differ from all input files")
    result = run(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"summary": result["summary"], "time": result["time"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
