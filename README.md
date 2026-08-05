# Service Support Manager — eClerx

A service manager triages inbound customer requests in a Streamlit queue. For any request,
a LangGraph agent searches a Postgres knowledge base of known issues by keyword and proposes
a resolution the manager can **Accept**, **Edit & Accept**, **Reject**, or **Escalate**.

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
| Retrieval | Postgres full-text search + `keywords[]` overlap + `pg_trgm` fuzzy matching. **No vector DB.** |
| CI/CD | GitHub Actions, self-hosted runner, `nohup` + PID file deploys |

---

## Quick start

Prerequisites: Python 3.11+, Docker with the `postgres` and `ollama` containers running.

```bash
git clone https://github.com/sppandita85/service-manager-eclerx.git
cd service-manager-eclerx

python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # adjust if your Postgres credentials differ

python -m migrations.runner --create-db
streamlit run app/main.py
```

Open **http://localhost:8501**.

Confirm the local services first if anything misbehaves:

```bash
docker ps --format 'table {{.Names}}\t{{.Ports}}'   # expect postgres:5432 and ollama:11434
curl -s http://localhost:11434/api/tags | grep llama3.1
python -m scripts.service_check                      # the same checks CD runs
```

---

## Configuration

Everything comes from `.env` via [app/config.py](app/config.py) — no credential, database name,
port, model name or tuning constant is hardcoded anywhere. `.env` is gitignored;
[.env.example](.env.example) is the annotated template.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `…/service_manager_eclerx` | The application database |
| `ADMIN_DATABASE_URL` | `…/postgres` | Only for `CREATE`/`DROP DATABASE` |
| `POSTGRES_CONTAINER` | `postgres` | Backups run via `docker exec` — see below |
| `OLLAMA_MODEL` | `llama3.1` | Used by `parse_request` and `compose_resolution` |
| `OLLAMA_TIMEOUT_S` | `90` | Hard cap so a wedged model slot cannot hang a run |
| `MATCH_THRESHOLD` | `0.10` | Below this the agent escalates instead of resolving |
| `SEARCH_WEIGHT_FTS` / `_KEYWORD` / `_TRGM` | `0.5` / `0.3` / `0.2` | Weights of the three signals |
| `SEARCH_TRGM_MIN` | `0.5` | Fuzzy-hit floor for `word_similarity` |
| `SEARCH_TOP_N` | `3` | Candidates returned per search |
| `STREAMLIT_PORT` | `8501` | Also used by the health check |

### ⚠️ `pg_dump` must run inside the container

The host's `pg_dump` is 14.x while the server is 16.14, and `pg_dump` refuses to dump a server
newer than itself:

```
pg_dump: error: server version: 16.14; pg_dump version: 14.19
pg_dump: error: aborting because of server version mismatch
```

All backup and restore therefore runs through `docker exec`, which has matching PG16 binaries.
[scripts/backup.sh](scripts/backup.sh) does this. **Do not "simplify" it to a host-side `pg_dump`.**

---

## How the agent works

```
parse_request → search_knowledge_base → rank_and_select ─┬→ compose_resolution ─┐
                                                         │                      ├→ log_result
                                                         └→ escalate ───────────┘
```

1. **`parse_request`** — the LLM reduces the customer's message to a technical problem statement
   and candidate search terms. It also mines terms out of its *own* statement, because `llama3.1`
   often writes a good statement and leaves `search_terms` empty — and the statement is where the
   technical word the customer never used appears. A customer writing *"working from home is
   impossible"* only reaches the VPN article because the model's statement says "VPN".
   If Ollama is unreachable, a deterministic tokeniser stands in and the run continues.

2. **`search_knowledge_base`** — one SQL statement in [app/db/queries.py](app/db/queries.py)
   combining three signals into a weighted `match_score`:

   | Signal | Mechanism | Why |
   |---|---|---|
   | Full-text | `ts_rank_cd` over a weighted `tsvector` (title A, symptoms B, description C) | The tsquery is an **OR** of terms. `plainto_tsquery` over a whole request body ANDs every word, matches nothing, and silently zeroes the strongest signal. |
   | Keyword | fraction of terms present in `keywords[]` | Exact domain-vocabulary hits |
   | Fuzzy | fraction of terms hitting via `word_similarity(term, doc)` | Survives misspellings: scores `printr` against a document containing `printer` at **0.71** and unrelated words at **0** |

   Normalisation flag **34** (length-divided), not 32 — with 32 alone, one common word like
   "email" scored 0.58 against every document containing it, which put spam above real matches.

3. **`rank_and_select`** — picks the top candidate, or flags `no_confident_match` below
   `MATCH_THRESHOLD`. Confidence blends headroom over the threshold with margin over the
   runner-up, so a clear winner and a dead heat at the same score report differently.

4. **`compose_resolution`** — the LLM rephrases the stored steps for this customer. The prompt
   forbids adding, removing or reordering any step, and there is a test asserting no word appears
   in a draft that is absent from the source article. **If Ollama is down, the stored steps are
   sent verbatim** — always safe, because they are the source of truth.

5. **`escalate`** — no LLM call. When the knowledge base has no answer, the honest output is a
   handover note naming what was searched, not generated prose that reads like a resolution.

### Try these

| Request | Demonstrates |
|---|---|
| `REQ-1021` "printr not wroking" | Fuzzy matching — HDW-002 despite five misspellings |
| `REQ-1001` "Working from home is impossible" | LLM infers VPN from indirect wording |
| `REQ-1019` "Login problem" | Deliberate near-tie between ACC-001 and ACC-003 |
| `REQ-1018` contract renewal | **Escalation** — nothing in the KB covers it |
| `REQ-1020` "CONGRATULATIONS!!!" | Spam correctly escalates |

---

## Database

`service_manager_eclerx`, three tables, seeded with **30 issues** across all six categories and
**22 requests** written in natural customer language.

| Table | Purpose |
|---|---|
| `issues_resolutions` | The knowledge base. Two generated columns carry the search: `search_document` (weighted `tsvector`) and `trgm_document` (plain-text mirror for `pg_trgm`). |
| `requests` | The inbound queue |
| `resolution_log` | Audit of every agent run and the manager's verdict |

### Migrations

```bash
python -m migrations.runner --create-db    # create the database, then migrate
python -m migrations.runner                # migrate only
python -m migrations.runner --drop-db      # CI teardown only
```

Idempotent twice over: a `schema_migrations` ledger short-circuits applied files, and each SQL
file is independently safe to replay (`IF NOT EXISTS` / `ON CONFLICT DO NOTHING`). Each file runs
in its own transaction with its ledger insert, so a mid-file failure leaves neither partial DDL
nor a row claiming success. A re-run never overwrites a request whose status the manager changed.

---

## Testing

```bash
pytest                                     # everything
pytest -m unit                             # pure logic, no DB, no LLM
pytest -m "unit or db or integration"      # what CI runs
pytest -m smoke                            # what CD runs against a live deployment
pytest --cov=app --cov-report=term-missing
```

**261 tests, 96% coverage on `app/`** (threshold 85%).

The suite creates, migrates and drops `service_manager_eclerx_test`; the real database is never
touched by pytest. `conftest.py` redirects `DATABASE_URL` before `app.config` is imported and
asserts the redirect took, so a misconfigured run fails loudly rather than writing to production
data. Set `KEEP_TEST_DATABASE=1` to inspect it afterwards.

No test makes a live Ollama call — the client is exercised against a stubbed `requests`.

---

## CI

[.github/workflows/ci.yml](.github/workflows/ci.yml) — on PRs to `main` and pushes to `feature/**`.

Checkout → Python 3.11 → cached pip → install → **ruff** → **black --check** → migrate the test
database → `pytest -m "unit or db or integration" --cov-fail-under=85` → upload coverage →
drop the test database (`if: always()`).

Any of lint, tests or coverage failing fails the PR. Verified by pushing a deliberately broken
assertion and watching the run go red, then reverting it.

> **Note:** the workflows deliberately do **not** use `actions/setup-python`. Its macOS builds are
> compiled with `/Users/runner/hostedtoolcache` baked into the prefix, so on a self-hosted Mac they
> fail with `mkdir: /Users/runner: Permission denied`, and no environment variable redirects it.
> The workflows resolve `python3.11` from the runner's PATH and assert the version instead — which
> also means CI tests on exactly the interpreter the deploy runs.

---

## CD

[.github/workflows/cd.yml](.github/workflows/cd.yml) — on push to `main`, plus `workflow_dispatch`.
Runs in the `local-prod` environment, which carries a **required-reviewer rule**, so the job pauses
for approval before touching the real database.

| Stage | What it does | On failure |
|---|---|---|
| 1 | **Pre-flight** — [scripts/service_check.py](scripts/service_check.py): Docker, Postgres, Ollama + model, port, disk | Abort before anything changes |
| 2 | **Backup + migrate** — `pg_dump` into `backups/`, then the migration runner | Restore the dump, abort |
| 3 | **Smoke test** the migrated DB, *before* the app is swapped | Abort; old release still serving |
| 4 | **Deploy** — [scripts/deploy.sh](scripts/deploy.sh) | Roll back |
| 5 | **Post-deploy verification** — health endpoint + the queue query returns rows | Roll back |
| 6 | **Rollback** — `if: failure()` | — |

Stage 6 checks whether the code was ever swapped before rolling it back: a failure in stages 1–3
leaves the previous release running untouched, so restoring it would be wrong.

### Deploy layout

`nohup` + PID file, not `launchd` — rollback is a symlink repoint plus a restart, with no
re-checkout and no dependence on git state on the deploy side.

```
~/deploys/service-manager-eclerx/
  releases/20260805T083332Z/     a full copy of the repo, with its own .venv
  releases/20260805T083457Z/
  current  -> releases/20260805T083457Z
  previous -> releases/20260805T083332Z
  run/streamlit.pid
  logs/streamlit.log
  .env                           the machine's real .env, copied into each release
```

Each release gets its own virtualenv, so a rollback restores that release's *dependencies* too,
not just its code. The five most recent releases are kept.

```bash
./scripts/deploy.sh deploy     # sync, build venv, stop old, start new, wait for health
./scripts/deploy.sh rollback   # swap current/previous, restart
./scripts/deploy.sh status
./scripts/deploy.sh stop

./scripts/backup.sh create             # -> backups/service_manager_eclerx_<ts>.dump
./scripts/backup.sh restore <dumpfile>
./scripts/backup.sh latest
```

Rollback swaps *both* symlinks. Moving only `current` leaves `previous` pointing at what `current`
just became, and a second rollback silently does nothing.

### Verifying rollback

```bash
gh workflow run cd.yml -f fail_smoke_test=true
```

Stage 3 fails on purpose, stage 6 restores the database dump, and the running release is left
alone because the code was never swapped.

---

## Self-hosted runner

Registered on this Mac as `eclerx-mac-m2`, labels `self-hosted,macOS,ARM64,eclerx-local`,
installed as a `launchd` service so it survives logout.

```bash
mkdir -p ~/actions-runner && cd ~/actions-runner
VER=$(curl -sL https://api.github.com/repos/actions/runner/releases/latest \
      | grep -o '"tag_name": "v[^"]*' | cut -d'v' -f2)
ARCH=$([ "$(uname -m)" = "arm64" ] && echo osx-arm64 || echo osx-x64)
curl -sLO "https://github.com/actions/runner/releases/download/v${VER}/actions-runner-${ARCH}-${VER}.tar.gz"
tar xzf "actions-runner-${ARCH}-${VER}.tar.gz"

# Short-lived registration token
TOKEN=$(gh api -X POST repos/sppandita85/service-manager-eclerx/actions/runners/registration-token -q .token)

./config.sh --url https://github.com/sppandita85/service-manager-eclerx \
            --token "$TOKEN" \
            --name eclerx-mac-m2 \
            --labels self-hosted,macOS,ARM64,eclerx-local \
            --work _work --unattended --replace

# launchd services get a minimal PATH; the jobs need docker, rsync and python3.11
printf '%s\n' "/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" > .path

./svc.sh install && ./svc.sh start
```

Management:

```bash
cd ~/actions-runner
./svc.sh status | ./svc.sh stop | ./svc.sh start
gh api repos/sppandita85/service-manager-eclerx/actions/runners -q '.runners[] | "\(.name) \(.status)"'
tail -f ~/actions-runner/_diag/Runner_*.log
```

The `.path` file is required. Without it the runner inherits launchd's minimal PATH, `docker` is
not found, and stage 2's backup fails.

---

## Layout

```
app/
  config.py            typed settings, loaded once from .env
  main.py              Streamlit entrypoint
  db/                  connection pool, row models, and ALL SQL (queries.py)
  agent/               state, nodes, graph, Ollama client
  ui/                  the two panes and the resolution panel
migrations/            schema + seed SQL, and the idempotent runner
scripts/               service_check, smoke_test, backup.sh, deploy.sh
test/                  261 tests
```

Two conventions worth knowing:

- **All SQL lives in `app/db/queries.py`.** Node functions and UI modules never write SQL.
  Every value is a psycopg parameter — there is no f-string interpolation of user input.
- **UI modules separate pure logic from rendering.** Filtering, formatting, badge selection and
  the manager-action mapping are plain functions the suite tests directly; `render_*` only issues
  `st.*` calls.

---

## Known limitations

- Without the LLM (Ollama down), keyword-only matching is measurably weaker: `REQ-1008`
  ("everything is dragging today") and `REQ-1010` ("program shuts itself immediately") fall below
  the threshold and escalate rather than matching NET-002 and SFW-001. This is the intended
  degradation — escalating is safer than a confident wrong answer — but it is a real gap.
- `resolution_log.manager_action` has no `Escalated` value, so escalating records `Rejected`
  (the agent's proposal was not used) while the *request* moves to `Escalated`.
- The seeded knowledge base is illustrative, not a real eClerx corpus.
