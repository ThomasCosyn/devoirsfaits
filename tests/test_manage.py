"""Tests des commandes CLI de gestion (sans base de données : accès DB bouchonnés)."""
from __future__ import annotations

import argparse
from contextlib import contextmanager

import pytest

import cli.manage as manage


EXOS = [
    {"id": 1, "slug": "valeur-absolue-01", "titre": "VA 1"},
    {"id": 2, "slug": "valeur-absolue-02", "titre": "VA 2"},
    {"id": 3, "slug": "pgcd-01", "titre": "PGCD 1"},
]


def _patch_db(monkeypatch, executed, exos=EXOS):
    @contextmanager
    def fake_get_db():
        class FakeConn:
            def execute(self, sql, params=()):
                executed.append((sql, params))

                class Cur:
                    rowcount = 2

                return Cur()

        yield FakeConn()

    monkeypatch.setattr(manage, "init_db", lambda: None)
    monkeypatch.setattr(manage, "query_db", lambda sql, params=(): exos)
    monkeypatch.setattr(manage, "get_db", fake_get_db)


# --- del-exercices ------------------------------------------------------------

def test_del_exercices_motif_filtre_les_slugs(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    manage.cmd_del_exercices(argparse.Namespace(patterns=["valeur-absolue-*"], yes=True))
    deletes = [sql for sql, _ in executed if sql.strip().upper().startswith("DELETE")]
    assert len(deletes) == 3  # messages, conversations, exercices
    ids_params = [params for sql, params in executed if "exercices WHERE id = ANY" in sql]
    assert ids_params == [([1, 2],)]
    out = capsys.readouterr().out
    assert "valeur-absolue-01" in out and "pgcd-01" not in out.split("correspondant")[1]
    assert "2 exercice(s) supprimé(s)" in out


def test_del_exercices_aucun_match(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    manage.cmd_del_exercices(argparse.Namespace(patterns=["inexistant-*"], yes=True))
    assert executed == []
    assert "Aucun exercice" in capsys.readouterr().out


def test_del_exercices_annulation_sans_yes(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    monkeypatch.setattr("builtins.input", lambda prompt="": "n")
    manage.cmd_del_exercices(argparse.Namespace(patterns=["valeur-absolue-*"], yes=False))
    assert executed == []
    assert "Annulé" in capsys.readouterr().out


def test_del_exercices_confirmation_avec_yes_demande(monkeypatch):
    executed = []
    _patch_db(monkeypatch, executed)
    monkeypatch.setattr("builtins.input", lambda prompt="": "o")
    manage.cmd_del_exercices(argparse.Namespace(patterns=["pgcd-*"], yes=False))
    assert any("exercices WHERE id = ANY" in sql for sql, _ in executed)


# --- set-admin ----------------------------------------------------------------

def test_set_admin_donne_le_statut(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    monkeypatch.setattr(
        manage, "query_one",
        lambda sql, params=(): {"id": 9, "login": "prof", "nom": "Prof", "prenom": "Jean"},
    )
    manage.cmd_set_admin(argparse.Namespace(login="prof", unset=False))
    assert any("est_admin = %s" in sql and params == (True, 9) for sql, params in executed)
    assert "est_admin = True" in capsys.readouterr().out


def test_set_admin_unset(monkeypatch):
    executed = []
    _patch_db(monkeypatch, executed)
    monkeypatch.setattr(
        manage, "query_one",
        lambda sql, params=(): {"id": 9, "login": "prof", "nom": "Prof", "prenom": "Jean"},
    )
    manage.cmd_set_admin(argparse.Namespace(login="prof", unset=True))
    assert any("est_admin = %s" in sql and params == (False, 9) for sql, params in executed)


def test_set_admin_login_inconnu(monkeypatch):
    _patch_db(monkeypatch, [])
    monkeypatch.setattr(manage, "query_one", lambda sql, params=(): None)
    with pytest.raises(SystemExit):
        manage.cmd_set_admin(argparse.Namespace(login="inconnu", unset=False))


# --- set-chapitre-feuille / set-chapitre-exercices ---------------------------


def _patch_chapitres(monkeypatch, feuille, chapitres):
    """Bouchonne query_one : lookup feuille puis résolution des titres de chapitres."""
    def fake_query_one(sql, params=()):
        if "FROM devoirsfaits.feuilles" in sql:
            return feuille
        if "programme_chapitres" in sql:
            return chapitres.get(params[0])
        return None

    monkeypatch.setattr(manage, "query_one", fake_query_one)


def test_set_chapitre_feuille_rattache_et_ignore_les_transversaux(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    _patch_chapitres(
        monkeypatch,
        feuille={"id": 5, "slug": "dm-3", "niveau_nom": "2nd"},
        chapitres={
            "Arithmétique": {"id": 7, "transversal": False},
            "Calcul et automatismes": {"id": 9, "transversal": True},
        },
    )
    manage.cmd_set_chapitre_feuille(
        argparse.Namespace(feuille="dm-3", niveau="2nd",
                           chapitres=["Arithmétique", "Calcul et automatismes"])
    )
    deletes = [(sql, params) for sql, params in executed if "DELETE FROM devoirsfaits.feuilles_chapitres" in sql]
    assert deletes == [("DELETE FROM devoirsfaits.feuilles_chapitres WHERE feuille_id = %s", (5,))]
    inserts = [params for sql, params in executed if "INSERT INTO devoirsfaits.feuilles_chapitres" in sql]
    assert inserts == [(5, 7)]
    assert "rattachée à 1 chapitre(s)" in capsys.readouterr().out


def test_set_chapitre_feuille_inconnue(monkeypatch):
    _patch_db(monkeypatch, [])
    _patch_chapitres(monkeypatch, feuille=None, chapitres={})
    with pytest.raises(SystemExit):
        manage.cmd_set_chapitre_feuille(argparse.Namespace(feuille="dm-9", niveau="2nd", chapitres=["Arithmétique"]))


def test_set_chapitre_feuille_niveau_ne_correspond_pas(monkeypatch):
    _patch_db(monkeypatch, [])
    _patch_chapitres(
        monkeypatch,
        feuille={"id": 5, "slug": "dm-3", "niveau_nom": "3e"},
        chapitres={"Arithmétique": {"id": 7, "transversal": False}},
    )
    with pytest.raises(SystemExit):
        manage.cmd_set_chapitre_feuille(argparse.Namespace(feuille="dm-3", niveau="2nd", chapitres=["Arithmétique"]))


def test_set_chapitre_feuille_chapitre_inconnu(monkeypatch):
    _patch_db(monkeypatch, [])
    _patch_chapitres(
        monkeypatch,
        feuille={"id": 5, "slug": "dm-3", "niveau_nom": "2nd"},
        chapitres={},
    )
    with pytest.raises(SystemExit):
        manage.cmd_set_chapitre_feuille(argparse.Namespace(feuille="dm-3", niveau="2nd", chapitres=["Inconnu"]))


def test_set_chapitre_exercices_rattache_en_lot_par_motif(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    _patch_chapitres(
        monkeypatch,
        feuille=None,
        chapitres={"Arithmétique": {"id": 7, "transversal": False}},
    )
    manage.cmd_set_chapitre_exercices(
        argparse.Namespace(niveau="2nd", chapitres=["Arithmétique"], motifs=["valeur-absolue-*"])
    )
    deletes = [params for sql, params in executed if "DELETE FROM devoirsfaits.exercices_chapitres" in sql]
    assert deletes == [(1,), (2,)]
    inserts = [params for sql, params in executed if "INSERT INTO devoirsfaits.exercices_chapitres" in sql]
    assert inserts == [(1, 7), (2, 7)]
    assert "2 exercice(s) rattaché(s) à 1 chapitre(s)" in capsys.readouterr().out


def test_set_chapitre_exercices_aucun_match(monkeypatch, capsys):
    executed = []
    _patch_db(monkeypatch, executed)
    _patch_chapitres(
        monkeypatch,
        feuille=None,
        chapitres={"Arithmétique": {"id": 7, "transversal": False}},
    )
    manage.cmd_set_chapitre_exercices(
        argparse.Namespace(niveau="2nd", chapitres=["Arithmétique"], motifs=["inexistant-*"])
    )
    assert executed == []
    assert "Aucun exercice" in capsys.readouterr().out
