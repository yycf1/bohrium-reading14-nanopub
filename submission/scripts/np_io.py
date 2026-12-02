"""Nanopub working CLI: serve compact views of the ingested paper for drafting, then commit,
verify and export assertion records. All subcommands print small, budget-friendly output.

  outline W                     compact section map
  seg W <seg_id>                one segment: text, numbered sentences, atoms, locator
  find W "<quote>"              where does this quote live (seg/page/span, verbatim?)
  batch W [--section S] ...     drafting packets for the model (compact)
  commit W --draft D --case C --out R   run all checks, assign ids, export result.json/jsonl/ttl
  verify W --case C --result R  standalone re-verification of a committed result
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import np_check as npc
from textnorm import normalize_whitespace
from np_ingest import extract_contract_fields

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SEG_BUDGET = 1600  # chars per segment in batch view


def _load(work: Path) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    segments = json.loads((work / "segments.json").read_text(encoding="utf-8"))
    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    manifest = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
    diag = json.loads((work / "diagnostics.json").read_text(encoding="utf-8")) if (work / "diagnostics.json").exists() else {"anomalies": []}
    return segments, meta, manifest, diag


def _page_of(seg: dict[str, Any]) -> int | None:
    for span in seg.get("source_spans", []):
        if isinstance(span, dict) and isinstance(span.get("page"), int):
            return span["page"]
    return None


def cmd_outline(work: Path, args: argparse.Namespace) -> int:
    outline = json.loads((work / "outline.json").read_text(encoding="utf-8"))
    print(f"{'section':<42} {'segs':<15} {'pages':<10} par/cap/tbl")
    for o in outline:
        print(f"{o['section'][:42]:<42} {o['first_seg']}-{o['last_seg']:<10} {str(o['pages'][:4]):<10} {o['n_par']}/{o['n_cap']}/{o['n_tbl']}")
    return 0


def cmd_seg(work: Path, args: argparse.Namespace) -> int:
    segments, meta, manifest, diag = _load(work)
    seg = next((s for s in segments if s["seg_id"] == args.seg_id), None)
    if seg is None:
        print(json.dumps({"error": "seg_not_found", "seg_id": args.seg_id,
                          "hint": "see `np_io.py outline`"}))
        return 1
    print(f"seg_id={seg['seg_id']} kind={seg.get('kind')} page={_page_of(seg)} section={seg.get('section','')} "
          f"text_source={seg.get('text_source')} stitched={seg.get('stitched', False)}")
    spans = seg.get("source_spans", [])
    if spans:
        print(f"locator: page={spans[0].get('page')} bbox={spans[0].get('bbox')} column={spans[0].get('column')}")
    for i, sent in enumerate(seg.get("sentences") or []):
        print(f"S{i}: {sent}")
    a = seg.get("atoms", {})
    atoms_brief = {k: a.get(k) for k in ("numbers", "sci_numbers", "units", "stats", "hedges", "negations", "citations", "cross_refs") if a.get(k)}
    if atoms_brief:
        print("atoms: " + json.dumps(atoms_brief, ensure_ascii=False))
    return 0


def cmd_find(work: Path, args: argparse.Namespace) -> int:
    segments, meta, manifest, diag = _load(work)
    quote = normalize_whitespace(args.quote)
    hits = []
    for s in segments:
        span, method = npc.find_quote_span(quote, s["text"])
        if span:
            hits.append({"seg_id": s["seg_id"], "page": _page_of(s), "kind": s.get("kind"),
                         "char_span": [span[0], span[1]], "match": method,
                         "section": s.get("section")})
        if len(hits) >= (args.max or 5):
            break
    print(json.dumps({"quote": quote[:80], "verbatim": bool(hits), "hits": hits}, ensure_ascii=False, indent=1))
    return 0 if hits else 2


def cmd_batch(work: Path, args: argparse.Namespace) -> int:
    segments, meta, manifest, diag = _load(work)
    picked = []
    sec_pat = re.compile(args.section or ".", re.I) if args.section else None
    for s in segments:
        if sec_pat and not sec_pat.search(s.get("section") or ""):
            continue
        if args.page and _page_of(s) != args.page:
            continue
        if s.get("kind") not in ("paragraph", "abstract", "title", "table_caption", "figure_caption", "heading",
                                 "table_header", "table_row"):
            continue
        picked.append(s)
    picked = picked[args.skip: args.skip + args.max]
    total_words = 0
    for s in picked:
        txt = s["text"]
        trunc = ""
        if len(txt) > SEG_BUDGET:
            cut = txt[:SEG_BUDGET].rfind(" ")
            txt_trunc, trunc = txt[:cut], f" ...[+{len(s['text']) - cut} chars, use `seg`]"
        else:
            txt_trunc = txt
        total_words += len(re.findall(r"\w+", txt_trunc))
        print(f"### {s['seg_id']} | p{_page_of(s)} | {s.get('kind')} | {s.get('section','')}")
        for i, sent in enumerate(s.get("sentences") or [txt_trunc]):
            print(f"S{i}: {sent}"[:SEG_BUDGET])
        a = s.get("atoms", {})
        nums = a.get("sci_numbers", []) + a.get("numbers", []) + a.get("stats", [])
        flags = []
        if nums:
            flags.append("num:" + ",".join(str(x) for x in nums[:8]))
        if a.get("hedges"):
            flags.append("hedge:" + ",".join(a["hedges"][:4]))
        if a.get("negations"):
            flags.append("neg")
        if a.get("cross_refs"):
            flags.append("xref:" + ",".join(x["raw"] for x in a["cross_refs"][:4]))
        if flags:
            print("atoms: " + " | ".join(flags))
        if trunc:
            print(trunc)
        print()
    print(f"[batch] served {len(picked)} segments (~{total_words} words). Draft nanopubs as JSON array; "
          f"copy quotes EXACTLY from S-lines (they are verbatim).")
    return 0


def _ttl_str(s: str) -> str:
    """Turtle string literal with double quotes."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _export_ttl(records: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    lines = [
        "@prefix np: <http://www.nanopub.org/nschema#> .",
        "@prefix prov: <http://www.w3.org/ns/prov#> .",
        "@prefix dc: <http://purl.org/dc/terms/> .",
        "@prefix : <http://example.org/nanopub/> .", "",
    ]
    for r in records:
        rid = r["assertion_id"].replace("np-", "n")
        src = meta.get("title") or meta.get("file", "unknown")
        lines.append(f":{rid} a np:Nanopublication ;")
        a = (f"[ dc:description {_ttl_str(r['text'])} ;"
             f" :subject {_ttl_str(r['subject'])} ; :predicate {_ttl_str(r['predicate'])} ;"
             f" :object {_ttl_str(r['object'])} ]")
        lines.append(f"  np:hasAssertion {a} ;")
        prov_parts = []
        for e in r.get("evidence", []):
            if e.get("char_span"):
                prov_parts.append(f'[ prov:hadQuote {_ttl_str(e["quote"][:300])} ; prov:page {e.get("page") or 0} ; prov:locator {_ttl_str(f"{e.get('seg_id')}:{e.get('char_span')}")} ]')
        if prov_parts:
            lines.append("  np:hasProvenance " + " , ".join(prov_parts) + " ;")
        lines.append(f"  np:hasPublicationInfo [ dc:source {_ttl_str(str(src))} ; dc:identifier \"sha256:{meta.get('doc_sha256', '')[:12]}\" ] .")
        lines.append("")
    return "\n".join(lines)


def cmd_commit(work: Path, args: argparse.Namespace) -> int:
    segments, meta, manifest, diag = _load(work)
    seg_index = {s["seg_id"]: s for s in segments}
    case_data = {}
    if args.case and Path(args.case).exists():
        try:
            case_data = json.loads(Path(args.case).read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            case_data = {"_parse_error": str(exc)}
    draft = json.loads(Path(args.draft).read_text(encoding="utf-8", errors="replace"))
    if isinstance(draft, dict):
        draft = draft.get("nanopublications") or draft.get("assertions") or draft.get("records") or []

    doc_sha = meta.get("doc_sha256", "")
    checked, unresolved = [], []
    for i, rec in enumerate(draft):
        c = npc.check_record(rec, seg_index, segments, doc_sha)
        c["assertion_id"] = f"np-{i + 1:03d}"
        if c["status"] == "unsupported":
            unresolved.append({"text": c["text"], "reason": (c["issues_hard"] or [{}])[0].get("fix") or "no verbatim support found",
                              "assertion_id": c["assertion_id"]})
        else:
            checked.append(c)

    dup_groups = npc.dedup_records(checked)
    dup_member: set[str] = set()
    for key, ids in dup_groups.items():
        for j in ids[1:]:
            checked[int(j)]["status"] = "needs_review"
            checked[int(j)]["issues_warn"].append({"check": "near_duplicate", "detail": f"same key as {checked[int(ids[0])]['assertion_id']}",
                                                   "fix": "merge or differentiate the two assertions"})
            dup_member.add(checked[int(j)]["assertion_id"])

    verified = [r for r in checked if r["status"] == "verified"]
    review = [r for r in checked if r["status"] == "needs_review"]
    conflict = [r for r in checked if r["status"] == "conflict"]
    ev_total = sum(len(r["evidence"]) for r in checked)
    # ok = locator resolved (char_span present) without a verbatim-failure note
    ev_ok = sum(1 for r in checked for e in r["evidence"] if e.get("char_span") and e.get("note") != "quote_not_verbatim_in_claimed_segment")
    nums_total = sum(len(npc._numbers_of(r["text"])) for r in checked)
    gran_warn = sum(1 for r in checked for w in r["issues_warn"] if w["check"].startswith(("granularity", "compound", "possible_compound", "verbose")))

    anomalies = list(diag.get("anomalies", []))
    for r in conflict + review:
        for h in r["issues_hard"]:
            anomalies.append({"category": f"record_{r['assertion_id']}", "check": h["check"], "detail": h.get("detail")})

    status = "completed" if checked and not review and not conflict else ("partial" if checked else "cannot_answer")
    reason = (f"{len(verified)}/{len(checked)} verified" +
              (f"; {len(review)} need fixes" if review else "") +
              (f"; {len(conflict)} conflicts" if conflict else "") +
              (f"; {len(unresolved)} unsupported" if unresolved else ""))

    payload: dict[str, Any] = {
        "case_id": case_data.get("case_id") or manifest.get("case_id") or "unknown",
        "status": status,
        "status_reason": reason,
        "source_metadata": {k: meta.get(k) for k in ("title", "authors", "year", "venue", "doi", "arxiv",
                                                     "version", "origin", "locator", "notes", "language")},
        "source_file": {"file": meta.get("file"), "sha256": meta.get("doc_sha256"), "backend": meta.get("extraction", {}).get("backend")},
        "nanopublications": checked,
        "unresolved_claims": unresolved,
        "verification": {
            "status": "clean" if not review and not conflict else "issues_pending",
            "checks": {
                "records_total": len(checked),
                "verified": len(verified), "needs_review": len(review), "conflict": len(conflict),
                "unsupported_unresolved": len(unresolved),
                "evidence_verbatim_rate": f"{ev_ok}/{ev_total}",
                "granularity_warnings": gran_warn,
                "near_duplicate_groups": len(dup_groups),
                "numeric_atoms_total": nums_total,
            },
            "method": ("np_check.py deterministic battery: quote-verbatim-at-locator, numeric-anchor sufficiency, "
                       "granularity (<=2 numeric atoms, no compound connectors), polarity/direction/hedge preservation, "
                       "controlled predicate vocabulary, dedup by (predicate,subject-head,object-head,first-number)"),
        },
        "anomalies_and_issues": anomalies,
        "uncertainty": ([f"{r['assertion_id']}: " + "; ".join(w["check"] for w in r["issues_warn"]) for r in checked if r["issues_warn"]]
                        + ([f"metadata gaps: " + ", ".join(n for n in meta.get("notes", []) if "not found" in n)] if any("not found" in n for n in meta.get("notes", [])) else [])),
        "limitations": ([f"{len(unresolved)} claims left unresolved (no verbatim support); see unresolved_claims"] if unresolved else [])
                       + ([f"{len(conflict)} assertion-evidence conflicts retained for human adjudication"] if conflict else []),
        "change_records": [{"step": "commit", "note": f"{len(checked)} records checked; {len(dup_groups)} dup groups; ids assigned np-001.."}],
    }
    req = extract_contract_fields(case_data)
    # semantic mapping: contract field name -> canonical payload key
    FIELD_HINTS: list[tuple[str, str]] = [
        ("assertion", "nanopublications"), ("claim", "nanopublications"), ("nanopub", "nanopublications"),
        ("source", "source_metadata"), ("metadata", "source_metadata"), ("citation", "source_metadata"),
        ("evidence_location", "nanopublications"), ("evidence", "verification"), ("quality", "verification"),
        ("verif", "verification"), ("check", "verification"),
        ("issue", "anomalies_and_issues"), ("problem", "anomalies_and_issues"), ("anomal", "anomalies_and_issues"),
        ("uncertain", "uncertainty"), ("confidence", "nanopublications"), ("identifier", "nanopublications"),
        ("status", "status"), ("reason", "status_reason"), ("limitation", "limitations"),
        ("change", "change_records"), ("record", "change_records"), ("unresolved", "unresolved_claims"),
    ]
    for f in req:
        if f in payload:
            continue
        fl = f.lower()
        mapped = next((target for hint, target in FIELD_HINTS if hint in fl and target in payload), None)
        if mapped:
            payload[f] = payload[mapped]
        else:
            payload[f] = None
            payload.setdefault("_contract_field_notes", []).append(f"{f}: no canonical mapping in commit; left null (fill per task.md)")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out)

    jsonl_path = Path(args.jsonl) if args.jsonl else out.with_name("nanopubs.jsonl")
    with jsonl_path.open("w", encoding="utf-8") as f:
        for r in checked:
            f.write(json.dumps({**r, "source": payload["source_metadata"], "example": False}, ensure_ascii=False) + "\n")
    ttl_path = Path(args.ttl) if args.ttl else out.with_name("nanopubs.ttl")
    ttl_path.write_text(_export_ttl(checked, meta), encoding="utf-8")

    print(json.dumps({
        "committed": str(out), "jsonl": str(jsonl_path), "ttl": str(ttl_path),
        "counts": payload["verification"]["checks"],
        "hard_issues_by_record": {r["assertion_id"]: [h["check"] for h in r["issues_hard"]] for r in checked if r["issues_hard"]},
        "first_warnings": {r["assertion_id"]: [w["check"] for w in r["issues_warn"][:3]] for r in checked[:40] if r["issues_warn"]},
        "next": "fix listed records in the draft file, then re-run commit; finish with `verify`",
    }, ensure_ascii=False, indent=1))
    return 0


def cmd_verify(work: Path, args: argparse.Namespace) -> int:
    segments, meta, manifest, diag = _load(work)
    seg_index = {s["seg_id"]: s for s in segments}
    result = json.loads(Path(args.result).read_text(encoding="utf-8", errors="replace"))
    case_data = {}
    if args.case and Path(args.case).exists():
        try:
            case_data = json.loads(Path(args.case).read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass
    records = result.get("nanopublications") or result.get("assertions") or []
    doc_sha = meta.get("doc_sha256", "")
    n_hard = n_ev = n_ev_ok = 0
    problems: dict[str, list[str]] = {}
    for rec in records:
        recheck = npc.check_record(rec, seg_index, segments, doc_sha)
        hs = [h["check"] for h in recheck["issues_hard"]]
        # hash/locators were already resolved at commit; only real check failures matter
        hs = [h for h in hs if h not in ("no_evidence",) or rec.get("status") != "unsupported"]
        if hs:
            n_hard += len(hs)
            problems[rec.get("assertion_id", "?")] = hs
        for e in rec.get("evidence", []):
            n_ev += 1
            if e.get("char_span") and e.get("note") != "quote_not_verbatim_in_claimed_segment":
                span, _m = npc.find_quote_span(e["quote"], seg_index[e["seg_id"]]["text"]) if e.get("seg_id") in seg_index else (None, "none")
                if span:
                    n_ev_ok += 1
    contract_issues = npc.check_result_contract(result, case_data)
    ok = n_hard == 0 and not contract_issues
    print(json.dumps({
        "verify": "PASS" if ok else "FAIL",
        "records": len(records),
        "evidence_locatable": f"{n_ev_ok}/{n_ev}",
        "record_failures": problems,
        "contract_issues": contract_issues,
        "exit_code": 0 if ok else 1,
    }, ensure_ascii=False, indent=1))
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("outline"); p.add_argument("work")
    p = sub.add_parser("seg"); p.add_argument("work"); p.add_argument("seg_id")
    p = sub.add_parser("find"); p.add_argument("work"); p.add_argument("quote"); p.add_argument("--max", type=int, default=5)
    p = sub.add_parser("batch"); p.add_argument("work")
    p.add_argument("--section"); p.add_argument("--page", type=int); p.add_argument("--skip", type=int, default=0)
    p.add_argument("--max", type=int, default=8)
    p = sub.add_parser("commit"); p.add_argument("work"); p.add_argument("--draft", required=True)
    p.add_argument("--case"); p.add_argument("--out", required=True); p.add_argument("--jsonl"); p.add_argument("--ttl")
    p = sub.add_parser("verify"); p.add_argument("work"); p.add_argument("--case"); p.add_argument("--result", required=True)
    args = ap.parse_args()
    work = Path(args.work)
    if not work.exists():
        print(json.dumps({"error": "work_dir_missing", "work": str(work),
                          "hint": "run np_ingest.py --out <work> first"}))
        return 1
    return {"outline": cmd_outline, "seg": cmd_seg, "find": cmd_find,
            "batch": cmd_batch, "commit": cmd_commit, "verify": cmd_verify}[args.cmd](work, args)


if __name__ == "__main__":
    raise SystemExit(main())
