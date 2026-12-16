"""Cover or strip common PDF watermarks: regions, text glyphs, stamps, and heuristics."""

from __future__ import annotations

import re

import pymupdf

from app.pdf.ops import visual_to_cropbox

_AUTO_PHRASES = (
    "水印",
    "样本",
    "样张",
    "机密",
    "内部资料",
    "仅供参考",
    "试用水印",
    "draft",
    "copy",
    "confidential",
    "sample",
    "do not copy",
)

_DOC_WATERMARK_PHRASES = (
    "仅限",
    "此件",
    "截图",
    "拍照",
    "无效",
    "粤省事",
    "应用端",
    "生成时间",
    "有效期",
    "id：",
    "id:",
)

_WATERMARK_PHRASES = tuple(dict.fromkeys((*_AUTO_PHRASES, *_DOC_WATERMARK_PHRASES)))

_BODY_MAX_SIZE = 11.5
_DIAGONAL_DIR_MIN = 0.35
_MIN_REDACT_AREA = 2.0


def parse_keywords(raw: str) -> list[str]:
    parts = [piece.strip() for piece in re.split(r"[,，;；\s]+", raw) if piece.strip()]
    return list(dict.fromkeys(parts))


def redact_regions(page: pymupdf.Page, visuals: list[pymupdf.Rect]) -> int:
    """Paint white over a user-drawn box. Used for image or vector marks."""
    if not visuals:
        return 0
    added = 0
    for visual in visuals:
        target = visual_to_cropbox(page, visual)
        if target.is_empty or target.width < 4 or target.height < 4:
            continue
        padded = pymupdf.Rect(
            target.x0 - 1.0,
            target.y0 - 1.0,
            target.x1 + 1.0,
            target.y1 + 1.0,
        ) & pymupdf.Rect(page.mediabox)
        if padded.is_empty:
            continue
        page.add_redact_annot(padded, fill=(1, 1, 1))
        added += 1
    if added:
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
    return added


def remove_annotation_watermarks(page: pymupdf.Page) -> int:
    removed = 0
    to_delete: list[pymupdf.Annot] = []
    for annot in page.annots() or []:
        kind = annot.type[0] if annot.type else 0
        info = annot.info or {}
        content = (info.get("content") or "").casefold()
        title = (info.get("title") or "").casefold()
        stamp_types = {pymupdf.PDF_ANNOT_STAMP}
        watermark_type = getattr(pymupdf, "PDF_ANNOT_WATERMARK", None)
        if watermark_type is not None:
            stamp_types.add(watermark_type)
        if kind in stamp_types:
            to_delete.append(annot)
            continue
        if kind == pymupdf.PDF_ANNOT_FREE_TEXT and (
            "watermark" in content or "水印" in content or "样本" in content
        ):
            to_delete.append(annot)
            continue
        if "watermark" in title or "水印" in title:
            to_delete.append(annot)
    for annot in to_delete:
        page.delete_annot(annot)
        removed += 1
    return removed


def suggest_watermark_regions(page: pymupdf.Page) -> list[pymupdf.Rect]:
    regions: list[pymupdf.Rect] = []
    body_size = _body_font_size(page)
    for line in _text_lines(page):
        if not _is_watermark_line(line, body_size):
            continue
        rect = _line_bounds(line)
        if rect is not None:
            regions.append(rect * page.rotation_matrix)
    return _merge_nearby(regions)


def auto_remove_watermarks(page: pymupdf.Page) -> tuple[int, int]:
    """Returns (annotation_count, glyph_redaction_count)."""
    annotations = remove_annotation_watermarks(page)
    redacted = _remove_watermark_glyphs(page)
    return annotations, redacted


def remove_keyword_watermarks(page: pymupdf.Page, keywords: list[str]) -> int:
    if not keywords:
        return 0
    lowered = [keyword.casefold() for keyword in keywords]
    body_size = _body_font_size(page)
    protected = _protected_body_rects(page, body_size)
    rects: list[pymupdf.Rect] = []
    for line in _text_lines(page):
        if not _is_watermark_line(line, body_size):
            continue
        text = _line_text(line).casefold()
        if not any(keyword in text for keyword in lowered):
            continue
        rects.extend(_watermark_char_rects(line, body_size, protected))
    return _redact_glyphs(page, rects)


def remove_watermarks(
    page: pymupdf.Page,
    *,
    keywords: list[str] | None = None,
    auto: bool = False,
    region: pymupdf.Rect | None = None,
) -> int:
    total = 0
    if region is not None:
        total += redact_regions(page, [region])
    if keywords:
        total += remove_keyword_watermarks(page, keywords)
    if auto:
        annotations, redacted = auto_remove_watermarks(page)
        total += annotations + redacted
    return total


def _remove_watermark_glyphs(page: pymupdf.Page) -> int:
    body_size = _body_font_size(page)
    protected = _protected_body_rects(page, body_size)
    rects: list[pymupdf.Rect] = []
    for line in _text_lines(page):
        if _is_watermark_line(line, body_size):
            rects.extend(_watermark_char_rects(line, body_size, protected))
    return _redact_glyphs(page, rects)


def _redact_glyphs(page: pymupdf.Page, rects: list[pymupdf.Rect]) -> int:
    if not rects:
        return 0
    media = pymupdf.Rect(page.mediabox)
    count = 0
    for rect in rects:
        clipped = pymupdf.Rect(rect) & media
        if clipped.is_empty:
            continue
        page.add_redact_annot(clipped)
        count += 1
    if count < 1:
        return 0
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )
    return count


def _text_lines(page: pymupdf.Page) -> list[dict]:
    lines: list[dict] = []
    for block in page.get_text("rawdict").get("blocks", []):
        if block.get("type") != 0:
            continue
        lines.extend(block.get("lines", []))
    return lines


def _line_text(line: dict) -> str:
    parts: list[str] = []
    for span in line.get("spans", []):
        chars = span.get("chars")
        if chars:
            parts.append("".join(str(item.get("c") or "") for item in chars))
        else:
            parts.append(str(span.get("text") or ""))
    return "".join(parts)


def _line_bounds(line: dict) -> pymupdf.Rect | None:
    rect: pymupdf.Rect | None = None
    for span in line.get("spans", []):
        for item in span.get("chars", []) or []:
            piece = pymupdf.Rect(item.get("bbox"))
            rect = piece if rect is None else rect | piece
    return rect


def _protected_body_rects(page: pymupdf.Page, body_size: float) -> list[pymupdf.Rect]:
    protected: list[pymupdf.Rect] = []
    for line in _text_lines(page):
        if abs(line.get("dir", (1.0, 0.0))[1]) >= _DIAGONAL_DIR_MIN:
            continue
        for span in line.get("spans", []):
            size = float(span.get("size") or 0)
            color = int(span.get("color") or 0)
            if size > body_size + 1.8 or _is_watermark_ink(color, size, body_size):
                continue
            for item in span.get("chars", []) or []:
                base = pymupdf.Rect(item.get("bbox"))
                pad = max(0.8, min(1.6, size * 0.08))
                protected.append(
                    pymupdf.Rect(base.x0 - pad, base.y0 - pad, base.x1 + pad, base.y1 + pad)
                )
    return protected


def _watermark_char_rects(line: dict, body_size: float, protected: list[pymupdf.Rect]) -> list[pymupdf.Rect]:
    rects: list[pymupdf.Rect] = []
    for span in line.get("spans", []):
        if not _is_watermark_span(span, line, body_size):
            continue
        chars = span.get("chars")
        if not chars:
            _append_watermark_redacts(rects, _tight_watermark_char_rect(None, span, line), protected)
            continue
        for item in chars:
            tight = _tight_watermark_char_rect(item, span, line)
            _append_watermark_redacts(rects, tight, protected)
            if _overlaps_protected(tight, protected):
                loose = pymupdf.Rect(item.get("bbox"))
                loose = pymupdf.Rect(
                    loose.x0 - 0.35,
                    loose.y0 - 0.35,
                    loose.x1 + 0.35,
                    loose.y1 + 0.35,
                )
                _append_watermark_redacts(rects, loose, protected)
    return rects


def _append_watermark_redacts(
    rects: list[pymupdf.Rect],
    candidate: pymupdf.Rect,
    protected: list[pymupdf.Rect],
) -> None:
    if candidate.is_empty or _rect_inside_any(candidate, protected):
        return
    rects.extend(_redact_pieces_minus_protected(candidate, protected))


def _overlaps_protected(rect: pymupdf.Rect, protected: list[pymupdf.Rect]) -> bool:
    for body in protected:
        overlap = rect & body
        if overlap.is_empty:
            continue
        if overlap.width * overlap.height >= _MIN_REDACT_AREA:
            return True
    return False


def _tight_watermark_char_rect(char: dict | None, span: dict, line: dict) -> pymupdf.Rect:
    size = float(span.get("size") or 12)
    if char is not None and char.get("origin") is not None:
        origin = pymupdf.Point(char["origin"])
    else:
        base = pymupdf.Rect(span.get("bbox"))
        origin = pymupdf.Point((base.x0 + base.x1) / 2, (base.y0 + base.y1) / 2)
    direction = line.get("dir", (1.0, 0.0))
    length = (direction[0] ** 2 + direction[1] ** 2) ** 0.5 or 1.0
    dx = direction[0] / length
    dy = direction[1] / length
    perp_x = -dy
    perp_y = dx
    half_len = size * 0.32
    half_thick = size * 0.11
    points = []
    for along in (-half_len, half_len):
        for across in (-half_thick, half_thick):
            x = origin.x + dx * along + perp_x * across
            y = origin.y + dy * along + perp_y * across
            points.append((x, y))
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return pymupdf.Rect(min(xs), min(ys), max(xs), max(ys))


def _rect_inside_any(rect: pymupdf.Rect, protected: list[pymupdf.Rect]) -> bool:
    for body in protected:
        if (
            body.x0 <= rect.x0
            and body.y0 <= rect.y0
            and body.x1 >= rect.x1
            and body.y1 >= rect.y1
        ):
            return True
    return False


def _redact_pieces_minus_protected(
    rect: pymupdf.Rect,
    protected: list[pymupdf.Rect],
) -> list[pymupdf.Rect]:
    pieces = [pymupdf.Rect(rect)]
    for body in protected:
        next_pieces: list[pymupdf.Rect] = []
        for piece in pieces:
            overlap = piece & body
            if overlap.is_empty or overlap.width * overlap.height < _MIN_REDACT_AREA:
                next_pieces.append(piece)
                continue
            next_pieces.extend(_subtract_rect(piece, body))
        pieces = next_pieces
    return [
        piece
        for piece in pieces
        if not piece.is_empty and piece.width * piece.height >= _MIN_REDACT_AREA
    ]


def _subtract_rect(outer: pymupdf.Rect, inner: pymupdf.Rect) -> list[pymupdf.Rect]:
    intersection = outer & inner
    if intersection.is_empty:
        return [outer]
    strips: list[pymupdf.Rect] = []
    if outer.x0 < intersection.x0:
        strips.append(pymupdf.Rect(outer.x0, outer.y0, intersection.x0, outer.y1))
    if intersection.x1 < outer.x1:
        strips.append(pymupdf.Rect(intersection.x1, outer.y0, outer.x1, outer.y1))
    if outer.y0 < intersection.y0:
        strips.append(pymupdf.Rect(intersection.x0, outer.y0, intersection.x1, intersection.y0))
    if intersection.y1 < outer.y1:
        strips.append(pymupdf.Rect(intersection.x0, intersection.y1, intersection.x1, outer.y1))
    return strips


def _is_watermark_span(span: dict, line: dict, body_size: float) -> bool:
    size = float(span.get("size") or 0)
    color = int(span.get("color") or 0)
    if not _is_watermark_ink(color, size, body_size):
        return False
    direction = line.get("dir", (1.0, 0.0))
    if abs(direction[1]) >= _DIAGONAL_DIR_MIN:
        return True
    text = _line_text(line).casefold().replace(" ", "")
    return any(token in text for token in _WATERMARK_PHRASES)


def _is_watermark_ink(color: int, size: float, body_size: float) -> bool:
    if size < max(body_size + 2.0, 11.0):
        return False
    return _is_gray_ink(color)


def _body_font_size(page: pymupdf.Page) -> float:
    sizes: list[float] = []
    for line in _text_lines(page):
        direction = line.get("dir", (1.0, 0.0))
        if abs(direction[1]) >= _DIAGONAL_DIR_MIN:
            continue
        for span in line.get("spans", []):
            size = float(span.get("size") or 0)
            if size <= 0:
                continue
            color = int(span.get("color") or 0)
            if size > 12.0 and _is_gray_ink(color):
                continue
            sizes.append(size)
    if not sizes:
        return _BODY_MAX_SIZE
    sizes.sort()
    return sizes[len(sizes) // 2]


def _is_watermark_line(line: dict, body_size: float) -> bool:
    spans = line.get("spans", [])
    if not spans:
        return False
    text = _line_text(line)
    if not text.strip():
        return False
    direction = line.get("dir", (1.0, 0.0))
    size = max(float(span.get("size") or 0) for span in spans)
    color = int(spans[0].get("color") or 0)
    compact = text.casefold().replace(" ", "")
    phrase_hit = any(token in compact for token in _WATERMARK_PHRASES)
    diagonal = abs(direction[1]) >= _DIAGONAL_DIR_MIN
    gray = _is_gray_ink(color)
    larger_than_body = size >= max(body_size + 2.0, 11.0)
    very_large = size >= 18.0

    if diagonal and larger_than_body and (gray or phrase_hit):
        return True
    if phrase_hit and very_large and gray:
        return True
    return False


def _is_gray_ink(color: int) -> bool:
    red = (color >> 16) & 255
    green = (color >> 8) & 255
    blue = color & 255
    peak = max(red, green, blue)
    if peak < 70 or peak > 210:
        return False
    return max(red, green, blue) - min(red, green, blue) <= 60


def _merge_nearby(rects: list[pymupdf.Rect], gap: float = 6.0) -> list[pymupdf.Rect]:
    if not rects:
        return []
    merged = [pymupdf.Rect(rect) for rect in rects]
    changed = True
    while changed:
        changed = False
        result: list[pymupdf.Rect] = []
        while merged:
            current = merged.pop()
            grown = False
            for index, other in enumerate(result):
                expanded = pymupdf.Rect(
                    other.x0 - gap,
                    other.y0 - gap,
                    other.x1 + gap,
                    other.y1 + gap,
                )
                if expanded.intersects(current):
                    result[index] = other | current
                    changed = True
                    grown = True
                    break
            if not grown:
                result.append(current)
        merged = result
    return merged