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
      - /etc/passwd:/etc/passwd:ro       # o uid 1001 não existe na imagem; sem isso o initdb aborta
    # ajustado para ~1 GB de RAM: ~150 MB de pico com o pool do app (max_size=6)
    command: ["postgres",
      "-c", "shared_buffers=48MB", "-c", "effective_cache_size=128MB",
      "-c", "work_mem=4MB", "-c", "maintenance_work_mem=32MB",
      "-c", "max_connections=15", "-c", "wal_buffers=1MB",
      "-c", "min_wal_size=32MB", "-c", "max_wal_size=128MB", "-c", "checkpoint_timeout=15min",
      "-c", "jit=off", "-c", "max_parallel_workers_per_gather=0",
      "-c", "autovacuum_max_workers=2", "-c", "log_min_duration_statement=1000"]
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

A soma dos `mem_limit` do compose já passa da RAM da VPS (~954 MB). Antes de subir, confira `free -m` e `docker stats`; o `mem_limit` do `mara-app` provavelmente pode cair (o acervo em memória tem poucos MB). Não use `fsync=off` nem `synchronous_commit=off`: perderia conversas numa queda.

A imagem oficial roda com `user: 1001:1001` desde que o diretório de dados pertença a esse uid e o `/etc/passwd` do host esteja montado (acima). **Teste primeiro** num ambiente descartável: `docker run --rm --user 1001:1001 -v /etc/passwd:/etc/passwd:ro -v /tmp/pgteste:/var/lib/postgresql/data -e POSTGRES_PASSWORD=x pgvector/pgvector:pg17` (com `/tmp/pgteste` criado e dado ao 1001).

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

`mara` é o superusuário do cluster: o app **não** deve usá-lo. Depois que o banco subir (passo 1 da seção 4), crie uma role comum, dona do esquema, com outra senha:

```bash
docker exec -it infinito-mara-db psql -U mara -d mara -c "CREATE EXTENSION IF NOT EXISTS vector;" \
  -c "CREATE ROLE mara_app LOGIN PASSWORD '<senha do app>' NOSUPERUSER NOCREATEDB NOCREATEROLE;" \
  -c "GRANT CREATE, USAGE ON SCHEMA public TO mara_app;"
```

Com a extensão já criada, o app aplica o esquema (`sql/*.sql`) como `mara_app` e fica dono das tabelas. Acrescente ao `/home/ubuntu/projetos-infinito/mara-dbv/.env` (o host é o nome do serviço):

```
DATABASE_URL=postgresql://mara_app:<senha do app>@mara-db:5432/mara
```

Senha com caracteres especiais precisa de URL-encode; por isso prefira `openssl rand -hex`.

## 4. Ordem dos comandos (VPS)

Os passos 1 a 3 podem rodar com o app antigo no ar (a simulação e uma primeira cópia). A **cópia final** precisa ser feita com o app antigo parado, senão conversas gravadas no SQLite nesse intervalo ficam de fora. Rodar o script de novo atualiza conversas que mudaram desde a cópia anterior.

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

# 3b. janela de manutenção: para o app antigo e faz a cópia final
docker compose -f deploy/docker-compose.yml stop mara-app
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
- Dimensão dos vetores: `... -c "select count(*) from chunks where vector_dims(embedding) <> 768"` deve dar 0.
- Acompanhe a reindexação em segundo plano nos logs (pode levar alguns minutos).

## 6. Rollback

O SQLite original não é alterado (a migração o abre em modo somente leitura).

1. Faça o deploy do commit anterior do `mara-dbv` (reverta o merge na `main`); o código antigo volta a ler o SQLite.
2. No `.env`, deixe `DATABASE_URL=` vazio: o código antigo só usa PostgreSQL se a variável começar com `postgresql://`. Se preferir, restaure `.env.bak-AAAAMMDD`.
3. Conversas e feedback criados depois da migração ficam só no PostgreSQL. Para não perdê-los: `docker exec infinito-mara-db pg_dump -U mara mara > mara-pos-migracao.sql`.
4. O volume `mara_pgdata` pode ficar parado; só o apague quando tiver certeza.

## Backup recorrente (recomendado)

```bash
set -o pipefail; umask 077
f=/home/ubuntu/backups/mara-$(date +%Y%m%d).dump
docker exec infinito-mara-db pg_dump -U mara -Fc mara > "$f" || rm -f "$f"
find /home/ubuntu/backups -name 'mara-*.dump' -mtime +14 -delete
```

Agende no `cron` do `ubuntu` e, de tempos em tempos, teste um `pg_restore` num banco descartável e copie um dump para fora da VPS. Os embeddings se recriam por reindexação, mas conversas e feedback não.
