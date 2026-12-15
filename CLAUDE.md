# CLAUDE.md — Mara (IA dos Desbravadores)

Assistente RAG sobre documentos oficiais da DSA para Clubes de Desbravadores. **Em produção** em `https://mara.infinitosoft.com` (container `mara-app`, porta 8501). Open source **AGPL-3.0**. Regras gerais: `../CLAUDE.md` (aqui a stack é Python, não Node).

## Comandos

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts/ingest.py                      # indexa os PDFs no PostgreSQL (DATABASE_URL)
uvicorn --app-dir src mara_api.main:app --host 127.0.0.1 --port 8501
pytest -v                                     # testes Python (pgserver sobe um PG embutido; veja requirements-dev.txt)
npm --prefix web run typecheck                # frontend
npm --prefix web run build                    # export estático servido pela API
```

## Arquitetura

- `src/mara_api/` — FastAPI + Uvicorn. `main.py` (rotas `/api/*`, SSE em `/api/chat/stream`, `GET /api/health`, catch-all serve `web/out`), `security.py` (rate limit, cookie admin HMAC-SHA256), `schemas.py`.
- `src/chatdbv/` — motor: `rag.py` (busca híbrida RRF + BM25 + precedência das OMDs vigentes), `chunking.py`, `embeddings.py`, `ingestao.py`, `busca.py` (pontuação única da busca, em Python), `db.py` (PostgreSQL 17 + pgvector, único backend; `sql/*.sql`), `pdf_export.py` (fpdf2), `biblioteca.py`, `config.py`.
- `web/` — Next.js 15 / React 19, export estático + PWA (modo offline) + Capacitor Android (`web/android`).
- LLM: Gemini (`GEMINI_API_KEY` no `.env`).
- `tests/test_rag_benchmark.py`: benchmark de 35 perguntas. Mudanças no RAG não podem piorar esse resultado.

## Cuidados

- Público infantojuvenil (10–15 anos): não enfraqueça as travas de proteção nem o *zero-token guard*.
- Respostas precisam citar documento e página. Não invente normas.
- Arquivos novos levam o cabeçalho SPDX `AGPL-3.0-only`. Contribuições seguem `CLA.md`/`CONTRIBUTING.md`.
- `.env` não vai para o git. Banco: somente PostgreSQL (`DATABASE_URL` obrigatória); migração do SQLite antigo em `docs/migracao-postgres.md`.

## Deploy

Repo isolado `edmiltonmartins/mara-dbv`. `ci.yml` roda os testes; `android-apk.yml` gera o APK/AAB; **push em `main` = deploy na VPS** (`docker compose up --build mara-app`). Só com confirmação.
