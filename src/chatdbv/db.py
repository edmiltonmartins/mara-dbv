# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Camada de persistência: PostgreSQL + pgvector (único backend).

O PostgreSQL guarda manuais, chunks (com embeddings), feedback e conversas. A pontuação da
busca é uma só, em Python (`busca.py`): o repositório mantém o acervo em cache de memória
(~1.200 trechos) e o invalida quando muda o conteúdo da tabela `chunks`.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from .busca import (  # noqa: F401  (reexportados: rag.py e testes importam daqui)
    IndiceBusca,
    LinhaChunk,
    TrechoRecuperado,
    _indexar_documento_lexical,
    buscar,
    extrair_termos_nucleo_consulta,
    filtrar_trechos_relevantes,
)
from .chunking import Chunk
from .config import RAIZ, Config

@dataclass(frozen=True)
class ManualInfo:
    id: int
    titulo: str
    arquivo: str
    categoria: str
    sha256: str
    paginas: int
    total_chunks: int = 0



@dataclass(frozen=True)
class FeedbackInfo:
    id: int
    pergunta: str
    resposta: str
    positivo: bool
    criado_em: str
    trechos: list[dict] | None = None


@dataclass(frozen=True)
class ConversaResumo:
    id: str
    device_id: str
    titulo: str
    modo: str
    categoria: str
    last_interaction_id: str | None
    atualizado_em: str


def serializar_mensagens(mensagens: list[dict]) -> str:
    """Converte a lista de mensagens (incluindo TrechoRecuperado) em JSON seguro."""
    saida: list[dict] = []
    for m in mensagens:
        item = {
            "role": m.get("role", "user"),
            "content": m.get("content", ""),
            "pergunta": m.get("pergunta", ""),
        }
        if m.get("quiz"):
            item["quiz"] = m["quiz"]
        trechos = m.get("trechos") or []
        item["trechos"] = [
            {
                "chunk_id": t.chunk_id,
                "manual_titulo": t.manual_titulo,
                "arquivo": t.arquivo,
                "categoria": t.categoria,
                "pagina": t.pagina,
                "texto": t.texto,
                "similaridade": t.similaridade,
                "score_rrf": t.score_rrf,
            }
            for t in trechos
            if isinstance(t, TrechoRecuperado)
        ]
        saida.append(item)
    return json.dumps(saida, ensure_ascii=False)


def desserializar_mensagens(mensagens_json: str) -> list[dict]:
    """Reconstrói a lista de mensagens com objetos TrechoRecuperado."""
    try:
        bruto = json.loads(mensagens_json or "[]")
    except Exception:
        return []
    saida: list[dict] = []
    for m in bruto:
        trechos = [
            TrechoRecuperado(
                chunk_id=int(t.get("chunk_id", 0)),
                manual_titulo=str(t.get("manual_titulo", "")),
                arquivo=str(t.get("arquivo", "")),
                categoria=str(t.get("categoria", "GERAL")),
                pagina=int(t.get("pagina", 1)),
                texto=str(t.get("texto", "")),
                similaridade=float(t.get("similaridade", 0.0)),
                score_rrf=float(t.get("score_rrf", 0.0)),
            )
            for t in (m.get("trechos") or [])
        ]
        msg_out: dict = {
            "role": m.get("role", "user"),
            "content": m.get("content", ""),
            "pergunta": m.get("pergunta", ""),
            "trechos": trechos,
        }
        if m.get("quiz"):
            msg_out["quiz"] = m["quiz"]
        saida.append(msg_out)
    return saida



class RepositorioRAG(Protocol):
    nome_backend: str

    def inicializar_esquema(self) -> None: ...
    def manual_ja_indexado(self, arquivo: str, sha256: str) -> bool: ...
    def salvar_manual_com_chunks(
        self,
        titulo: str,
        arquivo: str,
        categoria: str,
        sha256: str,
        paginas: int,
        chunks: list[Chunk],
        vetores: list[np.ndarray],
    ) -> int: ...
    def listar_manuais(self) -> list[ManualInfo]: ...
    def remover_manual(self, manual_id: int) -> None: ...
    def listar_chunks_manual(self, manual_id: int, limite: int = 30) -> list[Chunk]: ...
    def buscar_hibrido(
        self,
        vetor_consulta: np.ndarray | None,
        texto_consulta: str,
        top_k: int = 6,
        categoria: str | None = None,
    ) -> list[TrechoRecuperado]: ...
    def registrar_feedback(
        self, pergunta: str, resposta: str, positivo: bool, trechos: list[dict] | None = None
    ) -> None: ...
    def listar_feedbacks(self, limite: int = 50) -> list[FeedbackInfo]: ...
    def remover_feedback(self, feedback_id: int) -> None: ...
    def salvar_conversa(
        self,
        conversa_id: str,
        device_id: str,
        titulo: str,
        modo: str,
        categoria: str,
        mensagens: list[dict],
        last_interaction_id: str | None = None,
    ) -> None: ...
    def obter_device_id_mais_recente(self) -> str | None: ...
    def listar_conversas_dispositivo(
        self, device_id: str, limite: int = 30
    ) -> list[ConversaResumo]: ...
    def carregar_conversa(
        self, conversa_id: str, device_id: str
    ) -> tuple[ConversaResumo, list[dict]] | None: ...
    def remover_conversa(self, conversa_id: str, device_id: str) -> None: ...



def _para_numpy(valor) -> np.ndarray:
    """Embedding vindo do pgvector (numpy ou `Vector`, conforme a versão do adaptador)."""
    if hasattr(valor, "to_numpy"):
        valor = valor.to_numpy()
    return np.asarray(valor, dtype=np.float32)


class PostgresRepositorio:
    """PostgreSQL + pgvector: armazenamento e fonte de candidatos da busca híbrida."""

    nome_backend = "PostgreSQL + pgvector (busca híbrida em Python)"

    def __init__(self, database_url: str) -> None:
        import psycopg
        from pgvector.psycopg import register_vector

        from psycopg_pool import ConnectionPool

        self._psycopg = psycopg
        self._register_vector = register_vector
        self.database_url = database_url
        self._lock = threading.Lock()
        self._recarga = threading.Lock()
        self._indice: IndiceBusca | None = None
        self._assinatura: tuple[int, int] | None = None
        # Pool pequeno: cada conexão é um processo do PostgreSQL (VPS de ~1 GB, max_connections=15).
        self._pool = ConnectionPool(
            database_url, min_size=0, max_size=6, timeout=10,
            configure=self._configurar_conexao, open=True,
        )

    def _configurar_conexao(self, conn) -> None:
        try:
            self._register_vector(conn)
        except self._psycopg.ProgrammingError:
            # extensão ainda não criada (primeira conexão num banco novo)
            conn.rollback()
            conn.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            conn.commit()
            self._register_vector(conn)
        conn.commit()  # o pool exige a conexão ociosa ao fim da configuração

    def _conectar(self):
        """Empresta uma conexão do pool; ao sair do `with`, commit (ou rollback em erro) e devolve."""
        return self._pool.connection()

    def fechar(self) -> None:
        self._pool.close()

    def inicializar_esquema(self) -> None:
        # Os .sql são idempotentes (IF NOT EXISTS); aplicados em ordem numérica.
        ddls = [
            p.read_text(encoding="utf-8") for p in sorted((RAIZ / "sql").glob("[0-9][0-9][0-9]_*.sql"))
        ]
        if not ddls:
            # sem isto a imagem sem sql/ subiu "saudável" e sem nenhuma tabela
            raise RuntimeError(f"Nenhum arquivo de esquema em {RAIZ / 'sql'}")
        with self._conectar() as conn:
            with conn.cursor() as cur:
                # serializa o DDL entre processos (app subindo junto com o script de migração)
                cur.execute("SELECT pg_advisory_xact_lock(727001)")
                for ddl in ddls:
                    cur.execute(ddl)
            conn.commit()

    def _carregar_indice(self) -> IndiceBusca:
        """Cache do acervo em memória; recarrega quando `chunks` muda (inclusive por outro processo)."""
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*), COALESCE(max(id), 0) FROM chunks")
            assinatura = tuple(int(x) for x in cur.fetchone())
        with self._lock:
            if self._indice is not None and self._assinatura == assinatura:
                return self._indice
        with self._recarga:  # single-flight: só uma thread reconstrói; as outras reaproveitam
            with self._lock:
                if self._indice is not None and self._assinatura == assinatura:
                    return self._indice
            return self._reconstruir_indice()

    def _reconstruir_indice(self) -> IndiceBusca:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.id, m.titulo, m.arquivo, c.categoria, c.pagina, c.texto,
                       c.embedding, c.manual_id, c.ordem
                FROM chunks c
                JOIN manuais m ON m.id = c.manual_id
                ORDER BY c.id
                """
            )
            linhas = [
                LinhaChunk(int(r[0]), r[1], r[2], r[3], int(r[4]), r[5],
                           _para_numpy(r[6]), int(r[7]), int(r[8]))
                for r in cur.fetchall()
            ]
        indice = IndiceBusca.construir(linhas)
        with self._lock:
            self._indice, self._assinatura = indice, (len(linhas), max((l.id for l in linhas), default=0))
        return indice

    def _invalidar_cache(self) -> None:
        with self._lock:
            self._indice = None
            self._assinatura = None

    def buscar_hibrido(
        self,
        vetor_consulta: np.ndarray | None,
        texto_consulta: str,
        top_k: int = 8,
        categoria: str | None = None,
    ) -> list[TrechoRecuperado]:
        """`vetor_consulta=None` (embedding indisponível) faz busca só lexical."""
        return buscar(self._carregar_indice(), vetor_consulta, texto_consulta, top_k, categoria)

    def manual_ja_indexado(self, arquivo: str, sha256: str) -> bool:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM manuais WHERE arquivo = %s AND sha256 = %s",
                (arquivo, sha256),
            )
            return cur.fetchone() is not None

    def salvar_manual_com_chunks(
        self,
        titulo: str,
        arquivo: str,
        categoria: str,
        sha256: str,
        paginas: int,
        chunks: list[Chunk],
        vetores: list[np.ndarray],
    ) -> int:
        with self._conectar() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM manuais WHERE arquivo = %s", (arquivo,))
                cur.execute(
                    """
                    INSERT INTO manuais (titulo, arquivo, categoria, sha256, paginas)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (titulo, arquivo, categoria, sha256, paginas),
                )
                manual_id = int(cur.fetchone()[0])

                registros = [
                    (manual_id, categoria, c.pagina, c.ordem, c.texto, v)
                    for c, v in zip(chunks, vetores, strict=True)
                ]
                cur.executemany(
                    """
                    INSERT INTO chunks (manual_id, categoria, pagina, ordem, texto, embedding)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    registros,
                )
            conn.commit()
        self._invalidar_cache()  # depois do commit, para nenhuma recarga ler o estado antigo
        return manual_id

    def listar_manuais(self) -> list[ManualInfo]:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT m.id, m.titulo, m.arquivo, m.categoria, m.sha256,
                       COALESCE(m.paginas, 0), COUNT(c.id) AS total_chunks
                FROM manuais m
                LEFT JOIN chunks c ON c.manual_id = m.id
                GROUP BY m.id
                ORDER BY m.titulo
                """
            )
            return [
                ManualInfo(
                    id=int(r[0]),
                    titulo=r[1],
                    arquivo=r[2],
                    categoria=r[3],
                    sha256=r[4],
                    paginas=int(r[5]),
                    total_chunks=int(r[6]),
                )
                for r in cur.fetchall()
            ]

    def remover_manual(self, manual_id: int) -> None:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM manuais WHERE id = %s", (manual_id,))
            conn.commit()
        self._invalidar_cache()

    def listar_chunks_manual(self, manual_id: int, limite: int = 30) -> list[Chunk]:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT pagina, ordem, texto
                FROM chunks
                WHERE manual_id = %s
                ORDER BY pagina, ordem
                LIMIT %s
                """,
                (manual_id, limite),
            )
            return [Chunk(pagina=int(r[0]), ordem=int(r[1]), texto=r[2]) for r in cur.fetchall()]

    def registrar_feedback(
        self, pergunta: str, resposta: str, positivo: bool, trechos: list[dict] | None = None
    ) -> None:
        from psycopg.types.json import Jsonb

        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO feedback (pergunta, resposta, positivo, trechos_json) VALUES (%s, %s, %s, %s)",
                (pergunta, resposta, positivo, Jsonb(trechos) if trechos else None),
            )
            conn.commit()

    def listar_feedbacks(self, limite: int = 50) -> list[FeedbackInfo]:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, pergunta, resposta, positivo, criado_em::text, trechos_json
                FROM feedback
                ORDER BY id DESC
                LIMIT %s
                """,
                (limite,),
            )
            return [
                FeedbackInfo(
                    id=int(r[0]),
                    pergunta=r[1],
                    resposta=r[2],
                    positivo=bool(r[3]),
                    criado_em=r[4],
                    trechos=r[5],
                )
                for r in cur.fetchall()
            ]

    def remover_feedback(self, feedback_id: int) -> None:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM feedback WHERE id = %s", (feedback_id,))
            conn.commit()

    def salvar_conversa(
        self,
        conversa_id: str,
        device_id: str,
        titulo: str,
        modo: str,
        categoria: str,
        mensagens: list[dict],
        last_interaction_id: str | None = None,
    ) -> None:
        payload = serializar_mensagens(mensagens)
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO conversas (id, device_id, titulo, modo, categoria, last_interaction_id, mensagens_json, atualizado_em)
                VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (id) DO UPDATE SET
                    titulo = EXCLUDED.titulo,
                    modo = EXCLUDED.modo,
                    categoria = EXCLUDED.categoria,
                    last_interaction_id = EXCLUDED.last_interaction_id,
                    mensagens_json = EXCLUDED.mensagens_json,
                    atualizado_em = now()
                """,
                (conversa_id, device_id, titulo, modo, categoria, last_interaction_id, payload),
            )
            conn.commit()

    def obter_device_id_mais_recente(self) -> str | None:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT device_id FROM conversas ORDER BY atualizado_em DESC LIMIT 1"
            )
            r = cur.fetchone()
            return str(r[0]) if r and r[0] else None

    def listar_conversas_dispositivo(
        self, device_id: str, limite: int = 30
    ) -> list[ConversaResumo]:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, device_id, titulo, modo, categoria, last_interaction_id, atualizado_em::text
                FROM conversas
                WHERE device_id = %s
                ORDER BY atualizado_em DESC
                LIMIT %s
                """,
                (device_id, limite),
            )
            return [
                ConversaResumo(
                    id=str(r[0]),
                    device_id=str(r[1]),
                    titulo=str(r[2]),
                    modo=str(r[3]),
                    categoria=str(r[4]),
                    last_interaction_id=r[5],
                    atualizado_em=str(r[6]),
                )
                for r in cur.fetchall()
            ]

    def carregar_conversa(
        self, conversa_id: str, device_id: str
    ) -> tuple[ConversaResumo, list[dict]] | None:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, device_id, titulo, modo, categoria, last_interaction_id, atualizado_em::text, mensagens_json
                FROM conversas
                WHERE id = %s AND device_id = %s
                """,
                (conversa_id, device_id),
            )
            r = cur.fetchone()
            if not r:
                return None
            resumo = ConversaResumo(
                id=str(r[0]),
                device_id=str(r[1]),
                titulo=str(r[2]),
                modo=str(r[3]),
                categoria=str(r[4]),
                last_interaction_id=r[5],
                atualizado_em=str(r[6]),
            )
            return resumo, desserializar_mensagens(r[7])

    def remover_conversa(self, conversa_id: str, device_id: str) -> None:
        with self._conectar() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM conversas WHERE id = %s AND device_id = %s",
                (conversa_id, device_id),
            )
            conn.commit()


def criar_repositorio(cfg: Config) -> RepositorioRAG:
    """Cria o repositório PostgreSQL + pgvector; exige `DATABASE_URL` válida."""
    url = (cfg.database_url or "").strip()
    if not url.startswith(("postgresql://", "postgres://")):
        raise RuntimeError(
            "DATABASE_URL ausente ou inválida: a Mara usa somente PostgreSQL + pgvector. "
            "Defina no .env, por exemplo, DATABASE_URL=postgresql://usuario:senha@host:5432/banco "
            "(veja docs/migracao-postgres.md)."
        )
    return PostgresRepositorio(url)
