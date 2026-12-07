"""Cover or strip common PDF watermarks: regions, text hits, stamps, and heuristics."""

from __future__ import annotations

import re

import pymupdf

from app.pdf.ops import visual_to_cropbox
from app.pdf.text_edit import list_spans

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

_LIGHT_RGB_MIN = 150
_LIGHT_RGB_SPREAD = 45
_LARGE_FONT = 20.0
_CENTER_RATIO = 0.22


def parse_keywords(raw: str) -> list[str]:
    parts = [piece.strip() for piece in re.split(r"[,，;；\s]+", raw) if piece.strip()]
    return list(dict.fromkeys(parts))


def redact_regions(page: pymupdf.Page, visuals: list[pymupdf.Rect]) -> int:
    """Paint white over page areas drawn like the preview crop tool."""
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


def find_keyword_regions(page: pymupdf.Page, keywords: list[str]) -> list[pymupdf.Rect]:
    if not keywords:
        return []
    rects: list[pymupdf.Rect] = []
    for keyword in keywords:
        hits = page.search_for(keyword)
        if not hits and keyword.casefold() != keyword:
            hits = page.search_for(keyword.casefold())
        for hit in hits:
            visual = pymupdf.Rect(hit) * page.rotation_matrix
            rects.append(visual)
    return _merge_nearby(rects)


def suggest_watermark_regions(page: pymupdf.Page) -> list[pymupdf.Rect]:
    page_rect = pymupdf.Rect(page.rect)
    if page_rect.is_empty:
        return []
    cx = (page_rect.x0 + page_rect.x1) / 2
    cy = (page_rect.y0 + page_rect.y1) / 2
    limit = min(page_rect.width, page_rect.height) * _CENTER_RATIO

    rects: list[pymupdf.Rect] = []
    for span in list_spans(page):
        text = (span.get("text") or "").strip()
        if not text:
            continue
        display = pymupdf.Rect(span["display"])
        size = float(span.get("size") or 0)
        color = int(span.get("color") or 0)
        center = display.center
        near_center = abs(center.x - cx) <= limit and abs(center.y - cy) <= limit
        phrase_hit = any(token in text.casefold() for token in _AUTO_PHRASES)
        large = size >= _LARGE_FONT
        gray = _is_light_ink(color)
        if phrase_hit or (near_center and large) or (gray and large and len(text) >= 2):
            rects.append(display)
    return _merge_nearby(rects)


def auto_remove_watermarks(page: pymupdf.Page) -> tuple[int, int]:
    """Returns (annotation_count, redacted_region_count)."""
    annotations = remove_annotation_watermarks(page)
    regions = suggest_watermark_regions(page)
    redacted = redact_regions(page, regions)
    return annotations, redacted


def remove_keyword_watermarks(page: pymupdf.Page, keywords: list[str]) -> int:
    regions = find_keyword_regions(page, keywords)
    return redact_regions(page, regions)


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


def _is_light_ink(color: int) -> bool:
    red = (color >> 16) & 255
    green = (color >> 8) & 255
    blue = color & 255
    if max(red, green, blue) < _LIGHT_RGB_MIN:
        return False
    return max(red, green, blue) - min(red, green, blue) <= _LIGHT_RGB_SPREAD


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