# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Pontuação única da busca híbrida da Mara, independente de banco de dados.

O PostgreSQL só armazena e entrega os candidatos (`LinhaChunk`); o ranking é inteiro em Python:
BM25 Okapi por palavra inteira + radicais + bigramas + expansão de domínio, fusão RRF com a
similaridade semântica (cosseno), prioridade de OMDs, penalização de sumário, reforço por
número de página, filtro de relevância e junção de trechos vizinhos.

Sem vetor de consulta (`None`, embedding indisponível) a busca usa só a parte lexical.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple

import numpy as np

from .chunking import SOBREPOSICAO, TRILHA_MAX
from .embeddings import expandir_termos_dominio, normalizar_texto_busca, radical_pt

RRF_K = 60  # constante padrão de Reciprocal Rank Fusion
BM25_K1 = 1.5
BM25_B = 0.72
DIMENSAO_EMBEDDING = 768

STOPWORDS_BUSCA = {
    "que", "qual", "quais", "como", "para", "dos", "das", "nos", "nas",
    "uma", "uns", "umas", "por", "com", "sobre", "segundo", "pelo", "pela",
    "pelos", "pelas", "sao", "tem", "ter", "ser", "esta", "este", "isso",
    "essa", "esse", "onde", "quando", "quem", "porque", "mais", "muito",
    "pode", "podem", "deve", "devem", "fazer", "falar", "dizer", "traga",
    "toda", "todo", "todos", "todas", "forma", "correta", "correto",
    "manual", "manuais", "clube", "clubes", "desbravador", "desbravadores",
    "dsa", "entao", "significa", "significado", "explica", "explicar",
    "existe", "existem", "queria", "saber", "diga", "fale", "mostrar",
}


@dataclass(frozen=True)
class TrechoRecuperado:
    chunk_id: int
    manual_titulo: str
    arquivo: str
    categoria: str
    pagina: int
    texto: str
    similaridade: float
    score_rrf: float


class LinhaChunk(NamedTuple):
    """Um chunk como vem do armazenamento (PostgreSQL)."""

    id: int
    manual_titulo: str
    arquivo: str
    categoria: str
    pagina: int
    texto: str
    embedding: np.ndarray
    manual_id: int
    ordem: int


def extrair_termos_nucleo_consulta(consulta_norm: str) -> list[str]:
    """Extrai tokens significativos da pergunta por palavra inteira (incluindo idades
    numéricas de 2 dígitos, siglas D1-D4/L1-L4 e o marcador preservado `nocorda`)."""
    brutos = re.findall(r"[a-z0-9_]{2,}", consulta_norm)
    termos = [
        t
        for t in brutos
        if t not in STOPWORDS_BUSCA
        and (
            len(t) >= 3
            or t.isdigit()
            or re.fullmatch(r"(?:d[1-4]|l[1-4]|lm|vi|mm|cm|km|ne)", t)
        )
    ]
    return list(dict.fromkeys(termos))


def _indexar_documento_lexical(texto: str) -> tuple[Counter[str], Counter[str], set[str], int]:
    """Pré-tokeniza um chunk por palavra inteira para cálculo exato de Okapi BM25,
    impedindo falsos positivos de substring (ex.: 'cor' em 'corda'/'decorar')."""
    norm = normalizar_texto_busca(texto)
    tokens = re.findall(r"[a-z0-9_]{2,}", norm)
    tf_palavras = Counter(tokens)
    tf_radicais = Counter(
        rad for rad in (radical_pt(t) for t in tokens) if len(rad) >= 4
    )
    bigramas = {f"{tokens[j]}_{tokens[j + 1]}" for j in range(len(tokens) - 1)}
    return tf_palavras, tf_radicais, bigramas, max(len(tokens), 1)


def _remover_selo_cabecalho(texto: str) -> str:
    if texto.startswith("[") and "]\n" in texto:
        return texto.split("]\n", 1)[1].strip()
    return texto.strip()


def _sobreposicao(anterior: str, seguinte: str, janela: int) -> tuple[int, int] | None:
    """Acha a cauda de `anterior` repetida no começo de `seguinte` (sobreposição do chunking).

    Devolve (posição onde começa em `seguinte`, tamanho) ou None. A cauda tem no máximo
    SOBREPOSICAO caracteres; exige >= 30 para não confundir com coincidência."""
    for k in range(min(len(anterior), SOBREPOSICAO), 29, -1):
        pos = seguinte.find(anterior[-k:], 0, janela + k)
        if pos >= 0:
            return pos, k
    return None


# Escala do gemini-embedding-001 (768d), medida com scripts/avaliar_rag.py: perguntas do acervo
# têm cosseno do 1º trecho de 0,69 a 0,83; fora do escopo, de 0,47 a 0,58. Os limiares de
# filtrar_trechos_relevantes foram calibrados no vetorizador de hashing e não recusam nada aqui.
PISO_SIMILARIDADE_GEMINI = 0.62


def aplicar_piso_semantico(trechos: list[TrechoRecuperado], piso: float = PISO_SIMILARIDADE_GEMINI) -> list[TrechoRecuperado]:
    """Sem nenhum trecho semanticamente próximo, a pergunta é fora do escopo (zero-token guard)."""
    if trechos and max(t.similaridade for t in trechos) < piso:
        return []
    return trechos


def filtrar_trechos_relevantes(
    candidatos: list[TrechoRecuperado],
    top_k: int = 6,
    somente_lexical: bool = False,
) -> list[TrechoRecuperado]:
    """Filtra dinamicamente apenas os trechos realmente relevantes à pergunta,
    evitando retornar sempre `top_k` trechos fixos com ruído de baixa relação."""
    if not candidatos:
        return []

    recorte = candidatos[:top_k]
    limiar_rrf_lexical = (1.0 / (RRF_K + 1)) + 1e-6
    if somente_lexical:
        # Sem semântica não há similaridade para desempatar: vale todo trecho com match lexical.
        return [t for t in recorte if t.score_rrf > limiar_rrf_lexical]

    melhor_sim = max(t.similaridade for t in recorte)
    limiar_rrf_forte = 0.026
    tem_algum_lexical = any(t.score_rrf > limiar_rrf_lexical for t in recorte)

    relevantes: list[TrechoRecuperado] = []
    for idx, t in enumerate(recorte):
        tem_lexical = t.score_rrf > limiar_rrf_lexical
        # Descarta trechos sem match lexical e com similaridade muito baixa
        if not tem_lexical and t.similaridade < 0.38:
            continue

        if tem_algum_lexical:
            # Mantém hits lexicais fortes (Top-3 com RRF sólido) mesmo em consultas curtas
            if tem_lexical and (
                idx == 0
                or (idx < 3 and t.score_rrf >= limiar_rrf_forte)
                or t.similaridade >= 0.14
            ):
                relevantes.append(t)
            elif not tem_lexical and t.similaridade >= max(0.62, melhor_sim - 0.06):
                relevantes.append(t)
        else:
            # Consulta puramente conceitual (sem palavras exatas): mantém apenas a faixa de topo
            if t.similaridade >= 0.45 and t.similaridade >= melhor_sim - 0.06:
                relevantes.append(t)

    # Se pelo menos o 1º colocado tinha cara de resposta válida (>= 0.48 ou match lexical), garante retorno
    if not relevantes and (recorte[0].similaridade >= 0.48 or tem_algum_lexical):
        return [recorte[0]]

    return relevantes


def _idf(n_docs: int, df: int) -> float:
    return math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))


@dataclass
class _Subconjunto:
    """Estatísticas de um filtro de categoria (ou do acervo inteiro), calculadas uma vez."""

    idxs: list[int]
    mat: np.ndarray
    df_palavras: Counter[str]
    df_radicais: Counter[str]
    avg_dl: float


@dataclass
class IndiceBusca:
    """Cache em memória do acervo: texto, embeddings e índice lexical pré-computado."""

    linhas: list[LinhaChunk]
    mat: np.ndarray
    docs_lex: list[tuple[Counter[str], Counter[str], set[str], int]]
    mapa_ordem: dict[tuple[int, int], tuple[int, str]]
    _subconjuntos: dict[str | None, _Subconjunto] = field(default_factory=dict)

    @classmethod
    def construir(cls, linhas: list[LinhaChunk]) -> "IndiceBusca":
        if linhas:
            mat = np.asarray([l.embedding for l in linhas], dtype=np.float32)
        else:
            mat = np.zeros((0, DIMENSAO_EMBEDDING), dtype=np.float32)
        docs_lex = [_indexar_documento_lexical(l.texto) for l in linhas]
        mapa_ordem = {(l.manual_id, l.ordem): (l.pagina, l.texto) for l in linhas}
        return cls(linhas, mat, docs_lex, mapa_ordem)

    def subconjunto(self, categoria: str | None) -> _Subconjunto:
        sub = self._subconjuntos.get(categoria)
        if sub is None:
            idxs = [
                i for i, l in enumerate(self.linhas) if categoria is None or l.categoria == categoria
            ]
            df_w: Counter[str] = Counter()
            df_r: Counter[str] = Counter()
            for i in idxs:
                df_w.update(self.docs_lex[i][0].keys())
                df_r.update(self.docs_lex[i][1].keys())
            avg_dl = sum(self.docs_lex[i][3] for i in idxs) / max(len(idxs), 1)
            sub = _Subconjunto(idxs, self.mat[idxs], df_w, df_r, avg_dl)
            self._subconjuntos[categoria] = sub
        return sub


def buscar(
    indice: IndiceBusca,
    vetor_consulta: np.ndarray | None,
    texto_consulta: str,
    top_k: int = 8,
    categoria: str | None = None,
) -> list[TrechoRecuperado]:
    """Busca híbrida. `vetor_consulta=None` desliga a parte semântica (só lexical)."""
    filtro_cat = categoria if (categoria and categoria != "TODAS") else None
    if not indice.linhas:
        return []
    sub = indice.subconjunto(filtro_cat)
    if not sub.idxs:
        return []
    linhas = [indice.linhas[i] for i in sub.idxs]
    docs_lex = [indice.docs_lex[i] for i in sub.idxs]
    n_docs = len(linhas)
    avg_dl = sub.avg_dl

    com_semantica = vetor_consulta is not None
    if com_semantica:
        q_vec = np.asarray(vetor_consulta, dtype=np.float32)
        q_norm = np.linalg.norm(q_vec)
        if q_norm > 0:
            q_vec = q_vec / q_norm
        sims = [float(x) for x in sub.mat @ q_vec]
    else:
        sims = [0.0] * n_docs

    consulta_norm = normalizar_texto_busca(texto_consulta)
    paginas_pedidas = [
        int(p) for p in re.findall(r"\bpag(?:ina)?s?\.?\s*(\d{1,3})\b", consulta_norm)
    ]

    termos_unicos = extrair_termos_nucleo_consulta(consulta_norm)
    menciona_omd = bool({"omd", "retificacao", "retifica", "ne"} & set(termos_unicos))
    radicais_por_termo = {
        t: radical_pt(t) for t in termos_unicos if len(radical_pt(t)) >= 4
    }
    radicais_unicos = list(dict.fromkeys(radicais_por_termo.values()))

    termos_expansao = [
        e
        for e in expandir_termos_dominio(set(termos_unicos), consulta_norm)
        if e not in termos_unicos
    ]

    idf = {t: _idf(n_docs, sub.df_palavras[t]) for t in termos_unicos}
    idf_rad = {r: _idf(n_docs, sub.df_radicais[r]) for r in radicais_unicos}
    idf_exp = {e: _idf(n_docs, sub.df_palavras[e]) for e in termos_expansao}
    bigramas_q = [
        f"{termos_unicos[k]}_{termos_unicos[k + 1]}"
        for k in range(len(termos_unicos) - 1)
    ]

    scores_lex: list[float] = []
    cobertura_doc: list[float] = []
    total_nucleo = len(termos_unicos)

    for idx_linha in range(n_docs):
        tf_w, tf_r, bgs, dl = docs_lex[idx_linha]
        norm_dl = 1.0 - BM25_B + BM25_B * (dl / max(avg_dl, 1.0))
        score_l = 0.0
        cobertos = 0

        for t in termos_unicos:
            cnt = tf_w.get(t, 0)
            rad = radicais_por_termo.get(t)
            cnt_r = tf_r.get(rad, 0) if rad else 0
            if cnt > 0:
                cobertos += 1
                score_l += idf[t] * (
                    (cnt * (BM25_K1 + 1.0)) / (cnt + BM25_K1 * norm_dl)
                )
            elif cnt_r > 0 and rad is not None:
                cobertos += 1
                score_l += (
                    idf_rad[rad]
                    * 0.72
                    * ((cnt_r * (BM25_K1 + 1.0)) / (cnt_r + BM25_K1 * norm_dl))
                )

        for bg in bigramas_q:
            if bg in bgs:
                score_l += 3.0

        cob = (cobertos / total_nucleo) if total_nucleo > 0 else 0.0
        cobertura_doc.append(cob)

        # Expansão semântica de atributo só bonifica chunks que já ancoram no núcleo da pergunta
        if cobertos >= 1 and termos_expansao:
            peso_exp = 0.42 if cob >= 0.66 else 0.18
            for exp in termos_expansao:
                cnt_e = tf_w.get(exp, 0)
                if cnt_e > 0:
                    score_l += (
                        idf_exp[exp]
                        * peso_exp
                        * ((cnt_e * (BM25_K1 + 1.0)) / (cnt_e + BM25_K1 * norm_dl))
                    )

        if score_l > 0.0 and total_nucleo > 0:
            score_l *= 0.45 + 1.10 * (cob ** 2)

        scores_lex.append(score_l)

    rank_sem: dict[int, int] = {}
    if com_semantica:
        ordem_sem = sorted(range(n_docs), key=lambda i: sims[i], reverse=True)
        rank_sem = {idx: pos + 1 for pos, idx in enumerate(ordem_sem)}

    indices_com_match = [i for i, sc in enumerate(scores_lex) if sc > 0]
    ordem_lex = sorted(indices_com_match, key=lambda i: scores_lex[i], reverse=True)
    rank_lex = {idx: pos + 1 for pos, idx in enumerate(ordem_lex)}

    candidatos: list[TrechoRecuperado] = []
    for i, linha in enumerate(linhas):
        rrf = 1.0 / (RRF_K + rank_sem[i]) if com_semantica else 0.0
        if i in rank_lex:
            cob_i = cobertura_doc[i]
            rrf += (1.35 / (RRF_K + rank_lex[i])) + (
                0.005 * cob_i if cob_i >= 0.66 else 0.0
            )
            if linha.texto.startswith("[NORMA ATUALIZADORA OFICIAL DSA") and (
                cob_i >= 0.75 or menciona_omd
            ):
                rrf *= 1.12
        # Penaliza páginas de Sumário (pontilhados longos .......) para priorizar o conteúdo real
        if "........" in linha.texto:
            rrf *= 0.25
        # Impulso explícito quando o usuário cita número de página ("página 127"), só para trechos
        # que já casam com a pergunta: senão "página 3" puxaria qualquer pág. 3 e furaria o filtro.
        if paginas_pedidas and i in rank_lex:
            if linha.pagina in paginas_pedidas:
                rrf += 0.12
            elif any(abs(linha.pagina - p) == 1 for p in paginas_pedidas):
                rrf += 0.03

        candidatos.append(
            TrechoRecuperado(
                chunk_id=linha.id,
                manual_titulo=linha.manual_titulo,
                arquivo=linha.arquivo,
                categoria=linha.categoria,
                pagina=linha.pagina,
                texto=linha.texto,
                similaridade=sims[i],
                score_rrf=rrf,
            )
        )

    coord_por_id = {l.id: (l.manual_id, l.ordem) for l in linhas}
    candidatos.sort(key=lambda t: (t.score_rrf, t.similaridade), reverse=True)
    filtrados = filtrar_trechos_relevantes(candidatos, top_k=top_k, somente_lexical=not com_semantica)
    if not filtrados:
        return []
    return _juntar_vizinhos(filtrados, coord_por_id, indice.mapa_ordem)


def _juntar_vizinhos(
    filtrados: list[TrechoRecuperado],
    coord_por_id: dict[int, tuple[int, int]],
    mapa_ordem: dict[tuple[int, int], tuple[int, str]],
) -> list[TrechoRecuperado]:
    """Costura os vizinhos imediatos (ordem-1 e ordem+1) nos 3 primeiros resultados, para que
    diálogos, cerimônias e listas em páginas longas nunca sejam cortados na metade. A
    sobreposição que o chunking repete entre chunks consecutivos é removida na junção."""
    consumidas = {coord_por_id[t.chunk_id] for t in filtrados if t.chunk_id in coord_por_id}
    enriquecidos: list[TrechoRecuperado] = []
    for pos, trecho in enumerate(filtrados):
        coord = coord_por_id.get(trecho.chunk_id)
        if pos < 3 and coord is not None:
            man_id, ord_atual = coord
            ant: str | None = None
            prox: str | None = None
            texto = trecho.texto

            viz = mapa_ordem.get((man_id, ord_atual - 1))
            if (
                viz
                and (man_id, ord_atual - 1) not in consumidas
                and viz[0] == trecho.pagina  # outra página levaria a citação errada
                and "........" not in viz[1]
            ):
                consumidas.add((man_id, ord_atual - 1))
                ant = _remover_selo_cabecalho(viz[1])
                sob = _sobreposicao(ant, texto, janela=len(texto))
                if sob:
                    ant = ant[: -sob[1]].rstrip()

            viz = mapa_ordem.get((man_id, ord_atual + 1))
            if (
                viz
                and (man_id, ord_atual + 1) not in consumidas
                and viz[0] == trecho.pagina  # outra página levaria a citação errada
                and "........" not in viz[1]
            ):
                consumidas.add((man_id, ord_atual + 1))
                prox = _remover_selo_cabecalho(viz[1])
                sob = _sobreposicao(texto, prox, janela=TRILHA_MAX + 2)
                if sob:
                    prox = prox[sob[0] + sob[1]:].lstrip()

            partes = [p for p in (ant, texto, prox) if p]
            if len(partes) > 1:
                trecho = TrechoRecuperado(
                    chunk_id=trecho.chunk_id,
                    manual_titulo=trecho.manual_titulo,
                    arquivo=trecho.arquivo,
                    categoria=trecho.categoria,
                    pagina=trecho.pagina,
                    texto="\n\n".join(partes),
                    similaridade=trecho.similaridade,
                    score_rrf=trecho.score_rrf,
                )
        enriquecidos.append(trecho)
    return enriquecidos
