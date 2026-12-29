from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from omnidocs.pipeline import ocr as mod
from omnidocs.pipeline.intake import intake
from omnidocs.pipeline.ocr import join_words, line_drift, read_page, run_ocr
from omnidocs.pipeline.preprocessing import Page, Quality, TextLine, prepare

ROWS = [("KEDAI MAJU SDN BHD", ""), ("Date: 14/03/2026", ""), ("Subtotal", "45.00"), ("TOTAL", "47.70")]


def draw(cells, size=(1000, 700), font=36):
    image = Image.new("RGB", size, "white")
    pen, f = ImageDraw.Draw(image), ImageFont.load_default(font)
    for x, y, text in cells:
        pen.text((x, y), text, font=f, fill="#222")
    return image


def receipt():
    return draw([(x, 60 + i * 110, t) for i, row in enumerate(ROWS) for x, t in zip((60, 780), row) if t])


def word(text, left, top, right, bottom, confidence=0.9):
    return TextLine(text, (left, top, right, bottom), confidence)


# --- joining words, no OCR needed ---


def test_words_join_but_the_amount_stays_apart():
    words = [word("47.70", 500, 0, 560, 20), word("TOTAL", 70, 1, 130, 21), word("GRAND", 0, 0, 62, 20)]
    assert [p.text for p in join_words(words)] == ["GRAND TOTAL", "47.70"]


def test_joined_piece_covers_its_words_and_keeps_the_lowest_confidence():
    (piece,) = join_words([word("GRAND", 0, 0, 62, 20, 0.99), word("TOTAL", 70, 2, 130, 24, 0.6)])
    assert piece.box == (0, 0, 130, 24) and piece.confidence == 0.6


def test_lines_are_not_mixed_and_come_out_top_to_bottom():
    words = [word("b", 0, 30, 20, 50), word("d", 25, 30, 45, 50), word("a", 0, 0, 20, 20), word("c", 25, 0, 45, 20)]
    assert [p.text for p in join_words(words)] == ["a c", "b d"]


def test_slightly_tilted_line_still_joins():
    words = [word(str(i), i * 50, i * 6, i * 50 + 45, i * 6 + 20) for i in range(8)]
    assert [p.text for p in join_words(words)] == ["0 1 2 3 4 5 6 7"]


def tilted(text, x, line, slope, width=60, spacing=22):
    """A word on a tilted page, with the tall box that tilted text gets."""
    top = 100 + line * spacing + slope * x
    drop = slope * width
    return TextLine(text, (x, top + min(0, drop), x + width, top + 18 + max(0, drop)), 0.9, slope)


@pytest.mark.parametrize("slope", [-0.25, -0.15, 0.0, 0.15, 0.25])
def test_tilted_lines_do_not_take_words_from_the_next_line(slope):
    words = [tilted(f"{row}{col}", col * 68, line, slope) for line, row in enumerate("abcd") for col in range(5)]
    assert [p.text for p in join_words(words)] == [" ".join(f"{r}{c}" for c in range(5)) for r in "abcd"]


def test_label_and_value_across_a_tilted_page_are_on_the_same_line():
    label, value = tilted("TABLE:", 0, 0, -0.15), tilted("7", 300, 0, -0.15, width=10)
    next_line = tilted("GUEST", 300, 1, -0.15)
    assert line_drift(label, value) < 2
    assert line_drift(label, next_line) > 15
    assert [p.text for p in join_words([next_line, value, label])] == ["TABLE:", "7", "GUEST"]


def test_bent_page_uses_the_local_slope():
    top = [tilted(f"a{i}", i * 68, 0, -0.2) for i in range(5)]
    bottom = [tilted(f"b{i}", i * 68, 30, 0.2) for i in range(5)]
    assert [p.text for p in join_words(top + bottom)] == ["a0 a1 a2 a3 a4", "b0 b1 b2 b3 b4"]


@pytest.mark.parametrize("error", [-0.02, -0.01, 0.01, 0.02])
@pytest.mark.parametrize("slope", [-0.05, 0.0, 0.05])
def test_small_error_in_the_tilt_is_corrected(slope, error):
    words = []
    for i, y in enumerate((100, 175, 250, 325)):
        for x, text in ((100, f"label {i}"), (1200, f"{i}.00")):
            top = y + slope * (x + 50)
            words.append(TextLine(text, (x, top - 20, x + 100, top + 20), 0.9, slope + error))
    label, amount = sorted((w for w in join_words(words) if "3" in w.text), key=lambda w: w.box[0])
    assert line_drift(label, amount) < 6


def test_no_words():
    assert join_words([]) == ()


# --- PDF text skips OCR ---


def test_pdf_text_is_used_as_it_is(monkeypatch):
    monkeypatch.setattr(mod, "_engine", lambda: pytest.fail("OCR must not run"))
    text = (TextLine("TOTAL", (0, 0, 10, 10)),)
    page = Page(2, Path("missing.png"), 10, 10, Quality(0, 0, 0, 0), text, None)
    result = read_page(page)
    assert (result.number, result.source, result.lines, result.confidence) == (2, "pdf", text, None)


# --- real OCR ---


def test_photo_goes_from_file_to_text(tmp_path):
    receipt().save(tmp_path / "r.png")
    (page,) = prepare(intake(tmp_path / "r.png", tmp_path / "data")).pages
    result = read_page(page)
    found = [line.text.replace(" ", "") for line in result.lines]
    assert found == [t.replace(" ", "") for row in ROWS for t in row if t]
    assert result.source == "ocr" and result.confidence > 0.9
    with Image.open(page.image_path) as image:
        ink = np.asarray(image.convert("L")) < 128
    for x0, y0, x1, y1 in (line.box for line in result.lines):
        ink[int(y0) - 3 : int(y1) + 4, max(0, int(x0) - 3) : int(x1) + 4] = False
    assert not ink.any()  # every bit of print is inside a box


@pytest.mark.parametrize("angle", [-10, 10])
def test_tilted_photo_reads_line_by_line(angle):
    rows = [("TABLE", "7"), ("ORDER", "GUEST"), ("SERVER", "ALEX"), ("SEATS", "25")]
    image = draw([(x, 200 + i * 48, t) for i, row in enumerate(rows) for x, t in zip((250, 620), row)])
    texts = [line.text for line in read_words(image.rotate(angle, fillcolor="white"))]
    assert texts == [t for row in rows for t in row]


def read_words(image):
    return join_words(run_ocr(image))


def test_numbers_are_not_turned_upside_down():
    values = ["98", "86", "89", "68", "09", "60", "099", "660", "698", "869", "90", "06"]
    image = draw([(60 + (i % 4) * 230, 60 + (i // 4) * 100, v) for i, v in enumerate(values)])
    words = sorted(run_ocr(image), key=lambda w: (round(w.box[1] / 100), w.box[0]))
    assert [w.text for w in words] == values


def test_long_receipt_keeps_its_small_print():
    amounts = [f"{100 + i}.{i % 100:02d}" for i in range(120)]
    image = draw([(700, 20 + i * 50, a) for i, a in enumerate(amounts)], size=(1000, 6100), font=24)
    found = {w.text for w in run_ocr(image)}
    assert len(found & set(amounts)) >= 118


def test_boxes_are_scaled_back_when_a_huge_page_is_shrunk(monkeypatch):
    image = receipt()
    normal = {w.text: w.box for w in run_ocr(image)}
    monkeypatch.setattr(mod, "MAX_OCR_PIXELS", image.width * image.height // 2)
    small = {w.text: w.box for w in run_ocr(image)}
    assert small["47.70"] == pytest.approx(normal["47.70"], abs=12)


def test_blank_page_gives_no_text(tmp_path):
    Image.new("RGB", (400, 600), "white").save(tmp_path / "b.png")
    (page,) = prepare(intake(tmp_path / "b.png", tmp_path / "data")).pages
    result = read_page(page)
    assert result.lines == () and result.confidence is None
