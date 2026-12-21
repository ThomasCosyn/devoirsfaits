from __future__ import annotations

import json

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from app.routes.auth import get_current_eleve
from app.sync import DEFAULT_EXO_ENVS, sync_tex_files

router = APIRouter()

MAX_TEX_BYTES = 5 * 1024 * 1024
MAX_RENDU_BYTES = 15 * 1024 * 1024
MAX_RENDUS_TOTAL_BYTES = 80 * 1024 * 1024
MAX_RENDUS_FILES = 200
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _parse_rendus_manifest(raw: str) -> dict[str, list[str]]:
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="Manifeste de rendus JSON invalide") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="Manifeste de rendus invalide")
    manifest: dict[str, list[str]] = {}
    for slug, names in data.items():
        if (
            not isinstance(slug, str)
            or not slug.strip()
            or not isinstance(names, list)
            or not names
            or not all(isinstance(name, str) and name for name in names)
        ):
            raise HTTPException(status_code=422, detail="Manifeste de rendus invalide")
        manifest[slug] = names
    return manifest


async def _read_rendus(
    fichiers: list[UploadFile],
    manifest_raw: str,
) -> dict[str, list[bytes]] | None:
    manifest = _parse_rendus_manifest(manifest_raw)
    if not fichiers and not manifest:
        return None
    if len(fichiers) > MAX_RENDUS_FILES:
        raise HTTPException(status_code=413, detail="Trop de pages PNG envoyées")
    uploaded: dict[str, bytes] = {}
    total = 0
    for fichier in fichiers:
        name = fichier.filename or ""
        if not name or name in uploaded:
            raise HTTPException(status_code=422, detail="Nom de fichier PNG absent ou dupliqué")
        content = await fichier.read()
        total += len(content)
        if len(content) > MAX_RENDU_BYTES or total > MAX_RENDUS_TOTAL_BYTES:
            raise HTTPException(status_code=413, detail="Rendus PNG trop volumineux")
        if not content.startswith(PNG_SIGNATURE):
            raise HTTPException(status_code=422, detail=f"Fichier PNG invalide : {name}")
        uploaded[name] = content
    referenced = [name for names in manifest.values() for name in names]
    if len(referenced) != len(set(referenced)) or set(referenced) != set(uploaded):
        raise HTTPException(status_code=422, detail="Le manifeste ne correspond pas aux fichiers PNG envoyés")
    return {slug: [uploaded[name] for name in names] for slug, names in manifest.items()}


@router.post("/api/sync")
async def sync_endpoint(
    request: Request,
    fichiers: list[UploadFile] = File(...),
    niveau: str = Form(""),
    exo_env: list[str] = Form([]),
    rendus: list[UploadFile] = File([]),
    rendus_manifest: str = Form(""),
):
    """Upload de fichiers .tex (feuille + corrigé) — réservé aux comptes prof.

    Permet de synchroniser les exercices sans accès direct à la base depuis le
    poste enseignant : le conteneur déployé joint la base en private network.
    """
    eleve = get_current_eleve(request)
    if not eleve:
        raise HTTPException(status_code=401, detail="Non authentifié")
    if not eleve.get("est_prof"):
        raise HTTPException(status_code=403, detail="Réservé aux comptes enseignants")
    if not fichiers:
        raise HTTPException(status_code=422, detail="Aucun fichier .tex envoyé")
    contents: list[tuple[str, str]] = []
    for f in fichiers:
        raw = await f.read()
        if len(raw) > MAX_TEX_BYTES:
            raise HTTPException(status_code=413, detail=f"{f.filename} trop gros (max 5 Mo)")
        try:
            contents.append((f.filename or "feuille.tex", raw.decode("utf-8")))
        except UnicodeDecodeError:
            raise HTTPException(status_code=422, detail=f"{f.filename} n'est pas de l'UTF-8")
    rendus_content = await _read_rendus(rendus, rendus_manifest)
    result = sync_tex_files(
        contents,
        niveau=niveau.strip() or None,
        exo_envs=tuple(exo_env) or DEFAULT_EXO_ENVS,
        rendus=rendus_content,
    )
    if result.get("error"):
        raise HTTPException(status_code=422, detail=result["error"])
    return JSONResponse(result)
