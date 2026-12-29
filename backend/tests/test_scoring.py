import datetime as dt
from decimal import Decimal as D

import pytest

from omnidocs.evaluation.samples import Answers
from omnidocs.evaluation.scoring import score, table, tally
from omnidocs.pipeline.record import FieldValue, LineItem, Record, Source


def found(value):
    return FieldValue(value=value)


def item(name, amount=None, quantity=None):
    number = lambda v: FieldValue() if v is None else found(D(v))
    return LineItem(description=found(name), amount=number(amount), quantity=number(quantity))


def results(record, accepted=True, **answers):
    scored = score(record, Answers(**answers), accepted)
    return [(f.field, f.result) for f in scored.fields]


def one(record, **answers):
    [(_, result)] = results(record, **answers)
    return result


def test_the_four_results():
    assert one(Record(total=found(D("12.5"))), total="12.50") == "correct"
    assert one(Record(total=found(D("12.51"))), total="12.50") == "wrong"
    assert one(Record(total=FieldValue(options=(D("12.50"), D(9)))), total="12.50") == "flagged"
    assert one(Record(), total="12.50") == "missing"


def test_a_value_that_could_not_be_read_is_flagged():
    source = Source(page=1, text="1#.5O", box=(0, 0, 1, 1))
    assert one(Record(total=FieldValue(source=source)), total="12.50") == "flagged"


def test_any_accepted_answer_is_correct():
    assert one(Record(subtotal=found(D(90))), subtotal=["100", "90"]) == "correct"


def test_a_value_that_is_not_on_the_page():
    assert results(Record(), vendor=None) == []  # rightly left empty, so nothing to count
    assert one(Record(vendor=found("Tea & Co")), vendor=None) == "wrong"


def test_a_field_without_an_answer_is_not_scored():
    assert results(Record(vendor=found("Tea & Co"), total=found(D(5))), total="5") == [("total", "correct")]


def test_zero_and_no_line_at_all_are_the_same_except_for_the_total():
    assert one(Record(), discount="0.00") == "correct"
    assert results(Record(discount=found(D("0.00"))), discount=None) == []
    assert one(Record(), total="0.00") == "missing"
    assert one(Record(tax=found(D(3))), tax="0.00") == "wrong"


def test_the_minus_sign_of_a_discount_is_style_but_not_that_of_a_total():
    assert one(Record(discount=found(D(-5))), discount="5") == "correct"
    assert one(Record(total=found(D(-5))), total="5") == "wrong"


@pytest.mark.parametrize(
    "read, result",
    [
        ("NORTHLIGHT  SUPPLIES", "correct"),
        ("Northl1ght Supplies", "wrong"),  # a digit that is not there
        ("Northlignt Supplies", "correct"),  # one letter misread
        ("Northlight", "wrong"),
    ],
)
def test_names_may_differ_a_little(read, result):
    assert one(Record(vendor=found(read)), vendor="Northlight Supplies") == result


def test_invoice_numbers_and_dates_must_be_exact():
    assert one(Record(invoice_number=found("INV 25/40")), invoice_number="INV-25/40") == "correct"
    assert one(Record(invoice_number=found("INV-25/4O")), invoice_number="INV-25/40") == "wrong"
    assert one(Record(date=found(dt.date(2026, 4, 3))), date="2026-03-04") == "wrong"


def test_a_missed_item_does_not_make_the_others_wrong():
    record = Record(items=(item("Tea", 2), item("Cake", 5)))
    answers = [{"description": d, "amount": a} for d, a in (("Tea", 2), ("Soup", 7), ("Cake", 5))]
    assert [r for _, r in results(record, items=answers)] == ["correct"] * 2 + ["missing"] * 2 + [
        "correct"
    ] * 2


def test_an_item_with_a_wrong_amount_is_still_the_same_item():
    answers = [{"description": "Desk lamp", "amount": "50"}]
    assert results(Record(items=(item("Desk lamp", 58),)), items=answers) == [
        ("item description", "correct"),
        ("item amount", "wrong"),
    ]


def test_repeated_items_are_paired_in_order():
    record = Record(items=(item("Tea", 2, 1), item("Tea", 6, 3)))
    answers = [{"description": "Tea", "amount": a, "quantity": q} for a, q in ((2, 1), (6, 3))]
    assert {r for _, r in results(record, items=answers)} == {"correct"}


def test_a_line_that_is_not_an_item_is_wrong():
    record = Record(items=(item("Tea", 2), item("GSTIN 24", 99)))
    assert ("extra item", "wrong") in results(record, items=[{"description": "Tea", "amount": "2"}])


def test_wrong_is_unnoticed_only_when_the_sums_passed():
    record, answers = (
        Record(vendor=found("Soup Bar"), total=found(D(5))),
        Answers(vendor="Tea & Co", total="5"),
    )
    accepted, for_a_person = score(record, answers, True), score(record, answers, False)
    assert [f.field for f in accepted.unnoticed] == ["vendor"]
    assert for_a_person.unnoticed == ()
    counts = tally([accepted, for_a_person])
    assert counts["vendor"] == {"wrong": 2, "unnoticed": 1}
    assert counts["total"] == {"correct": 2}
    assert table(counts).splitlines()[-1].split() == ["ALL", "2", "0", "0", "2", "1"]
