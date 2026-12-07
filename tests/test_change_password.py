"""Tests de /compte/changer-mdp : auth requise, vérification de l'ancien mot de
passe, règles sur le nouveau, et mise à jour du hash — sans base de données."""
from __future__ import annotations

from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.main import app
from app.routes import auth as auth_routes
from app.security import hash_password

ELEVE = {"id": 7, "login": "lea.d", "prenom": "Léa", "nom": "Dupont", "est_prof": False}
ANCIEN = "ancien123"


class FakeDB:
    def __init__(self):
        self.executed = []

    def execute(self, sql, params=()):
        self.executed.append((sql, params))


def _patch(monkeypatch, eleve=ELEVE, fake_db=None):
    monkeypatch.setattr(auth_routes, "get_current_eleve", lambda request: eleve)
    monkeypatch.setattr(
        auth_routes,
        "query_one",
        lambda sql, params=(): {"password_hash": hash_password(ANCIEN)},
    )
    if fake_db is not None:
        @contextmanager
        def fake_get_db():
            yield fake_db
        monkeypatch.setattr(auth_routes, "get_db", fake_get_db)


def test_changer_mdp_succes(monkeypatch):
    fake_db = FakeDB()
    _patch(monkeypatch, fake_db=fake_db)
    client = TestClient(app)
    r = client.post(
        "/compte/changer-mdp",
        data={"ancien": ANCIEN, "nouveau": "nouveau456", "confirmation": "nouveau456"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"] == "/e/libre"
    assert any("UPDATE devoirsfaits.eleves SET password_hash" in sql for sql, _ in fake_db.executed)


def test_changer_mdp_ancien_incorrect(monkeypatch):
    fake_db = FakeDB()
    _patch(monkeypatch, fake_db=fake_db)
    client = TestClient(app)
    r = client.post(
        "/compte/changer-mdp",
        data={"ancien": "faux", "nouveau": "nouveau456", "confirmation": "nouveau456"},
    )
    assert r.status_code == 401
    assert "incorrect" in r.text
    assert fake_db.executed == []


def test_changer_mdp_confirmation_differente(monkeypatch):
    fake_db = FakeDB()
    _patch(monkeypatch, fake_db=fake_db)
    client = TestClient(app)
    r = client.post(
        "/compte/changer-mdp",
        data={"ancien": ANCIEN, "nouveau": "nouveau456", "confirmation": "autre"},
    )
    assert r.status_code == 400
    assert fake_db.executed == []


def test_changer_mdp_non_connecte(monkeypatch):
    _patch(monkeypatch, eleve=None)
    client = TestClient(app)
    r = client.post(
        "/compte/changer-mdp",
        data={"ancien": ANCIEN, "nouveau": "nouveau456", "confirmation": "nouveau456"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login")
