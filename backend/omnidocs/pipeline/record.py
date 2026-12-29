"""Schema: what a finished invoice or receipt record looks like.

Every field carries its value, where it was found on the page, and whether it can be used. This
file only describes the shape. Finding the fields is the job of the rules, and later the model.
"""

import datetime as dt  # not `date`, which the field of that name would hide
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, computed_field

from omnidocs.pipeline.parsing import Reading
from omnidocs.pipeline.preprocessing import Box

Status = Literal["found", "unclear", "unreadable", "missing"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True)


class Source(_Model):
    """The place on the page that a value came from."""

    page: int  # starts at 1
    text: str  # exactly as read, before parsing
    box: Box  # in pixels of the saved page image
    label: str | None = None  # the words that say what it is, such as "TOTAL"
    confidence: float | None = None  # from OCR; None for text copied from a PDF


class FieldValue[T](_Model):
    value: T | None = None
    options: tuple[T, ...] = ()  # the possible readings; kept even after the sums settle on one
    source: Source | None = None

    @computed_field
    @property
    def status(self) -> Status:
        if self.value is not None:
            return "found"
        if self.options:
            return "unclear"  # more than one possible reading
        return "unreadable" if self.source else "missing"  # missing: nothing was found for it

    @classmethod
    def from_reading(cls, reading: Reading[T], source: Source) -> "FieldValue[T]":
        options = reading.options if len(reading.options) > 1 else ()
        return cls(value=reading.value, options=options, source=source)


Text = FieldValue[str]
Amount = FieldValue[Decimal]  # exact; a float would turn 0.1 + 0.2 into 0.30000000000000004
Date = FieldValue[dt.date]


class LineItem(_Model):
    description: Text = Text()
    quantity: Amount = Amount()
    unit_price: Amount = Amount()
    amount: Amount = Amount()


class Record(_Model):
    vendor: Text = Text()
    address: Text = Text()
    invoice_number: Text = Text()
    date: Date = Date()
    currency: Text = Text()  # three-letter code, such as "EUR"
    items: tuple[LineItem, ...] = ()
    subtotal: Amount = Amount()
    discount: Amount = Amount()
    service: Amount = Amount()
    tax: Amount = Amount()
    rounding: Amount = Amount()
    total: Amount = Amount()
    paid: Amount = Amount()
    change: Amount = Amount()
