# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Embeddings via Gemini (gemini-embedding-001, 768 dimensões). Vetorizador local por
hashing só sem chave ou no Vertex AI Express (USE_VERTEXAI), cujo endpoint de embeddings
exige projeto GCP."""
from __future__ import annotations

import hashlib
import logging
import re
import time
import unicodedata
from typing import Literal

import numpy as np
from google import genai
from google.genai import types

from .config import Config, criar_cliente_genai

TipoTarefa = Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"]
LOTE = 50


def normalizar(vetor: list[float] | np.ndarray) -> np.ndarray:
    """gemini-embedding-001 só devolve vetores normalizados em 3072 dims; abaixo disso
    é obrigatório normalizar manualmente (docs oficiais) para a similaridade de cosseno valer."""
    v = np.asarray(vetor, dtype=np.float32)
    norma = np.linalg.norm(v)
    return v / norma if norma > 0 else v


_SINONIMOS_DOMINIO_DBV: tuple[tuple[tuple[str, ...], str], ...] = (
    (("gema", "gemas", "verso", "versos", "versiculo", "versiculos", "biblico", "biblicos", "biblia", "decorar"), "gemas versos versiculos biblicos descoberta espiritual memorizar"),
    (("casamento", "noivo", "noiva", "noivos", "teto", "cerimonia"), "casamento noivos guarda honra teto aco omd 009"),
    (("idade", "idades", "aniversario", "corte", "ingresso", "etaria", "etario"), "idades idade minima corte etario aniversario ano civil 10 11 12 13 14 15 16 18 omd 011"),
    (("livro", "livros", "leitura"), "livros leitura clube livro juvenil vaso barro simples lanche alem magia expedicao galapagos fim comeco amargo omd 021"),
    (("calma", "autismo", "autista", "tea", "tdah", "neurodivergente", "girassol", "inclusao"), "espaco calma map inclusao cordao girassol tea"),
    (("rud", "gala", "caqui", "insignia", "insignias", "bolso", "bolsos", "manga", "mangas", "faixa"), "rud regulamento uniforme gala insignias bolsos mangas costura ombro cm mm"),
    (("arganel", "prendedor", "lenco"), "lenco arganel prendedor amarelo d2 d4"),
    (("sabado", "desfile", "civico"), "desfile sabado civico omd 004"),
    (("apresentar", "apresentacao", "abertura", "comando", "silvo", "silvos", "apito"), "civismo abertura reuniao silvos longos curtos capitao apresenta unidade diretor senhor logo vem permissao entrar forma"),
)

_COLOCACOES_NO_CORDA_RE = re.compile(
    r"\bnos?\s+(?:simples|cego|direito|cirurgiao|lais|escota|catau|pescador|fateixa|fiel|ribeira|"
    r"correr|oito|azelha|amarras?|basicos?|exigidos|da\s+classe|de\s+amigo|de\s+companheiro|de\s+pioneiro)\b"
)

_TERMOS_CLASSES = {
    "classe", "classes", "amigo", "companheiro", "pesquisador", "pioneiro",
    "excursionista", "guia", "cartao", "cartoes", "divisa", "divisas", "boton", "botons",
}

_TERMOS_ESPECIALIDADES = {
    "especialidade", "especialidades", "mestrado", "mestrados", "area", "areas", "fundo",
}

_SUFIXOS_PT = (
    "acoes", "acao", "amentos", "amento", "idades", "idade", "mente",
    "arem", "erem", "irem", "ando", "endo", "indo", "aram", "eram", "iram",
    "adas", "ados", "ada", "ado", "avas", "avam", "ava", "iam", "ias",
    "oes", "aes", "ais", "eis", "ois", "ores", "oras", "or",
    "ar", "er", "ir", "am", "em", "os", "as", "es", "a", "o", "e",
)


def radical_pt(palavra: str) -> str:
    """Extrai radical morfológico leve em português (ex.: apresentar/apresentação/apresentam -> apresent)."""
    if len(palavra) <= 4:
        return palavra
    for suf in _SUFIXOS_PT:
        if palavra.endswith(suf) and len(palavra) - len(suf) >= 4:
            return palavra[: -len(suf)]
    return palavra[:6]


def _sem_acentos(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto.lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalizar_texto_busca(texto: str) -> str:
    """Normaliza texto para indexação e busca preservando o substantivo acentuado
    'nó'/'nós' (arte de acampar) antes da remoção de diacríticos, impedindo que
    colida com a preposição 'no'/'nos' ou seja descartado como stopword."""
    baixo = (texto or "").lower()
    baixo = re.sub(r"\bnó\b", " nocorda ", baixo)
    baixo = re.sub(r"\bnós\b", " nocorda nos ", baixo)
    limpo = _sem_acentos(baixo)
    if _COLOCACOES_NO_CORDA_RE.search(limpo):
        limpo = f"{limpo} nocorda"
    return limpo


def expandir_termos_dominio(palavras_set: set[str], texto_norm: str = "") -> list[str]:
    """Expande consultas de atributos (cor, idade, ideais, emblemas, hino, apito,
    saudação, uniforme) com o vocabulário-alvo dos manuais oficiais da DSA."""
    extras: list[str] = []

    if palavras_set & {"cor", "cores"}:
        if palavras_set & _TERMOS_CLASSES:
            extras.extend(["azul", "vermelho", "verde", "cinza", "roxo", "vinho", "bordo", "amarelo", "ouro"])
        elif palavras_set & _TERMOS_ESPECIALIDADES:
            extras.extend(["azul", "marrom", "vermelho", "verde", "branco", "amarelo", "roxo", "lilas"])
        else:
            extras.extend([
                "azul", "vermelho", "amarelo", "branco", "verde", "cinza", "roxo", "caqui",
                "lealdade", "sacrificio", "excelencia", "pureza",
            ])

    if palavras_set & {"idade", "idades", "anos", "etaria", "etario"}:
        extras.extend(["anos", "idade", "minima", "10", "11", "12", "13", "14", "15", "16", "18", "omd", "011"])

    if palavras_set & {"ideais", "ideal", "voto", "lei", "alvo", "lema", "objetivo", "proposito"}:
        extras.extend(["ideais", "voto", "lei", "alvo", "lema", "objetivo", "fidelidade", "biblia", "omd", "010"])

    if palavras_set & {
        "triangulo", "emblema", "emblemas", "simbolo", "simbolos", "escudo", "espada",
        "bandeira", "bandeirim", "bandeirola", "d1", "d2", "d3", "d4", "l1", "l2", "l3", "l4",
    }:
        extras.extend([
            "triangulo", "invertido", "escudo", "espada", "lealdade", "pureza",
            "sacrificio", "excelencia", "trindade", "d1", "d2", "d3", "d4", "l1", "l2", "l3", "l4",
        ])

    if "hino" in palavras_set:
        extras.extend(["hino", "henry", "bergh", "1949", "1952", "servos", "marchamos", "galardao"])

    if palavras_set & {"maranata", "saudacao", "polegar", "dedos"}:
        extras.extend([
            "maranata", "saudacao", "quatro", "dedos", "polegar",
            "amar", "anunciar", "apressar", "aguardar", "senhor", "logo", "vem",
        ])

    if palavras_set & {"apito", "silvo", "silvos", "abertura", "apresentacao", "apresentar"}:
        extras.extend([
            "silvos", "longos", "curtos", "apito", "abertura",
            "capitao", "apresenta", "unidade", "diretor", "permissao", "forma",
        ])

    if palavras_set & {
        "rud", "gala", "caqui", "insignia", "insignias", "bolso", "bolsos",
        "manga", "mangas", "faixa", "lenco", "arganel", "prendedor", "platina", "tira", "tarjeta",
    }:
        extras.extend(["rud", "uniforme", "gala", "manga", "bolso", "costura", "ombro", "tampa", "cm", "mm"])

    if "7 de setembro" in texto_norm:
        extras.extend(["desfile", "sabado", "civico", "omd", "004"])

    for gatilhos, termos_exp in _SINONIMOS_DOMINIO_DBV:
        if palavras_set & set(gatilhos):
            extras.extend(termos_exp.split())

    return list(dict.fromkeys(extras))


def _vetor_hashing_local(texto: str, dimensao: int = 768) -> np.ndarray:
    """Vetorizador denso 768d com normalização sem acentos, radicais morfológicos PT-BR,
    n-gramas de subpalavras e expansão semântica por palavra inteira do domínio Desbravadores."""
    v = np.zeros(dimensao, dtype=np.float32)
    limpo = normalizar_texto_busca(texto)
    palavras_base = re.findall(r"[a-z0-9_]{2,}", limpo)
    palavras_set = set(palavras_base)

    # Expansão semântica apenas por palavra inteira (evita falsos disparos por substring)
    expansoes = expandir_termos_dominio(palavras_set, limpo)
    palavras = palavras_base

    features: list[tuple[str, float]] = []
    for i, p in enumerate(palavras):
        peso_palavra = (
            2.6
            if re.fullmatch(r"(?:d[1-4]|l[1-4]|lm|lma|omd|rud|sgc|dsa|nocorda|\d{2,3})", p)
            else 2.0
        )
        rad = radical_pt(p)
        features.append((f"w:{p}", peso_palavra))
        if len(rad) >= 4:
            features.append((f"st:{rad}", 1.85))
        if i + 1 < len(palavras):
            rad_next = radical_pt(palavras[i + 1])
            features.append((f"b:{p}_{palavras[i + 1]}", 2.4))
            features.append((f"sb:{rad}_{rad_next}", 2.1))
        if len(p) >= 4:
            for j in range(len(p) - 2):
                features.append((f"c:{p[j : j + 3]}", 0.40))

    # Termos expandidos entram com peso suave para enriquecer recall sem diluir o núcleo da consulta
    for exp in expansoes:
        if exp not in palavras_set:
            features.append((f"w:{exp}", 0.65))
            rad_exp = radical_pt(exp)
            if len(rad_exp) >= 4:
                features.append((f"st:{rad_exp}", 0.50))

    for token, peso in features:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little")
        idx = h % dimensao
        sinal = 1.0 if ((h >> 32) & 1) == 0 else -1.0
        v[idx] += sinal * peso

    if np.linalg.norm(v) == 0:
        v[0] = 1.0
    return normalizar(v)


_CACHE_CONSULTA: dict[tuple[str, str], np.ndarray] = {}
_log = logging.getLogger(__name__)


class Embedder:
    def __init__(self, cfg: Config, client: genai.Client | None = None) -> None:
        self.cfg = cfg
        self.client = client or criar_cliente_genai(cfg)
        chave = (cfg.gemini_api_key or "").strip()
        # Modo decidido uma única vez: nunca troca de espaço vetorial durante o processo.
        # Chaves "AQ." embutem normalmente pelo endpoint do AI Studio (medido em scripts/avaliar_rag.py).
        self.usando_fallback_local = bool(cfg.usa_vertex_express or not chave)

    @property
    def identidade(self) -> str:
        """Identifica o espaço vetorial (modelo@dimensão); entra na chave de reindexação."""
        modelo = "hashing-local" if self.usando_fallback_local else self.cfg.modelo_embedding
        return f"{modelo}@{self.cfg.dimensao}"

    def _chamar_api(self, textos: list[str], tarefa: TipoTarefa) -> list[np.ndarray]:
        resp = self.client.models.embed_content(
            model=self.cfg.modelo_embedding,
            contents=textos,
            config=types.EmbedContentConfig(
                task_type=tarefa,
                output_dimensionality=self.cfg.dimensao,
            ),
        )
        return [normalizar(e.values) for e in resp.embeddings]

    def _embed_lote(
        self, textos: list[str], tarefa: TipoTarefa, paciente: bool = False
    ) -> list[np.ndarray]:
        """`paciente` (indexação): com a cota por minuto esgotada (429), espera a janela virar
        em vez de desistir; a consulta do usuário nunca espera tanto."""
        if self.usando_fallback_local:
            return [_vetor_hashing_local(t, self.cfg.dimensao) for t in textos]

        espera = 2.0
        tentativa = 0
        cotas = 0
        while True:
            try:
                return self._chamar_api(textos, tarefa)
            except Exception as exc:
                if paciente and _cota_esgotada(exc) and cotas < ESPERAS_COTA:
                    cotas += 1
                    _log.info("Cota de embeddings esgotada; aguardando %s s (%d/%d)",
                              ESPERA_COTA_S, cotas, ESPERAS_COTA)
                    time.sleep(ESPERA_COTA_S)
                    continue
                if _transitorio(exc) and tentativa < 2:
                    tentativa += 1
                    time.sleep(espera)
                    espera *= 2
                    continue
                raise

    def documentos(self, textos: list[str]) -> list[np.ndarray]:
        saida: list[np.ndarray] = []
        for i in range(0, len(textos), LOTE):
            try:
                saida.extend(self._embed_lote(textos[i : i + LOTE], "RETRIEVAL_DOCUMENT", paciente=True))
            except Exception as exc:
                raise RuntimeError(
                    f"Falha ao gerar embeddings dos documentos ({self.identidade}); "
                    f"nada foi indexado com vetores de outro espaço: {exc}"
                ) from exc
        return saida

    def consulta(self, pergunta: str) -> np.ndarray | None:
        """Vetor da consulta ou None se a API falhar (o chamador cai para busca lexical)."""
        chave = (pergunta.strip().lower(), self.identidade)
        if chave in _CACHE_CONSULTA:
            return _CACHE_CONSULTA[chave]
        try:
            vetor = self._embed_lote([pergunta], "RETRIEVAL_QUERY")[0]
        except Exception as exc:
            _log.warning("Falha ao gerar embedding da consulta (%s): %s", self.identidade, exc)
            return None
        if len(_CACHE_CONSULTA) < 256:
            _CACHE_CONSULTA[chave] = vetor
        return vetor


ESPERA_COTA_S = 65  # a cota gratuita é por minuto
ESPERAS_COTA = 6


def _cota_esgotada(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "429" in msg or "resource_exhausted" in msg


def _transitorio(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(t in msg for t in ("429", "resource_exhausted", "503", "unavailable", "timeout"))
