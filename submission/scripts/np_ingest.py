"""Nanopub ingestion: read case/task/material (PDF/MD/TXT/JSON/DOCX), extract stitched segments
with locators, mine source metadata (title/authors/year/venue/DOI/arXiv, honest nulls), score
claim-candidate segments, and write an early contract-shaped skeleton result.json.

Determinism: same input file + same page spec -> byte-identical segments.json (sha256 recorded).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from atoms import extract_atoms
from pdf_extract import extract_pdf
from textnorm import detect_language_profile, normalize_whitespace, split_sentences

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
ARXIV_RE = re.compile(r"arXiv[:\s]*(\d{4}\.\d{4,5})(v\d+)?", re.I)
ARXIV_DATE_RE = re.compile(r"arXiv:\d{4}\.\d{4,5}v\d+\s*\[[\w.\-]+\]\s*(\d{1,2}\s+\w{3}\s+(\d{4}))", re.I)
YEAR_RE = re.compile(r"\b(19[89]\d|20[0-4]\d)\b")
VENUE_RE = re.compile(
    r"(Proceedings of [A-Z][^.,;\n]{5,120}|In\s+[A-Z][^.,;\n]{5,120}|"
    r"(?:Advances in|Proceedings of) Neural Information Processing Systems|"
    r"Nature Communications|Nature Methods|Scientific Reports|PLOS [A-Z]\w+|"
    r"IEEE Transactions on [A-Z][^.,;\n]{3,80}|ACM Computing Surveys|arXiv preprint)",
    re.I,
)
CLAIM_SIGNALS = [
    (3, re.compile(r"\b(?:we|our)\s+(?:propose|present|introduce|show|report|demonstrate|find|observe|evaluate|train|achieve|compare)\b", re.I)),
    (3, re.compile(r"\b(?:state-of-the-art|SOTA|outperform\w*|surpass\w*|superior to|best)\b", re.I)),
    (2, re.compile(r"\b(?:achiev\w+|reach\w*|obtain\w*|yield\w*|attain\w*|improv\w+| reduc\w+|increas\w+|decreas\w+)\b", re.I)),
    (2, re.compile(r"\b(?:higher|lower|faster|slower|larger|smaller|better|worse|more|fewer)\s+than\b", re.I)),
    (2, re.compile(r"\b(?:significant\w*|significant improvement|statistically)\b", re.I)),
    (1, re.compile(r"\b(?:suggest\w*|indicat\w*|impl\w+|conclude|in summary|in conclusion|overall)\b", re.I)),
    (1, re.compile(r"\bproves?\b|\bdemonstrat\w+\s+that\b", re.I)),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_contract_fields(case_data: dict[str, Any] | None) -> list[str]:
    if not isinstance(case_data, dict):
        return []
    oc = case_data.get("output_contract")
    if isinstance(oc, list):
        return [str(x) for x in oc if isinstance(x, str)]
    if isinstance(oc, dict):
        if isinstance(oc.get("required"), list):
            return [str(x) for x in oc["required"]]
        if isinstance(oc.get("required_fields"), list):
            return [str(x) for x in oc["required_fields"]]
        if isinstance(oc.get("properties"), dict):
            return list(oc["properties"].keys())
        return [k for k in oc.keys() if k not in ("type", "title", "description", "additionalProperties")]
    return []


# ---------------------------------------------------------------- text/md/json/docx inputs

def _extract_text_or_md(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
    segments: list[dict[str, Any]] = []
    section = "Document"
    idx = 0
    buf: list[str] = []

    def flush() -> None:
        nonlocal idx, section, buf
        if not buf:
            return
        blk = normalize_whitespace("\n".join(buf))
        buf = []
        if not blk:
            return
        m = re.match(r"^(#{1,6})\s+(.+)$", blk)
        idx += 1
        if m:
            section = normalize_whitespace(m.group(2))[:100]
            segments.append({"seg_id": f"H{idx:03d}", "kind": "heading", "section": section,
                             "raw_text": blk, "text": section,
                             "source_spans": [{"line_start": idx}], "text_source": "text_file",
                             "stitched": False})
        else:
            segments.append({"seg_id": f"P{idx:03d}", "kind": "paragraph", "section": section,
                             "raw_text": blk, "text": blk,
                             "source_spans": [{"line_start": idx}], "text_source": "text_file",
                             "stitched": False})

    for line in text.splitlines():
        if not line.strip():
            flush()
        else:
            buf.append(line)
    flush()
    return {"backend": "text_md", "status": "ok", "page_count": 0, "pages_processed": [],
            "segments": segments, "anomalies": []}


def _extract_json_paragraphs(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    items = data if isinstance(data, list) else []
    if isinstance(data, dict):
        for key in ("paragraphs", "segments", "blocks", "sections", "items", "body", "assertions"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    segments: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if isinstance(item, str):
            seg_id, txt, kind, loc = f"P{idx:03d}", item, "paragraph", {"index": idx}
        elif isinstance(item, dict):
            seg_id = str(item.get("paragraph_id") or item.get("seg_id") or item.get("id") or f"P{idx:03d}")
            txt = str(item.get("text") or item.get("content") or item.get("source_text") or "")
            kind = str(item.get("kind") or item.get("type") or "paragraph")
            loc = {k: item[k] for k in ("page", "paragraph_id", "id", "section", "bbox") if k in item} or {"index": idx}
        else:
            continue
        clean = normalize_whitespace(txt)
        if not clean:
            continue
        segments.append({"seg_id": seg_id, "kind": kind, "section": str((item.get("section") if isinstance(item, dict) else None) or "Document"),
                         "raw_text": txt, "text": clean, "source_spans": [loc],
                         "text_source": "json_input", "stitched": False})
    return {"backend": "json", "status": "ok", "page_count": 0, "pages_processed": [],
            "segments": segments, "anomalies": []}


def _extract_docx(path: Path) -> dict[str, Any]:
    texts: list[tuple[str, str]] = []
    try:
        import docx  # type: ignore

        d = docx.Document(str(path))
        for p in d.paragraphs:
            if p.text.strip():
                style = (p.style.name or "").lower() if p.style else ""
                texts.append(("heading" if "heading" in style or "title" in style else "paragraph", p.text.strip()))
        for t in d.tables:
            for r_idx, row in enumerate(t.rows):
                rtext = " | ".join(normalize_whitespace(c.text) for c in row.cells)
                if rtext.strip(" |"):
                    texts.append(("table_header" if r_idx == 0 else "table_row", rtext))
        backend = "python-docx"
    except Exception:
        with zipfile.ZipFile(str(path)) as zf:
            xml = zf.read("word/document.xml")
        root = ET.fromstring(xml)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        for p in root.findall(".//w:p", ns):
            t = "".join(n.text or "" for n in p.findall(".//w:t", ns)).strip()
            if t:
                texts.append(("paragraph", t))
        backend = "docx_xml_fallback"
    segments = []
    section = "Document"
    for idx, (kind, txt) in enumerate(texts, start=1):
        clean = normalize_whitespace(txt)
        if kind == "heading":
            section = clean[:100]
        segments.append({"seg_id": f"{'H' if kind == 'heading' else 'P'}{idx:03d}", "kind": kind,
                         "section": section, "raw_text": txt, "text": clean,
                         "source_spans": [{"paragraph_index": idx}], "text_source": backend,
                         "stitched": False})
    return {"backend": backend, "status": "ok", "page_count": 0, "pages_processed": [],
            "segments": segments, "anomalies": []}


# ---------------------------------------------------------------- source metadata mining

def _page_of(seg: dict[str, Any]) -> int | None:
    for span in seg.get("source_spans", []):
        if isinstance(span, dict) and isinstance(span.get("page"), int):
            return span["page"]
    return None


def mine_source_metadata(segments: list[dict[str, Any]], pdf_path: Path | None) -> dict[str, Any]:
    """Mine paper metadata from front-matter segments and raw page-1 text. Every unfound field
    stays null with a reason -- never invent authors, years or identifiers."""
    meta: dict[str, Any] = {
        "title": None, "authors": None, "year": None, "venue": None,
        "doi": None, "arxiv": None, "version": None,
        "origin": "mined_from_document_front_matter",
        "locator": None, "notes": [],
    }
    front = [s for s in segments if (_page_of(s) or 1) <= 2 and s.get("kind") not in ("reference",)]
    front_text = "\n".join(s["text"] for s in front)

    # Raw page-1/2 text straight from the PDF (captures rotated margin stamps the segment
    # pipeline may strip, e.g. the sideways arXiv submission stamp).
    raw_text = ""
    pdf_doc_meta: dict[str, Any] = {}
    if pdf_path is not None:
        try:
            import pymupdf as fitz  # type: ignore

            with fitz.open(str(pdf_path)) as doc:
                pdf_doc_meta = dict(doc.metadata or {})
                for pno in range(min(2, len(doc))):
                    raw_text += "\n" + (doc[pno].get_text("text") or "")
        except Exception:
            pass
    combined = front_text + "\n" + raw_text

    # Title: prefer classified title blocks, then PDF metadata, then page-1 heuristic
    title_segs = [s for s in front if s.get("kind") == "title"]
    if title_segs:
        t = " ".join(s["text"] for s in title_segs)
        t = re.sub(r"https?://\S+", "", t)                       # Nature stamps a DOI url beside the title
        t = re.sub(r"^(?:Article|Letter|Review|Research|Brief Communication|Article\s*)\s+", "", t.strip())
        t = re.sub(r"\b(?:arXiv:\d{4}\.\d{4,5}v\d+)\b.*$", "", t).strip()
        meta["title"] = normalize_whitespace(t)
        meta["locator"] = {"seg_ids": [s["seg_id"] for s in title_segs]}
    else:
        t = normalize_whitespace(str(pdf_doc_meta.get("title") or ""))
        if 8 < len(t) < 300:
            meta["title"] = t
            meta["origin"] = "pdf_document_metadata"
            meta["notes"].append("title from PDF metadata block, not page text")
        else:
            head = next((s for s in front if s.get("kind") in ("paragraph", "heading")
                         and 20 <= len(s["text"]) <= 300 and s["text"][:1].isupper()
                         and not re.search(r"[.!?]$", s["text"][:40])), None)
            if head is not None:
                meta["title"] = head["text"]
                meta["locator"] = {"seg_ids": [head["seg_id"]]}
                meta["notes"].append("title heuristic: first page-1 non-terminating block")

    # Authors: line-level name capture. NeurIPS-style author grids interleave names with
    # affiliations across columns, so whole-block patterns fail; match person names at line ends.
    affiliation_words = (
        "University|Institute|Department|Laboratory|College|School|Center|Centre|Research|"
        "Google|Brain|Microsoft|Facebook|DeepMind|OpenAI|Baidu|Tencent|IBM|Amazon|Apple|"
        "Science|Technology|Engineering|Medicine|Hospital|Academy|Ministry|Email|Corresponding"
    )
    name_at_end = re.compile(
        rf"(?<![\w@.])((?!(?:{affiliation_words})\b)[A-ZÀ-Ż][\w.'\-]+(?:\s+(?!(?:{affiliation_words})\b)[A-ZÀ-Ż][\w.'\-]+)+)[∗†‡§\d\s]*$"
    )
    authors: list[str] = []
    # author line sits above the abstract; Nature-style first-page metric/figure boxes sit lower
    def _y0(seg: dict[str, Any]) -> float | None:
        for sp in seg.get("source_spans", []):
            if isinstance(sp, dict) and isinstance(sp.get("bbox"), list) and len(sp["bbox"]) == 4:
                return float(sp["bbox"][1])
        return None

    # prose starts at a labelled Abstract segment or the first long low-comma-density
    # paragraph of page 1 (comma-dense blocks are author/affiliation lists, not prose)
    def _is_prose_start(s: dict[str, Any]) -> bool:
        t = s.get("text", "")
        if s.get("kind") == "abstract" or "abstract" in (s.get("section") or "").lower():
            return True
        if s.get("kind") == "paragraph" and len(t) >= 250:
            density = t.count(",") / max(1, len(t))
            return density < 0.02 and "@" not in t and "Received:" not in t and "Accepted:" not in t
        return False

    abstract_idx = next((i for i, s in enumerate(front) if _page_of(s) == 1 and _is_prose_start(s)), None)

    def _is_name(nm: str) -> bool:
        toks = nm.split()
        if not (1 < len(toks) <= 5) or re.search(r"\d", nm):
            return False
        return all(t[0].isupper() or not t[0].isascii() for t in toks) and not AFFIL_RE.search(nm)

    name_at_end = re.compile(
        rf"(?<![\w@.])((?!(?:{affiliation_words})\b)[A-ZÀ-Ż][\w.'\-]+(?:\s+(?!(?:{affiliation_words})\b)[A-ZÀ-Ż][\w.'\-]+)+)[∗†‡§\d\s]*$"
    )
    AFFIL_RE = re.compile(rf"\b(?:{affiliation_words})\b", re.I)
    front_page1 = [s for s in front[:abstract_idx or 14]
                   if _page_of(s) == 1 and s.get("kind") == "paragraph"
                   and (s.get("section") or "").lower() in ("front matter", "document", "")]

    # Strategy A: a comma/newline separated name-list block (ACL/Nature style)
    for s in front_page1:
        if not re.search(r"[,@∗†‡#]", s.get("raw_text", "")):
            continue
        names: list[str] = []
        for part in re.split(r"[,\n]| +& +| +and +", s.get("raw_text", "")):
            clean = re.sub(r"[0-9∗†‡#¶]+", " ", part)
            clean = normalize_whitespace(clean)
            if not clean:
                continue
            if AFFIL_RE.search(clean):
                break
            if _is_name(clean) and clean not in names:
                names.append(clean)
        if len(names) >= 2:
            authors = names[:25]
            meta["locator"] = meta.get("locator") or {}
            meta["locator"]["authors_seg_id"] = s["seg_id"]
            break

    # Strategy B: one name per grid block (NeurIPS style): names at line ends
    if not authors:
        for s in front_page1:
            if not re.search(r"[,@∗†‡#]|Affiliation", s.get("raw_text", "")):
                continue
            for line in s.get("raw_text", "").splitlines():
                line = line.strip()
                if not line or "@" in line:
                    continue
                for m in name_at_end.finditer(line):
                    nm = normalize_whitespace(m.group(1))
                    if _is_name(nm) and nm not in authors:
                        authors.append(nm)
            if len(authors) >= 15:
                authors = authors[:15]
                break
    if authors:
        meta["authors"] = authors[:25]

    # DOI / arXiv (before year: the stamp carries the version number)
    m = DOI_RE.search(combined)
    if m:
        meta["doi"] = m.group(1).rstrip(".,;)")
    m = ARXIV_RE.search(combined)
    if m:
        meta["arxiv"] = m.group(1) + (m.group(2) or "")
        meta["version"] = (m.group(2) or "").lstrip("v") or None
        if meta["venue"] is None:
            meta["venue"] = "arXiv preprint"
    if meta["doi"] is None:
        m = DOI_RE.search(str(pdf_doc_meta.get("keywords") or ""))
        if m:
            meta["doi"] = m.group(1)
            meta["notes"].append("doi from PDF keywords metadata")

    # Year: only trusted sources -- arXiv date, copyright, venue-year, PDF creationDate.
    # Bare years inside body text are usually citations to OTHER papers; leave null instead.
    m = ARXIV_DATE_RE.search(combined)
    if m:
        meta["year"] = int(m.group(2))
        meta["notes"].append(
            f"year from arXiv stamp of this file's version (v{meta.get('version') or '?'}); "
            "the paper's publication year may differ -- verify against the venue")
    else:
        m = re.search(r"(?:©|\(c\)|Copyright|copyright|All rights reserved)[^.\n]{0,80}?((?:19[89]|20[0-4])\d)", combined)
        if m:
            meta["year"] = int(m.group(1))
            meta["notes"].append("year from copyright line")
        else:
            m = re.search(r"\b(?:19[89]|20[0-4])\d\b[^\n]{0,60}\b(?:Proceedings|Conference|Workshop|Symposium)\b", combined) or \
                re.search(r"\b(?:Proceedings|Conference|NeurIPS|NIPS|ICML|ICLR|ACL|EMNLP|CVPR|NAACL)\b[^\n]{0,80}?\b((?:19[89]|20[0-4])\d)\b", combined)
            if m:
                meta["year"] = int(m.group(1))
                meta["notes"].append("year from venue/proceedings line")
            elif pdf_doc_meta.get("creationDate"):
                m2 = re.search(r"D:(\d{4})", str(pdf_doc_meta["creationDate"]))
                if m2 and int(m2.group(1)) > 1990:
                    meta["year"] = int(m2.group(1))
                    meta["notes"].append("year from PDF creationDate metadata (verify)")

    # Venue: case-sensitive anchors; require a publication word inside the match
    venue_pat = re.compile(
        r"(Proceedings of [A-Z][^.,;\n]{5,120}|"
        r"Advances in Neural Information Processing Systems|"
        r"Nature Communications|Nature Methods|Nature Physics|Scientific Reports|"
        r"PLOS [A-Z]\w+|IEEE Transactions on [A-Z][^.,;\n]{3,80}|"
        r"arXiv preprint|In Proceedings[^.,;\n]{0,100})"
    )
    m = venue_pat.search(combined)
    if m:
        meta["venue"] = normalize_whitespace(m.group(0))[:140]

    for key in ("title", "authors", "year", "venue", "doi", "arxiv"):
        if meta.get(key) in (None, [], ""):
            meta["notes"].append(f"{key}: not found in document; reported as null, not invented")
    return meta


# ---------------------------------------------------------------- candidates & outline

def score_candidates(segments: list[dict[str, Any]], max_out: int = 30) -> list[dict[str, Any]]:
    out = []
    for s in segments:
        if s.get("kind") not in ("paragraph", "abstract", "table_caption", "figure_caption"):
            continue
        text = s["text"]
        atoms = s.get("atoms")
        if atoms is None:
            atoms = extract_atoms(text, kind=s.get("kind", "paragraph"))
            s["atoms"] = atoms
        score = 2 * (len(atoms.get("sci_numbers", [])) + len(atoms.get("stat_markers", []) or []))
        score += min(6, len(atoms.get("numbers", [])))
        signals: list[str] = []
        for pts, rx in CLAIM_SIGNALS:
            hits = rx.findall(text)
            if hits:
                score += pts * min(2, len(hits))
                signals.append(rx.pattern.split("\\\\")[0][:18])
        section_l = s.get("section", "").lower()
        if "abstract" in section_l or "conclusion" in section_l or "summary" in section_l:
            score += 2
        if score >= 4:
            out.append({
                "seg_id": s["seg_id"], "page": _page_of(s), "section": s.get("section", ""),
                "kind": s.get("kind"), "score": score,
                "n_numbers": len(atoms.get("numbers", [])) + len(atoms.get("sci_numbers", [])),
                "signals": signals[:4], "preview": text[:110],
            })
    out.sort(key=lambda c: (-c["score"], c["seg_id"]))
    return out[:max_out]


def build_outline(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    outline: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for s in segments:
        sec = s.get("section") or "Document"
        if cur is None or cur["section"] != sec:
            if cur:
                outline.append(cur)
            cur = {"section": sec, "first_seg": s["seg_id"], "pages": set(), "n_par": 0,
                   "n_cap": 0, "n_tbl": 0, "last_seg": s["seg_id"]}
        cur["last_seg"] = s["seg_id"]
        p = _page_of(s)
        if p:
            cur["pages"].add(p)
        k = s.get("kind", "")
        if k in ("paragraph", "abstract"):
            cur["n_par"] += 1
        elif k in ("figure_caption", "table_caption"):
            cur["n_cap"] += 1
        elif k.startswith("TBL") or k in ("table_header", "table_row"):
            cur["n_tbl"] += 1
    if cur:
        outline.append(cur)
    for o in outline:
        o["pages"] = sorted(o["pages"])
    return outline


# ---------------------------------------------------------------- input discovery & main

def discover_inputs(case_path: Path | None, explicit_input: str | None) -> list[Path]:
    sources: list[Path] = []
    if explicit_input:
        sources.append(Path(explicit_input))
    if case_path and case_path.exists():
        base = case_path.parent
        try:
            case_data = json.loads(case_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            case_data = {}
        if isinstance(case_data, dict):
            for key in ("input_file", "document", "pdf", "paper", "source_file", "files", "materials", "input_files"):
                val = case_data.get(key)
                items = val if isinstance(val, list) else [val]
                for item in items:
                    f = item.get("path") or item.get("file") if isinstance(item, dict) else item
                    if isinstance(f, str):
                        p = Path(f) if Path(f).is_absolute() else base / f
                        if p.exists() and p not in sources:
                            sources.append(p)
        if not sources:
            for p in sorted(base.iterdir()):
                if p.is_file() and p.name not in ("case.json", "task.md", "result.json") and p.suffix.lower() in (".pdf", ".md", ".txt", ".docx", ".json", ".tex"):
                    sources.append(p)
    return sources


CONTRACT_SYNONYMS: dict[str, list[str]] = {
    "assertions": ["nanopublications"], "nanopublications": ["assertions"],
    "claims": ["nanopublications"], "results": ["nanopublications"],
    "source_metadata": ["source"], "sources": ["source"], "evidence": [],
}


def write_skeleton_result(result_path: Path, case_data: dict[str, Any] | None,
                          source_meta: dict[str, Any], meta: dict[str, Any],
                          anomalies: list[dict[str, Any]], status: str, reason: str) -> None:
    result_path.parent.mkdir(parents=True, exist_ok=True)
    case_id = case_data.get("case_id", "unknown") if isinstance(case_data, dict) else "unknown"
    req = extract_contract_fields(case_data)
    payload: dict[str, Any] = {
        "case_id": case_id,
        "status": status,
        "status_reason": reason,
        "source_metadata": meta,
        "nanopublications": [],
        "unresolved_claims": [],
        "verification": {"status": "pending", "checks": {}},
        "anomalies_and_issues": anomalies,
        "uncertainty": ["Ingestion completed; assertion extraction pending."],
        "limitations": ["Skeleton written immediately after ingestion per Harbor runtime contract."],
        "change_records": [{"step": "ingest", "note": f"{source_meta.get('segment_count', 0)} segments extracted; "
                                                     f"{len(anomalies)} anomalies detected."}],
    }
    for f in req:
        if f in payload:
            continue
        mapped = False
        for syn in CONTRACT_SYNONYMS.get(f, []):
            if syn in payload:
                payload[f] = payload[syn]
                mapped = True
                break
        if not mapped:
            payload[f] = None
            payload.setdefault("_contract_field_notes", []).append(f"{f}: no canonical mapping; filled null pending task review")
    tmp = result_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(result_path)


def main() -> int:
    ap = argparse.ArgumentParser(description="Ingest paper for nanopublication assertion extraction.")
    ap.add_argument("--input", help="Source document (PDF/MD/TXT/JSON/DOCX). Auto-discovered from --case dir.")
    ap.add_argument("--case", help="Path to case.json (e.g. /input/case.json).")
    ap.add_argument("--task", help="Path to task.md.")
    ap.add_argument("--pages", help="Optional PDF page range, e.g. '1-3'.")
    ap.add_argument("--ocr-lang", default="eng+chi_sim")
    ap.add_argument("--out", required=True, help="Work directory.")
    ap.add_argument("--result-out", help="Early skeleton result.json path (e.g. /app/output/result.json).")
    args = ap.parse_args()

    work = Path(args.out)
    work.mkdir(parents=True, exist_ok=True)
    case_path = Path(args.case) if args.case else None
    case_data = None
    if case_path and case_path.exists():
        try:
            case_data = json.loads(case_path.read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            case_data = {"_parse_error": str(exc)}

    sources = discover_inputs(case_path, args.input)
    if not sources:
        err = {"status": "error", "error": "source_unavailable",
               "message": "No input document found via --input or --case directory; nothing was fabricated.",
               "case_id": case_data.get("case_id") if isinstance(case_data, dict) else None}
        (work / "manifest.json").write_text(json.dumps(err, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.result_out:
            write_skeleton_result(Path(args.result_out), case_data, {"segment_count": 0}, {}, [],
                                  status="cannot_answer", reason="source_unavailable: no input document found")
        print(json.dumps(err, ensure_ascii=False))
        return 1
    src = sources[0]
    if not src.exists() or src.stat().st_size == 0:
        err = {"status": "error", "error": "source_unavailable", "path": str(src)}
        (work / "manifest.json").write_text(json.dumps(err, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.result_out:
            write_skeleton_result(Path(args.result_out), case_data, {"segment_count": 0}, {}, [],
                                  status="cannot_answer", reason=f"source_unavailable: {src.name} missing or empty")
        print(json.dumps(err, ensure_ascii=False))
        return 1

    page_spec = args.pages
    if not page_spec and isinstance(case_data, dict) and case_data.get("pages"):
        page_spec = str(case_data["pages"])

    ext = src.suffix.lower()
    pdf_path = src if ext == ".pdf" else None
    if ext == ".pdf":
        extracted = extract_pdf(src, page_spec=page_spec, work_dir=work, ocr_lang=args.ocr_lang)
    elif ext == ".json":
        extracted = _extract_json_paragraphs(src)
    elif ext == ".docx":
        extracted = _extract_docx(src)
    else:
        extracted = _extract_text_or_md(src)

    segments = extracted["segments"]
    anomalies = list(extracted.get("anomalies", []))
    for s in segments:
        s.setdefault("atoms", extract_atoms(s["text"], kind=s.get("kind", "paragraph")))
        s["sentences"] = split_sentences(s["text"])

    meta = mine_source_metadata(segments, pdf_path)
    meta["file"] = src.name
    meta["doc_sha256"] = sha256_file(src)
    meta["format"] = ext.lstrip(".")
    lang = detect_language_profile(" ".join(s["text"] for s in segments[:20]) or " ")
    meta["language"] = lang["primary"]

    candidates = score_candidates(segments)
    outline = build_outline(segments)

    source_meta = {
        "file": src.name, "sha256": meta["doc_sha256"], "backend": extracted.get("backend"),
        "page_count": extracted.get("page_count", 0),
        "pages_processed": extracted.get("pages_processed", []),
        "segment_count": len(segments),
        "text_source_counts": {k: sum(1 for s in segments if s.get("text_source") == k)
                               for k in sorted({s.get("text_source", "?") for s in segments})},
    }
    meta["extraction"] = source_meta

    (work / "segments.json").write_text(json.dumps(segments, ensure_ascii=False, indent=1), encoding="utf-8")
    (work / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    (work / "candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=1), encoding="utf-8")
    (work / "outline.json").write_text(json.dumps(outline, ensure_ascii=False, indent=1), encoding="utf-8")
    (work / "diagnostics.json").write_text(
        json.dumps({"anomalies": anomalies, "stripped_headers_footers": extracted.get("stripped_headers_footers", []),
                    "page_meta": extracted.get("page_meta", {})}, ensure_ascii=False, indent=1),
        encoding="utf-8")

    anomaly_counts = {c: sum(1 for a in anomalies if a.get("category") == c)
                      for c in sorted({a.get("category", "other") for a in anomalies})}
    manifest = {
        "status": extracted.get("status", "ok"), "case_id": case_data.get("case_id") if isinstance(case_data, dict) else None,
        "contract_required_fields": extract_contract_fields(case_data),
        "source_info": source_meta, "metadata_found": {k: bool(meta.get(k)) for k in ("title", "authors", "year", "venue", "doi", "arxiv")},
        "candidate_count": len(candidates), "outline_sections": len(outline),
        "anomaly_counts": anomaly_counts,
        "work_dir": str(work),
    }
    (work / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.result_out:
        write_skeleton_result(Path(args.result_out), case_data, source_meta, meta, anomalies,
                              status="partial", reason="Ingestion done; assertions pending.")

    print(json.dumps({
        "status": manifest["status"], "case_id": manifest["case_id"],
        "contract_fields": manifest["contract_required_fields"],
        "source": {"file": src.name, "backend": source_meta["backend"], "pages": source_meta["pages_processed"],
                   "segments": len(segments)},
        "metadata_found": manifest["metadata_found"],
        "anomalies": anomaly_counts,
        "top_candidates": [{"seg_id": c["seg_id"], "page": c["page"], "score": c["score"], "preview": c["preview"][:70]} for c in candidates[:8]],
        "outline_head": [{"section": o["section"], "pages": o["pages"][:3], "n_par": o["n_par"]} for o in outline[:12]],
        "next": [f"np_io.py outline {work}", f"np_io.py batch {work} --section <name>",
                 f"np_io.py commit {work} --draft <draft.json> --case <case.json>"],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
