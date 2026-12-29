"""Backup reader: a small vision model, used only when the sums do not confirm the rules.

The model (NuExtract3, run locally by Ollama) sees the page itself, so it copes with layouts that
the rules do not know. But it can misread digits and even invent values, so nothing it says is
taken on trust:

1. Each value is looked up in the OCR text. `Found` needs a place on the page, and an amount that
   stands beside `Cash` is not accepted as the total.
2. A value that is not on the page is kept only as a possible reading.
3. Where the model and the rules disagree, both readings are kept, and the sums may choose.

Whatever is still unclear after that is for a person.
"""

import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnidocs.pipeline.ocr import PageText
from omnidocs.pipeline.parsing import Reading, parse_date
from omnidocs.pipeline.record import Amount, Date, FieldValue, LineItem, Record, Source, Text
from omnidocs.pipeline.rules import AmountReader, Piece, group_rows, source_of
from omnidocs.pipeline.validation import settle, validate

MODEL = "numind/nuextract3:Q4_K_M"
OLLAMA_URL = "http://localhost:11434/api/chat"
TIMEOUT = 120  # seconds, including loading the model
MAX_PAGES = 4  # the first pages and the last one; more would not fit in memory
MAX_ANSWER = 4000  # tokens; stops a model that repeats itself
NAME_MATCH = 0.75  # how alike a name and the OCR text must be, as OCR misspells words

_INSTRUCTIONS = (
    "Copy values exactly as printed. Leave out what is not on the document. A product may be printed on "
    "more than one line; it is still one item. An item's amount is the final price charged for that line."
)

# Our field name -> (name in the model's template, labels from the rules that fit it)
_AMOUNTS = {
    "subtotal": ("subtotal", {"subtotal"}),
    "discount": ("discount", {"discount"}),
    "service": ("service_charge", {"service"}),
    "tax": ("tax", {"tax"}),
    "total": ("total", {"total", "grand_total", "due"}),
    "paid": ("amount_paid", {"paid"}),
    "change": ("change", {"change"}),
}


_IN_PARTS = {"tax", "discount"}


class ModelError(Exception):
    """The model could not be used, or its answer was not usable. The rules' record still stands."""


class _AnswerItem(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True)

    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None


class Answer(BaseModel):
    """The model's reply, before any checking."""

    model_config = ConfigDict(coerce_numbers_to_str=True)

    vendor: str | None = None
    invoice_number: str | None = None
    date: str | None = None
    subtotal: str | None = None
    discount: str | None = None
    service_charge: str | None = None
    tax: str | None = None
    total: str | None = None
    amount_paid: str | None = None
    change: str | None = None
    items: list[_AnswerItem] | None = Field(default_factory=list)


Ask = Callable[[Sequence[Path]], Answer]


def ask_model(images: Sequence[Path]) -> Answer:
    """Show the pages to the model and return its reply."""
    template = {name: "verbatim-string" for name in Answer.model_fields if name != "items"}
    template["items"] = [dict.fromkeys(_AnswerItem.model_fields, "verbatim-string")]
    if len(images) > MAX_PAGES:  # the totals are usually on the last page
        images = [*images[: MAX_PAGES - 1], images[-1]]
    body = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_ctx": 12_288, "num_predict": MAX_ANSWER},
        "messages": [
            {"role": "template", "content": json.dumps(template, indent=4)},
            {"role": "instructions", "content": _INSTRUCTIONS},
            {"role": "user", "content": "", "images": [_encode(path) for path in images]},
        ],
    }
    request = urllib.request.Request(
        OLLAMA_URL, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as e:
        hint = f"; run `ollama pull {MODEL}`" if e.code == 404 else ""
        raise ModelError(f"Ollama answered with error {e.code}{hint}") from e
    except (OSError, ValueError) as e:  # not running, too slow, or not JSON
        raise ModelError(f"Ollama could not be reached: {e}") from e

    if reply.get("done_reason") == "length":
        raise ModelError("the model's answer was too long")
    text = re.sub(r"^\s*```(?:json)?|```\s*$", "", reply.get("message", {}).get("content", ""))
    try:
        return Answer.model_validate_json(text)
    except ValidationError as e:
        raise ModelError("the model's answer was not in the right form") from e


def _encode(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode()


def improve(
    record: Record,
    images: Sequence[Path],
    pages: Iterable[PageText],
    day_first: bool | None = None,
    ask: Ask = ask_model,
) -> Record:
    """Ask the model, check its values against the page, and combine them with the rules' record."""
    page = _Page(pages, record.currency.value)
    model = _check(ask(images), page, day_first)
    combined = {
        name: _combine_amounts(getattr(record, name), getattr(model, name), name in _IN_PARTS)
        for name in _AMOUNTS
    }
    combined |= {
        name: _combine(getattr(record, name), getattr(model, name))
        for name in ("vendor", "invoice_number", "date")
    }
    base = record.model_copy(update=combined)

    candidates = [base.model_copy(update={"items": items}) for items in (model.items, record.items) if items]
    # Without any sign of a total on the page, sums that work could be sums the model made up.
    if base.total.source is not None:
        for candidate in candidates or [base]:
            settled = settle(candidate)
            if validate(settled).verdict == "passed":
                return settled
    return (candidates or [base])[0]


# --- looking values up on the page --------------------------------------------------------------


@dataclass(frozen=True)
class _Printed:
    """A number on the page, and the label it belongs to."""

    options: frozenset
    kind: str | None
    piece: Piece
    label: str | None


class _Page:
    """The OCR text, arranged so that the model's values can be looked up."""

    def __init__(self, pages: Iterable[PageText], currency: str | None):
        rows = [row for page in pages for row in group_rows(page)]
        self.pieces = [piece for row in rows for piece in row]
        self.amounts = AmountReader([piece.text for piece in self.pieces], currency)
        self.numbers: list[_Printed] = []
        for row in rows:
            label = None
            for piece in row:
                label = piece if piece.kind else label
                kind, words = (label.kind, label.text) if label else (None, None)
                for part in dict.fromkeys([piece.text, *re.split(r"[\s/:|]+", piece.text)]):
                    if options := self.amounts.read(part).options:
                        self.numbers.append(_Printed(frozenset(map(abs, options)), kind, piece, words))

    def find_number(self, reading: Reading) -> list[_Printed]:
        wanted = {abs(option) for option in reading.options}
        return [number for number in self.numbers if number.options & wanted]

    def find_name(self, name: str) -> Piece | None:
        """The piece most like this name. OCR misspells words, so it need not be identical."""
        name = _letters(name)
        if len(name) < 2:
            return None
        best, score = None, 0.0
        for piece in self.pieces:
            text = _letters(piece.text)
            alike = 1.0 if len(name) >= 4 and name in text else SequenceMatcher(None, name, text).ratio()
            if alike > score:
                best, score = piece, alike
        return best if score >= NAME_MATCH else None


def _check(answer: Answer, page: _Page, day_first: bool | None) -> Record:
    """The model's answer as a record, where `found` means that it is really on the page."""
    items = _items(answer.items or [], page)
    amounts = {
        name: _amount(getattr(answer, key), kinds, page, keep=name == "total")
        for name, (key, kinds) in _AMOUNTS.items()
    }
    return Record(
        vendor=_vendor(answer.vendor, items, page),
        invoice_number=_invoice_number(answer.invoice_number, page),
        date=_date(answer.date, page, day_first),
        items=items,
        **amounts,
    )


def _amount(text: str | None, kinds: set[str], page: _Page, keep: bool) -> Amount:
    reading = page.amounts.read(text or "")
    if not reading.options:
        return Amount()
    places = page.find_number(reading)
    if right := next((place for place in places if place.kind in kinds), None):
        return Amount.from_reading(reading, source_of(right.piece, right.label))
    if plain := next((place for place in places if place.kind is None), None):
        return Amount(options=reading.options, source=source_of(plain.piece))
    # It only stands beside other labels, such as a "subtotal" that is really the total
    if places and not keep:
        return Amount()
    return Amount(options=reading.options)


def _items(answers: list[_AnswerItem], page: _Page) -> tuple[LineItem, ...]:
    free = [number for number in page.numbers if number.kind in (None, "discount")]
    items = []
    for answer in answers:
        if not (answer.description or answer.amount):
            continue
        name = page.find_name(answer.description or "")
        reading = page.amounts.read(answer.amount or "")
        wanted = {abs(option) for option in reading.options}
        amount = Amount(options=reading.options)
        if place := next((number for number in free if number.options & wanted), None):
            # Each printed number is used once, so a repeated line needs a repeated price.
            free = [number for number in free if number is not place]
            amount = Amount.from_reading(reading, source_of(place.piece))

        price = page.amounts.read(answer.unit_price or "")
        price_place = next(iter(page.find_number(price)), None) if price.options else None
        count = re.match(r"\s*\d+(?:[.,]\d+)?", answer.quantity or "")
        quantity = page.amounts.read(count[0]) if count else Reading()
        quantity_place = next(iter(_near(quantity, (name, place.piece if place else None), page)), None)
        # Two for 46.00 does not mean 46.00 each
        if quantity.value and quantity.value != 1 and price.value == reading.value:
            price_place = None
        items.append(
            LineItem(
                description=Text(value=answer.description, source=source_of(name))
                if name
                else Text(options=(answer.description,) if answer.description else ()),
                quantity=Amount.from_reading(quantity, source_of(quantity_place))
                if quantity_place
                else Amount(),
                unit_price=Amount.from_reading(price, source_of(price_place.piece))
                if price_place
                else Amount(),
                amount=amount,
            )
        )
    return tuple(items)


def _near(quantity: Reading, places: tuple[Piece | None, ...], page: _Page) -> list[Piece]:
    """Where a quantity is printed, looking only at the height of its item: `1` is everywhere."""
    if quantity.value is None:
        return []
    found = []
    for place in filter(None, places):
        top, bottom = place.line.box[1], place.line.box[3]
        for piece in page.pieces:
            middle = (piece.line.box[1] + piece.line.box[3]) / 2
            numbers = re.findall(r"(?<![\d.,])\d+(?:[.,]\d+)?(?![\d.,]*\d)", piece.text)
            beside = piece.page == place.page and top <= middle <= bottom
            if beside and any(page.amounts.read(number).value == quantity.value for number in numbers):
                found.append(piece)
    return found


def _vendor(name: str | None, items: tuple[LineItem, ...], page: _Page) -> Text:
    if not name:
        return Text()
    names = [_letters(item.description.value or "") for item in items]
    if any(SequenceMatcher(None, _letters(name), item).ratio() >= NAME_MATCH for item in names):
        return Text()  # the shop's name was not visible, so the model took a product
    place = page.find_name(name)
    return Text(value=name, source=source_of(place)) if place else Text(options=(name,))


def _invoice_number(number: str | None, page: _Page) -> Text:
    wanted = _letters(number or "")
    if not re.search(r"\d", wanted):
        return Text()
    for piece in page.pieces:  # every character counts here, so no near matches
        if wanted in _letters(piece.text):
            return Text(value=number, source=source_of(piece))
    return Text(options=(number,))


def _date(text: str | None, page: _Page, day_first: bool | None) -> Date:
    reading: Reading[date] = parse_date(text or "", day_first)
    for piece in page.pieces:
        if set(reading.options) & set(parse_date(piece.text, day_first).options):
            return Date.from_reading(reading, source_of(piece))
    return Date(options=reading.options)


def _letters(text: str) -> str:
    return re.sub(r"[\W_]", "", text).lower()


# --- combining with the rules -------------------------------------------------------------------


def _combine_amounts(rules: Amount, model: Amount, in_parts: bool = False) -> Amount:
    """Agreement settles an amount. Otherwise all readings are kept for the sums to choose from.

    `in_parts` is for amounts that may be printed in parts. If the rules are not sure whether to add
    them up, a model that names one part has not settled it."""
    ours, theirs = _readings(rules), _readings(model)
    if not ours or not theirs:
        return _with_source(model if theirs else rules, rules.source or model.source)
    both = [value for value in theirs if abs(value) in {abs(v) for v in ours}]
    if in_parts and both and rules.status == "unclear":
        return rules
    if len(both) == 1 and "found" in (rules.status, model.status):
        return Amount(value=both[0], source=rules.source or model.source)
    options = tuple(dict.fromkeys(both or [*ours, *theirs]))
    return Amount(options=options, source=rules.source or model.source)


def _combine[T](rules: FieldValue[T], model: FieldValue[T]) -> FieldValue[T]:
    """For names and dates, which no sum can check. A value that is not on the page never competes
    with one that is."""
    ours, theirs = _readings(rules), _readings(model)
    if not ours:
        return model if theirs else rules
    if not theirs or model.source is None:
        return rules
    if model.value is not None and any(_same(model.value, value) for value in ours):
        return model
    options = tuple(dict.fromkeys([*ours, *theirs]))
    return type(rules)(options=options, source=rules.source)


def _same(a: object, b: object) -> bool:
    if not (isinstance(a, str) and isinstance(b, str)):
        return a == b
    if re.search(r"\d", a + b):  # every digit of an invoice number counts
        return _letters(a) == _letters(b)
    return SequenceMatcher(None, _letters(a), _letters(b)).ratio() >= NAME_MATCH


def _readings[T](field: FieldValue[T]) -> tuple[T, ...]:
    return (field.value,) if field.value is not None else field.options


def _with_source(field: Amount, source: Source | None) -> Amount:
    return field if field.source else field.model_copy(update={"source": source})
