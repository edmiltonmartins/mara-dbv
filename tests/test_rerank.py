# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Rerank opcional: cliente falso (sem rede)."""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chatdbv.config import Config
from chatdbv.db import TrechoRecuperado
from chatdbv.rag import RERANK_CANDIDATOS, MotorRAG, reordenar_trechos

NORMA = "[NORMA ATUALIZADORA OFICIAL DSA — OMD 021: prevalece sobre edições anteriores]\ntexto"


def _t(i: int, texto: str | None = None) -> TrechoRecuperado:
    return TrechoRecuperado(i, "Manual", "m.md", "GERAL", i + 1, texto or f"trecho {i}", 0.5, 0.03)


class _Cliente:
    def __init__(self, texto: str | None = None, erro: Exception | None = None) -> None:
        self.chamadas: list[dict] = []
        self._texto, self._erro = texto, erro
        self.models = SimpleNamespace(generate_content=self._gerar)

    def _gerar(self, **kw):
        self.chamadas.append(kw)
        if self._erro:
            raise self._erro
        return SimpleNamespace(text=self._texto, candidates=None)


def _json(notas: dict[int, int]) -> str:
    return json.dumps({"ranking": [{"indice": i, "relevancia": r} for i, r in notas.items()]})


def test_reordena_pela_relevancia_e_corta_em_top_k() -> None:
    c = [_t(i) for i in range(5)]
    cli = _Cliente(_json({0: 0, 1: 1, 2: 3, 3: 2, 4: 0}))
    out = reordenar_trechos(cli, "m", "q", c, 3)
    assert [t.chunk_id for t in out] == [2, 3, 1]


def test_falha_da_api_mantem_ordem_original_com_warning(caplog: pytest.LogCaptureFixture) -> None:
    c = [_t(i) for i in range(5)]
    with caplog.at_level(logging.WARNING, logger="chatdbv.rag"):
        out = reordenar_trechos(_Cliente(erro=TimeoutError("segredo")), "m", "q", c, 3)
    assert out == c[:3]
    assert "Rerank falhou" in caplog.text and "segredo" not in caplog.text


@pytest.mark.parametrize("bruto", ["isto não é json", "{}", _json({}), _json({99: 3, -1: 2}), '{"ranking": [{"indice": "a"}]}'])
def test_json_invalido_mantem_ordem_original(bruto: str) -> None:
    c = [_t(i) for i in range(4)]
    assert reordenar_trechos(_Cliente(bruto), "m", "q", c, 2) == c[:2]


def test_limite_de_candidatos_no_prompt() -> None:
    c = [_t(i) for i in range(RERANK_CANDIDATOS + 10)]
    cli = _Cliente(_json({0: 1}))
    reordenar_trechos(cli, "m", "q", c, 5)
    prompt = cli.chamadas[0]["contents"]
    assert f"[{RERANK_CANDIDATOS - 1}] " in prompt and f"[{RERANK_CANDIDATOS}] " not in prompt


def test_norma_do_top_original_nao_e_descartada() -> None:
    c = [_t(0, NORMA), _t(1), _t(2), _t(3), _t(4)]
    # o rerank rebaixa a norma para o fim
    out = reordenar_trechos(_Cliente(_json({0: 0, 1: 3, 2: 2, 3: 1, 4: 0})), "m", "q", c, 2)
    assert len(out) == 2 and c[0] in out and out[0].chunk_id == 1


def test_sem_candidatos_ou_um_so_nao_chama_a_api() -> None:
    cli = _Cliente(_json({0: 3}))
    assert reordenar_trechos(cli, "m", "q", [], 3) == []
    assert reordenar_trechos(cli, "m", "q", [_t(0)], 3) == [_t(0)]
    assert cli.chamadas == []


class _Repo:
    def __init__(self, trechos):
        self.trechos, self.top_k = trechos, None

    def buscar_hibrido(self, vetor_consulta, texto_consulta, top_k, categoria=None):
        self.top_k = top_k
        return self.trechos[:top_k]


class _Emb:
    def consulta(self, p):
        return None


def _motor(ativo: bool, trechos, cliente) -> tuple[MotorRAG, _Repo]:
    cfg = Config(database_url="", gemini_api_key="AIzaFake", rerank_ativo=ativo, top_k=2)
    repo = _Repo(trechos)
    return MotorRAG(cfg, repo, embedder=_Emb(), client=cliente), repo


def test_motor_inativo_nao_reordena_nem_chama_api() -> None:
    cli = _Cliente(_json({1: 3}))
    motor, repo = _motor(False, [_t(0), _t(1), _t(2)], cli)
    assert [t.chunk_id for t in motor.recuperar("pergunta")] == [0, 1]
    assert repo.top_k == 2 and cli.chamadas == []


def test_motor_ativo_busca_candidatos_e_reordena() -> None:
    cli = _Cliente(_json({0: 0, 1: 1, 2: 3}))
    motor, repo = _motor(True, [_t(0), _t(1), _t(2)], cli)
    assert [t.chunk_id for t in motor.recuperar("pergunta")] == [2, 1]
    assert repo.top_k == RERANK_CANDIDATOS


def test_motor_ativo_sem_trechos_nao_chama_api() -> None:
    cli = _Cliente(_json({}))
    motor, _ = _motor(True, [], cli)
    assert motor.recuperar("fora do escopo") == [] and cli.chamadas == []
