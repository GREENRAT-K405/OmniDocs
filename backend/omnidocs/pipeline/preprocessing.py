"""Preprocessing stage: turn a stored file into upright, readable page images.

It also copies the text out of digital PDF pages, so they can skip OCR, and measures image
quality. The text decision is made for each page, because one PDF can mix digital and scanned
pages. When in doubt a page goes to OCR: that costs a little time, but bad text costs accuracy.

Only safe steps happen here, the ones that suit every file. Fixes that could damage a good
image (straightening, shadow removal, cropping) belong after OCR, when we know a page is hard
to read. The original file is never changed.

Try it:  uv run python -m omnidocs.pipeline.preprocessing receipt.jpg
"""

import ctypes
import math
import os
import sys
import tempfile
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageFile, ImageOps

from omnidocs.pipeline.intake import Accepted, Rejected, intake

# The shorter side is limited, not the longer one: a long receipt must keep its width, or the
# print becomes too small to read. 1500 is a starting guess, to be tested on real receipts.
SHORT_SIDE = 1500
MAX_PAGE_PIXELS = 40_000_000  # protects memory from extreme page shapes
MAX_PAGES = 50

# When to trust the text inside a PDF page
SCAN_COVERAGE = 0.5  # images over this share of the page mean it is probably a scan
MIN_TEXT_CHARS = 20
MAX_BAD_CHARS = 0.05

Box = tuple[float, float, float, float]  # left, top, right, bottom


@dataclass(frozen=True)
class TextLine:
    text: str
    box: Box  # in pixels of the saved page image
    confidence: float | None = None  # 0 to 1 from OCR; None for text copied from a PDF
    slope: float = 0.0  # how far the text drops for each pixel to the right; 0 is level


@dataclass(frozen=True)
class Quality:
    """Raw measurements only. Cut-offs for "bad" will come from real receipts."""

    sharpness: float  # low means blurry
    brightness: float  # 0 is black, 255 is white
    contrast: float  # 0 to 255; low means faded
    short_side: int  # pixels; low means little detail


@dataclass(frozen=True)
class Page:
    number: int  # starts at 1, and matches the page in the original file
    image_path: Path
    width: int
    height: int
    quality: Quality
    text: tuple[TextLine, ...] | None  # None means the page needs OCR
    ocr_reason: str | None  # why it needs OCR


@dataclass(frozen=True)
class _Loaded:
    image: Image.Image
    text: tuple[TextLine, ...] | None = None  # boxes as fractions of the page, 0 to 1
    ocr_reason: str | None = "it is an image"


@dataclass(frozen=True)
class Prepared:
    pages: tuple[Page, ...]  # empty if no page could be read
    warnings: tuple[str, ...]


def prepare(file: Accepted, improve: bool = True) -> Prepared:
    """Save page_1.png, page_2.png, ... beside the original.

    Without `improve` the pages are only drawn. That is for measuring what this stage is worth.
    """
    folder = file.stored_path.parent
    pages, warnings = [], list(file.warnings)

    for number, load in load_pages(file):
        try:
            loaded = load()
            if improve:
                image = shrink(clean(loaded.image))
            else:
                loaded = _Loaded(loaded.image, None, "preprocessing is off")
                image = loaded.image.convert("RGB")
        except (pdfium.PdfiumError, OSError, SyntaxError, ValueError):
            warnings.append(f"Page {number} is damaged and was skipped.")
            continue
        path = folder / f"page_{number}.png"
        _save(image, path)
        text = loaded.text and tuple(_to_pixels(line, image) for line in loaded.text)
        pages.append(
            Page(number, path, image.width, image.height, measure(image), text, loaded.ocr_reason)
        )

    if file.pages > MAX_PAGES:
        warnings.append(f"Only the first {MAX_PAGES} of {file.pages} pages were used.")
    return Prepared(tuple(pages), tuple(warnings))


def load_pages(file: Accepted) -> Iterator[tuple[int, Callable[[], _Loaded]]]:
    """Give each page number with a function that loads it.

    Loading is delayed so that one page is in memory at a time, and so that a broken page
    fails on its own without stopping the others.
    """
    count = min(file.pages, MAX_PAGES)
    if file.kind == "pdf":
        doc = pdfium.PdfDocument(file.stored_path)
        try:
            doc.init_forms()  # without this, text typed into form fields is not drawn
            for i in range(count):
                yield i + 1, lambda i=i: _load_pdf_page(doc, i)
        finally:
            doc.close()
    else:
        for i in range(count):
            yield i + 1, lambda i=i: _Loaded(_load_frame(file.stored_path, i))


def clean(image: Image.Image) -> Image.Image:
    """Upright, 8-bit RGB, on a white background."""
    image = ImageOps.exif_transpose(image)  # follow the phone's "rotate me" note

    if image.mode.startswith("I"):  # 16-bit grey: scale it, as converting would turn it white
        values = np.asarray(image).astype(np.float64)
        if values.max() > 255:
            values = values / 257
        image = Image.fromarray(values.clip(0, 255).astype(np.uint8))

    if image.has_transparency_data:  # transparent areas would otherwise turn black
        image = image.convert("RGBA")
        white = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(white, image)

    return image.convert("RGB")


def shrink(image: Image.Image) -> Image.Image:
    """Make a large image smaller. Small images are never enlarged."""
    scale = min(1.0, _scale_for(image.width, image.height))
    if scale == 1.0:
        return image
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.Resampling.LANCZOS)


def measure(image: Image.Image) -> Quality:
    grey = np.asarray(image.convert("L"))
    # Print can cover under 1% of a clean page, so look at the very darkest pixels.
    dark, light = np.percentile(grey, (0.1, 99))
    return Quality(
        # The Laplacian reacts to edges, and a blurry image has few strong ones.
        sharpness=round(float(cv2.Laplacian(grey, cv2.CV_64F).var()), 1),
        brightness=round(float(grey.mean()), 1),
        contrast=round(float(light - dark), 1),
        short_side=min(image.size),
    )


def _scale_for(width: float, height: float) -> float:
    by_side = SHORT_SIDE / min(width, height)
    by_pixels = math.sqrt(MAX_PAGE_PIXELS / (width * height))
    return min(by_side, by_pixels)


def _load_pdf_page(doc: pdfium.PdfDocument, index: int) -> _Loaded:
    page = doc[index]
    try:
        # The scale is worked out before drawing, so a huge page never fills the memory.
        image = page.render(scale=_scale_for(*page.get_size())).to_pil()
        try:
            text, reason = _usable_text(page)
        except pdfium.PdfiumError:
            text, reason = None, "its text could not be read"
        return _Loaded(image, text, reason)
    finally:
        page.close()


def _usable_text(page: pdfium.PdfPage) -> tuple[tuple[TextLine, ...] | None, str | None]:
    """The page's own text if it can be trusted, otherwise None and the reason."""
    if _image_coverage(page) >= SCAN_COVERAGE:
        return None, "it looks like a scan"  # any text inside is another program's OCR
    if _has_annotations(page):
        return None, "it has form fields or notes"  # visible, but missing from the page text
    if not _is_upright(page):
        return None, "its text is not upright"  # the repair step after OCR handles rotation
    lines = _read_lines(page)
    text = "".join(line.text for line in lines)
    if len(text.replace(" ", "")) < MIN_TEXT_CHARS:
        return None, "it has little or no text"
    if _looks_garbled(text):
        return None, "its text is garbled"
    return lines, None


def _image_coverage(page: pdfium.PdfPage) -> float:
    """Share of the page covered by images. Strips are added up, as some scanners use them."""
    left, bottom, right, top = page.get_bbox()
    covered = 0.0
    for item in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]):
        box = item.get_bounds()
        group = item.container
        while group is not None:  # a grouped image is positioned relative to its group
            box = group.get_matrix().on_rect(*box)
            group = group.container
        width = min(box[2], right) - max(box[0], left)
        height = min(box[3], top) - max(box[1], bottom)
        covered += max(0.0, width) * max(0.0, height)
    return covered / ((right - left) * (top - bottom))


def _has_annotations(page: pdfium.PdfPage) -> bool:
    harmless = (pdfium_c.FPDF_ANNOT_LINK, pdfium_c.FPDF_ANNOT_POPUP)
    for i in range(pdfium_c.FPDFPage_GetAnnotCount(page)):
        note = pdfium_c.FPDFPage_GetAnnot(page, i)
        if not note:
            continue
        kind = pdfium_c.FPDFAnnot_GetSubtype(note)
        pdfium_c.FPDFPage_CloseAnnot(note)
        if kind not in harmless:
            return True
    return False


def _is_upright(page: pdfium.PdfPage) -> bool:
    """False if most characters appear sideways or upside down when the page is viewed."""
    textpage = page.get_textpage()
    try:
        total = turned = 0
        for i in range(textpage.count_chars()):
            if not textpage.get_text_range(i, 1).strip():
                continue
            angle = math.degrees(pdfium_c.FPDFText_GetCharAngle(textpage, i))
            seen = (angle + page.get_rotation()) % 360  # the character's turn plus the page's
            total += 1
            turned += 20 < seen < 340
        return turned <= total / 2
    finally:
        textpage.close()


def _looks_garbled(text: str) -> bool:
    """Broken fonts give private or undefined characters, or codes such as (cid:12)."""
    if "(cid:" in text:
        return True
    chars = [c for c in text if not c.isspace()]
    bad = sum(c == "\ufffd" or unicodedata.category(c) in ("Co", "Cn", "Cc", "Cs") for c in chars)
    return bad / len(chars) > MAX_BAD_CHARS


def _read_lines(page: pdfium.PdfPage) -> tuple[TextLine, ...]:
    """Join characters into pieces of text. A wide gap starts a new piece, so that a label
    and the amount across from it stay separate."""
    to_fraction = _page_to_fraction(page)
    width, height = page.get_size()
    pieces: list[tuple[str, Box]] = []
    space = False
    textpage = page.get_textpage()
    try:
        for i in range(textpage.count_chars()):
            char = textpage.get_text_range(i, 1)
            if not char.strip():
                space = True
                continue
            box = to_fraction(textpage.get_charbox(i, loose=True))
            if pieces and _continues(pieces[-1][1], box, width, height):
                text, old = pieces[-1]
                joined = (min(old[0], box[0]), min(old[1], box[1]), max(old[2], box[2]), max(old[3], box[3]))
                pieces[-1] = (text + (" " if space else "") + char, joined)
            else:
                pieces.append((char, box))
            space = False
    finally:
        textpage.close()
    return tuple(TextLine(text, box) for text, box in pieces)


def _continues(piece: Box, char: Box, width: float, height: float) -> bool:
    """Is this character on the same line as the piece, and right after it?"""
    line_height = min(piece[3] - piece[1], char[3] - char[1]) * height
    overlap = (min(piece[3], char[3]) - max(piece[1], char[1])) * height
    gap = (char[0] - piece[2]) * width
    return overlap > line_height / 2 and abs(gap) < line_height


def _page_to_fraction(page: pdfium.PdfPage) -> Callable[[Box], Box]:
    """Convert PDF positions (from the bottom-left) to fractions of the visible page (from the
    top-left). PDFium does the mapping, so rotated and cropped pages also come out right."""
    size = 1_000_000

    def at(x: float, y: float) -> tuple[float, float]:
        px, py = ctypes.c_int(), ctypes.c_int()
        pdfium_c.FPDF_PageToDevice(page, 0, 0, size, size, 0, x, y, px, py)
        return px.value / size, py.value / size

    (x0, y0), (xa, ya), (xb, yb) = at(0, 0), at(1000, 0), at(0, 1000)

    def convert(box: Box) -> Box:
        left, bottom, right, top = box
        points = [
            (
                x0 + (xa - x0) * x / 1000 + (xb - x0) * y / 1000,
                y0 + (ya - y0) * x / 1000 + (yb - y0) * y / 1000,
            )
            for x, y in ((left, bottom), (right, top))
        ]
        xs, ys = zip(*points)
        return min(xs), min(ys), max(xs), max(ys)

    return convert


def _to_pixels(line: TextLine, image: Image.Image) -> TextLine:
    left, top, right, bottom = line.box
    w, h = image.size
    return TextLine(line.text, (round(left * w, 1), round(top * h, 1), round(right * w, 1), round(bottom * h, 1)))


def _load_frame(path: Path, index: int) -> Image.Image:
    with _damaged_images_allowed(), Image.open(path) as image:
        if index:
            image.seek(index)
        image.load()
        return image.copy()


@contextmanager
def _damaged_images_allowed() -> Iterator[None]:
    # Intake already accepted the file and added a warning, so read whatever is there.
    before = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = True
    try:
        yield
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = before


def _save(image: Image.Image, target: Path) -> None:
    """Write to a temporary file, then rename, so a crash never leaves half an image."""
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".partial-")
    try:
        with os.fdopen(fd, "wb") as f:
            image.save(f, format="PNG", compress_level=1)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python -m omnidocs.pipeline.preprocessing FILE...")
    for arg in sys.argv[1:]:
        if not Path(arg).is_file():
            print(f"SKIPPED   {arg}: not a file")
            continue
        file = intake(Path(arg))
        if isinstance(file, Rejected):
            print(f"REJECTED  {file.original_name}: {file.detail}")
            continue
        result = prepare(file)
        print(f"PREPARED  {file.original_name}: {len(result.pages)} page(s)")
        for p in result.pages:
            source = f"text copied, {len(p.text)} pieces" if p.text else f"needs OCR: {p.ocr_reason}"
            print(f"          page {p.number}: {p.width} x {p.height}, {source}")
            print(f"          {p.quality}")
            print(f"          {p.image_path}")
        for w in result.warnings:
            print(f"          warning: {w}")
