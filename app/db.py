from __future__ import annotations

import threading
from contextlib import contextmanager

import psycopg
import psycopg_pool

from app.config import settings

_pool: psycopg_pool.ConnectionPool | None = None
_lock = threading.Lock()

_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS devoirsfaits;

CREATE TABLE IF NOT EXISTS devoirsfaits.niveaux (
    id SERIAL PRIMARY KEY,
    nom TEXT NOT NULL UNIQUE,
    programme TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS devoirsfaits.classes (
    id SERIAL PRIMARY KEY,
    nom TEXT NOT NULL UNIQUE,
    annee_scolaire TEXT NOT NULL,
    niveau_id INTEGER NOT NULL REFERENCES devoirsfaits.niveaux(id)
);

CREATE TABLE IF NOT EXISTS devoirsfaits.eleves (
    id SERIAL PRIMARY KEY,
    classe_id INTEGER NOT NULL REFERENCES devoirsfaits.classes(id),
    login TEXT NOT NULL UNIQUE,
    nom TEXT NOT NULL,
    prenom TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    actif BOOLEAN NOT NULL DEFAULT TRUE,
    est_admin BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS devoirsfaits.feuilles (
    id SERIAL PRIMARY KEY,
    niveau_id INTEGER NOT NULL REFERENCES devoirsfaits.niveaux(id),
    slug TEXT NOT NULL UNIQUE,
    titre TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'feuille' CHECK (type IN ('feuille', 'dm', 'interro', 'autre')),
    ordre INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS devoirsfaits.exercices (
    id SERIAL PRIMARY KEY,
    niveau_id INTEGER NOT NULL REFERENCES devoirsfaits.niveaux(id),
    feuille_id INTEGER REFERENCES devoirsfaits.feuilles(id) ON DELETE SET NULL,
    slug TEXT NOT NULL UNIQUE,
    titre TEXT NOT NULL,
    enonce TEXT NOT NULL,
    correction TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS devoirsfaits.exercice_rendus (
    exercice_id INTEGER NOT NULL REFERENCES devoirsfaits.exercices(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    source_hash TEXT NOT NULL,
    content BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (exercice_id, position)
);

CREATE TABLE IF NOT EXISTS devoirsfaits.programme_chapitres (
    id SERIAL PRIMARY KEY,
    niveau_id INTEGER NOT NULL REFERENCES devoirsfaits.niveaux(id),
    titre TEXT NOT NULL,
    contenu TEXT NOT NULL,
    ordre INTEGER NOT NULL DEFAULT 0,
    transversal BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (niveau_id, titre)
);

CREATE TABLE IF NOT EXISTS devoirsfaits.exercices_chapitres (
    exercice_id INTEGER NOT NULL REFERENCES devoirsfaits.exercices(id) ON DELETE CASCADE,
    chapitre_id INTEGER NOT NULL REFERENCES devoirsfaits.programme_chapitres(id) ON DELETE CASCADE,
    PRIMARY KEY (exercice_id, chapitre_id)
);

CREATE TABLE IF NOT EXISTS devoirsfaits.feuilles_chapitres (
    feuille_id INTEGER NOT NULL REFERENCES devoirsfaits.feuilles(id) ON DELETE CASCADE,
    chapitre_id INTEGER NOT NULL REFERENCES devoirsfaits.programme_chapitres(id) ON DELETE CASCADE,
    PRIMARY KEY (feuille_id, chapitre_id)
);

CREATE TABLE IF NOT EXISTS devoirsfaits.conversations (
    id SERIAL PRIMARY KEY,
    eleve_id INTEGER NOT NULL REFERENCES devoirsfaits.eleves(id),
    exercice_id INTEGER REFERENCES devoirsfaits.exercices(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (eleve_id, exercice_id)
);

CREATE TABLE IF NOT EXISTS devoirsfaits.messages (
    id SERIAL PRIMARY KEY,
    conversation_id INTEGER NOT NULL REFERENCES devoirsfaits.conversations(id),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    image BYTEA,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation ON devoirsfaits.messages (conversation_id);
"""

_MIGRATIONS = (
    "CREATE TABLE IF NOT EXISTS devoirsfaits.feuilles ("
    "id SERIAL PRIMARY KEY, "
    "niveau_id INTEGER NOT NULL REFERENCES devoirsfaits.niveaux(id), "
    "slug TEXT NOT NULL UNIQUE, "
    "titre TEXT NOT NULL, "
    "type TEXT NOT NULL DEFAULT 'feuille' CHECK (type IN ('feuille', 'dm', 'interro', 'autre')), "
    "created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
    ")",
    "ALTER TABLE devoirsfaits.exercices ADD COLUMN IF NOT EXISTS feuille_id INTEGER REFERENCES devoirsfaits.feuilles(id) ON DELETE SET NULL",
    "ALTER TABLE devoirsfaits.feuilles ADD COLUMN IF NOT EXISTS ordre INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE devoirsfaits.exercices ADD COLUMN IF NOT EXISTS chapitre_id INTEGER REFERENCES devoirsfaits.programme_chapitres(id)",
    "ALTER TABLE devoirsfaits.programme_chapitres ADD COLUMN IF NOT EXISTS transversal BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE devoirsfaits.conversations ALTER COLUMN exercice_id DROP NOT NULL",
    "ALTER TABLE devoirsfaits.messages ADD COLUMN IF NOT EXISTS image_transcript TEXT",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'devoirsfaits' AND table_name = 'classes'
              AND column_name = 'niveau_id'
        ) THEN
            INSERT INTO devoirsfaits.niveaux (nom, programme)
            SELECT c.nom, COALESCE(c.programme, '')
            FROM devoirsfaits.classes c
            WHERE c.programme IS NOT NULL
            ON CONFLICT (nom) DO NOTHING;
            INSERT INTO devoirsfaits.niveaux (nom)
            SELECT c.nom FROM devoirsfaits.classes c
            ON CONFLICT (nom) DO NOTHING;
            ALTER TABLE devoirsfaits.classes
                ADD COLUMN niveau_id INTEGER REFERENCES devoirsfaits.niveaux(id);
            UPDATE devoirsfaits.classes c
            SET niveau_id = n.id
            FROM devoirsfaits.niveaux n
            WHERE n.nom = c.nom
              AND (c.nom IN (SELECT nom FROM devoirsfaits.niveaux WHERE programme <> ''));
            UPDATE devoirsfaits.classes c
            SET niveau_id = n.id
            FROM devoirsfaits.niveaux n
            WHERE n.nom = c.nom
              AND c.niveau_id IS NULL;
            ALTER TABLE devoirsfaits.classes ALTER COLUMN niveau_id SET NOT NULL;
            ALTER TABLE devoirsfaits.classes DROP COLUMN IF EXISTS programme;
        END IF;
    END
    $$
    """,
    "ALTER TABLE devoirsfaits.eleves ADD COLUMN IF NOT EXISTS est_prof BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE devoirsfaits.eleves ADD COLUMN IF NOT EXISTS est_admin BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE devoirsfaits.exercices ADD COLUMN IF NOT EXISTS reponse_finale TEXT",
    "ALTER TABLE devoirsfaits.exercices ADD COLUMN IF NOT EXISTS methode TEXT",
    "ALTER TABLE devoirsfaits.exercices ADD COLUMN IF NOT EXISTS etapes TEXT",
    "ALTER TABLE devoirsfaits.exercices ADD COLUMN IF NOT EXISTS statut TEXT NOT NULL DEFAULT 'brouillon' "
    "CHECK (statut IN ('brouillon', 'valide'))",
    # Les exercices synchronisés depuis un corrigé enseignant (correction non vide,
    # pas encore de réponse structurée) sont considérés comme validés par l'enseignant.
    "UPDATE devoirsfaits.exercices SET statut = 'valide' "
    "WHERE statut = 'brouillon' AND reponse_finale IS NULL AND correction <> ''",
    """
    DO $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'devoirsfaits' AND table_name = 'exercices'
              AND column_name = 'classe_id'
        ) THEN
            ALTER TABLE devoirsfaits.exercices
                ADD COLUMN IF NOT EXISTS niveau_id INTEGER REFERENCES devoirsfaits.niveaux(id);
            UPDATE devoirsfaits.exercices x
            SET niveau_id = c.niveau_id
            FROM devoirsfaits.classes c
            WHERE c.id = x.classe_id;
            ALTER TABLE devoirsfaits.exercices ALTER COLUMN niveau_id SET NOT NULL;
            ALTER TABLE devoirsfaits.exercices DROP COLUMN classe_id;
        END IF;
    END
    $$
    """,
)


def init_db() -> None:
    with get_pool().connection() as conn:
        conn.execute(_SCHEMA)
        for migration in _MIGRATIONS:
            conn.execute(migration)
        conn.commit()


def get_pool() -> psycopg_pool.ConnectionPool:
    global _pool
    if _pool is None:
        with _lock:
            if _pool is None:
                _pool = psycopg_pool.ConnectionPool(
                    settings.DATABASE_URL,
                    min_size=1,
                    max_size=10,
                    open=True,
                    kwargs={"row_factory": psycopg.rows.dict_row},
                )
    return _pool


@contextmanager
def get_db():
    with get_pool().connection() as conn:
        yield conn


def query_db(sql: str, params: tuple = ()) -> list[dict]:
    with get_db() as db:
        return db.execute(sql, params).fetchall()


def query_one(sql: str, params: tuple = ()) -> dict | None:
    rows = query_db(sql, params)
    return rows[0] if rows else None
