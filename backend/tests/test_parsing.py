from datetime import date

import pytest

from omnidocs.pipeline.parsing import find_decimal_mark, parse_amount, parse_currency, parse_date


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("47.70", "47.70"),
        ("47,70", "47.70"),
        ("1,234.56", "1234.56"),
        ("1.234,56", "1234.56"),
        ("1 234,56", "1234.56"),
        ("1\u202f234,56", "1234.56"),
        ("1'234.50", "1234.50"),
        ("1.250.000", "1250000"),
        ("12,34,567.00", "1234567.00"),
        ("1500", "1500"),
        ("0.125", "0.125"),
        ("$.50", "0.50"),
        ("RM 47.70", "47.70"),
        ("USD $45.00", "45.00"),
        ("1.234,56 €", "1234.56"),
        ("Rs.500", "500"),
        ("500/-", "500"),
        ("45,-", "45"),
        ("45. 00", "45.00"),
        ("@ 12.50", "12.50"),
        (": 12.50", "12.50"),
        ("-5.00", "-5.00"),
        ("5.00-", "-5.00"),
        ("\u22125.00", "-5.00"),
        ("-$5.00", "-5.00"),
        ("($5.00)", "-5.00"),
        ("Rp45.000", "45000"),
        ("Rp.45.000", "45000"),
    ],
)
def test_clear_amounts(text, expected):
    # Compared as text, so that 47.70 does not quietly become 47.7
    assert str(parse_amount(text).value) == expected


@pytest.mark.parametrize("text", ["45.000", "45,000", "$1,234"])
def test_three_digits_after_one_mark_is_unclear(text):
    reading = parse_amount(text)
    assert reading.value is None
    assert len(reading.options) == 2


def test_known_facts_settle_an_unclear_amount():
    assert parse_amount("45.000", decimal_mark=",").value == 45000
    assert parse_amount("45.000", decimal_mark=".").value == 45
    assert parse_amount("45.000", currency="IDR").value == 45000
    assert parse_amount("45.00", decimal_mark=",").value == 45  # one reading is not overruled


@pytest.mark.parametrize(
    "text",
    ["", "TOTAL", "4S.00", ".20000", "10%", "2 x 45.00", "1,23.45", "1,234,56", "45RM50", "14/03/2026", "-", "()", "."],
)
def test_not_an_amount(text):
    assert parse_amount(text).options == ()


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (["TOTAL 1,234.56"], "."),
        (["Total 1.250.000"], ","),
        (["4,50", "12,00"], ","),
        (["12.30"], None),  # may be a time
        (["4,50", "12,00", "1,234.56"], None),
        (["45.000", "14.03.2026", "Tea"], None),
        (["1.00", "2.00", "45.000"], None),  # quantities say nothing about the price
        (["4.50", "2.00", "1,250"], "."),
    ],
)
def test_decimal_mark_of_a_document(texts, expected):
    assert find_decimal_mark(texts) == expected


@pytest.mark.parametrize(
    "text",
    [
        "14/03/2026", "14-03-26", "14.03.2026", "03/14/2026", "2026-03-14", "2026/3/14", "2026-03-14T18:22",
        "Date: 14/03/2026 18:22", "14/03/202618:22", "14/03/2618:22", "14 / 03 / 2026",
        "14 Mar 2026", "14-MAR-26", "14MAR2026", "14th March 2026", "March 14, 2026", "Mar 14 2026",
    ],
)  # fmt: skip
def test_clear_dates(text):
    assert parse_date(text).value == date(2026, 3, 14)


def test_every_month_name_is_understood():
    for month in range(1, 13):
        day = date(2026, month, 9)
        assert parse_date(day.strftime("%d %b %Y")).value == day
        assert parse_date(day.strftime("%d %B %Y")).value == day
    assert parse_date("9 Sept 2026").value == date(2026, 9, 9)


def test_day_and_month_order_is_unclear_until_known():
    april, march = date(2026, 4, 3), date(2026, 3, 4)
    assert parse_date("03/04/2026").options == (april, march)
    assert parse_date("03/04/2026", day_first=True).value == april
    assert parse_date("03/04/2026", day_first=False).value == march
    assert parse_date("03/03/2026").value == date(2026, 3, 3)
    assert parse_date("03/14/2026", day_first=True).value == date(2026, 3, 14)  # only one is possible


def test_two_dates_are_unclear():
    assert parse_date("14/03/2026 to 31/03/2026").options == (date(2026, 3, 14), date(2026, 3, 31))


@pytest.mark.parametrize(
    "text", ["", "31/02/2026", "45.000", "10.1.1.5", "012-345-6789", "Marble 14 2026", "18:22"]
)
def test_not_a_date(text):
    assert parse_date(text).options == ()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("€5", "EUR"), ("RM47.70", "MYR"), ("TOTAL (RM)", "MYR"), ("45.00 USD", "USD"), ("US$5", "USD"),
        ("USD $5", "USD"), ("Rp.45.000", "IDR"), ("EUR", "EUR"), ("TOTAL S$ 5.00", "SGD"),
    ],
)  # fmt: skip
def test_clear_currency(text, expected):
    assert parse_currency(text).value == expected


def test_shared_signs_are_unclear_and_words_are_not_currencies():
    assert {"USD", "CAD"} <= set(parse_currency("$5.00").options)
    assert set(parse_currency("¥500").options) == {"JPY", "CNY"}
    assert set(parse_currency("€5 / £4").options) == {"EUR", "GBP"}
    assert parse_currency("TRY OUR TEA").options == ()
    assert parse_currency("FARM 5").options == ()
