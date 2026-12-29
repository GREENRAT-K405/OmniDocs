"""OCR stage: give every page its text, whether copied from a PDF or read from the image.

Both come out in the same form, so later stages do not care which one it was. This stage only
reads; it does not know what the text means.

Try it:  uv run python -m omnidocs.pipeline.ocr receipt.jpg
"""

import math
import sys
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from rapidocr import RapidOCR

from omnidocs.pipeline.intake import Rejected, intake
from omnidocs.pipeline.preprocessing import Page, TextLine, prepare

# Reading 9 million pixels took about 1.4 GB of memory, so extreme pages are shrunk to this.
MAX_OCR_PIXELS = 15_000_000
MAX_WORD_GAP = 0.8  # of the text height; a wider gap keeps a label and its amount apart
MAX_LINE_DRIFT = 0.45  # of the text height; how far off the line a word may sit
SLOPE_REACH = 6  # text heights above and below that help to decide the local slope
MAX_SLOPE_ERROR = 0.025  # about 1.4 degrees; how wrong the measured tilt of a whole page may be
MIN_LEVEL_GAIN = 0.08  # of the text height; how much better another tilt must line the words up


@dataclass(frozen=True)
class PageText:
    number: int
    source: str  # "pdf" or "ocr"
    lines: tuple[TextLine, ...]  # empty if nothing could be read
    confidence: float | None  # average over the characters; None for PDF text or no text


def read_page(page: Page) -> PageText:
    if page.text is not None:
        return PageText(page.number, "pdf", page.text, None)
    with Image.open(page.image_path) as image:
        lines = join_words(run_ocr(image.convert("RGB")))
    letters = sum(len(line.text) for line in lines)
    average = sum(line.confidence * len(line.text) for line in lines) / letters if letters else None
    return PageText(page.number, "ocr", lines, average and round(average, 3))


def run_ocr(image: Image.Image) -> list[TextLine]:
    """The separate words in an image, with boxes in that image's pixels."""
    scale = min(1.0, math.sqrt(MAX_OCR_PIXELS / (image.width * image.height)))
    if scale < 1.0:
        image = image.resize((round(image.width * scale), round(image.height * scale)))

    result = _engine()(np.asarray(image)[:, :, ::-1].copy())  # RapidOCR expects BGR
    if result.txts is None:  # a blank page
        return []

    words = []
    for corners, text, score in zip(result.boxes, result.txts, result.scores):
        if text.strip():
            (left, top), (right, bottom) = corners.min(axis=0) / scale, corners.max(axis=0) / scale
            box = tuple(round(float(v), 1) for v in (left, top, right, bottom))
            words.append(TextLine(text.strip(), box, round(float(score), 3), _slope(corners)))
    return words


def join_words(words: list[TextLine]) -> tuple[TextLine, ...]:
    """Join neighbouring words into one piece, in reading order.

    Lines on a photo are often tilted, and on a bent receipt the tilt changes down the page. So
    each word is followed along the slope of the text around it, not straight across.

    A piece is only as certain as its weakest word, so it keeps the lowest confidence.
    """
    pieces: list[list[TextLine]] = []
    for word in sorted(_level(_smooth_slopes(words)), key=lambda w: w.box[0]):
        near = [p for p in pieces if _follows(p[-1], word)]
        if near:
            min(near, key=lambda p: line_drift(p[-1], word)).append(word)
        else:
            pieces.append([word])

    lines = [
        TextLine(
            " ".join(w.text for w in piece),
            (
                min(w.box[0] for w in piece),
                min(w.box[1] for w in piece),
                max(w.box[2] for w in piece),
                max(w.box[3] for w in piece),
            ),
            min(w.confidence for w in piece),
            round(sum(w.slope for w in piece) / len(piece), 4),
        )
        for piece in pieces
    ]
    return _reading_order(lines)


def text_height(line: TextLine) -> float:
    """Height of the print itself. The box around tilted text is taller than the text."""
    left, top, right, bottom = line.box
    return max(1.0, bottom - top - abs(line.slope) * (right - left))


def line_drift(a: TextLine, b: TextLine) -> float:
    """How far apart two pieces are vertically once the tilt is allowed for. Near 0 means they
    are on the same printed line, even from opposite sides of the page."""
    (ax, ay), (bx, by) = _centre(a), _centre(b)
    return abs(by - ay - (a.slope + b.slope) / 2 * (bx - ax))


def _follows(left: TextLine, right: TextLine) -> bool:
    height = min(text_height(left), text_height(right))
    gap = right.box[0] - left.box[2]
    return -height < gap < height * MAX_WORD_GAP and line_drift(left, right) < height * MAX_LINE_DRIFT


def _slope(corners: np.ndarray) -> float:
    """Slope of the top and bottom edges. Corners run clockwise from the top left."""
    run = (corners[1] - corners[0]) + (corners[2] - corners[3])
    return round(float(run[1] / run[0]), 4) if run[0] > abs(run[1]) else 0.0


def _smooth_slopes(words: list[TextLine]) -> list[TextLine]:
    """Give each word the typical slope of the text around it. A short word such as "1" has no
    reliable slope of its own, so longer words count for more."""
    if not words:
        return []
    middles = np.array([_centre(w)[1] for w in words])
    slopes = np.array([w.slope for w in words])
    widths = np.array([w.box[2] - w.box[0] for w in words])
    order = np.argsort(slopes)
    smoothed = []
    for word, middle in zip(words, middles):
        reach = SLOPE_REACH * text_height(word)
        weights = np.where(abs(middles - middle) <= reach, widths, 0.0)[order].cumsum()
        typical = slopes[order][np.searchsorted(weights, weights[-1] / 2)]  # weighted median
        smoothed.append(replace(word, slope=float(typical)))
    return smoothed


def _level(words: list[TextLine]) -> list[TextLine]:
    """Correct a small error in the tilt that all the words share.

    A tilt is measured along a single word, so being off by a pixel or two looks like a degree. That
    is enough to miss an amount on the far side of the page. Across the whole page it shows: with the
    right tilt, words line up with the words to their right.
    """
    if len(words) < 2:
        return words
    centres = np.array([_centre(w) for w in words])
    heights = np.array([text_height(w) for w in words])
    slopes = np.array([w.slope for w in words])
    lefts, rights = np.array([w.box[0] for w in words]), np.array([w.box[2] for w in words])

    run = centres[:, 0][None, :] - centres[:, 0][:, None]
    drop = centres[:, 1][None, :] - centres[:, 1][:, None] - (slopes[None, :] + slopes[:, None]) / 2 * run
    height = np.minimum(heights[None, :], heights[:, None])
    to_the_right = lefts[None, :] - rights[:, None] > -height

    def misfit(change: float) -> float:
        """How far each word is from lining up with something, on average, in text heights."""
        off = np.where(to_the_right, np.abs(drop - change * run) / height, 1.0)
        return float(np.minimum(off.min(axis=1), MAX_LINE_DRIFT).mean())

    # The measured tilt stays unless another one is clearly better
    changes = sorted(np.linspace(-MAX_SLOPE_ERROR, MAX_SLOPE_ERROR, 21), key=abs)
    best = min(changes, key=lambda change: misfit(change) + abs(change))
    if misfit(best) > misfit(0.0) - MIN_LEVEL_GAIN:
        return words
    return [replace(word, slope=round(word.slope + float(best), 4)) for word in words]


def _reading_order(lines: list[TextLine]) -> tuple[TextLine, ...]:
    """Top to bottom, then left to right along each printed line."""
    if not lines:
        return ()
    centre = sum(_centre(line)[0] for line in lines) / len(lines)

    def level(line: TextLine) -> float:  # its height if slid along its slope to the centre
        x, y = _centre(line)
        return y + line.slope * (centre - x)

    rows: list[list[TextLine]] = []
    for line in sorted(lines, key=level):
        if rows and level(line) - level(rows[-1][0]) < text_height(line) / 2:
            rows[-1].append(line)
        else:
            rows.append([line])
    return tuple(line for row in rows for line in sorted(row, key=lambda item: item.box[0]))


def _centre(line: TextLine) -> tuple[float, float]:
    return (line.box[0] + line.box[2]) / 2, (line.box[1] + line.box[3]) / 2


@lru_cache(maxsize=1)
def _engine() -> RapidOCR:
    """Loaded once and reused, because loading the models is slow."""
    return RapidOCR(
        params={
            # By default images over 2000 px are shrunk, which makes long receipts unreadable.
            "Global.max_side_len": 1_000_000,
            # This step turns text it thinks is upside down. It turned "98" into "86" with full
            # confidence, so it is off. Pages that really are upside down are repaired later.
            "Global.use_cls": False,
            "Global.log_level": "error",
        }
    )


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python -m omnidocs.pipeline.ocr FILE...")
    for arg in sys.argv[1:]:
        if not Path(arg).is_file():
            print(f"SKIPPED   {arg}: not a file")
            continue
        file = intake(Path(arg))
        if isinstance(file, Rejected):
            print(f"REJECTED  {file.original_name}: {file.detail}")
            continue
        prepared = prepare(file)
        for warning in prepared.warnings:
            print(f"warning: {warning}")
        for page in prepared.pages:
            result = read_page(page)
            print(f"{file.original_name}, page {page.number}: {result.source}, confidence {result.confidence}")
            with Image.open(page.image_path) as image:
                marked = image.convert("RGB")
            draw = ImageDraw.Draw(marked)
            for line in result.lines:
                score = "    " if line.confidence is None else f"{line.confidence:.2f}"
                print(f"  {score}  {line.text}")
                draw.rectangle(line.box, outline="red", width=3)
            target = page.image_path.with_name(f"page_{page.number}_boxes.png")
            marked.save(target)
            print(f"  boxes drawn in {target}")
