from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.db import init_db
from app.routes import auth, chat, sync

logger = logging.getLogger("devoirsfaits")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(sync.router)
app.mount("/static", StaticFiles(directory="app/static"), name="static")


@app.exception_handler(Exception)
async def erreur_non_geree(request: Request, exc: Exception) -> PlainTextResponse:
    """Dernier filet : toute erreur non gérée (API LLM, base, Langfuse...) devient un
    503 avec un message lisible par l'élève ; le traceback complet reste côté serveur."""
    logger.error(
        "erreur non gérée sur %s %s",
        request.method, request.url.path,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return PlainTextResponse(
        "Le service est momentanément indisponible. Réessaie dans un instant.",
        status_code=503,
    )


@app.get("/sw.js")
async def service_worker():
    """Service worker servi à la racine (scope /) pour rendre l'app installable (PWA)."""
    content = (Path(__file__).parent / "static" / "sw.js").read_bytes()
    return Response(
        content=content,
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )
