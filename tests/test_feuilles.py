"""Tests du catalogue de feuilles : extraction \\askmefeuille et routes / + /f/{slug}
(sans base de données : accès DB bouchonnés)."""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app
from app.routes import chat as chat_routes
from app.sync import feuille_depuis_nom_fichier, resolve_feuille
from cli.latex_extract import extract_feuille

ELEVE = {
    "id": 1, "login": "lea.d", "prenom": "Léa", "nom": "Dupont",
    "classe_nom": "3A", "classe_id": 1, "niveau_id": 1, "niveau_nom": "3e",
    "annee_scolaire": "2025-2026", "programme": "programme 3e", "est_prof": False,
}
PROF = {**ELEVE, "id": 9, "login": "prof", "est_prof": True}

FEUILLE = {
    "id": 5, "slug": "feuille-pgcd", "titre": "Feuille PGCD", "type": "feuille",
    "niveau_id": 1, "niveau_nom": "3e",
}


# --- extraction LaTeX -------------------------------------------------------

def test_extract_feuille_sans_marqueur():
    assert extract_feuille("\\begin{askme}{ex-1}{Exercice 1}{3e}...\\end{askme}") is None


def test_extract_feuille_type_par_defaut():
    f = extract_feuille("\\askmefeuille{feuille-pgcd}{Feuille PGCD}\n\\begin{exo}[ex-1]")
    assert f == {"slug": "feuille-pgcd", "titre": "Feuille PGCD", "type": "feuille"}


def test_extract_feuille_type_dm():
    f = extract_feuille("\\askmefeuille[dm]{dm-3}{DM n°3}")
    assert f["type"] == "dm" and f["slug"] == "dm-3" and f["titre"] == "DM n°3"


def test_extract_feuille_type_inconnu_devient_autre():
    f = extract_feuille("\\askmefeuille[oral]{oral-1}{Oral}")
    assert f["type"] == "autre"


def test_extract_feuille_slug_vide_ignore():
    assert extract_feuille("\\askmefeuille{}{Sans slug}") is None


# --- groupement par nom de fichier (repli sans marqueur) --------------------

def test_feuille_depuis_nom_fichier_dm():
    f = feuille_depuis_nom_fichier("DM 3 - Suites arithmétiques.tex")
    assert f == {"slug": "dm-3-suites-arithmetiques", "titre": "DM 3 - Suites arithmétiques", "type": "dm"}


def test_feuille_depuis_nom_fichier_interro():
    f = feuille_depuis_nom_fichier("Interro 2.tex")
    assert f["type"] == "interro" and f["slug"] == "interro-2"


def test_feuille_depuis_nom_fichier_feuille_par_defaut():
    f = feuille_depuis_nom_fichier("Feuille 12.tex")
    assert f["type"] == "feuille" and f["slug"] == "feuille-12"


def test_feuille_depuis_nom_fichier_dm_exige_un_mot_entier():
    # « admet » contient « dm » mais ne doit pas être pris pour un DM
    assert feuille_depuis_nom_fichier("admet.tex")["type"] == "feuille"


def test_resolve_feuille_marqueur_explicite_prioritaire():
    content = "\\askmefeuille[dm]{dm-3}{DM n°3}\n\\begin{exo}[ex-1]"
    f = resolve_feuille("feuille-12.tex", content, nb_exos=1)
    assert f["slug"] == "dm-3" and f["type"] == "dm"


def test_resolve_feuille_repli_nom_fichier_si_exos():
    f = resolve_feuille("DM 3.tex", "\\begin{exo}[ex-1]", nb_exos=1)
    assert f["slug"] == "dm-3" and f["type"] == "dm"


def test_resolve_feuille_aucune_feuille_si_pas_d_exo():
    # un simple fichier corrigé ne doit pas créer de feuille vide
    assert resolve_feuille("corrige.tex", "\\begin{askmecorrection}{ex-1}...", nb_exos=0) is None


# --- route / (catalogue) -----------------------------------------------------

def _patch_catalog(monkeypatch, eleve, feuilles, seuls):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: eleve)
    monkeypatch.setattr(chat_routes, "_get_feuilles_catalog", lambda e: feuilles)
    monkeypatch.setattr(chat_routes, "_get_exercices_sans_feuille", lambda e: seuls)


def test_home_anonyme_affiche_login(monkeypatch):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: None)
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "Se connecter" in r.text
    assert 'value="/"' in r.text


def test_home_eleve_voit_ses_feuilles(monkeypatch):
    feuilles = [dict(FEUILLE, type_label="Feuille",
                     exercices=[{"slug": "ex-pgcd-01", "titre": "Exercice 1"}])]
    seuls = [{"slug": "ex-libre-1", "titre": "Exercice isolé"}]
    _patch_catalog(monkeypatch, ELEVE, feuilles, seuls)
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "Bonjour Léa" in r.text
    assert "Feuille PGCD" in r.text
    assert "/f/feuille-pgcd" in r.text
    assert "Exercice isolé" in r.text
    assert "/e/libre" in r.text


def test_home_sans_aucune_feuille(monkeypatch):
    _patch_catalog(monkeypatch, ELEVE, [], [])
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert "Aucune feuille" in r.text


# --- route /f/{slug} (détail d'une feuille) ---------------------------------

def _patch_feuille(monkeypatch, eleve, feuille, exos):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: eleve)
    monkeypatch.setattr(chat_routes, "_get_feuille", lambda slug: feuille if feuille and slug == feuille["slug"] else None)
    monkeypatch.setattr(
        chat_routes, "query_db", lambda sql, params=(): exos
    )


def test_feuille_page_ok(monkeypatch):
    exos = [{"slug": "ex-pgcd-01", "titre": "Exercice 1"}]
    _patch_feuille(monkeypatch, ELEVE, dict(FEUILLE), exos)
    client = TestClient(app)
    r = client.get("/f/feuille-pgcd")
    assert r.status_code == 200
    assert "Feuille PGCD" in r.text
    assert "/e/ex-pgcd-01" in r.text
    assert 'href="/"' in r.text


def test_feuille_inconnue_404(monkeypatch):
    _patch_feuille(monkeypatch, ELEVE, None, [])
    client = TestClient(app)
    r = client.get("/f/inconnue")
    assert r.status_code == 404


def test_feuille_autre_niveau_interdite_403(monkeypatch):
    autre = dict(FEUILLE, niveau_id=2)
    _patch_feuille(monkeypatch, ELEVE, autre, [])
    client = TestClient(app)
    r = client.get("/f/feuille-pgcd")
    assert r.status_code == 403


def test_feuille_autre_niveau_autorisee_au_prof(monkeypatch):
    autre = dict(FEUILLE, niveau_id=2)
    _patch_feuille(monkeypatch, PROF, autre, [])
    client = TestClient(app)
    r = client.get("/f/feuille-pgcd")
    assert r.status_code == 200


def test_feuille_anonyme_affiche_login(monkeypatch):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: None)
    client = TestClient(app)
    r = client.get("/f/feuille-pgcd")
    assert r.status_code == 200
    assert "Se connecter" in r.text
    assert 'value="/f/feuille-pgcd"' in r.text


# --- ordre d'affichage des feuilles -----------------------------------------

def test_catalog_trie_par_ordre_puis_date(monkeypatch):
    captured = {}

    def fake_query_db(sql, params=()):
        captured.setdefault("sql", []).append(sql)
        return []

    monkeypatch.setattr(chat_routes, "query_db", fake_query_db)
    chat_routes._get_feuilles_catalog(PROF)
    chat_routes._get_feuilles_catalog(ELEVE)
    sql_prof, sql_eleve = captured["sql"]
    assert "ORDER BY n.nom, f.ordre ASC, f.created_at DESC, f.id DESC" in sql_prof
    assert "ORDER BY f.ordre ASC, f.created_at DESC, f.id DESC" in sql_eleve


def test_catalog_admin_voit_tous_les_niveaux(monkeypatch):
    captured = {}

    def fake_query_db(sql, params=()):
        captured.setdefault("sql", []).append(sql)
        return []

    monkeypatch.setattr(chat_routes, "query_db", fake_query_db)
    chat_routes._get_feuilles_catalog(ADMIN)
    assert "WHERE f.niveau_id" not in captured["sql"][0]


def test_group_feuilles_par_niveau():
    f3a = dict(FEUILLE, niveau_nom="3e")
    f3b = dict(FEUILLE, id=6, slug="dm-3", niveau_nom="3e")
    f4 = dict(FEUILLE, id=7, slug="dm-4", niveau_nom="4e")
    sections = chat_routes._group_feuilles_par_niveau([f3a, f3b, f4])
    assert [s["niveau"] for s in sections] == ["3e", "4e"]
    assert [f["slug"] for f in sections[0]["feuilles"]] == ["feuille-pgcd", "dm-3"]
    assert chat_routes._group_feuilles_par_niveau([]) == []


def test_set_feuille_ordre(monkeypatch, capsys):
    import argparse
    from contextlib import contextmanager

    import cli.manage as manage

    executed = []

    @contextmanager
    def fake_get_db():
        class FakeConn:
            def execute(self, sql, params=()):
                executed.append((sql, params))

        yield FakeConn()

    monkeypatch.setattr(manage, "init_db", lambda: None)
    monkeypatch.setattr(
        manage, "query_one",
        lambda sql, params=(): {"id": 5, "slug": "feuille-pgcd", "titre": "Feuille PGCD"},
    )
    monkeypatch.setattr(manage, "get_db", fake_get_db)
    manage.cmd_set_feuille_ordre(argparse.Namespace(slug="feuille-pgcd", ordre=-1))
    assert any("SET ordre = %s" in sql and params == (-1, 5) for sql, params in executed)
    assert "ordre" in capsys.readouterr().out.lower()


def test_set_feuille_ordre_slug_inconnu(monkeypatch):
    import argparse

    import cli.manage as manage
    import pytest

    monkeypatch.setattr(manage, "init_db", lambda: None)
    monkeypatch.setattr(manage, "query_one", lambda sql, params=(): None)
    with pytest.raises(SystemExit):
        manage.cmd_set_feuille_ordre(argparse.Namespace(slug="inconnu", ordre=0))


# --- route POST /api/feuilles/ordre (réservée admin) -------------------------

ADMIN = {**PROF, "est_admin": True}


def _patch_api_ordre(monkeypatch, eleve, executed, feuilles_rows):
    from contextlib import contextmanager

    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: eleve)
    monkeypatch.setattr(chat_routes, "query_db", lambda sql, params=(): feuilles_rows)

    @contextmanager
    def fake_get_db():
        class FakeConn:
            def execute(self, sql, params=()):
                executed.append((sql, params))

        yield FakeConn()

    monkeypatch.setattr(chat_routes, "get_db", fake_get_db)


def test_api_ordre_anonyme_401(monkeypatch):
    _patch_api_ordre(monkeypatch, None, [], [])
    client = TestClient(app)
    r = client.post("/api/feuilles/ordre", json={"slugs": ["a"]})
    assert r.status_code == 401


def test_api_ordre_non_admin_403(monkeypatch):
    for compte in (ELEVE, PROF):
        _patch_api_ordre(monkeypatch, compte, [], [])
        client = TestClient(app)
        r = client.post("/api/feuilles/ordre", json={"slugs": ["a"]})
        assert r.status_code == 403


def test_api_ordre_admin_applique_les_positions(monkeypatch):
    executed = []
    feuilles_rows = [{"id": 5, "slug": "a"}, {"id": 6, "slug": "b"}]
    _patch_api_ordre(monkeypatch, ADMIN, executed, feuilles_rows)
    client = TestClient(app)
    r = client.post("/api/feuilles/ordre", json={"slugs": ["b", "a"]})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "count": 2}
    updates = [(params) for sql, params in executed if "SET ordre = %s" in sql]
    assert (0, 6) in updates and (1, 5) in updates


def test_api_ordre_slug_inconnu_400(monkeypatch):
    _patch_api_ordre(monkeypatch, ADMIN, [], [{"id": 5, "slug": "a"}])
    client = TestClient(app)
    r = client.post("/api/feuilles/ordre", json={"slugs": ["a", "inconnu"]})
    assert r.status_code == 400


def test_api_ordre_payload_invalide_422(monkeypatch):
    _patch_api_ordre(monkeypatch, ADMIN, [], [])
    client = TestClient(app)
    assert client.post("/api/feuilles/ordre", json={"slugs": "a"}).status_code == 422
    assert client.post("/api/feuilles/ordre", json={"slugs": ["a", "a"]}).status_code == 422


def test_home_admin_cartes_draggables(monkeypatch):
    feuilles = [dict(FEUILLE, type_label="Feuille", exercices=[])]
    _patch_catalog(monkeypatch, ADMIN, feuilles, [])
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert 'draggable="true"' in r.text
    assert "/api/feuilles/ordre" in r.text


def test_home_eleve_cartes_non_draggables(monkeypatch):
    feuilles = [dict(FEUILLE, type_label="Feuille", exercices=[])]
    _patch_catalog(monkeypatch, ELEVE, feuilles, [])
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert 'draggable="true"' not in r.text


def test_home_prof_feuilles_groupees_par_niveau(monkeypatch):
    feuilles = [
        dict(FEUILLE, type_label="Feuille", exercices=[], niveau_nom="3e"),
        dict(FEUILLE, id=6, slug="dm-4", titre="DM 4", type="dm", type_label="DM",
             exercices=[], niveau_nom="4e"),
    ]
    _patch_catalog(monkeypatch, PROF, feuilles, [])
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert '<h2 class="sect">3e</h2>' in r.text
    assert '<h2 class="sect">4e</h2>' in r.text
    assert "Feuille PGCD" in r.text and "DM 4" in r.text


def test_home_eleve_une_seule_section_sans_titre(monkeypatch):
    feuilles = [dict(FEUILLE, type_label="Feuille", exercices=[], niveau_nom="3e")]
    _patch_catalog(monkeypatch, ELEVE, feuilles, [])
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200
    assert '<h2 class="sect">' not in r.text


# --- héritage des chapitres : feuille → exercices ---------------------------


def _patch_exercice_db(monkeypatch, exo, ids_exo, ids_feuille):
    monkeypatch.setattr(chat_routes, "query_one", lambda sql, params=(): exo)

    def fake_query_db(sql, params=()):
        if "exercices_chapitres" in sql:
            return [{"chapitre_id": i} for i in ids_exo]
        if "feuilles_chapitres" in sql:
            return [{"chapitre_id": i} for i in ids_feuille]
        return []

    monkeypatch.setattr(chat_routes, "query_db", fake_query_db)


def test_get_exercice_union_chapitres_exercice_et_feuille(monkeypatch):
    exo = {"id": 1, "niveau_id": 1, "slug": "ex-1", "feuille_id": 5}
    _patch_exercice_db(monkeypatch, exo, ids_exo=[1, 2], ids_feuille=[2, 3])
    resultat = chat_routes._get_exercice("ex-1")
    assert resultat["chapitre_ids"] == [1, 2, 3]


def test_get_exercice_sans_feuille_pas_d_heritage(monkeypatch):
    exo = {"id": 1, "niveau_id": 1, "slug": "ex-1", "feuille_id": None}
    _patch_exercice_db(monkeypatch, exo, ids_exo=[1], ids_feuille=[2])
    resultat = chat_routes._get_exercice("ex-1")
    assert resultat["chapitre_ids"] == [1]
