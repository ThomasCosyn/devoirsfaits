from __future__ import annotations

import hashlib
import json
import logging
import uuid

from fastapi import APIRouter, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates

from app.config import settings
from app.db import get_db, query_db, query_one, init_db
from app.llm import (
    build_context_block,
    compress_image_to_dataurl,
    stream_chat,
    transcribe_image,
)
from app.tutor import (
    ChatRequestIn,
    build_tutor_api_messages,
    clamp_indice,
    generate_reply,
    make_stream_fn,
    parse_image_dataurl,
    sanitize_history,
)
from app.routes.auth import get_current_eleve

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

MAX_MESSAGE_CHARS = 4000
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/heic", "image/webp"}
MAX_IMAGE_BYTES = 12 * 1024 * 1024


LIBRE_SLUG = "libre"

FEUILLE_TYPE_LABELS = {
    "feuille": "Feuille",
    "dm": "DM",
    "interro": "Interro",
    "autre": "Autre",
}


def _get_feuilles_catalog(eleve) -> list[dict]:
    """Feuilles visibles par l'élève (son niveau, toutes pour un prof/admin),
    chacune avec ses exercices."""
    if eleve.get("est_prof") or eleve.get("est_admin"):
        feuilles = query_db(
            """
            SELECT f.id, f.slug, f.titre, f.type, n.nom AS niveau_nom
            FROM devoirsfaits.feuilles f
            JOIN devoirsfaits.niveaux n ON n.id = f.niveau_id
            ORDER BY n.nom, f.ordre ASC, f.created_at DESC, f.id DESC
            """
        )
    else:
        feuilles = query_db(
            """
            SELECT f.id, f.slug, f.titre, f.type, n.nom AS niveau_nom
            FROM devoirsfaits.feuilles f
            JOIN devoirsfaits.niveaux n ON n.id = f.niveau_id
            WHERE f.niveau_id = %s
            ORDER BY f.ordre ASC, f.created_at DESC, f.id DESC
            """,
            (eleve["niveau_id"],),
        )
    for f in feuilles:
        f["type_label"] = FEUILLE_TYPE_LABELS.get(f["type"], f["type"])
        f["exercices"] = query_db(
            """
            SELECT slug, titre FROM devoirsfaits.exercices
            WHERE feuille_id = %s ORDER BY id
            """,
            (f["id"],),
        )
    return feuilles


def _get_exercices_sans_feuille(eleve) -> list[dict]:
    if eleve.get("est_prof"):
        return query_db(
            "SELECT slug, titre FROM devoirsfaits.exercices WHERE feuille_id IS NULL ORDER BY id"
        )
    return query_db(
        """
        SELECT slug, titre FROM devoirsfaits.exercices
        WHERE feuille_id IS NULL AND niveau_id = %s ORDER BY id
        """,
        (eleve["niveau_id"],),
    )


def _get_feuille(slug: str):
    return query_one(
        """
        SELECT f.id, f.slug, f.titre, f.type, f.niveau_id, n.nom AS niveau_nom
        FROM devoirsfaits.feuilles f
        JOIN devoirsfaits.niveaux n ON n.id = f.niveau_id
        WHERE f.slug = %s
        """,
        (slug,),
    )


def _get_exercice(slug: str):
    if slug == LIBRE_SLUG:
        return {
            "id": None,
            "niveau_id": None,
            "slug": LIBRE_SLUG,
            "titre": "Exercice libre",
            "enonce": "",
            "correction": "",
            "reponse_finale": None,
            "methode": None,
            "etapes": None,
            "statut": None,
            "niveau_nom": None,
            "classe_nom": None,
            "annee_scolaire": None,
            "rendu_positions": [],
        }
    exo = query_one(
        """
        SELECT x.id, x.niveau_id, x.slug, x.titre, x.enonce, x.correction,
               x.chapitre_id, x.feuille_id, x.reponse_finale, x.methode, x.etapes, x.statut,
               n.nom AS niveau_nom, n.programme
        FROM devoirsfaits.exercices x JOIN devoirsfaits.niveaux n ON n.id = x.niveau_id
        WHERE x.slug = %s
        """,
        (slug,),
    )
    if exo:
        exo["rendu_positions"] = [
            row["position"]
            for row in query_db(
                "SELECT position FROM devoirsfaits.exercice_rendus "
                "WHERE exercice_id = %s ORDER BY position",
                (exo["id"],),
            )
        ]
        exo["chapitres"] = query_db(
            """
            SELECT id, titre, contenu, transversal FROM devoirsfaits.programme_chapitres
            WHERE niveau_id = %s ORDER BY transversal DESC, ordre, id
            """,
            (exo["niveau_id"],),
        )
        exo["chapitre_ids"] = [
            r["chapitre_id"]
            for r in query_db(
                "SELECT chapitre_id FROM devoirsfaits.exercices_chapitres WHERE exercice_id = %s",
                (exo["id"],),
            )
        ]
        if exo.get("feuille_id") is not None:
            exo["chapitre_ids"] = sorted(
                set(exo["chapitre_ids"])
                | {
                    r["chapitre_id"]
                    for r in query_db(
                        "SELECT chapitre_id FROM devoirsfaits.feuilles_chapitres WHERE feuille_id = %s",
                        (exo["feuille_id"],),
                    )
                }
            )
    return exo


def _niveau_interdit(eleve, exercice) -> bool:
    if exercice["niveau_id"] is None:
        return False
    if eleve.get("est_prof"):
        return False
    return exercice["niveau_id"] != eleve["niveau_id"]


def _get_or_create_conversation(db, eleve_id: int, exercice_id: int | None) -> int:
    if exercice_id is not None:
        row = db.execute(
            "SELECT id FROM devoirsfaits.conversations WHERE eleve_id = %s AND exercice_id = %s",
            (eleve_id, exercice_id),
        ).fetchone()
        if row:
            return row["id"]
        cur = db.execute(
            "INSERT INTO devoirsfaits.conversations (eleve_id, exercice_id) VALUES (%s, %s) RETURNING id",
            (eleve_id, exercice_id),
        )
        return cur.fetchone()["id"]
    row = db.execute(
        "SELECT id FROM devoirsfaits.conversations "
        "WHERE eleve_id = %s AND exercice_id IS NULL ORDER BY id DESC LIMIT 1",
        (eleve_id,),
    ).fetchone()
    if row:
        return row["id"]
    cur = db.execute(
        "INSERT INTO devoirsfaits.conversations (eleve_id) VALUES (%s) RETURNING id",
        (eleve_id,),
    )
    return cur.fetchone()["id"]


def _load_history(db, conversation_id: int) -> list[dict]:
    rows = db.execute(
        "SELECT id, role, content, (image IS NOT NULL) AS has_image, image_transcript "
        "FROM devoirsfaits.messages WHERE conversation_id = %s ORDER BY id",
        (conversation_id,),
    ).fetchall()
    return [
        {
            "id": r["id"],
            "role": r["role"],
            "content": r["content"],
            "has_image": r["has_image"],
            "image_transcript": r["image_transcript"],
        }
        for r in rows
    ]


def _save_message(
    db,
    conversation_id: int,
    role: str,
    content: str,
    image: bytes | None = None,
    image_transcript: str | None = None,
) -> None:
    db.execute(
        "INSERT INTO devoirsfaits.messages "
        "(conversation_id, role, content, image, image_transcript) "
        "VALUES (%s, %s, %s, %s, %s)",
        (conversation_id, role, content, image, image_transcript),
    )


def _sse_chunk(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _exo_context(eleve, exercice) -> dict:
    return {
        "api": "/api/chat",
        "exercice_id": exercice["slug"],
        "titre": exercice["titre"],
        "enonce": exercice.get("enonce") or "",
        "eleve": eleve.get("prenom") or "",
        "classe": eleve.get("classe_nom") or "",
    }


@router.get("/e/libre", response_class=HTMLResponse)
async def exercice_libre_page(request: Request):
    eleve = get_current_eleve(request)
    if not eleve:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": "/e/libre", "error": None},
        )
    exercice = {"titre": "Exercice libre", "slug": "libre", "enonce": ""}
    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "eleve": dict(eleve),
            "exercice": exercice,
            "exo_context": _exo_context(eleve, exercice),
        },
    )


def _group_feuilles_par_niveau(feuilles: list[dict]) -> list[dict]:
    """Regroupe les feuilles par niveau (liste de {'niveau', 'feuilles'}),
    dans l'ordre d'apparition (le SQL trie déjà par niveau pour prof/admin)."""
    sections: list[dict] = []
    for f in feuilles:
        if not sections or sections[-1]["niveau"] != f.get("niveau_nom"):
            sections.append({"niveau": f.get("niveau_nom"), "feuilles": []})
        sections[-1]["feuilles"].append(f)
    return sections


@router.get("/", response_class=HTMLResponse)
async def home_page(request: Request):
    """Page d'accueil : catalogue des feuilles d'exercices pour l'élève connecté."""
    eleve = get_current_eleve(request)
    if not eleve:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": "/", "error": None},
        )
    feuilles = _get_feuilles_catalog(eleve)
    return templates.TemplateResponse(
        request,
        "feuilles.html",
        {
            "eleve": dict(eleve),
            "feuilles": feuilles,
            "sections": _group_feuilles_par_niveau(feuilles),
            "exercices_seuls": _get_exercices_sans_feuille(eleve),
        },
    )


@router.post("/api/feuilles/ordre")
async def reorder_feuilles(request: Request):
    """Réordonne les feuilles — réservé aux comptes admin.

    Body JSON : {"slugs": ["slug-a", "slug-b", ...]} ; la position dans la liste
    devient la valeur du champ `ordre`.
    """
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    if not eleve.get("est_admin"):
        raise HTTPException(status_code=403, detail="Réservé aux comptes admin")
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=422, detail="JSON invalide")
    slugs = data.get("slugs") if isinstance(data, dict) else None
    if not isinstance(slugs, list) or not all(isinstance(s, str) and s for s in slugs):
        raise HTTPException(status_code=422, detail="Champ 'slugs' (liste de slugs) requis")
    if len(set(slugs)) != len(slugs):
        raise HTTPException(status_code=422, detail="Slugs en double dans la liste")
    rows = query_db("SELECT id, slug FROM devoirsfaits.feuilles")
    by_slug = {r["slug"]: r["id"] for r in rows}
    inconnus = [s for s in slugs if s not in by_slug]
    if inconnus:
        raise HTTPException(status_code=400, detail=f"Slugs inconnus : {', '.join(inconnus)}")
    with get_db() as db:
        for position, slug in enumerate(slugs):
            db.execute(
                "UPDATE devoirsfaits.feuilles SET ordre = %s WHERE id = %s",
                (position, by_slug[slug]),
            )
    return JSONResponse({"ok": True, "count": len(slugs)})


@router.get("/f/{slug}", response_class=HTMLResponse)
async def feuille_page(request: Request, slug: str):
    eleve = get_current_eleve(request)
    if not eleve:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": f"/f/{slug}", "error": None},
        )
    feuille = _get_feuille(slug)
    if not feuille:
        raise HTTPException(status_code=404, detail="Feuille inconnue")
    if (
        not eleve.get("est_prof")
        and not eleve.get("est_admin")
        and feuille["niveau_id"] != eleve["niveau_id"]
    ):
        raise HTTPException(status_code=403, detail="Feuille d'un autre niveau")
    feuille["type_label"] = FEUILLE_TYPE_LABELS.get(feuille["type"], feuille["type"])
    feuille["exercices"] = query_db(
        """
        SELECT slug, titre FROM devoirsfaits.exercices
        WHERE feuille_id = %s ORDER BY id
        """,
        (feuille["id"],),
    )
    return templates.TemplateResponse(
        request,
        "feuille.html",
        {"eleve": dict(eleve), "feuille": feuille},
    )


@router.get("/e/{slug}", response_class=HTMLResponse)
async def exercice_page(request: Request, slug: str):
    eleve = get_current_eleve(request)
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    if not eleve:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next": f"/e/{slug}", "error": None, "exercice_titre": exercice["titre"]},
        )
    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "eleve": dict(eleve),
            "exercice": dict(exercice),
            "exo_context": _exo_context(eleve, exercice),
        },
    )


@router.get("/e/{slug}/rendu/{position}")
async def exercice_rendu(request: Request, slug: str, position: int):
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    if _niveau_interdit(eleve, exercice):
        raise HTTPException(status_code=403, detail="Exercice d'un autre niveau")
    row = query_one(
        """
        SELECT r.content FROM devoirsfaits.exercice_rendus r
        JOIN devoirsfaits.exercices x ON x.id = r.exercice_id
        WHERE x.slug = %s AND r.position = %s
        """,
        (slug, position),
    )
    if not row:
        raise HTTPException(status_code=404, detail="Rendu inconnu")
    return Response(
        content=bytes(row["content"]),
        media_type="image/png",
        headers={"Cache-Control": "private, no-cache"},
    )


@router.post("/api/chat/{slug}/reset")
async def chat_reset(request: Request, slug: str):
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    if _niveau_interdit(eleve, exercice):
        raise HTTPException(status_code=403, detail="Exercice d'un autre niveau")
    with get_db() as db:
        db.execute(
            """
            DELETE FROM devoirsfaits.messages
            WHERE conversation_id IN (
                SELECT id FROM devoirsfaits.conversations
                WHERE eleve_id = %s AND exercice_id IS NOT DISTINCT FROM %s
            )
            """,
            (eleve["id"], exercice["id"]),
        )
        db.execute(
            """
            DELETE FROM devoirsfaits.conversations
            WHERE eleve_id = %s AND exercice_id IS NOT DISTINCT FROM %s
            """,
            (eleve["id"], exercice["id"]),
        )
    return JSONResponse({"ok": True})


@router.get("/api/chat/{slug}/history")
async def chat_history(request: Request, slug: str):
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    if _niveau_interdit(eleve, exercice):
        raise HTTPException(status_code=403, detail="Exercice d'un autre niveau")

    with get_db() as db:
        conv_id = _get_or_create_conversation(db, eleve["id"], exercice["id"])
        history = _load_history(db, conv_id)

    return JSONResponse({
        "exercice": {"titre": exercice["titre"], "slug": exercice["slug"]},
        "eleve": {"prenom": eleve["prenom"], "nom": eleve["nom"]},
        "messages": history,
    })


@router.get("/api/chat/{slug}/image/{message_id}")
async def chat_image(request: Request, slug: str, message_id: int):
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    with get_db() as db:
        row = db.execute(
            """
            SELECT m.image FROM devoirsfaits.messages m
            JOIN devoirsfaits.conversations c ON c.id = m.conversation_id
            WHERE m.id = %s AND c.eleve_id = %s AND m.image IS NOT NULL
            """,
            (message_id, eleve["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Image introuvable")
    return Response(content=row["image"], media_type="image/jpeg")


@router.post("/api/chat")
async def chat_v2_endpoint(request: Request, payload: ChatRequestIn):
    """Nouveau contrat du front v2 : entrée JSON {messages, image, context}, sortie
    flux de texte brut (chunked) markdown + LaTeX. Aucune donnée personnelle n'est
    stockée ni journalisée en clair (ids hachés côté Langfuse, entrée de trace réduite)."""
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    slug = (payload.context.exercice_id or "").strip() or LIBRE_SLUG
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    if _niveau_interdit(eleve, exercice):
        raise HTTPException(status_code=403, detail="Exercice d'un autre niveau")

    niveau_indice = clamp_indice(payload.context.niveau_indice)
    history = sanitize_history(payload.messages)

    image_dataurl = None
    image_reçue_mais_illisible = False
    if payload.image:
        _mime, raw = parse_image_dataurl(payload.image)
        if raw is None:
            image_reçue_mais_illisible = True
        else:
            try:
                image_dataurl = compress_image_to_dataurl(raw)
            except Exception:
                logger.warning("image illisible côté serveur (exercice=%s)", slug)
                image_dataurl = None
                image_reçue_mais_illisible = True

    if not any(m["content"] for m in history) and not image_dataurl:
        raise HTTPException(status_code=422, detail="Message vide")

    if image_reçue_mais_illisible and history:
        history[-1]["content"] = (
            history[-1]["content"]
            + "\n\n[Note interne : la photo jointe n'a pas pu être lue. Demande à l'élève de recopier "
            "son énoncé ou sa ligne de calcul en texte.]"
        )

    api_messages = build_tutor_api_messages(
        history, dict(eleve), dict(exercice), niveau_indice, image_dataurl
    )

    if settings.langfuse_log_content:
        # Débogage enseignant : ids lisibles (login) dans Langfuse.
        session_id = f"conv-{eleve['login']}-{exercice['slug'] or 'libre'}"
        user_id = eleve["login"]
    else:
        session_hash = hashlib.sha256(
            f"{eleve['login']}:{exercice['slug'] or 'libre'}".encode()
        ).hexdigest()[:12]
        session_id = f"conv-{session_hash}"
        user_id = hashlib.sha256(eleve["login"].encode()).hexdigest()[:16]
    tags = ["devoirsfaits-v2", exercice.get("niveau_nom") or "libre", exercice.get("slug") or "libre"]
    metadata = {
        "niveau": exercice.get("niveau_nom"),
        "exercice": exercice.get("slug"),
        "titre_exercice": exercice.get("titre"),
        "niveau_indice": niveau_indice,
        "avec_photo": image_dataurl is not None,
        "nb_messages": len(history),
        "statut_exercice": exercice.get("statut"),
    }
    stream_fn = make_stream_fn(
        session_id=session_id,
        user_id=user_id,
        tags=tags,
        metadata=metadata,
    )
    reponse_finale = (
        exercice.get("reponse_finale") if exercice.get("statut") == "valide" else None
    )
    reply = await generate_reply(
        api_messages,
        stream_fn=stream_fn,
        reponse_finale=reponse_finale,
        niveau_indice=niveau_indice,
    )

    async def text_stream():
        for i in range(0, len(reply), 160):
            yield reply[i : i + 160]

    return StreamingResponse(
        text_stream(),
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/chat/{slug}")
async def chat_endpoint(
    request: Request,
    slug: str,
    message: str = Form(""),
    image: UploadFile | None = File(None),
):
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    exercice = _get_exercice(slug)
    if not exercice:
        raise HTTPException(status_code=404, detail="Exercice inconnu")
    if _niveau_interdit(eleve, exercice):
        raise HTTPException(status_code=403, detail="Exercice d'un autre niveau")

    message = (message or "").strip()
    image_bytes: bytes | None = None
    if image is not None and image.filename:
        raw = await image.read()
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image trop lourde (max 12 Mo)")
        if image.content_type not in ALLOWED_IMAGE_TYPES:
            raise HTTPException(status_code=415, detail="Format d'image non supporté")
        image_bytes = raw

    if not message and not image_bytes:
        raise HTTPException(status_code=422, detail="Message vide")

    if len(message) > MAX_MESSAGE_CHARS:
        message = message[:MAX_MESSAGE_CHARS]

    image_dataurl = None
    stored_image: bytes | None = None
    image_transcript = None
    if image_bytes:
        try:
            image_dataurl = compress_image_to_dataurl(image_bytes)
        except Exception:
            raise HTTPException(status_code=422, detail="Image illisible")
        import base64

        stored_image = base64.b64decode(image_dataurl.split(",", 1)[1])
        try:
            image_transcript = await transcribe_image(image_dataurl)
        except Exception:
            logging.getLogger("devoirsfaits").exception(
                "Transcription d'image échouée (modèle=%s)", settings.MISTRAL_MODEL
            )
            image_transcript = None
        if not image_transcript:
            image_transcript = "(Photo envoyée mais transcription indisponible.)"

    init_db()

    user_content = message or "Voici une photo de mon cahier."
    with get_db() as db:
        conv_id = _get_or_create_conversation(db, eleve["id"], exercice["id"])
        history = _load_history(db, conv_id)
        _save_message(
            db, conv_id, "user", user_content, stored_image, image_transcript
        )
        history.append(
            {
                "role": "user",
                "content": user_content,
                "has_image": image_dataurl is not None,
                "image_transcript": image_transcript,
            }
        )

        eleve_dict = dict(eleve)
        ex_dict = dict(exercice)
        context_block = build_context_block(eleve_dict, ex_dict)

        session_hash = hashlib.sha256(
            f"{eleve['login']}:{conv_id}".encode()
        ).hexdigest()[:12]
        session_id = f"conv-{session_hash}"
        user_id = eleve["login"]
        tags = ["devoirsfaits", ex_dict["niveau_nom"] or "libre", exercice["slug"]]
        metadata = {
            "eleve": f"{eleve['prenom']} {eleve['nom']}",
            "classe": eleve["classe_nom"],
            "niveau": ex_dict["niveau_nom"],
            "exercice": exercice["slug"],
            "titre_exercice": exercice["titre"],
            "conversation_id": conv_id,
            "avec_photo": image_dataurl is not None,
        }

    async def event_stream():
        full_reply = []
        try:
            async for token in stream_chat(
                history,
                context_block,
                session_id=session_id,
                user_id=user_id,
                tags=tags,
                metadata=metadata,
                image_dataurl=image_dataurl,
            ):
                full_reply.append(token)
                yield _sse_chunk({"type": "token", "content": token})
        except Exception:
            yield _sse_chunk({"type": "error", "content": "Erreur de l'assistant. Réessaie dans un instant."})
            return
        reply = "".join(full_reply)
        if reply:
            with get_db() as db:
                _save_message(db, conv_id, "assistant", reply)
        yield _sse_chunk({"type": "done", "content": reply})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
