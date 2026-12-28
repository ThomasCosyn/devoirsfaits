#!/usr/bin/env python3
"""CLI enseignant : gérer niveaux, classes, élèves, exercices et programmes."""
from __future__ import annotations

import argparse
import csv
import datetime
import fnmatch
import getpass
import json
import re
import secrets
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg

from app.config import settings
from app.db import get_db, init_db, query_one, query_db
from app.llm import mistral_completion_parameters
from app.security import hash_password
from app.sync import DEFAULT_EXO_ENVS, sync_tex_files
from app.tutor import (
    build_generation_messages,
    normalize_generation_payload,
    validate_generation_payload,
)
from cli.latex_extract import decode_tex_bytes



def cmd_add_niveau(args):
    with get_db() as db:
        db.execute(
            "INSERT INTO devoirsfaits.niveaux (nom, programme) VALUES (%s, %s) "
            "ON CONFLICT (nom) DO NOTHING",
            (args.niveau, args.programme or ""),
        )
    print(f"Niveau {args.niveau} créé.")


def cmd_set_programme(args):
    niveau = query_one("SELECT id FROM devoirsfaits.niveaux WHERE nom = %s", (args.niveau,))
    if not niveau:
        sys.exit(f"Niveau {args.niveau} inconnu (créez-le avec add-niveau).")
    programme = args.programme
    if not programme and args.fichier:
        programme = Path(args.fichier).read_text(encoding="utf-8")
    if not programme:
        sys.exit("Fournis --programme ou --fichier.")
    with get_db() as db:
        db.execute(
            "UPDATE devoirsfaits.niveaux SET programme = %s WHERE id = %s",
            (programme, niveau["id"]),
        )
    print(f"Programme du niveau {args.niveau} mis à jour ({len(programme)} caractères).")


def cmd_add_chapitre(args):
    init_db()
    niveau = query_one("SELECT id FROM devoirsfaits.niveaux WHERE nom = %s", (args.niveau,))
    if not niveau:
        sys.exit(f"Niveau {args.niveau} inconnu (créez-le avec add-niveau).")
    contenu = args.contenu
    if not contenu and args.fichier:
        contenu = Path(args.fichier).read_text(encoding="utf-8")
    if not contenu:
        sys.exit("Fournis le contenu (argument ou --fichier).")
    with get_db() as db:
        db.execute(
            """
            INSERT INTO devoirsfaits.programme_chapitres (niveau_id, titre, contenu, ordre, transversal)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (niveau_id, titre) DO UPDATE
            SET contenu = EXCLUDED.contenu, ordre = EXCLUDED.ordre, transversal = EXCLUDED.transversal
            """,
            (niveau["id"], args.titre, contenu, args.ordre, args.transversal),
        )
    print(f"Chapitre « {args.titre} » enregistré pour {args.niveau}.")


def cmd_list_chapitres(args):
    init_db()
    rows = query_db(
        """
        SELECT n.nom AS niveau, c.titre, c.ordre, length(c.contenu) AS taille
        FROM devoirsfaits.programme_chapitres c
        JOIN devoirsfaits.niveaux n ON n.id = c.niveau_id
        ORDER BY n.nom, c.ordre, c.id
        """
    )
    for r in rows:
        print(f"{r['niveau']:<8} ordre={r['ordre']:<3} {r['taille']:>6} car.  {r['titre']}")
    if not rows:
        print("Aucun chapitre enregistré.")


def _resolve_chapitre_ids(niveau_nom: str, titres: list[str]) -> list[int]:
    """Résout des titres de chapitres en ids pour un niveau donné.

    Les chapitres transversaux sont ignorés : ils sont injectés automatiquement
    pour tous les exercices, inutile de les rattacher.
    """
    ids = []
    for titre_chap in titres:
        chap = query_one(
            """
            SELECT c.id, c.transversal FROM devoirsfaits.programme_chapitres c
            JOIN devoirsfaits.niveaux n ON n.id = c.niveau_id
            WHERE c.titre = %s AND n.nom = %s
            """,
            (titre_chap, niveau_nom),
        )
        if not chap:
            sys.exit(f"Chapitre « {titre_chap} » inconnu pour le niveau {niveau_nom}.")
        if not chap["transversal"]:
            ids.append(chap["id"])
    return ids


def cmd_set_chapitre_exercice(args):
    """Rattache un exercice à un ou plusieurs chapitres (remplace les liaisons existantes)."""
    init_db()
    exo = query_one(
        "SELECT id FROM devoirsfaits.exercices WHERE slug = %s", (args.slug,)
    )
    if not exo:
        sys.exit(f"Exercice {args.slug} inconnu.")
    ids = _resolve_chapitre_ids(args.niveau, args.chapitres)
    with get_db() as db:
        db.execute("DELETE FROM devoirsfaits.exercices_chapitres WHERE exercice_id = %s", (exo["id"],))
        for chap_id in ids:
            db.execute(
                "INSERT INTO devoirsfaits.exercices_chapitres (exercice_id, chapitre_id) VALUES (%s, %s)",
                (exo["id"], chap_id),
            )
    print(f"Exercice {args.slug} rattaché à {len(ids)} chapitre(s).")


def cmd_set_chapitre_exercices(args):
    """Rattache en lot des exercices (motifs fnmatch sur le slug, niveau donné)
    à un ou plusieurs chapitres (remplace les liaisons existantes de chaque exercice)."""
    init_db()
    ids_chapitres = _resolve_chapitre_ids(args.niveau, args.chapitres)
    rows = query_db(
        """
        SELECT x.id, x.slug FROM devoirsfaits.exercices x
        JOIN devoirsfaits.niveaux n ON n.id = x.niveau_id
        WHERE n.nom = %s ORDER BY x.slug
        """,
        (args.niveau,),
    )
    exos = [
        r for r in rows
        if any(fnmatch.fnmatchcase(r["slug"], p) for p in args.motifs)
    ]
    if not exos:
        print("Aucun exercice ne correspond aux motifs donnés.")
        return
    with get_db() as db:
        for exo in exos:
            db.execute("DELETE FROM devoirsfaits.exercices_chapitres WHERE exercice_id = %s", (exo["id"],))
            for chap_id in ids_chapitres:
                db.execute(
                    "INSERT INTO devoirsfaits.exercices_chapitres (exercice_id, chapitre_id) VALUES (%s, %s)",
                    (exo["id"], chap_id),
                )
    print(f"{len(exos)} exercice(s) rattaché(s) à {len(ids_chapitres)} chapitre(s).")


def cmd_set_chapitre_feuille(args):
    """Rattache une feuille à un ou plusieurs chapitres (remplace les liaisons existantes).

    Les chapitres de la feuille sont hérités par tous ses exercices : dans le
    contexte construit pour un exercice, ils s'ajoutent à ceux rattachés
    directement à l'exercice.
    """
    init_db()
    feuille = query_one(
        """
        SELECT f.id, f.slug, n.nom AS niveau_nom FROM devoirsfaits.feuilles f
        JOIN devoirsfaits.niveaux n ON n.id = f.niveau_id
        WHERE f.slug = %s
        """,
        (args.feuille,),
    )
    if not feuille:
        sys.exit(f"Feuille {args.feuille} inconnue (créez-la avec add-feuille ou \\askmefeuille).")
    if feuille["niveau_nom"] != args.niveau:
        sys.exit(f"Feuille {args.feuille} : niveau {feuille['niveau_nom']}, pas {args.niveau}.")
    ids = _resolve_chapitre_ids(args.niveau, args.chapitres)
    with get_db() as db:
        db.execute("DELETE FROM devoirsfaits.feuilles_chapitres WHERE feuille_id = %s", (feuille["id"],))
        for chap_id in ids:
            db.execute(
                "INSERT INTO devoirsfaits.feuilles_chapitres (feuille_id, chapitre_id) VALUES (%s, %s)",
                (feuille["id"], chap_id),
            )
    print(f"Feuille {args.feuille} rattachée à {len(ids)} chapitre(s) (hérités par ses exercices).")


def cmd_add_feuille(args):
    init_db()
    niveau = query_one("SELECT id FROM devoirsfaits.niveaux WHERE nom = %s", (args.niveau,))
    if not niveau:
        sys.exit(f"Niveau {args.niveau} inconnu (cr\u00e9ez-le avec add-niveau).")
    with get_db() as db:
        db.execute(
            """
            INSERT INTO devoirsfaits.feuilles (niveau_id, slug, titre, type, ordre)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO UPDATE
            SET niveau_id = EXCLUDED.niveau_id, titre = EXCLUDED.titre, type = EXCLUDED.type,
                ordre = EXCLUDED.ordre
            """,
            (niveau["id"], args.slug, args.titre, args.type, args.ordre),
        )
    print(f"Feuille \u00ab {args.titre} \u00bb ({args.slug}, type {args.type}, ordre {args.ordre}) enregistr\u00e9e pour {args.niveau}.")


def cmd_set_feuille_ordre(args):
    """Définit l'ordre d'affichage d'une feuille (0 = défaut, négatif = avant les autres)."""
    init_db()
    feuille = query_one("SELECT id, slug, titre FROM devoirsfaits.feuilles WHERE slug = %s", (args.slug,))
    if not feuille:
        sys.exit(f"Feuille {args.slug} inconnue (créez-la avec add-feuille).")
    with get_db() as db:
        db.execute(
            "UPDATE devoirsfaits.feuilles SET ordre = %s WHERE id = %s",
            (args.ordre, feuille["id"]),
        )
    print(f"Ordre de « {feuille['titre']} » ({feuille['slug']}) réglé à {args.ordre}.")


def cmd_list_feuilles(args):
    if args.niveau:
        rows = query_db(
            """
            SELECT f.slug, f.titre, f.type, f.ordre, n.nom AS niveau, COUNT(x.id) AS nb_exercices
            FROM devoirsfaits.feuilles f
            JOIN devoirsfaits.niveaux n ON n.id = f.niveau_id
            LEFT JOIN devoirsfaits.exercices x ON x.feuille_id = f.id
            WHERE n.nom = %s
            GROUP BY f.id, n.nom ORDER BY f.ordre ASC, f.created_at DESC, f.id DESC
            """,
            (args.niveau,),
        )
    else:
        rows = query_db(
            """
            SELECT f.slug, f.titre, f.type, f.ordre, n.nom AS niveau, COUNT(x.id) AS nb_exercices
            FROM devoirsfaits.feuilles f
            JOIN devoirsfaits.niveaux n ON n.id = f.niveau_id
            LEFT JOIN devoirsfaits.exercices x ON x.feuille_id = f.id
            GROUP BY f.id, n.nom ORDER BY n.nom, f.ordre ASC, f.created_at DESC, f.id DESC
            """
        )
    if not rows:
        print("Aucune feuille.")
        return
    print(f"{'SLUG':<24} {'TYPE':<9} {'ORDRE':>5} {'NIVEAU':<8} {'EXOS':>4}  TITRE")
    for r in rows:
        print(f"{r['slug']:<24} {r['type']:<9} {r['ordre']:>5} {r['niveau']:<8} {r['nb_exercices']:>4}  {r['titre']}")


def cmd_set_feuille_exercice(args):
    """Rattache un exercice à une feuille (feuille vide = détacher)."""
    init_db()
    exo = query_one("SELECT id FROM devoirsfaits.exercices WHERE slug = %s", (args.slug,))
    if not exo:
        sys.exit(f"Exercice {args.slug} inconnu.")
    feuille_id = None
    if args.feuille:
        feuille = query_one(
            "SELECT id FROM devoirsfaits.feuilles WHERE slug = %s", (args.feuille,)
        )
        if not feuille:
            sys.exit(f"Feuille {args.feuille} inconnue (cr\u00e9ez-la avec add-feuille).")
        feuille_id = feuille["id"]
    with get_db() as db:
        db.execute(
            "UPDATE devoirsfaits.exercices SET feuille_id = %s WHERE id = %s",
            (feuille_id, exo["id"]),
        )
    if feuille_id:
        print(f"Exercice {args.slug} rattach\u00e9 \u00e0 la feuille {args.feuille}.")
    else:
        print(f"Exercice {args.slug} d\u00e9tach\u00e9 de toute feuille.")


def cmd_set_feuille_exercices(args):
    """Rattache en lot à une feuille les exercices dont le slug matche un motif fnmatch."""
    init_db()
    feuille = query_one(
        "SELECT id, slug, titre FROM devoirsfaits.feuilles WHERE slug = %s", (args.feuille,)
    )
    if not feuille:
        sys.exit(f"Feuille {args.feuille} inconnue (créez-la avec add-feuille ou \\askmefeuille).")
    rows = query_db("SELECT id, slug FROM devoirsfaits.exercices ORDER BY slug")
    ids = [
        r["id"] for r in rows
        if any(fnmatch.fnmatchcase(r["slug"], p) for p in args.patterns)
    ]
    if not ids:
        print("Aucun exercice ne correspond aux motifs donnés.")
        return
    with get_db() as db:
        for exo_id in ids:
            db.execute(
                "UPDATE devoirsfaits.exercices SET feuille_id = %s WHERE id = %s",
                (feuille["id"], exo_id),
            )
    print(f"{len(ids)} exercice(s) rattaché(s) à « {feuille['titre']} » ({feuille['slug']}).")


def cmd_del_exercices(args):
    """Supprime les exercices dont le slug matche un motif fnmatch,
    ainsi que leurs conversations et messages."""
    init_db()
    rows = query_db("SELECT id, slug, titre FROM devoirsfaits.exercices ORDER BY slug")
    matches = [
        r for r in rows
        if any(fnmatch.fnmatchcase(r["slug"], p) for p in args.patterns)
    ]
    if not matches:
        print("Aucun exercice ne correspond aux motifs donnés.")
        return
    print(f"{len(matches)} exercice(s) correspondant(s) :")
    for r in matches:
        print(f"  - {r['slug']}  {r['titre']}")
    if not args.yes:
        rep = input("Supprimer ces exercices et leurs conversations ? [o/N] ").strip().lower()
        if rep not in ("o", "oui", "y", "yes"):
            print("Annulé.")
            return
    ids = [r["id"] for r in matches]
    with get_db() as db:
        db.execute(
            """
            DELETE FROM devoirsfaits.messages m
            USING devoirsfaits.conversations c
            WHERE m.conversation_id = c.id AND c.exercice_id = ANY(%s)
            """,
            (ids,),
        )
        db.execute(
            "DELETE FROM devoirsfaits.conversations WHERE exercice_id = ANY(%s)",
            (ids,),
        )
        cur = db.execute(
            "DELETE FROM devoirsfaits.exercices WHERE id = ANY(%s)",
            (ids,),
        )
    print(f"{cur.rowcount} exercice(s) supprimé(s).")


def cmd_import_chapitres(args):
    """Importe tous les .txt d'un dossier : nom de fichier = titre du chapitre.
    Convention : les fichiers préfixés « transversal- » sont injectés pour tous
    les exercices ; les autres sont rattachables explicitement."""
    init_db()
    dossier = Path(args.dossier)
    if not dossier.is_dir():
        sys.exit(f"Dossier introuvable : {dossier}")
    fichiers = sorted(dossier.glob("*.txt"))
    if not fichiers:
        sys.exit("Aucun fichier .txt dans ce dossier.")
    for i, fic in enumerate(fichiers, start=1):
        titre = fic.stem
        transversal = titre.startswith("transversal-")
        if transversal:
            titre = titre[len("transversal-"):]
        args_chap = argparse.Namespace(
            niveau=args.niveau,
            titre=titre,
            contenu="",
            fichier=str(fic),
            ordre=i,
            transversal=transversal,
        )
        cmd_add_chapitre(args_chap)
    print(f"{len(fichiers)} chapitre(s) importé(s) pour {args.niveau}.")


def annee_scolaire_courante() -> str:
    """Année scolaire en cours : sept-janv -> N/N+1, févr-août -> N-1/N."""
    today = datetime.date.today()
    debut = today.year if today.month >= 9 else today.year - 1
    return f"{debut}-{debut + 1}"


def cmd_add_class(args):
    niveau = query_one("SELECT id FROM devoirsfaits.niveaux WHERE nom = %s", (args.niveau,))
    if not niveau:
        sys.exit(f"Niveau {args.niveau} inconnu (créez-le d'abord avec add-niveau).")
    with get_db() as db:
        db.execute(
            "INSERT INTO devoirsfaits.classes (nom, annee_scolaire, niveau_id) "
            "VALUES (%s, %s, %s) ON CONFLICT (nom) DO NOTHING",
            (args.classe, args.annee, niveau["id"]),
        )
    print(f"Classe {args.classe} créée ({args.annee}, niveau {args.niveau}).")


def _resolve_niveau_id(nom: str) -> int | None:
    return (query_one("SELECT id FROM devoirsfaits.niveaux WHERE nom = %s", (nom,)) or {}).get("id")


def cmd_add_exercice(args):
    niveau_id = _resolve_niveau_id(args.niveau)
    if not niveau_id:
        sys.exit(f"Niveau {args.niveau} inconnu (créez-le avec add-niveau).")
    exists = query_one("SELECT id FROM devoirsfaits.exercices WHERE slug = %s", (args.slug,))
    if exists:
        sys.exit(f"Exercice {args.slug} existe déjà.")

    def read_field(text, fichier):
        if text:
            return text
        if fichier:
            return Path(fichier).read_text(encoding="utf-8").strip()
        return input("Valeur: ").strip()

    enonce = read_field(args.enonce, args.fichier_enonce)
    correction = read_field(args.correction, args.fichier_correction)
    with get_db() as db:
        db.execute(
            "INSERT INTO devoirsfaits.exercices (niveau_id, slug, titre, enonce, correction) "
            "VALUES (%s, %s, %s, %s, %s)",
            (niveau_id, args.slug, args.titre, enonce, correction),
        )
    print(f"Exercice {args.slug} ({args.titre}) ajouté au niveau {args.niveau}.")


def cmd_add_student(args):
    classe = query_one("SELECT id FROM devoirsfaits.classes WHERE nom = %s", (args.classe,))
    if not classe:
        sys.exit(f"Classe {args.classe} inconnue.")
    exists = query_one("SELECT id FROM devoirsfaits.eleves WHERE login = %s", (args.login,))
    if exists:
        sys.exit(f"Login {args.login} déjà pris.")
    password = args.password or getpass.getpass(f"Mot de passe pour {args.prenom} {args.nom} : ")
    if len(password) < 4:
        sys.exit("Mot de passe trop court (min 4 caractères).")
    with get_db() as db:
        db.execute(
            "INSERT INTO devoirsfaits.eleves (classe_id, login, nom, prenom, password_hash) "
            "VALUES (%s, %s, %s, %s, %s)",
            (classe["id"], args.login, args.nom, args.prenom, hash_password(password)),
        )
    print(f"Élève {args.prenom} {args.nom} créé — login : {args.login}")


def cmd_add_prof(args):
    classe = query_one("SELECT id FROM devoirsfaits.classes WHERE nom = %s", (args.classe,))
    if not classe:
        sys.exit(f"Classe {args.classe} inconnue.")
    exists = query_one("SELECT id FROM devoirsfaits.eleves WHERE login = %s", (args.login,))
    if exists:
        sys.exit(f"Login {args.login} déjà pris.")
    password = args.password or getpass.getpass(f"Mot de passe pour {args.prenom} {args.nom} : ")
    if len(password) < 4:
        sys.exit("Mot de passe trop court (min 4 caractères).")
    with get_db() as db:
        db.execute(
            "INSERT INTO devoirsfaits.eleves (classe_id, login, nom, prenom, password_hash, est_prof) "
            "VALUES (%s, %s, %s, %s, %s, TRUE)",
            (classe["id"], args.login, args.nom, args.prenom, hash_password(password)),
        )
    print(f"Compte prof {args.prenom} {args.nom} créé — login : {args.login} (accès à tous les niveaux)")


def _random_password(length: int = 6) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def cmd_set_admin(args):
    """Donne le statut admin à un compte (--unset pour le retirer)."""
    eleve = query_one(
        "SELECT id, login, nom, prenom FROM devoirsfaits.eleves WHERE login = %s",
        (args.login,),
    )
    if not eleve:
        sys.exit(f"Login {args.login} inconnu.")
    val = False if args.unset else True
    with get_db() as db:
        db.execute(
            "UPDATE devoirsfaits.eleves SET est_admin = %s WHERE id = %s",
            (val, eleve["id"]),
        )
    print(f"{eleve['prenom']} {eleve['nom']} ({eleve['login']}) — est_admin = {val}")


def cmd_reset_password(args):
    eleve = query_one("SELECT id, login, nom, prenom FROM devoirsfaits.eleves WHERE login = %s", (args.login,))
    if not eleve:
        sys.exit(f"Login {args.login} inconnu.")
    password = _random_password()
    with get_db() as db:
        db.execute(
            "UPDATE devoirsfaits.eleves SET password_hash = %s WHERE id = %s",
            (hash_password(password), eleve["id"]),
        )
    print(f"{eleve['prenom']} {eleve['nom']} — login : {args.login} — mot de passe : {password}")


ELEVE_LINE_RE = re.compile(r"^(.*?);\s*([MF])\s*$")


def _login_from_name(nom_complet: str) -> str:
    parts = nom_complet.strip().split()
    prenom = parts[-1].lower()
    initiales = "".join(p[0].lower() for p in parts[:-1]) or "x"
    base = f"{prenom}.{initiales}"
    login = base
    suffix = 2
    while query_one("SELECT id FROM devoirsfaits.eleves WHERE login = %s", (login,)):
        login = f"{base}{suffix}"
        suffix += 1
    return login


def cmd_import_eleves(args):
    classe = query_one("SELECT id FROM devoirsfaits.classes WHERE nom = %s", (args.classe,))
    if not classe:
        sys.exit(f"Classe {args.classe} inconnue (créez-la d'abord avec add-class).")
    lines = [
        ln.strip()
        for ln in Path(args.fichier).read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    if not lines:
        sys.exit("Fichier vide.")
    niveau_nom = lines[0].strip()
    niveau_id = _resolve_niveau_id(niveau_nom)
    if not niveau_id:
        sys.exit(f"Niveau {niveau_nom} inconnu (créez-le avec add-niveau).")
    rows = []
    for ln in lines[1:]:
        m = ELEVE_LINE_RE.match(ln)
        if not m:
            print(f"⚠ ligne ignorée (format inattendu) : {ln}")
            continue
        nom_complet = re.sub(r"\s+", " ", m.group(1).strip())
        rows.append(nom_complet)
    if not rows:
        sys.exit("Aucun élève trouvé dans le fichier.")

    created, skipped = 0, 0
    with get_db() as db:
        for nom_complet in rows:
            login = _login_from_name(nom_complet)
            exists = query_one(
                "SELECT id FROM devoirsfaits.eleves WHERE login = %s", (login,)
            )
            if exists:
                print(f"⚠ {login} existe déjà — {nom_complet} ignoré")
                skipped += 1
                continue
            parts = nom_complet.split()
            prenom, nom = parts[-1], " ".join(parts[:-1])
            password = login
            db.execute(
                "INSERT INTO devoirsfaits.eleves (classe_id, login, nom, prenom, password_hash) "
                "VALUES (%s, %s, %s, %s, %s)",
                (classe["id"], login, nom, prenom, hash_password(password)),
            )
            created += 1
    print(f"Import terminé : {created} élève(s) créé(s), {skipped} ignoré(s). "
          f"Mot de passe initial = login (à faire changer).")


def cmd_list_students(args):
    rows = query_db(
        """
        SELECT e.login, e.prenom, e.nom, e.est_prof, c.nom AS classe
        FROM devoirsfaits.eleves e JOIN devoirsfaits.classes c ON c.id = e.classe_id
        ORDER BY c.nom, e.nom
        """
    )
    if not rows:
        print("Aucun élève.")
        return
    print(f"{'LOGIN':<20} {'CLASSE':<8} NOM")
    for r in rows:
        print(f"{r['login']:<20} {r['classe']:<8} {'[prof] ' if r['est_prof'] else ''}{r['prenom']} {r['nom']}")


def cmd_list_exercices(args):
    rows = query_db(
        """
        SELECT x.slug, x.titre, n.nom AS niveau
        FROM devoirsfaits.exercices x JOIN devoirsfaits.niveaux n ON n.id = x.niveau_id
        ORDER BY n.nom, x.slug
        """
    )
    if not rows:
        print("Aucun exercice.")
        return
    print(f"{'SLUG':<28} {'NIVEAU':<10} TITRE")
    for r in rows:
        print(f"{r['slug']:<28} {r['niveau']:<10} {r['titre']}")


def _read_tex_for_sync(fichier: str) -> str:
    content, encoding = decode_tex_bytes(Path(fichier).read_bytes())
    if encoding != "utf-8":
        print(
            f"Encodage {encoding} détecté dans {fichier} : "
            "conversion en UTF-8 pour la synchronisation.",
            file=sys.stderr,
        )
    return content


def _render_paths(
    fichiers: list[str],
    exo_envs: tuple[str, ...],
    dpi: int,
) -> dict[str, list[bytes]]:
    from cli.latex_render import RenderError, render_tex_file

    rendus: dict[str, list[bytes]] = {}
    for fichier in fichiers:
        try:
            current = render_tex_file(fichier, env_names=exo_envs, dpi=dpi)
        except (RenderError, OSError, UnicodeError) as exc:
            sys.exit(f"Rendu PDF impossible pour {fichier} : {exc}")
        for slug, images in current.items():
            if slug in rendus:
                sys.exit(f"Slug dupliqué dans les fichiers synchronisés : {slug}")
            rendus[slug] = images
    return rendus


def cmd_sync(args):
    """Synchronise les exercices depuis des fichiers .tex (accès direct à la base)."""
    exo_envs = tuple(args.exo_env or DEFAULT_EXO_ENVS)
    rendus = (
        _render_paths(args.fichiers, exo_envs, args.render_dpi)
        if getattr(args, "render", False)
        else None
    )
    fichiers = []
    for fichier in args.fichiers:
        if not Path(fichier).exists():
            sys.exit(f"Fichier introuvable : {fichier}")
        fichiers.append((fichier, _read_tex_for_sync(fichier)))
    try:
        result = sync_tex_files(
            fichiers,
            niveau=args.niveau,
            exo_envs=exo_envs,
            rendus=rendus,
        )
    except psycopg.OperationalError:
        sys.exit(
            "Base injoignable depuis ce poste (DATABASE_URL). En architecture "
            "conteneurisée (base en private network), utilisez plutôt :\n"
            "  python cli/manage.py sync-remote https://assistant.votredomaine.fr "
            "feuille.tex corrige.tex --login <compte-prof>"
        )
    if result.get("error"):
        sys.exit(result["error"])
    for slug in result["ignored"]:
        print(f"\u26a0 {slug} — ignoré")
    for f in result.get("feuilles", []):
        print(f"📄 feuille « {f['titre']} » ({f['slug']}, type {f['type']})")
    print(f"Sync terminé : {result['created']} créé(s), {result['updated']} mis à jour.")
    if getattr(args, "render", False):
        print(f"Rendus PDF : {result.get('rendus', 0)} page(s) PNG synchronisée(s).")


def cmd_sync_remote(args):
    """Synchronise via l'API du serveur déployé (aucun accès direct à la base requis)."""
    import httpx

    base = args.url.rstrip("/")
    exo_envs = tuple(args.exo_env or DEFAULT_EXO_ENVS)
    rendus = (
        _render_paths(args.fichiers, exo_envs, args.render_dpi)
        if getattr(args, "render", False)
        else None
    )
    fichiers = []
    for f in args.fichiers:
        if not Path(f).exists():
            sys.exit(f"Fichier introuvable : {f}")
        fichiers.append((Path(f).name, _read_tex_for_sync(f).encode("utf-8")))
    password = args.password or getpass.getpass(f"Mot de passe pour {args.login} : ")
    with httpx.Client(base_url=base, follow_redirects=True, timeout=120) as client:
        r = client.post(
            "/login",
            data={"login_name": args.login, "password": password, "next": "/e/libre"},
        )
        if r.status_code != 200:
            sys.exit(
                "Échec de connexion (vérifiez l'URL, le login et le mot de passe "
                "d'un compte enseignant)."
            )
        files = [("fichiers", (name, content, "text/plain; charset=utf-8")) for name, content in fichiers]
        data = {}
        if args.niveau:
            data["niveau"] = args.niveau
        if args.exo_env:
            data["exo_env"] = args.exo_env
        if rendus is not None:
            manifest: dict[str, list[str]] = {}
            for slug_index, (slug, images) in enumerate(rendus.items()):
                names = []
                for position, content in enumerate(images):
                    name = f"rendu-{slug_index}-{position}.png"
                    names.append(name)
                    files.append(("rendus", (name, content, "image/png")))
                manifest[slug] = names
            data["rendus_manifest"] = json.dumps(manifest, ensure_ascii=False)
        r = client.post("/api/sync", files=files, data=data, timeout=300)
    if r.status_code == 401:
        sys.exit("Non authentifié.")
    if r.status_code == 403:
        sys.exit("Réservé aux comptes enseignants (est_prof).")
    if r.status_code != 200:
        sys.exit(f"Erreur {r.status_code} : {r.text[:300]}")
    res = r.json()
    for slug in res.get("ignored", []):
        print(f"\u26a0 {slug} — ignoré")
    for f in res.get("feuilles", []):
        print(f"📄 feuille « {f['titre']} » ({f['slug']}, type {f['type']})")
    print(f"Sync terminé : {res.get('created', 0)} créé(s), {res.get('updated', 0)} mis à jour.")
    if getattr(args, "render", False):
        print(f"Rendus PDF : {res.get('rendus', 0)} page(s) PNG synchronisée(s).")


def cmd_seed_demo(args):
    init_db()
    programme_3e = (
        "Programme de mathématiques 3e (2025-2026) :\n"
        "- Nombres et calculs : puissances, notation scientifique, arithmétique (diviseurs, PGCD), fractions.\n"
        "- Calcul littéral : développements, factorisations, équations du premier degré.\n"
        "- Géométrie : théorème de Thalès, trigonométrie, angles inscrits.\n"
        "- Fonctions : notions de fonction, fonctions affines et linéaires.\n"
        "- Statistiques et probabilités."
    )
    with get_db() as db:
        db.execute(
            "INSERT INTO devoirsfaits.niveaux (nom, programme) VALUES (%s, %s) "
            "ON CONFLICT (nom) DO NOTHING",
            ("3e", programme_3e),
        )
        db.execute(
            "INSERT INTO devoirsfaits.niveaux (nom, programme) VALUES (%s, %s) "
            "ON CONFLICT (nom) DO NOTHING",
            ("4e", "Programme de mathématiques 4e (2025-2026) : fractions, Pythagore, calcul littéral."),
        )
        db.execute(
            "INSERT INTO devoirsfaits.classes (nom, annee_scolaire, niveau_id) "
            "SELECT %s, %s, id FROM devoirsfaits.niveaux WHERE nom = '3e' "
            "ON CONFLICT (nom) DO NOTHING",
            ("3A", "2025-2026"),
        )
        db.execute(
            "INSERT INTO devoirsfaits.classes (nom, annee_scolaire, niveau_id) "
            "SELECT %s, %s, id FROM devoirsfaits.niveaux WHERE nom = '4e' "
            "ON CONFLICT (nom) DO NOTHING",
            ("4B", "2025-2026"),
        )
        niveau_id = db.execute(
            "SELECT id FROM devoirsfaits.niveaux WHERE nom = '3e'"
        ).fetchone()["id"]
        db.execute(
            "INSERT INTO devoirsfaits.exercices (niveau_id, slug, titre, enonce, correction) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (slug) DO NOTHING",
            (
                niveau_id,
                "ex-pgcd-01",
                "PGCD - Exercice 1",
                "Déterminer le PGCD de 120 et 84. En déduire la forme irréductible de la fraction 84/120.",
                (
                    "1) On décompose en facteurs premiers : 120 = 2³ × 3 × 5 et 84 = 2² × 3 × 7.\n"
                    "2) Le PGCD est le produit des facteurs premiers communs avec le plus petit exposant : "
                    "PGCD(120, 84) = 2² × 3 = 12.\n"
                    "3) On simplifie : 84/120 = (84 ÷ 12)/(120 ÷ 12) = 7/10."
                ),
            ),
        )
        db.execute(
            "INSERT INTO devoirsfaits.exercices (niveau_id, slug, titre, enonce, correction) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (slug) DO NOTHING",
            (
                niveau_id,
                "ex-thales-01",
                "Thalès - Exercice 1",
                "Les droites (BC) et (DE) sont parallèles. On donne AB = 4 cm, AC = 6 cm, AD = 6 cm. Calculer AE.",
                (
                    "1) Les droites (BC) et (DE) sont parallèles, les points A, B, D et A, C, E sont alignés "
                    "dans le même ordre : d'après le théorème de Thalès, AB/AD = AC/AE.\n"
                    "2) On remplace : 4/6 = 6/AE.\n"
                    "3) Donc AE = (6 × 6)/4 = 9. AE mesure 9 cm."
                ),
            ),
        )
        classe_id = db.execute(
            "SELECT id FROM devoirsfaits.classes WHERE nom = '3A'"
        ).fetchone()["id"]
        db.execute(
            "INSERT INTO devoirsfaits.eleves (classe_id, login, nom, prenom, password_hash) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (login) DO NOTHING",
            (classe_id, "lucie.d", "Dupont", "Lucie", hash_password("demo1234")),
        )
        db.execute(
            "INSERT INTO devoirsfaits.eleves (classe_id, login, nom, prenom, password_hash) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (login) DO NOTHING",
            (classe_id, "hugo.m", "Martin", "Hugo", hash_password("demo1234")),
        )
    print("Données de démo prêtes : niveaux 3e/4e, classes 3A et 4B, exercices ex-pgcd-01 "
          "et ex-thales-01, élèves lucie.d / hugo.m (mdp : demo1234).")


_REPONSE_COLUMNS = (
    "x.id, x.slug, n.nom AS niveau, x.titre, x.enonce, x.correction, "
    "x.reponse_finale, x.methode, x.etapes, x.statut"
)


def _reponse_rows(where: str = "", params: tuple = ()) -> list[dict]:
    sql = (
        f"SELECT {_REPONSE_COLUMNS} FROM devoirsfaits.exercices x "
        "JOIN devoirsfaits.niveaux n ON n.id = x.niveau_id"
    )
    if where:
        sql += f" WHERE {where}"
    sql += " ORDER BY n.nom, x.slug"
    return query_db(sql, params)


def _reponse_dict(r: dict) -> dict:
    row = dict(r)
    try:
        row["etapes"] = json.loads(row["etapes"]) if row.get("etapes") else []
    except (TypeError, json.JSONDecodeError):
        row["etapes"] = []
    return row


def cmd_gen_reponses(args):
    """Génère en lot reponse_finale/methode/etapes via Mistral (statut 'brouillon')."""
    if not settings.MISTRAL_API_KEY:
        sys.exit("MISTRAL_API_KEY non configurée (.env).")
    from openai import OpenAI

    client = OpenAI(api_key=settings.MISTRAL_API_KEY, base_url=settings.MISTRAL_BASE_URL)
    cond, params = [], []
    if args.niveau:
        cond.append("n.nom = %s")
        params.append(args.niveau)
    if args.slug:
        cond.append("x.slug = %s")
        params.append(args.slug)
    if not args.force:
        cond.append("x.reponse_finale IS NULL")
    rows = _reponse_rows(" AND ".join(cond), tuple(params))
    if args.limit:
        rows = rows[: args.limit]
    if not rows:
        print("Aucun exercice à traiter.")
        return
    ok, ko = 0, 0
    for r in rows:
        exo = dict(r)
        try:
            resp = client.chat.completions.create(
                model=args.model,
                messages=build_generation_messages(exo),
                response_format={"type": "json_object"},
                **mistral_completion_parameters(
                    args.model, temperature=0.2, max_tokens=1200
                ),
            )
            raw = resp.choices[0].message.content or ""
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                m = re.search(r"\{[\s\S]*\}", raw)
                payload = json.loads(m.group(0)) if m else None
            if payload is None:
                raise ValueError("aucun objet JSON dans la réponse du modèle")
            errors = validate_generation_payload(payload)
            if errors:
                print(f"✗ {r['slug']} : {'; '.join(errors)}")
                ko += 1
                continue
            data = normalize_generation_payload(payload)
            with get_db() as db:
                db.execute(
                    "UPDATE devoirsfaits.exercices SET reponse_finale = %s, methode = %s, "
                    "etapes = %s, statut = 'brouillon' WHERE id = %s",
                    (data["reponse_finale"], data["methode"], data["etapes"], r["id"]),
                )
            print(f"✓ {r['slug']} → brouillon ({len(json.loads(data['etapes']))} étapes)")
            ok += 1
        except Exception as e:
            print(f"✗ {r['slug']} : erreur ({e})")
            ko += 1
    print(f"Terminé : {ok} généré(s) en brouillon, {ko} échec(s). "
          "Relecture humaine requise : export-reponses puis import-reponses.")
    if args.out and ok:
        cmd_export_reponses(argparse.Namespace(out=args.out, statut="brouillon"))


def cmd_export_reponses(args):
    """Exporte les réponses de référence (JSON ou CSV) pour relecture humaine."""
    if args.statut == "all":
        rows = _reponse_rows()
    else:
        rows = _reponse_rows("x.statut = %s", (args.statut,))
    if not rows:
        print(f"Aucun exercice au statut '{args.statut}'.")
        return
    out = Path(args.out)
    items = [_reponse_dict(r) for r in rows]
    if out.suffix.lower() == ".csv":
        with out.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(
                f,
                fieldnames=["slug", "niveau", "titre", "enonce", "correction",
                            "reponse_finale", "methode", "etapes", "statut"],
                delimiter=";",
            )
            w.writeheader()
            for it in items:
                it["etapes"] = json.dumps(it["etapes"], ensure_ascii=False)
                w.writerow(it)
    else:
        out.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(items)} exercice(s) exporté(s) vers {out} (statut={args.statut}).")


def cmd_import_reponses(args):
    """Importe un export relu par un humain et passe le statut à 'valide'."""
    data = json.loads(Path(args.fichier).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("exercices") or [data]
    if not isinstance(data, list):
        sys.exit("Format inattendu : liste d'objets attendue.")
    ok, ko = 0, 0
    with get_db() as db:
        for item in data:
            slug = (item.get("slug") or "").strip() if isinstance(item, dict) else ""
            if not slug:
                print("✗ entrée sans slug ignorée")
                ko += 1
                continue
            errors = validate_generation_payload(item)
            if item.get("statut") == "valide":
                errors.append("statut déjà 'valide' dans le fichier (attendu 'brouillon')")
            if errors:
                print(f"✗ {slug} : {'; '.join(errors)}")
                ko += 1
                continue
            norm = normalize_generation_payload(item)
            cur = db.execute(
                "UPDATE devoirsfaits.exercices SET reponse_finale = %s, methode = %s, "
                "etapes = %s, statut = 'valide' WHERE slug = %s",
                (norm["reponse_finale"], norm["methode"], norm["etapes"], slug),
            )
            if cur.rowcount == 0:
                print(f"✗ {slug} : exercice inconnu")
                ko += 1
            else:
                print(f"✓ {slug} → validé")
                ok += 1
    print(f"Import terminé : {ok} validé(s), {ko} ignoré(s).")


def main():
    parser = argparse.ArgumentParser(description="Gestion exo")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("add-niveau", help="Créer un niveau (ex: 2nde, tsti2d)")
    p.add_argument("niveau")
    p.add_argument("--programme", default="")
    p.set_defaults(fn=cmd_add_niveau)

    p = sub.add_parser("set-programme", help="Définir le programme d'un niveau")
    p.add_argument("niveau")
    p.add_argument("--programme", default="")
    p.add_argument("--fichier", help="Fichier texte contenant le programme")
    p.set_defaults(fn=cmd_set_programme)

    p = sub.add_parser("add-chapitre", help="Ajouter/mettre à jour un chapitre de programme")
    p.add_argument("niveau")
    p.add_argument("titre")
    p.add_argument("--contenu", default="")
    p.add_argument("--fichier", help="Fichier texte contenant le chapitre")
    p.add_argument("--ordre", type=int, default=0)
    p.add_argument("--transversal", action="store_true", help="Chapitre injecté pour tous les exercices")
    p.set_defaults(fn=cmd_add_chapitre)

    p = sub.add_parser("import-chapitres", help="Importer tous les fichiers .txt d'un dossier comme chapitres")
    p.add_argument("niveau")
    p.add_argument("dossier")
    p.set_defaults(fn=cmd_import_chapitres)

    p = sub.add_parser("list-chapitres", help="Lister les chapitres de programme")
    p.set_defaults(fn=cmd_list_chapitres)

    p = sub.add_parser("set-chapitre-exercice", help="Rattacher un exercice à un ou plusieurs chapitres")
    p.add_argument("slug")
    p.add_argument("niveau")
    p.add_argument("chapitres", nargs="+")
    p.set_defaults(fn=cmd_set_chapitre_exercice)

    p = sub.add_parser("set-chapitre-exercices", help="Rattacher en lot des exercices (motifs fnmatch sur le slug) à des chapitres")
    p.add_argument("niveau")
    p.add_argument("chapitres", nargs="+")
    p.add_argument("--motifs", nargs="+", required=True, help="Motifs fnmatch sur les slugs, ex: 'dm3-*'")
    p.set_defaults(fn=cmd_set_chapitre_exercices)

    p = sub.add_parser("set-chapitre-feuille", help="Rattacher une feuille à des chapitres (hérités par tous ses exercices)")
    p.add_argument("feuille")
    p.add_argument("niveau")
    p.add_argument("chapitres", nargs="+")
    p.set_defaults(fn=cmd_set_chapitre_feuille)

    p = sub.add_parser("add-feuille", help="Cr\u00e9er une feuille d'exercices (feuille/DM/interro)")
    p.add_argument("niveau")
    p.add_argument("slug")
    p.add_argument("--titre", required=True)
    p.add_argument("--type", default="feuille", choices=["feuille", "dm", "interro", "autre"])
    p.add_argument("--ordre", type=int, default=0,
                   help="Ordre d'affichage (0 = défaut, négatif = affiché avant les autres)")
    p.set_defaults(fn=cmd_add_feuille)

    p = sub.add_parser("set-feuille-ordre", help="Changer l'ordre d'affichage d'une feuille (0 = défaut, négatif = avant)")
    p.add_argument("slug")
    p.add_argument("ordre", type=int)
    p.set_defaults(fn=cmd_set_feuille_ordre)

    p = sub.add_parser("list-feuilles", help="Lister les feuilles et leur nombre d'exercices")
    p.add_argument("--niveau")
    p.set_defaults(fn=cmd_list_feuilles)

    p = sub.add_parser("set-feuille-exercice", help="Rattacher un exercice \u00e0 une feuille (feuille omise = d\u00e9tacher)")
    p.add_argument("slug")
    p.add_argument("feuille", nargs="?")
    p.set_defaults(fn=cmd_set_feuille_exercice)

    p = sub.add_parser("set-feuille-exercices", help="Rattacher en lot des exercices à une feuille (motifs fnmatch sur le slug, ex: 'dm3-*')")
    p.add_argument("feuille")
    p.add_argument("patterns", nargs="+")
    p.set_defaults(fn=cmd_set_feuille_exercices)

    p = sub.add_parser("add-class", help="Créer une classe rattachée à un niveau")
    p.add_argument("classe")
    p.add_argument("--niveau", required=True, help="Niveau (ex: 2nde)")
    p.add_argument("--annee", default=annee_scolaire_courante(),
                   help="Par défaut : année scolaire en cours")
    p.set_defaults(fn=cmd_add_class)

    p = sub.add_parser("add-exercice", help="Ajouter un exercice à un niveau")
    p.add_argument("niveau")
    p.add_argument("slug", help="Identifiant unique, ex: ex-pgcd-01")
    p.add_argument("--titre", required=True)
    p.add_argument("--enonce", default="")
    p.add_argument("--fichier-enonce")
    p.add_argument("--correction", default="")
    p.add_argument("--fichier-correction")
    p.set_defaults(fn=cmd_add_exercice)

    p = sub.add_parser("add-student", help="Créer un compte élève")
    p.add_argument("classe")
    p.add_argument("nom")
    p.add_argument("prenom")
    p.add_argument("--login", required=True)
    p.add_argument("--password", help="Sinon, demandé interactivement")
    p.set_defaults(fn=cmd_add_student)

    p = sub.add_parser("add-prof", help="Créer un compte enseignant (accès aux exercices de tous les niveaux)")
    p.add_argument("classe", help="Classe de rattachement (doit exister)")
    p.add_argument("nom")
    p.add_argument("prenom")
    p.add_argument("--login", required=True)
    p.add_argument("--password", help="Sinon, demandé interactivement")
    p.set_defaults(fn=cmd_add_prof)

    p = sub.add_parser("set-admin", help="Donner le statut admin à un compte (--unset pour retirer)")
    p.add_argument("login")
    p.add_argument("--unset", action="store_true", help="Retirer le statut admin au lieu de le donner")
    p.set_defaults(fn=cmd_set_admin)

    p = sub.add_parser("reset-password", help="Réinitialiser le mot de passe d'un élève (génère 6 caractères aléatoires)")
    p.add_argument("login")
    p.set_defaults(fn=cmd_reset_password)
    p = sub.add_parser("import-eleves", help="Importer une classe depuis un fichier eleves.txt")
    p.add_argument("classe", help="Classe cible (doit exister)")
    p.add_argument("fichier", help="Fichier eleves.txt (1re ligne = niveau)")
    p.set_defaults(fn=cmd_import_eleves)

    p = sub.add_parser("list-students", help="Lister les élèves")
    p.set_defaults(fn=cmd_list_students)

    p = sub.add_parser("list-exercices", help="Lister les exercices")
    p.set_defaults(fn=cmd_list_exercices)

    p = sub.add_parser("del-exercices", help="Supprimer les exercices dont le slug matche les motifs (fnmatch, ex: 'valeur-absolue-*')")
    p.add_argument("patterns", nargs="+")
    p.add_argument("--yes", action="store_true", help="Ne pas demander de confirmation")
    p.set_defaults(fn=cmd_del_exercices)

    p = sub.add_parser("sync", help="Synchroniser les exercices depuis des fichiers .tex")
    p.add_argument("fichiers", nargs="+", help="Fichiers .tex (feuille + corrigé)")
    p.add_argument("--niveau", help="Niveau par défaut pour les \\begin{exo}[slug] sans \\askmeniveau")
    p.add_argument("--exo-env", nargs="*", default=[], help="Noms des environnements exo à extraire (défaut : exo exercice Exo)")
    p.add_argument("--render", action="store_true", help="Compiler les exercices en PNG fidèles au PDF et les synchroniser")
    p.add_argument("--render-dpi", type=int, default=150, help="Résolution des PNG (72 à 300, défaut : 150)")
    p.set_defaults(fn=cmd_sync)

    p = sub.add_parser("sync-remote", help="Synchroniser via l'API du serveur déployé (compte prof requis, aucun accès direct à la base)")
    p.add_argument("url", help="URL de l'assistant déployé, ex: https://assistant.votredomaine.fr")
    p.add_argument("fichiers", nargs="+", help="Fichiers .tex (feuille + corrigé)")
    p.add_argument("--login", required=True, help="Login d'un compte enseignant")
    p.add_argument("--password", help="Sinon demandé interactivement")
    p.add_argument("--niveau", help="Niveau par défaut pour les \\begin{exo}[slug] sans \\askmeniveau")
    p.add_argument("--exo-env", nargs="*", default=[], help="Noms des environnements exo à extraire (défaut : exo exercice Exo)")
    p.add_argument("--render", action="store_true", help="Compiler les exercices en PNG fidèles au PDF et les synchroniser")
    p.add_argument("--render-dpi", type=int, default=150, help="Résolution des PNG (72 à 300, défaut : 150)")
    p.set_defaults(fn=cmd_sync_remote)

    p = sub.add_parser("gen-reponses", help="Générer en lot reponse_finale/methode/etapes via Mistral (statut brouillon)")
    p.add_argument("--niveau", help="Restreindre à un niveau")
    p.add_argument("--slug", help="Restreindre à un exercice")
    p.add_argument("--limit", type=int, default=0, help="Nombre max d'exercices traités")
    p.add_argument("--force", action="store_true", help="Regénérer même si une réponse existe déjà")
    p.add_argument("--model", default=settings.MISTRAL_MODEL)
    p.add_argument("--out", help="Exporter aussi les brouillons générés vers ce fichier (JSON/CSV)")
    p.set_defaults(fn=cmd_gen_reponses)

    p = sub.add_parser("export-reponses", help="Exporter les réponses de référence pour relecture (JSON ou CSV)")
    p.add_argument("--out", required=True, help="Fichier de sortie (.json ou .csv)")
    p.add_argument("--statut", default="brouillon", choices=["brouillon", "valide", "all"])
    p.set_defaults(fn=cmd_export_reponses)

    p = sub.add_parser("import-reponses", help="Importer un export relu par un humain (statut passe à 'valide')")
    p.add_argument("fichier", help="Fichier JSON exporté puis relu/corrigé")
    p.set_defaults(fn=cmd_import_reponses)

    p = sub.add_parser("seed-demo", help="Données de démonstration")
    p.set_defaults(fn=cmd_seed_demo)

    args = parser.parse_args()
    init_db()
    args.fn(args)


if __name__ == "__main__":
    main()
