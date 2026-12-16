"""Build a PDF from image files, one picture per page, in the given order."""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from app.pdf.impose import A4, mm_to_pt
from app.pdf.ops import PdfError

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
_A4_MARGIN = mm_to_pt(8)
_NATIVE_DPI = 96.0
_MAX_PAGE_PT = 14400.0


def images_in_folder(folder: str) -> list[str]:
    """Image files sitting directly in this folder, ordered by name."""
    root = Path(folder)
    files = [path for path in root.iterdir() if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES]
    files.sort(key=lambda path: natural_sort_key(path.name))
    return [str(path) for path in files]


def images_to_pdf(paths: list[str], *, layout: str = "a4") -> bytes:
    """One page per image. ``a4`` fits the picture on A4; ``native`` uses the pixel size."""
    if not paths:
        raise PdfError("先添加图片")
    if layout not in {"a4", "native"}:
        raise PdfError("页面方式无效")
    doc = pymupdf.open()
    try:
        for path in paths:
            _add_image_page(doc, path, layout)
        return doc.tobytes(garbage=3, deflate=True)
    finally:
        doc.close()


def _add_image_page(doc: pymupdf.Document, path: str, layout: str) -> None:
    name = Path(path).name
    try:
        pixmap = pymupdf.Pixmap(path)
    except Exception as exc:
        raise PdfError(f"无法读取图片：{name}") from exc
    width = pixmap.width
    height = pixmap.height
    pixmap = None
    if width < 1 or height < 1:
        raise PdfError(f"图片尺寸无效：{name}")
    if layout == "native":
        page_width, page_height = _native_page_size(width, height)
        page = doc.new_page(width=page_width, height=page_height)
        target = page.rect
    else:
        landscape = width > height
        paper = pymupdf.Rect(0, 0, A4.height, A4.width) if landscape else pymupdf.Rect(A4)
        page = doc.new_page(width=paper.width, height=paper.height)
        box = pymupdf.Rect(
            _A4_MARGIN,
            _A4_MARGIN,
            paper.width - _A4_MARGIN,
            paper.height - _A4_MARGIN,
        )
        target = _fit_rect(width, height, box)
    try:
        page.insert_image(target, filename=path, keep_proportion=False)
    except Exception as exc:
        raise PdfError(f"无法放入图片：{name}") from exc


def _native_page_size(width: int, height: int) -> tuple[float, float]:
    page_width = width * 72.0 / _NATIVE_DPI
    page_height = height * 72.0 / _NATIVE_DPI
    longest = max(page_width, page_height)
    if longest > _MAX_PAGE_PT:
        scale = _MAX_PAGE_PT / longest
        page_width *= scale
        page_height *= scale
    return page_width, page_height


def _fit_rect(image_width: int, image_height: int, box: pymupdf.Rect) -> pymupdf.Rect:
    scale = min(box.width / image_width, box.height / image_height)
    placed_width = image_width * scale
    placed_height = image_height * scale
    x = box.x0 + (box.width - placed_width) / 2
    y = box.y0 + (box.height - placed_height) / 2
    return pymupdf.Rect(x, y, x + placed_width, y + placed_height)


def natural_sort_key(name: str) -> list[int | str]:
    return [int(piece) if piece.isdigit() else piece.casefold() for piece in re.split(r"(\d+)", name)]
