import numpy as np
import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageFilter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from omnidocs.pipeline import preprocessing as mod
from omnidocs.pipeline.intake import intake
from omnidocs.pipeline.preprocessing import clean, measure, prepare, shrink


def run(path, tmp_path):
    return prepare(intake(path, tmp_path / "data"))


def red_top(size=(200, 300)):
    """White page with a red band along the top, to show which way up it is."""
    image = Image.new("RGB", size, "white")
    image.paste("red", (0, 0, size[0], size[1] // 5))
    return image


def is_red(pixel):
    return pixel[0] > 200 and pixel[1] < 60 and pixel[2] < 60


def assert_upright(image):
    assert is_red(image.getpixel((image.width // 2, 5)))
    assert not is_red(image.getpixel((image.width // 2, image.height - 5)))


def test_photo_becomes_one_saved_page_and_original_is_untouched(tmp_path):
    red_top().save(tmp_path / "r.png")
    file = intake(tmp_path / "r.png", tmp_path / "data")
    before = file.stored_path.read_bytes()
    result = prepare(file)
    (page,) = result.pages
    assert page.number == 1 and page.image_path.name == "page_1.png"
    with Image.open(page.image_path) as saved:
        assert saved.mode == "RGB" and saved.size == (page.width, page.height) == (200, 300)
        assert_upright(saved)
    assert file.stored_path.read_bytes() == before
    assert not list(file.stored_path.parent.glob(".partial-*"))


@pytest.mark.parametrize(
    "tag, stored_as",
    [(3, Image.Transpose.ROTATE_180), (6, Image.Transpose.ROTATE_90), (8, Image.Transpose.ROTATE_270)],
)
def test_phone_rotation_tag_is_followed(tmp_path, tag, stored_as):
    exif = Image.Exif()
    exif[0x0112] = tag
    red_top().transpose(stored_as).save(tmp_path / "phone.jpg", exif=exif, quality=95)
    (page,) = run(tmp_path / "phone.jpg", tmp_path).pages
    assert (page.width, page.height) == (200, 300)
    with Image.open(page.image_path) as saved:
        assert_upright(saved)


def test_transparent_background_becomes_white():
    assert clean(Image.new("RGBA", (10, 10), (0, 0, 0, 0))).getpixel((5, 5)) == (255, 255, 255)


def test_16_bit_grey_keeps_its_shades():
    values = np.array([[0, 32896, 65535]], dtype=np.uint16)
    image = clean(Image.fromarray(values))
    assert [image.getpixel((x, 0))[0] for x in range(3)] == [0, 128, 255]


@pytest.mark.parametrize("mode", ["L", "1", "P", "CMYK"])
def test_other_colour_modes_become_rgb(mode):
    image = clean(Image.new("RGB", (10, 10), "white").convert(mode))
    assert image.mode == "RGB" and min(image.getpixel((5, 5))) > 250


@pytest.mark.parametrize(
    "size, expected",
    [
        ((3000, 4000), (1500, 2000)),  # normal photo
        ((4000, 3000), (2000, 1500)),  # sideways: same detail kept
        ((1000, 5000), (1000, 5000)),  # long receipt keeps its width
        ((300, 400), (300, 400)),  # never enlarged
    ],
)
def test_resizing(size, expected):
    assert shrink(Image.new("RGB", size)).size == expected


def test_extreme_shape_is_capped(monkeypatch):
    monkeypatch.setattr(mod, "MAX_PAGE_PIXELS", 1_000_000)
    image = shrink(Image.new("RGB", (1000, 9000)))
    assert image.width * image.height <= 1_010_000


def test_pdf_pages_are_rendered_in_order_and_upright(tmp_path):
    second = Image.new("RGB", (200, 300), "blue")
    red_top().save(tmp_path / "d.pdf", save_all=True, append_images=[second])
    result = run(tmp_path / "d.pdf", tmp_path)
    assert [p.number for p in result.pages] == [1, 2]
    assert min(result.pages[0].width, result.pages[0].height) == 1500
    with Image.open(result.pages[0].image_path) as first:
        assert_upright(first)
    with Image.open(result.pages[1].image_path) as other:
        assert other.getpixel((700, 700))[2] > 200


def test_huge_pdf_page_is_capped(tmp_path):
    doc = pdfium.PdfDocument.new()
    doc.new_page(100, 14000)
    doc.save(tmp_path / "long.pdf")
    (page,) = run(tmp_path / "long.pdf", tmp_path).pages
    assert page.width * page.height <= mod.MAX_PAGE_PIXELS * 1.01


def test_every_tiff_page_is_used(tmp_path):
    red_top().save(tmp_path / "s.tiff", save_all=True, append_images=[red_top(), red_top()])
    assert [p.number for p in run(tmp_path / "s.tiff", tmp_path).pages] == [1, 2, 3]


def test_broken_page_is_skipped_and_others_kept(tmp_path, monkeypatch):
    red_top().save(tmp_path / "d.pdf", save_all=True, append_images=[red_top(), red_top()])
    real = mod._load_pdf_page

    def fail_on_second(doc, index):
        if index == 1:
            raise pdfium.PdfiumError("broken")
        return real(doc, index)

    monkeypatch.setattr(mod, "_load_pdf_page", fail_on_second)
    result = run(tmp_path / "d.pdf", tmp_path)
    assert [p.number for p in result.pages] == [1, 3]
    assert result.warnings == ("Page 2 is damaged and was skipped.",)


def test_cut_off_photo_is_still_prepared_with_its_warning(tmp_path):
    path = tmp_path / "cut.jpg"
    Image.effect_noise((400, 600), 60).convert("RGB").save(path)
    path.write_bytes(path.read_bytes()[:40_000])
    result = run(path, tmp_path)
    assert len(result.pages) == 1 and "cut off" in result.warnings[0]


def test_too_many_pages_uses_the_first_ones_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "MAX_PAGES", 2)
    red_top().save(tmp_path / "d.pdf", save_all=True, append_images=[red_top(), red_top()])
    result = run(tmp_path / "d.pdf", tmp_path)
    assert len(result.pages) == 2 and "first 2 of 3" in result.warnings[-1]


# --- text inside PDFs ---

ROWS = [("KEDAI MAJU SDN BHD", ""), ("Subtotal", "45.00"), ("Tax 6%", "2.70"), ("TOTAL", "47.70")]


def draw_receipt(c):
    c.setFont("Helvetica", 14)
    for i, (label, amount) in enumerate(ROWS):
        c.drawString(50, 500 - i * 60, label)
        c.drawString(300, 500 - i * 60, amount)


def make_pdf(path, *draws):
    c = Canvas(str(path), pagesize=(400, 600))
    for draw in draws:
        draw(c)
        c.showPage()
    c.save()
    return path


def scan(c, hidden_text=False):
    c.drawImage(ImageReader(Image.new("RGB", (40, 60), "#eeeeee")), 0, 0, 400, 600)
    if hidden_text:
        draw_receipt(c)


def assert_boxes_sit_on_the_ink(page):
    """Every box holds dark pixels, and no dark pixel lies outside the boxes."""
    with Image.open(page.image_path) as image:
        ink = np.asarray(image.convert("L")) < 128
    for line in page.text:
        x0, y0, x1, y1 = (round(v) for v in line.box)
        assert ink[y0:y1, x0:x1].any(), line
    for line in page.text:
        x0, y0, x1, y1 = (round(v) for v in line.box)
        ink[max(0, y0 - 3) : y1 + 3, max(0, x0 - 3) : x1 + 3] = False
    assert not ink.any()


def test_digital_pdf_text_is_copied_with_labels_and_amounts_apart(tmp_path):
    (page,) = run(make_pdf(tmp_path / "d.pdf", draw_receipt), tmp_path).pages
    assert [t.text for t in page.text] == [t for row in ROWS for t in row if t]
    assert page.ocr_reason is None
    assert_boxes_sit_on_the_ink(page)


@pytest.mark.parametrize(
    "angle, move",
    [
        (90, (1, 0, -600)),  # each page is drawn turned, then marked "rotate me"
        (180, (2, -400, -600)),
        (270, (3, -400, 0)),
    ],
)
def test_boxes_are_right_on_rotated_pages(tmp_path, angle, move):
    turns, dx, dy = move

    def draw(c):
        c.setPageRotation(angle)
        c.rotate(90 * turns)
        c.translate(dx, dy)
        draw_receipt(c)

    (page,) = run(make_pdf(tmp_path / "r.pdf", draw), tmp_path).pages
    assert (page.width, page.height) == (1500, 2250)
    assert [t.text for t in page.text][:3] == ["KEDAI MAJU SDN BHD", "Subtotal", "45.00"]
    assert_boxes_sit_on_the_ink(page)


def test_boxes_are_right_on_cropped_pages(tmp_path):
    def draw(c):
        c.setCropBox((30, 200, 380, 560))
        draw_receipt(c)

    (page,) = run(make_pdf(tmp_path / "c.pdf", draw), tmp_path).pages
    assert page.width / page.height == pytest.approx(350 / 360, abs=0.01)
    assert_boxes_sit_on_the_ink(page)


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_text_that_appears_turned_goes_to_ocr(tmp_path, angle):
    def draw(c):
        c.setPageRotation(angle)
        draw_receipt(c)

    (page,) = run(make_pdf(tmp_path / "t.pdf", draw), tmp_path).pages
    assert page.text is None and "upright" in page.ocr_reason


def test_scan_is_sent_to_ocr_even_with_hidden_text(tmp_path):
    path = make_pdf(tmp_path / "s.pdf", scan, lambda c: scan(c, hidden_text=True))
    for page in run(path, tmp_path).pages:
        assert page.text is None and "scan" in page.ocr_reason


def test_scan_inside_a_group_is_still_noticed(tmp_path):
    def grouped(c):
        c.beginForm("g")
        c.drawImage(ImageReader(Image.new("RGB", (10, 10), "#eeeeee")), 0, 0, 10, 10)
        c.endForm()
        c.saveState()
        c.scale(40, 60)
        c.doForm("g")
        c.restoreState()
        draw_receipt(c)

    (page,) = run(make_pdf(tmp_path / "g.pdf", grouped), tmp_path).pages
    assert page.text is None and "scan" in page.ocr_reason


def test_small_logo_does_not_force_ocr(tmp_path):
    def with_logo(c):
        c.drawImage(ImageReader(Image.new("RGB", (10, 10), "red")), 300, 540, 50, 40)
        draw_receipt(c)

    assert run(make_pdf(tmp_path / "l.pdf", with_logo), tmp_path).pages[0].text


def test_mixed_pdf_is_decided_page_by_page(tmp_path):
    first, second = run(make_pdf(tmp_path / "m.pdf", draw_receipt, scan), tmp_path).pages
    assert first.text and second.text is None


def test_filled_form_is_drawn_and_sent_to_ocr(tmp_path):
    def form(c):
        draw_receipt(c)
        c.acroForm.textfield(value="99.99", x=50, y=100, width=200, height=40, fontSize=20, borderWidth=0)

    (page,) = run(make_pdf(tmp_path / "f.pdf", form), tmp_path).pages
    assert page.text is None and "form" in page.ocr_reason
    with Image.open(page.image_path) as image:  # the typed value is visible in the image
        k = image.width / 400
        field = image.convert("L").crop((int(55 * k), int(465 * k), int(240 * k), int(495 * k)))
        assert field.getextrema()[0] < 100


def test_page_with_almost_no_text_goes_to_ocr(tmp_path):
    (page,) = run(make_pdf(tmp_path / "t.pdf", lambda c: c.drawString(50, 50, "Thanks")), tmp_path).pages
    assert page.text is None and "little" in page.ocr_reason


@pytest.mark.parametrize(
    "text, garbled",
    [
        ("TOTAL RM 47.70", False),
        ("Café Zürich 東京 € 12,50", False),
        ("(cid:12)(cid:45)(cid:9)", True),
        ("TOTAL \ue012\ue013\ue014", True),
        ("\ufffd\ufffd\ufffd 47.70", True),
    ],
)
def test_garbled_text(text, garbled):
    assert mod._looks_garbled(text) is garbled


def test_photo_always_needs_ocr(tmp_path):
    red_top().save(tmp_path / "r.png")
    (page,) = run(tmp_path / "r.png", tmp_path).pages
    assert page.text is None and page.ocr_reason == "it is an image"


# --- quality ---


def test_quality_scores_move_the_right_way(tmp_path):
    (page,) = run(make_pdf(tmp_path / "q.pdf", draw_receipt), tmp_path).pages
    with Image.open(page.image_path) as image:
        image.load()
    good = measure(image)
    assert good == page.quality and good.short_side == 1500
    assert measure(image.filter(ImageFilter.GaussianBlur(4))).sharpness < good.sharpness / 5
    assert measure(image.point(lambda v: v // 3)).brightness < good.brightness / 2
    assert measure(image.point(lambda v: 200 + v // 6)).contrast < good.contrast / 3
