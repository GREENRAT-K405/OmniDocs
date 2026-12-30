import sys
from decimal import Decimal

from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas

from omnidocs.pipeline import run
from omnidocs.pipeline.intake import Rejected
from omnidocs.pipeline.llm_extractor import Answer, ModelError
from omnidocs.pipeline.run import Output, process
from omnidocs.review.store import DATABASE, Store

ROWS = [
    ("Example Trading Ltd", ""),
    ("Date: 14/03/2026", ""),
    ("Green Tea", "45.00"),
    ("Tax", "2.70"),
    ("TOTAL", "47.70"),
]


def check(result):
    assert result.record.vendor.value == "Example Trading Ltd"
    assert result.record.total.value == Decimal("47.70")
    assert result.record.tax.value == Decimal("2.70")
    assert [i.description.value for i in result.record.items] == ["Green Tea"]
    assert result.validation.verdict == "passed"  # 45.00 + 2.70 = 47.70
    saved = Output.model_validate_json(result.json_path.read_text(encoding="utf-8"))
    assert (saved.record, saved.validation) == (result.record, result.validation)


def test_photo_to_json(tmp_path):
    image = Image.new("RGB", (1000, 700), "white")
    pen, font = ImageDraw.Draw(image), ImageFont.load_default(36)
    for i, row in enumerate(ROWS):
        for x, text in zip((60, 780), row):
            pen.text((x, 60 + i * 110), text, font=font, fill="#222")
    image.save(tmp_path / "receipt.png")
    check(process(tmp_path / "receipt.png", tmp_path / "data"))


def test_digital_pdf_to_json(tmp_path):
    pdf = canvas.Canvas(str(tmp_path / "invoice.pdf"))
    for i, row in enumerate(ROWS):
        for x, text in zip((60, 480), row):
            pdf.drawString(x, 780 - i * 30, text)
    pdf.save()
    result = process(tmp_path / "invoice.pdf", tmp_path / "data")
    check(result)
    assert result.record.total.source.confidence is None  # copied from the PDF, not read by OCR


def test_bad_file_does_not_stop_the_others(tmp_path, monkeypatch, capsys):
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    Image.new("RGB", (400, 400), "white").save(tmp_path / "blank.png")
    assert isinstance(process(tmp_path / "bad.pdf", tmp_path / "data"), Rejected)

    real = process
    monkeypatch.setattr(
        run, "process", lambda path, **known: real(path, tmp_path / "data", **known | {"ask": None})
    )
    files = [str(tmp_path / name) for name in ("bad.pdf", "gone.png", "blank.png")]
    monkeypatch.setattr(sys, "argv", ["run", *files, "--currency", "eur"])
    assert run.main() == 1
    out = capsys.readouterr().out
    assert "REJECTED" in out and "SKIPPED" in out and "JSON:" in out
    store = Store(tmp_path / "data" / DATABASE)  # beside the files, not in the user's own data
    assert [(d.name, d.status) for d in store.documents()] == [("blank.png", "to review")]
    store.close()


def test_model_is_asked_only_when_the_sums_do_not_pass(tmp_path):
    asked = []

    def unavailable(images):
        asked.append(images)
        raise ModelError("Ollama could not be reached")

    for name, change in (("good", ""), ("bad", "9")):
        pdf = canvas.Canvas(str(tmp_path / f"{name}.pdf"))
        for i, (label, amount) in enumerate(ROWS):
            pdf.drawString(60, 780 - i * 30, label)
            pdf.drawString(480, 780 - i * 30, change + amount if label == "TOTAL" else amount)
        pdf.save()

    assert process(tmp_path / "good.pdf", tmp_path / "data", ask=unavailable).read_by == "rules"
    assert asked == []
    result = process(tmp_path / "bad.pdf", tmp_path / "data", ask=unavailable)
    assert len(asked) == 1
    assert result.read_by == "rules"  # the rules' record is kept
    assert "not used" in result.warnings[-1]


def test_model_is_asked_about_unclear_names_but_never_costs_a_passing_record(tmp_path):
    pdf = canvas.Canvas(str(tmp_path / "merged.pdf"))
    for i, (label, amount) in enumerate([*ROWS[:2], ("2 0417 ACME Green Tea", "45.00"), *ROWS[3:]]):
        pdf.drawString(60, 780 - i * 30, label)
        pdf.drawString(480, 780 - i * 30, amount)
    pdf.save()

    def model(amount):
        item = {"description": "Green Tea", "amount": amount}
        return lambda images: Answer(items=[item], total="47.70")

    good = process(tmp_path / "merged.pdf", tmp_path / "data", ask=model("45.00"))
    assert (good.read_by, good.validation.verdict) == ("rules and model", "passed")
    assert good.record.items[0].description.value == "Green Tea"

    bad = process(tmp_path / "merged.pdf", tmp_path / "data", ask=model("2.70"))
    assert bad.validation.verdict == "passed"
    assert bad.record.items[0].amount.value == Decimal("45.00")
