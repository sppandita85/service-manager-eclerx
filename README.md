# Service Support Manager — eClerx

A service manager triages inbound customer requests in a Streamlit queue. For any request,
a LangGraph agent searches a Postgres knowledge base of known issues by keyword, and proposes
a resolution the manager can Accept, Edit, Reject, or Escalate.

Everything runs locally: Postgres 16 and `llama3.1` (Ollama) in Docker, the app on the host,
and a GitHub Actions **self-hosted runner** on the same Mac acting as both build and deploy
server. No external or paid API calls.

---

## Stack

| Layer | Choice |
|---|---|
| UI | Streamlit |
| Orchestration | LangGraph |
| LLM | `llama3.1` via Ollama at `http://localhost:11434` |
| Database | PostgreSQL 16 in Docker at `localhost:5432` |
| Retrieval | Postgres full-text search + `keywords[]` overlap + `pg_trgm` similarity. No vector DB. |
| CI/CD | GitHub Actions, self-hosted runner |

---

## Setup

Prerequisites: Python 3.11+, Docker with the existing `postgres` and `ollama` containers running.

```bash
git clone https://github.com/sppandita85/service-manager-eclerx.git
cd service-manager-eclerx

python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env      # adjust if your Postgres credentials differ
```

`.env` is gitignored. Every credential, database name, port and model name is read from it
through [app/config.py](app/config.py) — nothing is hardcoded.

Confirm the local services are up:

```bash
docker ps --format 'table {{.Names}}\t{{.Ports}}'   # expect postgres:5432 and ollama:11434
curl -s http://localhost:11434/api/tags | grep llama3.1
```

### Create the database

```bash
docker exec postgres psql -U postgres -c "CREATE DATABASE service_manager_eclerx"
```

Then run the migrations (see *Migrations*, below).

---

## Environment variables

See [.env.example](.env.example) for the annotated template. The ones worth knowing:

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `…/service_manager_eclerx` | The app database |
| `ADMIN_DATABASE_URL` | `…/postgres` | Only for `CREATE`/`DROP DATABASE` |
| `POSTGRES_CONTAINER` | `postgres` | Backups run via `docker exec` — see note below |
| `OLLAMA_MODEL` | `llama3.1` | Model used for parsing and composition |
| `MATCH_THRESHOLD` | `0.25` | Below this score the agent escalates instead of resolving |
| `SEARCH_WEIGHT_FTS` / `_KEYWORD` / `_TRGM` | `0.5` / `0.3` / `0.2` | Weights of the three search signals |
| `STREAMLIT_PORT` | `8501` | Also used by the health check |

### Note on `pg_dump`

The host's `pg_dump` is 14.x while the server is 16.14, and `pg_dump` refuses to dump a newer
server. All backup and restore therefore runs **inside the container**:

```bash
docker exec postgres pg_dump -U postgres -Fc service_manager_eclerx > backups/<timestamp>.dump
```

The CD pipeline does the same. Do not swap it for a host-side `pg_dump`.

---

## Layout

```
app/
  config.py          typed settings, loaded once from .env
  db/                connection pool, models, and ALL SQL (queries.py)
  agent/             LangGraph state, nodes, graph, Ollama client
  ui/                Streamlit panes
migrations/          schema + seed SQL, and an idempotent runner
scripts/             service check, smoke test, deploy — used by CD
test/                pytest suite
```

---

## Status

Built in phases. Completed so far:

- [x] Phase 1 — scaffold, config, pooled DB connection
- [ ] Phase 2 — migrations and seed data
- [ ] Phase 3 — query layer and keyword search
- [ ] Phase 4 — LangGraph agent
- [ ] Phase 5 — Streamlit UI
- [ ] Phase 6 — test suite
- [ ] Phase 7 — CI/CD workflows
- [ ] Phase 8 — self-hosted runner registration
- [ ] Phase 9 — end-to-end pipeline run
