# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Confiabilidade dos embeddings: sem fallback silencioso e reindexação por versão/modelo."""
from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest

from chatdbv import embeddings, ingestao
from chatdbv.config import Config
from chatdbv.embeddings import Embedder
from chatdbv.ingestao import chave_indexacao, ingerir_arquivo
from chatdbv.rag import MotorRAG


@pytest.fixture(autouse=True)
def _limpa(monkeypatch):
    embeddings._CACHE_CONSULTA.clear()
    monkeypatch.setattr(embeddings.time, "sleep", lambda s: None)
    monkeypatch.delenv("USE_VERTEXAI", raising=False)
    yield
    embeddings._CACHE_CONSULTA.clear()


def _emb(chave="chave-normal", erro=None):
    client = MagicMock()
    if erro:
        client.models.embed_content.side_effect = erro
    else:
        item = MagicMock(values=[1.0] + [0.0] * 767)
        client.models.embed_content.return_value = MagicMock(embeddings=[item])
    return Embedder(Config(database_url="", gemini_api_key=chave), client=client), client


def test_identidade_por_modo():
    assert _emb()[0].identidade == "gemini-embedding-001@768"
    assert _emb("AQ.xyz")[0].identidade == "gemini-embedding-001@768"
    assert _emb("")[0].identidade == "hashing-local@768"


def test_consulta_com_erro_nao_ativa_fallback_e_retorna_none(caplog):
    emb, client = _emb(erro=Exception("400 INVALID_ARGUMENT project"))
    with caplog.at_level(logging.WARNING):
        assert emb.consulta("pergunta") is None
    assert "embedding da consulta" in caplog.text
    assert emb.usando_fallback_local is False
    assert emb.identidade == "gemini-embedding-001@768"
    assert embeddings._CACHE_CONSULTA == {}


def test_consulta_transitoria_esgota_retries_e_retorna_none():
    emb, client = _emb(erro=Exception("503 UNAVAILABLE"))
    assert emb.consulta("x") is None
    assert client.models.embed_content.call_count == 3


def test_consulta_ok_usa_cache():
    emb, client = _emb()
    assert emb.consulta("Oi") is not None
    emb.consulta("oi")
    assert client.models.embed_content.call_count == 1


def test_documentos_com_erro_levanta_excecao():
    emb, _ = _emb(erro=Exception("403 PERMISSION_DENIED"))
    with pytest.raises(RuntimeError, match="embeddings dos documentos"):
        emb.documentos(["a"])
    assert emb.usando_fallback_local is False


def test_ingestao_com_erro_de_embedding_nao_indexa(tmp_path):
    arq = tmp_path / "m.md"
    arq.write_text("conteudo do manual", encoding="utf-8")
    emb, _ = _emb(erro=Exception("400 bad"))
    repo = MagicMock()
    repo.manual_ja_indexado.return_value = False
    with pytest.raises(RuntimeError):
        ingerir_arquivo(arq, repo, emb)
    repo.salvar_manual_com_chunks.assert_not_called()


def test_chave_indexacao_muda_com_versao_e_identidade(monkeypatch):
    a, _ = _emb()
    b, _ = _emb("")
    k = chave_indexacao("abc", a)
    assert k == f"abc|{ingestao.VERSAO_PIPELINE}|gemini-embedding-001@768"
    assert chave_indexacao("abc", b) != k
    monkeypatch.setattr(ingestao, "VERSAO_PIPELINE", "outra")
    assert chave_indexacao("abc", a) != k


def test_ingerir_arquivo_usa_chave_combinada(tmp_path):
    arq = tmp_path / "m.md"
    arq.write_text("conteudo", encoding="utf-8")
    emb, _ = _emb("")
    repo = MagicMock()
    repo.manual_ja_indexado.return_value = True
    ingerir_arquivo(arq, repo, emb)
    esperado = chave_indexacao(ingestao.calcular_sha256(arq), emb)
    repo.manual_ja_indexado.assert_called_once_with("m.md", esperado)


def test_recuperar_repassa_none_ao_repositorio():
    class Emb:
        def consulta(self, p):
            return None

    repo = MagicMock()
    repo.buscar_hibrido.return_value = []
    motor = MotorRAG(Config(database_url="", gemini_api_key="k"), repo, embedder=Emb(), client=MagicMock())
    motor.recuperar("qual a cor da classe de amigo?")
    assert repo.buscar_hibrido.call_args.kwargs["vetor_consulta"] is None


def _trecho(sim: float):
    from chatdbv.busca import TrechoRecuperado

    return TrechoRecuperado(chunk_id=1, manual_titulo="M", arquivo="m.md", categoria="GERAL",
                            pagina=1, texto="t", similaridade=sim, score_rrf=0.05)


@pytest.mark.parametrize("fallback, sim, esperado_vazio", [
    (False, 0.55, True),   # vetor real e longe do acervo: fora do escopo
    (False, 0.70, False),  # vetor real e próximo: mantém
    (True, 0.10, False),   # hashing local: a escala é outra, o piso não vale
])
def test_recuperar_aplica_piso_so_com_vetor_real(fallback, sim, esperado_vazio):
    emb = MagicMock(usando_fallback_local=fallback)
    emb.consulta.return_value = [0.0] * 768
    repo = MagicMock()
    repo.buscar_hibrido.return_value = [_trecho(sim)]
    motor = MotorRAG(Config(database_url="", gemini_api_key="k"), repo, embedder=emb, client=MagicMock())
    assert (motor.recuperar("pergunta") == []) is esperado_vazio


def test_indexacao_espera_a_cota_e_consulta_nao(monkeypatch):
    esperas = []
    monkeypatch.setattr(embeddings.time, "sleep", esperas.append)
    item = MagicMock(values=[1.0] + [0.0] * 767)
    emb, client = _emb(erro=[Exception("429 RESOURCE_EXHAUSTED")] * 4 + [MagicMock(embeddings=[item])])
    assert len(emb.documentos(["a"])) == 1
    assert esperas == [embeddings.ESPERA_COTA_S] * 4

    emb, client = _emb(erro=Exception("429 RESOURCE_EXHAUSTED"))
    esperas.clear()
    assert emb.consulta("x") is None
    assert embeddings.ESPERA_COTA_S not in esperas and client.models.embed_content.call_count == 3


def test_ingerir_pasta_segue_apos_falha_de_um_manual(tmp_path, monkeypatch):
    for nome in ("a.md", "b.md"):
        (tmp_path / nome).write_text("conteudo", encoding="utf-8")
    vistos = []

    def falso(arq, repo, emb, forcar=False):
        vistos.append(arq.name)
        if arq.name == "a.md":
            raise RuntimeError("cota")
        return "ok"

    monkeypatch.setattr(ingestao, "ingerir_arquivo", falso)
    assert ingestao.ingerir_pasta(tmp_path, MagicMock(), MagicMock()) == ["ok"]
    assert vistos == ["a.md", "b.md"]
