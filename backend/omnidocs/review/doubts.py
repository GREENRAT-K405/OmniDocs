"""Which documents need a person, and why."""

from collections.abc import Collection
from dataclasses import dataclass

from omnidocs.pipeline.record import FieldValue, Record
from omnidocs.pipeline.validation import Validation

SPOT_CHECK = 20  # one in this many documents is checked by a person although nothing looks wrong

# Every invoice and receipt has these, so finding none means that it was missed. Others, such as
# a discount or an invoice number, are often really not there.
_EXPECTED = ("vendor", "date", "total")


@dataclass(frozen=True)
class Doubt:
    field: str | None  # None if it is about the document as a whole
    reason: str


def find_doubts(record: Record, validation: Validation, decided: Collection[str] = ()) -> tuple[Doubt, ...]:
    """Everything a person should look at. Fields that a person has `decided` are not in doubt."""
    doubts = []
    for name in Record.model_fields:
        if name in decided:
            continue
        if name == "items":
            doubts += _items(record)
        elif reason := _reason(getattr(record, name)):
            doubts.append(Doubt(name, reason))
        elif name in _EXPECTED and getattr(record, name).status == "missing":
            doubts.append(Doubt(name, "not found"))

    failed = [check.detail for check in validation.checks if check.status == "failed"]
    doubts += [Doubt(None, f"the sums do not agree: {detail}") for detail in failed]
    if validation.verdict == "unchecked":
        doubts.append(Doubt(None, "no sum confirms the total"))
    return tuple(doubts)


def is_spot_check(document_id: str) -> bool:
    """Picked by the file's own hash, so reading a file again never changes the choice."""
    return int(document_id[:8], 16) % SPOT_CHECK == 0


def _items(record: Record) -> list[Doubt]:
    rows = []
    for number, item in enumerate(record.items, 1):
        if any(_reason(getattr(item, name)) for name in type(item).model_fields):
            rows.append(str(number))
    return [Doubt("items", f"not sure about item {', '.join(rows)}")] if rows else []


def _reason(field: FieldValue) -> str | None:
    if field.status == "unclear":
        many = len(field.options) > 1
        return "more than one possible value" if many else "the value could not be confirmed"
    return "it could not be read" if field.status == "unreadable" else None
