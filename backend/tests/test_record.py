from decimal import Decimal

from omnidocs.pipeline.parsing import parse_amount, parse_date
from omnidocs.pipeline.record import Amount, Date, LineItem, Record, Source, Text


def source(text, label=None):
    return Source(page=1, text=text, box=(10, 20, 110, 50), label=label, confidence=0.98)


def amount(text, label=None):
    return Amount.from_reading(parse_amount(text), source(text, label))


def test_status_says_whether_a_field_can_be_used():
    assert amount("47.70").status == "found"
    assert amount("0.00").status == "found"  # zero is a value, not a missing one
    assert amount("4S.00").status == "unreadable"
    assert Amount().status == "missing"

    unclear = amount("45.000")
    assert unclear.status == "unclear"
    assert unclear.value is None
    assert set(unclear.options) == {Decimal(45000), Decimal(45)}


def test_empty_record_has_every_field_missing():
    record = Record()
    assert record.items == ()
    assert record.total.status == record.vendor.status == record.date.status == "missing"


def test_record_survives_json_exactly():
    record = Record(
        vendor=Text(value="Kedai Maju", source=source("Kedai Maju")),
        date=Date.from_reading(parse_date("03/04/2026"), source("03/04/2026", "Date")),
        items=(LineItem(description=Text(value="Tea"), amount=amount("1.10")),),
        total=amount("47.70", "TOTAL"),
    )
    text = record.model_dump_json()
    assert '"value":"47.70"' in text  # money is written as text, so no digits are lost
    assert '"status":"unclear"' in text
    assert Record.model_validate_json(text) == record
