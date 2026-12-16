# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Copia o banco SQLite antigo da Mara para o PostgreSQL de `DATABASE_URL`.

Migra manuais, chunks (com os embeddings, sem gastar API), conversas e feedback.
Idempotente: pode rodar várias vezes; o que já existe no destino é pulado.
Os ids de manuais e chunks são preservados (as conversas guardam `chunk_id`).

Uso:
    python scripts/migrar_sqlite_para_postgres.py --dry-run
    python scripts/migrar_sqlite_para_postgres.py
    python scripts/migrar_sqlite_para_postgres.py --origem outro.sqlite
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import psycopg

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from chatdbv.config import Config  # noqa: E402
from chatdbv.db import PostgresRepositorio  # noqa: E402

ORIGEM_PADRAO = RAIZ / "data" / "chatdbv_local.sqlite"
TABELAS = ("manuais", "chunks", "conversas", "feedback")


def migrar(
    origem: Path, database_url: str, dry_run: bool = False, so_historico: bool = False
) -> dict[str, dict[str, int]]:
    """Devolve, por tabela, `origem` (linhas no SQLite), `copiadas` e `puladas`.

    Com `dry_run` tudo roda numa transação que é desfeita no fim (o esquema é criado
    antes, pois é idempotente e inofensivo). Com `so_historico` copia só conversas e
    feedback: o acervo é reindexado pelo app (útil quando o embedder mudou)."""
    if not origem.is_file():
        raise FileNotFoundError(f"SQLite de origem não encontrado: {origem}")
    repo = PostgresRepositorio(database_url)
    repo.inicializar_esquema()

    rel = {t: {"origem": 0, "copiadas": 0, "puladas": 0} for t in TABELAS}
    # modo somente leitura: não cria nem altera o arquivo de origem
    lite = sqlite3.connect(f"file:{origem.as_posix()}?mode=ro", uri=True)
    lite.row_factory = sqlite3.Row
    try:
        with repo._conectar() as pg:
            try:
                with pg.cursor() as cur:
                    if not so_historico:
                        _copiar_manuais_e_chunks(lite, cur, rel)
                        _acertar_sequencias(cur)
                    _copiar_conversas(lite, cur, rel)
                    _copiar_feedback(lite, cur, rel)
            except Exception:
                pg.rollback()
                raise
            if dry_run:
                pg.rollback()
            else:
                pg.commit()
    finally:
        lite.close()
        repo.fechar()
    return rel


def _copiar_manuais_e_chunks(lite, cur, rel) -> None:
    for m in lite.execute("SELECT * FROM manuais ORDER BY id"):
        rel["manuais"]["origem"] += 1
        n_chunks = lite.execute("SELECT COUNT(*) FROM chunks WHERE manual_id = ?", (m["id"],)).fetchone()[0]
        rel["chunks"]["origem"] += n_chunks
        cur.execute("SELECT id FROM manuais WHERE arquivo = %s", (m["arquivo"],))
        if cur.fetchone():
            rel["manuais"]["puladas"] += 1
            rel["chunks"]["puladas"] += n_chunks
            continue
        cur.execute("SELECT arquivo FROM manuais WHERE id = %s", (m["id"],))
        ocupante = cur.fetchone()
        if ocupante:
            raise RuntimeError(
                f"Conflito de id {m['id']}: ocupado por '{ocupante[0]}' no PostgreSQL "
                f"(origem: '{m['arquivo']}'). Use um banco de destino vazio."
            )
        cur.execute(
            "INSERT INTO manuais (id, titulo, arquivo, categoria, sha256, paginas, criado_em) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s::timestamptz)",
            (m["id"], m["titulo"], m["arquivo"], m["categoria"], m["sha256"], m["paginas"],
             f"{m['criado_em']}+00"),
        )
        rel["manuais"]["copiadas"] += 1
        lote = [
            (c["id"], c["manual_id"], c["categoria"], c["pagina"], c["ordem"], c["texto"],
             np.asarray(json.loads(c["embedding"]), dtype=np.float32))
            for c in lite.execute("SELECT * FROM chunks WHERE manual_id = ? ORDER BY id", (m["id"],))
        ]
        cur.executemany(
            "INSERT INTO chunks (id, manual_id, categoria, pagina, ordem, texto, embedding) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            lote,
        )
        rel["chunks"]["copiadas"] += len(lote)


def _copiar_conversas(lite, cur, rel) -> None:
    for c in lite.execute("SELECT * FROM conversas ORDER BY atualizado_em"):
        rel["conversas"]["origem"] += 1
        cur.execute(
            "INSERT INTO conversas (id, device_id, titulo, modo, categoria, last_interaction_id, "
            "mensagens_json, atualizado_em) VALUES (%s, %s, %s, %s, %s, %s, %s, %s::timestamptz) "
            "ON CONFLICT (id) DO UPDATE SET titulo = EXCLUDED.titulo, modo = EXCLUDED.modo, "
            "categoria = EXCLUDED.categoria, last_interaction_id = EXCLUDED.last_interaction_id, "
            "mensagens_json = EXCLUDED.mensagens_json, atualizado_em = EXCLUDED.atualizado_em "
            "WHERE EXCLUDED.atualizado_em > conversas.atualizado_em",
            (c["id"], c["device_id"], c["titulo"], c["modo"], c["categoria"],
             c["last_interaction_id"], c["mensagens_json"], f"{c['atualizado_em']}+00"),
        )
        rel["conversas"]["copiadas" if cur.rowcount else "puladas"] += 1


def _copiar_feedback(lite, cur, rel) -> None:
    for f in lite.execute("SELECT * FROM feedback ORDER BY id"):
        rel["feedback"]["origem"] += 1
        criado = f"{f['criado_em']}+00"
        cur.execute(
            "SELECT 1 FROM feedback WHERE pergunta = %s AND resposta = %s AND criado_em = %s::timestamptz",
            (f["pergunta"], f["resposta"], criado),
        )
        if cur.fetchone():
            rel["feedback"]["puladas"] += 1
            continue
        cur.execute(
            "INSERT INTO feedback (pergunta, resposta, positivo, criado_em) VALUES (%s, %s, %s, %s::timestamptz)",
            (f["pergunta"], f["resposta"], bool(f["positivo"]), criado),
        )
        rel["feedback"]["copiadas"] += 1


def _acertar_sequencias(cur) -> None:
    """Como manuais/chunks entraram com id explícito, avança as sequências para o próximo livre."""
    for tabela in ("manuais", "chunks"):
        cur.execute(
            f"SELECT setval(pg_get_serial_sequence('{tabela}', 'id'), "
            f"GREATEST((SELECT COALESCE(MAX(id), 0) FROM {tabela}), 1), "
            f"(SELECT COUNT(*) > 0 FROM {tabela}))"
        )


def main() -> int:
    ap = argparse.ArgumentParser(description="Migra o SQLite antigo da Mara para o PostgreSQL.")
    ap.add_argument("--origem", type=Path, default=ORIGEM_PADRAO, help="arquivo SQLite (padrão: data/chatdbv_local.sqlite)")
    ap.add_argument("--dry-run", action="store_true", help="só relata as contagens; nada é gravado")
    ap.add_argument("--so-historico", action="store_true", help="copia só conversas e feedback (o app reindexa o acervo)")
    args = ap.parse_args()

    url = Config.carregar().database_url.strip()
    if not url.startswith(("postgresql://", "postgres://")):
        print("ERRO: defina DATABASE_URL (PostgreSQL) no .env.", file=sys.stderr)
        return 1
    try:
        rel = migrar(args.origem, url, dry_run=args.dry_run, so_historico=args.so_historico)
    except (FileNotFoundError, RuntimeError, ValueError, sqlite3.Error, psycopg.Error) as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    print("SIMULAÇÃO (nada foi gravado)" if args.dry_run else "Migração concluída")
    for t in TABELAS:
        r = rel[t]
        print(f"  {t:10s} origem={r['origem']:6d}  copiadas={r['copiadas']:6d}  puladas={r['puladas']:6d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
