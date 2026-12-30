"""Account admin. There is no public sign-up; editors are created here.

    python -m app.cli create-user <username>
    python -m app.cli set-password <username>

The password is read from a prompt, or from BYGEN_PASSWORD for scripted use.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from .auth import AuthError, create_user, set_password
from .config import load_settings
from .db import Base, make_engine, make_sessionmaker


def _read_password() -> str:
    env = os.environ.get("BYGEN_PASSWORD")
    if env is not None:
        return env
    first = getpass.getpass("Adgangskode: ")
    if first != getpass.getpass("Gentag adgangskode: "):
        raise AuthError("Adgangskoderne er ikke ens.")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create-user", "set-password"):
        sub.add_parser(name).add_argument("username")
    args = parser.parse_args(argv)

    engine = make_engine(load_settings().database_url)
    Base.metadata.create_all(engine)
    try:
        with make_sessionmaker(engine)() as db:
            password = _read_password()
            if args.command == "create-user":
                user = create_user(db, args.username, password)
                print(f"Oprettede {user.username}.")
            else:
                set_password(db, args.username, password)
                print(f"Ny adgangskode sat for {args.username}; eksisterende sessioner er logget ud.")
    except AuthError as exc:
        print(f"Fejl: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
