# CBSE Updates AI Agent & Approval Portal

A standalone app for Okie Dokie. It watches official CBSE circular pages, reads each PDF, drafts a
principal-friendly briefing, stores everything in its own database, emails the approver, and sends
**only approved** content to the Academic App API (mock by default).

```
CBSE pages ──fetch 9 AM / 5 PM IST──▶ new / revised PDF? ──▶ extract text (+scan check)
      ──▶ Claude drafts briefing ──▶ verify dates & numbers against the PDF text ──▶ Pending Approval
      ──▶ one consolidated email ──▶ admin reviews / edits / approves ──▶ publish adapter (mock | http)
      ──▶ Published only when the API confirms
```

No ERP code, database or school data is used.

## Stack and why

| Part | Choice | Why |
|---|---|---|
| Backend + UI | Python 3.13 (tested), FastAPI, server-rendered Jinja2 | One process, no front-end build, works well on a phone |
| Database | SQLite (dev), PostgreSQL (prod) via SQLAlchemy | Same code; Postgres for backups and concurrency |
| Scheduler | APScheduler cron in the app + database lock | No extra service; the lock stops overlapping runs. Or use `python -m app.cli monitor` from system cron |
| PDF | pdfplumber, pdftotext fallback, Tesseract OCR for scanned pages | Text with page numbers, so every date can be traced to a page |
| AI | Claude (`claude-opus-5-6`) with JSON-schema output, PDF sent as a document | Claude reads scanned pages and annexures itself; schema keeps output structured |
| Email | Test mode (saved, never sent) or SMTP | Safe by default |

## Quick start

```bash
pip install -r requirements-dev.txt
cp .env.example .env
python -c "import secrets;print(secrets.token_urlsafe(48))"   # paste as SECRET_KEY
python -m app.cli hash-password                                # paste as ADMIN_PASSWORD_HASH
set -a; . ./.env; set +a
uvicorn app.main:get_app --factory --port 8000
```

Open http://localhost:8000, sign in, press **Fetch now** (or wait for 9 AM / 5 PM IST).
`python -m app.cli check-sources` shows what each official page parses into, without saving anything.

### Demo with synthetic circulars

Where the CBSE sites can't be reached (most non-Indian servers), demo mode serves a fake listing
page and PDFs stamped "NOT ISSUED BY CBSE" to show the whole flow:

```bash
DEMO_MODE=true SOURCES_ENABLED=demo BASE_URL=http://127.0.0.1:8000 python scripts/demo.py
DEMO_MODE=true SOURCES_ENABLED=demo BASE_URL=http://127.0.0.1:8000 uvicorn app.main:get_app --factory --port 8000
# then "Fetch now"; later: python scripts/demo.py --revise  and fetch again to see a revision
```

The fixtures cover a normal circular, a Hindi copy, a duplicate link, a scanned (image-only) PDF,
a two-page circular with an annexure and a prompt-injection line, a corrigendum, and an old item
outside the 30-day lookback.

## Statuses

`Pending Approval → Approved → Published`, plus `Rejected`, `Publication Failed`, `Superseded`, `Withdrawn`.

* Approval binds to one draft revision. Editing after approval resets it to Pending.
* "Published" is set only when the API answers 200/201. Delivery attempts are logged separately.
* A revised PDF of a known circular creates a new document version and returns it to Pending.
* A withdrawal notice marks the referenced circular Withdrawn if it was never published; if it was
  published, the original is flagged and the withdrawal goes through approval like any update.
* A corrigendum, extension or amendment is linked to the original, and the original is flagged.

## Accuracy safeguards

* PDF text is passed to the model as untrusted data inside tags; the system prompt says so.
* Every deadline must carry the exact quote and page. The app re-checks that the date **and** quote
  appear on that page. Anything it can't find is marked "not found" and flagged.
* Circular number and issue date are checked against the text and the listing page; mismatches are flagged.
* Scanned pages (no text layer) are listed in the flags so you check them in the PDF.
* Approving a draft with flags needs an explicit "I checked the flagged items" tick.
* Without an API key, a rules-only draft is produced and clearly labelled; it never writes a summary.

## Publication safety

* `PUBLISH_MODE=mock` by default; `http` also needs `PUBLISH_REAL_ENABLED=true` and `PUBLISH_API_URL`.
* `publicationId = externalId-r<revision>` is sent as the `Idempotency-Key` header, so one approval
  can't create two records on a receiver that honours the key.
* A per-circular lock blocks two concurrent publishes.
* Connection refused and HTTP 429/503 are retried automatically (twice). Timeouts, 202, 409 and other
  5xx are "uncertain": not published, not retried automatically; retry by hand after checking.
* Adapt `build_payload()` in `app/publisher.py` when the real contract arrives. The JSON preview on
  each circular page shows the exact payload.
* Settings → Mock Academic App API lets you force success, 400, 500, 503, 202 or "timeout after receipt".

## Tests

```bash
python -m pytest -q
```

34 tests, including parser checks on the real CBSE listing pages captured on 29 Dec 2026, and: duplicates across links/sources/languages, re-runs without duplicate emails, revisions,
scanned PDFs, corrigendum and withdrawal handling, deadline tracing, invented-deadline detection,
conflicting dates, AI refusal fallback, prompt-injection text, approval, rejection, stale-form
protection, edit-after-approval, failed/uncertain/503 delivery, duplicate-publish protection,
publish lock, real delivery switched off, login/CSRF/throttling, review links that never approve,
and the mock API token.

## Known limits

* Live results and accuracy checks are in LIVE_VALIDATION.md. Examination PDFs are scanned images:
  install Tesseract (the Dockerfile does) or numbers and deadlines can't be read without AI.
* Examination circular numbers come from OCR and can be noisy; they are flagged for checking.
* Text rules find dates next to deadline wording only; Claude (with a key) is needed for summaries.
* A Hindi-only circular with no circular number can't be matched to its English copy automatically.
* One admin account; login throttling is in memory (put a rate limit on the reverse proxy too).
* `claude-opus-5-6` needs 30-day data retention on the Anthropic account; use `claude-opus-5-5` under zero data retention.

See DEPLOYMENT.md for hosting.

## AI key and summaries

- **Turning AI on.** Set `ANTHROPIC_API_KEY`, or point `ANTHROPIC_API_KEY_FILE` at a secret file (Docker or Kubernetes secret). Without either, AI is off and the text-rule extractor writes the drafts.
- **Where the key is never shown.** It does not appear in the settings page, logs, the database or the snapshot.
- **What gets sent.** With `LLM_SEND_PDF=auto` (the default), only scanned pages go to Claude as a PDF subset. Text pages go as extracted text.
- **The 29 Dec 2026 drafts.** The drafts for the 11 live circulars were written in-session by Claude, using this app's prompt and schema. No API call was made. They were then passed through the same verification step (`finalize`), and each one is labelled as an in-session draft. See `data_review/insession_summaries_2026-12-29.json` and `scripts/load_insession_summaries.py`.
- **Cost.** See `COST_ESTIMATE.md`.
