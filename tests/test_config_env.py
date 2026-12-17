# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Gravação do .env pelo painel: no próprio arquivo, sem temporário na pasta."""
from __future__ import annotations

import os

from chatdbv import config


def test_salvar_reescreve_no_mesmo_arquivo_sem_temporario(tmp_path, monkeypatch) -> None:
    env = tmp_path / ".env"
    env.write_text("# comentario\nCHAT_ATIVO=false\nTOP_K=8\n", encoding="utf-8")
    monkeypatch.setattr(config, "ARQUIVO_ENV", env)
    inode = os.stat(env).st_ino
    tmp_path.chmod(0o555)  # pasta sem escrita, como /app em produção
    try:
        config.salvar_configuracoes_no_env(
            {"CHAT_ATIVO": "true", "MENSAGEM_MANUTENCAO": "volta\nGEMINI_API_KEY=x"}
        )
    finally:
        tmp_path.chmod(0o755)
    assert os.stat(env).st_ino == inode
    assert env.read_text(encoding="utf-8") == (
        "# comentario\nCHAT_ATIVO=true\nTOP_K=8\nMENSAGEM_MANUTENCAO=volta GEMINI_API_KEY=x\n"
    )
