// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com>

import { Capacitor } from "@capacitor/core";
import { Directory, Filesystem } from "@capacitor/filesystem";
import { Share } from "@capacitor/share";
import {
  lerCacheBiblioteca,
  lerCacheConversaDetalhe,
  lerCacheHealth,
  lerCacheListaConversas,
  obterOuCriarDeviceId,
  removerCacheConversaDetalhe,
  salvarCacheBiblioteca,
  salvarCacheConversaDetalhe,
  salvarCacheHealth,
  salvarCacheListaConversas,
} from "./offlineStore";
import type {
  AdminDashboardPayload,
  BibliotecaPayload,
  ConversaDetalhe,
  ConversaResumo,
  HealthMetadata,
  ManualIndexado,
  QuizEstruturado,
  TrechoRecuperado,
} from "./types";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE || "";
const CHAVE_ADMIN_NATIVO = "mara_native_admin_token";

const EMBLEMAS_LOCAIS: Record<string, string> = {
  "/api/emblems/d1": "/emblems/d1.png",
  "/api/emblems/infinito": "/emblems/infinito.svg",
  "/api/emblems/D1/Imagem 005.jpg": "/emblems/imagem_005_d8e449bbf4.png",
  "/api/emblems/L1/globo-lider-desbravador.jpg": "/emblems/globo_lider_desbravador_b7c92c9030.png",
  "/api/emblems/D2/JPG/D2.jpg": "/emblems/d2_28724e77aa.png",
  "/api/emblems/Classes/b1_amigo.png": "/emblems/b1_amigo_cefc0a36e3.png",
  "/api/emblems/Classes/b3_pesquisador.png": "/emblems/b3_pesquisador_e639151dc5.png",
  "/api/emblems/Classes/b6_guia.png": "/emblems/b6_guia_0c52b03f16.png",
  "/api/emblems/D3/JPG/D3_a.jpg": "/emblems/d3_a_b5e6e62c21.png",
  "/api/emblems/D1/JPG/D1.jpg": "/emblems/d1_e4ad09494d.png",
  "/api/emblems/Classes/master_guilde_logo.png": "/emblems/master_guilde_logo_e4af039b4b.png",
  "/api/emblems/D4/JPG/D4_a.jpg": "/emblems/d4_a_54e048f3ad.png",
};

interface SementeOffline {
  health: HealthMetadata;
  library: BibliotecaPayload;
}

let sementePromise: Promise<SementeOffline | null> | null = null;

async function carregarSementeOffline(): Promise<SementeOffline | null> {
  if (!sementePromise) {
    sementePromise = fetch("/offline-seed.json")
      .then((r) => (r.ok ? (r.json() as Promise<SementeOffline>) : null))
      .catch(() => null);
  }
  return sementePromise;
}

export function resolverUrlApi(caminho: string): string {
  if (EMBLEMAS_LOCAIS[caminho]) {
    return EMBLEMAS_LOCAIS[caminho];
  }
  if (caminho.startsWith("http://") || caminho.startsWith("https://")) {
    return caminho;
  }
  return `${API_BASE}${caminho}`;
}

function obterTokenAdminNativo(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.sessionStorage.getItem(CHAVE_ADMIN_NATIVO) || "";
  } catch {
    return "";
  }
}

function salvarTokenAdminNativo(token: string | null): void {
  if (typeof window === "undefined") return;
  try {
    if (token) {
      window.sessionStorage.setItem(CHAVE_ADMIN_NATIVO, token);
    } else {
      window.sessionStorage.removeItem(CHAVE_ADMIN_NATIVO);
    }
  } catch {
    // ignora ambientes restritos
  }
}

function cabecalhosPadrao(extra?: Record<string, string>): Record<string, string> {
  const tokenAdmin = obterTokenAdminNativo();
  return {
    "X-Device-Id": obterOuCriarDeviceId(),
    ...(tokenAdmin ? { "X-Admin-Token": tokenAdmin } : {}),
    ...(extra || {}),
  };
}

async function extrairErroHttp(resp: Response): Promise<string> {
  try {
    const dados = await resp.json();
    if (typeof dados?.detail === "string") return dados.detail;
  } catch {
    // ignora
  }
  return `Falha na comunicação (${resp.status}).`;
}

export async function buscarHealth(): Promise<HealthMetadata> {
  try {
    const resp = await fetch(resolverUrlApi("/api/health"), {
      credentials: "include",
      headers: cabecalhosPadrao(),
    });
    if (!resp.ok) throw new Error(await extrairErroHttp(resp));
    const dados = (await resp.json()) as HealthMetadata;
    salvarCacheHealth(dados);
    return dados;
  } catch (err) {
    const cache = lerCacheHealth();
    if (cache) return cache;
    const semente = await carregarSementeOffline();
    if (semente?.health) return semente.health;
    throw err;
  }
}

export async function buscarBiblioteca(): Promise<{
  dados: BibliotecaPayload;
  offlineFallback: boolean;
}> {
  try {
    const resp = await fetch(resolverUrlApi("/api/library"), {
      credentials: "include",
      headers: cabecalhosPadrao(),
    });
    if (!resp.ok) throw new Error(await extrairErroHttp(resp));
    const dados = (await resp.json()) as BibliotecaPayload;
    salvarCacheBiblioteca(dados);
    return { dados, offlineFallback: false };
  } catch (err) {
    const cache = lerCacheBiblioteca();
    if (cache) {
      return { dados: cache, offlineFallback: true };
    }
    const semente = await carregarSementeOffline();
    if (semente?.library) {
      salvarCacheBiblioteca(semente.library);
      return { dados: semente.library, offlineFallback: true };
    }
    throw err;
  }
}

export async function listarConversas(): Promise<ConversaResumo[]> {
  try {
    const resp = await fetch(resolverUrlApi("/api/conversations"), {
      credentials: "include",
      headers: cabecalhosPadrao(),
    });
    if (!resp.ok) throw new Error(await extrairErroHttp(resp));
    const lista = (await resp.json()) as ConversaResumo[];
    salvarCacheListaConversas(lista);
    return lista;
  } catch {
    return lerCacheListaConversas();
  }
}

export async function carregarConversa(conversaId: string): Promise<ConversaDetalhe> {
  try {
    const resp = await fetch(resolverUrlApi(`/api/conversations/${encodeURIComponent(conversaId)}`), {
      credentials: "include",
      headers: cabecalhosPadrao(),
    });
    if (!resp.ok) throw new Error(await extrairErroHttp(resp));
    const det = (await resp.json()) as ConversaDetalhe;
    salvarCacheConversaDetalhe(conversaId, det);
    return det;
  } catch (err) {
    const cache = lerCacheConversaDetalhe(conversaId);
    if (cache) return cache;
    throw err;
  }
}

export async function excluirConversa(conversaId: string): Promise<void> {
  removerCacheConversaDetalhe(conversaId);
  await fetch(resolverUrlApi(`/api/conversations/${encodeURIComponent(conversaId)}`), {
    method: "DELETE",
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
}

export interface StreamCallbacks {
  onStatus?: (etapa: string) => void;
  onToken?: (delta: string) => void;
  onReset?: () => void;
  onSources?: (trechos: TrechoRecuperado[]) => void;
  onDone?: (payload: {
    conversa_id: string;
    titulo: string;
    content: string;
    trechos: TrechoRecuperado[];
    exibir_fontes: boolean;
  }) => void;
  onError?: (detalhe: string) => void;
}

export async function enviarPerguntaStream(
  params: {
    pergunta: string;
    conversa_id?: string | null;
    categoria: string;
    modo_quiz: boolean;
  },
  callbacks: StreamCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(resolverUrlApi("/api/chat/stream"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      pergunta: params.pergunta,
      conversa_id: params.conversa_id || null,
      categoria: params.categoria,
      modo_quiz: params.modo_quiz,
    }),
    signal,
  });

  if (!resp.ok || !resp.body) {
    throw new Error(await extrairErroHttp(resp));
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    let separadorIdx = buffer.indexOf("\n\n");
    while (separadorIdx !== -1) {
      const bloco = buffer.slice(0, separadorIdx);
      buffer = buffer.slice(separadorIdx + 2);

      let evento = "message";
      const linhasData: string[] = [];
      for (const linha of bloco.split(/\r?\n/)) {
        if (linha.startsWith("event:")) {
          evento = linha.slice(6).trim();
        } else if (linha.startsWith("data:")) {
          linhasData.push(linha.slice(5).trim());
        }
      }

      if (linhasData.length > 0) {
        try {
          const parsed = JSON.parse(linhasData.join("\n"));
          if (evento === "status" && parsed.etapa) {
            callbacks.onStatus?.(parsed.etapa);
          } else if (evento === "reset") {
            callbacks.onReset?.();
          } else if (evento === "token" && typeof parsed.delta === "string") {
            callbacks.onToken?.(parsed.delta);
          } else if (evento === "sources" && Array.isArray(parsed.trechos)) {
            callbacks.onSources?.(parsed.trechos);
          } else if (evento === "done") {
            callbacks.onDone?.(parsed);
          } else if (evento === "error") {
            callbacks.onError?.(parsed.detail || "Erro ao processar resposta.");
          }
        } catch {
          // ignora fragmento malformado
        }
      }
      separadorIdx = buffer.indexOf("\n\n");
    }
  }
}

export async function gerarSimuladoInterativo(params: {
  tema: string;
  conversa_id?: string | null;
  categoria: string;
  quantidade: number;
  nivel: "aspirante" | "regular" | "lideranca";
}): Promise<{
  conversa_id: string;
  titulo_conversa: string;
  quiz: QuizEstruturado;
  markdown: string;
  trechos: TrechoRecuperado[];
}> {
  const resp = await fetch(resolverUrlApi("/api/quiz/generate"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      tema: params.tema,
      conversa_id: params.conversa_id || null,
      categoria: params.categoria,
      quantidade: params.quantidade,
      nivel: params.nivel,
    }),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  return resp.json();
}

export async function baixarPdfResposta(params: {
  pergunta: string;
  resposta_md: string;
  trechos: TrechoRecuperado[];
  categoria: string;
  modo_quiz: boolean;
}): Promise<void> {
  const resp = await fetch(resolverUrlApi("/api/pdf/resposta"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify(params),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  const blob = await resp.blob();
  await dispararDownloadBlob(blob, params.modo_quiz ? "simulado_mara.pdf" : "estudo_mara.pdf");
}

export async function baixarPdfConversa(conversaId: string): Promise<void> {
  const resp = await fetch(resolverUrlApi(`/api/pdf/conversa/${encodeURIComponent(conversaId)}`), {
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  const blob = await resp.blob();
  await dispararDownloadBlob(blob, `caderno_${conversaId}.pdf`);
}

export async function baixarPdfGuiaBiblioteca(guiaId: string): Promise<void> {
  const resp = await fetch(resolverUrlApi(`/api/pdf/guia/${encodeURIComponent(guiaId)}`), {
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  const blob = await resp.blob();
  await dispararDownloadBlob(blob, `guia_mara_${guiaId}.pdf`);
}

export async function baixarManualCompleto(manual: ManualIndexado): Promise<void> {
  const resp = await fetch(resolverUrlApi(`/api/manuais/${manual.id}/download`), {
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  const blob = await resp.blob();
  await dispararDownloadBlob(blob, `${manual.arquivo.replace(/\.[^.]+$/, "")}.pdf`);
}

function blobParaBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onloadend = () => {
      const resultado = typeof reader.result === "string" ? reader.result : "";
      const idx = resultado.indexOf(",");
      resolve(idx >= 0 ? resultado.slice(idx + 1) : resultado);
    };
    reader.onerror = () => reject(new Error("Falha ao ler arquivo PDF."));
    reader.readAsDataURL(blob);
  });
}

async function dispararDownloadBlob(blob: Blob, nomeArquivo: string): Promise<void> {
  if (typeof window !== "undefined" && Capacitor.isNativePlatform()) {
    const base64Data = await blobParaBase64(blob);
    const gravado = await Filesystem.writeFile({
      path: nomeArquivo,
      data: base64Data,
      directory: Directory.Cache,
    });
    await Share.share({
      title: nomeArquivo,
      url: gravado.uri,
      dialogTitle: "Salvar ou compartilhar PDF da Mara",
    });
    return;
  }

  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = nomeArquivo;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export async function enviarFeedback(params: {
  pergunta: string;
  resposta: string;
  positivo: boolean;
  trechos?: TrechoRecuperado[];
}): Promise<void> {
  const { trechos, ...resto } = params;
  await fetch(resolverUrlApi("/api/feedback"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify({
      ...resto,
      // só o que identifica o trecho (sem o texto): o servidor limita a 12 itens
      trechos: (trechos ?? []).slice(0, 12).map((t) => ({
        chunk_id: t.chunk_id,
        manual: t.manual_titulo.slice(0, 160),
        pagina: t.pagina,
        score: t.score_rrf,
      })),
    }),
  });
}

// ==================== ADMINISTRAÇÃO ====================

export async function verificarSessaoAdmin(): Promise<boolean> {
  const resp = await fetch(resolverUrlApi("/api/admin/session"), {
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) return false;
  const dados = await resp.json();
  return Boolean(dados?.autenticado);
}

export async function loginAdmin(senha: string): Promise<void> {
  const resp = await fetch(resolverUrlApi("/api/admin/login"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify({ senha }),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  try {
    const dados = await resp.json();
    if (typeof dados?.token === "string" && dados.token) {
      salvarTokenAdminNativo(dados.token);
    }
  } catch {
    // cookie HttpOnly padrão na web
  }
}

export async function logoutAdmin(): Promise<void> {
  salvarTokenAdminNativo(null);
  await fetch(resolverUrlApi("/api/admin/logout"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
}

export async function buscarDashboardAdmin(): Promise<AdminDashboardPayload> {
  const resp = await fetch(resolverUrlApi("/api/admin/dashboard"), {
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  return resp.json();
}

export async function salvarConfigAdmin(payload: Record<string, unknown>): Promise<void> {
  const resp = await fetch(resolverUrlApi("/api/admin/config"), {
    method: "PUT",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
}

export async function alterarSenhaAdmin(nova_senha: string): Promise<void> {
  const resp = await fetch(resolverUrlApi("/api/admin/password"), {
    method: "PUT",
    credentials: "include",
    headers: cabecalhosPadrao({ "Content-Type": "application/json" }),
    body: JSON.stringify({ nova_senha }),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
}

export async function uploadManuaisAdmin(params: {
  categoria: string;
  forcar: boolean;
  arquivos: File[];
}): Promise<Array<{ arquivo: string; paginas: number; chunks: number; ignorado_por_cache: boolean }>> {
  const fd = new FormData();
  fd.append("categoria", params.categoria);
  fd.append("forcar", String(params.forcar));
  for (const arq of params.arquivos) {
    fd.append("arquivos", arq);
  }
  const resp = await fetch(resolverUrlApi("/api/admin/manuals/upload"), {
    method: "POST",
    credentials: "include",
    headers: cabecalhosPadrao(),
    body: fd,
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
  const dados = await resp.json();
  return dados.resultados || [];
}

export async function removerManualAdmin(id: number): Promise<void> {
  const resp = await fetch(resolverUrlApi(`/api/admin/manuals/${id}`), {
    method: "DELETE",
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
}

export async function removerFeedbackAdmin(id: number): Promise<void> {
  const resp = await fetch(resolverUrlApi(`/api/admin/feedback/${id}`), {
    method: "DELETE",
    credentials: "include",
    headers: cabecalhosPadrao(),
  });
  if (!resp.ok) throw new Error(await extrairErroHttp(resp));
}
