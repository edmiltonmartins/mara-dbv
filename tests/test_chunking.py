# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Trilha de cabeçalhos nos chunks (seção persiste entre páginas, sem cruzar páginas)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chatdbv.chunking import (
    TAMANHO_ALVO,
    TRILHA_MAX,
    Pagina,
    dividir_documento,
    limpar_texto_estruturado_pdf,
)


def test_cabecalho_persiste_entre_paginas() -> None:
    chunks = dividir_documento([
        Pagina(1, "# Cartões\n\n#### Líder máster\n\nI. CRESCIMENTO"),
        Pagina(2, "1. Escolher um hábito devocional."),
    ])
    c = chunks[-1]
    assert c.pagina == 2
    assert c.texto.startswith("Líder máster > I. CRESCIMENTO\n")
    assert "1. Escolher" in c.texto


def test_mesmo_nivel_substitui_e_nivel_superior_fecha() -> None:
    chunks = dividir_documento([
        Pagina(1, "# Doc\n\n#### Líder\n\nI. UM\n\nitem a"),
        Pagina(2, "#### Líder máster\n\nitem b"),
        Pagina(3, "## Outra seção\n\nitem c"),
    ])
    assert chunks[0].texto.startswith("# Doc\n")
    assert chunks[1].texto.startswith("Líder > I. UM\n")
    assert chunks[2].texto.startswith("Líder máster\n")


def test_cabecalho_repetido_por_pagina_nao_fecha_subsecao() -> None:
    chunks = dividir_documento([
        Pagina(1, "# Doc\n\n#### Líder\n\nitem a"),
        Pagina(2, "## Doc (Seção 2)\n\nitem b"),
    ])
    assert chunks[1].texto.startswith("Líder\n")


def test_pdf_sem_cabecalho_fica_inalterado() -> None:
    chunks = dividir_documento([Pagina(1, "Texto simples.\n\n1. Item")])
    assert chunks[0].texto == "Texto simples.\n\n1. Item"


def test_limite_de_tamanho_e_nunca_cruza_pagina() -> None:
    longo = "palavra " * 80
    cab = "\n\n".join(f"{'#' * n} {'T' * 100}{n}" for n in (1, 2, 3))
    corpo = "\n\n".join(f"{longo}{i}." for i in range(12))
    chunks = dividir_documento([Pagina(1, f"{cab}\n\n{corpo}"), Pagina(2, corpo)])
    assert len(chunks) > 3
    assert {c.pagina for c in chunks} == {1, 2}
    for c in chunks:
        assert len(c.texto.split("\n", 1)[0]) <= TRILHA_MAX
        assert len(c.texto) <= TAMANHO_ALVO + 1


def test_limpeza_nao_funde_cabecalho_ao_paragrafo() -> None:
    saida = limpar_texto_estruturado_pdf("texto antes\n#### Líder máster\ntexto depois")
    assert "#### Líder máster" in saida.split("\n\n")
