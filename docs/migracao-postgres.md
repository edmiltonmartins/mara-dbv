<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com> -->

# Migração da Mara para PostgreSQL + pgvector (produção)

A Mara passou a usar **somente PostgreSQL 17 + pgvector**. O SQLite (`data/chatdbv_local.sqlite`) deixa de ser lido pelo app; este roteiro copia o que importa para o PostgreSQL e sobe o novo serviço na VPS.

> Nada aqui foi executado. Todos os comandos remotos exigem confirmação explícita do dono (regra do `CLAUDE.md` raiz: nada de SSH/`docker compose up/down` sem confirmação).

## O que a migração leva

| Dado | Vai? | Observação |
|---|---|---|
| Conversas e feedback | sim | são os únicos dados que não se recriam |
| Manuais e chunks (com embeddings) | sim | ids preservados, sem gastar API |
| Reindexação | **acontece mesmo assim** | a chave de indexação agora inclui `VERSAO_PIPELINE` e a identidade do embedder. Os manuais copiados têm a chave antiga, então o app reindexa tudo em segundo plano na 1ª subida (precisa de `GEMINI_API_KEY` válida; custa chamadas de embedding). Enquanto isso a busca usa o acervo copiado. |

## 1. Preparar (no seu computador)

1. Garanta que `develop` com esta mudança passou no CI (o job usa `pgvector/pgvector:pg17`).
2. Abra o PR `develop` → `main` do repo `mara-dbv`. **Não faça merge ainda**: merge na `main` dispara o deploy.

## 2. Backup do SQLite (VPS, antes de tudo)

```bash
cd /home/ubuntu/projetos-infinito/mara-dbv
cp data/chatdbv_local.sqlite data/chatdbv_local.sqlite.bak-$(date +%Y%m%d)
cp .env .env.bak-$(date +%Y%m%d)
```

Guarde também uma cópia fora da VPS (`scp`, a seu critério).

## 3. Serviço PostgreSQL no `deploy/docker-compose.yml` (repositório RAIZ)

Acrescente o serviço (reaproveita a âncora `x-endurecido`; roda sem root como 1001, sem capabilities, com limites para a VPS de ~1 GB de RAM) e o volume. Edite o `mara-app` para depender dele.

```yaml
  # Banco da Mara: PostgreSQL 17 + pgvector (sem porta publicada, só a rede interna do compose)
  mara-db:
    <<: *endurecido
    image: pgvector/pgvector:pg17
    container_name: infinito-mara-db
    restart: always
    user: "1001:1001"
    cap_drop:
      - ALL
    pids_limit: 200
    mem_limit: 256m
    cpus: 0.5
    env_file:
      - ../mara-dbv/.env.postgres        # POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB
    volumes:
      - mara_pgdata:/var/lib/postgresql/data
    command: ["postgres", "-c", "shared_buffers=64MB", "-c", "max_connections=20"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${POSTGRES_USER} -d $${POSTGRES_DB}"]
      interval: 10s
      timeout: 5s
      retries: 10

  mara-app:
    # ... (mantém o que já existe) ...
    depends_on:
      mara-db:
        condition: service_healthy

volumes:
  # ... (volumes existentes) ...
  mara_pgdata:
```

Com `mem_limit` do `mara-app` em 512m mais 256m do banco, confira a RAM livre da VPS (`free -m`); se faltar, reduza `shared_buffers` ou o limite do app.

Rodar a imagem oficial do PostgreSQL com `user: 1001:1001` é suportado (o diretório de dados precisa pertencer a esse uid), mas **teste primeiro** num ambiente descartável: se o `initdb` reclamar de permissão, o fallback é rodar sem a linha `user:` mantendo `cap_drop: [ALL]` + `cap_add: [CHOWN, SETUID, SETGID, DAC_OVERRIDE, FOWNER]`.

### Volume (nasce de root)

```bash
docker volume create mara_pgdata   # o nome real leva o prefixo do projeto compose; confira com `docker volume ls`
docker run --rm -v <nome_real_do_volume>:/d alpine chown -R 1001:1001 /d
```

### Arquivos de ambiente (nunca no git)

`/home/ubuntu/projetos-infinito/mara-dbv/.env.postgres`:

```
POSTGRES_USER=mara
POSTGRES_PASSWORD=<senha forte, ex.: saída de openssl rand -hex 24>
POSTGRES_DB=mara
```

Acrescente ao `/home/ubuntu/projetos-infinito/mara-dbv/.env` (mesma senha; o host é o nome do serviço):

```
DATABASE_URL=postgresql://mara:<mesma senha>@mara-db:5432/mara
```

Senha com caracteres especiais precisa de URL-encode; por isso prefira `openssl rand -hex`.

## 4. Ordem dos comandos (VPS)

O app antigo continua no ar até o passo 4.

```bash
cd /home/ubuntu/projetos-infinito

# 1. sobe só o banco (depois de editar o compose e criar os arquivos de ambiente)
docker compose -f deploy/docker-compose.yml up -d mara-db
docker compose -f deploy/docker-compose.yml ps mara-db        # espere "healthy"

# 2. constrói a imagem nova do app (sem subir)
docker compose -f deploy/docker-compose.yml build mara-app

# 3. migração: simulação e depois a real (idempotente, pode repetir).
#    O script não vai na imagem (só src/); monte-o por volume. O SQLite vem de mara-dbv/data.
docker compose -f deploy/docker-compose.yml run --rm --no-deps \
  -v $PWD/mara-dbv/scripts:/app/scripts:ro mara-app \
  python scripts/migrar_sqlite_para_postgres.py --dry-run
docker compose -f deploy/docker-compose.yml run --rm --no-deps \
  -v $PWD/mara-dbv/scripts:/app/scripts:ro mara-app \
  python scripts/migrar_sqlite_para_postgres.py

# 4. publica o app novo (o merge do PR develop -> main no mara-dbv dispara o deploy;
#    manualmente, e só com confirmação):
docker compose -f deploy/docker-compose.yml up -d --build mara-app
```

## 5. Verificação

- Relatório do script: `origem == copiadas + puladas` em `manuais`, `chunks`, `conversas` e `feedback`.
- `docker compose logs mara-app | tail -50`: sem `DATABASE_URL ausente` e sem tracebacks.
- `curl -s https://mara.infinitosoft.com/api/health` com `status: ok`.
- Painel da Diretoria: motor "PostgreSQL + pgvector (busca híbrida em Python)"; contagens de manuais e trechos iguais às do SQLite.
- Pergunte algo no chat e confira a citação de documento e página; abra uma conversa antiga do histórico.
- Contagem direta: `docker exec infinito-mara-db psql -U mara -d mara -c "select count(*) from chunks"`.
- Acompanhe a reindexação em segundo plano nos logs (pode levar alguns minutos).

## 6. Rollback

O SQLite original não é alterado (a migração o abre em modo somente leitura).

1. Faça o deploy do commit anterior do `mara-dbv` (reverta o merge na `main`); o código antigo volta a ler o SQLite.
2. No `.env`, deixe `DATABASE_URL=` vazio: o código antigo só usa PostgreSQL se a variável começar com `postgresql://`. Se preferir, restaure `.env.bak-AAAAMMDD`.
3. Conversas e feedback criados depois da migração ficam só no PostgreSQL. Para não perdê-los: `docker exec infinito-mara-db pg_dump -U mara mara > mara-pos-migracao.sql`.
4. O volume `mara_pgdata` pode ficar parado; só o apague quando tiver certeza.

## Backup recorrente (recomendado)

```bash
docker exec infinito-mara-db pg_dump -U mara -Fc mara > /home/ubuntu/backups/mara-$(date +%Y%m%d).dump
```

Agende no `cron` do `ubuntu`. Os embeddings se recriam por reindexação, mas conversas e feedback não.
