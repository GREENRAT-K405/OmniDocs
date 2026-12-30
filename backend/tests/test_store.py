import datetime as dt
from decimal import Decimal as D

import pytest

from omnidocs.pipeline.record import Amount, Date, LineItem, Record, Source, Text
from omnidocs.pipeline.validation import validate
from omnidocs.review.doubts import find_doubts, is_spot_check
from omnidocs.review.store import NotPossible, Store

FILE = "00000001" + "a" * 56  # not picked for a spot check
SPOT = "00000014" + "a" * 56  # 0x14 is 20, so it is picked


def record(**changes):
    fields = {
        "vendor": Text(value="Tea & Co"),
        "date": Date(value=dt.date(2026, 3, 14)),
        "items": (LineItem(description=Text(value="Tea"), amount=Amount(value=D("45.00"))),),
        "subtotal": Amount(value=D("45.00")),
        "tax": Amount(value=D("2.70")),
        "total": Amount(value=D("47.70")),
    }
    return Record(**fields | changes)


UNCLEAR_TAX = Amount(options=(D("5.40"), D("2.70")))


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "test.db")
    yield store
    store.close()


def reasons(document):
    return [(d.field, d.reason) for d in document.doubts]


# --- who needs a person -----------------------------------------------------------------------


def test_a_clear_document_passes(store):
    document = store.add(FILE, "a.jpg", record())
    assert (document.status, document.doubts) == ("passed", ())


@pytest.mark.parametrize(
    "changes, field, reason",
    [
        ({"tax": UNCLEAR_TAX}, "tax", "more than one"),
        ({"vendor": Text(options=("Tea",))}, "vendor", "could not be confirmed"),
        ({"date": Date(source=Source(page=1, text="1#/3", box=(0, 0, 1, 1)))}, "date", "could not be read"),
        ({"vendor": Text()}, "vendor", "not found"),
        ({"items": (LineItem(description=Text(options=("Tea",))),)}, "items", "item 1"),
        ({"tax": Amount(value=D("9.00"))}, None, "sums do not agree"),
        ({"items": (), "subtotal": Amount(), "tax": Amount()}, None, "no sum confirms"),
    ],
)
def test_any_doubt_sends_it_to_a_person(store, changes, field, reason):
    document = store.add(FILE, "a.jpg", record(**changes))
    assert document.status == "to review"
    assert any(f == field and reason in text for f, text in reasons(document))


def test_fields_that_are_often_not_there_are_no_doubt():
    r = record(discount=Amount(), invoice_number=Text())
    assert find_doubts(r, validate(r)) == ()


def test_some_clear_documents_are_checked_anyway(store):
    document = store.add(SPOT, "a.jpg", record())
    assert (document.status, document.spot_check, document.doubts) == ("to review", True, ())
    assert sum(is_spot_check(f"{n:08x}") for n in range(2000)) == 100


# --- deciding ---------------------------------------------------------------------------------


def test_a_correction_is_kept_beside_the_machine_value_and_the_sums_run_again(store):
    assert store.add(FILE, "a.jpg", record(tax=Amount(value=D("9.00")))).validation.verdict == "failed"
    document = store.correct(FILE, "tax", "2.70")
    assert document.record.tax.value == D("2.70")
    assert document.machine.tax.value == D("9.00")
    assert document.validation.verdict == "passed"
    assert document.status == "to review"  # until the person approves it


def test_accept_absent_and_undo(store):
    store.add(FILE, "a.jpg", record(vendor=Text()))
    assert store.mark_absent(FILE, "vendor").doubts == ()
    assert reasons(store.undo(FILE, "vendor")) == [("vendor", "not found")]
    assert store.accept(FILE, "total").decisions["total"].value == "47.70"


def test_items_are_corrected_as_a_whole_list(store):
    store.add(FILE, "a.jpg", record(items=(LineItem(description=Text(options=("T",))),)))
    rows = [
        {"description": " Tea ", "quantity": "2", "unit_price": "10.00", "amount": "20.00"},
        {"description": "Cake", "amount": "25.00"},
    ]
    document = store.correct(FILE, "items", rows)
    assert [i.description.value for i in document.record.items] == ["Tea", "Cake"]
    assert document.record.items[1].quantity.status == "missing"
    assert document.validation.verdict == "passed"
    assert store.mark_absent(FILE, "items").record.items == ()


def test_every_decision_stays_in_the_history(store):
    store.add(FILE, "a.jpg", record())
    for value in ("1.00", "2.00"):
        store.correct(FILE, "tax", value)
    store.undo(FILE, "tax")
    history = store.history(FILE)
    assert [(d.action, d.value) for d in history] == [("value", "1.00"), ("value", "2.00"), ("undo", None)]
    assert {d.machine["value"] for d in history} == {"2.70"}
    assert store.get(FILE).record.tax.value == D("2.70")


@pytest.mark.parametrize(
    "field, value",
    [
        ("total", "abc"),
        ("total", "NaN"),
        ("date", "31/31/2026"),
        ("vendor", "  "),
        ("items", [{"description": "Tea", "price": "1"}]),  # a misspelled column
    ],
)
def test_a_value_that_does_not_fit_is_refused(store, field, value):
    store.add(FILE, "a.jpg", record())
    with pytest.raises(ValueError):
        store.correct(FILE, field, value)
    assert store.history(FILE) == []


def test_impossible_requests_are_explained(store):
    store.add(FILE, "a.jpg", record(tax=UNCLEAR_TAX, items=(LineItem(amount=UNCLEAR_TAX),)))
    for request in (
        lambda: store.get("b" * 64),
        lambda: store.correct(FILE, "totl", "1"),
        lambda: store.accept(FILE, "tax"),
        lambda: store.accept(FILE, "items"),
        lambda: store.accept(FILE, "discount"),  # nothing was found
    ):
        with pytest.raises(NotPossible):
            request()


# --- approving --------------------------------------------------------------------------------


def test_every_doubtful_field_needs_a_decision_before_approval(store):
    store.add(FILE, "a.jpg", record(tax=UNCLEAR_TAX, vendor=Text()))
    with pytest.raises(NotPossible, match="vendor, tax"):
        store.approve(FILE)
    store.correct(FILE, "tax", "2.70")
    store.mark_absent(FILE, "vendor")
    assert store.approve(FILE).status == "approved"


def test_a_person_may_approve_a_paper_whose_sums_are_wrong(store):
    store.add(FILE, "a.jpg", record(tax=Amount(value=D("9.00"))))
    document = store.approve(FILE)
    assert (document.status, document.validation.verdict) == ("approved", "failed")


def test_an_approved_document_must_be_reopened_to_change_it(store):
    store.add(FILE, "a.jpg", record())
    store.correct(FILE, "vendor", "Tea and Co")
    store.approve(FILE)
    with pytest.raises(NotPossible, match="Reopen"):
        store.correct(FILE, "vendor", "Other")
    document = store.reopen(FILE)
    assert (document.status, document.record.vendor.value) == ("to review", "Tea and Co")


# --- reading the same file again --------------------------------------------------------------


def test_reading_again_keeps_the_decisions(store):
    store.add(FILE, "a.jpg", record(tax=UNCLEAR_TAX))
    store.correct(FILE, "tax", "2.70")
    store.accept(FILE, "vendor")
    document = store.add(FILE, "copy.jpg", record(tax=Amount(value=D(9)), vendor=Text(value="Wrong")))
    assert len(store.documents()) == 1
    assert (document.record.tax.value, document.machine.tax.value) == (D("2.70"), D(9))
    assert document.record.vendor.value == "Tea & Co"
    assert document.status == "to review"


def test_reading_again_never_changes_an_approved_document(store):
    store.add(FILE, "a.jpg", record())
    store.approve(FILE)
    document = store.add(FILE, "a.jpg", record(total=Amount(value=D("99.00"))))
    assert (document.status, document.record.total.value) == ("approved", D("47.70"))
    assert document.machine.total.value == D("99.00")


# --- the file ---------------------------------------------------------------------------------


def test_everything_is_still_there_after_a_restart(store, tmp_path):
    r = record(tax=Amount(value=D("2.70"), source=Source(page=1, text="2.70", box=(1, 2, 3, 4), label="Tax")))
    store.add(FILE, "a.jpg", r, "rules", ("a warning",))
    store.correct(FILE, "date", dt.date(2026, 3, 15))
    before = store.get(FILE)
    store.close()
    again = Store(tmp_path / "test.db")
    assert again.get(FILE) == before
    assert before.machine == r  # exact amounts, and the place on the page
    assert before.warnings == ("a warning",)
    again.close()


def test_documents_can_be_listed_by_status(store):
    store.add(FILE, "clear.jpg", record())
    store.add("00000002" + "b" * 56, "doubt.jpg", record(vendor=Text()))
    assert [d.name for d in store.documents()] == ["clear.jpg", "doubt.jpg"]
    assert [d.name for d in store.documents("to review")] == ["doubt.jpg"]
