# Interview notes: AP Invoice Engine

My own prep notes, so I can explain every part of this repo without opening the code.

## 30-second pitch

"It's an invoice backend for both directions: supplier invoices coming in and customer
invoices going out. An LLM reads the documents and turns questions into SQL, but it never
does arithmetic and never acts on its own. Totals are recomputed in Python with `Decimal`,
anything suspicious goes to a human review queue, and generated SQL passes an AST guard and
runs as a read-only Postgres role with row-level security. It's FastAPI, Postgres, Redis/ARQ
and Streamlit, with 114 tests that run without an API key."

## Key decisions and trade-offs

| Decision | Why | Cost / trade-off |
| --- | --- | --- |
| `Decimal` + `Numeric(14,2)` for money | Float drift would flag correct invoices | A bit more conversion code; JSON output still turns them into numbers |
| Validation never imports the AI layer | Arithmetic must be deterministic and testable | Duplicate schemas (`ExtractedInvoice` vs `InvoiceValidationData`) |
| Prompt forbids fixing arithmetic | The job is to *catch* supplier mistakes | Model output has to be validated anyway |
| Two-call agent (SQL, then explain rows) | The explanation can only use numbers that came back from Postgres | Twice the latency and tokens per question |
| sqlglot guard **and** RLS | The guard is a heuristic; RLS is enforced by the database | Two places to keep in sync with the schema |
| Counter row + `SELECT ... FOR UPDATE` | Gapless numbering is a legal requirement for invoices in many countries | Issuing serialises per tenant/series |
| ARQ worker for extraction | Upload returns 202 immediately; slow LLM calls don't block the API | Needs Redis; the UI polls for results |
| Offline fallbacks (regex extractor, keyword SQL) | Tests and demos run without a key or network | Fallbacks are much weaker than the model |
| No LangChain / agent framework | The flow is linear; plain functions are easier to test | I wrote the retry/budget/repair code myself |

## Modules in two minutes each

**`app/services/preprocess.py`** computes the SHA-256 of the upload (used for duplicate
uploads) and, for PDFs, reads the text layer page by page. If a PDF has more than 5 pages it
keeps pages 1-3 and the last 2, because headers and totals are there and the middle is often
terms and conditions. Images are not OCR'd: their bytes are decoded as text, the extractor
finds nothing, confidence is low, and they land in review. That's the biggest gap.

**`app/services/extract.py` + `ailayer/structured.py`** turn text into an `ExtractedInvoice`.
With a key, `StructuredExtractor` renders the versioned prompt, calls the router, pulls the
JSON out of the reply (handles ```json fences), validates it with Pydantic, and on failure
sends a repair prompt containing the validation error, at most twice. Without a key, a regex
extractor handles text PDFs. Confidence is a fixed value per path (0.95 first try, 0.80 after
repair, 0.92/0.75 for regex), so it's a routing signal, not a probability.

**`app/services/validate.py`** checks each line (`qty × unit_price` vs `line_total`), the sum of
lines vs subtotal, and subtotal + tax vs total, all with a 0.02 tolerance for rounding. It also
flags a missing vendor or invoice number, an invalid currency, future or very old dates, and
a due date before the invoice date. It returns flags with severities; the worker decides routing.

**`app/workers/tasks.py`** is the pipeline: preprocess → extract → validate → logical
duplicate check on `(vendor_name, invoice_number)` → persist invoice, lines and flags → if
there are errors, a duplicate, or confidence < 0.85, create a review item → audit log row.
Each DB step sets `app.current_tenant` first.

**`app/services/agent/sql_guard.py`** parses generated SQL with sqlglot (Postgres dialect):
exactly one statement, root must be a query, no Insert/Update/Delete/DDL/`SET`/transaction
nodes anywhere in the tree, every physical table in an allowlist (CTE names are skipped),
a `tenant_id` literal that doesn't match the caller raises, the caller's own tenant filter is
always ANDed on, and `LIMIT` is added or capped at 200.

**`app/services/agent/query_agent.py`**: call 1 writes SQL, the guard cleans it, it runs on
the read-only engine with the tenant set, call 2 explains only those rows. Without a key it
uses keyword-matched SQL templates and a template explanation.

**`app/services/issuing/`**: `numbering.py` makes sure the tenant's counter row exists
(`INSERT ... ON CONFLICT DO NOTHING`), locks it `FOR UPDATE`, increments it and formats the number; `totals.py` does all outbound math in `Decimal` with
`ROUND_HALF_UP`; `draft_from_text.py` lets the model fill fields from a sentence and then
throws away any totals it suggested; `pdf.py` renders an A4 PDF with reportlab.

**`ailayer/`** is provider-agnostic plumbing: the router walks the fallback chain
(`claude-sonnet-5-5` → `claude-haiku-5-5`) with jittered exponential backoff on transient
errors; `budget.py` sums this month's `llm_calls.cost_usd` before each call and refuses if it
would reach the ceiling; `ledger.py` records every attempt with tokens and cost.

**`app/api/insights.py`**: plain SQL aggregates (spend by vendor and currency, monthly trend,
price drift across ≥3 invoices, duplicates, aging buckets, vendor error rate). No LLM involved.

## Bugs I found and fixed while cleaning this up

Good stories for "tell me about a bug":

1. **The UI didn't work on a fresh clone.** `.gitignore` had the template rule `lib/`, which
   silently ignored `ui/lib/`, so the API client was never committed. Fix: anchor it as `/lib/`.
2. **Every page crashed with a circular import.** `streamlit run ui/app.py` puts `ui/` first on
   `sys.path`, so `import app` found `ui/app.py` instead of the backend package. Fix: delete
   the launcher and run `ui/Home.py`.
3. **The insights charts were always empty.** The page read keys like `"vendors"` and
   `"trend"`, but every endpoint returns `"items"`. Tests covered the API, not the UI, so
   nothing caught it. Lesson: a smoke test that opens the UI would have.
4. **The evaluation report was meaningless.** When a regex missed, the script fell back to the
   ground-truth value, and line items were copied from ground truth, so it reported 100%. I
   rewrote it to measure only the validator and a no-fallback text baseline.
5. A Pydantic model declared `tax_rate` twice (ruff `PIE794`); the second one silently won.
6. The config pointed at retired Claude 3.x model IDs and sent `temperature`, which current
   models reject. Moved to current models and removed it.
7. **The SQL guard could be talked out of its tenant filter.** It only injected the filter if
   no `tenant_id` column appeared in the WHERE clause, so `tenant_id IS NOT NULL` or
   `tenant_id = '<mine>' OR 1=1` skipped it. RLS caught it anyway; the guard now always ANDs
   the caller's tenant on, with a regression test.
8. **A flaky concurrency test was a real race.** `test_concurrent_invoice_numbering_gapless`
   failed about 3 runs in 8: on a tenant's first invoice, ten requests found no counter row,
   all tried to insert it, and the unique constraint rejected the rest. Fixed with
   `INSERT ... ON CONFLICT DO NOTHING` before the lock; 8 of 8 runs pass now. Those tests also
   need a real Postgres, so CI's test job now has a Postgres service.

## Likely questions

**Why not let the LLM compute totals? It's good at arithmetic now.**
Because "usually right" isn't acceptable for money, and because the point is to detect when
the *supplier's* printed numbers are wrong. If the model fixes them, we lose that signal.

**How do you stop text-to-SQL from leaking another tenant's data?**
Three layers: the guard (single SELECT, allowlist, tenant filter), a read-only role with a 5 s
timeout, and RLS policies keyed on `app.current_tenant`. The layers matter: the guard used to
skip injection whenever the WHERE clause mentioned `tenant_id`, so `WHERE tenant_id IS NOT
NULL` got through unfiltered. RLS still blocked it (as `invoice_ro` with no tenant set,
`SELECT count(*) FROM invoices` returns 0), and now the guard always ANDs its own filter on.

**Does RLS protect the main app too?**
No, and I say so in the README. The app connects as the table owner, and owners bypass RLS
unless the table has `FORCE ROW LEVEL SECURITY`. The fix is a separate non-owner app role.

**What happens if two requests issue an invoice at the same time?**
Both lock the same counter row with `SELECT ... FOR UPDATE`; the second waits until the
first commits, then sees the incremented value. The tricky case is a tenant's very first
invoice: there is no row to lock yet. The code first runs `INSERT ... ON CONFLICT DO NOTHING`
so the row always exists, then locks it. (It used to select-then-insert, which raced; see bug 8.)

**How do you test LLM code without paying for calls?**
The provider is behind an interface, and tests pass a mock provider that returns canned
responses or raises specific errors, so retries, fallbacks, the repair loop and budget checks
are all tested deterministically. The live API path itself isn't covered, which I list as a
limitation.

**How would you add scanned invoices?**
Render pages to images (pdf2image is already a dependency), send them as image blocks to a
vision-capable model, and keep everything after extraction the same. The provider adapter
already supports image content; the pipeline just doesn't pass images yet.

**Why is confidence not real?**
It's a fixed number per extraction path. A better signal would be agreement between two
extraction passes, or whether the validator passed, per field.

**`SET LOCAL app.current_tenant = '{tenant_id}'` is an f-string. Isn't that SQL injection?**
The value is a `uuid.UUID` parsed by FastAPI from the header, so it can only contain hex and
dashes. It would still be cleaner as `SELECT set_config('app.current_tenant', :tid, true)`
with a bound parameter.

**What would you do next?**
OCR/vision for scans, real auth with a tenant claim, a non-owner app role with forced RLS, and
an evaluation set of real (anonymised) invoices that exercises the LLM extractor.
