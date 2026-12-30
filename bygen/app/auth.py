"""Accounts and login sessions. Stdlib crypto only (scrypt, secrets, hmac); no external calls."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AuthSession, User

SESSION_TTL = timedelta(days=7)
PASSWORD_MIN = 12
_USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,64}$")

# scrypt cost: ~16 MiB memory per hash (128 * n * r bytes).
_N, _R, _P = 2**14, 8, 1
_DKLEN = 32


class AuthError(ValueError):
    pass


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, digest_b64 = encoded.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
        actual = hashlib.scrypt(
            password.encode(), salt=salt, n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Verified against when the username is unknown, so a miss costs as much as a hit.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def normalize_username(username: str) -> str:
    return username.strip().lower()


def create_user(db: Session, username: str, password: str) -> User:
    username = normalize_username(username)
    if not _USERNAME_RE.fullmatch(username):
        raise AuthError("Brugernavn: 3-64 tegn, kun a-z, 0-9, punktum, bindestreg og underscore.")
    if len(password) < PASSWORD_MIN:
        raise AuthError(f"Adgangskoden skal være mindst {PASSWORD_MIN} tegn.")
    user = User(username=username, password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AuthError(f"Brugeren {username!r} findes allerede.") from exc
    return user


def set_password(db: Session, username: str, password: str) -> None:
    user = db.scalars(select(User).where(User.username == normalize_username(username))).first()
    if user is None:
        raise AuthError(f"Brugeren {username!r} findes ikke.")
    if len(password) < PASSWORD_MIN:
        raise AuthError(f"Adgangskoden skal være mindst {PASSWORD_MIN} tegn.")
    user.password_hash = hash_password(password)
    # A password change logs the user out everywhere.
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
    db.commit()


def authenticate(db: Session, username: str, password: str) -> User | None:
    user = db.scalars(select(User).where(User.username == normalize_username(username))).first()
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    return user if verify_password(password, user.password_hash) else None


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    # SQLite drops tzinfo on read; values are always written in UTC.
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Viewer:
    user_id: int
    username: str
    csrf_token: str


def start_session(db: Session, user: User) -> str:
    """Create a session and return the raw cookie token (never stored)."""
    db.execute(delete(AuthSession).where(AuthSession.expires_at < _now()))
    token = secrets.token_urlsafe(32)
    db.add(AuthSession(
        token_hash=_token_hash(token),
        csrf_token=secrets.token_urlsafe(32),
        user_id=user.id,
        expires_at=_now() + SESSION_TTL,
    ))
    db.commit()
    return token


def load_viewer(db: Session, token: str | None) -> Viewer | None:
    if not token:
        return None
    row = db.scalars(select(AuthSession).where(AuthSession.token_hash == _token_hash(token))).first()
    if row is None or _aware(row.expires_at) <= _now():
        return None
    return Viewer(user_id=row.user_id, username=row.user.username, csrf_token=row.csrf_token)


def end_session(db: Session, token: str | None) -> None:
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == _token_hash(token)))
        db.commit()


def csrf_ok(viewer: Viewer, submitted: str | None) -> bool:
    return bool(submitted) and hmac.compare_digest(viewer.csrf_token, submitted or "")


def safe_next(target: str | None) -> str:
    """Only allow local absolute paths as post-login redirects."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return "/"
