// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

"use client";

import React, { useEffect, useState } from "react";
import { IconChat, IconChevronDown, IconDownload, IconOffline, IconQuiz } from "./Icons";
import { MarkdownContent } from "./MarkdownContent";
import {
  baixarManualCompleto,
  baixarPdfGuiaBiblioteca,
  buscarBiblioteca,
  resolverUrlApi,
} from "@/lib/api";
import type { BibliotecaPayload, CategoriaItem, GuiaBiblioteca } from "@/lib/types";

const semAcentos = (s: string) => s.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();

type StatusDownload = "baixando" | "ok" | "erro";

interface LibraryViewProps {
  categorias: CategoriaItem[];
  online: boolean;
  onConsultarGuia: (guia: GuiaBiblioteca) => void;
  onGerarSimuladoGuia: (guia: GuiaBiblioteca) => void;
}

export function LibraryView({
  categorias,
  online,
  onConsultarGuia,
  onGerarSimuladoGuia,
}: LibraryViewProps) {
  const [dados, setDados] = useState<BibliotecaPayload | null>(null);
  const [usandoCacheOffline, setUsandoCacheOffline] = useState(false);
  const [filtroCat, setFiltroCat] = useState<string>("TODAS");
  const [guiaExpandidoId, setGuiaExpandidoId] = useState<string | null>(null);
  const [erro, setErro] = useState<string | null>(null);
  const [buscaManual, setBuscaManual] = useState("");
  // Status de download por item ("guia_<id>" / "manual_<id>"), mostrado junto ao botão
  const [downloads, setDownloads] = useState<Record<string, StatusDownload>>({});

  useEffect(() => {
    let cancelado = false;
    buscarBiblioteca()
      .then(({ dados: payload, offlineFallback }) => {
        if (!cancelado) {
          setDados(payload);
          setUsandoCacheOffline(offlineFallback);
          setErro(null);
        }
      })
      .catch((e) => {
        if (!cancelado) {
          setErro(e instanceof Error ? e.message : "Não deu para carregar a biblioteca.");
        }
      });
    return () => {
      cancelado = true;
    };
  }, [online]);

  const carregando = dados === null && !erro;

  const guiasFiltrados = (dados?.guias || []).filter(
    (g) => filtroCat === "TODAS" || g.categoria === filtroCat,
  );

  // Com termo digitado, a busca de manuais ignora a categoria: quem digita quer achar
  // aquele manual, esteja onde estiver. Sem termo, a lista segue o filtro de categoria.
  const termoBusca = semAcentos(buscaManual.trim());
  const manuaisFiltrados = (dados?.manuais || []).filter((m) =>
    termoBusca
      ? semAcentos(`${m.titulo} ${m.arquivo}`).includes(termoBusca)
      : filtroCat === "TODAS" || m.categoria === filtroCat,
  );

  async function baixar(chave: string, acao: () => Promise<void>) {
    if (downloads[chave] === "baixando") return;
    setDownloads((p) => ({ ...p, [chave]: "baixando" }));
    try {
      await acao();
      setDownloads((p) => ({ ...p, [chave]: "ok" }));
    } catch {
      setDownloads((p) => ({ ...p, [chave]: "erro" }));
    }
  }

  function notaDownload(chave: string) {
    const st = downloads[chave];
    return (
      <span role="status" className={`action-note ${st === "erro" ? "is-error" : ""}`}>
        {st === "ok" ? "Baixado" : st === "erro" ? "Sem conexão. Tente de novo." : ""}
      </span>
    );
  }

  const totalManuais = manuaisFiltrados.length;

  return (
    <main className="page-container">
      <header className="page-header">
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <span className="eyebrow-mono">Acervo Oficial · Divisão Sul-Americana</span>
          {(usandoCacheOffline || !online) && (
            <span className="badge-offline">
              <IconOffline size={12} />
              <span>Modo Acampamento (Cache Local)</span>
            </span>
          )}
        </div>
        <h1 style={{ fontSize: "clamp(1.5rem, 2.5vw, 2rem)" }}>Biblioteca do Conselheiro</h1>
        <p style={{ margin: 0, color: "var(--p-muted)", maxInlineSize: "64ch" }}>
          Guias rápidos de bolso com resumos estruturados disponíveis mesmo sem sinal no
          acampamento, além de exportação editorial em PDF e simulados em 1 clique.
        </p>
      </header>

      <div className="filter-pills-scroller" role="group" aria-label="Filtrar por categoria">
        {categorias.map((cat) => (
          <button
            key={cat.id}
            type="button"
            aria-pressed={filtroCat === cat.id}
            onClick={() => setFiltroCat(cat.id)}
            className={`filter-pill ${filtroCat === cat.id ? "is-active" : ""}`}
          >
            {cat.rotulo}
          </button>
        ))}
      </div>

      {erro && (
        <div role="alert" className="alert alert--error">
          {erro}
        </div>
      )}

      <section
        aria-label="Guias rápidos oficiais"
        aria-busy={carregando}
        className="library-grid"
      >
        {carregando && <p className="empty-note">Carregando biblioteca…</p>}

        {dados && guiasFiltrados.length === 0 && (
          <div className="empty-note">
            <p style={{ margin: "0 0 8px" }}>Ainda não há guias nesta categoria.</p>
            <button type="button" className="link-btn" onClick={() => setFiltroCat("TODAS")}>
              Ver todas as categorias
            </button>
          </div>
        )}

        {guiasFiltrados.map((guia) => {
          const expandido = guiaExpandidoId === guia.id;
          const chavePdf = `guia_${guia.id}`;
          return (
            <article key={guia.id} className="library-card">
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                <div className="library-card-top">
                  <div className="library-emblem-box">
                    <img
                      src={resolverUrlApi(guia.emblema_url)}
                      alt={`Insígnia ${guia.titulo}`}
                      width={44}
                      height={44}
                      loading="lazy"
                    />
                  </div>
                  <div style={{ minInlineSize: 0 }}>
                    <span className="eyebrow-mono" style={{ color: "var(--p-action)" }}>
                      {guia.badge}
                    </span>
                    <h2 style={{ fontSize: "1.06rem", marginTop: 2 }}>{guia.titulo}</h2>
                    <p
                      style={{
                        margin: "4px 0 0",
                        fontSize: "0.86rem",
                        color: "var(--p-muted)",
                        lineHeight: 1.45,
                      }}
                    >
                      {guia.subtitulo}
                    </p>
                  </div>
                </div>

                <div>
                  <button
                    type="button"
                    aria-expanded={expandido}
                    onClick={() => setGuiaExpandidoId(expandido ? null : guia.id)}
                    className="link-btn"
                  >
                    <span>
                      {expandido ? "Ocultar resumo de bolso" : "Ler resumo de bolso (offline)"}
                    </span>
                    <IconChevronDown size={14} />
                  </button>

                  {expandido && (
                    <div className="pocket-summary">
                      <MarkdownContent content={guia.resumo_markdown} />
                    </div>
                  )}
                </div>
              </div>

              <div className="card-actions">
                <button
                  type="button"
                  disabled={!online}
                  onClick={() => onConsultarGuia(guia)}
                  className="btn-base"
                >
                  <IconChat size={14} />
                  <span>Consultar na Mara</span>
                </button>

                <button
                  type="button"
                  disabled={!online}
                  onClick={() => onGerarSimuladoGuia(guia)}
                  className="btn-base"
                >
                  <IconQuiz size={14} />
                  <span>Simulado</span>
                </button>

                <div className="action-cluster">
                  {notaDownload(chavePdf)}
                  <button
                    type="button"
                    disabled={!online}
                    aria-disabled={downloads[chavePdf] === "baixando" ? "true" : undefined}
                    onClick={() => baixar(chavePdf, () => baixarPdfGuiaBiblioteca(guia.id))}
                    className="btn-base btn-primary"
                  >
                    <IconDownload size={14} />
                    <span>{downloads[chavePdf] === "baixando" ? "Baixando…" : "Guia PDF"}</span>
                  </button>
                </div>
              </div>
            </article>
          );
        })}
      </section>

      <section
        aria-labelledby="titulo-manuais-completos"
        aria-busy={carregando}
        className="form-panel"
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <h2 id="titulo-manuais-completos" style={{ fontSize: "1.08rem" }}>
            Manuais completos
          </h2>
          <p style={{ margin: 0, color: "var(--p-muted)", fontSize: "0.86rem" }}>
            Todos os documentos que a Mara consulta. PDFs oficiais são baixados no original;
            textos transcritos são entregues em PDF.
          </p>
        </div>

        <div className="field-group">
          <label htmlFor="busca-manual" className="field-label">
            Buscar manual
          </label>
          <input
            id="busca-manual"
            type="search"
            value={buscaManual}
            onChange={(e) => setBuscaManual(e.target.value)}
            placeholder="Ex.: uniformes, OMD 021, Líder JA"
            enterKeyHint="search"
            autoComplete="off"
            spellCheck={false}
            aria-describedby="busca-manual-dica"
            className="field-input"
          />
          <p id="busca-manual-dica" role="status" className="field-hint" style={{ margin: 0 }}>
            {carregando
              ? ""
              : `${totalManuais} ${totalManuais === 1 ? "manual" : "manuais"}${
                  termoBusca && filtroCat !== "TODAS" ? " · a busca procura em todas as categorias" : ""
                }`}
          </p>
        </div>

        {carregando ? (
          <p className="empty-note">Carregando biblioteca…</p>
        ) : totalManuais === 0 ? (
          <p className="empty-note">
            {(dados?.manuais || []).length === 0
              ? "A lista de manuais aparece quando a Mara está online."
              : termoBusca
                ? "Nenhum manual com esse nome. Tente outra palavra."
                : "Nenhum manual nesta categoria."}
          </p>
        ) : (
          <ul className="manual-list">
            {manuaisFiltrados.map((m) => {
              const chave = `manual_${m.id}`;
              const baixando = downloads[chave] === "baixando";
              return (
                <li key={m.id} className="manual-row">
                  <div className="manual-row-text">
                    <span className="manual-row-title">{m.titulo}</span>
                    <span className="manual-row-meta">
                      {m.categoria_rotulo || m.categoria} · {m.paginas}{" "}
                      {m.paginas === 1 ? "pág." : "págs."}
                    </span>
                  </div>
                  <div className="action-cluster">
                    {notaDownload(chave)}
                    <button
                      type="button"
                      disabled={!online}
                      aria-disabled={baixando ? "true" : undefined}
                      onClick={() => baixar(chave, () => baixarManualCompleto(m))}
                      aria-label={`Baixar manual completo ${m.titulo}`}
                      className="btn-base"
                    >
                      <IconDownload size={14} />
                      <span>{baixando ? "Baixando…" : "Baixar"}</span>
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </main>
  );
}
