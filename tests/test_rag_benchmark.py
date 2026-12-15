# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Golden Benchmark automatizado de precisão do RAG da Mara (35 perguntas reais DSA).

Garante que perguntas fatuais básicas e avançadas de investidura (cores das 6 classes,
idades, livros atualizados pela OMD 021, nós com e sem acento, ideais retificados pela
OMD 010, emblemas D1-D4 e L1-L4, medidas em mm/cm, saudação Maranata, silvos de apito,
abertura de reunião, desfile no sábado OMD 004 e uniforme de casamento OMD 009)
recuperem sempre a resposta oficial correta entre os Top-3 trechos.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import psycopg
import pytest

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from chatdbv.db import (
    PostgresRepositorio,
    _indexar_documento_lexical,
    extrair_termos_nucleo_consulta,
)
from chatdbv.embeddings import _vetor_hashing_local, normalizar_texto_busca
from chatdbv.ingestao import ingerir_arquivo


class HashingOfflineEmbedder:
    """Usa o vetorizador local 768d real da Mara sem depender de rede ou chave de API."""

    identidade = "teste@768"

    def documentos(self, textos: list[str]) -> list[np.ndarray]:
        return [_vetor_hashing_local(t, 768) for t in textos]

    def consulta(self, pergunta: str) -> np.ndarray:
        return _vetor_hashing_local(pergunta, 768)


# (pergunta_real, subpalavras_obrigatorias_em_algum_top3)
CASOS_GOLDEN_BENCHMARK: tuple[tuple[str, tuple[str, ...]], ...] = (
    # 1-6: Cores oficiais das 6 Classes Regulares
    ("qual é a cor da classe de amigo?", ("azul",)),
    ("qual a cor da classe de companheiro?", ("vermelho",)),
    ("qual é a cor oficial da classe de pesquisador?", ("verde",)),
    ("qual a cor da classe de pioneiro?", ("cinza",)),
    ("qual é a cor da classe de excursionista?", ("roxo",)),
    ("qual a cor da classe de guia?", ("amarelo",)),
    # 7-12: Idades mínimas e classes avançadas
    ("qual a idade mínima para a classe de amigo e qual sua classe avançada?", ("10 anos", "amigo da natureza")),
    ("com quantos anos faz a classe de companheiro?", ("11 anos",)),
    ("qual a idade da classe de pesquisador?", ("12 anos",)),
    ("qual a idade mínima da classe de pioneiro?", ("13 anos",)),
    ("com quantos anos ingressa na classe de excursionista?", ("14 anos",)),
    ("qual a idade mínima da classe de guia?", ("15 anos",)),
    # 13-16: Livros oficiais atualizados (OMD 015 e OMD 021/2024)
    ("qual é o livro de leitura obrigatório da classe de amigo?", ("vaso de barro",)),
    ("qual o novo livro da classe de companheiro atualizado pela OMD 021?", ("um simples lanche",)),
    ("qual o livro da classe de pioneiro na atualização da DSA?", ("galápagos",)),
    ("qual o livro obrigatório da classe de guia?", ("livro amargo",)),
    # 17-20: Nós e Amarras (com acento e sem acento como digitado no celular)
    ("quais são os nós básicos exigidos na classe de amigo?", ("lais de guia", "direito")),
    ("para que serve o nó direito e o nó escota?", ("espessuras diferentes",)),
    ("como funciona o no catau para encurtar corda?", ("encurtar",)),
    ("quais os nos da classe de amigo?", ("simples", "cego", "direito")),
    # 21-25: Ideais (OMD 010), Hino e Saudação Maranata
    ("quais são os ideais dos desbravadores e o propósito faz parte?", ("voto", "lei", "alvo", "lema", "objetivo")),
    ("quem compôs o hino dos desbravadores e em que ano foi oficializado?", ("henry", "1949", "1952")),
    ("qual a letra completa do hino oficial dos desbravadores?", ("servos do rei dos reis", "galardão")),
    ("o que significam os quatro dedos e o polegar na saudação Maranata?", ("amar", "anunciar", "apressar", "aguardar")),
    ("qual a resposta oficial para a saudação Maranata?", ("o senhor logo vem",)),
    # 26-30: Emblemas (D1 a D4, L1 a L3), Cores do Triângulo, Bandeira e Bandeirim
    ("qual o significado da cor azul e da cor amarela no triângulo dos desbravadores?", ("lealdade", "excelência")),
    ("o que representam o escudo e a espada no emblema dos desbravadores?", ("escudo da fé", "palavra de deus")),
    ("onde fica o emblema D1 na manga da camisa do uniforme de gala?", ("manga direita", "50 mm")),
    ("qual a diferença entre os emblemas L1, L2 e L3 de liderança?", ("octógono", "líder máster")),
    ("qual o tamanho oficial da bandeira dos desbravadores e do bandeirim da unidade?", ("135", "90", "55 cm")),
    # 31-35: Civismo, Apito, Abertura e OMDs Administrativas (004, 009, 011, 012)
    ("quantos silvos de apito são dados para reunir o clube na abertura?", ("dois silvos longos", "dois silvos curtos")),
    ("como o capitão apresenta a unidade ao diretor na abertura da reunião?", ("apresenta a unidade", "permissão concedida")),
    ("qual a idade mínima para ser diretor de clube e conselheiro segundo a OMD 011?", ("18 anos", "16 anos")),
    ("o clube de desbravadores pode participar de desfile cívico no sábado?", ("sábado", "desfiles cívicos")),
    ("como funciona o uniforme especial de casamento para líderes na OMD 009?", ("blazer branco", "gravata preta")),
    # 36-37: níveis de liderança (cartão Líder / Líder máster)
    ("qual livro o candidato a líder máster deve ler?", ("ciência do bom viver",)),
    ("quantos anos completos o candidato a líder máster precisa ter para iniciar a classe?", ("18 anos completos para iniciar",)),
)


@pytest.fixture(scope="module")
def repo_acervo_benchmark(_esquema_pronto: str) -> tuple[PostgresRepositorio, HashingOfflineEmbedder]:
    """Indexa todos os manuais Markdown e OMDs oficiais num banco isolado para validação rápida em CI."""
    with psycopg.connect(_esquema_pronto, autocommit=True) as conn:
        conn.execute("TRUNCATE feedback, conversas, chunks, manuais RESTART IDENTITY CASCADE")
    repo = PostgresRepositorio(_esquema_pronto)
    embedder = HashingOfflineEmbedder()

    manuais_dir = RAIZ / "data" / "manuais"
    arquivos = sorted(manuais_dir.glob("*.md")) + sorted(manuais_dir.glob("omd_*.pdf"))
    assert len(arquivos) >= 35, "Acervo oficial DSA incompleto em data/manuais"

    for arq in arquivos:
        ingerir_arquivo(arq, repo, embedder)

    return repo, embedder


def test_tokenizacao_palavra_inteira_nao_confunde_cor_com_corda_ou_decorar() -> None:
    """Garante que 'cor' jamais dê match falso dentro de 'corda', 'decorar' ou 'socorros'."""
    tf_w, tf_r, _, _ = _indexar_documento_lexical(
        "Decorar versículos, cuidar da corda e prestar primeiros socorros."
    )
    assert "cor" not in tf_w
    assert "cor" not in tf_r
    assert "corda" in tf_w
    assert "decorar" in tf_w


def test_preservacao_substantivo_no_e_nos_sem_colidir_com_preposicao() -> None:
    """Garante que 'nó' e 'nós' gerem o marcador `nocorda`, enquanto 'no bolso' não gera."""
    q_com_acento = normalizar_texto_busca("Quais são os nós da classe de Amigo e o nó direito?")
    termos_acento = extrair_termos_nucleo_consulta(q_com_acento)
    assert "nocorda" in termos_acento

    q_sem_acento_mobile = normalizar_texto_busca("como fazer o no direito e os nos da classe de amigo")
    assert "nocorda" in extrair_termos_nucleo_consulta(q_sem_acento_mobile)

    q_preposicao = normalizar_texto_busca("Onde fica a insígnia no bolso direito e nos bolsos da camisa?")
    assert "nocorda" not in extrair_termos_nucleo_consulta(q_preposicao)


@pytest.mark.parametrize(
    ("pergunta", "esperados"),
    CASOS_GOLDEN_BENCHMARK,
    ids=[f"Q{i + 1:02d}" for i in range(len(CASOS_GOLDEN_BENCHMARK))],
)
def test_golden_benchmark_top3_assertividade_dsa(
    repo_acervo_benchmark: tuple[PostgresRepositorio, HashingOfflineEmbedder],
    pergunta: str,
    esperados: tuple[str, ...],
) -> None:
    repo, embedder = repo_acervo_benchmark
    vetor_q = embedder.consulta(pergunta)
    trechos = repo.buscar_hibrido(vetor_q, pergunta, top_k=6)

    assert len(trechos) >= 1, f"Nenhum trecho retornado para: {pergunta}"
    top3_concatenado = "\n".join(t.texto.lower() for t in trechos[:3])

    for termo_esperado in esperados:
        assert termo_esperado.lower() in top3_concatenado, (
            f"Falha no Golden Benchmark para '{pergunta}': "
            f"termo esperado '{termo_esperado}' ausente no Top-3 "
            f"({[(t.arquivo, t.pagina, round(t.score_rrf, 4)) for t in trechos[:3]]})"
        )
