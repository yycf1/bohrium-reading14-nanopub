"""Deterministic nanopub checks: granularity criteria, minimal-evidence sufficiency,
verbatim evidence-at-locator verification, conflict detection, dedup and contract validation.

Every check returns machine-readable issues so the calling agent can fix records one by one.
Nothing here calls a model; identical inputs give identical verdicts.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from atoms import EN_HEDGE_RE, extract_atoms
from textnorm import expand_ligatures, normalize_whitespace

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ------------------------------------------------------------------ controlled predicate vocabulary
# name -> {label, map_from (surface-verb patterns)}. Direction is always subject -> object.
PREDICATES: dict[str, dict[str, Any]] = {
    "reports-value":    {"label": "A has value V (metric/dataset)", "map_from": [r"\b(reports?|achiev\w+|reach\w*|obtain\w*|yield\w*|attain\w*|scores?|is|was|of)\b"]},
    "proposes":         {"label": "paper/authors propose A", "map_from": [r"\b(propose|present|introduce|put forward|develop)\b"]},
    "uses-method":      {"label": "A uses method/component B", "map_from": [r"\b(uses?|uses|employ\w*|appl\w+|adopts?|based on|consists? of|comprises?|incorporat\w+|integrat\w+)\b"]},
    "outperforms":      {"label": "A outperforms baseline B", "map_from": [r"\b(outperform\w*|surpass\w*|beats?|exceeds?|better than|superior to|preferable to)\b"]},
    "improves":         {"label": "A improves over B / by amount", "map_from": [r"\b(improv\w+|enhanc\w+|boosts?|increas\w+|rais\w+|gains?)\b"]},
    "reduces":          {"label": "A reduces B", "map_from": [r"\b(reduc\w+|decreas\w+|lowers?|drops?|diminish\w+|attenuat\w+|shrink\w*)\b"]},
    "causes":           {"label": "A causes B", "map_from": [r"\b(caus\w+|leads? to|results? in|driv\w+|induc\w+|triggers?)\b"]},
    "correlates-with":  {"label": "A correlates with B", "map_from": [r"\b(correlat\w+|associat\w+ with|co-occurs? with|linked to)\b"]},
    "has-property":     {"label": "A has property B", "map_from": [r"\b(has|have|exhibits?|shows?|possess\w*|characteriz\w+ by|is|are)\b"]},
    "evaluated-on":     {"label": "A evaluated on dataset/benchmark B", "map_from": [r"\b(evaluat\w+ on|test\w* on|benchmark\w* on|applied to|validat\w+ on)\b"]},
    "uses-dataset":     {"label": "A uses dataset B", "map_from": [r"\b(train\w* on|uses? dataset|built from|derived from)\b"]},
    "consists-of":      {"label": "A consists of parts B", "map_from": [r"\b(consists? of|comprises?|contains?|includes?|composed of)\b"]},
    "requires":         {"label": "A requires B", "map_from": [r"\b(requires?|needs?|depends? on|necessitat\w+)\b"]},
    "limits":           {"label": "A limits / is limited by B (limitation)", "map_from": [r"\b(limits?|limitation|constrain\w+|restricted to|fails? (?:to|on|when)|does not (?:work|apply)|cannot)\b"]},
    "assumes":          {"label": "A assumes B", "map_from": [r"\b(assum\w+|presuppos\w+|hypoth\w+)\b"]},
    "contrasts-with":   {"label": "A contrasts with / unlike B", "map_from": [r"\b(contrast\w* with|unlike|differ\w+ from|as opposed to|whereas)\b"]},
    "extends":          {"label": "A extends prior work B", "map_from": [r"\b(extends?|builds? on|generaliz\w+|expand\w+ upon)\b"]},
    "applies-to":       {"label": "A applies to domain/case B", "map_from": [r"\b(applies? to|valid for|used in|suitable for|applicable to)\b"]},
}

INCREASE_RE = re.compile(r"\b(increase\w*|improv\w+|higher|faster|larger|greater|more|better|enhanc\w+|rais\w+|gain\w*|up|superior)\b", re.I)
DECREASE_RE = re.compile(r"\b(decreas\w+|reduc\w+|lower\w*|slower|smaller|less|fewer|worse|drop\w*|diminish\w+|attenuat\w+)\b", re.I)
# claim-level connectors (always compound) vs ambiguous ones (compound only if a verb follows
# within 6 tokens -- "relies entirely on attention AND draws..." joins two claims, while
# "between input and output" merely coordinates nouns)
ALWAYS_CONN_RE = re.compile(
    r"(?:\b(?:because|therefore|thus|however|moreover|furthermore|in addition|leading to|so that)\b|;)", re.I)
AMBIG_CONN_RE = re.compile(r"\b(?:and|but|while|whereas)\b", re.I)
VERB_AFTER_RE = re.compile(
    r"\b(?:is|are|was|were|be|been|being|has|have|had|can|could|may|might|will|would|shall|should|must|"
    r"us\w+|used|using|employ\w*|achiev\w+|reach\w*|propos\w+|present\w*|show\w*|report\w*|reli\w+|requir\w+|"
    r"improv\w+|reduc\w+|allow\w*|produc\w+|consist\w*|includ\w+|obtain\w+|appl\w+|train\w*|establish\w+|"
    r"generaliz\w+|preclud\w+|eschew\w+|dispens\w+|comput\w+|divid\w+|perform\w+|prevent\w+|ensur\w+|"
    r"outperform\w*|surpass\w*|correlat\w+|caus\w+|leads?|results? in|driv\w+|exhibit\w*|possess\w*|"
    r"evaluat\w+|validat\w+|assum\w+|contrast\w*|differ\w+|extend\w*|suitable|applicable|superior)\b", re.I)


def _connector_counts(text: str) -> tuple[int, int, int]:
    """Return (always_connectors, new_subject_clauses, serial_verbs).
    always connector = because/therefore/thus/however/... or ';' (claim-level by wording).
    new-subject clause = and/but/while/whereas followed by a noun phrase then a verb
    ("achieves 28.4 BLEU and the baseline uses recurrence" -> two assertions).
    serial verb = and/but immediately followed by a verb with the SAME subject
    ("computes ..., divides ..., and applies a softmax" -> one procedure, advisory only)."""
    always = len(ALWAYS_CONN_RE.findall(text)) + text.count(";")
    newsubj = 0
    serial = 0
    for m in AMBIG_CONN_RE.finditer(text):
        window = text[m.end(): m.end() + 80]
        vm = VERB_AFTER_RE.search(window)
        if not vm:
            continue  # noun coordination ("between input and output")
        pre_tokens = window[: vm.start()].split()
        if len(pre_tokens) <= 1:
            serial += 1
        elif len(pre_tokens) <= 3:
            newsubj += 1  # short noun phrase then verb -> a new clause ("and the baseline uses")
        # else: the nearest verb is far away -> the connector only coordinates nouns
    return always, newsubj, serial


CONNECTOR_FIRST_RE = re.compile(
    r"(?:\b(?:and|but|while|whereas|because|therefore|thus|however|moreover|furthermore|in addition|leading to|so that)\b|;)", re.I)
STOP_HEAD = {"the", "a", "an", "of", "in", "on", "for", "to", "with", "by", "via", "using", "is", "are", "was", "were"}


def norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", expand_ligatures(text or "").lower()).strip()


def head_noun(phrase: str) -> str:
    toks = [t for t in norm_key(phrase).split() if t not in STOP_HEAD]
    return " ".join(toks[-2:]) if toks else norm_key(phrase)


# ------------------------------------------------------------------ evidence location

def _token_flex_pattern(quote: str) -> re.Pattern[str]:
    toks = [re.escape(t) for t in re.split(r"\s+", normalize_whitespace(expand_ligatures(quote))) if t]
    # tolerate hyphenation and soft line breaks inside the quote
    joined = r"[\s\-]+".join(toks)
    return re.compile(joined, re.I)


def find_quote_span(quote: str, seg_text: str) -> tuple[tuple[int, int] | None, str]:
    """Locate quote inside segment text. Returns (char_span_into_seg_text, method).
    Methods: exact > whitespace-flex > none."""
    q = normalize_whitespace(expand_ligatures(quote))
    t = normalize_whitespace(expand_ligatures(seg_text))
    if not q:
        return None, "empty"
    i = t.find(q)
    if i >= 0:
        return (i, i + len(q)), "exact"
    m = _token_flex_pattern(q).search(t)
    if m:
        return (m.start(), m.end()), "whitespace_flex"
    return None, "none"


def resolve_evidence(evidence: list[dict[str, Any]], seg_index: dict[str, dict[str, Any]],
                     segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For each evidence item resolve a verbatim locator. Never edits the quote: on mismatch the
    item is marked failed and we report where the quote actually lives (if anywhere)."""
    out = []
    for item in evidence or []:
        quote = normalize_whitespace(str(item.get("quote", "")))
        rec = {"quote": quote, "seg_id": item.get("seg_id"), "char_span": item.get("char_span"),
               "kind": item.get("kind", "direct"), "_res": "failed", "_method": None,
               "page": None, "bbox": None, "section": None, "note": None}
        seg = seg_index.get(str(item.get("seg_id")))
        if seg is not None:
            span, method = find_quote_span(quote, seg["text"])
            if span:
                pages = sorted({sp.get("page") for sp in seg.get("source_spans", [])
                                if isinstance(sp, dict) and isinstance(sp.get("page"), int)})
                notes = []
                if len(pages) > 1:
                    notes.append(f"stitched_segment: quote may sit on any of pages {pages}")
                if item.get("note"):
                    notes.append(str(item["note"]))
                rec.update(_res="ok", _method=method, page=pages[0] if pages else None,
                           pages=pages or None, bbox=seg.get("source_spans", [{}])[0].get("bbox") if seg.get("source_spans") else None,
                           section=seg.get("section"), char_span=[span[0], span[1]],
                           seg_kind=seg.get("kind"), text_source=seg.get("text_source"),
                           note="; ".join(notes) or None)
                if seg.get("kind") in ("table_header", "table_row") or str(seg.get("seg_id", "")).startswith(("TBL", "IMGT")):
                    rec["kind"] = item.get("kind") if item.get("kind") != "direct" else "table"
                if seg.get("text_source") not in (None, "native", "text_file", "json_input") and "ocr" not in str(seg.get("text_source")):
                    rec["note"] = f"text_source={seg.get('text_source')}"
            else:
                rec["note"] = "quote_not_verbatim_in_claimed_segment"
        if rec["_res"] != "ok":
            # global locate to help the agent fix the seg_id
            for s in segments:
                span, method = find_quote_span(quote, s["text"])
                if span:
                    rec.update(_res="wrong_segment", _method=method, actually_in_seg=s["seg_id"],
                               page=_page_of(s), note=f"quote found in {s['seg_id']} instead")
                    break
        out.append(rec)
    return out


def _page_of(seg: dict[str, Any]) -> int | None:
    for span in seg.get("source_spans", []):
        if isinstance(span, dict) and isinstance(span.get("page"), int):
            return span["page"]
    return None


# ------------------------------------------------------------------ record-level checks

def _numbers_of(text: str) -> list[str]:
    a = extract_atoms(text)
    vals = list(a.get("sci_numbers", [])) + list(a.get("numbers", [])) + [m for m in a.get("stats", [])]
    # pull bare numeric values out of stats like "p < 0.001"
    out: list[str] = []
    for v in vals:
        for n in re.findall(r"\d+(?:\.\d+)?", str(v)):
            if n not in out:
                out.append(n)
    # years inside dataset/venue names (WMT 2014, ImageNet 2012) are identifiers, not measurements
    ident_years = set(re.findall(r"[A-Z][A-Za-z+*.-]*\s+((?:19|20)\d{2})", text))
    # digits glued to a word are model/asset names, not measurements: MetNet-2, GPT-4, P100, SQuAD v1.1
    glued = set(re.findall(r"[A-Za-z][\w&.-]*?-?(\d+(?:\.\d+)?)(?![\d])", text))
    drop = ident_years | glued
    return [n for n in out if n not in drop]


def _num_present(num: str, target: str) -> bool:
    t = expand_ligatures(target.lower())
    return re.search(rf"(?<![0-9.]){re.escape(num)}(?![0-9])", t) is not None


def check_record(rec: dict[str, Any], seg_index: dict[str, dict[str, Any]],
                 segments: list[dict[str, Any]], doc_sha: str = "") -> dict[str, Any]:
    """Run the full judgement battery on one draft record. Returns resolved record with issues."""
    hard: list[dict[str, Any]] = []
    warn: list[dict[str, Any]] = []
    text = normalize_whitespace(str(rec.get("text", "")))
    subject = str(rec.get("subject") or "")
    obj = str(rec.get("object") or "")
    predicate = str(rec.get("predicate") or "")
    evidence_in = rec.get("evidence") or []
    claim_type = str(rec.get("claim_type") or "result")
    ev_kind = str(rec.get("evidence_kind") or "direct")

    # field presence (hard)
    for fname, val in (("text", text), ("subject", subject), ("predicate", predicate), ("object", obj)):
        if not val or not val.strip():
            hard.append({"check": "field_missing", "field": fname,
                         "fix": f"fill '{fname}'; never leave required fields empty or fabricated"})

    # predicate vocabulary (warn + suggestion)
    if predicate and predicate not in PREDICATES:
        sugg = None
        pl = predicate.lower()
        for name, spec in PREDICATES.items():
            for pat in spec["map_from"]:
                if re.search(pat, pl) or name.replace("-", " ") in pl:
                    sugg = name
                    break
            if sugg:
                break
        warn.append({"check": "predicate_off_vocab", "predicate": predicate,
                     "suggestion": sugg or "see references/predicates.md",
                     "fix": "use a controlled-vocabulary predicate"})

    # granularity
    nums = _numbers_of(text)
    if len(nums) > 2:
        hard.append({"check": "granularity_must_split", "detail": f"{len(nums)} numeric atoms ({', '.join(nums[:5])})",
                     "fix": "split into one assertion per quantified fact; keep shared context in conditions"})
    elif len(nums) == 2:
        warn.append({"check": "granularity_two_numbers", "detail": ", ".join(nums),
                     "fix": "split unless the two numbers form one composite value"})
    n_always, n_newsubj, n_serial = _connector_counts(text)
    n_clause = n_always + n_newsubj
    if n_clause >= 2 or ";" in text or n_newsubj >= 1:
        hard.append({"check": "compound_claim",
                     "detail": f"{n_always} subordinate + {n_newsubj} new-subject connectors",
                     "fix": "split: one assertion per subject-verb pair; shared scope goes to conditions"})
    elif n_always == 1 or n_serial >= 1:
        warn.append({"check": "possible_compound_claim",
                     "detail": f"{n_always} subordinate, {n_serial} serial-verb connector(s)",
                     "fix": "subordinate reason / same-subject step list is usually one claim; split only if separately judgeable"})
    wc = len(re.findall(r"[A-Za-z0-9]+", text))
    if wc > 45:
        warn.append({"check": "verbose_claim", "detail": f"{wc} words", "fix": "move scope/context into conditions"})

    # evidence resolution (hard on failure)
    resolved = resolve_evidence(evidence_in, seg_index, segments)
    ok_ev = [e for e in resolved if e["_res"] == "ok"]
    for e in resolved:
        if e["_res"] == "failed":
            hard.append({"check": "evidence_not_found", "quote": e["quote"][:80],
                         "fix": "copy the sentence verbatim from `np_io.py seg` output, or mark status=unsupported"})
        elif e["_res"] == "wrong_segment":
            hard.append({"check": "evidence_wrong_segment", "quote": e["quote"][:80], "actually_in": e.get("actually_in_seg"),
                         "fix": f"set seg_id={e.get('actually_in_seg')}"})
    if not evidence_in:
        hard.append({"check": "no_evidence", "fix": "bind a minimal verbatim quote, or move claim to unresolved with status=unsupported"})

    quotes_text = " ".join(e["quote"] for e in ok_ev)

    # numeric sufficiency (hard unless honestly indirect)
    missing = [n for n in nums if not _num_present(n, quotes_text)]
    if missing and ok_ev:
        if ev_kind == "indirect" and rec.get("confidence_basis"):
            warn.append({"check": "numeric_anchor_indirect", "detail": ", ".join(missing),
                         "fix": "indirect claim must keep evidence_kind=indirect and a derivation basis"})
        else:
            hard.append({"check": "numeric_anchor_missing", "detail": ", ".join(missing),
                         "fix": "quote must contain every number in the assertion, or trim the number from the assertion"})

    # subject/object anchoring (warn)
    for fname, phrase in (("subject", subject), ("object", obj)):
        hn = head_noun(phrase)
        if hn and ok_ev and hn not in quotes_text.lower() and hn.split()[0] not in quotes_text.lower():
            warn.append({"check": "anchor_missing", "field": fname, "head": hn,
                         "fix": "keep the original term from the quote in subject/object"})

    # hedge / polarity preservation (hard when polarity flips, warn when hedge lost)
    a_at = extract_atoms(text)
    q_at = extract_atoms(quotes_text)
    if claim_type == "result":
        if a_at["negations"] and not q_at["negations"]:
            hard.append({"check": "polarity_conflict", "detail": f"assertion negates ({a_at['negations']}) but quote does not",
                         "fix": "align negation with the source, or fix the quote"})
        elif q_at["negations"] and not a_at["negations"]:
            hard.append({"check": "polarity_conflict", "detail": f"quote negates ({q_at['negations']}) but assertion does not",
                         "fix": "carry the negation into the assertion text"})
        a_up, a_dn = bool(INCREASE_RE.search(text)), bool(DECREASE_RE.search(text))
        q_up, q_dn = bool(INCREASE_RE.search(quotes_text)), bool(DECREASE_RE.search(quotes_text))
        if (a_up and not a_dn) and (q_dn and not q_up):
            hard.append({"check": "direction_conflict", "detail": "assertion says increase, quote says decrease", "fix": "check the original"})
        elif (a_dn and not a_up) and (q_up and not q_dn):
            hard.append({"check": "direction_conflict", "detail": "assertion says decrease, quote says increase", "fix": "check the original"})
        lost = [h for h in q_at["hedges"] if h not in a_at["hedges"]]
        if lost:
            warn.append({"check": "hedge_lost", "detail": ", ".join(lost),
                         "fix": "keep the source's hedging (may/suggest/approximately) or put it in conditions"})
        gained = [c for c in a_at["strong_certs"] if c not in q_at["strong_certs"]]
        if gained:
            hard.append({"check": "certainty_overreach", "detail": ", ".join(gained),
                         "fix": "do not strengthen may/suggest into proves/guarantees"})

    # minimality (warn)
    if quotes_text:
        if len(quotes_text) > 700:
            warn.append({"check": "evidence_not_minimal", "detail": f"{len(quotes_text)} chars total",
                         "fix": "trim to the sentence(s) containing the anchors"})
        n_sent = len([s for s in re.split(r"(?<=[.!?])\s+", quotes_text) if s.strip()])
        if n_sent > 2:
            first = re.split(r"(?<=[.!?])\s+", quotes_text)[0]
            if all(_num_present(n, first) for n in nums) and nums:
                warn.append({"check": "evidence_not_minimal", "detail": f"{n_sent} sentences quoted",
                             "fix": "first sentence already carries all anchors"})

    # composite evidence bookkeeping
    kinds = {e.get("kind", "direct") for e in ok_ev}
    seg_kinds = {str(e.get("seg_kind") or "") for e in ok_ev}
    if len(ok_ev) >= 2 or kinds & {"table", "composite-part"} or any(k.startswith(("TBL", "IMGT", "table")) for k in seg_kinds):
        if ev_kind not in ("composite", "indirect"):
            warn.append({"check": "evidence_kind_should_be_composite",
                         "fix": "multi-part or table evidence -> evidence_kind=composite; derived -> indirect"})
    if any(k.startswith("IMGT") for k in seg_kinds) or any("IMGT" in str(e.get("seg_id")) for e in ok_ev):
        warn.append({"check": "table_is_image", "fix": "image tables have no text layer; do not invent cell values; mark needs_vision"})

    # forced status: only a claim with NO evidence bound at all is unsupported; a quote that
    # exists but points at the wrong segment is fixable -> needs_review
    if not evidence_in:
        status = "unsupported"
    elif any(h["check"] in ("direction_conflict", "polarity_conflict") for h in hard):
        status = "conflict"
    elif any(h["check"].startswith("evidence_") or h["check"] == "no_evidence" for h in hard):
        status = "needs_review"
    elif hard:
        status = "needs_review"
    else:
        status = "verified"
    if rec.get("status") == "unsupported":
        status = "unsupported"

    norm_text = norm_key(text)
    primary = ok_ev[0] if ok_ev else None
    loc_key = f"{primary['seg_id']}:{primary['char_span'][0]}" if primary else "none"
    ahash = hashlib.sha256(f"{doc_sha}|{norm_text}|{loc_key}".encode("utf-8")).hexdigest()[:16]
    dedup_key = "|".join([predicate, head_noun(subject), head_noun(obj), nums[0] if nums else ""])

    confidence = rec.get("confidence") or {}
    if not isinstance(confidence, dict):
        confidence = {"level": str(confidence)}
    if not ok_ev:
        confidence = {"level": "low", "basis": "no verbatim evidence bound"}
    elif hard:
        confidence = {"level": "low", "basis": confidence.get("basis") or "; ".join(h["check"] for h in hard)}
    elif not confidence.get("level"):
        confidence = {"level": "high" if ev_kind == "direct" and not warn else "medium",
                      "basis": "verbatim quote verified at locator by script"}

    return {
        "text": text, "subject": subject, "predicate": predicate, "object": obj,
        "claim_type": claim_type, "conditions": rec.get("conditions") or [],
        "evidence": [{k: v for k, v in e.items() if not k.startswith("_")} for e in resolved],
        "evidence_kind": ev_kind, "status": status, "issues_hard": hard, "issues_warn": warn,
        "assertion_hash": ahash, "dedup_key": dedup_key,
        "confidence": confidence,
        "notes": rec.get("notes"),
    }


# ------------------------------------------------------------------ collection-level

def dedup_records(checked: list[dict[str, Any]]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for i, r in enumerate(checked):
        if r["status"] == "unsupported":
            continue
        groups.setdefault(r["dedup_key"], []).append(str(i))
    return {k: v for k, v in groups.items() if len(v) > 1}


def check_result_contract(payload: dict[str, Any], case_data: dict[str, Any] | None) -> list[str]:
    issues = []
    if not isinstance(case_data, dict):
        return issues
    req: list[str] = []
    oc = case_data.get("output_contract")
    if isinstance(oc, list):
        req = [str(x) for x in oc if isinstance(x, str)]
    elif isinstance(oc, dict) and isinstance(oc.get("required"), list):
        req = [str(x) for x in oc["required"]]
    for f in req:
        if f not in payload or payload.get(f) in (None,):
            issues.append(f"contract field missing/null: {f}")
    if payload.get("case_id") != (case_data.get("case_id") or payload.get("case_id")):
        issues.append("case_id mismatch with case.json")
    return issues


def load_work(work_dir: str | Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    work = Path(work_dir)
    segments = json.loads((work / "segments.json").read_text(encoding="utf-8"))
    seg_index = {s["seg_id"]: s for s in segments}
    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    return seg_index, segments, meta
