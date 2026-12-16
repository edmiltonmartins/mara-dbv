<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- Copyright (C) 2026 Edmilton Cabral Martins Junior <junior.edmilton@gmail.com> -->

# Migração da Mara para PostgreSQL + pgvector (produção)

A Mara passou a usar **somente PostgreSQL 17 + pgvector**. O SQLite (`data/chatdbv_local.sqlite`) deixa de ser lido pelo app; este roteiro copia o que importa para o PostgreSQL e sobe o novo serviço na VPS.

> Todos os comandos remotos exigem confirmação explícita do dono (regra do `CLAUDE.md` raiz: nada de SSH/`docker compose up/down` sem confirmação).

## O que a migração leva

| Dado | Vai? | Observação |
|---|---|---|
| Conversas e feedback | sim | são os únicos dados que não se recriam |
| Manuais e chunks | **não** (`--so-historico`) | a produção usava o vetorizador local (chave `AQ.`) e agora usa o `gemini-embedding-001`: vetores de espaços diferentes não se comparam. O app reindexa o acervo na 1ª subida, com o chat em manutenção (`CHAT_ATIVO=false`). A cota gratuita (~100 trechos/min) faz a indexação esperar a janela virar; ~1.250 trechos levam uns 15 minutos. |

## 1. Preparar (no seu computador)

1. Garanta que `develop` com esta mudança passou no CI (os testes usam o PostgreSQL embutido do `pgserver`).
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
    environment:
      - PGDATA=/var/lib/postgresql/data/pgdata   # subpasta: a raiz do volume fica com o dono 999 da imagem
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

### Volume

Não precisa de `chown`: na primeira montagem o Docker copia para o volume nomeado o dono (999) e o modo (1777) da pasta da imagem, desfazendo qualquer `chown` anterior. O `initdb` como 1001 não consegue dar `chmod` nessa raiz, mas cria e é dono da subpasta do `PGDATA` acima. (Teste com pasta do host não reproduz isso: use o volume nomeado.)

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

## 4. Ordem dos passos

O compose fica no repositório raiz e o deploy da raiz faz `git reset --hard`: o serviço `mara-db` só persiste se entrar pela `main` da raiz. O app antigo ignora o banco enquanto o `.env` não tiver `DATABASE_URL`, então a ordem abaixo não derruba nada até o passo 4.

1. **VPS:** backup (seção 2), `.env.postgres`, volume com dono 1001 e teste descartável da imagem (seção 3).
2. **Repositório raiz:** PR `develop` → `main` com o serviço `mara-db`. O merge dispara o deploy da raiz, que sobe o banco; o `mara-app` antigo continua com o SQLite.
3. **VPS:** cria a role `mara_app` (seção 3) e acrescenta ao `mara-dbv/.env` `DATABASE_URL=...` e `CHAT_ATIVO=false`. O app em execução não relê o `env_file`; só o container novo do passo 4 lê.
4. **Repositório `mara-dbv`:** merge do PR `develop` → `main`. O deploy sobe o app novo, que cria o esquema e reindexa o acervo em segundo plano (acompanhe com `sudo docker logs -f infinito-mara-app`).
5. **VPS:** copia o histórico (o SQLite ficou parado no passo 4, então a cópia é a final):

```bash
cd /home/ubuntu/projetos-infinito/deploy
sudo docker compose run --rm --no-deps -v $PWD/../mara-dbv/scripts:/app/scripts:ro mara-app \
  python scripts/migrar_sqlite_para_postgres.py --so-historico --dry-run
sudo docker compose run --rm --no-deps -v $PWD/../mara-dbv/scripts:/app/scripts:ro mara-app \
  python scripts/migrar_sqlite_para_postgres.py --so-historico
```

6. Quando o Painel da Diretoria mostrar todos os manuais indexados, reative o chat pelo próprio painel (ou `CHAT_ATIVO=true` no `.env`).

## 5. Verificação

- Relatório do script: `origem == copiadas + puladas` em `conversas` e `feedback`.
- `docker compose logs mara-app | tail -50`: sem `DATABASE_URL ausente` e sem tracebacks.
- `curl -s https://mara.infinitosoft.com/api/health` com `status: ok`.
- Painel da Diretoria: motor "PostgreSQL + pgvector (busca híbrida em Python)"; todos os manuais de `data/manuais` listados (o número de trechos muda com o chunking novo).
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
