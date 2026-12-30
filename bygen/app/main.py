"""FastAPI application: HTML routes for viewing pages, and for editors to log in and edit them.

Reading is public. Creating, editing and deleting pages requires a logged-in editor, and
every state-changing form carries a per-session CSRF token.

Run with: uvicorn app.main:create_app --factory
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Cookie, Depends, FastAPI, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from . import auth, pages
from .config import Settings, load_settings
from .db import Base, make_engine, make_sessionmaker, session_scope
from .models import Page
from .rendering import render_markdown

_HERE = Path(__file__).resolve().parent
SESSION_COOKIE = "bygen_session"

# Pages load only same-origin assets; nothing is fetched from third-party CDNs.
_CSP = (
    "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
    "form-action 'self'"
)


class LoginRequired(Exception):
    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    factory = make_sessionmaker(engine)

    app = FastAPI(title=settings.site_title, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
    templates = Jinja2Templates(directory=_HERE / "templates")
    templates.env.globals["site_title"] = settings.site_title

    def get_db() -> Iterator[Session]:
        yield from session_scope(factory)

    Db = Annotated[Session, Depends(get_db)]
    SessionToken = Annotated[str | None, Cookie(alias=SESSION_COOKIE)]

    def get_viewer(db: Db, token: SessionToken = None) -> auth.Viewer | None:
        return auth.load_viewer(db, token)

    MaybeViewer = Annotated[auth.Viewer | None, Depends(get_viewer)]

    def require_editor(request: Request, viewer: MaybeViewer) -> auth.Viewer:
        if viewer is None:
            target = request.url.path if request.method == "GET" else "/"
            raise LoginRequired(target)
        return viewer

    Editor = Annotated[auth.Viewer, Depends(require_editor)]

    def require_csrf(viewer: Editor, csrf_token: Annotated[str, Form()] = "") -> auth.Viewer:
        if not auth.csrf_ok(viewer, csrf_token):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Ugyldig formular. Genindlæs siden.")
        return viewer

    CheckedEditor = Annotated[auth.Viewer, Depends(require_csrf)]

    @app.exception_handler(LoginRequired)
    async def _to_login(_request: Request, exc: LoginRequired) -> RedirectResponse:
        return see_other(f"/login?next={quote(exc.next_path, safe='/')}")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response: Response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", _CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    def render(request: Request, name: str, viewer: auth.Viewer | None,
               context: dict[str, Any] | None = None, status_code: int = 200) -> HTMLResponse:
        ctx = {"viewer": viewer, "csrf_token": viewer.csrf_token if viewer else "", **(context or {})}
        response = templates.TemplateResponse(request, name, ctx, status_code=status_code)
        if viewer is not None:
            # Pages with a CSRF token or editor controls must not be cached or shared.
            response.headers["Cache-Control"] = "no-store"
        return response

    def page_or_404(db: Session, slug: str) -> Page:
        page = pages.get_page(db, slug)
        if page is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Siden findes ikke.")
        return page

    def form(request: Request, viewer: auth.Viewer, *, action: str, title: str, body_md: str,
             error: str | None = None, page: Page | None = None) -> HTMLResponse:
        return render(
            request, "page_form.html", viewer,
            {"action": action, "title": title, "body_md": body_md, "error": error, "page": page},
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT if error else status.HTTP_200_OK,
        )

    def see_other(url: str) -> RedirectResponse:
        return RedirectResponse(url, status_code=status.HTTP_303_SEE_OTHER)

    # --- Login -----------------------------------------------------------------------------

    @app.get("/login", response_model=None)
    def login_form(request: Request, viewer: MaybeViewer, next: str = "/") -> Response:
        if viewer is not None:
            return see_other(auth.safe_next(next))
        return render(request, "login.html", None, {"next": auth.safe_next(next), "error": None})

    @app.post("/login", response_model=None)
    def login(
        request: Request, db: Db,
        username: Annotated[str, Form()], password: Annotated[str, Form()],
        next: Annotated[str, Form()] = "/",
    ) -> Response:
        user = auth.authenticate(db, username, password)
        if user is None:
            return render(
                request, "login.html", None,
                {"next": auth.safe_next(next), "error": "Forkert brugernavn eller adgangskode.",
                 "username": username},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        token = auth.start_session(db, user)
        response = see_other(auth.safe_next(next))
        response.set_cookie(
            SESSION_COOKIE, token, max_age=int(auth.SESSION_TTL.total_seconds()),
            httponly=True, secure=settings.cookie_secure, samesite="lax", path="/",
        )
        return response

    @app.post("/logout")
    def logout(db: Db, _editor: CheckedEditor, token: SessionToken = None) -> RedirectResponse:
        auth.end_session(db, token)
        response = see_other("/")
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    # --- Pages -----------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, db: Db, viewer: MaybeViewer) -> HTMLResponse:
        return render(request, "index.html", viewer, {"pages": pages.list_pages(db)})

    @app.get("/pages/new", response_class=HTMLResponse)
    def new_page(request: Request, editor: Editor) -> HTMLResponse:
        return form(request, editor, action="/pages", title="", body_md="")

    @app.post("/pages", response_model=None)
    def create_page(
        request: Request, db: Db, editor: CheckedEditor,
        title: Annotated[str, Form()], body_md: Annotated[str, Form()] = "",
    ) -> Response:
        try:
            page = pages.create_page(db, title, body_md)
        except pages.ValidationError as exc:
            return form(request, editor, action="/pages", title=title, body_md=body_md,
                        error=str(exc))
        return see_other(f"/pages/{page.slug}")

    @app.get("/pages/{slug}", response_class=HTMLResponse)
    def view_page(request: Request, slug: str, db: Db, viewer: MaybeViewer) -> HTMLResponse:
        page = page_or_404(db, slug)
        return render(request, "page_view.html", viewer,
                      {"page": page, "body_html": render_markdown(page.body_md)})

    @app.get("/pages/{slug}/edit", response_class=HTMLResponse)
    def edit_page(request: Request, slug: str, db: Db, editor: Editor) -> HTMLResponse:
        page = page_or_404(db, slug)
        return form(request, editor, action=f"/pages/{page.slug}", title=page.title,
                    body_md=page.body_md, page=page)

    @app.post("/pages/{slug}", response_model=None)
    def update_page(
        request: Request, slug: str, db: Db, editor: CheckedEditor,
        title: Annotated[str, Form()], body_md: Annotated[str, Form()] = "",
    ) -> Response:
        page = page_or_404(db, slug)
        try:
            pages.update_page(db, page, title, body_md)
        except pages.ValidationError as exc:
            db.rollback()
            return form(request, editor, action=f"/pages/{slug}", title=title, body_md=body_md,
                        error=str(exc), page=page)
        return see_other(f"/pages/{page.slug}")

    @app.post("/pages/{slug}/delete")
    def delete_page(slug: str, db: Db, _editor: CheckedEditor) -> RedirectResponse:
        pages.delete_page(db, page_or_404(db, slug))
        return see_other("/")

    return app
