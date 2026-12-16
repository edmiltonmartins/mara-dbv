# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""scripts/migrar_sqlite_para_postgres.py contra um SQLite gerado no teste (nunca o banco real)."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest

RAIZ = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("migrar", RAIZ / "scripts" / "migrar_sqlite_para_postgres.py")
migrar_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrar_mod)

ESQUEMA_ANTIGO = """
CREATE TABLE manuais (id INTEGER PRIMARY KEY AUTOINCREMENT, titulo TEXT NOT NULL, arquivo TEXT NOT NULL UNIQUE,
    categoria TEXT NOT NULL DEFAULT 'GERAL', sha256 TEXT NOT NULL, paginas INTEGER,
    criado_em TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, manual_id INTEGER NOT NULL, categoria TEXT NOT NULL,
    pagina INTEGER NOT NULL, ordem INTEGER NOT NULL, texto TEXT NOT NULL, embedding TEXT NOT NULL);
CREATE TABLE feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, pergunta TEXT NOT NULL, resposta TEXT NOT NULL,
    positivo INTEGER NOT NULL, criado_em TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE conversas (id TEXT PRIMARY KEY, device_id TEXT NOT NULL, titulo TEXT NOT NULL,
    modo TEXT NOT NULL DEFAULT 'consulta', categoria TEXT NOT NULL DEFAULT 'TODAS', last_interaction_id TEXT,
    mensagens_json TEXT NOT NULL DEFAULT '[]', atualizado_em TEXT NOT NULL DEFAULT (datetime('now')));
"""


@pytest.fixture
def sqlite_antigo(tmp_path: Path) -> Path:
    caminho = tmp_path / "antigo.sqlite"
    con = sqlite3.connect(caminho)
    con.executescript(ESQUEMA_ANTIGO)
    vet = json.dumps([0.5] + [0.0] * 767)
    con.execute("INSERT INTO manuais (id, titulo, arquivo, sha256, paginas, criado_em) VALUES (7, 'M7', 'm7.md', 'abc', 3, '2026-01-02 03:04:05')")
    con.execute("INSERT INTO manuais (id, titulo, arquivo, sha256, paginas) VALUES (9, 'M9', 'm9.md', 'def', 1)")
    for i in range(3):
        con.execute("INSERT INTO chunks (id, manual_id, categoria, pagina, ordem, texto, embedding) VALUES (?, 7, 'GERAL', 1, ?, ?, ?)", (40 + i, i, f"trecho {i}", vet))
    con.execute("INSERT INTO chunks (id, manual_id, categoria, pagina, ordem, texto, embedding) VALUES (80, 9, 'GERAL', 1, 0, 'outro', ?)", (vet,))
    con.execute("INSERT INTO feedback (pergunta, resposta, positivo, criado_em) VALUES ('p?', 'r', 1, '2026-02-03 04:05:06')")
    con.execute("INSERT INTO conversas (id, device_id, titulo, mensagens_json, atualizado_em) VALUES ('c1', 'dev', 'Conversa', '[]', '2026-03-04 05:06:07')")
    con.commit()
    con.close()
    return caminho


def test_dry_run_nao_grava(repo, sqlite_antigo: Path) -> None:
    rel = migrar_mod.migrar(sqlite_antigo, repo.database_url, dry_run=True)
    assert rel["manuais"]["copiadas"] == 2 and rel["chunks"]["copiadas"] == 4
    assert repo.listar_manuais() == []
    assert repo.listar_feedbacks() == []


def test_migra_tudo_preserva_ids_e_e_idempotente(repo, sqlite_antigo: Path) -> None:
    rel = migrar_mod.migrar(sqlite_antigo, repo.database_url)
    assert rel["manuais"] == {"origem": 2, "copiadas": 2, "puladas": 0}
    assert rel["chunks"] == {"origem": 4, "copiadas": 4, "puladas": 0}
    assert rel["conversas"]["copiadas"] == 1 and rel["feedback"]["copiadas"] == 1

    manuais = {m.arquivo: m for m in repo.listar_manuais()}
    assert manuais["m7.md"].id == 7 and manuais["m7.md"].total_chunks == 3
    assert [t.chunk_id for t in repo.buscar_hibrido(np.eye(768, dtype=np.float32)[0], "trecho", top_k=6)][:1] != []
    assert repo.listar_feedbacks()[0].positivo is True
    assert repo.carregar_conversa("c1", "dev") is not None

    # segunda execução: nada novo
    rel2 = migrar_mod.migrar(sqlite_antigo, repo.database_url)
    for t in ("manuais", "chunks", "conversas", "feedback"):
        assert rel2[t]["copiadas"] == 0 and rel2[t]["puladas"] == rel2[t]["origem"]
    assert len(repo.listar_feedbacks()) == 1

    # a sequência foi acertada: novo manual não colide com os ids migrados
    novo = repo.salvar_manual_com_chunks("N", "novo.md", "GERAL", "x", 1, [], [])
    assert novo > 9


def test_origem_inexistente_da_erro_claro(repo, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="não encontrado"):
        migrar_mod.migrar(tmp_path / "nao_existe.sqlite", repo.database_url)


def test_so_historico_e_conversa_atualizada_depois(repo, sqlite_antigo: Path) -> None:
    # o acervo já reindexado pelo app ocupa os ids: o histórico entra mesmo assim
    repo.salvar_manual_com_chunks("Novo", "novo.md", "GERAL", "x", 1, [], [])
    rel = migrar_mod.migrar(sqlite_antigo, repo.database_url, so_historico=True)
    assert rel["manuais"]["origem"] == 0 and rel["chunks"]["origem"] == 0
    assert rel["conversas"]["copiadas"] == 1 and rel["feedback"]["copiadas"] == 1
    assert [m.arquivo for m in repo.listar_manuais()] == ["novo.md"]

    # conversa alterada no SQLite depois da 1ª cópia é atualizada; a mais antiga não sobrescreve
    con = sqlite3.connect(sqlite_antigo)
    con.execute("UPDATE conversas SET titulo = 'Nova', atualizado_em = '2026-03-05 00:00:00' WHERE id = 'c1'")
    con.commit()
    con.close()
    migrar_mod.migrar(sqlite_antigo, repo.database_url, so_historico=True)
    assert repo.carregar_conversa("c1", "dev")[0].titulo == "Nova"
