# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Fixtures de PostgreSQL + pgvector reais para a suíte.

Usa `DATABASE_URL_TESTE` quando definida (CI: service container pgvector/pgvector:pg17);
senão sobe um PostgreSQL embutido via `pgserver` (somente desenvolvimento local).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from chatdbv.db import PostgresRepositorio  # noqa: E402

TABELAS = "feedback, conversas, chunks, manuais"


@pytest.fixture(scope="session")
def database_url_teste(tmp_path_factory: pytest.TempPathFactory):
    url = os.environ.get("DATABASE_URL_TESTE", "").strip()
    if url:
        yield url
        return
    try:
        import pgserver
    except ImportError:  # pragma: no cover
        pytest.fail(
            "Defina DATABASE_URL_TESTE ou instale o pgserver (pip install -r requirements-dev.txt)."
        )
    srv = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    try:
        yield srv.get_uri()
    finally:
        srv.cleanup()


@pytest.fixture(scope="session")
def _esquema_pronto(database_url_teste: str) -> str:
    r = PostgresRepositorio(database_url_teste)
    r.inicializar_esquema()
    r.fechar()
    return database_url_teste


@pytest.fixture
def repo(_esquema_pronto: str):
    """Repositório PG com tabelas vazias a cada teste (isolamento por TRUNCATE)."""
    with psycopg.connect(_esquema_pronto, autocommit=True) as conn:
        conn.execute(f"TRUNCATE {TABELAS} RESTART IDENTITY CASCADE")
    r = PostgresRepositorio(_esquema_pronto)
    yield r
    r.fechar()
