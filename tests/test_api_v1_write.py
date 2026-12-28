"""Write tokens on `/api/v1`: scan, lend, return — and what stays refused."""

import pytest

from app.services import api_tokens
from tests.conftest import _insert_borrower, _insert_item

ISBN = "9780000000026"
SCAN = "/api/v1/scan"


def _token(db, user, *, can_write):
    raw = api_tokens.create(db, user["id"], "app", household_id=1, can_write=can_write)["token"]
    db.execute("COMMIT")
    return {"Authorization": f"Bearer {raw}"}


@pytest.fixture
def writer(client, editor_user, db):
    client.cookies.clear()
    return _token(db, editor_user, can_write=True)


def test_a_read_token_cannot_scan(client, editor_user, db):
    headers = _token(db, editor_user, can_write=False)
    client.cookies.clear()
    resp = client.post(SCAN, json={"code": ISBN, "mode": "lookup"}, headers=headers)
    assert resp.status_code == 401


def test_a_viewers_write_token_cannot_scan(client, viewer_user, db):
    headers = _token(db, viewer_user, can_write=True)
    client.cookies.clear()
    resp = client.post(SCAN, json={"code": ISBN, "mode": "lookup"}, headers=headers)
    assert resp.status_code == 401


def test_lookup_finds_an_owned_book_without_a_csrf_token(client, db, writer):
    item_id = _insert_item(db, title="Dune", isbn=ISBN)
    db.execute("COMMIT")
    client.cookies.clear()
    body = client.post(SCAN, json={"code": ISBN, "mode": "lookup"}, headers=writer).json()
    assert (body["ok"], body["status"], body["item_id"], body["title"]) == (True, "found", item_id, "Dune")


def test_a_cookie_post_still_needs_its_csrf_token(editor_client):
    editor_client.cookies.delete("csrf_token")
    resp = editor_client.post(SCAN, json={"code": ISBN, "mode": "lookup"})
    assert resp.status_code == 403


def test_a_cross_site_bearer_post_is_refused(client, writer):
    resp = client.post(SCAN, json={"code": ISBN}, headers={**writer, "Origin": "https://evil.example"})
    assert resp.status_code == 403


def test_a_write_token_reaches_nothing_outside_v1(client, writer):
    resp = client.post("/api/scan", data={"isbn": ISBN}, headers=writer, follow_redirects=False)
    assert resp.status_code != 200


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_other_methods_stay_refused(client, writer, method):
    assert client.request(method, SCAN, headers=writer).status_code == 401


def test_an_unknown_mode_is_refused(client, writer):
    resp = client.post(SCAN, json={"code": ISBN, "mode": "inventory"}, headers=writer)
    assert resp.status_code == 422


def test_lend_then_return_by_item_id(client, db, writer):
    item_id = _insert_item(db, title="Dune", isbn=None)
    borrower_id = _insert_borrower(db, name="Sam")
    db.execute("COMMIT")
    client.cookies.clear()
    lent = client.post(f"/api/v1/items/{item_id}/lend", json={"borrower_id": borrower_id}, headers=writer)
    assert lent.json()["status"] == "checked_out"
    again = client.post(f"/api/v1/items/{item_id}/lend", json={"borrower_id": borrower_id}, headers=writer)
    assert again.json()["status"] == "already_checked_out"
    back = client.post(f"/api/v1/items/{item_id}/return", headers=writer)
    assert back.json()["status"] == "returned"


def test_borrowers_are_listed_for_a_writer(client, db, writer):
    _insert_borrower(db, name="Sam")
    db.execute("COMMIT")
    client.cookies.clear()
    body = client.get("/api/v1/borrowers", headers=writer).json()
    assert [b["name"] for b in body["borrowers"]] == ["Sam"]


def test_the_token_route_mints_a_write_token(editor_client):
    made = editor_client.post("/api/tokens", data={"name": "phone", "can_write": "1"}).json()
    assert made["can_write"] is True
    plain = editor_client.post("/api/tokens", data={"name": "dash"}).json()
    assert plain["can_write"] is False


def test_token_info_says_whether_it_may_write(client, editor_user, db):
    write = _token(db, editor_user, can_write=True)
    read = _token(db, editor_user, can_write=False)
    client.cookies.clear()
    assert client.get("/api/v1/token", headers=write).json() == {"can_write": True}
    assert client.get("/api/v1/token", headers=read).json() == {"can_write": False}


def test_an_older_database_gains_the_column_without_taking_a_version_number(tmp_path):
    from app import database

    path = tmp_path / "old.db"
    database.prepare_database(path)
    with database.get_db(path) as db:
        db.execute("ALTER TABLE api_tokens DROP COLUMN can_write")
    database.prepare_database(path)
    with database.get_db(path) as db:
        assert "can_write" in [r["name"] for r in db.execute("PRAGMA table_info(api_tokens)")]
        assert db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == max(
            v for v, _, _ in database.MIGRATIONS)
