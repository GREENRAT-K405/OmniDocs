from decimal import Decimal

import pytest

from omnidocs.pipeline.record import Amount, LineItem, Record, Text
from omnidocs.pipeline.validation import settle, validate


def amount(value):
    if isinstance(value, tuple):
        return Amount(options=tuple(map(Decimal, value)))
    return Amount(value=Decimal(value))


def record(items=(), **fields):
    lines = tuple(LineItem(description=Text(value="Tea"), amount=amount(value)) for value in items)
    return Record(items=lines, **{name: amount(value) for name, value in fields.items()})


def status(result, name):
    return next(check.status for check in result.checks if check.name == name)


@pytest.mark.parametrize(
    "receipt",
    [
        record(["6.00", "9.00"], total="15.00"),
        record(["6.00", "9.00"], subtotal="15.00", tax="0.90", total="15.90"),
        record(["6.00", "9.00"], tax="0.90", total="15.90"),  # no subtotal printed
        record(["15.90"], subtotal="15.00", tax="0.90", total="15.90"),  # price with tax inside
        record(["15.90"], tax="0.90", total="15.90"),  # tax shown, but already inside
        record(subtotal="100", discount="10", service="9", tax="5", total="104"),
        record(subtotal="100", discount="-10", tax="5", total="95"),  # discount printed with a minus
        record(["100"], subtotal="90", discount="10", total="90"),  # discount already taken off
        record(subtotal="99.72", rounding="0.28", total="100.00"),
        record(subtotal="100.28", rounding="0.28", total="100.00"),  # minus sign left out
        record(subtotal="18181", tax="1818", total="20000"),  # 19999, only rounded
        record(total="47.70", paid="50.00", change="2.30"),
        record(total="47.70", paid="50.00", change="-2.30"),
        record(total="47.70", paid="47.70"),
        record(total="47.70", paid="-47.70"),  # taken off what is owed
    ],
)
def test_sums_that_work(receipt):
    result = validate(receipt)
    assert result.verdict == "passed", result.checks
    assert "total" in result.confirmed


@pytest.mark.parametrize(
    ("receipt", "check"),
    [
        (record(["6.00", "9.00"], total="75.00"), "items"),
        (record(["6.00", "9.00", "5.70"], subtotal="15.00", total="15.00"), "items"),
        (record(subtotal="15.00", tax="0.90", total="75.90"), "total"),
        (record(subtotal="15.00", tax="0.99", total="15.90"), "total"),
        (record(total="47.70", paid="50.00", change="3.30"), "payment"),
        (record(total="47.70", paid="41.70"), "payment"),
    ],
)
def test_misread_or_extra_amounts_are_noticed(receipt, check):
    result = validate(receipt)
    assert status(result, check) == "failed"
    assert result.verdict == "failed"


def test_one_failed_sum_outweighs_one_that_works():
    result = validate(record(["6.00"], subtotal="15.00", tax="0.90", total="15.90"))
    assert (status(result, "total"), status(result, "items")) == ("passed", "failed")
    assert result.verdict == "failed"


@pytest.mark.parametrize(
    "receipt",
    [
        Record(),
        record(total="47.70"),
        record(["6.00", "9.00"]),  # nothing to compare the items with
        record(["6.00", ("9", "9000")], total="15.00"),
        record(total="47.70", paid="0.00"),  # an unpaid invoice
        record(total="47.70", paid="50.00"),  # the change is not printed
    ],
)
def test_nothing_to_check_is_not_a_pass(receipt):
    result = validate(receipt)
    assert result.verdict == "unchecked"
    assert result.confirmed == ()


def test_tax_left_out_of_the_sum_is_not_confirmed():
    result = validate(record(subtotal="15.90", tax="0.90", total="15.90"))
    assert result.verdict == "passed"
    assert "tax" not in result.confirmed


def test_quantity_times_price():
    def line(quantity, price, total):
        item = LineItem(quantity=amount(quantity), unit_price=amount(price), amount=amount(total))
        return status(validate(Record(items=(item,))), "lines")

    assert line("3", "20.00", "60.00") == "passed"
    assert line("0.333", "2.99", "1.00") == "passed"  # rounded
    assert line("3", "20.00", "80.00") == "failed"
    assert line("3", "20.00", "50.00") == "not checked"  # may be a discount


def test_sums_choose_between_unclear_readings():
    fixed = settle(record(subtotal="100.00", tax=("5.00", "2.50"), total="105.00"))
    assert fixed.tax.value == Decimal("5.00")
    assert fixed.tax.status == "found"
    assert len(fixed.tax.options) == 2  # still shows that there was a choice

    fixed = settle(record(["45.00"], subtotal="45.00", tax="2.70", total=("45.00", "47.70", "41.70")))
    assert fixed.total.status == "unclear"  # 45.00 also works, as tax can be inside the price


def test_sums_that_work_both_ways_settle_nothing():
    unclear = record(subtotal=("45000", "45.000"), total=("45000", "45.000"))
    assert settle(unclear) == unclear
    nothing_works = record(subtotal="100.00", total=("90.00", "80.00"))
    assert settle(nothing_works) == nothing_works


def test_reading_that_took_no_part_stays_unclear():
    fixed = settle(record(subtotal="15.00", tax=("0.90", "0.09"), total="15.00"))
    assert fixed.tax.status == "unclear"


def test_the_sums_never_choose_a_tax_that_is_most_of_the_total():
    # 42.45 is the price before tax, read beside the tax label. As "tax inside the price" it would work.
    fixed = settle(record(["45.00"], subtotal="45.00", tax=("42.45", "2.55"), total="45.00"))
    assert fixed.tax.value != Decimal("42.45")
    fixed = settle(record(subtotal="42.45", tax=("42.45", "2.55"), total="45.00"))
    assert fixed.tax.value == Decimal("2.55")
