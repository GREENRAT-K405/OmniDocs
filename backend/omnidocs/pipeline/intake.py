"""Input stage: take an untrusted file and store it, or say why it cannot be used.

The rule is lenient: if a file can be opened, it is accepted. Anything odd becomes a
warning that travels with the document. Only files we cannot use at all are rejected.

Problems with the file return `Rejected`. Problems on our side (such as a full disk)
raise, because the same file could succeed on a retry.

Try it:  uv run python -m omnidocs.pipeline.intake receipt.jpg invoice.pdf
"""

import hashlib
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFile, UnidentifiedImageError

DATA_DIR = Path(__file__).resolve().parents[3] / "data"

MAX_BYTES = 50 * 1024 * 1024
MAX_PIXELS = 120_000_000  # above a 108 MP phone photo; protects memory
MANY_PAGES = 10  # only a warning

# Pillow format -> stored extension
IMAGE_TYPES = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "TIFF": "tiff", "BMP": "bmp"}
FORMATS = list(IMAGE_TYPES)
IMAGE_TYPES["MPO"] = "jpg"  # a JPEG variant from many phones; Pillow's JPEG reader opens it


@dataclass(frozen=True)
class Accepted:
    original_name: str  # a label only, never used as a path
    sha256: str
    kind: str  # "pdf", "jpg", "png", ...
    size_bytes: int
    pages: int
    stored_path: Path
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rejected:
    original_name: str
    reason: str  # empty | too_large | unsupported | password_protected | unreadable
    detail: str


class _Unusable(Exception):
    def __init__(self, reason: str, detail: str):
        self.reason, self.detail = reason, detail


def intake(path: Path, storage: Path = DATA_DIR, original_name: str | None = None) -> Accepted | Rejected:
    path = Path(path)
    name = original_name or path.name
    try:
        size = path.stat().st_size
        if size == 0:
            raise _Unusable("empty", "The file is empty.")
        if size > MAX_BYTES:
            raise _Unusable("too_large", f"The file is over {MAX_BYTES // 1024**2} MB.")

        data = path.read_bytes()
        if b"%PDF-" in data[:1024]:
            kind, pages, warnings = _check_pdf(data)
        else:
            kind, pages, warnings = _check_image(path, data)
    except _Unusable as e:
        return Rejected(name, e.reason, e.detail)

    if pages > MANY_PAGES:
        warnings.append(f"Has {pages} pages; it may contain more than one document.")

    sha256 = hashlib.sha256(data).hexdigest()
    stored = _store(data, storage / "files" / sha256 / f"original.{kind}")
    return Accepted(name, sha256, kind, size, pages, stored, tuple(warnings))


def _check_pdf(data: bytes) -> tuple[str, int, list[str]]:
    try:
        doc = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise _Unusable("password_protected", "Remove the PDF's password and try again.") from e
        raise _Unusable("unreadable", "The PDF is damaged and cannot be opened.") from e
    try:
        pages = len(doc)
    finally:
        doc.close()
    if pages == 0:
        raise _Unusable("unreadable", "The PDF has no pages.")
    return "pdf", pages, []


def _check_image(path: Path, data: bytes) -> tuple[str, int, list[str]]:
    try:
        # Opening reads only the header, so the size is checked before decoding.
        with Image.open(path, formats=FORMATS) as image:
            kind = IMAGE_TYPES[image.format]
            # Only TIFF frames are pages; in other formats they are previews or animation.
            pages = getattr(image, "n_frames", 1) if kind == "tiff" else 1
            if image.width * image.height > MAX_PIXELS:
                raise _Unusable("too_large", "The image has too many pixels.")
    except Image.DecompressionBombError as e:
        raise _Unusable("too_large", "The image has too many pixels.") from e
    except UnidentifiedImageError as e:
        if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"mif1", b"msf1"):
            raise _Unusable("unsupported", "HEIC photos are not supported yet; save it as JPEG.") from e
        raise _Unusable("unsupported", "Use a PDF, JPEG, PNG, WebP, TIFF or BMP file.") from e
    except (OSError, SyntaxError, ValueError) as e:
        raise _Unusable("unreadable", "The image is damaged and cannot be opened.") from e

    if _decodes(path):
        return kind, pages, []
    if _decodes(path, allow_damaged=True):
        return kind, pages, ["The image is damaged or cut off; part of it may be missing."]
    raise _Unusable("unreadable", "The image is damaged and cannot be opened.")


def _decodes(path: Path, allow_damaged: bool = False) -> bool:
    # Pillow only offers this as a process-wide switch, so always put it back.
    before = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = allow_damaged
    try:
        with Image.open(path, formats=FORMATS) as image:
            image.load()
        return True
    except (OSError, SyntaxError, ValueError):
        return False
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = before


def _store(data: bytes, target: Path) -> Path:
    """Save under the content hash. The same file is simply stored once."""
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    # Write to a temporary file, then rename: a crash never leaves half a file at `target`.
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".partial-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    return target


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python -m omnidocs.pipeline.intake FILE...")
    for arg in sys.argv[1:]:
        if not Path(arg).is_file():
            print(f"SKIPPED   {arg}: not a file")
            continue
        r = intake(Path(arg))
        if isinstance(r, Accepted):
            print(f"ACCEPTED  {r.original_name}: {r.kind}, {r.pages} page(s), {r.sha256[:12]}")
            for w in r.warnings:
                print(f"          warning: {w}")
        else:
            print(f"REJECTED  {r.original_name}: {r.reason}. {r.detail}")
