from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import create_user
from app.config import Settings
from app.db import make_engine, make_sessionmaker
from app.main import create_app

PASSWORD = "korrekt-hest-batteri"
_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


class Editor:
    """A TestClient logged in as an editor, that adds the CSRF token to its form posts."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.csrf = csrf_from(client.get("/pages/new").text)

    def post(self, url: str, data: dict[str, str] | None = None, **kw: object):  # type: ignore[no-untyped-def]
        return self.client.post(url, data={**(data or {}), "csrf_token": self.csrf}, **kw)

    def get(self, url: str, **kw: object):  # type: ignore[no-untyped-def]
        return self.client.get(url, **kw)


def csrf_from(html: str) -> str:
    match = _CSRF_RE.search(html)
    assert match, "no CSRF token in page"
    return match.group(1)


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'test.db'}"


@pytest.fixture()
def client(db_url: str) -> Iterator[TestClient]:
    # Cookies are Secure in production; TestClient talks plain http, so turn that off here.
    settings = Settings(database_url=db_url, site_title="Test", cookie_secure=False)
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture()
def user(client: TestClient, db_url: str) -> str:
    with make_sessionmaker(make_engine(db_url))() as db:
        create_user(db, "redaktor", PASSWORD)
    return "redaktor"


@pytest.fixture()
def editor(client: TestClient, user: str) -> Editor:
    r = client.post("/login", data={"username": user, "password": PASSWORD},
                    follow_redirects=False)
    assert r.status_code == 303
    return Editor(client)
