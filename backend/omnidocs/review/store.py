"""Storage for documents and for what people decided about them. One SQLite file, `omnidocs.db`.

What the machine read and what a person decided are kept apart. Reading a file again replaces
only the machine's part. A decision is never changed or deleted: a newer one is added after it.

See what is waiting for a person:  uv run python -m omnidocs.review.store
"""

import datetime as dt
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, TypeAdapter
from sqlalchemy import JSON, ForeignKey, create_engine, event, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship

from omnidocs.pipeline.intake import DATA_DIR
from omnidocs.pipeline.record import FieldValue, LineItem, Record
from omnidocs.pipeline.validation import Validation, validate
from omnidocs.review.doubts import Doubt, find_doubts, is_spot_check

DATABASE = "omnidocs.db"

# passed: nothing was in doubt; to review: waiting for a person; approved: a person has agreed
Status = Literal["passed", "to review", "approved"]
Action = Literal["value", "absent", "undo"]

type _Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ItemInput(BaseModel):
    """One item as a person enters it. An empty cell means that the page does not show it."""

    model_config = ConfigDict(extra="forbid")

    description: _Text | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None


_TEXTS = ("vendor", "address", "invoice_number", "currency")
_TYPES: dict[str, TypeAdapter] = {
    name: TypeAdapter(
        list[ItemInput]
        if name == "items"
        else dt.date
        if name == "date"
        else _Text
        if name in _TEXTS
        else Decimal
    )
    for name in Record.model_fields
}


class NotPossible(Exception):
    """The request does not fit the document. The message is meant for the person."""


@dataclass(frozen=True)
class Decision:
    """What a person said about one field."""

    field: str
    action: Action
    value: Any  # as JSON; None unless the action is "value"
    machine: Any  # what the machine had at that moment
    at: dt.datetime


@dataclass(frozen=True)
class Document:
    id: str  # the hash of the file, so the same file is always the same document
    name: str
    status: Status
    spot_check: bool
    read_by: str
    warnings: tuple[str, ...]
    machine: Record  # as the machine read it
    record: Record  # with the decisions applied; for an approved document, as it was approved
    validation: Validation  # of `record`
    decisions: dict[str, Decision]  # the ones that count now, by field
    doubts: tuple[Doubt, ...]  # what is still open


# --- the tables -------------------------------------------------------------------------------


class _Base(DeclarativeBase):
    type_annotation_map: ClassVar = {dict[str, Any]: JSON, list[str]: JSON}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(tzinfo=None)  # SQLite has no time zones, so always UTC


class _DocumentRow(_Base):
    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    status: Mapped[str] = mapped_column(index=True)
    read_by: Mapped[str]
    warnings: Mapped[list[str]]
    machine: Mapped[dict[str, Any]]
    approved: Mapped[dict[str, Any] | None]  # the final record; reading the file again keeps it
    added_at: Mapped[dt.datetime] = mapped_column(default=_now)
    read_at: Mapped[dt.datetime] = mapped_column(default=_now)
    approved_at: Mapped[dt.datetime | None]
    decisions: Mapped[list["_DecisionRow"]] = relationship(order_by="_DecisionRow.id")


class _DecisionRow(_Base):
    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    field: Mapped[str]
    action: Mapped[str]
    value: Mapped[Any] = mapped_column(JSON, nullable=True)
    machine: Mapped[Any] = mapped_column(JSON, nullable=True)
    at: Mapped[dt.datetime] = mapped_column(default=_now)


# --- the store --------------------------------------------------------------------------------


class Store:
    def __init__(self, path: Path = DATA_DIR / DATABASE):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._engine = create_engine(f"sqlite:///{path}")
        event.listen(self._engine, "connect", _set_up)
        _Base.metadata.create_all(self._engine)

    def close(self) -> None:
        self._engine.dispose()

    def add(
        self, document_id: str, name: str, record: Record, read_by: str = "", warnings: tuple[str, ...] = ()
    ) -> Document:
        """Save what the machine read. For a known file this replaces only the machine's part."""
        with self._session() as session:
            row = session.get(_DocumentRow, document_id)
            if row is None:
                row = _DocumentRow(id=document_id, name=name, status="passed")
                session.add(row)
            row.machine = record.model_dump(mode="json")
            row.read_by, row.warnings, row.read_at = read_by, list(warnings), _now()
            if row.status != "approved":
                _set_status(row)
            session.flush()
            return _document(row)

    def get(self, document_id: str) -> Document:
        with self._session() as session:
            return _document(_find(session, document_id))

    def documents(self, status: Status | None = None) -> list[Document]:
        """Oldest first, so that nothing waits forever."""
        query = select(_DocumentRow).order_by(_DocumentRow.added_at, _DocumentRow.id)
        if status:
            query = query.where(_DocumentRow.status == status)
        with self._session() as session:
            return [_document(row) for row in session.scalars(query)]

    def history(self, document_id: str) -> list[Decision]:
        """Every decision ever made, also those that were replaced later."""
        with self._session() as session:
            return [_decision(row) for row in _find(session, document_id).decisions]

    def correct(self, document_id: str, field: str, value: Any) -> Document:
        """The person gives the value. `items` takes the whole list of items."""
        kind = _kind(field)
        clean = kind.dump_python(kind.validate_python(value), mode="json")  # ValueError if it does not fit
        return self._decide(document_id, field, "value", clean)

    def accept(self, document_id: str, field: str) -> Document:
        """The person agrees with the machine. The value is saved, so it stays if the machine changes."""
        _kind(field)
        machine = self.get(document_id).machine
        found = getattr(machine, field)
        if field == "items":
            if any(d.field == "items" for d in find_doubts(machine, validate(machine))):
                raise NotPossible("Some items are not clear, so they have to be corrected first.")
            return self.correct(document_id, field, _plain_items(found))
        if found.value is None:
            raise NotPossible(f"There is no single value for {field} to accept.")
        return self.correct(document_id, field, found.value)

    def mark_absent(self, document_id: str, field: str) -> Document:
        """The person says that the page does not show this field."""
        _kind(field)
        return self._decide(document_id, field, "absent", None)

    def undo(self, document_id: str, field: str) -> Document:
        """Go back to what the machine read."""
        _kind(field)
        return self._decide(document_id, field, "undo", None)

    def approve(self, document_id: str) -> Document:
        """The person is done. Every doubtful field needs a decision, but the sums may still disagree:
        the paper itself can be wrong."""
        with self._session() as session:
            row = _find(session, document_id)
            if row.status == "approved":
                return _document(row)
            document = _document(row)
            if open_fields := [d.field for d in document.doubts if d.field]:
                raise NotPossible(f"Still to decide: {', '.join(open_fields)}.")
            row.status, row.approved_at = "approved", _now()
            row.approved = document.record.model_dump(mode="json")
            session.flush()
            return _document(row)

    def reopen(self, document_id: str) -> Document:
        """Back to the review list, for example after a mistake. The decisions are kept."""
        with self._session() as session:
            row = _find(session, document_id)
            row.status, row.approved, row.approved_at = "to review", None, None
            session.flush()
            return _document(row)

    def _decide(self, document_id: str, field: str, action: Action, value: Any) -> Document:
        with self._session() as session:
            row = _find(session, document_id)
            if row.status == "approved":
                raise NotPossible("This document is approved. Reopen it first.")
            row.decisions.append(
                _DecisionRow(field=field, action=action, value=value, machine=row.machine[field])
            )
            row.status = "to review"  # until the person approves it
            session.flush()
            return _document(row)

    @contextmanager
    def _session(self) -> Iterator[Session]:
        with Session(self._engine) as session, session.begin():  # all of it is saved, or none
            yield session


def _set_up(connection, _) -> None:
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")  # the screen can read while a file is saved


def _find(session: Session, document_id: str) -> _DocumentRow:
    if row := session.get(_DocumentRow, document_id):
        return row
    raise NotPossible(f"There is no document {document_id}.")


def _kind(field: str) -> TypeAdapter:
    if field not in _TYPES:
        raise NotPossible(f"There is no field called {field}.")
    return _TYPES[field]


# --- from a row to a document -----------------------------------------------------------------


def _set_status(row: _DocumentRow) -> None:
    doubtful = _document(row).doubts or is_spot_check(row.id) or row.decisions
    row.status = "to review" if doubtful else "passed"


def _document(row: _DocumentRow) -> Document:
    machine = Record.model_validate(row.machine)
    latest = {decision.field: _decision(decision) for decision in row.decisions}
    decisions = {field: d for field, d in latest.items() if d.action != "undo"}
    if row.approved:
        record = Record.model_validate(row.approved)
    else:
        record = machine.model_copy(update={field: _apply(d) for field, d in decisions.items()})
    validation = validate(record)
    return Document(
        id=row.id,
        name=row.name,
        status=row.status,
        spot_check=is_spot_check(row.id),
        read_by=row.read_by,
        warnings=tuple(row.warnings),
        machine=machine,
        record=record,
        validation=validation,
        decisions=decisions,
        doubts=() if row.approved else find_doubts(record, validation, decisions),
    )


def _decision(row: _DecisionRow) -> Decision:
    return Decision(row.field, row.action, row.value, row.machine, row.at)


def _apply(decision: Decision) -> FieldValue | tuple[LineItem, ...]:
    """The person's value has no place on the page. That stays with the machine's record."""
    if decision.field == "items":
        rows = _TYPES["items"].validate_python(decision.value or [])
        return tuple(
            LineItem(**{name: {"value": value} for name, value in row if value is not None}) for row in rows
        )
    kind = Record.model_fields[decision.field].annotation
    return kind() if decision.action == "absent" else kind.model_validate({"value": decision.value})


def _plain_items(items: tuple[LineItem, ...]) -> list[dict[str, Any]]:
    return [{name: getattr(item, name).value for name in LineItem.model_fields} for item in items]


def main() -> int:
    store = Store()
    documents = store.documents()
    waiting = [d for d in documents if d.status == "to review"]
    for document in waiting:
        print(f"{document.name}  ({document.id[:8]})")
        for doubt in document.doubts:
            print(f"  {doubt.field or 'document':15} {doubt.reason}")
        if document.spot_check:
            print("  document        picked for a spot check")
    done = {status: sum(d.status == status for d in documents) for status in ("passed", "approved")}
    print(f"\n{len(waiting)} to review, {done['passed']} passed, {done['approved']} approved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
