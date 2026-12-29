"""Scoring: compare a record with the known answers, one value at a time.

    correct   the right value
    flagged   not sure, so it asked for a person
    missing   nothing was found, but the value is on the page
    wrong     a value that is not right, given as if it were

A wrong value matters most when the document's sums passed, because then no person looks at it.
Those are called unnoticed. This file only compares: it never runs the pipeline.
"""

import datetime as dt
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Literal

from omnidocs.evaluation.samples import Answers, ItemAnswer
from omnidocs.pipeline.record import FieldValue, LineItem, Record

type Result = Literal["correct", "flagged", "missing", "wrong"]
type Value = str | Decimal | dt.date
RESULTS: tuple[Result, ...] = ("correct", "flagged", "missing", "wrong")

NAME_MATCH = 0.9  # a letter or two misread in a long name is fine; digits must all be right
PAIR_MATCH = 0.6  # how alike two descriptions must be to be the same item

_NAMES = {"vendor", "description"}
# `Discount 0.00` and no discount line say the same. A total of nothing does not.
_ZERO_IS_NOTHING = {"discount", "service", "tax", "rounding", "paid", "change"}
# Shops print these with or without a minus sign.
_SIGN_IS_STYLE = {"discount", "rounding", "paid", "change"}


@dataclass(frozen=True)
class FieldScore:
    field: str  # such as "total", or "item amount"
    result: Result
    expected: tuple[Value, ...] | None
    found: FieldValue


@dataclass(frozen=True)
class Score:
    """One document."""

    fields: tuple[FieldScore, ...]
    accepted: bool  # the sums passed, so no person would look at it

    @property
    def unnoticed(self) -> tuple[FieldScore, ...]:
        return tuple(f for f in self.fields if f.result == "wrong") if self.accepted else ()


def score(record: Record, answers: Answers, accepted: bool) -> Score:
    fields = []
    for name in Answers.model_fields:
        if name in answers.scored and name != "items":
            fields += _score_field(name, name, getattr(record, name), getattr(answers, name))
    if answers.items is not None:
        fields += _score_items(record.items, answers.items)
    return Score(fields=tuple(fields), accepted=accepted)


def tally(scores: Iterable[Score]) -> dict[str, Counter[str]]:
    """For each field, how often each result came up, with "unnoticed" as a part of "wrong"."""
    counts: dict[str, Counter[str]] = {}
    for document in scores:
        for f in document.fields:
            counts.setdefault(f.field, Counter())[f.result] += 1
        for f in document.unnoticed:
            counts[f.field]["unnoticed"] += 1
    return counts


def table(counts: dict[str, Counter[str]]) -> str:
    columns = (*RESULTS, "unnoticed")
    lines = [f"{'':18}" + "".join(f"{c:>11}" for c in columns)]
    rows = [*counts.items(), ("ALL", sum(counts.values(), Counter()))]
    lines += [f"{name:18}" + "".join(f"{row[c]:>11}" for c in columns) for name, row in rows]
    return "\n".join(lines)


# --- one value --------------------------------------------------------------------------------


def _score_field(
    label: str, name: str, found: FieldValue, expected: tuple[Value, ...] | None
) -> list[FieldScore]:
    """One result, or none if the page does not show the field and none was found."""
    result = _result(name, found, expected)
    return [FieldScore(label, result, expected, found)] if result else []


def _result(name: str, found: FieldValue, expected: tuple[Value, ...] | None) -> Result | None:
    if found.status in ("unclear", "unreadable"):
        return "flagged"
    nothing_expected = expected is None or (name in _ZERO_IS_NOTHING and 0 in expected)
    if found.status == "missing":
        if expected is None:
            return None
        return "correct" if nothing_expected else "missing"
    if nothing_expected and name in _ZERO_IS_NOTHING and found.value == 0:
        return "correct" if expected else None
    return "correct" if any(_same(name, found.value, e) for e in expected or ()) else "wrong"


def _same(name: str, found: Value, expected: Value) -> bool:
    if isinstance(found, str) and isinstance(expected, str):
        return _same_name(found, expected) if name in _NAMES else _plain(found) == _plain(expected)
    if name in _SIGN_IS_STYLE:
        return abs(found) == abs(expected)
    return found == expected


def _same_name(a: str, b: str) -> bool:
    return _digits(a) == _digits(b) and _alike(a, b) >= NAME_MATCH


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, _plain(a), _plain(b), autojunk=False).ratio()


def _plain(text: str) -> str:
    """Without capitals, spaces and punctuation, which OCR often gets wrong."""
    return "".join(c for c in text.casefold() if c.isalnum())


def _digits(text: str) -> str:
    return "".join(c for c in text if c.isdigit())


# --- items ------------------------------------------------------------------------------------


def _score_items(found: tuple[LineItem, ...], expected: tuple[ItemAnswer, ...]) -> list[FieldScore]:
    """Each item is compared with its own answer, so one missed item does not make the rest wrong."""
    pairs = _pair(found, expected)
    scores = []
    for i, answer in enumerate(expected):
        item = found[pairs[i]] if i in pairs else LineItem()
        for name in ItemAnswer.model_fields:
            if name in answer.model_fields_set:
                scores += _score_field(f"item {name}", name, getattr(item, name), getattr(answer, name))
    for j, item in enumerate(found):
        if j not in pairs.values():  # something that is not an item was taken for one
            scores.append(FieldScore("extra item", "wrong", None, item.description))
    return scores


def _pair(found: tuple[LineItem, ...], expected: tuple[ItemAnswer, ...]) -> dict[int, int]:
    """Which found item belongs to which answer. Items keep their order on the page, so this picks
    the pairs that fit best without crossing."""
    best: list[list[tuple[float, dict[int, int]]]] = [[(0.0, {})] * (len(found) + 1)]
    for i, answer in enumerate(expected):
        row = [(0.0, {})]
        for j, item in enumerate(found):
            options = [best[i][j + 1], row[j]]
            if fit := _fit(item, answer):
                points, pairs = best[i][j]
                options.append((points + fit, pairs | {i: j}))
            row.append(max(options, key=lambda option: option[0]))
        best.append(row)
    return best[-1][-1][1]


def _fit(item: LineItem, answer: ItemAnswer) -> float:
    """How well they fit, or 0 if they are not the same item. Its name or its amount must agree."""
    name = item.description.value or ""
    alike = max((_alike(name, d) for d in answer.description or ()), default=0.0)
    same_amount = item.amount.value is not None and item.amount.value in (answer.amount or ())
    if alike < PAIR_MATCH and not same_amount:
        return 0.0
    same_quantity = item.quantity.value is not None and item.quantity.value in (answer.quantity or ())
    return alike + same_amount + 0.1 * same_quantity
