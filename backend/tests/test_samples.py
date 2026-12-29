import json
from decimal import Decimal

import pytest

from omnidocs.evaluation.samples import load_samples, write_check_page

GOOD = {
    "kind": "invented",
    "condition": "clean",
    "currency": "EUR",
    "day_first": True,
    "answers": {"vendor": "Tea & Co", "total": ["12.00", "10.00"], "tax": None},
}


def add(folder, name, details=GOOD, document=".png"):
    folder.mkdir(parents=True, exist_ok=True)
    if document:
        (folder / f"{name}{document}").write_bytes(b"x")
    if details:
        (folder / f"{name}.json").write_text(json.dumps(details))


def test_one_answer_several_answers_and_not_on_the_page(tmp_path):
    add(tmp_path, "a")
    answers = load_samples(tmp_path)[0].details.answers
    assert answers.vendor == ("Tea & Co",)
    assert answers.total == (Decimal("12.00"), Decimal("10.00"))
    assert answers.tax is None and "tax" in answers.scored  # the page shows no tax


def test_a_field_left_out_is_not_scored(tmp_path):
    add(tmp_path, "a")
    assert load_samples(tmp_path)[0].details.answers.scored == {"vendor", "total", "tax"}


def test_samples_in_subfolders_are_found(tmp_path):
    add(tmp_path, "a")
    add(tmp_path / "private", "mine", document=".pdf")
    assert [s.name for s in load_samples(tmp_path)] == ["a", "private/mine"]


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"details": None}, "no answers"),
        ({"document": None}, "no document"),
        ({"details": GOOD | {"answers": {"totl": "1"}}}, "totl"),
        ({"details": GOOD | {"answers": {"total": "abc"}}}, "total"),
    ],
)
def test_a_broken_sample_is_an_error_and_not_skipped(tmp_path, changes, message):
    add(tmp_path, "good")
    add(tmp_path, "bad", **changes)
    with pytest.raises(ValueError, match=message):
        load_samples(tmp_path)


def test_check_page_shows_unchecked_samples_first_and_escapes_text(tmp_path):
    add(tmp_path, "a", GOOD | {"checked": True})
    add(tmp_path, "b")
    page = write_check_page(tmp_path).read_text()
    assert page.index("<h2>b</h2>") < page.index("<h2>a</h2>")
    assert "Tea &amp; Co" in page and "12.00 or 10.00" in page and "(not on the page)" in page
