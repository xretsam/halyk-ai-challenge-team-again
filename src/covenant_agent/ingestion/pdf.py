"""PyMuPDF wrappers: raw text extraction (for anchors) and page rendering
(for OCR), with content-hash-keyed render caching.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from PIL import Image

from covenant_agent.common.config import OCR_RENDER_DPI, RENDERS_CACHE_DIR
from covenant_agent.common.exceptions import DocumentExtractionError

# Defensive limits (THREAT_MODEL.md: malformed/zip-bomb PDF).
MAX_PAGES = 60
MAX_FILE_BYTES = 50 * 1024 * 1024  # 50MB


@dataclass(frozen=True)
class NativeTextBlock:
    """One text block returned by the PDF's embedded text layer."""

    block_index: int
    text: str
    bounding_box: tuple[float, float, float, float]


@dataclass(frozen=True)
class NativeTextPage:
    """Native text blocks on a physical, one-based PDF page."""

    page_number: int
    blocks: tuple[NativeTextBlock, ...]


def _fitz() -> Any:
    try:
        import fitz
    except ImportError as exc:
        raise DocumentExtractionError(
            "PyMuPDF is not installed; install the document/PDF dependencies"
        ) from exc
    return fitz


def _image_module() -> Any:
    try:
        from PIL import Image
    except ImportError as exc:
        raise DocumentExtractionError(
            "Pillow is not installed; install the document/PDF dependencies"
        ) from exc
    return Image


def _open(pdf_path: Path) -> Any:
    if pdf_path.stat().st_size > MAX_FILE_BYTES:
        raise DocumentExtractionError(f"{pdf_path.name} exceeds size limit; refusing to process")
    try:
        doc = _fitz().open(pdf_path)
    except DocumentExtractionError:
        raise
    except Exception as exc:
        raise DocumentExtractionError(f"could not open {pdf_path.name}: {exc}") from exc
    if doc.page_count > MAX_PAGES:
        doc.close()
        raise DocumentExtractionError(
            f"{pdf_path.name} has {doc.page_count} pages, exceeds limit; refusing to process"
        )
    return doc


def raw_text_pages(pdf_path: Path) -> tuple[str, ...]:
    """Return the native text layer without discarding page boundaries."""

    with _open(pdf_path) as doc:
        return tuple(page.get_text() for page in doc)


def raw_text(pdf_path: Path) -> str:
    """Concatenated raw text layer across all pages (Cyrillic garbled, Latin
    anchors intact -- see ingestion/anchors.py).
    """
    return "".join(raw_text_pages(pdf_path))


def native_text_pages(pdf_path: Path) -> tuple[NativeTextPage, ...]:
    """Extract sorted text blocks with their native PDF bounding boxes."""

    pages: list[NativeTextPage] = []
    with _open(pdf_path) as doc:
        for page_index, page in enumerate(doc):
            blocks: list[NativeTextBlock] = []
            for block_index, block in enumerate(page.get_text("blocks", sort=True)):
                # PyMuPDF block type 0 is text; image blocks do not carry a
                # usable text span and are represented by OCR when needed.
                if len(block) > 6 and block[6] != 0:
                    continue
                blocks.append(
                    NativeTextBlock(
                        block_index=block_index,
                        text=str(block[4]),
                        bounding_box=(
                            float(block[0]),
                            float(block[1]),
                            float(block[2]),
                            float(block[3]),
                        ),
                    )
                )
            pages.append(
                NativeTextPage(page_number=page_index + 1, blocks=tuple(blocks))
            )
    return tuple(pages)


def page_count(pdf_path: Path) -> int:
    with _open(pdf_path) as doc:
        return doc.page_count


def render_page(
    pdf_path: Path, page_index: int, content_hash: str, dpi: int = OCR_RENDER_DPI
) -> "Image.Image":
    """Render one page to a PIL Image, cached on disk by content hash so
    re-runs never re-render an unchanged document.
    """
    cache_dir = RENDERS_CACHE_DIR / content_hash
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"page_{page_index:03d}_{dpi}dpi.png"
    image = _image_module()

    if cache_path.is_file():
        return image.open(cache_path).convert("RGB")

    with _open(pdf_path) as doc:
        if page_index >= doc.page_count:
            raise DocumentExtractionError(
                f"page {page_index} out of range for {pdf_path.name} ({doc.page_count} pages)"
            )
        pix = doc[page_index].get_pixmap(dpi=dpi)
        png_bytes = pix.tobytes("png")

    # Publish atomically: concurrent workers may render the same page, and
    # a reader must never open a half-written image.
    temporary = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(png_bytes)
    os.replace(temporary, cache_path)
    return image.open(io.BytesIO(png_bytes)).convert("RGB")
