# Design notes

## Problem

Accounts-payable staff retype supplier invoices into accounting software. Layouts differ
per vendor, so template extraction needs setup for every new supplier, and mistakes show up
late: duplicate payments, disputes, month-end gaps. On the other side, small businesses
write outgoing invoices by hand and get arithmetic errors and non-sequential numbers.

This project handles both directions with one rule in mind: an LLM is useful for reading
messy documents and questions, and dangerous anywhere it could change a number or take an
action. So the model reads and suggests; Python does the arithmetic; a human confirms.

## Rules

Code comments refer to these by number (for example "Rule 13").

1. **Money is `Decimal` in Python and `Numeric(14,2)` in Postgres, never float.**
   Quantities are `Numeric(14,4)`. Float drift would make the validator flag correct invoices.
2. **`app/services/validate.py` imports nothing from the AI layer.** Arithmetic, date and
   currency checks are plain Python (it only imports `datetime`, `decimal`, `typing`, `pydantic`).
3. **The extraction prompt forbids correcting arithmetic.** It must report the printed
   subtotal even when it is wrong; a model that "fixes" a mismatch hides the supplier error
   we are trying to catch.
4. **Outbound totals are computed in Python.** If the model proposes a total while drafting
   from text, it is thrown away and recomputed by `compute_totals()`.
5. **Invoice numbers are gapless and unique per tenant**, via a counter row locked with
   `SELECT ... FOR UPDATE`, never `COUNT(*) + 1`.
6. **Generated SQL is checked before it runs.** `sqlglot` parses it and the guard rejects
   anything that is not exactly one `SELECT`, touches a table outside the allowlist, or
   contains DDL/DML/`SET`/transaction statements. It injects a `tenant_id` filter and caps
   `LIMIT`. The query runs as `invoice_ro`, which only has `SELECT` and a 5 s `statement_timeout`.
7. **Row-level security on every tenant table.** Each policy compares `tenant_id` with
   `current_setting('app.current_tenant')`, set with `SET LOCAL` per transaction. This is the
   backstop if the guard misses something. Note: the main app connects as the table owner,
   which bypasses RLS; the policies protect the read-only agent connection.
8. **The agent makes two model calls:** one writes SQL, one explains the rows that actually
   came back. One call that writes SQL and the answer could state a number it never computed.
9. **No irreversible action without a person.** No payments, sending or external writes.
10. **Bounded repair loop.** If the model's JSON fails schema validation it gets at most two
    repair attempts, then the document goes to human review.
11. **Page budget.** PDFs over 5 pages are cut to the first 3 and last 2 pages (headers,
    line items and totals are usually there; the middle is often terms and conditions).
12. **Two duplicate checks.** A file whose SHA-256 the tenant already uploaded is not
    processed again; the API returns the existing document. After extraction,
    `(vendor_name, invoice_number)` catches the same invoice sent as a different file; that
    gets a `DUPLICATE_INVOICE` flag and goes to review.
13. **Every test passes with no API key.** The LLM provider is mocked in tests. A test that
    needs a live key is a bill, not a test.
14. **Secrets only in `.env`**, which is git-ignored.
15. **Inbound and outbound live in separate tables** (`invoices` vs `issued_invoices`).

## Inbound pipeline

`POST /documents` stores the file, records its SHA-256 and enqueues an ARQ job. The worker
(`app/workers/tasks.py`) then runs:

1. **Preprocess** (`app/services/preprocess.py`): page budget, PDF text layer per page.
2. **Extract** (`app/services/extract.py`): with an API key, `StructuredExtractor` asks
   Claude for JSON matching the `ExtractedInvoice` schema (with the repair loop); without a
   key, or if the provider fails, a regex extractor handles text PDFs.
3. **Validate** (`app/services/validate.py`): line totals, subtotal, subtotal + tax = total
   (0.02 tolerance for rounding), missing vendor/number, currency code, date sanity.
4. **Duplicate check** on `(vendor_name, invoice_number)`.
5. **Route:** errors, a duplicate, or confidence below `CONFIDENCE_THRESHOLD` (0.85) creates
   a review item; otherwise the invoice is marked complete. An `audit_log` row is written.

## LLM layer (`ailayer/`)

Kept separate from `app/` so the rest of the code doesn't know which provider is used.

- `router.py`: tries models in the fallback chain from `ai.yaml`, retrying transient errors
  with jittered exponential backoff (the SDK client has `max_retries=0` so retries aren't
  doubled).
- `budget.py`: before each call, sums this month's cost from the `llm_calls` table and
  refuses the call if it would pass the ceiling.
- `prompts.py`: loads versioned prompt files (`prompts/<name>/v<n>.md`) with YAML front matter.
- `structured.py`: parses the model's JSON into a Pydantic model and runs the repair loop.
- `ledger.py`: writes one `llm_calls` row per attempt, including failures, with tokens and cost.

## Data model

- Inbound: `documents`, `invoices`, `line_items`, `validation_flags`, `review_items`
- Outbound: `tenant_profile`, `invoice_counters`, `customers`, `issued_invoices`, `issued_line_items`
- System: `llm_calls`, `audit_log`, `chat_sessions`, `chat_messages`

All 14 tables have a `tenant_id` and an RLS policy (one Alembic migration).

## Why this stack

- **FastAPI + async SQLAlchemy:** the worker and API both wait on I/O (database, LLM), and
  Pydantic schemas double as the extraction contract.
- **Postgres instead of SQLite:** row-level security and `SELECT ... FOR UPDATE` are the
  two features the safety story depends on.
- **ARQ instead of Celery:** asyncio-native and small; one queue is all this needs.
- **No agent framework:** the pipeline is linear (preprocess → extract → validate → route),
  so plain functions are easier to test and explain.
