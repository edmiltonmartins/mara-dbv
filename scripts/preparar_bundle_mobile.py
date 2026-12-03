# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"""Prepara os ativos estáticos offline para o PWA e para o pacote nativo Android/iOS (Capacitor):
1. Exporta todos os emblemas otimizados em `web/public/emblems/` para renderização 100% offline.
2. Exporta `web/public/offline-seed.json` com os 14 guias da Biblioteca e metadados iniciais,
   garantindo funcionamento imediato mesmo na primeira abertura sem internet no acampamento.
3. Se `web/android/` existir, gera os ícones adaptativos oficiais Android (`mipmap-*`) em #010440.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

from PIL import Image, ImageDraw

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))

from chatdbv.biblioteca import CATALOGO_BIBLIOTECA  # noqa: E402
from chatdbv.ingestao import CATEGORIAS_VALIDAS, ROTULOS_CATEGORIAS  # noqa: E402
from mara_api.main import (  # noqa: E402
    PASTA_LOGOS_DSA,
    PASTA_LOGOS_OFICIAIS,
    SUGESTOES_INICIAIS,
    _processar_emblema_png,
)


def slug_emblema(chave_relativa: str) -> str:
    limpo = chave_relativa.strip("/").lower()
    if limpo in ("d1", "infinito", "lider", "guia"):
        return limpo
    digest = hashlib.sha1(limpo.encode("utf-8")).hexdigest()[:10]
    base = "".join(c if c.isalnum() else "_" for c in Path(limpo).stem)[:24].strip("_")
    return f"{base}_{digest}"


def exportar_emblemas_e_semente() -> None:
    pasta_public = RAIZ / "web" / "public"
    pasta_emblems = pasta_public / "emblems"
    pasta_emblems.mkdir(parents=True, exist_ok=True)

    mapa_emblemas: dict[str, str] = {}

    # 1. Emblema D1 oficial
    d1_src = PASTA_LOGOS_OFICIAIS / "emblema_d1_triangulo.png"
    if d1_src.exists():
        (pasta_emblems / "d1.png").write_bytes(_processar_emblema_png(str(d1_src), altura_max=192))
        mapa_emblemas["/api/emblems/d1"] = "/emblems/d1.png"

    # 2. Assinatura vetorial Infinito Soft
    inf_src = PASTA_LOGOS_OFICIAIS / "infinito-logo-vetorial-dark.svg"
    if inf_src.exists():
        shutil.copyfile(inf_src, pasta_emblems / "infinito.svg")
        mapa_emblemas["/api/emblems/infinito"] = "/emblems/infinito.svg"

    # 3. Emblemas de todos os 14 guias da Biblioteca
    guias_json = []
    for item in CATALOGO_BIBLIOTECA:
        api_path = f"/api/emblems/{item.logo_relativo}"
        origem = PASTA_LOGOS_DSA / item.logo_relativo
        slug = slug_emblema(item.logo_relativo)
        if origem.exists() and origem.is_file():
            if origem.suffix.lower() == ".svg":
                nome_saida = f"{slug}.svg"
                shutil.copyfile(origem, pasta_emblems / nome_saida)
            else:
                nome_saida = f"{slug}.png"
                (pasta_emblems / nome_saida).write_bytes(
                    _processar_emblema_png(str(origem), altura_max=192)
                )
            mapa_emblemas[api_path] = f"/emblems/{nome_saida}"
        else:
            mapa_emblemas[api_path] = mapa_emblemas.get("/api/emblems/d1", api_path)

        guias_json.append(
            {
                "id": item.id,
                "titulo": item.titulo,
                "subtitulo": item.subtitulo,
                "categoria": item.categoria,
                "categoria_rotulo": ROTULOS_CATEGORIAS.get(item.categoria, item.categoria),
                "badge": item.badge,
                "emblema_url": mapa_emblemas[api_path],
                "resumo_markdown": item.resumo_markdown,
                "pergunta_consulta": item.pergunta_consulta,
                "tema_simulado": item.tema_simulado,
                "pdf_url": f"/api/pdf/guia/{item.id}",
            }
        )

    semente = {
        "emblem_map": mapa_emblemas,
        "health": {
            "status": "ok",
            "versao": "2.0.0",
            "device_id": "offline_local",
            "nome_clube": "Divisão Sul-Americana (DSA)",
            "chat_ativo": True,
            "mensagem_manutencao": "",
            "exibir_detalhes_tecnicos": False,
            "api_configurada": True,
            "total_manuais": 48,
            "total_chunks": 1199,
            "total_guias_biblioteca": len(CATALOGO_BIBLIOTECA),
            "categorias": [
                {"id": "TODAS", "rotulo": "Todos os Manuais"},
                *[
                    {"id": cid, "rotulo": ROTULOS_CATEGORIAS.get(cid, cid)}
                    for cid in CATEGORIAS_VALIDAS
                    if cid != "GERAL"
                ],
            ],
            "sugestoes_iniciais": SUGESTOES_INICIAIS,
        },
        "library": {
            "guias": guias_json,
            "manuais": [],
        },
    }

    (pasta_public / "offline-seed.json").write_text(
        json.dumps(semente, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[OK] Exportados {len(mapa_emblemas)} emblemas e offline-seed.json ({len(guias_json)} guias).")


def gerar_icones_android() -> None:
    res_dir = RAIZ / "web" / "android" / "app" / "src" / "main" / "res"
    if not res_dir.exists():
        return

    src_icon = RAIZ / "web" / "public" / "icons" / "icon-512.png"
    d1_png = RAIZ / "web" / "public" / "emblems" / "d1.png"
    base_img = Image.open(d1_png if d1_png.exists() else src_icon).convert("RGBA")

    # Densidades padrão Android: (pasta, tamanho launcher px, tamanho adaptive foreground 108dp px)
    densidades = [
        ("mipmap-mdpi", 48, 108),
        ("mipmap-hdpi", 72, 162),
        ("mipmap-xhdpi", 96, 216),
        ("mipmap-xxhdpi", 144, 324),
        ("mipmap-xxxhdpi", 192, 432),
    ]
    navy = (1, 4, 64, 255)  # #010440 Midnight Navy

    for pasta_nome, tam_legacy, tam_fg in densidades:
        destino = res_dir / pasta_nome
        destino.mkdir(parents=True, exist_ok=True)

        # 1. Ícone quadrado com cantos suaves (#010440 + emblema centralizado)
        quad = Image.new("RGBA", (tam_legacy, tam_legacy), navy)
        lado_logo = max(16, int(tam_legacy * 0.64))
        prop = min(lado_logo / base_img.width, lado_logo / base_img.height)
        novo_w = max(1, int(base_img.width * prop))
        novo_h = max(1, int(base_img.height * prop))
        logo_redim = base_img.resize((novo_w, novo_h), Image.Resampling.LANCZOS)
        quad.alpha_composite(
            logo_redim,
            ((tam_legacy - novo_w) // 2, (tam_legacy - novo_h) // 2),
        )
        quad.save(destino / "ic_launcher.png", format="PNG", optimize=True)

        # 2. Ícone circular (ic_launcher_round.png)
        mascara = Image.new("L", (tam_legacy, tam_legacy), 0)
        draw = ImageDraw.Draw(mascara)
        draw.ellipse((0, 0, tam_legacy - 1, tam_legacy - 1), fill=255)
        redondo = Image.new("RGBA", (tam_legacy, tam_legacy), (0, 0, 0, 0))
        redondo.paste(quad, (0, 0), mascara)
        redondo.save(destino / "ic_launcher_round.png", format="PNG", optimize=True)

        # 3. Camada foreground transparente para Adaptive Icons (zona segura central de 66dp em 108dp)
        fg = Image.new("RGBA", (tam_fg, tam_fg), (0, 0, 0, 0))
        lado_fg = max(24, int(tam_fg * 0.50))
        prop_fg = min(lado_fg / base_img.width, lado_fg / base_img.height)
        fg_w = max(1, int(base_img.width * prop_fg))
        fg_h = max(1, int(base_img.height * prop_fg))
        logo_fg = base_img.resize((fg_w, fg_h), Image.Resampling.LANCZOS)
        fg.alpha_composite(logo_fg, ((tam_fg - fg_w) // 2, (tam_fg - fg_h) // 2))
        fg.save(destino / "ic_launcher_foreground.png", format="PNG", optimize=True)

    # Cor de fundo oficial #010440 para o Adaptive Icon XML
    bg_xml = res_dir / "values" / "ic_launcher_background.xml"
    if bg_xml.parent.exists():
        bg_xml.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<resources>\n"
            '    <color name="ic_launcher_background">#010440</color>\n'
            "</resources>\n",
            encoding="utf-8",
        )

    # Atualiza todos os splash.png (retrato, paisagem e base) para #010440 + emblema centralizado
    for splash_path in res_dir.glob("drawable*/splash.png"):
        with Image.open(splash_path) as sp_orig:
            sw, sh = sp_orig.size
        tela = Image.new("RGBA", (sw, sh), navy)
        lado_sp = max(48, int(min(sw, sh) * 0.28))
        prop_sp = min(lado_sp / base_img.width, lado_sp / base_img.height)
        lw = max(1, int(base_img.width * prop_sp))
        lh = max(1, int(base_img.height * prop_sp))
        logo_sp = base_img.resize((lw, lh), Image.Resampling.LANCZOS)
        tela.alpha_composite(logo_sp, ((sw - lw) // 2, (sh - lh) // 2))
        tela.save(splash_path, format="PNG", optimize=True)

    print("[OK] Ícones adaptativos e splash screens Android (Mara DBV #010440) atualizados.")


if __name__ == "__main__":
    exportar_emblemas_e_semente()
    gerar_icones_android()
