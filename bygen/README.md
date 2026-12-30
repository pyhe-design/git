# Bygen

A small CMS for pages. It uses FastAPI, SQLite with SQLAlchemy 2, Bulma and SimpleMDE.

```sh
pip install -r requirements-dev.txt
python -m app.cli create-user anna                # prompts for a password
BYGEN_COOKIE_SECURE=0 uvicorn app.main:create_app --factory --reload   # http://127.0.0.1:8000
pytest -q
```

| Env var               | Default              |                                                              |
|-----------------------|----------------------|--------------------------------------------------------------|
| `BYGEN_DATABASE_URL`  | `sqlite:///bygen.db` |                                                              |
| `BYGEN_SITE_TITLE`    | `Bygen`              |                                                              |
| `BYGEN_COOKIE_SECURE` | `1`                  | Set to `0` for local plain-http dev, or the browser drops the login cookie. |
| `BYGEN_PASSWORD`      | unset                | Used by the CLI instead of the prompt, for scripted setup.   |

## Login

Anyone can read pages. Only a logged-in editor can create, edit or delete them. There is no public sign-up:
editors are created with `python -m app.cli create-user <name>`, and `set-password <name>` resets a password
and logs that user out everywhere.

- **Passwords:** stdlib `hashlib.scrypt` (n=2^14, r=8, p=1) with a per-user salt, and at least 12 characters.
  A login attempt for an unknown username costs as much as one for a real user, so timing does not reveal which names exist.
- **Sessions:** stored server-side in `auth_sessions` and valid for 7 days. The `bygen_session` cookie is a random
  token, and the database keeps only its SHA-256. The cookie is HttpOnly and SameSite=Lax, and Secure unless turned off.
  Logging out deletes the session row, so a copied cookie stops working.
- **CSRF:** every form post made as an editor carries a per-session token. A post with a missing or wrong token gets a 403.
- **Redirects:** `?next=` accepts only local paths, so the login page cannot be used as an open redirect.
- Pages rendered for an editor are sent with `Cache-Control: no-store`.

## Layout

- `app/main.py`: app factory and HTML routes (`/`, `/login`, `/logout`, `/pages/new`, `/pages/{slug}`, `/edit`, `/delete`)
- `app/auth.py`: password hashing, sessions, CSRF and redirect checks. It has no HTTP code.
- `app/cli.py`: `create-user` and `set-password`.
- `app/pages.py`: DB operations and validation. It has no HTTP code.
- `app/rendering.py`: server-side Markdown rendering with `nh3` sanitizing. The SimpleMDE preview is not a security boundary.
- `app/slugs.py`: slugs with æ/ø/å transliteration. A slug stays the same when a page is renamed.
- `app/static/vendor/`: Bulma 1.0.4, SimpleMDE 1.11.2 and Font Awesome 4.7, served locally.

## Privacy

The app makes no external calls. Every asset is served same-origin, and the CSP enforces `default-src 'self'`.
SimpleMDE's own CDN fetches are turned off in `static/js/editor.js`: Font Awesome auto-download and the spell-checker dictionaries.

## Not implemented yet

- **Login rate limiting.** Nothing stops a password-guessing attack. scrypt slows each guess down, but put a rate limit on `POST /login` at the reverse proxy before exposing the app.
- **Roles.** Every user is an editor with full rights.
- **Migrations.** Tables are created with `create_all`. Add Alembic before the schema changes.
- **Time zone.** Times are stored and shown in UTC, so they are not in Danish local time yet.
