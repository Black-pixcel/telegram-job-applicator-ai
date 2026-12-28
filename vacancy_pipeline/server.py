"""Single-process, loopback-only demo. No live adapter imports or user file paths."""
import argparse
from contextlib import asynccontextmanager
from pathlib import Path
import re
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
import uvicorn

from .materials import compose, render, FORMATS
from .storage import MANUAL_STATUSES, ReviewConflict
from .workspace import STATUSES, Workspace, listing_page

STATIC = Path(__file__).with_name("web")
ASSETS = {"/": ("index.html", "text/html"), "/ui.css": ("ui.css", "text/css"),
          "/ui.js": ("ui.js", "text/javascript"), "/columns.js": ("columns.js", "text/javascript")}


class Review(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    status: Literal["New", "Shortlisted", "Dismissed"]
    notes: str = Field(max_length=500)
    version: int = Field(ge=0)
    generation: int = Field(ge=1)


@asynccontextmanager
async def lifespan(app):
    app.state.workspace = Workspace()
    app.state.generation = 1
    try:
        yield
    finally:
        app.state.workspace.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)


@app.middleware("http")
async def boundary(req: Request, next_handler):
    host = req.headers.get("host", "")
    if not re.fullmatch(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", host):
        return Response(status_code=403)
    if req.method == "POST":
        length = req.headers.get("content-length", "")
        if (req.headers.get("origin") != "http://" + host or req.headers.get("x-demo") != "1"
                or req.headers.get("content-type") != "application/json"):
            return Response(status_code=403)
        if "transfer-encoding" in req.headers or not re.fullmatch("[0-9]{1,4}", length) or int(length) > 4096:
            return Response(status_code=413)
    if req.url.path in ASSETS and req.method == "GET":
        name, media = ASSETS[req.url.path]
        response = Response((STATIC / name).read_bytes(), media_type=media)
    else:
        response = await next_handler(req)
    response.headers.update({
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; script-src 'self'; connect-src 'self'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    })
    return response


@app.get("/health")
async def health():
    return {"status": "ok", "mode": "offline"}


@app.get("/api/dashboard")
async def dashboard():
    return app.state.workspace.summary | {"generation": app.state.generation}


@app.get("/api/vacancies")
async def listings(q: str = Query("", max_length=80), decision: Literal["", "suitable", "rejected", "needs_review"] = "",
                   mode: Literal["", "remote", "hybrid", "office"] = "",
                   order: Literal["fit", "recent", "company", "role"] = "fit",
                   offset: int = Query(0, ge=0, le=100000), limit: int = Query(40, ge=1, le=100),
                   status: Literal["", "New", "Shortlisted", "Dismissed"] = ""):
    return listing_page(app.state.workspace.store.db, q, decision, mode, order, offset, limit, status)


def lookup(key):
    detail = app.state.workspace.detail(key)
    if not detail:
        raise HTTPException(404)
    return detail


@app.get("/api/vacancies/{key}")
async def card(key: str):
    detail = lookup(key)
    return detail | {"documents": compose(detail) if detail["eligible"] else None}


@app.get("/api/documents/{key}/{kind}/{fmt}")
async def document(key: str, kind: Literal["resume", "letter"], fmt: Literal["pdf", "docx", "txt"]):
    detail = lookup(key)
    if not detail["eligible"]:
        raise HTTPException(409, "Not eligible")
    content = render(compose(detail)[kind], fmt)
    return Response(content, media_type=FORMATS[fmt],
                    headers={"Content-Disposition": f'attachment; filename="demo-{kind}.{fmt}"'})


@app.post("/api/review/{key}")
async def review(key: str, edit: Review):
    if edit.generation != app.state.generation:
        raise HTTPException(409)
    lookup(key)
    store = app.state.workspace.store
    try:
        with store.db:
            return {"version": store.change_review(key, status=MANUAL_STATUSES[STATUSES[edit.status]],
                                                   notes=edit.notes, version=edit.version)["version"]}
    except ReviewConflict:
        raise HTTPException(409, "The card changed. Reload before editing.") from None


@app.post("/api/reset")
async def reset():
    previous = app.state.workspace
    app.state.workspace = Workspace()
    app.state.generation += 1
    previous.close()
    return {"generation": app.state.generation}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", action="store_true", help="Bind inside the Compose network only")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(app, host="0.0.0.0" if args.container else "127.0.0.1", port=args.port,
                proxy_headers=False, access_log=False, workers=1)
