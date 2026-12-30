"""The whole pipeline in one command: a file goes in, a JSON record comes out.

Try it:  uv run python -m omnidocs.pipeline.run receipt.jpg --currency EUR --day-first
"""

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from omnidocs.pipeline.intake import DATA_DIR, Rejected, intake
from omnidocs.pipeline.llm_extractor import Ask, ModelError, ask_model, improve
from omnidocs.pipeline.ocr import PageText, read_page
from omnidocs.pipeline.parsing import parse_currency
from omnidocs.pipeline.preprocessing import Page, prepare
from omnidocs.pipeline.record import Record
from omnidocs.pipeline.rules import extract
from omnidocs.pipeline.validation import Validation, settle, validate
from omnidocs.review.store import DATABASE, Document, Store

MODEL_NOT_USED = "the backup model was not used"


class Output(BaseModel):
    """What is written to the JSON file."""

    read_by: str  # "rules", or "rules and model"
    record: Record
    validation: Validation


@dataclass(frozen=True)
class ReadFile:
    """A file whose text has been read, before anything is taken out of it."""

    folder: Path
    images: tuple[Path, ...]
    pages: tuple[PageText, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class Processed:
    read_by: str
    record: Record
    validation: Validation
    json_path: Path  # next to the stored original
    warnings: tuple[str, ...]


def process(
    path: Path,
    storage: Path = DATA_DIR,
    currency: str | None = None,
    day_first: bool | None = None,
    ask: Ask | None = ask_model,
) -> Processed | Rejected:
    """`ask` is the backup model, used only if the rules' result is in doubt. None turns it off."""
    file = read_file(path, storage)
    if isinstance(file, Rejected):
        return file
    output, warnings = find_values(file, currency, day_first, ask)
    json_path = file.folder / "record.json"
    json_path.write_text(output.model_dump_json(indent=2), encoding="utf-8")
    return Processed(output.read_by, output.record, output.validation, json_path, warnings)


def read_file(
    path: Path,
    storage: Path = DATA_DIR,
    preprocess: bool = True,
    read: Callable[[Page], PageText] = read_page,
) -> ReadFile | Rejected:
    """The slow first half: check the file, prepare its pages and read their text."""
    file = intake(path, storage)
    if isinstance(file, Rejected):
        return file
    prepared = prepare(file, preprocess)
    return ReadFile(
        folder=file.stored_path.parent,
        images=tuple(page.image_path for page in prepared.pages),
        pages=tuple(read(page) for page in prepared.pages),
        warnings=(*file.warnings, *prepared.warnings),
    )


def find_values(
    file: ReadFile, currency: str | None, day_first: bool | None, ask: Ask | None
) -> tuple[Output, tuple[str, ...]]:
    """The second half: rules, sums, and the model if it is needed. Also gives the warnings.

    It is needed if the sums do not pass, or if an item's name is not clear, which no sum can show."""
    warnings = file.warnings
    record, read_by = settle(extract(file.pages, currency, day_first)), "rules"
    validation = validate(record)
    passed = validation.verdict == "passed"
    unsure = any(item.description.status != "found" for item in record.items)
    if ask and file.pages and (unsure or not passed):
        try:
            improved = improve(record, file.images, file.pages, day_first, ask)
            checked = validate(improved)
            if checked.verdict == "passed" or not passed:  # never give up sums that work
                record, validation, read_by = improved, checked, "rules and model"
        except ModelError as e:
            warnings = (*warnings, f"{MODEL_NOT_USED}: {e}")
    return Output(read_by=read_by, record=record, validation=validation), warnings


def summary(record: Record) -> str:
    """The record as short lines for a person to read."""
    lines = []
    for name in type(record).model_fields:
        if name == "items":
            continue
        field = getattr(record, name)
        shown = field.value if field.value is not None else " or ".join(map(str, field.options))
        if field.status == "unreadable":
            shown = f"({field.source.text})"
        lines.append(f"  {name:15} {field.status:11} {shown}")
    lines.append(f"  {len(record.items)} item(s)")
    for item in record.items:
        parts = (item.quantity, item.unit_price, item.amount)
        numbers = "  ".join(f"{p.value if p.value is not None else '-':>10}" for p in parts)
        lines.append(f"    {item.description.value or '-':35.35} {numbers}")
    return "\n".join(lines)


def _save(name: str, result: Processed) -> Document:
    """Into the database beside the files, so that a person can review it."""
    folder = result.json_path.parent  # data/files/<hash>
    store = Store(folder.parents[1] / DATABASE)
    try:
        return store.add(folder.name, name, result.record, result.read_by, result.warnings)
    finally:
        store.close()


def _currency_code(text: str) -> str:
    if (code := parse_currency(text.upper()).value) is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a known currency code, such as EUR")
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description="Turn invoices and receipts into JSON records.")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--currency", type=_currency_code, help="currency of these documents, such as EUR")
    order = parser.add_mutually_exclusive_group()
    order.add_argument(
        "--day-first", dest="day_first", action="store_true", default=None, help="03/04 is 3 April"
    )
    order.add_argument("--month-first", dest="day_first", action="store_false", help="03/04 is March 4")
    parser.add_argument("--no-model", action="store_true", help="use the rules only")
    args = parser.parse_args()

    failed = 0
    for path in args.files:
        print(path.name)
        if not path.is_file():
            print("  SKIPPED: not a file")
            failed += 1
            continue
        ask = None if args.no_model else ask_model
        result = process(path, currency=args.currency, day_first=args.day_first, ask=ask)
        if isinstance(result, Rejected):
            print(f"  REJECTED: {result.detail}")
            failed += 1
            continue
        for warning in result.warnings:
            print(f"  warning: {warning}")
        print(f"  read by: {result.read_by}")
        print(summary(result.record))
        print(f"  SUMS: {result.validation.verdict}")
        for check in result.validation.checks:
            print(f"    {check.status:11} {check.detail}")
        print(f"  JSON: {result.json_path}")
        document = _save(path.name, result)
        print(f"  STATUS: {document.status}")
        for doubt in document.doubts:
            print(f"    {doubt.field or 'document':11} {doubt.reason}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
