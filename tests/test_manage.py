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


def _patch_db(monkeypatch, executed):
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
    monkeypatch.setattr(manage, "query_db", lambda sql, params=(): EXOS)
    monkeypatch.setattr(manage, "get_db", fake_get_db)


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
