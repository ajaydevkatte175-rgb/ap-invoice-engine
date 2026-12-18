# AP Invoice Engine

[![CI](https://github.com/ajaydevkatte175-rgb/ap-invoice-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/ajaydevkatte175-rgb/ap-invoice-engine/actions/workflows/ci.yml)

A small accounts-payable / accounts-receivable backend I built to learn how to put an
LLM into a money workflow without letting it do the money part.

- **Inbound (AP):** upload a supplier invoice PDF, extract header fields and line items,
  check the arithmetic in plain Python (`Decimal`), and send anything that doesn't add up,
  looks like a duplicate or has low confidence to a human review queue.
- **Outbound (AR):** create invoices with gapless per-tenant numbering and a PDF, or draft
  one from a sentence (the model fills fields; Python recomputes every total).
- **Insights:** spend by vendor and currency, monthly trend, unit-price drift, duplicate
  risk, payment aging, vendor error rate. All plain SQL, no LLM.
- **Ask:** natural-language questions become one read-only SQL query. The query is checked
  with `sqlglot` and run as a read-only Postgres role under row-level security, and the
  SQL is shown next to every answer.

The rule that shaped everything: **the model can read and suggest, but it never does
arithmetic and never takes an irreversible action.** More in [docs/DESIGN.md](docs/DESIGN.md).

## Screenshots

Seeded demo data, running locally:

| Home | Insights | Review queue |
| --- | --- | --- |
| ![Home](docs/screenshots/home.png) | ![Insights](docs/screenshots/insights.png) | ![Review queue](docs/screenshots/review_queue.png) |

Demo GIF: _todo_

## Architecture

```mermaid
flowchart LR
    UI[Streamlit UI] -->|X-API-Key + X-Tenant-ID| API[FastAPI]
    API -->|enqueue job| Q[(Redis / ARQ)]
    Q --> W[Worker]
    W --> P[Preprocess<br/>SHA-256, page budget,<br/>PDF text layer]
    P --> E[Extract<br/>Claude, or offline regex<br/>when no key is set]
    E --> V[Validate<br/>Decimal math, dates,<br/>duplicate checks]
    V -->|clean| DB[(Postgres 16<br/>+ RLS)]
    V -->|flags or low confidence| R[Review queue]
    R --> DB
    API --> DB
    API --> ASK[Ask: text-to-SQL]
    ASK --> G[sqlglot guard] --> RO[(read-only role<br/>+ RLS)]
```

| Layer | Tech |
| --- | --- |
| API | FastAPI, Pydantic v2 |
| Data | PostgreSQL 16, SQLAlchemy 2 (async), Alembic, row-level security |
| Jobs | Redis + ARQ |
| LLM | Anthropic Claude via a small adapter layer (`ailayer/`): fallback chain, retries, monthly budget guard, bounded JSON repair loop, per-call ledger |
| Documents | pypdf / pdfplumber (text), reportlab (outbound PDFs) |
| SQL safety | sqlglot AST checks + read-only role + RLS |
| UI | Streamlit + Plotly |
| Tooling | uv, ruff, pytest, GitHub Actions |

## Quickstart

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker (for Postgres and Redis).

```bash
git clone https://github.com/ajaydevkatte175-rgb/ap-invoice-engine.git
cd ap-invoice-engine
cp .env.example .env            # local defaults; ANTHROPIC_API_KEY is optional
uv sync
docker compose up -d            # postgres:16 + redis:7
uv run alembic upgrade head
docker compose exec -T postgres psql -U postgres -d invoicedb < scripts/create_readonly_role.sql
uv run python -m scripts.seed --invoices 25
```

Then, in three terminals:

```bash
uv run uvicorn app.main:app --port 8000          # API, docs at http://localhost:8000/docs
uv run arq app.workers.worker.WorkerSettings     # extraction worker
uv run streamlit run ui/Home.py                  # UI at http://localhost:8501
```

The `Makefile` has the same steps (`make setup up migrate seed run worker ui`) if you have `make`.

**Without an API key** everything still runs: extraction falls back to a regex extractor
for text PDFs, and the Ask page uses a handful of keyword-based SQL templates. With
`ANTHROPIC_API_KEY` set, extraction and Ask go through Claude (`claude-sonnet-5-5`, falling
back to `claude-haiku-5-5`; see `ai.yaml`).

## Tests and checks

```bash
uv run pytest -q                 # 114 tests, no API key needed (the LLM provider is mocked)
                                 # the 3 numbering tests need Postgres running (docker compose up -d)
uv run ruff check . && uv run ruff format --check .
uv run python -m scripts.run_eval --limit 10   # writes docs/evaluation.md
```

CI runs lint and the tests against a Postgres service, plus a smoke job that migrates a real Postgres 16, seeds it,
starts the API and checks `/health`, a tenant-scoped summary, cross-tenant isolation and
the 401 for a missing key.

## What I verified (18 Dec 2026)

On a fresh clone, with no `.env` and no API key:

- `pytest` against a local Postgres 16: 114 passed. `ruff check` and `ruff format --check`: clean.
- `alembic upgrade head` on Postgres 16.2: 14 tables, RLS enabled on all 14;
  `downgrade base` then `upgrade head` again works.
- Seeded 25 invoices (the seed script adds 2 deliberate duplicates, so 27 in total);
  `/health` reports the database connected; `/insights/summary` returns 27 invoices for the demo tenant and 0 for a different `X-Tenant-ID`; no key gives 401.
- As the `invoice_ro` role: 0 rows with no tenant set, 27 with the demo tenant set,
  and `DELETE` is refused.
- The UI pages in the screenshots render against that API.
- Offline evaluation ([docs/evaluation.md](docs/evaluation.md)): the validator flagged the
  1 injected arithmetic error in 10 synthetic invoices with no false flags on the other 9.
  That is a tiny synthetic set, so treat it as a sanity check, not an accuracy number.

## Limitations

- **Text PDFs only.** The pipeline reads the PDF text layer. Photos and scans are stored
  and land in the review queue, but they are not OCR'd or sent to a vision model yet.
- **The live LLM path is not verified here.** I didn't use an API key, so Claude
  extraction, draft-from-text and the LLM side of Ask are only covered by mocked tests.
- **Confidence is a heuristic**, not a calibrated probability: fixed values depending on
  which extractor ran and how many repair attempts it took.
- **Auth is demo-grade.** One shared API key, and the tenant comes from a request header.
  A real deployment would take the tenant from an authenticated identity.
- **RLS protects the read-only agent role**, which is where generated SQL runs. The main
  app connects as the table owner, which bypasses RLS, so there isolation relies on the
  explicit `tenant_id` filters in each query.
- Insights return money as JSON numbers, and the spend pie chart mixes currencies.
- I ran the stack against a local Postgres for the checks above; I haven't re-run the
  Docker Compose files after the latest changes (CI uses the same Postgres image).

## Roadmap

- OCR or a vision model for scanned and photographed invoices
- Proper auth (JWT with a tenant claim) and a non-owner app role with `FORCE ROW LEVEL SECURITY`
- A bigger evaluation set, including real (anonymised) invoices and the LLM extractor
- Calibrated confidence from field-level agreement instead of fixed values

## Project layout

```
app/            FastAPI app: api/, services/ (extract, validate, issuing, agent), models/, workers/
ailayer/        LLM adapter: router, budget, prompts, structured output + repair, ledger
prompts/        versioned prompt files (markdown + YAML front matter)
migrations/     Alembic migration (tables, constraints, RLS policies)
scripts/        seed data, synthetic invoice generator, offline evaluation
ui/             Streamlit pages and API client
tests/unit/     pytest suite
docs/           design notes, evaluation report, interview notes, screenshots
```

## License

MIT
