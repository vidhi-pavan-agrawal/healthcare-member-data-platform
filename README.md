<img width="1719" height="1044" alt="Screenshot 2026-12-19 at 5 39 51 PM" src="https://github.com/user-attachments/assets/6dd26523-9978-4fa1-9156-91b2c2d3163e" />
<img width="1728" height="1075" alt="Screenshot 2026-12-20 at 3 03 01 PM" src="https://github.com/user-attachments/assets/3b3b0622-e99c-4424-9c08-4ffc96ab8e22" />
<img width="1709" height="1037" alt="Screenshot 2026-12-20 at 3 02 45 PM" src="https://github.com/user-attachments/assets/b4d717e4-d504-4d94-a37f-eb101b5aec47" />
<img width="979" height="906" alt="Screenshot 2026-12-20 at 3 03 08 PM" src="https://github.com/user-attachments/assets/5f5d8193-e785-409f-9270-f09fb8a4f48b" />


# Coastal Bend Member Data Platform

Ingests paginated Coastal Bend ACO member exports and a recent-claims feed
into tenant-scoped **golden member records**, and serves them via a small
FastAPI service. Re-ingesting the same files is a no-op (no duplicate rows,
no double-counted runs). Built in Python 3.12 + FastAPI + PostgreSQL +
SQLAlchemy/Alembic + Redis/RQ, with a minimal React/TS/Vite admin view.

For a detailed, plain-language walkthrough of the data flow, merge rules,
APIs, deployment, and current limitations, see [architecture.md](architecture.md).

## Live deployment (Render)

- **API**: https://healthcare-mdm-api-test.onrender.com
  (`/healthz`, `/readyz`, `/docs`, `/v1/...`)
- **Admin SPA**: https://healthcare-mdm-admin.onrender.com
- Data is already ingested on boot (115 members / 8 claims for the
  `coastal-bend-aco` tenant). Both services are on Render's free tier, so
  the first request after a period of inactivity may take ~30-60s while the
  instance spins back up.
- Demo tenant API key (published only in the live Swagger UI at
  `/docs`, not duplicated here, so it stays in one place):
  open https://healthcare-mdm-api-test.onrender.com/docs and see the
  description banner at the top of the page. Admin endpoints need no key
  at all in demo mode (see "Demo-mode auth tradeoff" below).

## Quick start

```bash
cp backend/.env.example backend/.env    # optional: only needed if you run
cp frontend/.env.example frontend/.env  # uvicorn/vite directly (not via compose)
docker compose up --build
```

`docker compose up` already sets every env var itself (see
`docker-compose.yml`), so the `.env` files above are only needed if you
run the API with `uvicorn app.main:app` or the admin SPA with `npm run dev`
directly on your host instead of through compose. See
`backend/.env.example` and `frontend/.env.example` for every variable the
app reads, with comments.

This starts Postgres, Redis, runs Alembic migrations + the bundled-file
ingest once (`migrate` service), then starts the API (`:8000`), a worker
(background), and the admin SPA (`:5173`). The API itself *also* runs
migrations + idempotent bootstrap ingestion on every boot (see
`app/main.py` lifespan), so `docker compose up --build api` alone is enough
to get a fully seeded instance.

Default local credentials (dev only — overridden via env vars on deploy):

- Tenant API key: `dev-coastal-bend-key`
- Admin key: `dev-admin-key` (only enforced if `ADMIN_AUTH_REQUIRED=true` — see "Demo-mode auth tradeoff" below; the deployed demo runs with this unset, so admin/docs endpoints need no key)

```bash
curl -H "Authorization: Bearer dev-coastal-bend-key" http://localhost:8000/v1/members/priority
curl http://localhost:8000/v1/admin/summary   # no key needed in demo mode
open http://localhost:5173   # admin dashboard
```

### Running tests

```bash
cd backend
./.venv/bin/pip install -r requirements.txt
docker compose up -d postgres redis   # tests hit a real Postgres
./.venv/bin/pytest
```

Tests create/drop a disposable `healthcare_mdm_test` database; they never
touch the dev database.

### macOS-only dev note

RQ's default `Worker` forks a child process per job, which crashes on macOS
with `NSCharacterSet ... fork()` errors due to Objective-C runtime
fork-safety checks in native libraries pulled in by `psycopg`. This is a
macOS/Python multiprocessing quirk, not an app bug — it does not occur in
the Linux Docker images used for `docker compose` or Render. Work around it
locally with:

```bash
OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES python -m app.worker.run_worker
```

The in-process worker path (`RUN_WORKER_INPROCESS=true`, used by the single
Render web service) uses RQ's `SimpleWorker`, which runs jobs in a thread
without forking, and isn't affected.

## Endpoints

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/healthz` | Liveness, no dependencies checked |
| `GET` | `/readyz` | Checks DB + Redis connectivity |
| `GET` | `/metrics` | Prometheus exposition format |
| `POST` | `/v1/ingest` | Tenant auth. Enqueues the 4 bundled export files via RQ (idempotent: stable job IDs + file-hash short-circuit in the pipeline) |
| `GET` | `/v1/members/{member_key}` | Tenant auth. Golden record + derived care-gap status (from claims) |
| `GET` | `/v1/members?care_manager=&q=&page=&page_size=` | Tenant auth. Search/list |
| `GET` | `/v1/members/priority?limit=` | Tenant auth. Contact-eligible members ranked by risk tier + open-gap count |
| `POST` | `/v1/members/{member_key}/outcomes` | Tenant auth. Persists an outreach outcome; `409 contact_not_permitted` if `do_not_contact` or `deceased_date` is set |
| `GET` | `/v1/members/{member_key}/merge-history` | Tenant auth. Per-field merge audit trail: source, event_time, previous/new value, applied, reason — only persisted when a field actually changed |
| `GET` | `/v1/admin/summary` | **No auth (demo mode)**. Member/claim counts, run counts, open rejected count, merged-member count, pending duplicate-review count |
| `GET` | `/v1/admin/priority-breakdown` | **No auth (demo mode)**. Counts of contact-eligible, non-deceased members with open gaps, grouped by risk tier, care manager, preferred language, and tenant |
| `GET` | `/v1/admin/ingestion-runs` | **No auth (demo mode)**. Last 50 ingestion runs |
| `GET` | `/v1/admin/rejected-records` | **No auth (demo mode)**. Quarantined rows with reason codes |
| `GET` | `/v1/admin/duplicate-candidates?status=` | **No auth (demo mode)**. Candidate same-human pairs; defaults to `pending_review` (the actionable queue) |
| `POST` | `/v1/admin/duplicate-candidates/{id}/merge` | **No auth (demo mode)**. Admin confirms a Tier B pair is the same person and merges them |
| `POST` | `/v1/admin/duplicate-candidates/{id}/reject` | **No auth (demo mode)**. Admin confirms a Tier B pair is *not* the same person |
| `GET` | `/v1/admin/identity-merges?include_reversed=` | **No auth (demo mode)**. Full audit trail of merges: survivor/merged keys, tier, matched fields, reason, decided-by, and (if demerged) when/by whom |
| `POST` | `/v1/admin/identity-merges/{event_id}/undo` | **No auth (demo mode)**. "Demerge": reverses a wrong merge decision (see limitation below) |
| `POST` | `/v1/admin/identity-resolution/run?tenant_slug=` | **No auth (demo mode)**. Retroactive full re-scan for one tenant or all tenants; idempotent |
| `GET` | `/admin` | Unauthenticated HTML shell (fetches the JSON endpoints above client-side) |
| `GET` | `/docs`, `/redoc`, `/openapi.json` | **No auth.** FastAPI's interactive Swagger/ReDoc docs, left enabled for reviewers |

Tenant auth: `Authorization: Bearer <tenant-api-key>` (SHA-256 hash looked
up against `api_keys`; every query is additionally scoped by `tenant_id`).

> ⚠️ **Demo-mode auth tradeoff**: the `/v1/admin/*` endpoints, the `/admin`
> dashboard, and the API docs (`/docs`, `/redoc`, `/openapi.json`) are
> deliberately left **open with no authentication** on the deployed demo so
> graders/reviewers can explore everything with zero setup. This is
> controlled by `ADMIN_AUTH_REQUIRED` (default `false`) in
> `backend/app/config.py` / `app/auth.py::require_admin_key`. Admin data is
> read-only, cross-tenant aggregate counts (no PHI fields like name/phone
> are exposed by the admin endpoints), which is why this tradeoff was
> acceptable for the demo. **For a real deployment**, set
> `ADMIN_AUTH_REQUIRED=true` to restore the `X-Admin-Key` check, and
> consider disabling `docs_url`/`redoc_url`/`openapi_url` in `app/main.py`.
> Tenant-scoped member endpoints (`/v1/members/*`) are unaffected and
> always require a valid tenant `Authorization: Bearer <key>`.

## Assumptions

- **`member_key` is not a reliable one-row-per-human key.** We initially
  assumed it was (115 unique keys, no duplicates *across pages*), but
  manual review found real duplicate humans under **different**
  `member_key`s (e.g. "Cliff"/"Clifford" Castellano — same phone, birth
  year, sex, last name, only the first name differs via nickname). So the
  golden-record layer now does a second pass: **identity resolution**
  (see dedicated section below) collapses those into one golden record per
  human, on top of the existing per-`member_key` event-time-wins merge.
- **Claims have no reversal/claim-ID field.** `recent_claims.json` rows are
  deduplicated on the natural key `(tenant_id, member_key, code,
  service_date, received_date)`, since that's the only thing that
  identifies "the same claim" in this feed.
- **`open_gaps` on the member snapshot is a point-in-time worklist value,
  not something claims should silently rewrite.** A claim with
  `note == "closes_gap"` updates a separate `care_gap_status` table (only
  if that gap code is currently open for the member) rather than mutating
  the original snapshot — so the audit trail of "what the export said" vs.
  "what we've derived from claims since" stays intact.
- **Consent/deceased gating blocks writes, not just reads.**
  `metadata.json` says `POST /v1/outcomes` isn't implemented upstream and
  that opted-out/deceased members "must not be contacted." We read that as:
  don't let the API persist an outcome that implies contact happened for
  such a member — hence the `409`.
- **PHI never appears in logs or metrics.** structlog redacts PHI-bearing
  keys everywhere they appear in a log event; Prometheus labels are
  method/route-template/status only; the global exception handler returns
  an opaque `{"error": "internal_error"}` with no body/stack trace.

## Data issues found

- One member (`members_page_2.json`) has an empty-string `phone`.
- 8 of 115 members have `contact_prefs.do_not_contact: true`; 0 have a
  `deceased_date` in this particular export (the field and the gating logic
  are still exercised by tests with a synthetic deceased record).
- `recent_claims.json` has no claim ID, status, or reversal/void flag —
  idempotency relies entirely on the natural key above; a true reversal
  feed would need a real claim ID to handle correctly.
- 2 synthetic malformed records (used in tests/manual checks) exercise the
  quarantine path; in the real export, all 115 members and all 8 claims
  passed validation (0 rejected).
- **3 pairs of `member_key`s are actually the same human** (same phone,
  birth year, sex, last name — only a nickname/formal-name first-name
  difference): Cliff/Clifford Castellano, Mike/Michael Montalvo, and
  Margaret/Peggy Yarbrough. Confirmed by manual side-by-side inspection,
  not assumed — see "Identity resolution" below for how this is handled.

## Idempotency, resumability (crash recovery)

Three layers, so "re-ingest without duplicating" holds even across a crash
mid-file:

1. **Whole-file hash** (`sha256` of the raw bytes) stored on `ingestion_runs`.
   A prior *completed* run with the same hash for the same file short-
   circuits the whole call (`ingest_skipped_already_completed`).
2. **Chunked transactions with a checkpoint.** Records are processed in
   chunks of `INGEST_CHUNK_SIZE` (default 25), each chunk committed with an
   updated `last_chunk_index` on the run row. If the process crashes
   mid-file, a replay with the same file resumes from the next chunk rather
   than reprocessing from scratch (and doesn't skip, since the run isn't
   `completed` yet).
3. **DB-level unique constraints** on `source_members`, `members`, and
   `claims` make every individual upsert idempotent even if a chunk is
   replayed (e.g. the API process is killed after a chunk commits but
   before the checkpoint write, or a job is redelivered by the queue).

`POST /v1/ingest` additionally uses **stable RQ job IDs**
(`{tenant}:{kind}:{file}`), so re-triggering ingestion while a job is still
queued/running returns the existing job instead of enqueuing a duplicate.

## Identity resolution: one golden record per human

`member_key` turned out not to be a reliable 1:1 human identifier — the
export contains at least 3 cases of the *same person* appearing under two
different `member_key`s (nickname used on one page, formal name on
another). After every ingest, a best-effort pass blocks members by
**normalized phone number** and classifies each same-phone pair:

- **Tier A (auto-merge)**: phone + birth_year + sex match, and the names
  are identical or known nickname-equivalents (e.g. Mike/Michael,
  Cliff/Clifford, Peggy/Margaret). Nickname matching uses the
  [`nicknames`](https://pypi.org/project/nicknames/) package (a
  genealogy-derived lookup table) — this relationship **cannot** be
  derived from regex/substring/phonetic rules, since "Peggy" and
  "Margaret" share no characters; it's a naming-convention fact, not a
  spelling one.
- **Tier B (park for review)**: phone + birth_year match but something
  else (usually last name) doesn't — e.g. could be a different household
  member on a shared phone. Written to `duplicate_candidates` with
  `status=pending_review`; never auto-merged.
- **Ignored**: phone doesn't match, or the match signal is too weak.

The admin view exposes **two separate lists**, per the "definitely review"
vs. "already decided" distinction:

1. **Possible duplicates — needs review** (Tier B): an admin clicks
   **Merge** or **Reject**.
2. **Identity merges — what was merged and why** (Tier A, auto or
   admin-confirmed): shows survivor/merged keys, matched fields, and a
   **Demerge** button per row.

Survivor selection is deterministic (`pick_survivor`): most non-null
fields wins, then most recent `last_contact_at`, then the smaller
`member_key` — so re-running the scan never flips which key survives.
Every decision (auto or admin) writes an immutable `IdentityMergeEvent`
row (who/what/why), and the whole scan is idempotent: a `duplicate_candidates`
unique constraint on the pair means re-ingesting or re-running the scan
never reclassifies an already-decided pair.

**Known false-positive risk**: the phone+birth_year+sex+name rule can be
fooled by twins, multiple relatives sharing a household phone and
surname, or a reassigned/recycled phone number — full DOB or a second
identity anchor (e.g. SSN-last-4) would close this gap; not available in
this export. This is why ambiguous cases park for review instead of
auto-merging.

**Demerge limitation**: `POST /v1/admin/identity-merges/{id}/undo`
reverses the *identity decision* (un-flags the member, marks the pair
`rejected` so a future rescan won't redo it) but does **not** roll back
which field values were copied onto the survivor during the merge — that
history is visible in `/v1/members/{member_key}/merge-history` but isn't
automatically undone. Documented tradeoff, not a bug.

## Lumenfield bulk-SMS export

`POST /v1/exports/lumenfield-sms?batch_id=<id>[&format=csv|json][&suppress_days=7][&dry_run=true]` (tenant Bearer key required; the demo-mode admin bypass does not apply because the file contains phone numbers). `GET /v1/exports` lists runs; `GET /v1/exports/lookup/{client_ref}` maps a vendor reply back to a member.

**File columns (nothing else leaves the building):** `client_ref` (opaque HMAC), `mobile_e164`, `language`, `template_code` (`ACO_REMINDER_EN`/`_ES`), `batch_id`. No names, no gaps, no clinical data, no care-team name.

**Who is excluded (each counted once, first reason that applies, shown only in our manifest):** `deceased`, `do_not_contact`, `sms_opt_out`, `linked_record_restricted` (any merged or pending-duplicate record is opted out, DNC or deceased: most restrictive wins, evaluated at export time), `sms_consent_unknown` (sms flag missing: left out), `no_open_gap` (audience is members with an open CBP, GSD or BCS-E gap; internal filter, never sent), `unsupported_language` (only en/es templates exist; zh/ht/vi go to the call list), `invalid_phone`, `phone_shared_with_opted_out_member`, `phone_shared_between_eligible_members`, `recently_contacted`, `recently_exported`.

**Assumptions:** `sms:false` means no texting; a number tied to any opted-out/DNC/deceased member is never texted; two eligible members on one number are both skipped (cannot tell who it reaches); the vendor contract covers English and Spanish only.

**Batch identity:** `batch_id` is required and chosen by a person, never derived from a date. Same `batch_id` = same batch: re-running regenerates the same file (Lumenfield replaces that batch) and never suppresses its own recipients. A new id is a deliberate new batch; people exported under another batch within `suppress_days` are skipped.

**Concurrency:** the file is built in its own read-only REPEATABLE READ snapshot with no row locks, so lookups and ingestion continue during an export. Runs store counts and a file checksum only (no PHI).

Decision log: see `LUMENFIELD_DECISIONS.md`.

**Data issue found:** 61 of 109 active members share a phone number with someone else (26 numbers), none with the same surname or birth year, so these look like placeholder or mis-keyed numbers, not households. The shared-number rule therefore removes many people; see the per-reason counts in the manifest.

## Cut list (given the 140-minute budget)

- No dead-letter *re-processing* UI — rejected rows are visible and
  queryable (`/v1/admin/rejected-records`) but there's no retry-after-fix
  workflow.
- ~~No audit trail of *merges* beyond per-field provenance~~ — **built**:
  `merge_audit_events` logs every per-field merge decision (source,
  event_time, previous/new value, applied, reason) each time a value
  actually changes, exposed via `GET /v1/members/{member_key}/merge-history`.
  No-op decisions (field unchanged) are computed but not persisted, so
  idempotent re-ingestion doesn't grow the table.
- No worklist UI (explicitly out of scope per the brief) and no auth beyond
  static hashed API keys (no OAuth/JWT/rotation).
- No multi-instance/distributed worker coordination — a single worker
  (in-process thread or `docker compose`'s `worker` container) is assumed;
  RQ's at-least-once delivery + idempotent jobs make adding more workers
  safe, but it hasn't been load-tested.
- Free-tier Render Postgres expires after 30 days and the free Key Value
  instance is ephemeral — acceptable for this exercise, called out
  explicitly rather than silently relied upon.

## Architecture note — scaling to 5M records/tenant (≤300 words)

At 5M members/tenant, three things change from this build: ingestion volume,
query shape, and failure isolation.

**Queue + backpressure.** Today, `POST /v1/ingest` enqueues one RQ job per
file. At 5M records, each *page* of an export becomes its own job (already
the pipeline's chunking unit), fanned out across many workers reading from
a bounded queue. Backpressure comes from two places: (1) RQ/Redis queue
depth is monitored and `POST /v1/ingest` returns `429` once in-flight +
queued jobs exceed a configured ceiling, so a slow consumer doesn't let
unbounded memory build up in Redis; (2) each worker processes chunks (not
whole files) with its own DB connection from a bounded pool, so a burst of
jobs degrades to slower throughput rather than exhausting Postgres
connections. A dead-letter queue holds jobs that fail validation/DB writes
after N retries, surfaced the same way `rejected_records` is today.

**What Postgres gives up at this scale.** A single `members` table with a
`(tenant_id, member_key)` unique index comfortably indexes 5M rows per
tenant, but cross-tenant growth means partitioning by `tenant_id` (or
moving large tenants to dedicated schemas/instances) to keep autovacuum and
index bloat manageable, and to bound the blast radius of one tenant's
ingestion load. We give up: cheap cross-tenant aggregate queries (now need
fan-out or a read replica/warehouse), and strict read-your-writes
immediately after ingestion if we introduce a read replica for the
`/v1/members` search path (lookup-by-key can stay on the primary; search
can tolerate replica lag). The event-time-wins merge and per-field
provenance model is unchanged — it's O(1) per record and doesn't get more
expensive with table size, only with the number of *sources* per member.

## AI-usage note (≤150 words)

I have used AI to help with task breakdown after I have provided a detailed plan from stage 1 discussion. I have used AI tools for guidance on backend implementation, extensive frontend development and deployment of the website. I have also worked with AI for architecture review suggestions.
