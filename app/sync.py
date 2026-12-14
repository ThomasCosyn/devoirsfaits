"""Synchronisation des exercices depuis des fichiers .tex (feuille + corrigé).

Logique partagée entre :
- la CLI locale `python cli/manage.py sync ...` (accès direct à la base), et
- l'endpoint HTTP `POST /api/sync` (compte prof), exécuté dans le conteneur
  déployé, qui est le seul à joindre la base en private network.
"""
from __future__ import annotations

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


def sync_tex_files(
    fichiers: list[tuple[str, str]],
    niveau: str | None = None,
    exo_envs: tuple[str, ...] = DEFAULT_EXO_ENVS,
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
                continue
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

    created, updated = 0, 0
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
                updated += 1
            else:
                db.execute(
                    "INSERT INTO devoirsfaits.exercices (niveau_id, feuille_id, slug, titre, enonce, correction) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (niveau_id, feuille_id, slug, exo["titre"], exo["enonce"], correction),
                )
                created += 1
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
    return {"created": created, "updated": updated, "ignored": ignored, "feuilles": feuilles}
