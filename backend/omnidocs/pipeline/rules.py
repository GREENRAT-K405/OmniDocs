"""Rules stage: decide which text is the vendor, the date, the total and so on.

It works the way a person skims a receipt: find the word `TOTAL`, then look right along the same
printed line, or just below. Labels such as `Subtotal`, `Cash` and `Change` have their own meaning,
so their amounts can never be taken for the total.

Every value keeps the text and place it came from. If two places disagree, both values are kept
as options and the field is unclear. Checking that the sums add up belongs to the next stage.
"""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from decimal import Decimal
from itertools import combinations

from omnidocs.pipeline.ocr import PageText, line_drift, text_height
from omnidocs.pipeline.parsing import Reading, find_decimal_mark, parse_amount, parse_currency, parse_date
from omnidocs.pipeline.preprocessing import TextLine
from omnidocs.pipeline.record import Amount, Date, FieldValue, LineItem, Record, Source, Text

MAX_ROW_DRIFT = 0.5  # of the text height; how far off the line a piece may sit
MAX_DROP = 2.5  # text heights; how far below its label a value may be
MAX_COLUMN_SHIFT = 8  # text heights; how far item amounts may be from the column of the totals
VENDOR_PIECES = 8  # the vendor is looked for in this many pieces at the top
ADDRESS_ROWS = 4

# What a label at the start of a piece means. The first match wins, so the order matters:
# `Total Tax` is a tax and `Total Items` a count. English first, plus words common on receipts.
_LABELS = [
    (kind, re.compile(rf"[\W\d]*(?:{pattern})", re.IGNORECASE))
    for kind, pattern in [
        (
            "other",
            (
                r"(?:tax|vat|gst|sst)\s*(?:invoice|id\b|no\b|reg|number|code|payer)|cashier|card\s*(?:no\b|number|#)"
                r"|(?:sub\s*)?total\s*\W*\s*(?:items?|qty|quantity|pcs|pieces|count|sav)|items?\s*:?\s*\d+\W*$"
                r"|qty\b|you\s*saved|tips?\b"
            ),
        ),
        ("change", r"(?:total\s*|cash\s*)?change|kembali"),
        (
            "paid",
            (
                r"(?:total\s*|amount\s*)?(?:cash(?!ew)|tender|paid\b|payment|visa\b|master\s*card|debit|credit|card\b)"
                r"|tunai|kartu"
            ),
        ),
        ("rounding", r"(?:total\s*)?round"),
        ("discount", r"(?:total\s*)?(?:discounts?|disc\b|voucher|promo|less\s*:|diskon)"),
        (
            "subtotal",
            (
                r"sub[\s.-]*(?:t[o0]tal|ttl)|net\s*(?:total|amount)|taxable\s*(?:amount|value)"
                r"|total\s*\(?(?:before|excl\w*|without)\b"
            ),
        ),
        (
            "service",
            r"(?:total\s*)?(?:service(?:\s*(?:charge|fee|tax))?\b|s(?:e?rv|vc)\W*\s*(?:ch|charge)|svc)",
        ),
        (
            "tax",
            r"(?:total\s*)?(?:sales\s*)?(?:tax(?:es)?\b|vat\b|[cis]?gst\b|sst\b|hst\b|pst\b|pb\s*[1i]\b|ppn\b|pajak|mwst|tva\b|iva\b)",
        ),
        (
            "due",  # what is still owed, which is 0 on a paid invoice
            r"(?:total\s*)?(?:amount|balance)\s*due",
        ),
        (
            "grand_total",
            (
                r"grand\s*t[o0]tal|(?:total\s*)?(?:amount|balance)\s*payable|total\s*(?:due|payable|to\s*pay)"
                r"|nett?\s*(?:payable|to\s*pay)"
            ),
        ),
        ("total", r"t[o0]tal(?!l)|(?:[a-z]+ ){1,3}total\W*$"),  # also `For Here Total`
    ]
]
_SUMMARY = {
    "discount",
    "subtotal",
    "service",
    "tax",
    "rounding",
    "due",
    "grand_total",
    "total",
    "paid",
    "change",
}
# India splits one tax into parts that are printed separately, so their sum is the tax.
_TAX_PART = re.compile(r"\b(cgst|sgst|utgst|igst)\b", re.IGNORECASE)
_RATE = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*%")

_COLUMN_WORDS = re.compile(
    r"\b(?:description|items?|product|qty|quantity|rate|(?:unit\s*)?price|amount|total)\b", re.IGNORECASE
)
# `5 HRS x 2,480.00` under a product: how many of it, not its name
_QUANTITY_LINE = re.compile(r"[\W\d]*[^\W\d_]{0,6}\W*(?:\b[xX]|[×@*])[\W\d]*$")
_DATE_LABEL = re.compile(r"\bdate\b|\bdated\b|\bissued\b|\btgl\b|\btanggal\b", re.IGNORECASE)
_OTHER_DATE = re.compile(
    r"\bdue\b|expir|\bexp\b|deliver|valid|\bship|\bperiod\b|\bpay(?:ment)?\b|birth|\border\b", re.IGNORECASE
)
_NUMBER_LABEL = re.compile(
    r"\b(?:invoice|inv|bill|receipt|rcpt)\b\W*(?:(?:no|number|num|nr|id)\b[\s.:#]*|[#:][\s.:#]*)",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"(?=[\w/.-]*\d)[A-Z0-9][\w/.-]*", re.IGNORECASE)
_CUSTOMER = re.compile(
    r"\b(?:bill(?:ed)?|ship(?:ped)?|sold|deliver(?:ed)?)\s*to\b|\bcustomer\b|\bbuyer\b|\bclient\b",
    re.IGNORECASE,
)
_SELLER = re.compile(
    r"\W*(?:sold\s*by|seller|vendor|supplier|merchant|bill(?:ed)?\s*from|from)\s*:\s*", re.IGNORECASE
)
_COMPANY = re.compile(
    r"\b(?:ltd|limited|inc|llc|llp|plc|gmbh|corp|corporation|company|sdn\.?\s*bhd|pvt|pte|pty|s\.?a\.?r\.?l|b\.?v|pt|cv)\b",
    re.IGNORECASE,
)
_NOT_VENDOR = re.compile(
    r"\b(?:invoice|receipts?|bill|date|time|tel|phone|fax|mobile|e-?mail|www|http\w*|welcome|thank\w*|copy|original|duplicate"
    r"|page|cashier|table|order|no|gst\w*|vat|tax|reg|customer|guest)\b|[@#]|\.com\b",
    re.IGNORECASE,
)
_PRICE = re.compile(r"(?:^|[\s@$€£¥₹]|[A-Z]{2})\d{1,3}(?:[.,]\d{3})*[.,]\d{2,3}\W*$")
_CONTACT = re.compile(
    r"\b(?:tel|phone|ph|fax|mobile|e-?mail|www|gst\w*|vat|tax|reg|npwp|invoice|receipt|bill)\b|@|\.com\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Piece:
    page: int
    line: TextLine
    kind: str | None  # what it is a label for, if anything

    @property
    def text(self) -> str:
        return self.line.text


Row = list[Piece]


@dataclass(frozen=True)
class _Found[T]:
    reading: Reading[T]
    source: Source


class AmountReader:
    """Reads amounts with what is known about this document."""

    def __init__(self, texts: list[str], currency: str | None):
        self.currency = currency
        self.mark = find_decimal_mark(texts)

    def read(self, text: str) -> Reading[Decimal]:
        return parse_amount(text, self.mark, self.currency)

    def is_price(self, text: str) -> bool:
        """An amount, but not a long plain number such as a postcode or phone number."""
        return bool(self.read(text).options) and not re.search(r"\d{7}|^\D*\d{6}\D*$", text)


def extract(pages: Iterable[PageText], currency: str | None = None, day_first: bool | None = None) -> Record:
    """Fill in a record from the text of a document.

    `currency` and `day_first` are what the user knows about the batch. They settle text that can
    be read in two ways, such as `45.000` or `03/04/2026`.
    """
    rows = [row for page in pages for row in group_rows(page)]
    pieces = [piece for row in rows for piece in row]
    money = _currency(pieces, currency)
    amounts = AmountReader([piece.text for piece in pieces], money.value)

    found: dict[str, list[_Found[Decimal]]] = {kind: [] for kind in _SUMMARY}
    for i, row in enumerate(rows):
        if _is_column_header(row):
            continue
        for piece in row:
            if piece.kind in _SUMMARY and (match := _amount_for(piece, row, rows[i + 1 :], amounts)):
                found[piece.kind].append(match)

    vendor = _vendor(rows)
    total = _total(found["grand_total"] or found["total"], found["due"])
    subtotal = _settle(found["subtotal"])
    return Record(
        vendor=vendor,
        address=_address(rows, vendor),
        invoice_number=_invoice_number(rows),
        date=_date(rows, day_first),
        currency=money,
        items=_items(rows, amounts, total.source or subtotal.source),
        subtotal=subtotal,
        discount=_settle(found["discount"], parts=True),
        service=_settle(found["service"]),
        tax=_tax(found["tax"], _tax_table(rows, amounts)),
        rounding=_settle(found["rounding"]),
        total=total,
        paid=_settle(found["paid"]),
        change=_settle(found["change"]),
    )


# --- layout -----------------------------------------------------------------------------------


def group_rows(page: PageText) -> list[Row]:
    """Pieces on the same printed line, left to right; rows from top to bottom."""
    rows: list[list[int]] = []
    lines = page.lines
    for i in sorted(range(len(lines)), key=lambda i: lines[i].box[0]):
        near = [row for row in rows if _same_row(lines[row[-1]], lines[i])]
        if near:
            min(near, key=lambda row: line_drift(lines[row[-1]], lines[i])).append(i)
        else:
            rows.append([i])
    # The pieces arrive in reading order, so the first piece of a row gives the row its place.
    return [
        [Piece(page.number, lines[i], _kind(lines[i].text)) for i in row] for row in sorted(rows, key=min)
    ]


def _same_row(left: TextLine, right: TextLine) -> bool:
    height = min(text_height(left), text_height(right))
    return right.box[0] - left.box[2] > -height and line_drift(left, right) < height * MAX_ROW_DRIFT


def _kind(text: str) -> str | None:
    return next((kind for kind, pattern in _LABELS if pattern.match(text)), None)


def _is_column_header(row: Row) -> bool:
    """Such as `Item  Qty  Price  Total`, where `Total` is the name of a column."""
    words = {word.lower() for piece in row for word in _COLUMN_WORDS.findall(piece.text)}
    return len(words) >= 2 and not any(re.search(r"\d", piece.text) for piece in row)


def _below(label: Piece, rows: list[Row]) -> Iterator[Piece]:
    """Pieces close under a label, nearest first, as in invoices with boxed values."""
    left, _, right, bottom = label.line.box
    reach = MAX_DROP * text_height(label.line)
    for piece in (piece for row in rows for piece in row):
        box = piece.line.box
        if (
            piece.page == label.page
            and box[0] < right
            and box[2] > left
            and 0 <= box[1] - bottom + reach / 5 <= reach
        ):
            yield piece


def source_of(piece: Piece, label: str | None = None) -> Source:
    line = piece.line
    return Source(page=piece.page, text=line.text, box=line.box, label=label, confidence=line.confidence)


# --- choosing ---------------------------------------------------------------------------------


def _settle[T](found: list[_Found[T]], parts: bool = False) -> FieldValue[T]:
    """One field from all the places that seem to give it.

    Places that agree on a value settle it, so `45.00` also settles a `45.000` elsewhere. If they
    disagree, all the values are kept and the field is unclear.

    `parts` is for amounts that may be printed in parts, such as CGST and SGST. Then the sum is
    offered as well, because we cannot tell yet whether it is wanted.
    """
    readable = [f for f in found if f.reading.options]
    if not readable:
        return FieldValue(source=found[0].source) if found else FieldValue()
    options = dict.fromkeys(readable[0].reading.options)
    for f in readable[1:]:
        both = [o for o in f.reading.options if o in options]
        options = dict.fromkeys(both or [*options, *f.reading.options])
    labels = {re.sub(r"[\W\d]", "", f.source.label or "").lower() for f in readable}
    values = [f.reading.value for f in readable]
    if parts and len(labels) > 1 and None not in values and len([v for v in values if v]) > 1:
        options = dict.fromkeys([sum(values), *options])
    return FieldValue.from_reading(Reading(tuple(options)), readable[0].source)


def _total(totals: list[_Found[Decimal]], due: list[_Found[Decimal]]) -> Amount:
    """The amount due is the total, unless part of it was already paid."""
    total, owed = _settle(totals), _settle(due)
    if owed.value is None or total.value is None or owed.value > total.value:  # such as tax added after
        return owed if due else total
    if owed.value == 0:
        return total
    return _settle([*totals, *due])


def _tax(found: list[_Found[Decimal]], table: list[_Found[Decimal]]) -> Amount:
    """The whole tax, also when it is printed in parts such as CGST and SGST."""
    # `IGST 0.00` beside a real CGST only says that this kind of tax does not apply
    found = [f for f in found if f.reading.value != 0] or found
    parts: dict[str, set[Decimal | None]] = {}
    for f in found:
        if len(names := set(map(str.lower, _TAX_PART.findall(f.source.label or "")))) == 1:
            parts.setdefault(names.pop(), set()).add(f.reading.value)
    values = [value for part in parts.values() for value in part]
    if len(parts) > 1 and len(values) == len(parts) and None not in values:
        first = next(f for f in found if _TAX_PART.search(f.source.label or ""))
        whole = [f for f in found if not _TAX_PART.search(f.source.label or "")]
        return _settle([_Found(Reading((sum(values),)), first.source), *(table or whole)])
    return _settle(table) if table else _settle(found, parts=True)


def _tax_table(rows: list[Row], amounts: AmountReader) -> list[_Found[Decimal]]:
    """The tax from lines such as `GST 12%  1000.00  60.00  60.00`, added up over the rates.

    Which number is which is not guessed: rate x base must give an amount on the same line. If that
    fails for any of the lines, nothing is returned, as a part of the tax is worse than none."""
    taxes: dict[Decimal, Decimal] = {}
    first = None
    for row in rows:
        if {piece.kind for piece in row} & (_SUMMARY - {"tax", "rounding"}):
            continue
        label = next((p for p in row if p.kind == "tax" and _RATE.search(p.text)), None)
        if label is None:
            continue
        right = row[row.index(label) + 1 :]
        values = [v for p in right if amounts.is_price(p.text) and (v := amounts.read(p.text).value)]
        if len(values) < 2:
            continue  # only an amount, or a rate that does not apply here
        rate = Decimal(_RATE.search(label.text)[1])
        tax = _proven_tax(rate, values)
        if tax is None:
            return []
        taxes[rate] = tax
        first = first or label
    return [_Found(Reading((sum(taxes.values()),)), source_of(first))] if taxes else []


def _proven_tax(rate: Decimal, values: list[Decimal]) -> Decimal | None:
    """The tax among these amounts, whole or as two equal halves."""
    for i, base in enumerate(values):
        rest, expected = values[i + 1 :], base * rate / 100
        for tax in [*rest, *(2 * v for v in rest if rest.count(v) == 2)]:
            if abs(tax - expected) <= Decimal("0.02"):
                return tax
    return None


# --- amounts ----------------------------------------------------------------------------------


def _amount_for(label: Piece, row: Row, below: list[Row], amounts: AmountReader) -> _Found[Decimal] | None:
    # In the same piece: `TOTAL: 47.70`
    if tail := _trailing_amount(label.text, amounts):
        words, number = tail
        return _Found(amounts.read(number), source_of(label, words))

    # To the right, but not past the next label. The last amount wins: `Tax  6%  45.00  2.70`
    right = []
    for piece in row[row.index(label) + 1 :]:
        if piece.kind:
            break
        # Words after an amount start something else, such as `Tax 2.70   Other 0.00`
        if re.search(r"[^\W\d_]{4}", piece.text) and any(amounts.is_price(p.text) for p in right):
            break
        right.append(piece)
    for piece in reversed(right):
        if amounts.read(piece.text).options:
            return _Found(amounts.read(piece.text), source_of(piece, label.text))
        if tail := _trailing_amount(piece.text, amounts):
            return _Found(amounts.read(tail[1]), source_of(piece, label.text))
    for piece in reversed(right):  # it looks like a misread number, so say where it is
        if re.search(r"\d", piece.text) and "%" not in piece.text:
            return _Found(Reading(), source_of(piece, label.text))

    # Just below, unless that amount already belongs to another label
    for next_row in below[:3]:
        for piece in _below(label, [next_row]):
            if not any(p.kind for p in next_row) and amounts.is_price(piece.text):
                return _Found(amounts.read(piece.text), source_of(piece, label.text))
    return None


def _trailing_amount(text: str, amounts: AmountReader) -> tuple[str, str] | None:
    """Split `TOTAL: RM 47.70` into its words and its amount. Rates such as `6%` do not count."""
    for match in re.finditer(r"(?<=[\s:.=)])(?=\S)|(?<=[A-Za-z:])(?=[-$€£¥₹]?\d)", text):
        words, rest = text[: match.start()], text[match.start() :]
        if (
            re.search(r"[A-Za-z]{2}", words)
            and re.search(r"[.,]\d|\d{2}|^\W*0$", rest)
            and amounts.is_price(rest)
        ):
            return words.strip(" :.="), rest
    return None


def _items(rows: list[Row], amounts: AmountReader, total: Source | None) -> tuple[LineItem, ...]:
    """The lines above the totals that have a description and an amount in the same column."""
    if total is None:
        return ()
    start = next((i + 1 for i, row in enumerate(rows) if _is_column_header(row)), 0)
    items: list[LineItem] = []
    waiting: Piece | None = None  # a description whose amounts are on the next line
    for row in rows[start:]:
        if any(piece.kind in _SUMMARY - {"discount", "paid", "change"} for piece in row):
            break
        row = [part for piece in row for part in _split(piece, amounts)]
        words = [p for p in row if re.search(r"[^\W\d]{2}", p.text) and not amounts.read(p.text).options]
        prices = [p for p in row if amounts.is_price(p.text)]
        last = prices[-1] if prices else None
        if any(p.kind or _COLUMN_WORDS.fullmatch(p.text) for p in row) or any(
            parse_date(p.text).options for p in row
        ):
            waiting = None
            continue
        if last is None or not _in_column(last, total):
            waiting = words[0] if words and not prices else None
            continue
        words = [p for p in words if not _QUANTITY_LINE.match(p.text)]
        name = words[0] if words else waiting
        waiting = None
        if name is None:
            continue
        items.append(_item(name, [p for p in row if p is not last and p is not name], last, amounts))
    return tuple(items)


def _split(piece: Piece, amounts: AmountReader) -> list[Piece]:
    """`Green tea 12,500` read as one piece becomes a description and an amount."""
    if piece.kind or not (tail := _trailing_amount(piece.text, amounts)):
        return [piece]
    return [replace(piece, line=replace(piece.line, text=text)) for text in tail]


def _in_column(piece: Piece, total: Source) -> bool:
    shift = abs(piece.line.box[2] - total.box[2])
    return shift <= MAX_COLUMN_SHIFT * text_height(piece.line)


def _item(name: Piece, others: list[Piece], last: Piece, amounts: AmountReader) -> LineItem:
    amount = Amount.from_reading(amounts.read(last.text), source_of(last))
    # `2x @12.000` holds a quantity and a price in one piece
    numbers: list[_Found[Decimal]] = []
    for piece in others:
        for word in re.sub(r"(?<=\d)\s*[xX×*]", " ", piece.text).split():
            if (reading := amounts.read(word)).options:
                numbers.append(_Found(reading, source_of(piece)))

    text, quantity = name.text, None
    if match := re.match(r"(\d{1,3})\s*[xX×]?\s+(?=\D)", text):
        text, quantity = text[match.end() :], _Found(Reading((Decimal(match[1]),)), source_of(name))

    # The sum tells which number is which. A number before the name may only be a line number.
    unit_price = None
    for q, u in combinations(numbers, 2):
        values = (q.reading.value, u.reading.value, amount.value)
        if None not in values and values[0] * values[1] == values[2]:
            quantity, unit_price = q, u
    if unit_price is None and len(numbers) == 1 and numbers[0].reading.value and amount.value is not None:
        only = numbers[0].reading.value
        if quantity and quantity.reading.value * only == amount.value:
            unit_price = numbers[0]
        elif quantity is None and only == only.to_integral_value() and only < 1000:
            quantity = numbers[0]

    def field(found: _Found[Decimal] | None) -> Amount:
        return Amount.from_reading(found.reading, found.source) if found else Amount()

    # A line number and a code before the name mean that table columns were read as one text. Then
    # more of them may be in there, such as the maker, and we cannot tell where the name starts.
    text = text.strip()
    merged = re.match(r"\W*\d+\s+\d{3,}\s+(?=\D)", text)
    text = re.sub(r"^\d{4,}\s+(?=[^\W\d]{2})", "", text)  # a product code
    return LineItem(
        description=Text(options=(text,), source=source_of(name))
        if merged
        else Text(value=text, source=source_of(name)),
        quantity=field(quantity),
        unit_price=field(unit_price),
        amount=amount,
    )


# --- currency, date, number -------------------------------------------------------------------


def _currency(pieces: list[Piece], known: str | None) -> Text:
    """The user's setting, unless the page shows something else. Then a person must decide."""
    found = [_Found(parse_currency(piece.text), source_of(piece)) for piece in pieces]
    found = [f for f in found if f.reading.options]
    seen = _settle(found)
    if known is None or not found:
        return Text(value=known) if known else seen
    if known in (seen.options or (seen.value,)):
        return Text(value=known, source=seen.source)
    options = tuple(dict.fromkeys([known, *(seen.options or (seen.value,))]))
    return Text(options=options, source=seen.source)


def _date(rows: list[Row], day_first: bool | None) -> Date:
    """A date with a label, such as `Invoice date`. Without one, the only date on the page."""
    labelled, plain = [], []
    for i, row in enumerate(rows):
        for j, piece in enumerate(row):
            reading = parse_date(piece.text, day_first)
            if not reading.options:
                continue
            label = piece.text if re.match(r"\W*[A-Za-z]{4}", piece.text) else None
            if label is None and j:
                label = row[j - 1].text
            if label is None or not (_DATE_LABEL.search(label) or _OTHER_DATE.search(label)):
                above = [p for r in rows[max(0, i - 2) : i] for p in r if piece in _below(p, [row])]
                label = next((p.text for p in above if _DATE_LABEL.search(p.text)), label)
            if label and _OTHER_DATE.search(label):
                continue
            if label and _DATE_LABEL.search(label):
                labelled.append(_Found(reading, source_of(piece, label)))
            else:
                plain.append(_Found(reading, source_of(piece)))
    return _settle(labelled or plain)


def _invoice_number(rows: list[Row]) -> Text:
    found = []
    for i, row in enumerate(rows):
        for j, piece in enumerate(row):
            label = _NUMBER_LABEL.search(piece.text)
            if not label:
                continue
            rest = replace(piece.line, text=piece.text[label.end() :])
            places = [replace(piece, line=rest), *row[j + 1 : j + 2], *_below(piece, rows[i + 1 : i + 3])]
            for place in places:
                number = _NUMBER.match(place.text.strip(" :#"))
                if number and not parse_date(place.text).options:
                    where = piece if place is places[0] else place
                    found.append(
                        _Found(Reading((number[0].rstrip(".-/"),)), source_of(where, label[0].strip(" :")))
                    )
                    break
    return _settle(found)


# --- vendor and address -----------------------------------------------------------------------


def _vendor(rows: list[Row]) -> Text:
    """Few receipts label the vendor, so it is judged by its place and look: near the top, not a
    heading such as `INVOICE`, and either a company name or the largest print.

    Only text above the first price counts. If the name is missing or was not read, the first item
    must not take its place."""
    for piece in (piece for row in rows for piece in row):
        if (label := _SELLER.match(piece.text)) and len(piece.text) - label.end() > 2:
            return Text(value=piece.text[label.end() :], source=source_of(piece, label[0].strip(" :")))

    header: list[Piece] = []
    for row in rows:
        if _is_column_header(row) or any(p.kind in _SUMMARY or _PRICE.search(p.text) for p in row):
            break
        header += row

    # A shop header also has a phone number, a date, a receipt number or a company name. Without
    # any of them the header was probably cut off, and this is some other text.
    if not any(_is_header_text(piece.text) for piece in header):
        return Text()

    top = []
    for piece in header[:VENDOR_PIECES]:
        if _CUSTOMER.search(piece.text):
            break
        letters = len(re.findall(r"[^\W\d_]", piece.text))
        if letters >= 3 and letters > len(piece.text) / 2 and not _NOT_VENDOR.search(piece.text):
            top.append(piece)
    if not top:
        return Text()
    companies = [piece for piece in top if _COMPANY.search(piece.text)]
    # Print that is only slightly larger is not a heading, so the first of similar sizes wins.
    largest = max(text_height(piece.line) for piece in top)
    best = companies[0] if companies else next(p for p in top if text_height(p.line) >= 0.85 * largest)
    return Text(value=best.text, source=source_of(best))


def _is_header_text(text: str) -> bool:
    signs = (_COMPANY, _CONTACT, _DATE_LABEL, _NUMBER_LABEL)
    return any(sign.search(text) for sign in signs) or bool(parse_date(text).options)


def _address(rows: list[Row], vendor: Text) -> Text:
    """The lines right under the vendor, up to a phone number, a date or another label."""
    if vendor.source is None:
        return Text()
    at = next(i for i, row in enumerate(rows) if any(p.line.box == vendor.source.box for p in row))
    parts: list[Piece] = []
    left, _, right, _ = vendor.source.box
    for row in rows[at + 1 : at + 1 + ADDRESS_ROWS]:
        under = next((p for p in row if p.line.box[0] < right and p.line.box[2] > left), None)
        if under is None or under.page != vendor.source.page or under.kind or _CONTACT.search(under.text):
            break
        if _CUSTOMER.search(under.text) or _DATE_LABEL.search(under.text) or parse_date(under.text).options:
            break
        parts.append(under)
    text = ", ".join(p.text.strip(" ,") for p in parts)
    if not re.search(r"\d", text) or not re.search(r"[^\W\d]{3}", text):
        return Text()
    boxes = [p.line.box for p in parts]
    scores = [p.line.confidence for p in parts if p.line.confidence is not None]
    box = (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )
    source = Source(page=parts[0].page, text=text, box=box, confidence=min(scores) if scores else None)
    return Text(value=text, source=source)
