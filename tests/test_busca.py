# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Busca híbrida única em Python (busca.py) sobre o armazenamento PostgreSQL."""
from __future__ import annotations

import numpy as np
import pytest

from chatdbv.busca import IndiceBusca, LinhaChunk, TrechoRecuperado, _juntar_vizinhos, _sobreposicao, buscar
from chatdbv.chunking import Chunk, Pagina, dividir_pagina
from chatdbv.config import Config
from chatdbv.db import criar_repositorio


def _vetor(i: int) -> np.ndarray:
    v = np.zeros(768, dtype=np.float32)
    v[i] = 1.0
    return v


def _salvar(repo, arquivo: str, categoria: str, textos: list[str], pagina: int = 1) -> int:
    chunks = [Chunk(pagina=pagina, ordem=i, texto=f"[{arquivo}]\n{t}") for i, t in enumerate(textos)]
    return repo.salvar_manual_com_chunks(
        arquivo, arquivo, categoria, "sha", 1, chunks, [_vetor(i) for i in range(len(chunks))]
    )


def test_sem_vetor_busca_so_lexical(repo) -> None:
    _salvar(repo, "uniformes.md", "UNIFORMES", ["O lenço de gala é azul-marinho.", "Texto sobre acampamento."])
    trechos = repo.buscar_hibrido(None, "qual a cor do lenço de gala?", top_k=3)
    assert trechos and "lenço" in trechos[0].texto
    assert all(t.similaridade == 0.0 for t in trechos)
    assert repo.buscar_hibrido(None, "xyzzy inexistente", top_k=3) == []


def test_com_vetor_e_filtro_de_categoria(repo) -> None:
    _salvar(repo, "a.md", "UNIFORMES", ["O lenço de gala é azul-marinho."])
    _salvar(repo, "b.md", "CLASSES", ["O lenço da classe de amigo é azul."])
    todos = repo.buscar_hibrido(_vetor(0), "lenço", top_k=6)
    assert {t.categoria for t in todos} == {"UNIFORMES", "CLASSES"}
    so_classes = repo.buscar_hibrido(_vetor(0), "lenço", top_k=6, categoria="CLASSES")
    assert [t.categoria for t in so_classes] == ["CLASSES"]
    assert repo.buscar_hibrido(_vetor(0), "lenço", categoria="NAO_EXISTE") == []


def test_acervo_vazio_devolve_lista_vazia(repo) -> None:
    assert repo.buscar_hibrido(None, "qualquer coisa") == []
    assert repo.buscar_hibrido(_vetor(0), "qualquer coisa") == []


def test_cache_invalida_ao_salvar_e_remover(repo) -> None:
    assert repo.buscar_hibrido(None, "maranata") == []
    mid = _salvar(repo, "s.md", "GERAL", ["A saudação Maranata significa o Senhor vem."])
    assert repo.buscar_hibrido(None, "maranata")
    repo.remover_manual(mid)
    assert repo.buscar_hibrido(None, "maranata") == []


def test_cache_percebe_alteracao_feita_por_outro_processo(repo) -> None:
    from chatdbv.db import PostgresRepositorio

    _salvar(repo, "s.md", "GERAL", ["Texto sobre maranata."])
    assert repo.buscar_hibrido(None, "maranata")
    outro = PostgresRepositorio(repo.database_url)  # outra instância = outro processo
    _salvar(outro, "t.md", "GERAL", ["Texto sobre pioneiro."])
    assert repo.buscar_hibrido(None, "pioneiro")


def test_titulo_do_selo_conta_uma_vez_no_indice() -> None:
    linha = LinhaChunk(1, "Manual Azul", "m.md", "GERAL", 1, "[Manual Azul]\nTexto qualquer.", _vetor(0), 1, 0)
    tf_w = IndiceBusca.construir([linha]).docs_lex[0][0]
    assert tf_w["azul"] == 1


def test_frequencia_de_documento_pre_calculada_por_categoria() -> None:
    linhas = [
        LinhaChunk(1, "A", "a", "X", 1, "lenço azul", _vetor(0), 1, 0),
        LinhaChunk(2, "A", "a", "Y", 1, "lenço verde", _vetor(1), 1, 1),
    ]
    idx = IndiceBusca.construir(linhas)
    assert idx.subconjunto(None).df_palavras["lenco"] == 2
    assert idx.subconjunto("X").df_palavras["verde"] == 0
    assert idx.subconjunto("X") is idx.subconjunto("X")


def test_juncao_de_vizinhos_remove_sobreposicao_do_chunking() -> None:
    corpo = " ".join(f"palavra{i}" for i in range(400))
    chunks = dividir_pagina(Pagina(1, "\n\n".join(corpo[i:i + 300] for i in range(0, 4200, 300))))
    assert len(chunks) >= 3
    linhas = [
        LinhaChunk(10 + c.ordem, "T", "t.md", "GERAL", 1, f"[T]\n{c.texto}", _vetor(0), 1, c.ordem)
        for c in chunks
    ]
    mapa = {(1, l.ordem): (l.pagina, l.texto) for l in linhas}
    meio = linhas[1]
    base = TrechoRecuperado(
        meio.id, "T", "t.md", "GERAL", 1, meio.texto, 0.5, 0.05
    )
    juntado = _juntar_vizinhos([base], {meio.id: (1, meio.ordem)}, mapa)[0].texto
    # sem a remoção, a cauda do vizinho anterior apareceria duas vezes
    assert _sobreposicao(linhas[0].texto, meio.texto, janela=len(meio.texto)) is not None
    cauda = linhas[0].texto[-100:]
    assert juntado.count(cauda) == 1
    assert len(juntado) < sum(len(l.texto) for l in linhas[:3])


def test_sobreposicao_curta_ou_ausente_nao_corta() -> None:
    assert _sobreposicao("texto sem relação alguma com o outro bloco aqui", "completamente diferente " * 5, 200) is None


def test_criar_repositorio_exige_database_url() -> None:
    for url in ("", "sqlite:///x.db", "mysql://x"):
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            criar_repositorio(Config(database_url=url, gemini_api_key="x"))


def _linhas_regressao() -> list[LinhaChunk]:
    v = np.ones(768, dtype=np.float32)
    return [
        LinhaChunk(1, "M1", "m1.md", "GERAL", 5, "[M1]\nfim do texto cinco sobre nos e cordas " * 3, v, 1, 0),
        LinhaChunk(2, "M1", "m1.md", "GERAL", 6, "[M1]\nA cor da classe de amigo e azul oficial.", v, 1, 1),
        LinhaChunk(3, "M2", "m2.md", "GERAL", 3, "[M2]\nreceita de bolo de chocolate", v, 2, 0),
        LinhaChunk(4, "M3", "m3.md", "GERAL", 3, "[M3]\nregras de futebol de salao", v, 3, 0),
    ]


def test_juncao_de_vizinhos_nao_mistura_paginas() -> None:
    # O trecho cita a pág. 6; costurar texto da pág. 5 faria a Mara citar a página errada.
    r = buscar(IndiceBusca.construir(_linhas_regressao()), None, "qual a cor da classe de amigo", top_k=4)
    assert r and r[0].pagina == 6
    assert "texto cinco" not in r[0].texto


def test_pagina_citada_nao_fura_filtro_de_relevancia() -> None:
    indice = IndiceBusca.construir(_linhas_regressao())
    assert buscar(indice, None, "quanto custa o ingresso do cinema", top_k=4) == []
    assert buscar(indice, None, "quanto custa o ingresso do cinema pagina 3", top_k=4) == []


def test_esquema_sem_arquivos_sql_falha_alto(repo, tmp_path, monkeypatch) -> None:
    # a imagem Docker sem sql/ subia sem tabelas e sem erro
    import chatdbv.db as db_mod

    monkeypatch.setattr(db_mod, "RAIZ", tmp_path)
    with pytest.raises(RuntimeError, match="Nenhum arquivo de esquema"):
        repo.inicializar_esquema()
