import csv
import io
import json
import sys
import zipfile
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from test_store import FILE, UNCLEAR_TAX, record

from omnidocs.pipeline.record import Amount, LineItem, Source, Text
from omnidocs.review import export as module
from omnidocs.review.app import create_app
from omnidocs.review.export import export
from omnidocs.review.store import DATABASE, NotPossible, Store

OTHER = "00000002" + "b" * 56
SOURCE = Source(page=1, text="TEA & CO", box=(1, 2, 3, 4))


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / DATABASE)
    yield store
    store.close()


def rows(files, name):
    return list(csv.DictReader(io.StringIO(files[name].decode("utf-8-sig"), newline="")))


def test_only_finished_documents_are_exported(store):
    store.add(FILE, "a.jpg", record())
    store.add(OTHER, "b.jpg", record(tax=UNCLEAR_TAX))
    assert [r["file"] for r in rows(export(store.documents()), "documents.csv")] == ["a.jpg"]
    store.correct(OTHER, "tax", D("2.70"))
    store.approve(OTHER)
    files = export(store.documents())
    assert [(r["file"], r["status"], r["tax"]) for r in rows(files, "documents.csv")] == [
        ("a.jpg", "passed", "2.70"),
        ("b.jpg", "approved", "2.70"),
    ]
    assert len(json.loads(files["records.json"])) == 2


def test_nothing_finished_is_said_and_not_written(store):
    store.add(FILE, "a.jpg", record(tax=UNCLEAR_TAX))
    with pytest.raises(NotPossible, match="nothing to export"):
        export(store.documents())


def test_items_have_their_own_rows_that_lead_back_to_the_document(store):
    items = tuple(
        LineItem(description=Text(value=n), amount=Amount(value=D(a)))
        for n, a in (("Tea", "20.00"), ("Milk, 1 l", "25.00"))
    )
    store.add(FILE, "a.jpg", record(items=items))
    files = export(store.documents())
    found = rows(files, "items.csv")
    assert [(r["item"], r["description"], r["quantity"], r["amount"]) for r in found] == [
        ("1", "Tea", "", "20.00"),
        ("2", "Milk, 1 l", "", "25.00"),
    ]
    assert {r["document"] for r in found} == {rows(files, "documents.csv")[0]["document"]} == {FILE}


@pytest.mark.parametrize("text", ["=1+1", "+91 0", "-x", "@SUM(1)", " =1+1", "\t=1+1", "＝1+1"])
def test_text_cannot_run_as_a_formula(store, text):
    item = LineItem(description=Text(value=text), amount=Amount(value=D("45.00")))
    store.add(FILE, text, record(vendor=Text(value=text), items=(item,)))
    files = export(store.documents())
    assert rows(files, "documents.csv")[0]["vendor"] == f"'{text}"
    assert rows(files, "documents.csv")[0]["file"] == f"'{text}"
    assert rows(files, "items.csv")[0]["description"] == f"'{text}"
    assert json.loads(files["records.json"])[0]["fields"]["vendor"]["value"] == text  # as it is


def test_numbers_stay_numbers_and_other_scripts_survive(store):
    store.add(FILE, "a.jpg", record(vendor=Text(value="चाय ₹"), rounding=Amount(value=D("-0.04"))))
    store.correct(FILE, "total", D("1E+3"))
    store.approve(FILE)
    row = rows(export(store.documents()), "documents.csv")[0]
    assert (row["vendor"], row["rounding"], row["total"]) == ("चाय ₹", "-0.04", "1000")


def test_json_shows_the_place_and_what_a_person_changed(store):
    store.add(FILE, "a.jpg", record(vendor=Text(value="Tee & Co", source=SOURCE)))
    store.correct(FILE, "vendor", "Tea & Co")
    store.mark_absent(FILE, "tax")
    store.correct(FILE, "items", [{"description": "Green tea", "amount": "45.00"}])
    store.approve(FILE)
    store.add(FILE, "a.jpg", record(vendor=Text(value="Read again")))  # does not rewrite the past
    result = json.loads(export(store.documents())["records.json"])[0]
    place = {"page": 1, "box": [1, 2, 3, 4], "text": "TEA & CO"}
    assert result["fields"]["vendor"] == {
        "by": "person",
        "value": "Tea & Co",
        "machine": {"value": "Tee & Co", "place": place},
    }
    assert (result["fields"]["tax"]["value"], result["fields"]["tax"]["machine"]["value"]) == (None, "2.70")
    assert result["fields"]["total"] == {"by": "machine", "value": "47.70", "place": None}
    assert result["items"]["rows"][0]["description"]["value"] == "Green tea"
    assert result["items"]["machine"][0]["description"]["value"] == "Tea"


def test_the_screen_gives_one_zip(store, tmp_path):
    client = TestClient(create_app(tmp_path), base_url="http://localhost")
    assert client.get("/api/export").status_code == 409
    store.add(FILE, "a.jpg", record())
    answer = client.get("/api/export")
    assert "attachment" in answer.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(answer.content)).namelist()
    assert names == ["documents.csv", "items.csv", "records.json"]


def test_the_command_writes_a_new_folder(store, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["export", "--data", str(tmp_path)])
    assert module.main() == 1
    store.add(FILE, "a.jpg", record())
    assert module.main() == 0
    assert "Exported 1, left out 0" in capsys.readouterr().out
    assert len(list((tmp_path / "exports").glob("*/*"))) == 3
