import pypdfium2 as pdfium
import pytest
from PIL import Image

from omnidocs.pipeline import intake as mod
from omnidocs.pipeline.intake import Accepted, Rejected, intake


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "receipt.jpg"
    Image.effect_noise((400, 600), 60).convert("RGB").save(path)
    return path


def make_pdf(path, pages=1):
    doc = pdfium.PdfDocument.new()
    for _ in range(pages):
        doc.new_page(300, 500)
    doc.save(path)
    return path


@pytest.mark.parametrize("ext", ["jpg", "png", "webp", "tiff", "bmp"])
def test_accepts_images_and_keeps_the_original_bytes(tmp_path, ext):
    path = tmp_path / f"r.{ext}"
    Image.new("RGB", (50, 80), "white").save(path)
    r = intake(path, tmp_path / "data")
    assert isinstance(r, Accepted) and r.kind == ext and r.warnings == ()
    assert r.stored_path.read_bytes() == path.read_bytes()


def test_accepts_phone_mpo_as_jpeg(tmp_path):
    path = tmp_path / "phone.jpg"
    a, b = Image.new("RGB", (50, 80), "white"), Image.new("RGB", (50, 80), "red")
    a.save(path, format="MPO", save_all=True, append_images=[b])
    r = intake(path, tmp_path / "data")
    assert isinstance(r, Accepted) and (r.kind, r.pages) == ("jpg", 1)


def test_accepts_pdf_and_only_warns_about_many_pages(tmp_path):
    r = intake(make_pdf(tmp_path / "a.pdf", 2), tmp_path / "data")
    assert (r.kind, r.pages, r.warnings) == ("pdf", 2, ())
    r = intake(make_pdf(tmp_path / "b.pdf", 11), tmp_path / "data")
    assert isinstance(r, Accepted) and "11 pages" in r.warnings[0]


def test_wrong_extension_does_not_matter(tmp_path, photo):
    renamed = photo.rename(tmp_path / "receipt.pdf")
    r = intake(renamed, tmp_path / "data")
    assert isinstance(r, Accepted) and r.kind == "jpg"


def test_cut_off_photo_is_accepted_with_a_warning(tmp_path, photo):
    data = photo.read_bytes()
    photo.write_bytes(data[: len(data) // 2])
    r = intake(photo, tmp_path / "data")
    assert isinstance(r, Accepted) and "cut off" in r.warnings[0]


def test_same_file_twice_is_fine_and_stored_once(tmp_path, photo):
    first = intake(photo, tmp_path / "data")
    second = intake(photo, tmp_path / "data", original_name="copy.jpg")
    assert isinstance(second, Accepted) and second.stored_path == first.stored_path
    assert len([p for p in (tmp_path / "data").rglob("*") if p.is_file()]) == 1


def test_dangerous_name_is_only_a_label(tmp_path, photo):
    r = intake(photo, tmp_path / "data", original_name="../../evil.jpg")
    assert r.original_name == "../../evil.jpg"
    assert r.stored_path.is_relative_to(tmp_path / "data") and "evil" not in str(r.stored_path)


@pytest.mark.parametrize(
    "content, reason",
    [
        (b"", "empty"),
        (b"just some text", "unsupported"),
        (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 50, "unsupported"),
        (b"%PDF-1.7 not really a pdf", "unreadable"),
    ],
)
def test_unusable_files_give_a_reason_and_store_nothing(tmp_path, content, reason):
    path = tmp_path / "bad.jpg"
    path.write_bytes(content)
    r = intake(path, tmp_path / "data")
    assert isinstance(r, Rejected) and r.reason == reason and r.detail
    assert not (tmp_path / "data").exists()


def test_limits(tmp_path, photo, monkeypatch):
    monkeypatch.setattr(mod, "MAX_PIXELS", 100)
    assert intake(photo, tmp_path / "data").reason == "too_large"
    monkeypatch.setattr(mod, "MAX_BYTES", 100)
    assert intake(photo, tmp_path / "data").reason == "too_large"


def test_storage_failure_raises_and_leaves_no_partial_file(tmp_path, photo, monkeypatch):
    def full_disk(*_):
        raise OSError("No space left on device")

    monkeypatch.setattr(mod.os, "replace", full_disk)
    with pytest.raises(OSError):
        intake(photo, tmp_path / "data")
    assert not [p for p in (tmp_path / "data").rglob("*") if p.is_file()]
