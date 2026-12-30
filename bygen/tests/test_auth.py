from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import cli
from app.auth import AuthError, create_user, hash_password, safe_next, set_password, verify_password
from app.db import make_engine, make_sessionmaker
from app.main import SESSION_COOKIE

from .conftest import PASSWORD, Editor


def test_password_hash_roundtrip() -> None:
    encoded = hash_password(PASSWORD)
    assert encoded.startswith("scrypt$")
    assert verify_password(PASSWORD, encoded)
    assert not verify_password(PASSWORD + "x", encoded)
    assert hash_password(PASSWORD) != encoded  # salted


@pytest.mark.parametrize("bad", ["", "scrypt$x", "bcrypt$1$2$3$a$b", "scrypt$16384$8$1$!!$!!"])
def test_malformed_hash_is_rejected(bad: str) -> None:
    assert not verify_password(PASSWORD, bad)


@pytest.mark.parametrize(
    ("target", "expected"),
    [("/pages/x", "/pages/x"), (None, "/"), ("", "/"), ("//evil.com", "/"),
     ("/\\evil.com", "/"), ("https://evil.com", "/"), ("pages", "/")],
)
def test_safe_next(target: str | None, expected: str) -> None:
    assert safe_next(target) == expected


def test_create_user_validation(client: TestClient, db_url: str) -> None:
    with make_sessionmaker(make_engine(db_url))() as db:
        with pytest.raises(AuthError):
            create_user(db, "ok_name", "short")
        with pytest.raises(AuthError):
            create_user(db, "x", PASSWORD)
        create_user(db, "Anna", PASSWORD)
        with pytest.raises(AuthError):
            create_user(db, "anna", PASSWORD)  # usernames are case-insensitive


def test_anonymous_can_read_but_not_edit(client: TestClient, editor: Editor) -> None:
    editor.post("/pages", data={"title": "Torvet", "body_md": "hej"})
    client.cookies.clear()

    page = client.get("/pages/torvet")
    assert page.status_code == 200
    assert "/pages/torvet/edit" not in page.text
    assert "/delete" not in page.text
    assert "Log ind" in client.get("/").text

    r = client.get("/pages/new", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/login?next=/pages/new"

    for url in ("/pages", "/pages/torvet", "/pages/torvet/delete"):
        r = client.post(url, data={"title": "hacked", "csrf_token": editor.csrf},
                        follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"].startswith("/login")
    assert "hacked" not in client.get("/pages/torvet").text


def test_login_failures(client: TestClient, user: str) -> None:
    for username, password in ((user, "forkert-adgangskode"), ("ingen", PASSWORD)):
        r = client.post("/login", data={"username": username, "password": password},
                        follow_redirects=False)
        assert r.status_code == 401
        assert "Forkert brugernavn eller adgangskode" in r.text
        assert SESSION_COOKIE not in r.cookies


def test_login_redirects_to_safe_next(client: TestClient, user: str) -> None:
    r = client.post("/login", data={"username": user.upper(), "password": PASSWORD,
                                    "next": "/pages/new"}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/pages/new"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie

    client.cookies.clear()
    r = client.post("/login", data={"username": user, "password": PASSWORD,
                                    "next": "//evil.com"}, follow_redirects=False)
    assert r.headers["location"] == "/"


def test_logged_in_pages_are_not_cached(editor: Editor) -> None:
    assert editor.get("/").headers["cache-control"] == "no-store"


def test_csrf_required(editor: Editor) -> None:
    for token in ("", "wrong"):
        r = editor.client.post("/pages", data={"title": "x", "csrf_token": token})
        assert r.status_code == 403
    assert editor.get("/pages/x").status_code == 404


def test_logout_kills_session_server_side(editor: Editor) -> None:
    token = editor.client.cookies[SESSION_COOKIE]
    r = editor.post("/logout", follow_redirects=False)
    assert r.status_code == 303

    editor.client.cookies.set(SESSION_COOKIE, token)  # replay the old cookie
    r = editor.get("/pages/new", follow_redirects=False)
    assert r.status_code == 303


def test_set_password_ends_sessions(editor: Editor, db_url: str, user: str) -> None:
    with make_sessionmaker(make_engine(db_url))() as db:
        set_password(db, user, "et-helt-nyt-kodeord")
    assert editor.get("/pages/new", follow_redirects=False).status_code == 303


def test_cli_create_user(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BYGEN_DATABASE_URL", db_url)
    monkeypatch.setenv("BYGEN_PASSWORD", PASSWORD)
    assert cli.main(["create-user", "cli_user"]) == 0
    assert cli.main(["create-user", "cli_user"]) == 1  # duplicate
    assert cli.main(["set-password", "cli_user"]) == 0
    assert cli.main(["set-password", "nobody"]) == 1

    monkeypatch.setenv("BYGEN_PASSWORD", "short")
    assert cli.main(["create-user", "other"]) == 1
