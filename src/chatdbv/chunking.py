# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Extração estruturada de texto (PyMuPDF + fallback pypdf) e divisão em chunks.

Regra de projeto: um chunk NUNCA atravessa páginas. Assim a citação de página
("Manual X, pág. 42") é sempre exata, requisito central da Mara.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader

try:
    import pymupdf as _fitz  # PyMuPDF >= 1.25
except Exception:  # pragma: no cover
    try:
        import fitz as _fitz
    except Exception:
        _fitz = None

TAMANHO_ALVO = 1150      # caracteres por chunk, trilha de cabeçalhos incluída (~230-290 tokens em PT-BR)
SOBREPOSICAO = 150       # caracteres repetidos entre chunks consecutivos da mesma página
TRILHA_MAX = 160         # limite da trilha de cabeçalhos prefixada a cada chunk (conta no TAMANHO_ALVO)

_RE_CABECALHO_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_RE_SECAO_ROMANA = re.compile(r"^[IVXL]{1,5}\.\s+\S")
_RE_SUFIXO_SECAO = re.compile(r"\s*\(Se[çc][ãa]o\s+\d+\)\s*$", re.IGNORECASE)
_NIVEL_ROMANO = 7        # subseção "I. TÍTULO EM CAIXA ALTA": abaixo de qualquer '#'


@dataclass(frozen=True)
class Pagina:
    numero: int          # 1-based
    texto: str


@dataclass(frozen=True)
class Chunk:
    pagina: int
    ordem: int
    texto: str


def limpar_texto(texto: str) -> str:
    """Normaliza quebras de linha típicas de texto corrido preservando parágrafos."""
    texto = texto.replace("\r", "")
    texto = re.sub(r"-\n(?=[a-zà-ú])", "", texto)          # palavra hifenizada na quebra de linha
    texto = re.sub(r"(?<!\n)\n(?!\n)", " ", texto)         # quebra simples -> espaço
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\n{3,}", "\n\n", texto)
    return texto.strip()


def limpar_texto_estruturado_pdf(texto: str) -> str:
    """Limpa texto extraído de PDFs diagramados preservando listas numeradas,
    marcadores (bullets), cabeçalhos e linhas de tabela."""
    texto = texto.replace("\r", "").replace("\x00", "")
    # Desfaz hifenização de fim de linha
    texto = re.sub(r"-\n(?=[a-zà-ú])", "", texto)

    linhas_brutas = [re.sub(r"[ \t]+", " ", ln).strip() for ln in texto.split("\n")]
    padrao_item_lista = re.compile(
        r"^(?:[-•▪◦*]|(?:\d{1,2}|[a-zA-Z]|[IVXLC]{1,5})[\.\)\-]\s|\|)"
    )

    blocos: list[str] = []
    acumulador = ""
    for ln in linhas_brutas:
        if not ln:
            if acumulador:
                blocos.append(acumulador)
                acumulador = ""
            continue
        # Ignora numeração isolada de rodapé/cabeçalho (ex.: "12" ou "Página 12")
        if re.fullmatch(r"(?:p[áa]g(?:ina)?\.?\s*)?\d{1,4}", ln, flags=re.IGNORECASE):
            continue

        eh_lista_ou_tabela = (
            bool(padrao_item_lista.match(ln)) or ln.isupper() or bool(_RE_CABECALHO_MD.match(ln))
        )
        if eh_lista_ou_tabela:
            if acumulador:
                blocos.append(acumulador)
                acumulador = ""
            blocos.append(ln)
        else:
            acumulador = f"{acumulador} {ln}".strip() if acumulador else ln

    if acumulador:
        blocos.append(acumulador)

    saida = "\n\n".join(blocos)
    saida = re.sub(r"\n{3,}", "\n\n", saida)
    return saida.strip()


def _extrair_pdf_pymupdf(caminho: Path) -> list[Pagina]:
    paginas: list[Pagina] = []
    with _fitz.open(str(caminho)) as doc:
        for idx, page in enumerate(doc, start=1):
            blocos_raw = page.get_text("blocks") or []
            # Ordena blocos de texto (tipo 0) de cima para baixo, esquerda para direita
            blocos_txt = sorted(
                (b for b in blocos_raw if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()),
                key=lambda b: (round(b[1] / 12.0), round(b[0] / 20.0)),
            )
            bruto = "\n\n".join(str(b[4]).strip() for b in blocos_txt)
            limpo = limpar_texto_estruturado_pdf(bruto)
            if limpo:
                paginas.append(Pagina(idx, limpo))
    return paginas


def extrair_paginas(caminho: Path) -> list[Pagina]:
    sufixo = caminho.suffix.lower()
    if sufixo == ".pdf":
        if _fitz is not None:
            try:
                pags = _extrair_pdf_pymupdf(caminho)
                if pags:
                    return pags
            except Exception:
                pass
        leitor = PdfReader(str(caminho))
        return [
            Pagina(i, limpar_texto_estruturado_pdf(p.extract_text() or ""))
            for i, p in enumerate(leitor.pages, start=1)
            if (p.extract_text() or "").strip()
        ]
    if sufixo in (".txt", ".md"):
        bruto = caminho.read_text(encoding="utf-8")
        partes = re.split(r"(?m)^---\s*PAGINA\s+(\d+)\s*---\s*$", bruto)
        if len(partes) > 1:
            paginas: list[Pagina] = []
            if partes[0].strip():
                paginas.append(Pagina(1, limpar_texto_estruturado_pdf(partes[0])))
            for idx in range(1, len(partes), 2):
                num = int(partes[idx])
                conteudo = limpar_texto_estruturado_pdf(partes[idx + 1]) if idx + 1 < len(partes) else ""
                if conteudo:
                    paginas.append(Pagina(num, conteudo))
            return paginas
        return [Pagina(1, limpar_texto_estruturado_pdf(bruto))]
    raise ValueError(f"Formato não suportado: {caminho.name}")


def _quebrar_paragrafo_longo(paragrafo: str, tamanho: int) -> list[str]:
    """Quebra um parágrafo gigante por sentenças, sem cortar palavras."""
    sentencas = re.split(r"(?<=[.!?;:])\s+", paragrafo)
    partes: list[str] = []
    atual = ""
    for s in sentencas:
        while len(s) > tamanho:
            corte = s.rfind(" ", 0, tamanho)
            corte = corte if corte > 0 else tamanho
            partes.append(s[:corte].strip())
            s = s[corte:].strip()
        if atual and len(atual) + 1 + len(s) > tamanho:
            partes.append(atual)
            atual = s
        else:
            atual = f"{atual} {s}".strip()
    if atual:
        partes.append(atual)
    return partes


Trilha = tuple[tuple[int, str], ...]  # (nível, texto) do mais geral ao mais específico


def _cabecalho(par: str) -> tuple[int, str] | None:
    """Reconhece '# Título' (nível 1-6) ou 'I. TÍTULO EM CAIXA ALTA' (subseção)."""
    m = _RE_CABECALHO_MD.match(par)
    if m:
        return len(m.group(1)), _RE_SUFIXO_SECAO.sub("", m.group(2)).strip()
    if "\n" not in par and par.isupper() and _RE_SECAO_ROMANA.match(par):
        return _NIVEL_ROMANO, par
    return None


def _atualizar_trilha(trilha: Trilha, par: str) -> Trilha:
    cab = _cabecalho(par)
    if cab is None or not cab[1]:
        return trilha
    nivel, texto = cab
    # Cabeçalho repetido a cada página (ex.: "## Título (Seção 4)") não fecha seções.
    if any(t == texto for _, t in trilha):
        return trilha
    return tuple(x for x in trilha if x[0] < nivel) + ((nivel, texto),)


def _prefixo(trilha: Trilha) -> str:
    """'A > B > C' limitado a TRILHA_MAX: descarta os pais mais distantes primeiro."""
    # nível 1 é o título do manual, que o selo `[Título]` da ingestão já traz
    nomes = [t for n, t in trilha if n > 1]
    while len(nomes) > 1 and len(" > ".join(nomes)) > TRILHA_MAX:
        nomes.pop(0)
    return " > ".join(nomes)[:TRILHA_MAX]


def _dividir_pagina_trilha(
    pagina: Pagina, ordem_inicial: int, tamanho: int, sobreposicao: int, trilha: Trilha
) -> tuple[list[Chunk], Trilha]:
    # (texto, trilha vigente no ponto da unidade)
    unidades: list[tuple[str, Trilha]] = []
    for par in (p.strip() for p in pagina.texto.split("\n\n")):
        if not par:
            continue
        # trilha de ENTRADA: o próprio cabeçalho já vai no corpo, sem duplicar no prefixo
        partes = _quebrar_paragrafo_longo(par, tamanho) if len(par) > tamanho else [par]
        unidades.extend((x, trilha) for x in partes)
        trilha = _atualizar_trilha(trilha, par)
    if not unidades:
        return [], trilha

    reserva = max(len(_prefixo(t)) + 1 if t else 0 for _, t in unidades)
    corpo = max(tamanho - reserva, 1)
    blocos: list[tuple[str, Trilha]] = []
    atual, tr_atual = "", ()
    for u, tr in unidades:
        if atual and len(atual) + 2 + len(u) > corpo:
            blocos.append((atual, tr_atual))
            cauda = atual[-sobreposicao:] if sobreposicao else ""
            if cauda and " " in cauda:
                cauda = cauda.split(" ", 1)[1]
            atual, tr_atual = (f"{cauda} {u}".strip() if cauda else u), tr
        elif atual:
            atual = f"{atual}\n\n{u}".strip()
        else:
            atual, tr_atual = u, tr
    if atual:
        blocos.append((atual, tr_atual))

    chunks = []
    for i, (b, tr) in enumerate(blocos):
        pre = _prefixo(tr)
        chunks.append(Chunk(pagina.numero, ordem_inicial + i, f"{pre}\n{b}" if pre else b))
    return chunks, trilha


def dividir_pagina(
    pagina: Pagina,
    ordem_inicial: int = 0,
    tamanho: int = TAMANHO_ALVO,
    sobreposicao: int = SOBREPOSICAO,
) -> list[Chunk]:
    return _dividir_pagina_trilha(pagina, ordem_inicial, tamanho, sobreposicao, ())[0]


def dividir_documento(paginas: list[Pagina]) -> list[Chunk]:
    """A trilha de cabeçalhos persiste entre páginas; cada chunk continua em uma só página."""
    chunks: list[Chunk] = []
    trilha: Trilha = ()
    for pagina in paginas:
        novos, trilha = _dividir_pagina_trilha(pagina, len(chunks), TAMANHO_ALVO, SOBREPOSICAO, trilha)
        chunks.extend(novos)
    return chunks
