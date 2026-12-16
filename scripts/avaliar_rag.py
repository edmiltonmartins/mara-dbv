# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Avalia a busca da Mara com embeddings REAIS (gemini-embedding-001), fora do pytest.

O benchmark do pytest usa o vetorizador de hashing; aqui os casos são os mesmos
(`CASOS_GOLDEN_BENCHMARK`), mas o acervo de `data/manuais/` é indexado com o `Embedder` real.
Mede os modos híbrido e só lexical: acerto top-1/top-3, MRR e tamanho médio do contexto, além
de quantas perguntas fora do escopo são recusadas (a base dos limiares de
`filtrar_trechos_relevantes`).

Os vetores (trechos e perguntas) ficam em `data/cache_avaliacao/embeddings.npz` (ignorado pelo
git): a primeira execução paga a API, as seguintes são grátis. A chave vem de `Config.carregar()`
e nunca é impressa.

Uso:
    python scripts/avaliar_rag.py                         # PostgreSQL temporário (pgserver)
    python scripts/avaliar_rag.py --database-url postgresql://...   # APAGA as tabelas desse banco
    python scripts/avaliar_rag.py --env caminho/.env      # .env em outro lugar (ex.: worktree)
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
sys.path.insert(0, str(RAIZ / "tests"))

from test_rag_benchmark import CASOS_GOLDEN_BENCHMARK  # noqa: E402  (fonte única dos casos)

from chatdbv import config as cfg_mod  # noqa: E402
from chatdbv.db import PostgresRepositorio  # noqa: E402
from chatdbv.busca import PISO_SIMILARIDADE_GEMINI, aplicar_piso_semantico  # noqa: E402
from chatdbv.embeddings import Embedder  # noqa: E402
from chatdbv.ingestao import ingerir_arquivo  # noqa: E402

CACHE = RAIZ / "data" / "cache_avaliacao" / "embeddings.npz"
TOP_K = 6  # mesmo recorte do benchmark do pytest

# Perguntas que a Mara deve recusar (sem trecho relevante): validam o piso dos limiares.
FORA_DE_ESCOPO = (
    "qual a capital da França?",
    "me dá uma receita de bolo de cenoura",
    "quem ganhou a copa do mundo de 2014?",
    "como instalar o Windows 11 no notebook?",
    "qual o melhor celular para jogar Free Fire?",
    "explique a fotossíntese em detalhes",
    "quanto é 345 vezes 12?",
    "quem é o presidente dos Estados Unidos?",
    "qual o resultado do jogo do Flamengo ontem?",
    "me ajuda a fazer meu dever de matemática sobre frações",
    "como faço para ganhar dinheiro na internet?",
    "qual o melhor filme da Marvel?",
    "escreve uma redação sobre o meio ambiente para a escola",
    "como funciona a bolsa de valores?",
    "qual a previsão do tempo para amanhã?",
    "me conta uma piada",
    "como se faz um bolo de chocolate sem forno?",
    "quantos planetas tem o sistema solar?",
    "qual a idade mínima para tirar carteira de motorista?",
    "como baixar músicas no celular?",
)


class EmbedderComCache:
    """Embedder real com cache em disco; falhas da API abortam (não há fallback silencioso)."""

    def __init__(self, real: Embedder) -> None:
        self.real = real
        self.identidade = real.identidade
        self.cache: dict[str, np.ndarray] = {}
        self.chamadas_api = 0
        if CACHE.exists():
            with np.load(CACHE, allow_pickle=False) as z:
                self.cache = dict(zip(z["chaves"].tolist(), z["vetores"]))

    def _chave(self, tipo: str, texto: str) -> str:
        return hashlib.sha1(f"{self.identidade}|{tipo}|{texto}".encode()).hexdigest()

    def salvar(self) -> None:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        chaves = list(self.cache)
        np.savez_compressed(
            CACHE,
            chaves=np.array(chaves),
            vetores=np.asarray([self.cache[c] for c in chaves], dtype=np.float32),
        )

    def documentos(self, textos: list[str]) -> list[np.ndarray]:
        chaves = [self._chave("doc", t) for t in textos]
        faltam = [i for i, c in enumerate(chaves) if c not in self.cache]
        if faltam:
            self.chamadas_api += len(faltam)
            for ini in range(0, len(faltam), 50):
                lote = faltam[ini : ini + 50]
                for tentativa in range(8):
                    try:
                        vetores = self.real.documentos([textos[i] for i in lote])
                        break
                    except RuntimeError as exc:
                        # Plano gratuito: ~100 textos/min. Espera a janela e repete o mesmo lote.
                        if "429" not in str(exc) or tentativa == 7:
                            raise
                        print("  cota por minuto atingida; aguardando 65 s...", flush=True)
                        time.sleep(65)
                for i, v in zip(lote, vetores):
                    self.cache[chaves[i]] = v
                self.salvar()  # não perde o que já foi pago se uma chamada seguinte falhar
        return [self.cache[c] for c in chaves]

    def consulta(self, pergunta: str) -> np.ndarray:
        chave = self._chave("q", pergunta)
        if chave not in self.cache:
            vetor = self.real.consulta(pergunta)
            if vetor is None:
                raise RuntimeError(f"Embedding da pergunta falhou (veja o log): {pergunta!r}")
            self.chamadas_api += 1
            self.cache[chave] = vetor
        return self.cache[chave]


def posicao_do_acerto(trechos, esperados: tuple[str, ...]) -> int | None:
    """Menor k tal que o texto dos k primeiros trechos contém todos os termos (regra do benchmark)."""
    acumulado = ""
    for k, t in enumerate(trechos, start=1):
        acumulado += "\n" + t.texto.lower()
        if all(e.lower() in acumulado for e in esperados):
            return k
    return None


def avaliar(repo: PostgresRepositorio, emb: EmbedderComCache, vetores: dict[str, np.ndarray | None]) -> dict:
    posicoes: list[int | None] = []
    sims_acervo: list[float] = []
    contextos: list[int] = []
    falhas: list[str] = []
    for pergunta, esperados in CASOS_GOLDEN_BENCHMARK:
        brutos = repo.buscar_hibrido(vetores[pergunta], pergunta, top_k=TOP_K)
        if brutos and vetores[pergunta] is not None:
            sims_acervo.append(max(t.similaridade for t in brutos))
        trechos = _buscar(repo, vetores[pergunta], pergunta)
        pos = posicao_do_acerto(trechos, esperados)
        posicoes.append(pos)
        contextos.append(sum(len(t.texto) for t in trechos))
        if pos is None or pos > 3:
            falhas.append(f"{pergunta} (posição {pos})")
    n = len(posicoes)
    recusadas = 0
    sims_fora: list[float] = []
    for q in FORA_DE_ESCOPO:
        brutos = repo.buscar_hibrido(vetores.get(q), q, top_k=TOP_K)
        if brutos and vetores.get(q) is not None:
            sims_fora.append(max(t.similaridade for t in brutos))
        recusadas += not _buscar(repo, vetores.get(q), q)
    return {
        "top1": sum(1 for p in posicoes if p == 1) / n,
        "top3": sum(1 for p in posicoes if p is not None and p <= 3) / n,
        "mrr": sum(1 / p for p in posicoes if p) / n,
        "contexto_medio": sum(contextos) / n,
        "fora_recusadas": f"{recusadas}/{len(FORA_DE_ESCOPO)}",
        "falhas": falhas,
        "margem": (min(sims_acervo, default=0.0), max(sims_fora, default=0.0)),
    }


def _buscar(repo: PostgresRepositorio, vetor, pergunta: str):
    """Mesmo caminho do MotorRAG.recuperar: busca híbrida e, com vetor real, o piso semântico."""
    trechos = repo.buscar_hibrido(vetor, pergunta, top_k=TOP_K)
    return aplicar_piso_semantico(trechos) if vetor is not None else trechos


def main() -> int:
    ap = argparse.ArgumentParser(description="Avaliação do RAG com embeddings reais")
    ap.add_argument("--database-url", default="", help="PostgreSQL+pgvector (APAGA as tabelas); padrão: pgserver temporário")
    ap.add_argument("--env", default="", help="caminho de um .env alternativo")
    args = ap.parse_args()

    if args.env:
        cfg_mod.ARQUIVO_ENV = Path(args.env)
    cfg = cfg_mod.Config.carregar()
    real = Embedder(cfg)
    if real.usando_fallback_local:
        print("ERRO: sem GEMINI_API_KEY utilizável; esta avaliação exige embeddings reais.", file=sys.stderr)
        return 1
    emb = EmbedderComCache(real)

    with tempfile.TemporaryDirectory(prefix="mara_aval_") as tmp:
        url = args.database_url
        srv = None
        repo = None
        if not url:
            import pgserver

            srv = pgserver.get_server(Path(tmp) / "pg", cleanup_mode="stop")
            url = srv.get_uri()
        try:
            repo = PostgresRepositorio(url)
            repo.inicializar_esquema()
            import psycopg

            with psycopg.connect(url, autocommit=True) as conn:
                conn.execute("TRUNCATE feedback, conversas, chunks, manuais RESTART IDENTITY CASCADE")

            pasta = cfg.pasta_manuais
            arquivos = sorted(pasta.glob("*.md")) + sorted(pasta.glob("omd_*.pdf"))
            for arq in arquivos:
                ingerir_arquivo(arq, repo, emb)
            print(f"Acervo: {len(arquivos)} arquivos, {sum(m.total_chunks for m in repo.listar_manuais())} trechos")

            perguntas = [q for q, _ in CASOS_GOLDEN_BENCHMARK] + list(FORA_DE_ESCOPO)
            vetores = {q: emb.consulta(q) for q in perguntas}
            emb.salvar()

            print(f"Modelo: {emb.identidade} | chamadas à API nesta execução: {emb.chamadas_api}\n")
            sem_vetor = {q: None for q in perguntas}
            for nome, vs in (("híbrido", vetores), ("só lexical", sem_vetor)):
                r = avaliar(repo, emb, vs)
                print(
                    f"[{nome:10}] top-1 {r['top1']:.1%} | top-3 {r['top3']:.1%} | MRR {r['mrr']:.3f} | "
                    f"contexto médio {r['contexto_medio']:.0f} car. | fora de escopo recusadas {r['fora_recusadas']}"
                )
                if vs is vetores:
                    print(f"    cosseno do 1º trecho: acervo >= {r['margem'][0]:.3f} | fora do escopo <= {r['margem'][1]:.3f}"
                          f" | piso {PISO_SIMILARIDADE_GEMINI}")
                for f in r["falhas"]:
                    print(f"    falhou: {f}")
        finally:
            if repo is not None:
                repo.fechar()
            if srv is not None:
                srv.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
