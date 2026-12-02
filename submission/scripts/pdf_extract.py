"""Multi-backend PDF extractor with column reading order, cross-page stitching, and 6-anomaly diagnostics."""
from __future__ import annotations

import contextlib
import io
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

from textnorm import (
    CJK_RE,
    GARBLED_RE,
    LATIN_RE,
    detect_language_profile,
    expand_ligatures,
    normalize_whitespace,
    repair_line_breaks,
    split_sentences,
)

CAPTION_FIG_RE = re.compile(r"^(?:Fig(?:ure)?\.?\s*\d+|图\s*\d+)\b", re.I)
CAPTION_TAB_RE = re.compile(r"^(?:Tab(?:le)?\.?\s*\d+|表\s*\d+)\b", re.I)
HEADING_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*|[IVX]+|[A-Z])\.?\s+[A-Z\u4e00-\u9fff]|"
    r"(?:Abstract|Introduction|Background|Related\s+Work|Method(?:s|ology)?|Approach|"
    r"Model|Architecture|Experiments?|Evaluation|Results?|Discussion|Conclusion(?:s)?|"
    r"Limitations?|Acknowledgments?|Acknowledgements?|References|Bibliography|Appendix|"
    r"摘要|引言|绪论|相关工作|方法|实验|结果|讨论|结论|致谢|参考文献|附录)\b)",
    re.I,
)
REF_SECTION_RE = re.compile(r"^(?:\d+\.?\s*)?(?:References|Bibliography|参考文献)\s*$", re.I)
EQ_END_RE = re.compile(r"\((\d+(?:\.\d+)?)\)\s*$")
REF_ENTRY_START_RE = re.compile(r"^(?:\[\d+\]|\d+\.\s+[A-Z\u4e00-\u9fff]|[A-Z][A-Za-z\-]+,\s+[A-Z]\.)")
REF_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b")
TERMINAL_PUNCT = (".", "?", "!", ":", "。", "？", "！", "；", "”", '"', ")", "]")
LIST_START_RE = re.compile(r"^(?:[\u2022\-\*•▪]|(?:\(\d+\)|\d+\.|[a-z]\))\s+)")


def parse_page_spec(spec: str | None, total_pages: int) -> list[int]:
    if not spec:
        return list(range(1, total_pages + 1))
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo = max(1, int(a.strip()))
            hi = min(total_pages, int(b.strip()))
            pages.update(range(lo, hi + 1))
        else:
            p = int(part)
            if 1 <= p <= total_pages:
                pages.add(p)
    return sorted(pages)


def _compute_image_sharpness(png_bytes: bytes) -> float | None:
    """Estimate scan sharpness via simple Laplacian variance using PIL + numpy if available."""
    try:
        import io
        import numpy as np
        from PIL import Image

        im = Image.open(io.BytesIO(png_bytes)).convert("L")
        arr = np.asarray(im, dtype=np.float32)
        if arr.shape[0] < 10 or arr.shape[1] < 10:
            return None
        lap = (
            -4 * arr[1:-1, 1:-1]
            + arr[:-2, 1:-1]
            + arr[2:, 1:-1]
            + arr[1:-1, :-2]
            + arr[1:-1, 2:]
        )
        return round(float(lap.var()), 2)
    except Exception:
        return None


def _run_tesseract_ocr(png_path: Path, lang: str = "eng+chi_sim") -> tuple[str, float | None, str | None]:
    """Run tesseract CLI if available, returning (text, mean_confidence, error)."""
    tess = shutil.which("tesseract")
    if not tess:
        return "", None, "tesseract_not_installed"
    try:
        # Check installed languages first to avoid language-pack failure
        avail = subprocess.run([tess, "--list-langs"], capture_output=True, text=True, timeout=15)
        langs = set(avail.stdout.splitlines()[1:]) if avail.returncode == 0 else set()
        req = [l for l in lang.split("+") if l in langs]
        use_lang = "+".join(req) if req else ("eng" if "eng" in langs else None)
        cmd = [tess, str(png_path), "stdout", "--psm", "6", "tsv"]
        if use_lang:
            cmd[3:3] = ["-l", use_lang]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            return "", None, f"tesseract_failed:{res.stderr.strip()[:120]}"
        words: list[str] = []
        confs: list[float] = []
        last_line = None
        for line in res.stdout.splitlines()[1:]:
            cols = line.split("\t")
            if len(cols) >= 12 and cols[11].strip():
                line_key = (cols[2], cols[4])
                if last_line is not None and line_key != last_line:
                    words.append("\n")
                last_line = line_key
                words.append(cols[11].strip())
                try:
                    c = float(cols[10])
                    if c >= 0:
                        confs.append(c)
                except ValueError:
                    pass
        text = " ".join(words).replace(" \n ", "\n").strip()
        mean_conf = round(sum(confs) / len(confs), 2) if confs else None
        return text, mean_conf, None
    except Exception as exc:
        return "", None, f"tesseract_error:{exc}"


def _bbox_overlap_ratio(a: list[float], b: list[float]) -> float:
    x0 = max(a[0], b[0])
    y0 = max(a[1], b[1])
    x1 = min(a[2], b[2])
    y1 = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    inter = (x1 - x0) * (y1 - y0)
    area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    return inter / area_a


def _estimate_body_font_size(raw_blocks: list[dict[str, Any]]) -> float:
    """Character-weighted mode font size across body-like blocks (robust to figure labels)."""
    buckets: Counter[float] = Counter()
    for blk in raw_blocks:
        if blk.get("is_hf") or blk.get("in_table"):
            continue
        nchars = len(blk.get("raw_text", "").strip())
        if nchars < 40:
            continue
        fs = round(blk.get("font_size", 10.0) * 2) / 2.0
        buckets[fs] += nchars
    if not buckets:
        return 10.0
    return buckets.most_common(1)[0][0]


def _sort_page_blocks_reading_order(blocks: list[dict[str, Any]], page_w: float) -> tuple[list[dict[str, Any]], int]:
    """Detect 1-column vs 2-column layout and sort blocks into faithful reading order."""
    if not blocks:
        return [], 1
    mid = page_w * 0.5
    left_cnt = sum(1 for b in blocks if b["bbox"][2] <= page_w * 0.54 and len(b["raw_text"]) >= 25)
    right_cnt = sum(1 for b in blocks if b["bbox"][0] >= page_w * 0.46 and len(b["raw_text"]) >= 25)
    is_two_col = left_cnt >= 2 and right_cnt >= 2
    if not is_two_col:
        for b in blocks:
            b["column"] = 0
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), round(b["bbox"][0], 1))), 1

    # Partition into vertical bands separated by full-width spanning elements
    tagged: list[dict[str, Any]] = []
    for b in blocks:
        x0, y0, x1, y1 = b["bbox"]
        spans_gutter = x0 < page_w * 0.42 and x1 > page_w * 0.58 and (x1 - x0) > page_w * 0.48
        if spans_gutter:
            b["column"] = -1  # full width
        elif (x0 + x1) * 0.5 < mid:
            b["column"] = 0
        else:
            b["column"] = 1
        tagged.append(b)

    full_blocks = sorted([b for b in tagged if b["column"] == -1], key=lambda b: b["bbox"][1])
    col_blocks = [b for b in tagged if b["column"] in (0, 1)]

    # Split column blocks into bands above/between/below full-width blocks
    ordered: list[dict[str, Any]] = []
    y_cursor = -1e9
    for fb in full_blocks:
        fy0 = fb["bbox"][1]
        band = [b for b in col_blocks if y_cursor <= b["bbox"][1] < fy0]
        left = sorted([b for b in band if b["column"] == 0], key=lambda b: b["bbox"][1])
        right = sorted([b for b in band if b["column"] == 1], key=lambda b: b["bbox"][1])
        ordered.extend(left)
        ordered.extend(right)
        ordered.append(fb)
        y_cursor = fb["bbox"][1]
    rem = [b for b in col_blocks if b["bbox"][1] >= y_cursor]
    ordered.extend(sorted([b for b in rem if b["column"] == 0], key=lambda b: b["bbox"][1]))
    ordered.extend(sorted([b for b in rem if b["column"] == 1], key=lambda b: b["bbox"][1]))
    return ordered, 2


def _is_garbled_page_text(text: str) -> tuple[bool, float]:
    """Detect legacy Type3/broken-encoding pages whose native text layer is unreadable mojibake."""
    compact = re.sub(r"\s+", "", text or "")
    if len(compact) < 30:
        return False, 0.0
    garb = len(GARBLED_RE.findall(compact))
    # Count non-ASCII non-CJK weird Latin-1/symbol bytes that dominate broken ToUnicode tables
    weird = sum(1 for ch in compact if (0xA0 <= ord(ch) <= 0x024F and ch not in "°±×÷µ·–—‘’“”éèêëáàâäíìîïóòôöúùûüñçβαλμσθ") or ord(ch) < 32)
    alpha_words = re.findall(r"[A-Za-z]{3,}", text)
    cjk_chars = len(CJK_RE.findall(compact))
    # In real English/Chinese text, readable words + CJK account for the vast majority of chars
    readable_chars = sum(len(w) for w in alpha_words) + cjk_chars
    garb_ratio = (garb + weird) / max(1, len(compact))
    readable_ratio = readable_chars / max(1, len(compact))
    return (garb_ratio >= 0.12 or (len(compact) >= 120 and readable_ratio < 0.28)), round(garb_ratio, 4)


def _classify_block(blk: dict[str, Any], body_fs: float, page_w: float, in_references: bool) -> str:
    text = normalize_whitespace(blk["raw_text"])
    fs = blk.get("font_size", body_fs)
    is_bold = blk.get("is_bold", False)
    x0, y0, x1, y1 = blk["bbox"]

    if CAPTION_FIG_RE.match(text):
        return "figure_caption"
    if CAPTION_TAB_RE.match(text):
        return "table_caption"
    if REF_SECTION_RE.match(text) and len(text) < 40:
        return "heading"
    if in_references:
        return "reference"
    if blk["page"] == 1 and fs >= body_fs * 1.28 and y0 < 280 and len(text) < 260:
        return "title"
    if re.match(r"^(?:Abstract|摘要)\s*$", text, re.I):
        return "heading"
    raw_lines = [ln for ln in blk["raw_text"].strip().splitlines() if ln.strip()]
    # Numbered section heading like "1 Introduction", "2.1 Unsupervised Feature-based Approaches" (often 2 raw lines in ACL LaTeX)
    if (
        len(raw_lines) <= 2
        and re.match(r"^(?:\d+(?:\.\d+)*|[IVX]+)\.?[ \t]+[A-Z\u4e00-\u9fff][^\n]{1,95}$", text)
        and not text.endswith(".")
    ):
        return "heading"
    if HEADING_RE.match(text) and len(text) < 120 and len(raw_lines) <= 2 and (is_bold or fs >= body_fs * 1.03):
        return "heading"
    if fs >= body_fs * 1.15 and len(text) < 110 and len(raw_lines) <= 2 and not text.endswith("."):
        return "heading"
    if EQ_END_RE.search(text) and len(text) < 240:
        math_chars = len(re.findall(r"[=+\-×÷∑∏∫√≤≥≠≈±α-ωΑ-Ω\(\)\[\]_^{}]", text))
        if math_chars >= 3 or (x0 > page_w * 0.16 and (x1 - x0) < page_w * 0.78):
            return "equation"
    if fs <= body_fs * 0.86 and y0 > 640 and re.match(r"^(?:\d+|[∗\*†‡])\s*\S", text):
        return "footnote"
    return "paragraph"


def _can_stitch(prev_seg: dict[str, Any], next_blk: dict[str, Any]) -> str | None:
    """Return stitch type ('cross_column'|'cross_page') if next_blk continues prev_seg mid-sentence."""
    if prev_seg["kind"] != "paragraph" or next_blk["kind"] != "paragraph":
        return None
    if prev_seg["section"] != next_blk["section"]:
        return None
    prev_text = prev_seg["raw_text"].rstrip()
    next_text = next_blk["raw_text"].lstrip()
    if not prev_text or not next_text:
        return None
    # Never stitch short front-matter author/affiliation/permission blocks
    if prev_seg["section"] == "Front Matter" and (len(prev_text) < 120 or "@" in prev_text or "@" in next_text):
        return None
    p_page = prev_seg["source_spans"][-1]["page"]
    p_col = prev_seg["source_spans"][-1]["column"]
    n_page = next_blk["page"]
    n_col = next_blk["column"]
    if not ((n_page == p_page and n_col > p_col) or (n_page == p_page + 1)):
        return None
    if LIST_START_RE.match(next_text):
        return None
    if prev_text.endswith(("-", "\u00ad")):
        return "cross_page" if n_page > p_page else "cross_column"
    if not prev_text.endswith(TERMINAL_PUNCT):
        if next_text[0].islower() or next_text[0] in ",;)]" or re.match(r"^[a-z]", next_text):
            return "cross_page" if n_page > p_page else "cross_column"
        if re.search(r"\b(?:of|the|in|to|for|with|and|or|that|which|from|by|as|at|on|is|are|was|were|we|our)\s*$", prev_text, re.I):
            return "cross_page" if n_page > p_page else "cross_column"
    return None


def _parse_reference_entries(raw_text: str, page: int, bbox: list[float]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split and validate reference entries; flag unparseable lines without fabricating metadata."""
    lines = [ln.strip() for ln in expand_ligatures(raw_text).splitlines() if ln.strip()]
    entries_text: list[str] = []
    for ln in lines:
        if REF_ENTRY_START_RE.match(ln) and entries_text:
            entries_text.append(ln)
        elif entries_text:
            entries_text[-1] = entries_text[-1] + " " + ln
        else:
            entries_text.append(ln)

    parsed: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    for entry in entries_text:
        clean = normalize_whitespace(entry)
        has_year = bool(REF_YEAR_RE.search(clean))
        too_short = len(clean) < 25
        garbled = "\ufffd" in clean or "(cid:" in clean
        unparseable = (not has_year and len(clean) < 120) or too_short or garbled
        item = {
            "raw_text": clean,
            "page": page,
            "bbox": bbox,
            "ref_status": "unparsed_raw_preserved" if unparseable else "parsed",
        }
        parsed.append(item)
        if unparseable:
            anomalies.append({
                "category": "unparseable_reference",
                "page": page,
                "bbox": bbox,
                "reason": "missing_year_or_malformed_entry",
                "raw_excerpt": clean[:160],
                "disposition": "Preserved raw reference line verbatim without fabricating metadata.",
            })
    return parsed, anomalies


def extract_pdf(
    pdf_path: Path,
    page_spec: str | None = None,
    work_dir: Path | None = None,
    ocr_lang: str = "eng+chi_sim",
) -> dict[str, Any]:
    """Extract ordered, stitched segments and full 6-anomaly diagnostics from a PDF."""
    try:
        import pymupdf as fitz  # type: ignore
        return _extract_with_pymupdf(fitz, pdf_path, page_spec, work_dir, ocr_lang)
    except ImportError:
        pass
    try:
        import fitz  # type: ignore
        return _extract_with_pymupdf(fitz, pdf_path, page_spec, work_dir, ocr_lang)
    except ImportError:
        pass
    return _extract_with_fallback(pdf_path, page_spec)


def _extract_with_pymupdf(
    fitz: Any,
    pdf_path: Path,
    page_spec: str | None,
    work_dir: Path | None,
    ocr_lang: str,
) -> dict[str, Any]:
    anomalies: list[dict[str, Any]] = []
    stripped_hf: list[dict[str, Any]] = []
    try:
        doc = fitz.open(str(pdf_path))
    except Exception as exc:
        return {
            "backend": "pymupdf",
            "status": "error",
            "error": str(exc),
            "page_count": 0,
            "pages_processed": [],
            "segments": [],
            "anomalies": [{
                "category": "source_truncated",
                "page": None,
                "reason": f"pdf_open_failed:{exc}",
                "disposition": "Cannot open PDF; reported honestly without fabrication.",
            }],
            "stripped_headers_footers": [],
        }

    if doc.is_encrypted and not doc.authenticate(""):
        doc.close()
        return {
            "backend": "pymupdf",
            "status": "error",
            "error": "pdf_encrypted",
            "page_count": 0,
            "pages_processed": [],
            "segments": [],
            "anomalies": [{
                "category": "source_truncated",
                "page": None,
                "reason": "pdf_password_protected",
                "disposition": "PDF requires password; reported honestly.",
            }],
            "stripped_headers_footers": [],
        }

    total_pages = len(doc)
    pages_to_read = parse_page_spec(page_spec, total_pages)
    all_raw_blocks: list[dict[str, Any]] = []
    page_meta: dict[int, dict[str, Any]] = {}
    table_segments_by_page: dict[int, list[dict[str, Any]]] = {}
    image_anomalies_by_page: dict[int, list[dict[str, Any]]] = {}

    for pno in pages_to_read:
        page = doc[pno - 1]
        pw, ph = float(page.rect.width), float(page.rect.height)
        page_dict = page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)
        native_text = page.get_text("text") or ""
        native_chars = len(re.sub(r"\s+", "", native_text))

        # Check raster images on page
        img_bboxes: list[list[float]] = []
        img_area = 0.0
        for img in page.get_images(full=True):
            try:
                for rect in page.get_image_rects(img[0]):
                    bb = [round(rect.x0, 1), round(rect.y0, 1), round(rect.x1, 1), round(rect.y1, 1)]
                    img_bboxes.append(bb)
                    img_area += max(0.0, (rect.x1 - rect.x0) * (rect.y1 - rect.y0))
            except Exception:
                continue
        img_coverage = img_area / max(1.0, pw * ph)

        page_meta[pno] = {
            "width": round(pw, 1),
            "height": round(ph, 1),
            "native_chars": native_chars,
            "image_count": len(img_bboxes),
            "image_coverage": round(img_coverage, 3),
            "text_source": "native",
        }

        # Anomaly 1 & 2: Missing text layer / Garbled font encoding / Scanned / Blurry scan
        is_garbled_page, garb_ratio = _is_garbled_page_text(native_text)
        if (native_chars < 30 and (img_coverage > 0.15 or len(img_bboxes) > 0)) or is_garbled_page:
            page_meta[pno]["text_source"] = "ocr_needed"
            sharpness = None
            ocr_text = ""
            ocr_conf = None
            ocr_err = None
            try:
                pix = page.get_pixmap(dpi=200)
                png_bytes = pix.tobytes("png")
                sharpness = _compute_image_sharpness(png_bytes)
                if work_dir:
                    ocr_dir = work_dir / "ocr_pages"
                    ocr_dir.mkdir(parents=True, exist_ok=True)
                    png_path = ocr_dir / f"page_{pno:03d}.png"
                    png_path.write_bytes(png_bytes)
                    ocr_text, ocr_conf, ocr_err = _run_tesseract_ocr(png_path, lang=ocr_lang)
            except Exception as exc:
                ocr_err = str(exc)

            reason_tag = f"garbled_font_encoding(ratio={garb_ratio})" if is_garbled_page else f"native_chars={native_chars}"
            anomalies.append({
                "category": "missing_text_layer",
                "page": pno,
                "native_chars": native_chars,
                "garbled_ratio": garb_ratio if is_garbled_page else 0.0,
                "image_coverage": round(img_coverage, 3),
                "ocr_status": "ok" if ocr_text else (ocr_err or "empty_ocr"),
                "ocr_confidence": ocr_conf,
                "sharpness_laplacian_var": sharpness,
                "disposition": "Attempted OCR fallback; flagged for human verification." if ocr_text else f"Unusable native text ({reason_tag}) and OCR unavailable; preserved page placeholder without fabricating text.",
            })
            if (sharpness is not None and sharpness < 120.0) or (ocr_conf is not None and ocr_conf < 65.0):
                anomalies.append({
                    "category": "blurry_scan",
                    "page": pno,
                    "sharpness_laplacian_var": sharpness,
                    "ocr_confidence": ocr_conf,
                    "disposition": "Low scan sharpness or low OCR confidence; marked [UNVERIFIED: blurry_scan].",
                })
            if ocr_text:
                page_meta[pno]["text_source"] = "ocr"
                for idx, para in enumerate(re.split(r"\n\s*\n", ocr_text)):
                    para = para.strip()
                    if not para:
                        continue
                    all_raw_blocks.append({
                        "page": pno,
                        "bbox": [round(pw * 0.05, 1), round(ph * 0.05, 1), round(pw * 0.95, 1), round(ph * 0.95, 1)],
                        "raw_text": para,
                        "font_size": 10.0,
                        "is_bold": False,
                        "is_hf": False,
                        "in_table": False,
                        "text_source": "ocr",
                        "ocr_confidence": ocr_conf,
                        "is_blurry": (sharpness is not None and sharpness < 120.0) or (ocr_conf is not None and ocr_conf < 65.0),
                    })
            else:
                all_raw_blocks.append({
                    "page": pno,
                    "bbox": [0.0, 0.0, round(pw, 1), round(ph, 1)],
                    "raw_text": f"[MISSING_TEXT_LAYER: page {pno}, {reason_tag}, ocr={ocr_err or 'unavailable'}]",
                    "font_size": 10.0,
                    "is_bold": False,
                    "is_hf": False,
                    "in_table": False,
                    "text_source": "missing_text_layer",
                    "is_placeholder": True,
                    "placeholder_kind": "missing_text_layer",
                })
            continue

        # Detect ruled tables via PyMuPDF find_tables (silencing noisy layout hint on stdout)
        table_bboxes: list[list[float]] = []
        table_segments_by_page[pno] = []
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                tf = page.find_tables()
            for t_idx, tab in enumerate(tf.tables if tf else []):
                rows = tab.extract() or []
                non_empty_rows = [r for r in rows if any((c or "").strip() for c in r)]
                if len(non_empty_rows) < 2 or len(non_empty_rows[0]) < 2:
                    continue
                tbb = [round(v, 1) for v in tab.bbox]
                # Guard against false positives (figure frames with huge single text cell)
                total_cells = sum(len(r) for r in non_empty_rows)
                filled_cells = sum(1 for r in non_empty_rows for c in r if (c or "").strip())
                if filled_cells < 4 or filled_cells / max(1, total_cells) < 0.35:
                    continue
                table_bboxes.append(tbb)
                hdr = " | ".join(normalize_whitespace(c or "") for c in non_empty_rows[0])
                table_segments_by_page[pno].append({
                    "page": pno,
                    "bbox": tbb,
                    "kind": "table_header",
                    "raw_text": hdr,
                    "table_rows_count": len(non_empty_rows),
                    "table_cols_count": len(non_empty_rows[0]),
                    "table_index": t_idx + 1,
                })
                for r_idx, row in enumerate(non_empty_rows[1:26], start=1):
                    rtext = " | ".join(normalize_whitespace(c or "") for c in row)
                    if rtext.strip(" |"):
                        table_segments_by_page[pno].append({
                            "page": pno,
                            "bbox": tbb,
                            "kind": "table_row",
                            "raw_text": rtext,
                            "table_index": t_idx + 1,
                            "row_index": r_idx,
                        })
        except Exception:
            pass

        # Collect vector-drawing figure zones (to filter out tiny axis/legend ticks inside figures)
        figure_zones: list[list[float]] = list(img_bboxes)
        try:
            drawings = page.get_drawings() or []
            # Group dense drawing rects outside table_bboxes into figure bounding boxes
            d_rects = []
            for d in drawings:
                r = d.get("rect")
                if not r:
                    continue
                db = [float(r.x0), float(r.y0), float(r.x1), float(r.y1)]
                if (db[2] - db[0]) > pw * 0.92 and (db[3] - db[1]) < 4:
                    continue  # horizontal rule
                if any(_bbox_overlap_ratio(db, tbb) > 0.5 for tbb in table_bboxes):
                    continue
                d_rects.append(db)
            if len(d_rects) >= 20:
                # Merge overlapping / nearby drawing rects into coarse figure boxes
                merged_figs: list[list[float]] = []
                for dr in d_rects:
                    placed = False
                    for mf in merged_figs:
                        if not (dr[2] + 18 < mf[0] or dr[0] - 18 > mf[2] or dr[3] + 18 < mf[1] or dr[1] - 18 > mf[3]):
                            mf[0] = min(mf[0], dr[0])
                            mf[1] = min(mf[1], dr[1])
                            mf[2] = max(mf[2], dr[2])
                            mf[3] = max(mf[3], dr[3])
                            placed = True
                            break
                    if not placed:
                        merged_figs.append(list(dr))
                for mf in merged_figs:
                    if (mf[2] - mf[0]) >= 90 and (mf[3] - mf[1]) >= 60:
                        figure_zones.append([round(v, 1) for v in mf])
        except Exception:
            pass

        # Extract text blocks
        page_blocks: list[dict[str, Any]] = []
        for b in page_dict.get("blocks", []):
            if b.get("type") != 0:
                continue
            bb = [round(v, 1) for v in b["bbox"]]
            lines_out: list[str] = []
            fs_weights: Counter[float] = Counter()
            bold_chars = 0
            total_chars = 0
            for ln in b.get("lines", []):
                line_spans = [sp for sp in ln.get("spans", []) if sp.get("text", "")]
                line_max_fs = max((float(sp.get("size", 10.0)) for sp in line_spans), default=10.0)
                spans_text = []
                sup_buf: list[str] = []

                def _flush_sup() -> None:
                    nonlocal sup_buf
                    if not sup_buf:
                        return
                    joined_sup = "".join(sup_buf).strip()
                    sup_buf = []
                    # Convert body-prose numeric superscripts (e.g. Nature citations "forecasts3", "methods6,8–10")
                    # Guard against math exponents like "n^2", "10^20", "d^-0.5", "x^i" and page-1 author affiliations
                    is_author_zone = (pno == 1 and bb[1] < 260)
                    prev_joined = "".join(spans_text).rstrip()
                    is_after_word_or_punct = bool(re.search(r"(?:[A-Za-z]{3,}|(?<!\d)[.,;:])$", prev_joined))
                    is_math_base = bool(re.search(r"(?:^|[\s(=+\-×*/])(?:[A-Za-z]|[0-9]+(?:\.[0-9]*)?)$", prev_joined))
                    if (
                        not is_author_zone
                        and is_after_word_or_punct
                        and not is_math_base
                        and re.match(r"^\d+(?:[,;\-–—]\d+)*$", joined_sup)
                    ):
                        spans_text.append(f"[{joined_sup}]")
                    else:
                        spans_text.append(joined_sup)

                for sp in line_spans:
                    stxt = sp.get("text", "")
                    s_fs = float(sp.get("size", 10.0))
                    is_sup = bool(int(sp.get("flags", 0)) & 1) and s_fs <= line_max_fs * 0.76
                    if is_sup and re.match(r"^[\d,;\-–—\s]+$", stxt):
                        sup_buf.append(stxt.strip())
                    else:
                        _flush_sup()
                        spans_text.append(stxt)
                    n = len(stxt.strip())
                    if n > 0:
                        fs_weights[round(s_fs, 1)] += n
                        total_chars += n
                        fname = str(sp.get("font", "")).lower()
                        if any(k in fname for k in ("bold", "medi", "demi", "cmbx", "sfbx", "heavy", "black")) or (int(sp.get("flags", 0)) & 16):
                            bold_chars += n
                _flush_sup()
                joined_ln = "".join(spans_text).strip()
                if joined_ln:
                    lines_out.append(joined_ln)
            raw_text = "\n".join(lines_out).strip()
            if not raw_text:
                continue
            dom_fs = fs_weights.most_common(1)[0][0] if fs_weights else 10.0
            is_bold = total_chars > 0 and (bold_chars / total_chars) >= 0.55
            norm_t = normalize_whitespace(raw_text)

            # Running header/footer, page number, and vertical margin stamp detection
            is_hf = False
            bw = max(1.0, bb[2] - bb[0])
            bh = max(1.0, bb[3] - bb[1])
            is_vertical_margin = (bb[2] < 44.0 or bb[0] > pw - 40.0) and bh > bw * 2.4
            is_page_num = bool(re.match(r"^\d{1,4}$", norm_t)) and (bb[3] < ph * 0.10 or bb[1] > ph * 0.90)
            is_venue_footer = (bb[1] > ph * 0.90 or bb[3] < ph * 0.08) and len(norm_t) < 220 and (
                len(lines_out) <= 3
                and not CAPTION_FIG_RE.match(norm_t)
                and not CAPTION_TAB_RE.match(norm_t)
                and (
                    len(lines_out) == 1
                    or bool(re.search(r"(?:Proceedings\s+of|Nature\s+Communications|©|Copyright|arXiv:|DOI:|https?://|pages?\s+\d|Vol\.\s*\d)", norm_t, re.I))
                )
            )
            if is_vertical_margin or is_page_num or is_venue_footer:
                is_hf = True
                stripped_hf.append({"page": pno, "bbox": bb, "text": norm_t[:140]})

            # Mark whether block lies inside a detected figure/diagram zone (filtered after body_fs is estimated)
            in_fig_zone = (
                not is_hf
                and not CAPTION_FIG_RE.match(norm_t)
                and not CAPTION_TAB_RE.match(norm_t)
                and not HEADING_RE.match(norm_t)
                and any(_bbox_overlap_ratio(bb, fz) > 0.50 for fz in figure_zones)
            )

            in_table = any(_bbox_overlap_ratio(bb, tbb) > 0.55 for tbb in table_bboxes)
            page_blocks.append({
                "page": pno,
                "bbox": bb,
                "raw_text": raw_text,
                "font_size": dom_fs,
                "is_bold": is_bold,
                "is_hf": is_hf,
                "in_fig_zone": in_fig_zone,
                "in_table": in_table,
                "text_source": "native",
            })

        # Anomaly 3: Detect image-only tables and image-only formulas
        image_anomalies_by_page[pno] = []
        for ibb in img_bboxes:
            w = ibb[2] - ibb[0]
            h = ibb[3] - ibb[1]
            if w < 35 or h < 14:
                continue
            # Count native text overlapping this image
            inside_chars = sum(
                len(pb["raw_text"]) for pb in page_blocks if _bbox_overlap_ratio(pb["bbox"], ibb) > 0.4
            )
            if inside_chars > 25:
                continue
            # Check nearby blocks for Table caption or Equation number
            nearby_table_cap = None
            nearby_eq_tag = None
            for pb in page_blocks:
                py0, py1 = pb["bbox"][1], pb["bbox"][3]
                # Table caption immediately above image (within 30pt) or immediately below (within 20pt)
                cap_above = 0 <= (ibb[1] - py1) <= 30
                cap_below = 0 <= (py0 - ibb[3]) <= 20
                if (cap_above or cap_below) and CAPTION_TAB_RE.match(normalize_whitespace(pb["raw_text"])):
                    nearby_table_cap = normalize_whitespace(pb["raw_text"])[:120]
                if abs((py0 + py1) * 0.5 - (ibb[1] + ibb[3]) * 0.5) < 25 and EQ_END_RE.search(pb["raw_text"].strip()):
                    nearby_eq_tag = pb["raw_text"].strip()
            if nearby_eq_tag:
                image_anomalies_by_page[pno].append({
                    "kind": "image_formula",
                    "page": pno,
                    "bbox": ibb,
                    "raw_text": f"[IMAGE_FORMULA: page {pno}, bbox={ibb}, tag='{nearby_eq_tag}']",
                    "related_tag": nearby_eq_tag,
                })
                anomalies.append({
                    "category": "image_only_formula",
                    "page": pno,
                    "bbox": ibb,
                    "related_tag": nearby_eq_tag,
                    "disposition": "Formula rendered as raster image; preserved anchor and tag without guessing symbols.",
                })
            elif nearby_table_cap:
                image_anomalies_by_page[pno].append({
                    "kind": "image_table",
                    "page": pno,
                    "bbox": ibb,
                    "raw_text": f"[IMAGE_TABLE: page {pno}, bbox={ibb}, caption='{nearby_table_cap}']",
                    "related_caption": nearby_table_cap,
                })
                anomalies.append({
                    "category": "image_only_table",
                    "page": pno,
                    "bbox": ibb,
                    "related_caption": nearby_table_cap,
                    "disposition": "Table rendered as raster image with no text layer; preserved anchor without guessing cells.",
                })

        all_raw_blocks.extend(page_blocks)

    doc.close()

    body_fs = _estimate_body_font_size(all_raw_blocks)
    # Filter diagram/flowchart labels inside figure zones using body_fs and box width
    for b in all_raw_blocks:
        if b.get("in_fig_zone") and not b.get("is_hf"):
            pw_b = page_meta.get(b["page"], {}).get("width", 612.0)
            bw_b = b["bbox"][2] - b["bbox"][0]
            if b.get("font_size", body_fs) <= body_fs * 0.86 or bw_b < pw_b * 0.28 or len(b["raw_text"]) <= 45:
                b["is_hf"] = True
                stripped_hf.append({"page": b["page"], "bbox": b["bbox"], "text": f"[fig_label] {normalize_whitespace(b['raw_text'])[:80]}"})

    full_corpus = "\n".join(b["raw_text"] for b in all_raw_blocks if not b.get("is_hf"))

    # Per-page reading order + classification + cross-column/cross-page stitching
    segments: list[dict[str, Any]] = []
    current_section = "Front Matter"
    in_references = False
    last_body_para_idx: int | None = None
    seg_counter = 0

    def next_seg_id(prefix: str = "P") -> str:
        nonlocal seg_counter
        seg_counter += 1
        return f"{prefix}{seg_counter:03d}"

    for pno in pages_to_read:
        pw = page_meta.get(pno, {}).get("width", 612.0)
        p_blocks = [b for b in all_raw_blocks if b["page"] == pno and not b.get("is_hf") and not b.get("in_table")]
        ordered, ncols = _sort_page_blocks_reading_order(p_blocks, pw)
        page_meta[pno]["columns"] = ncols

        for blk in ordered:
            if blk.get("is_placeholder"):
                seg = {
                    "seg_id": next_seg_id("ANOM"),
                    "kind": blk.get("placeholder_kind", "missing_text_layer"),
                    "section": current_section,
                    "raw_text": blk["raw_text"],
                    "text": blk["raw_text"],
                    "source_spans": [{"page": pno, "column": blk.get("column", 0), "bbox": blk["bbox"]}],
                    "text_source": blk.get("text_source", "missing_text_layer"),
                    "stitched": False,
                    "needs_manual_review": True,
                }
                segments.append(seg)
                continue

            kind = _classify_block(blk, body_fs, pw, in_references)
            blk["kind"] = kind
            blk["section"] = current_section

            if kind == "heading":
                clean_h, _ = repair_line_breaks(blk["raw_text"], corpus=full_corpus)
                current_section = clean_h[:100]
                if REF_SECTION_RE.match(clean_h):
                    in_references = True
                last_body_para_idx = None
                segments.append({
                    "seg_id": next_seg_id("H"),
                    "kind": "heading",
                    "section": current_section,
                    "raw_text": blk["raw_text"],
                    "text": clean_h,
                    "source_spans": [{"page": pno, "column": blk["column"], "bbox": blk["bbox"]}],
                    "text_source": blk.get("text_source", "native"),
                    "stitched": False,
                })
                continue

            if kind == "reference":
                ref_entries, ref_anoms = _parse_reference_entries(blk["raw_text"], pno, blk["bbox"])
                anomalies.extend(ref_anoms)
                for re_item in ref_entries:
                    segments.append({
                        "seg_id": next_seg_id("REF"),
                        "kind": "reference",
                        "section": current_section,
                        "raw_text": re_item["raw_text"],
                        "text": re_item["raw_text"],
                        "ref_status": re_item["ref_status"],
                        "source_spans": [{"page": pno, "column": blk["column"], "bbox": blk["bbox"]}],
                        "text_source": blk.get("text_source", "native"),
                        "stitched": False,
                        "needs_manual_review": re_item["ref_status"] != "parsed",
                    })
                continue

            # Check cross-column / cross-page stitching against the most recent open paragraph
            if kind == "paragraph" and last_body_para_idx is not None:
                prev_seg = segments[last_body_para_idx]
                stitch_type = _can_stitch(prev_seg, blk)
                if stitch_type:
                    combined_raw = prev_seg["raw_text"] + "\n" + blk["raw_text"]
                    cleaned, joins = repair_line_breaks(combined_raw, corpus=full_corpus)
                    prev_seg["raw_text"] = combined_raw
                    prev_seg["text"] = cleaned
                    prev_seg["source_spans"].append({"page": pno, "column": blk["column"], "bbox": blk["bbox"]})
                    prev_seg["stitched"] = True
                    prev_seg["stitch_type"] = stitch_type
                    prev_seg["hyphen_joins"] = (prev_seg.get("hyphen_joins") or []) + joins
                    continue

            cleaned, joins = repair_line_breaks(blk["raw_text"], corpus=full_corpus)
            # Merge consecutive page-1 title lines (e.g. 2-line centered paper titles) into one TITLE segment
            if kind == "title" and segments and segments[-1]["kind"] == "title" and segments[-1]["source_spans"][-1]["page"] == pno:
                prev_t = segments[-1]
                prev_t["raw_text"] = prev_t["raw_text"] + "\n" + blk["raw_text"]
                prev_t["text"] = normalize_whitespace(prev_t["text"] + " " + cleaned)
                prev_t["source_spans"].append({"page": pno, "column": blk["column"], "bbox": blk["bbox"]})
                continue
            prefix = {
                "title": "TITLE",
                "figure_caption": "FIGCAP",
                "table_caption": "TABCAP",
                "equation": "EQ",
                "footnote": "FN",
            }.get(kind, "P")
            seg_obj: dict[str, Any] = {
                "seg_id": next_seg_id(prefix),
                "kind": "abstract" if (kind == "paragraph" and "abstract" in current_section.lower()) else kind,
                "section": current_section,
                "raw_text": blk["raw_text"],
                "text": cleaned,
                "source_spans": [{"page": pno, "column": blk["column"], "bbox": blk["bbox"]}],
                "text_source": blk.get("text_source", "native"),
                "stitched": False,
            }
            if joins:
                seg_obj["hyphen_joins"] = joins
            if blk.get("is_blurry"):
                seg_obj["needs_manual_review"] = True
                seg_obj["review_reason"] = "blurry_scan"
            segments.append(seg_obj)
            if kind == "paragraph":
                last_body_para_idx = len(segments) - 1

        # Append structured table segments extracted on this page
        for tseg in table_segments_by_page.get(pno, []):
            segments.append({
                "seg_id": next_seg_id("TBLH" if tseg["kind"] == "table_header" else "TBLR"),
                "kind": tseg["kind"],
                "section": current_section,
                "raw_text": tseg["raw_text"],
                "text": tseg["raw_text"],
                "table_index": tseg.get("table_index"),
                "row_index": tseg.get("row_index"),
                "source_spans": [{"page": pno, "column": -1, "bbox": tseg["bbox"]}],
                "text_source": "native_table",
                "stitched": False,
            })

        # Append image-only formula/table placeholders on this page
        for iseg in image_anomalies_by_page.get(pno, []):
            segments.append({
                "seg_id": next_seg_id("IMGF" if iseg["kind"] == "image_formula" else "IMGT"),
                "kind": iseg["kind"],
                "section": current_section,
                "raw_text": iseg["raw_text"],
                "text": iseg["raw_text"],
                "source_spans": [{"page": pno, "column": -1, "bbox": iseg["bbox"]}],
                "text_source": "image_only",
                "stitched": False,
                "needs_manual_review": True,
                "review_reason": iseg["kind"],
            })

    # Post-pass: enrich with sentence counts, language profile, garbled/truncation anomalies
    for seg in segments:
        seg["sentences"] = split_sentences(seg["text"])
        seg["sentence_count"] = len(seg["sentences"])
        lp = detect_language_profile(seg["text"])
        seg["language_profile"] = lp
        if lp["is_mixed"]:
            anomalies.append({
                "category": "language_mixed",
                "seg_id": seg["seg_id"],
                "page": seg["source_spans"][0]["page"],
                "scripts": lp["scripts"],
                "disposition": "Mixed-language segment detected; preserve foreign/target-language spans verbatim with explicit notes.",
            })
        if lp["garbled_count"] > 0:
            seg["needs_manual_review"] = True
            anomalies.append({
                "category": "source_truncated",
                "seg_id": seg["seg_id"],
                "page": seg["source_spans"][0]["page"],
                "reason": f"garbled_or_cid_chars:{lp['garbled_count']}",
                "disposition": "Detected replacement/CID characters; marked uncertain without guessing missing glyphs.",
            })

    # Detect abrupt end-of-document truncation on last prose paragraph (only when reading to final page)
    prose_segs = [s for s in segments if s["kind"] in ("paragraph", "abstract")]
    if prose_segs and (total_pages in pages_to_read):
        last_p = prose_segs[-1]
        if last_p["text"] and not last_p["text"].rstrip().endswith(TERMINAL_PUNCT):
            last_p["needs_manual_review"] = True
            anomalies.append({
                "category": "source_truncated",
                "seg_id": last_p["seg_id"],
                "page": last_p["source_spans"][-1]["page"],
                "reason": "abrupt_end_without_terminal_punctuation",
                "excerpt": last_p["text"][-100:],
                "disposition": "Last prose paragraph ends mid-sentence; translate intact text and tag [SOURCE_TRUNCATED].",
            })

    return {
        "backend": "pymupdf",
        "status": "ok",
        "page_count": total_pages,
        "pages_processed": pages_to_read,
        "body_font_size": body_fs,
        "page_meta": page_meta,
        "segments": segments,
        "anomalies": anomalies,
        "stripped_headers_footers": stripped_hf,
    }


def _extract_with_fallback(pdf_path: Path, page_spec: str | None) -> dict[str, Any]:
    """Fallback PDF extraction using pypdf or pdftotext CLI when PyMuPDF is absent."""
    pages_text: list[tuple[int, str]] = []
    backend = "none"
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(pdf_path))
        total = len(reader.pages)
        for pno in parse_page_spec(page_spec, total):
            pages_text.append((pno, reader.pages[pno - 1].extract_text() or ""))
        backend = "pypdf"
    except Exception:
        pdftotext = shutil.which("pdftotext")
        if pdftotext:
            res = subprocess.run([pdftotext, "-layout", str(pdf_path), "-"], capture_output=True, text=True, timeout=60)
            if res.returncode == 0:
                raw_pages = res.stdout.split("\x0c")
                total = max(1, len([p for p in raw_pages if p.strip()]))
                for pno in parse_page_spec(page_spec, total):
                    if pno - 1 < len(raw_pages):
                        pages_text.append((pno, raw_pages[pno - 1]))
                backend = "pdftotext"

    if backend == "none":
        return {
            "backend": "none",
            "status": "error",
            "error": "no_pdf_backend_available",
            "page_count": 0,
            "pages_processed": [],
            "segments": [],
            "anomalies": [{
                "category": "source_truncated",
                "page": None,
                "reason": "no_pdf_backend_installed",
                "disposition": "Neither PyMuPDF, pypdf, nor pdftotext is installed.",
            }],
            "stripped_headers_footers": [],
        }

    segments: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    seg_idx = 0
    for pno, ptxt in pages_text:
        if len(ptxt.strip()) < 30:
            anomalies.append({
                "category": "missing_text_layer",
                "page": pno,
                "disposition": "Page has <30 native chars under fallback backend.",
            })
            continue
        for para in re.split(r"\n\s*\n", ptxt):
            clean, _ = repair_line_breaks(para)
            if not clean:
                continue
            seg_idx += 1
            segments.append({
                "seg_id": f"P{seg_idx:03d}",
                "kind": "paragraph",
                "section": "Document",
                "raw_text": para.strip(),
                "text": clean,
                "sentences": split_sentences(clean),
                "sentence_count": len(split_sentences(clean)),
                "source_spans": [{"page": pno, "column": 0, "bbox": None}],
                "text_source": backend,
                "stitched": False,
                "language_profile": detect_language_profile(clean),
            })

    return {
        "backend": backend,
        "status": "ok",
        "page_count": len(pages_text),
        "pages_processed": [p for p, _ in pages_text],
        "segments": segments,
        "anomalies": anomalies,
        "stripped_headers_footers": [],
    }
