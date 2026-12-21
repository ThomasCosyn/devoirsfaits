from __future__ import annotations

import asyncio
from io import BytesIO

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader

from app.main import app
from app.routes import chat as chat_routes
from app.routes.sync import _parse_rendus_manifest, _read_rendus
from app.sync import _store_rendus, _validate_rendus, sync_tex_files

PNG = b"\x89PNG\r\n\x1a\n" + b"image"
ELEVE = {
    "id": 1,
    "prenom": "Léa",
    "niveau_id": 1,
    "est_prof": False,
    "est_admin": False,
}
EXO = {
    "id": 4,
    "slug": "ex-1",
    "titre": "Exercice 1",
    "niveau_id": 1,
    "enonce": "Énoncé",
    "rendu_positions": [0],
}


class Cursor:
    def __init__(self, rows=None):
        self.rows = rows or []

    def fetchall(self):
        return self.rows


class FakeDB:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.executed = []

    def execute(self, sql, params=()):
        self.executed.append((sql, params))
        if sql.strip().startswith("SELECT"):
            return Cursor(self.rows)
        return Cursor()


def test_validation_des_rendus_refuse_manquants_inconnus_et_invalides():
    exos = {"ex-1": {}}
    assert _validate_rendus(exos, {"ex-1": [PNG]}) is None
    assert "manquants" in _validate_rendus(exos, {})
    assert "absents" in _validate_rendus(exos, {"ex-1": [PNG], "ex-2": [PNG]})
    assert "invalide" in _validate_rendus(exos, {"ex-1": [b"pas un PNG"]})


def test_store_rendus_remplace_les_pages_et_le_hash():
    db = FakeDB([{"position": 0, "source_hash": "ancien"}])
    count = _store_rendus(db, 4, "nouveau", [PNG, PNG], replace=True)
    assert count == 2
    assert any(sql.startswith("DELETE") for sql, _ in db.executed)
    inserts = [params for sql, params in db.executed if sql.startswith("INSERT")]
    assert [params[1] for params in inserts] == [0, 1]
    assert all(params[2] == "nouveau" for params in inserts)


def test_store_rendus_supprime_un_rendu_devenu_obsolete():
    db = FakeDB([{"position": 0, "source_hash": "ancien"}])
    assert _store_rendus(db, 4, "nouveau", None, replace=False) == 0
    assert any(sql.startswith("DELETE") for sql, _ in db.executed)


def test_store_rendus_conserve_un_rendu_du_meme_source():
    db = FakeDB([{"position": 0, "source_hash": "même"}])
    assert _store_rendus(db, 4, "même", None, replace=False) == 1
    assert not any(sql.startswith("DELETE") for sql, _ in db.executed)


def test_sync_refuse_les_slugs_dupliques_avant_acces_base():
    result = sync_tex_files(
        [
            ("a.tex", "\\begin{exo}[ex-1]A\\end{exo}"),
            ("b.tex", "\\begin{exo}[ex-1]B\\end{exo}"),
        ],
        niveau="3e",
    )
    assert "Slug dupliqué" in result["error"]


def test_sync_refuse_un_manifeste_de_rendus_incomplet_avant_acces_base():
    result = sync_tex_files(
        [("a.tex", "\\begin{askme}{ex-1}{Titre}{3e}A\\end{askme}")],
        rendus={},
    )
    assert "Rendus PDF manquants" in result["error"]


def test_manifeste_rendus_json_valide():
    assert _parse_rendus_manifest('{"ex-1": ["page-1.png"]}') == {"ex-1": ["page-1.png"]}
    with pytest.raises(HTTPException):
        _parse_rendus_manifest("[]")
    with pytest.raises(HTTPException):
        _parse_rendus_manifest('{"ex-1": []}')


def test_lecture_rendus_associe_les_fichiers_au_manifeste():
    upload = UploadFile(file=BytesIO(PNG), filename="page-1.png")
    result = asyncio.run(_read_rendus([upload], '{"ex-1": ["page-1.png"]}'))
    assert result == {"ex-1": [PNG]}


def test_lecture_rendus_refuse_un_fichier_non_reference():
    upload = UploadFile(file=BytesIO(PNG), filename="page-1.png")
    with pytest.raises(HTTPException):
        asyncio.run(_read_rendus([upload], '{"ex-1": ["autre.png"]}'))


def test_template_affiche_les_pages_pdf_a_la_place_du_texte():
    env = Environment(loader=FileSystemLoader("app/templates"))
    html = env.get_template("chat.html").render(
        exercice={**EXO, "slug": "développer-réduire-1", "rendu_positions": [0, 1]},
        eleve={"prenom": "Léa", "classe_nom": "3A"},
        exo_context={"enonce": "Énoncé"},
    )
    assert 'class="rendus"' in html
    assert html.count("/rendu/") == 2
    assert 'id="stmtText" hidden' in html
    assert "d%C3%A9velopper-r%C3%A9duire-1" in html


def test_route_rendu_sert_uniquement_le_png_autorise(monkeypatch):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: ELEVE)
    monkeypatch.setattr(chat_routes, "_get_exercice", lambda slug: EXO if slug == "ex-1" else None)
    monkeypatch.setattr(chat_routes, "query_one", lambda sql, params=(): {"content": PNG})
    client = TestClient(app)
    response = client.get("/e/ex-1/rendu/0")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == PNG


def test_route_rendu_interdit_un_autre_niveau(monkeypatch):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: ELEVE)
    monkeypatch.setattr(chat_routes, "_get_exercice", lambda slug: {**EXO, "niveau_id": 2})
    client = TestClient(app)
    assert client.get("/e/ex-1/rendu/0").status_code == 403


def test_route_rendu_exige_une_session(monkeypatch):
    monkeypatch.setattr(chat_routes, "get_current_eleve", lambda request: None)
    client = TestClient(app)
    assert client.get("/e/ex-1/rendu/0").status_code == 401
