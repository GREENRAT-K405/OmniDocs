"""Validation stage: check the record with arithmetic.

OCR can misread a digit with full confidence, but the sums on a receipt then stop adding up. This
works for any layout and any shop, so it is how the system notices its own mistakes.

"Nothing to check" is kept apart from "passed": a receipt with only a total has not been checked.
No value is corrected here. The sums may only choose between readings that were already unclear.
"""

from collections.abc import Iterator
from decimal import Decimal
from itertools import product
from typing import Literal

from pydantic import BaseModel, ConfigDict, computed_field

from omnidocs.pipeline.record import Amount, Record

ROUNDING_STEPS = 2  # of the last printed digit, so 0.02 or 2 rupiah
MAX_COMBINATIONS = 200

_CHOOSABLE = ("subtotal", "discount", "service", "tax", "total")


class Check(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: Literal["items", "total", "payment", "lines"]
    status: Literal["passed", "failed", "not checked"]
    detail: str
    fields: tuple[str, ...] = ()  # what took part in the sum


class Validation(BaseModel):
    model_config = ConfigDict(frozen=True)

    checks: tuple[Check, ...]

    @computed_field
    @property
    def verdict(self) -> Literal["passed", "failed", "unchecked"]:
        """Passed means that a sum confirms the total and that no other sum disagrees."""
        if any(check.status == "failed" for check in self.checks):
            return "failed"
        return "passed" if "total" in self.confirmed else "unchecked"

    @computed_field
    @property
    def confirmed(self) -> tuple[str, ...]:
        """Fields that a correct sum supports. A vendor or a date can never be among them."""
        passed = [field for check in self.checks if check.status == "passed" for field in check.fields]
        return tuple(dict.fromkeys(passed))


def validate(record: Record) -> Validation:
    return Validation(checks=(_items(record), _total(record), _payment(record), _lines(record)))


def settle(record: Record) -> Record:
    """Let the sums choose between the readings of unclear amounts, if only one choice works.

    With `CGST 2.50` and `SGST 2.50` the tax is 2.50 or 5.00, and only one of them gives the total.
    `45.000` everywhere works as 45 and as 45000, so that stays unclear.
    """
    unclear = [name for name in _CHOOSABLE if getattr(record, name).status == "unclear"]
    choices = [getattr(record, name).options for name in unclear]
    if not unclear or _size(choices) > MAX_COMBINATIONS:
        return record

    works = []
    for values in product(*choices):
        chosen = {n: getattr(record, n).model_copy(update={"value": v}) for n, v in zip(unclear, values)}
        candidate = record.model_copy(update=chosen)
        if not _believable(candidate):
            continue
        result = validate(candidate)
        if result.verdict == "passed":
            works.append((candidate, result))
    if len(works) != 1:
        return record
    candidate, result = works[0]
    # An amount that took no part in the sums has not been settled by them.
    return record.model_copy(
        update={name: getattr(candidate, name) for name in unclear if name in result.confirmed}
    )


def _believable(record: Record) -> bool:
    """A tax of more than half the total is some other amount that was read beside a tax label."""
    tax, total = record.tax.value, record.total.value
    return tax is None or total is None or abs(tax) <= abs(total) / 2


# --- the checks -------------------------------------------------------------------------------


def _items(record: Record) -> Check:
    amounts = [item.amount.value for item in record.items]
    if not amounts:
        return _skip("items", "no items were found")
    if None in amounts:
        return _skip("items", "not every item has a clear amount")
    added = sum(amounts)
    text = f"items add up to {added}"

    if (subtotal := record.subtotal.value) is not None:
        targets = [(subtotal, "the subtotal", ("subtotal",))]
        if (discount := record.discount.value) is not None:
            targets.append(
                (subtotal + abs(discount), "the subtotal before discount", ("subtotal", "discount"))
            )
        if (total := record.total.value) is not None:  # prices with tax, subtotal without
            targets.append((total, "the total", ("total",)))
        for target, name, fields in targets:
            if _equal(added, target, *amounts):
                return Check(
                    name="items", status="passed", detail=f"{text} = {name}", fields=("items", *fields)
                )
        return Check(name="items", status="failed", detail=f"{text}, but the subtotal is {subtotal}")

    if record.total.value is None:
        return _skip("items", f"{text}, but there is no clear total")
    return _reaches_total("items", record, added, "items", "items")


def _total(record: Record) -> Check:
    if record.subtotal.value is None or record.total.value is None:
        return _skip("total", "needs a clear subtotal and total")
    return _reaches_total("total", record, record.subtotal.value, "subtotal", "subtotal")


def _payment(record: Record) -> Check:
    total, paid, change = record.total.value, record.paid.value, record.change.value
    if total is None or not paid:  # an unpaid invoice may print `Paid 0.00`
        return _skip("payment", "needs a clear total and amount paid")
    paid = abs(paid)  # invoices often print `Amount paid -80.00`
    if record.change.status not in ("found", "missing"):
        return _skip("payment", "the change is not clear")
    if change is None and paid > total:
        return _skip("payment", f"paid {paid}, but no change is printed")
    back = abs(change or Decimal(0))
    text, fields = f"paid {paid} - change {back} = {paid - back}", ("total", "paid", "change")
    if _equal(paid - back, total, paid, back):
        return Check(
            name="payment", status="passed", detail=f"{text} = total", fields=fields[: 2 + bool(change)]
        )
    return Check(name="payment", status="failed", detail=f"{text}, but the total is {total}")


def _lines(record: Record) -> Check:
    checked = 0
    for item in record.items:
        quantity, price, amount = item.quantity.value, item.unit_price.value, item.amount.value
        if None in (quantity, price, amount):
            continue
        worth = quantity * price
        if _equal(round(worth, max(0, -amount.as_tuple().exponent)), amount):
            checked += 1
        elif worth < amount:  # a smaller amount may be a discount on that line
            detail = f"{item.description.value}: {quantity} x {price} is not {amount}"
            return Check(name="lines", status="failed", detail=detail)
    if not checked:
        return _skip("lines", "no line has a clear quantity, price and amount")
    return Check(name="lines", status="passed", detail=f"quantity x price is right on {checked} line(s)")


def _reaches_total(name: str, record: Record, start: Decimal, what: str, field: str) -> Check:
    total = record.total.value
    for value, text, used in _ways(record, start):
        if _equal(value, total, start):
            detail = f"{what} {start}{text} = total {total}"
            return Check(name=name, status="passed", detail=detail, fields=(field, *used, "total"))
    value, text, _ = next(_ways(record, start))
    result = f" = {value}" if text else ""
    return Check(name=name, status="failed", detail=f"{what} {start}{text}{result}, but the total is {total}")


def _ways(record: Record, start: Decimal) -> Iterator[tuple[Decimal, str, tuple[str, ...]]]:
    """The sums that shops print. Tax or service may already be inside the prices, and a discount
    may already be taken off, so each one is tried both ways. All of them together comes first."""
    parts = []
    for name, sign in (("discount", -1), ("service", 1), ("tax", 1), ("rounding", None)):
        amount: Amount = getattr(record, name)
        if amount.value:
            size = abs(amount.value)
            signed = amount.value if sign is None else sign * size
            # `Rounding 0.02` is often printed without its minus sign
            parts.append([(signed, name), *([(-signed, name)] if sign is None else []), (None, name)])
    for choice in product(*parts):
        used = [(value, name) for value, name in choice if value is not None]
        text = "".join(f" {'-' if value < 0 else '+'} {name} {abs(value)}" for value, name in used)
        yield start + sum(value for value, _ in used), text, tuple(name for _, name in used)


def _equal(a: Decimal, b: Decimal, *printed: Decimal) -> bool:
    """Equal, apart from rounding in the last digit that is printed."""
    step = Decimal(1).scaleb(min(0, *(value.as_tuple().exponent for value in (a, b, *printed))))
    return abs(a - b) <= ROUNDING_STEPS * step


def _skip(name: str, why: str) -> Check:
    return Check(name=name, status="not checked", detail=why)


def _size(choices: list[tuple[Decimal, ...]]) -> int:
    size = 1
    for options in choices:
        size *= len(options)
    return size
