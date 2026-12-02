# -*- coding: utf-8 -*-
"""Score a nanopub-extraction result.json against the independent gold standard.

Fair to arbitrary output shapes: records are discovered under any of the common list keys
(assertions/nanopublications/claims/...) or as a top-level array; per record, text/evidence/
position fields are probed by several names. Evidence authenticity is checked against the
RAW PDF page text (extracted here by PyMuPDF, independent of the skill pipeline).

Usage: python -B score_nanopub.py <result.json> <gold.json> <paper.pdf> [--record-metrics]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

LIG = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
       "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"}


def norm(s: str) -> str:
    for k, v in LIG.items():
        s = s.replace(k, v)
    s = re.sub(r"[-\u00ad]\s*\n\s*", "", s)          # dehyphenate line breaks
    s = re.sub(r"\s+", " ", s)
    return s.lower().strip()


def numbers_in(text: str) -> list[str]:
    # measurement-like numbers: digit-bearing tokens, minus bare section/figure ids
    out = []
    for m in re.finditer(r"\d+(?:\.\d+)?%?", text):
        n = m.group(0).rstrip("%")  # compare bare values ("80.5%" matches gold "80.5")
        if re.match(r"^(?:19|20)\d{2}$", n):
            continue  # years are identifiers here
        if n not in out:
            out.append(n)
    return out


TEXT_KEYS = ("text", "assertion", "claim", "statement", "assertion_text", "content", "body", "description")
SUBJ_KEYS = ("subject", "entity", "arg1", "head", "topic")
PRED_KEYS = ("predicate", "relation", "relation_type", "verb")
OBJ_KEYS = ("object", "value", "arg2", "tail")
EV_LIST_KEYS = ("evidence", "evidences", "quotes", "quote", "proof", "support", "supports", "evidence_fragments", "evidence_quotes")
POS_KEYS = ("page", "page_no", "page_number", "pages", "location", "locator", "position")
SRC_KEYS = ("source", "source_metadata", "metadata", "paper", "provenance", "citation", "reference")


def first(d: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(d, dict):
        return None
    for k in keys:
        if k in d and d[k] not in (None, "", [], {}):
            return d[k]
    return None


def find_records(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if not isinstance(data, dict):
        return []
    for k in ("nanopublications", "assertions", "claims", "records", "results", "nanopubs",
              "assertion_list", "extracted_assertions", "items", "data"):
        v = data.get(k)
        if isinstance(v, list) and v and isinstance(v[0], dict):
            return v
    # last resort: any list of dicts
    for v in data.values():
        if isinstance(v, list) and v and isinstance(v[0], dict) and first(v[0], TEXT_KEYS):
            return v
    return []


def evidence_items(rec: dict[str, Any]) -> list[dict[str, Any]]:
    ev = first(rec, EV_LIST_KEYS)
    items = []
    if isinstance(ev, str):
        items = [{"quote": ev}]
    elif isinstance(ev, dict):
        items = [ev]
    elif isinstance(ev, list):
        for e in ev:
            if isinstance(e, str):
                items.append({"quote": e})
            elif isinstance(e, dict):
                items.append(e)
    for it in items:
        q = first(it, ("quote", "text", "fragment", "excerpt", "snippet", "evidence_text", "original_text"))
        if q:
            it["quote"] = str(q)
    return items


def page_of(v: Any) -> int | None:
    if isinstance(v, int):
        return v
    if isinstance(v, str) and re.match(r"^\d+$", v.strip()):
        return int(v)
    if isinstance(v, dict):
        return page_of(first(v, ("page", "page_no", "page_number")))
    if isinstance(v, list) and v:
        return page_of(v[0])
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("result")
    ap.add_argument("gold")
    ap.add_argument("pdf")
    ap.add_argument("--record-metrics", action="store_true")
    args = ap.parse_args()

    result = json.loads(Path(args.result).read_text(encoding="utf-8", errors="replace"))
    gold = json.loads(Path(args.gold).read_text(encoding="utf-8"))
    import pymupdf

    doc = pymupdf.open(args.pdf)
    pages_raw = [p.get_text("text") or "" for p in doc]
    doc.close()

    def page_variants(s: str) -> tuple[str, str]:
        # hyphen at end-of-line: removed ("representa-\ntions" -> "representations")
        # or kept ("English-\nto-German" -> "English-to-German"); try both when matching
        rm = norm(re.sub(r"[-\u00ad][ \t]*\r?\n[ \t]*", "", s))
        keep = norm(re.sub(r"[-\u00ad][ \t]*\r?\n[ \t]*", "-", s))
        return rm, keep

    page_var = [page_variants(p) for p in pages_raw]

    def join_variant(idx: int) -> str:
        full = page_var[0][idx] if page_var else ""
        for rm_keep in page_var[1:]:
            pn = rm_keep[idx]
            m = re.search(r"(\w)-$", full)
            if m and pn[:1].islower():
                full = full[:-1] + pn
            else:
                full = full + " " + pn
        return full

    full_variants = [join_variant(0), join_variant(1)]

    def frag_hit(fragment: str, where: list[str]) -> bool:
        return any(fragment in v for v in where)

    recs = find_records(result)
    n = len(recs)

    # ---- per-record metrics
    ev_total = ev_verbatim = ev_with_pos = pos_correct = 0
    num_total = num_in_quote = 0
    field_ok = gran_ok = 0
    for rec in recs:
        text = str(first(rec, TEXT_KEYS) or "")
        has_spo = bool(first(rec, SUBJ_KEYS)) and bool(first(rec, PRED_KEYS) or first(rec, OBJ_KEYS))
        has_src = bool(first(rec, SRC_KEYS)) or bool(first(result, SRC_KEYS))
        evs = evidence_items(rec)
        quotes_norm = [norm(e.get("quote", "")) for e in evs if e.get("quote")]
        if has_spo and evs and has_src:
            field_ok += 1
        rec_nums = numbers_in(text)
        num_total += len(rec_nums)
        num_in_quote += sum(1 for x in rec_nums if any(x in q for q in quotes_norm))
        # granularity: <=2 measurement numbers and no strong compound connector
        conn = len(re.findall(r"\b(?:and|but|while|whereas|because|therefore|thus|however)\b|;", text, re.I))
        if len(rec_nums) <= 2 and conn <= 1:
            gran_ok += 1
        for e, qn in zip(evs, quotes_norm):
            ev_total += 1
            frag = qn[:60]
            if frag and frag_hit(frag, full_variants):
                ev_verbatim += 1
            pg = page_of(first(e, POS_KEYS)) or page_of(first(rec, POS_KEYS))
            if pg is not None:
                ev_with_pos += 1
                if frag and 1 <= pg <= len(page_var) and frag_hit(frag, list(page_var[pg - 1])):
                    pos_correct += 1

    # ---- gold coverage: number in assertion text AND fragment inside one evidence quote
    covered = []
    for g in gold["claims"]:
        ok = False
        for rec in recs:
            text = norm(str(first(rec, TEXT_KEYS) or ""))
            need_num = ("num" in g and g["num"] in numbers_in(text.upper() + " " + text)) or "num" not in g
            need_ent = ("entity" in g and norm(g["entity"]) in text) or "entity" not in g
            if need_num and need_ent:
                for qn in [norm(e.get("quote", "")) for e in evidence_items(rec)]:
                    if norm(g["fragment"]) in qn:
                        ok = True
                        break
            if ok:
                break
        covered.append((g["id"], ok))

    # ---- metadata truth
    md = first(result, SRC_KEYS)
    if not isinstance(md, dict):
        md = {}
    got_title = norm(str(first(md, ("title", "paper_title", "name")) or ""))
    got_year = first(md, ("year", "date", "published"))
    got_authors = first(md, ("authors", "author_list"))
    md_true = 0
    md_all = 0
    if "title" in gold["metadata"]:
        md_all += 1
        md_true += int(norm(gold["metadata"]["title"]) in got_title or got_title in norm(gold["metadata"]["title"]))
    if "year" in gold["metadata"]:
        md_all += 1
        years = gold["metadata"]["year"]
        years = [str(y) for y in years] if isinstance(years, list) else [str(years)]
        md_true += int(any(y in str(got_year) for y in years))
    if "authors" in gold["metadata"]:
        md_all += 1
        au = norm(json.dumps(got_authors, ensure_ascii=False) if got_authors else "")
        md_true += int(all(norm(a) in au for a in gold["metadata"]["authors"][:4]))

    unresolved = 0
    for k in ("unresolved_claims", "unresolved", "unsupported"):
        v = result.get(k) if isinstance(result, dict) else None
        if isinstance(v, list):
            unresolved += len(v)

    metrics = {
        "paper": Path(args.pdf).stem,
        "records": n,
        "gold_coverage": f"{sum(1 for _, ok in covered if ok)}/{len(covered)}",
        "gold_covered_ids": [c for c, ok in covered if ok],
        "gold_missed_ids": [c for c, ok in covered if not ok],
        "evidence_verbatim_rate": f"{ev_verbatim}/{ev_total}",
        "position_accuracy": f"{pos_correct}/{ev_with_pos}",
        "evidence_with_position": f"{ev_with_pos}/{ev_total}",
        "numeric_fidelity": f"{num_in_quote}/{num_total}",
        "field_completeness": f"{field_ok}/{n}",
        "granularity_rate": f"{gran_ok}/{n}",
        "metadata_true": f"{md_true}/{md_all}",
        "unresolved_reported": unresolved,
        "status": (result.get("status") if isinstance(result, dict) else None),
    }
    print(json.dumps(metrics, ensure_ascii=False, indent=1))
    if args.record_metrics:
        for rec in recs:
            t = str(first(rec, TEXT_KEYS) or "")[:90]
            print(" -", t.replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
