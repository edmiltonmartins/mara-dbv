# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Ancoragem de consulta, não-encadeamento da Interactions API e logs de fallback."""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chatdbv.db import TrechoRecuperado
from chatdbv.rag import MotorRAG, construir_consulta_contextual

HIST = [
    {"role": "user", "content": "Qual o uniforme de gala do desbravador?"},
    {"role": "assistant", "content": "O uniforme de gala é..."},
]


def test_mudanca_de_assunto_curta_nao_ancora() -> None:
    assert construir_consulta_contextual("qual a cor do amigo?", HIST) == "qual a cor do amigo?"


def test_pergunta_longa_e_autonoma_nao_ancora() -> None:
    p = "Quais são os requisitos da classe de Pesquisador para investidura em acampamento?"
    assert construir_consulta_contextual(p, HIST) == p


@pytest.mark.parametrize("p", ["e a resposta do diretor?", "traga a frase completa", "e isso?", "como assim?"])
def test_continuacao_ancora(p: str) -> None:
    assert "uniforme de gala" in construir_consulta_contextual(p, HIST)


def test_sem_historico_nao_ancora() -> None:
    assert construir_consulta_contextual("e ele?", None) == "e ele?"


class _Interactions:
    def __init__(self, falhar: bool = False) -> None:
        self.chamadas: list[dict] = []
        self.falhar = falhar

    def create(self, **kw):
        self.chamadas.append(kw)
        if self.falhar:
            raise RuntimeError("segredo-da-pergunta")
        if kw.get("stream"):
            ev = SimpleNamespace(
                event_type="step.delta", delta=SimpleNamespace(type="text", text="ok")
            )
            return iter([ev])
        return SimpleNamespace(id="i1", output_text="ok")


def _motor(falhar: bool = False) -> tuple[MotorRAG, _Interactions]:
    inter = _Interactions(falhar)
    models = SimpleNamespace(
        generate_content=lambda **kw: SimpleNamespace(text="fallback", candidates=None),
        generate_content_stream=lambda **kw: iter([SimpleNamespace(text="fb", candidates=None)]),
    )
    cfg = SimpleNamespace(
        usa_vertex_express=False,
        gemini_api_key="AIzaFAKE",
        modelo_chat="gemini-3.8-flash",
        exibir_detalhes_tecnicos=True,
    )
    motor = MotorRAG(cfg, repo=None, embedder=object(), client=SimpleNamespace(interactions=inter, models=models))
    return motor, inter


TRECHO = TrechoRecuperado(
    chunk_id=1, manual_titulo="M", arquivo="m.md", categoria="X", pagina=1,
    texto="t", similaridade=0.9, score_rrf=0.1,
)


def test_responder_nao_encadeia_interaction_id() -> None:
    motor, inter = _motor()
    motor.responder("Pergunta sobre o clube", trechos_pre_recuperados=[TRECHO], previous_interaction_id="antigo", historico_recente=HIST)
    assert inter.chamadas and "previous_interaction_id" not in inter.chamadas[0]


def test_stream_nao_encadeia_interaction_id() -> None:
    motor, inter = _motor()
    list(motor.responder_stream("Pergunta sobre o clube", [TRECHO], previous_interaction_id="antigo", historico_recente=HIST))
    assert inter.chamadas and "previous_interaction_id" not in inter.chamadas[0]


def test_falha_interactions_gera_warning_sem_conteudo(caplog: pytest.LogCaptureFixture) -> None:
    motor, _ = _motor(falhar=True)
    with caplog.at_level(logging.WARNING, logger="chatdbv.rag"):
        r = motor.responder("Pergunta sobre o clube", trechos_pre_recuperados=[TRECHO])
        list(motor.responder_stream("Pergunta sobre o clube", [TRECHO]))
    assert r.texto == "fallback"
    avisos = [x for x in caplog.records if x.levelno == logging.WARNING]
    assert len(avisos) >= 2
    assert "segredo-da-pergunta" not in caplog.text
