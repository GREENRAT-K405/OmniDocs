"""Export: the finished documents as files that other tools can open.

- `documents.csv`: one row per document
- `items.csv`: one row per item, kept apart so that a total is never repeated and added up twice
- `records.json`: everything, with the place each value came from and what a person changed

Finished means approved by a person, or passed because nothing was in doubt.

Write them to data/exports/:  uv run python -m omnidocs.review.export
"""

import argparse
import csv
import datetime as dt
import io
import json
import sys
import zipfile
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from typing import Any

from omnidocs.pipeline.intake import DATA_DIR
from omnidocs.pipeline.record import FieldValue, LineItem, Record
from omnidocs.review.store import DATABASE, Decision, Document, NotPossible, Store

_FIELDS = [name for name in Record.model_fields if name != "items"]
_ITEM_FIELDS = list(LineItem.model_fields)
# A spreadsheet runs a cell that starts with one of these as a formula. The wide ones are used in
# East Asian text, and some spreadsheets treat them the same way.
_FORMULA = ("=", "+", "-", "@", "＝", "＋", "－", "＠")


def export(documents: Iterable[Document]) -> dict[str, bytes]:
    """The three files, by name. Documents that still wait for a person are left out."""
    finished = [d for d in documents if d.status != "to review"]
    if not finished:
        raise NotPossible("There is nothing to export yet. Approve a document first.")
    return {
        "documents.csv": _documents_csv(finished),
        "items.csv": _items_csv(finished),
        "records.json": _records_json(finished),
    }


def as_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def plain(value: Any) -> str | None:
    """As text: 1000 and never 1E+3, 45.00 and never 45.0."""
    return None if value is None else f"{value:f}" if isinstance(value, Decimal) else str(value)


# --- for spreadsheets -------------------------------------------------------------------------


def _documents_csv(documents: list[Document]) -> bytes:
    # `document` is the same in both files. A file name is not enough: two files can share one.
    rows = [
        [d.name, d.status, *(getattr(d.record, name).value for name in _FIELDS), d.validation.verdict, d.id]
        for d in documents
    ]
    return _csv(["file", "status", *_FIELDS, "sums", "document"], rows)


def _items_csv(documents: list[Document]) -> bytes:
    rows = [
        [
            d.name,
            d.record.invoice_number.value,
            d.record.currency.value,
            number,
            *(getattr(item, name).value for name in _ITEM_FIELDS),
            d.id,
        ]
        for d in documents
        for number, item in enumerate(d.record.items, 1)
    ]
    return _csv(["file", "invoice_number", "currency", "item", *_ITEM_FIELDS, "document"], rows)


def _csv(header: list[str], rows: list[list[Any]]) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(header)
    writer.writerows([_cell(value) for value in row] for row in rows)
    return text.getvalue().encode("utf-8-sig")  # without this mark, Excel garbles ₹ and é


def _cell(value: Any) -> str:
    text = plain(value) or ""
    # Only text can hide a formula. A number such as -0.04 has to stay a number.
    if isinstance(value, str) and text.lstrip().startswith(_FORMULA):
        return f"'{text}"
    return text


# --- for other programs -----------------------------------------------------------------------


def _records_json(documents: list[Document]) -> bytes:
    records = [_record(document) for document in documents]
    return json.dumps(records, ensure_ascii=False, indent=2).encode()


def _record(document: Document) -> dict[str, Any]:
    record, decisions = document.record, document.decisions
    items: dict[str, Any] = {"by": "machine", "rows": [_item(item) for item in record.items]}
    if decision := decisions.get("items"):
        before = [LineItem.model_validate(item) for item in decision.machine]
        items |= {"by": "person", "machine": [_item(item) for item in before]}
    return {
        "document": document.id,
        "file": document.name,
        "status": document.status,
        "sums": document.validation.verdict,
        "read_by": document.read_by,
        "fields": {name: _field(getattr(record, name), decisions.get(name), name) for name in _FIELDS},
        "items": items,
    }


def _field(field: FieldValue, decision: Decision | None, name: str) -> dict[str, Any]:
    if decision is None:
        return {"by": "machine"} | _value(field)
    # What the machine had when the person decided, even if the file was read again since
    before = Record.model_fields[name].annotation.model_validate(decision.machine)
    return {"by": "person", "value": plain(field.value), "machine": _value(before)}


def _item(item: LineItem) -> dict[str, Any]:
    return {name: _value(getattr(item, name)) for name in _ITEM_FIELDS}


def _value(field: FieldValue) -> dict[str, Any]:
    source = field.source
    place = {"page": source.page, "box": source.box, "text": source.text} if source else None
    return {"value": plain(field.value), "place": place}


def main() -> int:
    parser = argparse.ArgumentParser(description="Export the finished documents as CSV and JSON.")
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="another data folder")
    args = parser.parse_args()
    store = Store(args.data / DATABASE)
    documents = store.documents()
    store.close()
    waiting = sum(d.status == "to review" for d in documents)
    try:
        files = export(documents)
    except NotPossible as e:
        print(f"{e} ({waiting} waiting for review)")
        return 1
    folder = args.data / "exports" / f"{dt.datetime.now():%Y-%m-%d_%H-%M-%S}"
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)
    print(f"Exported {len(documents) - waiting}, left out {waiting} waiting for review: {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
