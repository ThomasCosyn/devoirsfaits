"""Tests des commandes CLI de gestion (sans base de données : accès DB bouchonnés)."""
from __future__ import annotations

import argparse
from contextlib import contextmanager

import pytest

import cli.manage as manage


def _patch_db(monkeypatch, executed):
    @contextmanager
    def fake_get_db():
        class FakeConn:
            def execute(self, sql, params=()):
                executed.append((sql, params))

        yield FakeConn()

    monkeypatch.setattr(manage, "init_db", lambda: None)
    monkeypatch.setattr(manage, "get_db", fake_get_db)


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
