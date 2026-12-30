import pytest
from fastapi.testclient import TestClient
from test_store import FILE, UNCLEAR_TAX, record

from omnidocs.pipeline.record import Amount, LineItem, Source, Text
from omnidocs.review.app import create_app
from omnidocs.review.store import DATABASE, Store

PATH = f"/api/documents/{FILE}"


@pytest.fixture
def add(tmp_path):
    store = Store(tmp_path / DATABASE)
    yield lambda **changes: store.add(FILE, "a.jpg", record(**changes))
    store.close()


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(tmp_path), base_url="http://localhost")


def decide(client, field, action="value", value=None):
    return client.post(f"{PATH}/decisions", json={"field": field, "action": action, "value": value})


def field(answer, name):
    return next(f for f in answer.json()["fields"] if f["name"] == name)


def test_the_list_counts_every_status_and_gives_the_reasons(add, client):
    add(tax=UNCLEAR_TAX)
    answer = client.get("/api/documents", params={"status": "to review"}).json()
    assert answer["counts"] == {"to review": 1, "passed": 0, "approved": 0}
    assert answer["documents"][0]["total"] == "47.70"
    assert any(r.startswith("tax: more than one") for r in answer["documents"][0]["reasons"])
    assert client.get("/api/documents", params={"status": "passed"}).json()["documents"] == []


def test_doubtful_fields_come_first_and_stay_there_once_decided(add, client):
    add(tax=UNCLEAR_TAX)
    before = client.get(PATH)
    assert before.json()["fields"][0]["name"] == "tax"
    assert field(before, "tax")["machine"]["options"] == ["5.40", "2.70"]
    after = decide(client, "tax", value="2.70")
    assert after.json()["fields"][0]["name"] == "tax"
    assert (field(after, "tax")["value"], field(after, "tax")["doubt"]) == ("2.70", None)
    assert after.json()["verdict"] == "passed"


def test_a_value_shows_its_place_on_the_page(add, client):
    add(vendor=Text(value="Tea & Co", source=Source(page=1, text="TEA & CO", box=(1, 2, 3, 4))))
    place = field(client.get(PATH), "vendor")["machine"]["place"]
    assert place == {"page": 1, "box": [1, 2, 3, 4], "text": "TEA & CO"}


@pytest.mark.parametrize(
    "typed, saved",
    [
        ("1234.5", "1234.5"),
        ("45.000", "45.000"),
        ("1,23,456.50", "123456.50"),
        ("₹ 120", "120"),
        (" -3 ", "-3"),
    ],
)
def test_amounts_can_be_typed_in_the_usual_ways(add, client, typed, saved):
    add()
    assert field(decide(client, "total", value=typed), "total")["value"] == saved


@pytest.mark.parametrize(
    "name, typed, message",
    [
        ("total", "45,000", "two ways"),
        ("total", "abc", "not an amount"),
        ("total", None, "not an amount"),
        ("date", "soon", "not a date"),
        ("vendor", "  ", "cannot be empty"),
        ("items", [{"colour": "red"}], "could not be saved"),
        ("items", [{"amount": "x"}], "not an amount"),
        ("colour", "red", "no field"),
    ],
)
def test_a_value_that_does_not_fit_is_refused_with_a_reason(add, client, name, typed, message):
    add()
    answer = decide(client, name, value=typed)
    assert answer.status_code == 409 and message in answer.json()["detail"]


def test_items_are_saved_together_and_keep_their_place(add, client):
    source = Source(page=1, text="T3a", box=(1, 2, 3, 4))
    add(items=(LineItem(description=Text(options=("T3a",), source=source), amount=Amount(value=45)),))
    assert client.get(PATH).json()["items"]["doubt"]
    items = decide(client, "items", value=[{"description": "Tea", "quantity": "", "amount": "45.00"}]).json()[
        "items"
    ]
    row = items["rows"][0]
    assert (row["description"]["value"], row["quantity"]["value"], items["doubt"]) == ("Tea", None, None)
    assert row["description"]["place"]["box"] == [1, 2, 3, 4]


def test_absent_undo_approve_and_reopen(add, client):
    add(tax=UNCLEAR_TAX)
    assert "tax" in client.post(f"{PATH}/approve").json()["detail"]
    assert field(decide(client, "tax", "absent"), "tax")["decision"] == "absent"
    assert field(decide(client, "tax", "undo"), "tax")["doubt"]
    decide(client, "tax", value="2.70")
    assert client.post(f"{PATH}/approve").json()["status"] == "approved"
    assert decide(client, "total", value="1").status_code == 409
    assert client.post(f"{PATH}/reopen").json()["status"] == "to review"


def test_page_images_come_only_from_known_documents(add, client, tmp_path):
    add()
    for name in (FILE, "b" * 64):
        (tmp_path / "files" / name).mkdir(parents=True)
        (tmp_path / "files" / name / "page_1.png").write_bytes(b"image")
    assert client.get(PATH).json()["pages"] == [1]
    assert client.get(f"{PATH}/pages/1").content == b"image"
    assert client.get(f"{PATH}/pages/2").status_code == 409
    assert client.get(f"/api/documents/{'b' * 64}/pages/1").status_code == 409
    assert client.get(f"/api/documents/..%2f..%2f{FILE}/pages/1").status_code in (404, 409)


def test_other_web_pages_and_other_computers_are_refused(add, client):
    add()
    foreign = client.post(f"{PATH}/approve", headers={"Origin": "http://evil.example"})
    assert foreign.status_code == 403
    assert client.post(f"{PATH}/approve", headers={"Origin": "null"}).status_code == 403
    assert client.get("/api/documents", headers={"Host": "evil.example"}).status_code == 400
    assert client.post(f"{PATH}/approve", headers={"Origin": "http://localhost"}).status_code == 200


def test_the_page_itself_is_served_with_scripts_locked_down(client):
    answer = client.get("/")
    assert "app.js" in answer.text
    assert answer.headers["content-security-policy"].startswith("default-src 'self'")
    assert client.get("/app.js").status_code == client.get("/style.css").status_code == 200
