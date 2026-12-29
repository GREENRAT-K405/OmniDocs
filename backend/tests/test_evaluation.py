import json

import pytest
from PIL import Image
from reportlab.pdfgen import canvas

from omnidocs.evaluation.run import Way, evaluate, report, save
from omnidocs.evaluation.samples import load_samples
from omnidocs.pipeline.intake import Rejected
from omnidocs.pipeline.llm_extractor import Answer, ModelError
from omnidocs.pipeline.run import read_file

ROWS = [("Example Trading Ltd", ""), ("Green Tea", "45.00"), ("Tax", "2.70"), ("TOTAL", "47.70")]
ANSWERS = {
    "kind": "invented",
    "condition": "clean",
    "currency": "EUR",
    "day_first": True,
    "answers": {"vendor": "Example Trading Ltd", "tax": "2.70", "total": "47.70"},
}


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "samples"


def add(folder, name, rows=ROWS, answers=ANSWERS):
    folder.mkdir(exist_ok=True)
    pdf = canvas.Canvas(str(folder / f"{name}.pdf"))
    for i, row in enumerate(rows):
        for x, text in zip((60, 480), row):
            pdf.drawString(x, 780 - i * 30, text)
    pdf.save()
    (folder / f"{name}.json").write_text(json.dumps(answers))


def test_each_sample_is_run_four_ways(folder):
    add(folder, "good")
    outcomes = evaluate(load_samples(folder), ask=lambda images: Answer(), workers=1)
    assert [o.way for o in outcomes] == [Way(p, m) for p in (True, False) for m in (False, True)]
    prepared = [o for o in outcomes if o.way.preprocess]
    assert all(f.result == "correct" for o in prepared for f in o.score.fields)
    assert all(o.score.accepted for o in prepared)


def test_without_preprocessing_a_digital_pdf_goes_through_ocr(folder, tmp_path):
    add(folder, "good")
    for preprocess, ocr in ((True, False), (False, True)):
        file = read_file(folder / "good.pdf", tmp_path / str(preprocess), preprocess)
        lines = [line for page in file.pages for line in page.lines]
        assert all((line.confidence is not None) == ocr for line in lines)


def test_without_preprocessing_a_sideways_photo_stays_sideways(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # "turn me a quarter"
    Image.new("RGB", (400, 300), "white").save(tmp_path / "photo.jpg", exif=exif)
    sizes = []
    for preprocess in (True, False):
        file = read_file(tmp_path / "photo.jpg", tmp_path / str(preprocess), preprocess)
        with Image.open(file.images[0]) as image:
            sizes.append(image.size)
    assert sizes == [(300, 400), (400, 300)]


def test_a_model_that_does_not_answer_is_shown_in_the_report(folder):
    def unavailable(images):
        raise ModelError("Ollama could not be reached")

    add(folder, "bad", [*ROWS[:-1], ("TOTAL", "99.00")])
    text = report(evaluate(load_samples(folder), unavailable, workers=1))
    assert "PROBLEMS" in text and "bad: the backup model was not used: Ollama could not be reached" in text


def test_a_rejected_file_counts_as_missing_values(folder, tmp_path):
    add(folder, "broken")
    (folder / "broken.pdf").write_bytes(b"not a pdf")
    assert isinstance(read_file(folder / "broken.pdf", tmp_path), Rejected)
    outcomes = evaluate(load_samples(folder), ask=None, workers=1)
    assert {f.result for o in outcomes for f in o.score.fields} == {"missing"}
    assert "broken: " in report(outcomes)


def test_the_same_image_is_shown_to_the_model_once(tmp_path, folder):
    asked = []

    def ask(images):
        asked.append(images)
        return Answer()

    folder.mkdir()
    Image.new("RGB", (400, 300), "white").save(folder / "blank.png")
    (folder / "blank.json").write_text(json.dumps(ANSWERS))
    evaluate(load_samples(folder), ask, workers=1)
    assert len(asked) == 1


def test_report_lists_unnoticed_values_and_is_saved(folder, tmp_path):
    wrong_name = ANSWERS | {"answers": ANSWERS["answers"] | {"vendor": "Other Shop"}}
    add(folder, "good")
    add(folder, "named", answers=wrong_name)
    outcomes = evaluate(load_samples(folder), ask=None, workers=1)
    text = report(outcomes)
    assert "named: vendor is Example Trading Ltd, not Other Shop" in text
    assert "PROBLEMS" not in text
    path = save(outcomes, text, tmp_path / "reports")
    assert path.read_text().startswith("INVENTED: 2 documents")
    assert len(json.loads(path.with_name("values.json").read_text())) == 4
