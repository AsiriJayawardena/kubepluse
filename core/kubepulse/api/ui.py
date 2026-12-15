"""Static serving of the dashboard bundle (docs/specs/api.md, "Serving the UI").

`install(app, ui_dir)` registers one catch-all GET and HEAD route, last, so it can never shadow an
API route. It serves a file under `ui_dir` when the path names one, `index.html` for any other
client-side route, and a problem+json 404 for everything under `/api/` and for the operational
paths. A missing directory is not an error: `/` answers 404 with a plain hint and the API is
unaffected.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Final

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse

from kubepulse.api.problems import ProblemError

log = logging.getLogger(__name__)

# Paths the SPA fallback must never answer: an unknown one is a real 404.
RESERVED_PREFIXES: Final = ("api", "healthz", "readyz", "metrics")

# `script-src 'self'`: the Vite build emits one module script and no inline script. `style-src`
# allows 'unsafe-inline' because React and Carbon set `style=""` attributes at run time (style
# attributes cannot carry a nonce); scripts stay strict. Fonts, CSS and images are bundled, so
# nothing else is opened (`img-src data:` covers Carbon's inlined SVG backgrounds).
CSP: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS: Final = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
CACHE_INDEX: Final = "no-cache"
CACHE_HASHED: Final = "public, max-age=31536000, immutable"
CACHE_OTHER: Final = "public, max-age=3600"

NO_UI_HINT: Final = (
    "KubePulse core is running, but no dashboard bundle was found.\n"
    "Build it with `cd ui && pnpm build` and start core with --ui-dir ui/dist.\n"
    "The API is available under /api/v1.\n"
)


def _is_reserved(path: str) -> bool:
    first = path.split("/", 1)[0]
    return first in RESERVED_PREFIXES


def _resolve(root: Path, path: str) -> Path | None:
    """The file `path` names under `root`, or None (also for traversal and symlinks out of root)."""
    if not path or "\x00" in path:
        return None
    try:
        candidate = (root / path).resolve()
        if candidate.is_file() and candidate.is_relative_to(root):
            return candidate
    except (OSError, ValueError):
        return None
    return None


def _file(path: Path, *, cache: str) -> FileResponse:
    response = FileResponse(path)
    response.headers["Cache-Control"] = cache
    response.headers.update(SECURITY_HEADERS)
    return response


def install(app: FastAPI, ui_dir: Path | None) -> None:
    root = ui_dir.resolve() if ui_dir is not None else None
    if root is None or not (root / "index.html").is_file():
        if ui_dir is not None:
            log.warning("UI bundle not found in %s; serving the API only", ui_dir)
        root = None
    else:
        log.info("serving the UI bundle from %s", root)

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def ui(request: Request, path: str) -> Response:
        if _is_reserved(path):
            raise ProblemError(404, "no such resource")
        if root is None:
            return PlainTextResponse(NO_UI_HINT, status_code=404, headers={"Cache-Control": "no-store"})
        found = _resolve(root, path)
        if found is not None and found.name != "index.html":
            hashed = found.relative_to(root).parts[0] == "assets"
            return _file(found, cache=CACHE_HASHED if hashed else CACHE_OTHER)
        if found is None and "." in path.rsplit("/", 1)[-1]:
            # A missing asset (`/assets/x.js`) is a 404, not the app shell.
            raise ProblemError(404, "no such file")
        return _file(root / "index.html", cache=CACHE_INDEX)
