# -*- coding: utf-8 -*-
"""Deterministic demonstration tests for the six rubric-named anomalies plus
granularity/sufficiency checks, determinism and package limits.
Run:  python -B verification/test_anomalies.py   (from the reading14 dir)
Materials under reading14-audit/ are real public papers (arXiv:1706.03762, ACL N19-1423,
Nature Communications s41467-022-32483-x, LeCun 1998 scan)."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUB = ROOT / "submission"
SCRIPTS = SUB / "scripts"
AUDIT = ROOT.parent / "reading14-audit"
PY = sys.executable

PASS, FAIL = [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(("PASS" if ok else "FAIL"), name, ("- " + detail if detail and not ok else ""))


def run(args: list[str], **kw):
    return subprocess.run([PY, "-B", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def seg_index_of(work: Path):
    segs = json.loads((work / "segments.json").read_text(encoding="utf-8"))
    return {s["seg_id"]: s for s in segs}, segs


def make_work(tag: str, pdf: str, pages: str | None = None) -> Path:
    work = Path(tempfile.mkdtemp(prefix=f"np_{tag}_"))
    args = [str(SCRIPTS / "np_ingest.py"), "--input", pdf, "--out", str(work)]
    if pages:
        args += ["--pages", pages]
    r = run(args)
    assert r.returncode == 0, r.stdout + r.stderr
    return work


ATT = str(AUDIT / "smoke" / "att" / ".." / ".." / "reading03-audit" / "agent" / "att" / "baseline" / "paper.pdf")
ATT = str((ROOT.parent / "reading03-audit" / "agent" / "att" / "baseline" / "paper.pdf").resolve())
BERT = str((ROOT.parent / "reading03-audit" / "agent" / "bert" / "baseline" / "paper.pdf").resolve())
LEGACY = str((ROOT.parent / "reading03-audit" / "agent" / "legacy" / "baseline" / "paper.pdf").resolve())


def commit(work: Path, draft: list[dict], case: dict | None = None) -> dict:
    dp = work / "draft.json"
    dp.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
    cp = None
    if case is not None:
        cp = work / "case.json"
        cp.write_text(json.dumps(case), encoding="utf-8")
    out = work / "result.json"
    args = [str(SCRIPTS / "np_io.py"), "commit", str(work), "--draft", str(dp), "--out", str(out)]
    if cp:
        args += ["--case", str(cp)]
    r = run(args)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(out.read_text(encoding="utf-8"))


GOOD_QUOTE = "Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, improving over the existing best results, including ensembles, by over 2 BLEU."


def rec(**kw):
    base = dict(text="The model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task.",
                subject="our model", predicate="reports-value", object="28.4 BLEU",
                claim_type="result", conditions=[],
                evidence=[{"quote": GOOD_QUOTE, "seg_id": "P015"}], evidence_kind="direct",
                confidence_basis="single quantified result")
    base.update(kw)
    return base


def main() -> int:
    work = make_work("att", ATT, pages="1-4")

    # ---- A. baseline: good record passes
    res = commit(work, [rec()])
    r0 = res["nanopublications"][0]
    check("good_record_verified", r0["status"] == "verified", json.dumps(r0["issues_hard"]))
    check("good_record_locator", bool(r0["evidence"][0]["char_span"]) and r0["evidence"][0]["page"] == 1)

    # ---- 1) 扫描版无文本层 (scanned, no text layer)
    legacy = make_work("legacy", LEGACY, pages="1-2")
    diag = json.loads((legacy / "diagnostics.json").read_text(encoding="utf-8"))
    check("scanned_missing_text_layer_detected",
          any(a.get("category") == "missing_text_layer" for a in diag["anomalies"]),
          json.dumps(diag["anomalies"])[:300])
    # assertions cannot be fabricated from image pages: every segment from those pages is a placeholder
    segs = json.loads((legacy / "segments.json").read_text(encoding="utf-8"))
    placeholders = [s for s in segs if s.get("text_source") == "missing_text_layer" or "MISSING_TEXT_LAYER" in s.get("text", "")]
    check("scanned_pages_leave_gap_not_guessed", len(placeholders) >= 1 and all("MISSING_TEXT_LAYER" in s["text"] for s in placeholders))

    # ---- 2) 原文无法访问 (source unavailable)
    tmp = Path(tempfile.mkdtemp(prefix="np_missing_"))
    r = run([str(SCRIPTS / "np_ingest.py"), "--input", str(tmp / "nope.pdf"), "--out", str(tmp / "w"),
             "--result-out", str(tmp / "result.json")])
    res_missing = json.loads((tmp / "result.json").read_text(encoding="utf-8"))
    check("missing_source_exit_code", r.returncode == 1)
    check("missing_source_status_cannot_answer", res_missing["status"] == "cannot_answer"
          and "source_unavailable" in res_missing["status_reason"])
    check("missing_source_zero_assertions", res_missing["nanopublications"] == [])

    # ---- 3) 证据跨图表 (evidence spanning caption+text)
    res = commit(work, [rec(
        text="The Transformer model uses multi-head attention consisting of several attention layers running in parallel.",
        subject="Transformer", predicate="uses-method", object="Multi-Head Attention of parallel layers",
        conditions=[],
        evidence=[{"quote": "Figure 2: (left) Scaled Dot-Product Attention. (right) Multi-Head Attention consists of several attention layers running in parallel.", "seg_id": "FIGCAP038"},
                  {"quote": "The first is a multi-head self-attention mechanism, and the second is a simple, position-wise fully connected feed-forward network.", "seg_id": "P033"}],
        evidence_kind="composite")], )
    r1 = res["nanopublications"][0]
    check("composite_two_parts_located", len(r1["evidence"]) == 2 and all(e.get("char_span") for e in r1["evidence"]),
          json.dumps(r1["evidence"], ensure_ascii=False)[:300])
    # forgetting evidence_kind=composite triggers the advisory
    res2 = commit(work, [rec(
        text="The Transformer model uses multi-head attention consisting of several attention layers running in parallel.",
        subject="Transformer", predicate="uses-method", object="Multi-Head Attention of parallel layers",
        evidence=[{"quote": "Figure 2: (left) Scaled Dot-Product Attention. (right) Multi-Head Attention consists of several attention layers running in parallel.", "seg_id": "FIGCAP038"},
                  {"quote": "The first is a multi-head self-attention mechanism, and the second is a simple, position-wise fully connected feed-forward network.", "seg_id": "P033"}],
        evidence_kind="direct")])
    warns = [w["check"] for w in res2["nanopublications"][0]["issues_warn"]]
    check("composite_kind_advised", "evidence_kind_should_be_composite" in warns, json.dumps(warns))

    # ---- 4) 断言找不到支撑 (no supporting fragment)
    res = commit(work, [rec(text="The Transformer was evaluated on 42 low-resource languages.",
                            subject="Transformer", predicate="evaluated-on", object="42 low-resource languages",
                            evidence=[]), rec()])
    check("unsupported_moved_to_unresolved",
          len(res["unresolved_claims"]) == 1 and res["unresolved_claims"][0]["text"].startswith("The Transformer was evaluated on 42"),
          json.dumps(res["unresolved_claims"]))
    check("unsupported_not_counted_as_verified",
          res["verification"]["checks"]["verified"] == 1 and res["verification"]["checks"]["records_total"] == 1)
    # quote that exists nowhere -> flagged, not accepted
    res = commit(work, [rec(evidence=[{"quote": "This sentence does not exist in the paper at all, made up for testing.", "seg_id": "P015"}])])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("fabricated_quote_rejected", "evidence_not_found" in hard and res["nanopublications"][0]["status"] == "needs_review", json.dumps(hard))

    # ---- 5) 断言与证据冲突 (assertion-evidence conflict)
    res = commit(work, [rec(text="The model achieves 30.1 BLEU on the WMT 2014 English-to-German translation task.",
                            object="30.1 BLEU")])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("numeric_conflict_detected", "numeric_anchor_missing" in hard, json.dumps(hard))
    res = commit(work, [rec(text="The model decreases BLEU on the WMT 2014 English-to-German translation task compared to prior work.",
                            subject="our model", predicate="reduces", object="BLEU score")])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("direction_conflict_detected", "direction_conflict" in hard and res["nanopublications"][0]["status"] == "conflict", json.dumps(hard))

    # ---- 6) 字段缺失 (missing fields)
    res = commit(work, [rec(text="", subject="", predicate="", object="")])
    r5 = res["nanopublications"][0]
    hard = [h["check"] for h in r5["issues_hard"]]
    check("missing_fields_flagged", hard.count("field_missing") >= 3 and r5["status"] == "needs_review", json.dumps(hard))
    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    check("metadata_nulls_honest", all(isinstance(n, str) and "not invented" in n for n in meta.get("notes", []) if "not found" in n))

    # ---- granularity checks
    res = commit(work, [rec(text="The model scores 28.4 BLEU with 41.0 on another task and 3.5 days of training.",
                            subject="model", predicate="reports-value", object="multiple scores")])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("granularity_must_split", "granularity_must_split" in hard, json.dumps(hard))
    res = commit(work, [rec(text="The model achieves 28.4 BLEU and the baseline uses recurrence.",
                            subject="model", predicate="reports-value", object="28.4 BLEU and baseline design")])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("compound_claim_split_required", "compound_claim" in hard, json.dumps(hard))
    res = commit(work, [rec(text="The model achieves 28.4 BLEU between input and output layers.")])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("noun_coordination_not_flagged_hard", "compound_claim" not in hard and res["nanopublications"][0]["status"] == "verified", json.dumps(hard))
    # hedge strengthening rejected
    res = commit(work, [rec(text="The model proves it achieves 28.4 BLEU on the WMT 2014 English-to-German translation task.")])
    hard = [h["check"] for h in res["nanopublications"][0]["issues_hard"]]
    check("certainty_overreach_detected", "certainty_overreach" in hard, json.dumps(hard))

    # ---- dedup
    dup = rec()
    dup2 = rec(text="Our model reaches 28.4 BLEU on the WMT 2014 English-to-German translation task.")
    res = commit(work, [dup, dup2])
    check("near_duplicate_flagged", res["verification"]["checks"]["near_duplicate_groups"] == 1,
          json.dumps(res["verification"]["checks"]))

    # ---- determinism (重复运行稳定性)
    w1 = make_work("det1", ATT, pages="1-2")
    w2 = make_work("det2", ATT, pages="1-2")
    s1 = (w1 / "segments.json").read_bytes()
    s2 = (w2 / "segments.json").read_bytes()
    check("repeat_run_identical_segments", s1 == s2)
    resa = commit(w1, [rec()])
    resb = commit(w2, [rec()])
    check("repeat_run_identical_assertion_hash",
          resa["nanopublications"][0]["assertion_hash"] == resb["nanopublications"][0]["assertion_hash"])

    # ---- contract mapping
    case = {"case_id": "T1", "output_contract": {"required": ["case_id", "assertions", "run_status", "evidence_quality", "weird_field"]}}
    res = commit(work, [rec()], case=case)
    check("contract_fields_mapped",
          res["case_id"] == "T1" and isinstance(res.get("assertions"), list) and isinstance(res.get("run_status"), str)
          and isinstance(res.get("evidence_quality"), dict) and res.get("weird_field") is None,
          json.dumps({k: type(res.get(k)).__name__ for k in ("assertions", "run_status", "evidence_quality", "weird_field")}))

    # ---- verify subcommand
    vp = work / "result.json"
    r = run([str(SCRIPTS / "np_io.py"), "verify", str(work), "--result", str(vp)])
    check("verify_subcommand_runs", r.returncode in (0, 1) and "verify" in r.stdout)

    # ---- other journals (BERT ACL two-column) smoke
    bertw = make_work("bert", BERT, pages="1-2")
    meta = json.loads((bertw / "meta.json").read_text(encoding="utf-8"))
    check("bert_metadata_title", "BERT" in (meta.get("title") or ""), str(meta.get("title")))
    check("bert_metadata_authors", meta.get("authors") == ["Jacob Devlin", "Ming-Wei Chang", "Kenton Lee", "Kristina Toutanova"], json.dumps(meta.get("authors")))
    check("bert_metadata_year", meta.get("year") == 2019)

    # ---- package limits: <=50 files, <=500KB each, <=2MB total, utf-8 text, no symlinks
    files = [p for p in SUB.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    big = [p.name for p in files if p.stat().st_size > 500 * 1024]
    links = [p.name for p in SUB.rglob("*") if p.is_symlink()]
    non_utf8 = []
    for p in files:
        try:
            p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            non_utf8.append(p.name)
    check("package_file_count", len(files) <= 50, f"{len(files)} files")
    check("package_file_size", not big, str(big))
    check("package_total_size", total <= 2 * 1024 * 1024, f"{total} bytes")
    check("package_no_symlinks", not links, str(links))
    check("package_utf8_text", not non_utf8, str(non_utf8))

    # ---- command output budget (batch stays small)
    r = run([str(SCRIPTS / "np_io.py"), "batch", str(work), "--section", "Abstract", "--max", "8"])
    check("batch_output_small", len(r.stdout.encode("utf-8")) < 16 * 1024, f"{len(r.stdout.encode('utf-8'))} bytes")

    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
