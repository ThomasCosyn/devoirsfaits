"""Synchronisation des exercices depuis des fichiers .tex (feuille + corrigé).

Logique partagée entre :
- la CLI locale `python cli/manage.py sync ...` (accès direct à la base), et
- l'endpoint HTTP `POST /api/sync` (compte prof), exécuté dans le conteneur
  déployé, qui est le seul à joindre la base en private network.
"""
from __future__ import annotations

import hashlib
import re
import sys
import unicodedata
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from cli.latex_extract import (  # noqa: E402
    extract_askme,
    extract_askmecorrection,
    extract_exo_opt,
    extract_feuille,
)

from app.db import get_db, query_one  # noqa: E402

DEFAULT_EXO_ENVS = ("exo", "exercice", "Exo")


def _resolve_niveau_id(nom: str | None) -> int | None:
    if not nom:
        return None
    return (query_one("SELECT id FROM devoirsfaits.niveaux WHERE nom = %s", (nom,)) or {}).get("id")


def feuille_depuis_nom_fichier(nom: str) -> dict | None:
    """Feuille de repli déduite du nom de fichier .tex, ex. « DM 3 - suites.tex »
    -> slug « dm-3-suites », type « dm », titre « DM 3 - suites »."""
    base = Path(nom).stem.strip()
    if not base:
        return None
    slug = unicodedata.normalize("NFKD", base).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    if not slug:
        return None
    low = base.lower()
    if re.search(r"\b(dm|devoir)\b", low):
        type_ = "dm"
    elif re.search(r"\binterro\w*\b", low):
        type_ = "interro"
    else:
        type_ = "feuille"
    return {"slug": slug, "titre": base, "type": type_}


def resolve_feuille(nom: str, content: str, nb_exos: int) -> dict | None:
    """Feuille d'un fichier .tex : marqueur \\askmefeuille explicite prioritaire ;
    sinon déduite du nom de fichier, uniquement si le fichier contient au moins un
    exercice (évite de créer une feuille vide pour un simple fichier corrigé)."""
    feuille = extract_feuille(content)
    if feuille:
        return feuille
    if nb_exos > 0:
        return feuille_depuis_nom_fichier(nom)
    return None


def _validate_rendus(exercices: dict[str, dict], rendus: dict[str, list[bytes]] | None) -> str | None:
    if rendus is None:
        return None
    missing = sorted(set(exercices) - set(rendus))
    unknown = sorted(set(rendus) - set(exercices))
    if missing:
        return "Rendus PDF manquants pour : " + ", ".join(missing)
    if unknown:
        return "Rendus PDF associés à des slugs absents du source : " + ", ".join(unknown)
    for slug, images in rendus.items():
        if not images:
            return f"Aucun rendu PDF pour l'exercice {slug}."
        if any(not isinstance(image, bytes) or not image.startswith(b"\x89PNG\r\n\x1a\n") for image in images):
            return f"Rendu PNG invalide pour l'exercice {slug}."
    return None


def _source_hash(exo: dict) -> str:
    return exo.get("source_hash") or hashlib.sha256(exo["enonce"].encode("utf-8")).hexdigest()


def _store_rendus(
    db,
    exercice_id: int,
    source_hash: str,
    images: list[bytes] | None,
    replace: bool,
) -> int:
    rows = db.execute(
        "SELECT position, source_hash FROM devoirsfaits.exercice_rendus "
        "WHERE exercice_id = %s ORDER BY position",
        (exercice_id,),
    ).fetchall()
    if replace:
        db.execute("DELETE FROM devoirsfaits.exercice_rendus WHERE exercice_id = %s", (exercice_id,))
        for position, content in enumerate(images or []):
            db.execute(
                "INSERT INTO devoirsfaits.exercice_rendus "
                "(exercice_id, position, source_hash, content) VALUES (%s, %s, %s, %s)",
                (exercice_id, position, source_hash, content),
            )
        return len(images or [])
    if rows and any(row["source_hash"] != source_hash for row in rows):
        db.execute("DELETE FROM devoirsfaits.exercice_rendus WHERE exercice_id = %s", (exercice_id,))
        return 0
    return len(rows)


def sync_tex_files(
    fichiers: list[tuple[str, str]],
    niveau: str | None = None,
    exo_envs: tuple[str, ...] = DEFAULT_EXO_ENVS,
    rendus: dict[str, list[bytes]] | None = None,
) -> dict:
    """fichiers : liste (nom de fichier, contenu utf-8). Retourne un récapitulatif."""
    exercices: dict[str, dict] = {}
    corrections: dict[str, str] = {}
    feuilles_meta: dict[str, dict] = {}
    for nom, content in fichiers:
        exos = extract_askme(content)
        exos += extract_exo_opt(content, env_names=exo_envs)
        cors = extract_askmecorrection(content)
        feuille = resolve_feuille(nom, content, len(exos))
        for exo in exos:
            if exo["slug"] in exercices:
                return {"error": f"Slug dupliqué dans les fichiers synchronisés : {exo['slug']}"}
            if not exo.get("niveau") and niveau:
                exo["niveau"] = niveau
            if feuille:
                exo["feuille_slug"] = feuille["slug"]
                feuilles_meta.setdefault(feuille["slug"], feuille)
            exercices[exo["slug"]] = exo
        corrections.update(cors)

    if not exercices and not corrections:
        return {
            "created": 0,
            "updated": 0,
            "ignored": [],
            "error": (
                "Aucun exercice trouvé. Vérifiez que vos exercices utilisent "
                "\\begin{exo}[slug] ou \\begin{askme}{slug}{titre}{niveau}."
            ),
        }

    render_error = _validate_rendus(exercices, rendus)
    if render_error:
        return {"error": render_error}

    created, updated = 0, 0
    rendered_pages = 0
    ignored: list[str] = []
    feuilles: list[dict] = []
    with get_db() as db:
        for slug, exo in exercices.items():
            niveau_id = _resolve_niveau_id(exo.get("niveau"))
            if not niveau_id:
                ignored.append(
                    f"{slug} (niveau {exo.get('niveau') or 'manquant'} inconnu — "
                    "créez-le d'abord avec add-niveau)"
                )
                continue
            feuille_id = None
            feuille_slug = exo.get("feuille_slug")
            if feuille_slug and feuille_slug in feuilles_meta:
                meta = feuilles_meta[feuille_slug]
                cur = db.execute(
                    """
                    INSERT INTO devoirsfaits.feuilles (niveau_id, slug, titre, type)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (slug) DO UPDATE SET titre = EXCLUDED.titre, type = EXCLUDED.type
                    RETURNING id
                    """,
                    (niveau_id, feuille_slug, meta["titre"], meta["type"]),
                )
                feuille_id = cur.fetchone()["id"]
                feuilles.append({"slug": feuille_slug, "titre": meta["titre"], "type": meta["type"]})
            existing = query_one(
                "SELECT id, correction FROM devoirsfaits.exercices WHERE slug = %s", (slug,)
            )
            # Priorité : askmecorrection (fichier corrigé) > \\begin{solution} inline
            # dans l'exo > correction déjà en base.
            correction = (
                corrections.get(slug)
                or exo.get("solution")
                or (existing["correction"] if existing else "")
            )
            if existing:
                db.execute(
                    "UPDATE devoirsfaits.exercices SET niveau_id = %s, feuille_id = %s, titre = %s, "
                    "enonce = %s, correction = %s WHERE id = %s",
                    (niveau_id, feuille_id, exo["titre"], exo["enonce"], correction, existing["id"]),
                )
                exercice_id = existing["id"]
                updated += 1
            else:
                cur = db.execute(
                    "INSERT INTO devoirsfaits.exercices "
                    "(niveau_id, feuille_id, slug, titre, enonce, correction) "
                    "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
                    (niveau_id, feuille_id, slug, exo["titre"], exo["enonce"], correction),
                )
                exercice_id = cur.fetchone()["id"]
                created += 1
            rendered_pages += _store_rendus(
                db,
                exercice_id,
                _source_hash(exo),
                rendus.get(slug) if rendus is not None else None,
                replace=rendus is not None,
            )
        for slug, correction in corrections.items():
            if slug not in exercices:
                existing = query_one(
                    "SELECT id, correction FROM devoirsfaits.exercices WHERE slug = %s", (slug,)
                )
                if existing and not existing["correction"]:
                    db.execute(
                        "UPDATE devoirsfaits.exercices SET correction = %s WHERE id = %s",
                        (correction, existing["id"]),
                    )
    return {
        "created": created,
        "updated": updated,
        "ignored": ignored,
        "feuilles": feuilles,
        "rendus": rendered_pages,
    }
