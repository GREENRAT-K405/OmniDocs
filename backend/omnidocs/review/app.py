"""The review screen: a small web server for this computer only, and the page in `page/`.

Start it:  uv run python -m omnidocs.review.app
"""

import argparse
import datetime as dt
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from omnidocs.pipeline.intake import DATA_DIR
from omnidocs.pipeline.parsing import parse_amount
from omnidocs.pipeline.record import FieldValue, LineItem, Record
from omnidocs.pipeline.validation import validate
from omnidocs.review.doubts import find_doubts
from omnidocs.review.export import as_zip, export, plain
from omnidocs.review.store import DATABASE, Document, NotPossible, Status, Store

PORT = 8000
_PAGE = Path(__file__).parent / "page"
_AMOUNTS = {"subtotal", "discount", "service", "tax", "rounding", "total", "paid", "change"}
_ITEM_AMOUNTS = {"quantity", "unit_price", "amount"}


class DecisionInput(BaseModel):
    field: str
    action: Literal["value", "accept", "absent", "undo"]
    value: Any = None


def create_app(data: Path = DATA_DIR) -> FastAPI:
    app = FastAPI(title="OmniDocs review")
    store = Store(data / DATABASE)

    # There is no login, so nothing outside this computer may use it, not even through a web page
    # that is open in the same browser.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def same_page_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Not allowed from another page."}, 403)
        response = await call_next(request)
        # Text from documents is only ever shown as text, and this stops scripts even if that fails
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(NotPossible)
    async def not_possible(_: Request, error: NotPossible):
        return JSONResponse({"detail": str(error)}, 409)

    @app.get("/api/documents")
    def documents(status: Status | None = None) -> dict[str, Any]:
        everything = store.documents()
        counts = {s: sum(d.status == s for d in everything) for s in ("to review", "passed", "approved")}
        return {
            "counts": counts,
            "documents": [_summary(d) for d in everything if status in (None, d.status)],
        }

    @app.get("/api/documents/{document_id}")
    def document(document_id: str) -> dict[str, Any]:
        return _details(store.get(document_id), data)

    @app.get("/api/documents/{document_id}/pages/{number}")
    def page_image(document_id: str, number: int) -> FileResponse:
        folder = data / "files" / store.get(document_id).id  # only names that are in the database
        path = folder / f"page_{number}.png"
        if not path.is_file():
            raise NotPossible("The image of this page is gone. Read the file again.")
        return FileResponse(path)

    @app.post("/api/documents/{document_id}/decisions")
    def decide(document_id: str, decision: DecisionInput) -> dict[str, Any]:
        if decision.action == "value":
            try:
                value = _typed(decision.field, decision.value)
                result = store.correct(document_id, decision.field, value)
            except ValidationError as e:
                raise NotPossible(_explain(decision.field)) from e
        else:
            act = {"accept": store.accept, "absent": store.mark_absent, "undo": store.undo}
            result = act[decision.action](document_id, decision.field)
        return _details(result, data)

    @app.post("/api/documents/{document_id}/approve")
    def approve(document_id: str) -> dict[str, Any]:
        return _details(store.approve(document_id), data)

    @app.post("/api/documents/{document_id}/reopen")
    def reopen(document_id: str) -> dict[str, Any]:
        return _details(store.reopen(document_id), data)

    @app.get("/api/export")
    def export_files() -> Response:
        name = f"omnidocs-{dt.datetime.now():%Y-%m-%d_%H-%M}.zip"
        headers = {"Content-Disposition": f'attachment; filename="{name}"'}
        return Response(as_zip(export(store.documents())), media_type="application/zip", headers=headers)

    app.mount("/", StaticFiles(directory=_PAGE, html=True))
    return app


# --- what a person typed ----------------------------------------------------------------------


def _typed(field: str, value: Any) -> Any:
    if field in _AMOUNTS:
        return _amount(value)
    if field == "currency" and isinstance(value, str):
        return value.strip().upper()
    if field == "items" and isinstance(value, list):
        return [_item(row) for row in value]
    return value


def _item(row: Any) -> Any:
    if not isinstance(row, dict):
        return row
    filled = {name: cell for name, cell in row.items() if cell is not None and str(cell).strip()}
    return {name: _amount(cell) if name in _ITEM_AMOUNTS else cell for name, cell in filled.items()}


def _amount(value: Any) -> Decimal:
    """A lone dot is always the decimal point. Also takes `1,23,456.50` or `₹ 120` if it is clear."""
    text = str(value).strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", text):
        return Decimal(text)
    options = parse_amount(text, None, None).options
    if len(options) == 1:
        return options[0]
    if options:
        raise NotPossible(f"{text} can be read in two ways. Write it like 1234.50.")
    raise NotPossible(f"{text or 'Nothing'} is not an amount. Write it like 1234.50.")


def _explain(field: str) -> str:
    if field == "date":
        return "This is not a date."
    if field == "items":
        return "The items could not be saved. Check that every row is filled in properly."
    return "This cannot be empty. If the page does not show it, choose Not on page."


# --- what the page needs ----------------------------------------------------------------------


def _summary(document: Document) -> dict[str, Any]:
    vendor, total = document.record.vendor, document.record.total
    reasons = [f"{_label(d.field)}: {d.reason}" if d.field else d.reason for d in document.doubts]
    if document.spot_check and not reasons and document.status == "to review":
        reasons = ["spot check: nothing looks wrong"]
    return {
        "id": document.id,
        "name": document.name,
        "status": document.status,
        "vendor": vendor.value,
        "total": plain(total.value),
        "currency": document.record.currency.value,
        "reasons": reasons,
    }


def _details(document: Document, data: Path) -> dict[str, Any]:
    folder = data / "files" / document.id
    # The order comes from what the machine doubted, so fields do not jump about while deciding
    doubted = {d.field for d in find_doubts(document.machine, validate(document.machine))}
    names = sorted((n for n in Record.model_fields if n != "items"), key=lambda n: n not in doubted)
    open_doubts = {d.field: d.reason for d in document.doubts if d.field}
    items = document.decisions.get("items")
    return _summary(document) | {
        "spot_check": document.spot_check,
        "warnings": document.warnings,
        "pages": sorted(int(p.stem[5:]) for p in folder.glob("page_*.png") if p.stem[5:].isdigit()),
        "fields": [
            _field(name, document) | {"doubt": open_doubts.get(name), "doubted": name in doubted}
            for name in names
        ],
        "items": {
            "rows": _rows(document),
            "decision": items.action if items else None,
            "doubt": open_doubts.get("items"),
        },
        "sums": [
            {"status": check.status, "detail": check.detail}
            for check in document.validation.checks
            if check.status != "not checked"
        ],
        "verdict": document.validation.verdict,
        "can_approve": not open_doubts and document.status != "approved",
    }


def _field(name: str, document: Document) -> dict[str, Any]:
    decision = document.decisions.get(name)
    machine: FieldValue = getattr(document.machine, name)
    kind = "amount" if name in _AMOUNTS else "date" if name == "date" else "text"
    return {
        "name": name,
        "label": _label(name),
        "kind": kind,
        "value": plain(getattr(document.record, name).value),
        "machine": _cell(machine),
        "decision": decision.action if decision else None,
    }


def _rows(document: Document) -> list[dict[str, Any]]:
    items, machine = document.record.items, document.machine.items
    rows = [{name: _cell(getattr(item, name)) for name in LineItem.model_fields} for item in items]
    if "items" in document.decisions and len(items) == len(machine):
        # A person's values have no place on the page, but the machine's rows still show where to look
        for row, item in zip(rows, machine, strict=True):
            for name, cell in row.items():
                cell["place"] = _cell(getattr(item, name))["place"]
    return rows


def _cell(field: FieldValue) -> dict[str, Any]:
    source = field.source
    return {
        "value": plain(field.value),
        "options": [plain(option) for option in field.options],
        "status": field.status,
        "place": {"page": source.page, "box": source.box, "text": source.text} if source else None,
    }


def _label(name: str) -> str:
    return name.replace("_", " ")


def main() -> None:
    parser = argparse.ArgumentParser(description="Review documents in the browser.")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--data", type=Path, default=DATA_DIR, help="another data folder")
    args = parser.parse_args()
    print(f"Open http://localhost:{args.port}  (Ctrl+C stops it)")
    uvicorn.run(create_app(args.data), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
