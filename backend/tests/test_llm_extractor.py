"""The model is replaced by fixed answers here, so the tests are quick and do not need Ollama."""

import io
import json
import urllib.error
from datetime import date
from decimal import Decimal

import pytest

from omnidocs.pipeline import llm_extractor
from omnidocs.pipeline.llm_extractor import Answer, ModelError, ask_model, improve
from omnidocs.pipeline.ocr import PageText
from omnidocs.pipeline.preprocessing import TextLine
from omnidocs.pipeline.rules import extract
from omnidocs.pipeline.validation import settle, validate


def page(*rows):
    lines = []
    for i, row in enumerate(rows):
        for text, x in zip((row,) if isinstance(row, str) else row, (60, 700)):
            y = 50 + i * 60
            lines.append(TextLine(text, (x, y, x + len(text) * 15, y + 30), 0.99))
    return PageText(1, "ocr", tuple(lines), 0.99)


def read(rows, items=(), **answer):
    """The record after the rules, and after the model has helped."""
    pages = [page(*rows)]
    lines = [dict(zip(("description", "quantity", "unit_price", "amount"), item)) for item in items]
    before = settle(extract(pages))
    return before, improve(before, [], pages, ask=lambda _: Answer(items=lines, **answer))


# Every product takes two lines, which the rules do not understand
TWO_LINES = (
    ("Example Fashion Ltd", "Tel: 555 0100"),
    ("400100200 1PC", "50.00"),
    ("BLUE SHIRT /", "47.62"),
    ("400100300 1PC", "30.00"),
    ("RED SOCKS /", "28.57"),
    ("Total", "80.00"),
)
ITEMS = (("Blue Shirt", "1 PC", "50.00", "50.00"), ("Red Socks", "1 PC", "30.00", "30.00"))


def test_model_fixes_a_layout_that_the_rules_do_not_know():
    before, after = read(TWO_LINES, ITEMS, total="80.00")
    assert validate(before).verdict == "failed"
    assert validate(after).verdict == "passed"
    assert [i.description.value for i in after.items] == ["Blue Shirt", "Red Socks"]
    assert [i.amount.value for i in after.items] == [50, 30]
    assert after.items[0].amount.source.text == "50.00"
    assert after.items[0].description.source.text == "BLUE SHIRT /"  # as OCR read it


def test_price_that_is_not_on_the_page_is_not_accepted():
    wrong = (ITEMS[0], ("Red Socks", "1 PC", "39.00", "39.00"))
    _, after = read(TWO_LINES, wrong, total="80.00")
    assert after.items[0].amount.status == "found"
    assert after.items[1].amount.status == "unclear"
    assert after.items[1].amount.options == (39,)
    assert validate(after).verdict != "passed"


def test_one_printed_price_cannot_be_used_twice():
    _, after = read(TWO_LINES, (ITEMS[0], ("Red Socks", "1", "50.00", "50.00")), total="80.00")
    assert [i.amount.status for i in after.items] == ["found", "unclear"]


def test_amount_with_another_label_is_not_the_total():
    _, after = read(("Shop", ("Cash", "50.00"), ("Change", "2.30")), total="50.00")
    assert after.total.value is None


def test_total_repeated_as_subtotal_is_dropped():
    _, after = read(("Shop", ("Total", "47.70")), subtotal="47.70", total="47.70")
    assert after.subtotal.status == "missing"
    assert after.total.value == Decimal("47.70")


def test_sums_choose_when_model_and_ocr_disagree():
    # OCR misread the tax. The model saw the right digits, and only those fit the sum.
    rows = ("Shop", ("Subtotal", "45.00"), ("Tax", "2.10"), ("Total", "47.70"))
    before, after = read(rows, subtotal="45.00", tax="2.70", total="47.70")
    assert before.tax.value == Decimal("2.10")
    assert after.tax.value == Decimal("2.70")
    assert after.tax.options == (Decimal("2.10"), Decimal("2.70"))  # both stay visible


def test_disagreement_without_a_sum_stays_unclear():
    _, after = read(("Shop", ("Total", "47.10")), total="47.70")
    assert after.total.status == "unclear"
    assert set(after.total.options) == {Decimal("47.10"), Decimal("47.70")}


def test_invented_receipt_is_never_accepted():
    _, after = read(("~~",), subtotal="45.00", tax="2.70", total="47.70", vendor="KFC", date="14/03/2026")
    assert validate(after).verdict == "unchecked"
    for name in ("vendor", "date", "subtotal", "tax", "total"):
        assert getattr(after, name).status == "unclear"


def test_names_and_dates_must_be_on_the_page():
    rows = ("Exampel Trading", "No AB12 3456 14/03/2026", ("Total", "47.70"))
    _, after = read(rows, vendor="Example Trading", invoice_number="AB12 3456", date="14/03/2026")
    assert after.vendor.value == "Example Trading"  # OCR misspelled it
    assert after.vendor.source.text == "Exampel Trading"
    assert after.invoice_number.value == "AB12 3456"
    assert after.date.value == date(2026, 3, 14)

    _, after = read(rows, invoice_number="AB12 3450", date="14/03/2028")
    assert after.invoice_number.status == "unclear"
    assert after.date.value == date(2026, 3, 14)  # an invented date does not disturb a printed one


def test_product_is_not_taken_for_the_vendor():
    _, after = read(TWO_LINES[1:], ITEMS, vendor="BLUE SHIRT", total="80.00")
    assert after.vendor.value is None


def test_price_for_two_is_not_the_price_of_one():
    rows = ("Shop", ("2 Tea", "46.00"), ("Total", "46.00"))
    _, after = read(rows, (("Tea", "2", "46.00", "46.00"),), total="46.00")
    assert after.items[0].quantity.value == 2
    assert after.items[0].unit_price.status == "missing"


# --- talking to Ollama ------------------------------------------------------------------------


def reply(monkeypatch, content, reason="stop"):
    sent = []

    def urlopen(request, timeout):
        sent.append(json.loads(request.data))
        return io.BytesIO(json.dumps({"message": {"content": content}, "done_reason": reason}).encode())

    monkeypatch.setattr(llm_extractor.urllib.request, "urlopen", urlopen)
    return sent


def test_answer_is_read_and_missing_values_are_allowed(monkeypatch, tmp_path):
    sent = reply(monkeypatch, '```json\n{"total": 47.7, "tax": null, "items": [{"description": "Tea"}]}\n```')
    images = []
    for n in range(6):
        images.append(tmp_path / f"{n}.png")
        images[-1].write_bytes(bytes([n]))
    answer = ask_model(images)
    assert (answer.total, answer.tax, answer.items[0].description) == ("47.7", None, "Tea")
    pages = sent[0]["messages"][-1]["images"]
    assert pages == [llm_extractor._encode(images[n]) for n in (0, 1, 2, 5)]  # keeps the last page


@pytest.mark.parametrize(
    ("content", "reason"), [("not json", "stop"), ("[1]", "stop"), ('{"total": "1"}', "length")]
)
def test_bad_answers_are_refused(monkeypatch, content, reason):
    reply(monkeypatch, content, reason)
    with pytest.raises(ModelError):
        ask_model([])


@pytest.mark.parametrize(
    "error",
    [urllib.error.URLError("refused"), TimeoutError(), urllib.error.HTTPError("", 404, "", {}, None)],
)
def test_missing_ollama_or_model_is_a_clear_error(monkeypatch, error):
    def fail(*_, **__):
        raise error

    monkeypatch.setattr(llm_extractor.urllib.request, "urlopen", fail)
    with pytest.raises(ModelError, match="Ollama"):
        ask_model([])


def test_a_model_that_names_half_the_tax_does_not_settle_it():
    rows = (("Tea", "100.00"), ("GST", "3.00"), ("PST", "2.00"), ("Total", "109.00"))
    before, after = read(rows, tax="3.00", total="109.00")
    assert before.tax.status == after.tax.status == "unclear"
    assert 5 in after.tax.options
