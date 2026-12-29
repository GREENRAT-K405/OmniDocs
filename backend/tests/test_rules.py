"""Pages are built by hand here, so the tests are quick and do not depend on OCR."""

from datetime import date
from decimal import Decimal

import pytest

from omnidocs.pipeline.ocr import PageText
from omnidocs.pipeline.preprocessing import TextLine
from omnidocs.pipeline.rules import extract
from omnidocs.pipeline.validation import settle

LEFT, MIDDLE, RIGHT = 60, 450, 700


def piece(text, x, y, height=30, slope=0.0):
    y += slope * x
    width = len(text) * height * 0.5
    rise = slope * width
    return TextLine(text, (x, y + min(0, rise), x + width, y + height + max(0, rise)), 0.99, slope)


def page(*rows, number=1, slope=0.0):
    """Each row is (left, right) or (left, middle, right); amounts end at the same place."""
    lines = []
    for i, row in enumerate(rows):
        row = (row,) if isinstance(row, str) else row
        places = (LEFT, RIGHT) if len(row) < 3 else (LEFT, *range(MIDDLE, RIGHT, 125)[: len(row) - 2], RIGHT)
        for text, x in zip(row, places):
            if text:
                x = 860 - len(text) * 15 if x == RIGHT else x
                lines.append(piece(text, x, 50 + i * 60, slope=slope))
    return PageText(number, "ocr", tuple(lines), 0.99)


def read(*rows, **known):
    return extract([page(*rows)], **known)


RECEIPT = (
    "KEDAI MAJU SDN BHD",
    "12 Jalan Contoh",
    "50000 Kuala Contoh",
    "Tel: 03-5550 1234",
    ("Receipt No: R-1042", "14/03/2026"),
    ("2 Teh Tarik", "RM 6.00"),
    ("1 Nasi Lemak", "RM 9.00"),
    ("Subtotal", "RM 15.00"),
    ("Service Charge 10%", "RM 1.50"),
    ("SST 6%", "RM 0.99"),
    ("TOTAL", "RM 17.49"),
    ("Cash", "RM 20.00"),
    ("Change", "RM 2.51"),
)


@pytest.mark.parametrize("slope", [0.0, 0.1, -0.1])
def test_whole_receipt_even_when_tilted(slope):
    record = extract([page(*RECEIPT, slope=slope)])
    assert record.vendor.value == "KEDAI MAJU SDN BHD"
    assert record.address.value == "12 Jalan Contoh, 50000 Kuala Contoh"
    assert record.invoice_number.value == "R-1042"
    assert record.date.value == date(2026, 3, 14)
    assert record.currency.value == "MYR"
    assert [i.description.value for i in record.items] == ["Teh Tarik", "Nasi Lemak"]
    assert [i.quantity.value for i in record.items] == [2, 1]
    assert [str(i.amount.value) for i in record.items] == ["6.00", "9.00"]
    amounts = (record.subtotal, record.service, record.tax, record.total)
    assert [str(a.value) for a in amounts] == ["15.00", "1.50", "0.99", "17.49"]
    assert record.discount.status == "missing"


def test_every_value_says_where_it_came_from():
    total = read(*RECEIPT).total
    assert (total.source.page, total.source.text, total.source.label) == (1, "RM 17.49", "TOTAL")


def test_invoice_with_columns_and_values_under_labels():
    lines = [
        piece("INVOICE", 60, 40, height=60),
        piece("Northwind Example Ltd", 60, 130),
        piece("Invoice Number", 60, 220),
        piece("Invoice Date", 400, 220),
        piece("Due Date", 700, 220),
        piece("INV-2026-007", 60, 265),
        piece("March 14, 2026", 400, 265),
        piece("April 13, 2026", 700, 265),
        piece("Bill to: Someone Else Inc", 60, 350),
        *[piece(t, x, 450) for t, x in [("Description", 60), ("Qty", 400), ("Price", 520), ("Total", 700)]],
        *[piece(t, x, 510) for t, x in [("Blue widget", 60), ("3", 400), ("20.00", 520), ("60.00", 700)]],
        *[piece(t, x, 570) for t, x in [("Red widget", 60), ("2", 400), ("5.50", 520), ("11.00", 700)]],
        *[piece(t, x, 660) for t, x in [("Subtotal", 520), ("71.00", 700)]],
        *[piece(t, x, 720) for t, x in [("VAT 20%", 520), ("14.20", 700)]],
        *[piece(t, x, 780) for t, x in [("Amount due", 500), ("£85.20", 700)]],
    ]
    record = extract([PageText(1, "pdf", tuple(lines), None)])
    assert record.vendor.value == "Northwind Example Ltd"
    assert record.invoice_number.value == "INV-2026-007"
    assert record.date.value == date(2026, 3, 14)  # not the due date
    assert record.currency.value == "GBP"
    items = [
        (i.description.value, i.quantity.value, i.unit_price.value, i.amount.value) for i in record.items
    ]
    assert items == [
        ("Blue widget", 3, Decimal("20.00"), Decimal("60.00")),
        ("Red widget", 2, Decimal("5.50"), Decimal("11.00")),
    ]
    assert record.tax.value == Decimal("14.20")
    assert record.total.value == Decimal("85.20")


@pytest.mark.parametrize(
    "label",
    [
        "Subtotal",
        "SUB TOTAL",
        "Net total",
        "Cash",
        "Change",
        "Total Qty",
        "Total Items",
        "Total Tax",
        "Total Discount",
    ],
)
def test_look_alikes_are_never_the_total(label):
    assert read("Shop", (label, "47.70")).total.status == "missing"


@pytest.mark.parametrize(
    "label", ["TOTAL", "Total:", "GRAND TOTAL", "Amount Due", "T0TAL", "Total (RM)", "For Here Total"]
)
def test_ways_of_writing_total(label):
    assert read("Shop", (label, "47.70")).total.value == Decimal("47.70")


def test_label_and_amount_in_one_piece():
    record = read("Shop", "TOTAL: RM 47.70", "Change:2.30")
    assert record.total.value == Decimal("47.70")
    assert record.total.source.label == "TOTAL"


def test_grand_total_wins_over_total():
    assert read("Shop", ("Total", "45.00"), ("Grand Total", "47.70")).total.value == Decimal("47.70")


def test_totals_that_disagree_are_unclear():
    total = read("Shop", ("Total", "45.00"), ("Total", "47.70")).total
    assert total.status == "unclear"
    assert set(total.options) == {Decimal("45.00"), Decimal("47.70")}


def test_misread_total_is_unreadable_and_not_replaced():
    total = read("Shop", ("Total", "4S.70"), ("Cash", "50.00")).total
    assert total.status == "unreadable"
    assert total.source.text == "4S.70"


def test_tax_in_two_parts_offers_the_sum_but_does_not_assume_it():
    tax = read("Shop", ("GST 2.5%", "2.50"), ("PST 2.5%", "2.50"), ("Total", "105.00")).tax
    assert tax.status == "unclear"
    assert set(tax.options) == {Decimal("5.00"), Decimal("2.50")}


def test_cgst_and_sgst_are_two_parts_of_one_tax():
    rows = (("CGST", "2.50"), ("SGST", "2.50"), ("IGST", "0.00"), ("Total", "105.00"))
    assert read("Shop", *rows).tax.value == Decimal("5.00")
    assert read("Shop", *rows, ("Total GST", "5.00")).tax.value == Decimal("5.00")


@pytest.mark.parametrize(
    "lines, tax",
    [
        ([("GST 12%", "1000.00", "60.00", "60.00", "1120.00")], "120.00"),  # two halves
        ([("GST 5%", "200.00", "10.00")], "10.00"),
        ([("GST 5%", "200.00", "10.00"), ("GST 18%", "100.00", "9.00", "9.00")], "28.00"),  # two rates
    ],
)
def test_a_tax_line_is_proven_by_its_rate(lines, tax):
    assert read("Shop", *lines, ("Net Payable", "999.00")).tax.value == Decimal(tax)


def test_one_misread_tax_line_does_not_give_a_part_of_the_tax():
    lines = (("GST 5%", "200.00", "10.00"), ("GST 18%", "100.00", "8.00", "8.00"))
    assert read("Shop", *lines, ("Total", "328.00")).tax.value != 10


def test_an_amount_after_other_words_does_not_belong_to_the_label():
    assert read("Shop", ("Tax", "2.70", "Add Other", "0.00"), ("Total", "47.70")).tax.value == Decimal("2.70")


@pytest.mark.parametrize(
    "rows, total",
    [
        ([("Total", "80.00"), ("Amount paid", "80.00"), ("Balance due", "0.00")], 80),
        ([("Balance due", "80.00")], 80),
        ([("Total", "80.00"), ("Amount due", "84.00")], 84),  # something was added after the total
        ([("Total", "80.00"), ("Balance due", "80.00")], 80),
    ],
)
def test_what_is_still_owed_is_not_always_the_total(rows, total):
    assert read("Shop", *rows).total.value == total


def test_partly_paid_invoice_keeps_both_until_the_sums_decide():
    rows = (("Subtotal", "75.00"), ("Tax", "5.00"), ("Total", "80.00"), ("Balance due", "30.00"))
    record = read("Shop", *rows)
    assert set(record.total.options) == {80, 30}
    assert settle(record).total.value == 80


@pytest.mark.parametrize("line", ["5 HRS x 2,480.00", "5 PCS × 2,480.00", "5 x 2,480.00"])
def test_a_quantity_line_takes_its_name_from_the_line_above(line):
    record = read("Shop", "Consulting", (line, "12,400.00"), ("Total", "12,400.00"))
    assert [i.description.value for i in record.items] == ["Consulting"]


def test_a_name_that_only_looks_like_a_quantity_is_kept():
    record = read("Shop", ("Kleenex", "3.00"), ("Mix", "4.00"), ("Total", "7.00"))
    assert [i.description.value for i in record.items] == ["Kleenex", "Mix"]


def test_codes_before_a_name():
    record = read("Shop", ("40012 Blue Shirt", "3.00"), ("2 0417 ACME Red Socks", "4.00"), ("Total", "7.00"))
    code, columns = (i.description for i in record.items)
    assert code.value == "Blue Shirt"
    assert columns.status == "unclear"  # several table columns, so where does the name start?


def test_known_facts_are_used():
    rows = ("Shop", "03/04/2026", ("Total", "45.000"))
    unsure = read(*rows)
    assert (unsure.date.status, unsure.total.status, unsure.currency.status) == (
        "unclear",
        "unclear",
        "missing",
    )
    sure = read(*rows, currency="IDR", day_first=True)
    assert (sure.date.value, sure.total.value, sure.currency.value) == (date(2026, 4, 3), 45000, "IDR")


def test_currency_setting_that_does_not_match_the_page_is_unclear():
    currency = read("Shop", ("Total", "€45.00"), currency="USD").currency
    assert currency.status == "unclear"
    assert set(currency.options) == {"USD", "EUR"}
    assert read("Shop", ("Total", "$45.00"), currency="CAD").currency.value == "CAD"  # `$` fits


def test_tax_invoice_heading_and_tax_id_are_not_the_tax():
    record = read("TAX INVOICE", "Example Trading", ("GST No", "123456789"), ("Total", "47.70"))
    assert record.tax.status == "missing"
    assert record.vendor.value == "Example Trading"


def test_total_on_the_second_page():
    first = page("Example Trading Ltd", ("Desk", "40.00"))
    record = extract([first, page(("Total", "47.70"), number=2)])
    assert record.total.source.page == 2
    assert record.vendor.source.page == 1


def test_empty_document():
    assert extract([]).total.status == "missing"
    assert extract([PageText(1, "ocr", (), None)]).vendor.status == "missing"


def test_first_item_is_not_taken_for_a_missing_vendor():
    record = read(("1X Milk Tea", "17.00"), ("TOTAL", "17.00"))
    assert record.vendor.status == "missing"
    assert record.items[0].description.value == "Milk Tea"


def test_vendor_needs_some_sign_of_a_shop_header():
    items = (("Milk Tea", "17.00"), ("TOTAL", "17.00"))
    assert read("Less Ice", *items).vendor.status == "missing"
    assert read("Tea Corner", "Tel: 03-5550 1234", *items).vendor.value == "Tea Corner"


def test_payment_lines():
    record = read(
        "Shop", ("Cashier", "52014"), ("TOTAL", "47.70"), ("CASH", "50.00"), ("Cash change", "2.30")
    )
    assert (record.paid.value, record.change.value) == (Decimal("50.00"), Decimal("2.30"))
    assert read("Shop", ("Total", "47.70"), ("Rounding", "-0.02")).rounding.value == Decimal("-0.02")
