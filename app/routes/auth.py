from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.db import get_db, query_one
from app.security import (
    hash_password,
    verify_password,
    set_session_cookie,
    clear_session_cookie,
)

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


def get_current_eleve(request: Request):
    from app.security import read_session_token, COOKIE_NAME

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    eleve_id = read_session_token(token)
    if not eleve_id:
        return None
    return query_one(
        """
        SELECT e.id, e.login, e.nom, e.prenom, e.est_prof, e.est_admin,
               c.nom AS classe_nom, c.id AS classe_id,
               c.annee_scolaire, n.id AS niveau_id, n.nom AS niveau_nom, n.programme
        FROM devoirsfaits.eleves e
        JOIN devoirsfaits.classes c ON c.id = e.classe_id
        JOIN devoirsfaits.niveaux n ON n.id = c.niveau_id
        WHERE e.id = %s AND e.actif
        """,
        (eleve_id,),
    )


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    if get_current_eleve(request):
        return RedirectResponse(next, status_code=303)
    return templates.TemplateResponse(
        request, "login.html", {"next": next, "error": None}
    )


@router.post("/login")
async def login(
    request: Request,
    login_name: str = Form(...),
    password: str = Form(...),
    next: str = Form("/"),
):
    row = query_one(
        """
        SELECT e.id, e.login, e.password_hash
        FROM devoirsfaits.eleves e
        WHERE e.login = %s AND e.actif
        """,
        (login_name.strip().lower(),),
    )
    if not row or not verify_password(password, row["password_hash"]):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": next, "error": "Identifiant ou mot de passe incorrect."},
            status_code=401,
        )
    if not next.startswith("/"):
        next = "/"
    response = RedirectResponse(next, status_code=303)
    set_session_cookie(request, response, row["id"])
    return response


@router.get("/logout")
async def logout():
    response = RedirectResponse("/login", status_code=303)
    clear_session_cookie(response)
    return response


def _changer_mdp_page(request: Request, error: str | None, status_code: int = 200):
    return templates.TemplateResponse(
        request, "changer-mdp.html", {"error": error}, status_code=status_code
    )


@router.get("/compte/changer-mdp", response_class=HTMLResponse)
async def changer_mdp_form(request: Request):
    if not get_current_eleve(request):
        return RedirectResponse("/login?next=/compte/changer-mdp", status_code=303)
    return _changer_mdp_page(request, None)


@router.post("/compte/changer-mdp", response_class=HTMLResponse)
async def changer_mdp(
    request: Request,
    ancien: str = Form(...),
    nouveau: str = Form(...),
    confirmation: str = Form(...),
):
    eleve = get_current_eleve(request)
    if not eleve:
        return RedirectResponse("/login?next=/compte/changer-mdp", status_code=303)
    row = query_one(
        "SELECT password_hash FROM devoirsfaits.eleves WHERE id = %s",
        (eleve["id"],),
    )
    if not row or not verify_password(ancien, row["password_hash"]):
        return _changer_mdp_page(request, "Mot de passe actuel incorrect.", status_code=401)
    if len(nouveau) < 4:
        return _changer_mdp_page(request, "Le nouveau mot de passe doit faire au moins 4 caractères.", status_code=400)
    if nouveau != confirmation:
        return _changer_mdp_page(request, "Les deux mots de passe ne correspondent pas.", status_code=400)
    with get_db() as db:
        db.execute(
            "UPDATE devoirsfaits.eleves SET password_hash = %s WHERE id = %s",
            (hash_password(nouveau), eleve["id"]),
        )
    return RedirectResponse("/", status_code=303)
