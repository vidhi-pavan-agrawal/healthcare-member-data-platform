# How this system works, in plain language

## 1. The whole idea

Imagine an office receiving several lists of members. The office wants one
useful, up-to-date card for each person, instead of a pile of confusing lists.

This application does that:

```text
Member export files --> Check rows --> Match member IDs --> Merge fields
                                                               |
                                                               v
                                                        PostgreSQL
                                                        golden records
                                                               |
                                                  +------------+-----------+
                                                  |                        |
                                                  v                        v
                                              Member API             Admin dashboard
```

A **golden record** is our current best version of a member's information.
It is not a guarantee that every upstream value is correct; it is the version
selected by our merge rules.

The current bundled data contains 115 members and 8 claims. The application
does not send SMS messages or make phone calls.

## 2. Who does what?

| Part | Simple explanation | Actual technology |
| --- | --- | --- |
| API | The reception desk: accepts requests and returns answers | Python + FastAPI |
| Validator | Checks that an incoming row has the required shape | Pydantic |
| Queue | A waiting list of ingestion jobs | Redis + RQ |
| Worker | Picks up a job and does the ingestion work | Python worker |
| Database | The durable filing cabinet | PostgreSQL |
| Database helpers | Read and update the filing cabinet | SQLAlchemy |
| Migrations | Keep the filing cabinet's structure up to date | Alembic |
| Dashboard | Shows counts, progress, and problems | React + TypeScript + Vite |
| Container | Packages the application so it runs consistently | Docker |
| Hosting | Runs the deployed services | Render |

**Redis is not where we keep member records.** PostgreSQL holds the durable
data; Redis holds temporary job information.

## 3. Where does the input come from?

Today, `POST /v1/ingest` is a **start button**, not a file-upload endpoint.
It takes no request body. It reads these four known files from `DATA_DIR`:

```text
members_page_1.json
members_page_2.json
members_page_3.json
recent_claims.json
```

The first three are pages of the member export. The fourth is the claims
feed. `metadata.json` describes the feed and its rules; it is not an
ingestion job.

Locally, Docker Compose mounts the repository's `data/` directory. In the
deployed backend image, the bundled files are packaged with the application.
The service does not currently fetch pages from an upstream member API.

### What happens after pressing the start button?

1. FastAPI checks the caller's tenant API key.
2. It creates or reuses an RQ job for each file.
3. It returns HTTP `202` with a `queued` list containing filenames and job IDs.
4. The worker reads the files and writes the results to PostgreSQL.

**`202` means the work was accepted, not that ingestion succeeded.**
The admin run list shows whether processing completed or failed.

Jobs use an ID based on tenant, file kind, and filename. If a matching job
is already queued or running, the endpoint normally returns that job rather
than adding another. This is a convenience check, not an atomic guarantee
against simultaneous requests.

## 4. How does the service know whose data it is?

A **tenant** is an organization with its own data.

For member endpoints and ingestion, the caller sends:

```text
Authorization: Bearer <tenant-api-key>
```

The service hashes the key with SHA-256 and finds the matching tenant in
the database. Member queries then include that tenant's ID.

Think of it as finding the correct organization's drawer before looking
for a member card. The same `member_key` in another drawer is a different
database identity.

The isolation boundary is application-level filtering by `tenant_id`;
this implementation does not use PostgreSQL row-level security.
Admin endpoints intentionally provide cross-tenant operational information.

## 5. What happens to one member row?

### Check the row

The validator checks required fields and types, including a non-empty
member key and names, an integer risk tier, and a plausible birth year
between 1900 and the current year (computed when validation runs, not a
hardcoded future year — this was previously a bug: an earlier version
allowed birth years up to 2100, which would have accepted people born in
the future; it's fixed to use `date.today().year` as the upper bound).

A row that fails validation goes into `rejected_records`, with its reason
and source. Other valid rows can continue processing.

A malformed JSON file or invalid page wrapper can fail the whole job
before an ingestion-run row is created. Not every failure therefore appears
as a rejected row.

### Keep the source version

The system saves the raw member row in `source_members`, including unknown
fields. This is the latest retained source version for that member and
source, not a complete archive of every version ever received.

### Find the member

Identity is based on:

```text
tenant_id + member_key
```

There is no fuzzy matching by name, phone number, or birth year. Two different
member keys are not automatically combined, even if their names match.

### Choose each field

The merge works field by field. The incoming page's `snapshot_date` is the
event time for its member values.

| Situation | Decision |
| --- | --- |
| No golden record exists | Create it from the incoming row |
| Incoming event time is newer | Replace that field |
| Existing field has no recorded event time | Use the incoming field |
| Incoming event time is older or equal | Keep the existing field |

For example, a phone value from a June 12 snapshot replaces a phone value
from June 10. A June 9 snapshot cannot replace it afterward.

A newer empty phone becomes `null`; the rule does not automatically keep
an older non-empty value.

**Important limit:** timestamps are compared as strings, so the feed needs
consistent, sortable date formats. Equal-time conflicting values keep
whichever value was already stored. There is no source-ranking tiebreaker
yet, so do not assume equal-time conflicts are independent of arrival order.

### Worked example: one member, several snapshots

These are made-up values, not real member data. Every row below belongs to
the same tenant and member key, `DEMO-001`.

Start with a June 10 snapshot:

```text
snapshot_date: 2026-06-10
phone:        PHONE-A
care_manager: Manager A
risk_tier:    2
open_gaps:    [GAP-A]
```

There is no existing member card, so the system creates one. Each selected
field gets June 10 provenance and the reason `initial_golden_record`.

Now a June 12 snapshot arrives:

```text
snapshot_date: 2026-06-12
phone:        PHONE-B
care_manager: Manager A
risk_tier:    3
open_gaps:    [GAP-A, GAP-B]
```

| Field | Existing value | Incoming value | Result |
| --- | --- | --- | --- |
| Phone | `PHONE-A` | `PHONE-B` | Replace with `PHONE-B` |
| Care manager | `Manager A` | `Manager A` | Same value; provenance advances to June 12 |
| Risk tier | `2` | `3` | Replace with `3` |
| Open gaps | `[GAP-A]` | `[GAP-A, GAP-B]` | Replace the whole list |

The changed values win because June 12 is newer. This does not combine gap
lists or choose the highest risk tier ever seen: it takes the newer
snapshot's value, even if that value is a lower risk tier or a shorter list.
Fields are considered individually, but all fields in this incoming row use
the same page snapshot date.

An example persisted audit event for the phone is:

```json
{
  "field_name": "phone",
  "source": "lumenfield_members_export",
  "event_time": "2026-06-12",
  "previous_value": "PHONE-A",
  "new_value": "PHONE-B",
  "applied": true,
  "reason": "newer_event_time"
}
```

The unchanged care-manager value gets updated provenance but no persisted
audit event, because the proposed and previous values are equal.

Now suppose a delayed June 9 snapshot proposes `PHONE-OLD`. The golden phone
stays `PHONE-B`. The differing proposal can appear in merge history with:

```text
previous_value: PHONE-B
new_value:      PHONE-OLD
applied:        false
reason:         kept_existing_newer_or_equal_event_time
```

Here, `new_value` means **proposed value**, not the value now on the card.

If another June 12 snapshot proposes `PHONE-C`, the existing `PHONE-B`
also stays: equal time does not replace it. If a June 13 snapshot has an
empty phone, the selected phone becomes `null`, because newer wins even
when the new value is empty.

Finally, ingesting exactly the same completed file again skips the file
entirely. It does not repeat these field decisions.

## 6. How can we explain a merge later?

There are two kinds of evidence:

**Field provenance** says which source and event time supplied the currently
selected value, and when it was selected.

**Merge history** records proposed old/new values, source, event time,
ingestion run, whether the proposal was applied, and the reason.

You can read it through:

```text
GET /v1/members/{member_key}/merge-history
```

The persistence filter saves events only when the proposed value differs
from the previous value. This can include an **unapplied** proposal from an
older snapshot; check `applied`, not just `new_value`, to know what actually
changed. Identical-value proposals are omitted.

These records can contain personal information. They belong behind tenant
authentication, not in public logs.

## 7. What happens to claims?

A claim is separate evidence about care received. This feed has no claim ID,
so the service identifies a claim using:

```text
tenant_id + member_key + code + service_date + received_date
```

An existing claim with that combination is not inserted again.

When a newly inserted claim says `note == "closes_gap"` and that code is
open on the member snapshot, the system writes a separate closed status
to `care_gap_status`.

It does **not** erase that code from the member's original `open_gaps`.
Member lookup returns both the snapshot and derived care-gap information.
The priority endpoint still uses snapshot gaps, not the derived closures.

Currently, closure processing happens only for newly inserted claims.
Claims arriving before their member exists do not get automatically
reconciled later; that needs additional handling for more flexible feeds.

## 8. Why does pressing ingest twice not create duplicate members?

The system has several layers:

| Layer | What it does |
| --- | --- |
| Job check | Normally reuses a matching job already in flight |
| File fingerprint | Computes SHA-256 of the file content and skips a matching completed run for that tenant/source |
| Database uniqueness | Prevents duplicate member identities and duplicate natural-key claims |
| Merge rules | Prevent older or equal-time snapshots from replacing selected fields |

An unchanged, previously completed file is skipped before processing rows.
It does not create another completed run or another set of merge events.

This does not mean every operation is universally idempotent. In particular,
posting the same outreach outcome twice currently creates two outcome rows.

## 8b. Two different IDs, same human — how identity resolution works

A `member_key` identifies a source record, not necessarily a unique
human. One person can appear under two different keys, with a nickname
in one row and a formal name in the other. Matching phone, birth year,
sex, and last name can provide evidence for an identity merge.
All examples in this section are fictional and are not copied from the
member JSON exports.

**How the computer decides "these two rows are probably the same
person"** (plain-language version): after every ingest, it groups all
members by phone number (cleaned of dashes/spaces — a "phone fingerprint").
Within a group that shares a phone number, it compares pairs:

- If phone **and** birth year **and** sex **and** the first name is either
  identical or a known nickname of the other (Mike↔Michael, Cliff↔Clifford,
  Peggy↔Margaret — using a lookup table of real nicknames, since
  "Peggy" and "Margaret" don't share any letters, so no clever text-matching
  trick can discover that relationship; it's a naming-history fact, not a
  spelling one) → **confident enough, merge automatically.**
- If phone and birth year match but, say, the last name is different
  (could be two different relatives sharing one household phone) →
  **not confident enough — park it on an admin's "please look at this"
  list instead of guessing.**
- If even the phone doesn't match → ignore, unrelated people.

**Worked example** (made-up values, not member export data):

```
Row A: DEMO-001  "Robert" Example  phone PHONE-A  born YEAR-A  sex SEX-A
Row B: DEMO-002  "Bob"    Example  phone PHONE-A  born YEAR-A  sex SEX-A
                 ^^^ only this differs, and it's a nickname
```

`PHONE-A`, `YEAR-A`, and `SEX-A` are explanatory placeholders, not valid
API input values. The two fictional rows share a last name and matching
phone, birth year, and sex; Robert/Bob illustrates nickname equivalence.

The system picks one row to be the "survivor" (the one that keeps its
`member_key` and shows up in search results) using simple, repeatable
tie-breakers: whichever row has more filled-in fields wins; if that's a
tie, whichever was contacted more recently; if still tied, the
alphabetically-smaller ID. It then copies across the best field by field
(same "newest `event_time` wins" rule as section 6) and flags the loser
row as merged-away. Every single decision — which two rows, why, which
fields were compared, who/what decided it — is written to a permanent
`identity_merge_events` log row, so an admin can always ask "why did
these two become one?" and get a real answer.

**What if it guessed wrong?** An admin can click "Demerge" on that log
row. This un-merges the two member_keys (the loser goes back to being its
own independent record) and marks the pair so the system won't
immediately re-merge them on the next scan. One honest limitation: demerge
undoes *the decision*, but it does not un-copy the field values that were
already copied onto the survivor during the merge — think of it like
undoing "these two people are the same" but not automatically rewinding
every edit that followed from that belief.

**What if two things could look the same but aren't?** Twins, a parent
and child sharing one home phone number, or a phone number that got
reassigned to a new person years later could all trick this rule into
thinking two different humans are one. That's exactly why the "not
fully confident" bucket exists instead of auto-merging everything — a
human makes the final call on those.

**Why doesn't ingesting the same file twice create double merges?** Same
idea as section 8: every candidate pair is recorded once (a pair can't be
recorded twice — the database won't allow it), so re-running the scan (or
re-ingesting the same file) skips pairs that already have a decision and
only looks at genuinely new pairs.

## 9. What if the worker crashes halfway through?

Rows are processed in batches of `INGEST_CHUNK_SIZE`, which defaults to 25.
Each batch commits its data and progress together.

A **transaction** is an all-or-nothing save:

```text
Batch 1 saved
Batch 2 saved
Batch 3 interrupted --> Batch 3's uncommitted work rolls back
```

PostgreSQL retains the already committed batches.

**Current implementation detail:** although a last-batch checkpoint is
stored, retry does not read it to jump to the next batch. It creates a new
run and replays the file from the beginning. Member and claim uniqueness
make replay safe against duplicate identities, but rejected-row entries
and some differing-value audit proposals can repeat across failed attempts.
This is replay-based recovery, not true checkpoint-resume.

RQ jobs currently have no automatic retry policy (`retry=None`). Re-trigger
ingestion to retry failed work. If temporary Redis queue state is lost,
re-triggering also recreates jobs; the PostgreSQL records remain.

### What if two workers try to process the same chunk?

**There is no chunk queue today.** RQ holds one job per file. The worker
that receives that job processes its chunks in order inside Python.

```text
Redis queue
  |
  +--> Worker A reserves members_page_1.json
  |      --> chunk 0 --> chunk 1 --> finish
  |
  +--> Worker B reserves members_page_2.json
         --> chunk 0 --> chunk 1 --> finish
```

Both workers have a "chunk 0", but those are different chunks in different
files. RQ normally removes/reserves a queued entry atomically through Redis:
two workers polling together do not both receive the same single queue entry.
One gets it; the other gets another entry or waits.

**Reservation is not an exactly-once guarantee.** Duplicate enqueue races,
recovery/re-delivery, or overlapping files can still cause repeated work.
The application's file-hash check is also not a lock: two executions can
both check before either has recorded completion.

If overlapping processing does happen, the protections are:

| Protection | What it guarantees or helps with | What it does not guarantee |
| --- | --- | --- |
| Unique member key per tenant | Two workers cannot create two golden rows for that identity | Every concurrent update will select the correct newest value |
| Unique natural-key claim | The same logical claim cannot be inserted twice | All derived care-gap work is reconciled |
| Source-member upsert | For the same tenant/source/member, PostgreSQL normally serializes competing writes through its row lock until the transaction ends | A general lock covering different sources, API outcome writes, or an entire chunk |
| Batch transaction | A batch's writes and progress commit together or roll back together | Exclusive ownership of that batch across workers |

The source-member write happens before reading and merging the golden
member. For the current same-source feed, that row lock helps a second
worker wait and then read the first worker's committed result. This is an
implicit database effect, not an explicit distributed chunk-claim protocol.

There is **no application-level chunk lease, per-member advisory lock, or
version check on the golden-record update**. Writers that do not share that
source-row lock are not fully coordinated. For example, a future second
source could read an old golden value, another source could save a newer
one, and the first writer could then save its stale merge result. The
golden upsert prevents duplicate rows but does not re-check event time
inside its conflict update.

The safe conclusion is: **normal queue polling avoids handing the same
entry to both workers; the database prevents duplicate identities; full
concurrent merge correctness is not guaranteed for every writer.**

For a future design with chunk jobs, we would need an explicit ownership
record keyed by tenant, source/file fingerprint, and chunk index. A worker
would atomically claim it, use an expiring lease with an ownership/version
token, and commit progress only while still owning it. Per-member locking
or conditional versioned writes would also protect overlapping members
across different chunks. Retrying would still need idempotent writes; a
lease alone does not make processing exactly once.

These are design improvements only, not features already implemented.

## 10. How do users read and update records?

| Endpoint | Plain-language purpose |
| --- | --- |
| `GET /v1/members/{member_key}` | Read one member and derived care gaps |
| `GET /v1/members?care_manager=...` | List members for an exact care-manager value |
| `GET /v1/members?q=...` | Search first or last names |
| `GET /v1/members/priority` | Read the prioritized member list |
| `POST /v1/members/{member_key}/outcomes` | Record an outreach result |
| `GET /v1/members/{member_key}/merge-history` | Explain merge proposals and decisions |

Search results are paginated. A missing member returns `404`.
Missing or invalid tenant credentials return `401`.

### Priority is a sorting rule, not an AI prediction

The priority list includes members who:

1. Have not opted out with `do_not_contact`.
2. Have no recorded deceased date.
3. Have at least one open gap in the snapshot.

It sorts by risk tier descending, gap count descending, and record update
time ascending. Default limit: 50; maximum: 200.

### Outreach outcomes are a separate write

The outcome request accepts `outcome` plus optional `channel`, `note`,
`actor`, and `occurred_at`. It stores an `outreach_outcomes` row and updates
the member's last-contact fields.

Opted-out or deceased members are blocked with `409 contact_not_permitted`.
Channel-specific phone/SMS permission is stored, but is not separately
enforced by this endpoint today. Recording an outcome does not send a message.

Outcome writes also do not update field provenance, so they are not yet
integrated into the snapshot merge's event-time protection.

## 11. What is in the database?

| Table | What it holds |
| --- | --- |
| `tenants` | Organizations |
| `api_keys` | Hashed tenant credentials |
| `source_members` | Latest retained raw member data per source |
| `members` | Golden member records and selected-field provenance |
| `claims` | Deduplicated claim evidence |
| `care_gap_status` | Derived care-gap status |
| `ingestion_runs` | File fingerprints, status, counts, and progress |
| `rejected_records` | Invalid rows and review information |
| `merge_audit_events` | Differing-value merge proposals and decisions |
| `outreach_outcomes` | Outreach results recorded through the API |

PostgreSQL gives us durable storage, transactions, and unique constraints.
SQLAlchemy builds the queries; Alembic changes the table structure as the
application evolves.

## 12. What does the dashboard show?

The React dashboard calls the backend over HTTP. It shows member and claim
counts, recent ingestion runs, rejected-row information, and priority counts
grouped by risk tier, care manager, language, and tenant.

It also links to FastAPI's `/docs` page for trying API requests. It is a
status dashboard, not a member worklist or an SMS-sending screen.

The backend has a separate, older HTML status page at `/admin`; the deployed
React dashboard is the main demo UI.

## 13. What happens on startup and deployment?

On backend startup, the application:

1. Applies database migrations.
2. Ensures the default tenant and its hashed API key exist.
3. Ingests the bundled files synchronously, members first and claims afterward.
4. Starts the in-process queue worker when configured.

Startup ingestion uses the same pipeline as queued jobs, but does not go
through Redis. Already-completed files are skipped.

A migration failure stops startup. A bootstrap-ingestion failure is logged
and does not necessarily stop the API from serving requests.

Locally, Docker Compose provides PostgreSQL, Redis, API, a separate worker,
and the frontend. On the Render demo, ingestion jobs run in a background
thread inside the API process. This saves hosting resources but does not
isolate ingestion from the API's CPU, memory, or process failures.

Demo links:

- Backend: https://healthcare-mdm-api-test.onrender.com
- Interactive API docs: https://healthcare-mdm-api-test.onrender.com/docs
- Dashboard: https://healthcare-mdm-admin.onrender.com

Free-tier hosting can sleep or lose temporary queue state. It is a demo
deployment, not a production availability guarantee.

## 14. Health checks, logs, and demo security

`/healthz` asks: "Is the API process responding?"

`/readyz` asks: "Can it reach PostgreSQL and Redis?" It returns `503` if a
dependency check fails. It does not verify that a worker is healthy or that
all data has been ingested.

`/metrics` exposes HTTP request counts and latency for Prometheus. Dedicated
ingestion-throughput metrics are not implemented.

Structured logging redacts a fixed set of personal-data keys at the top
level. This is not a complete privacy filter: free-text errors, nested data,
and worker tracebacks still need review before using real sensitive data.

**Demo only:** admin JSON endpoints and API docs are open without credentials,
and the docs publish a demo tenant key. Setting `ADMIN_AUTH_REQUIRED=true`
restores the admin JSON key check; it does not disable docs or remove the
published key.

Rejected-record reasons and run errors can include details from validation
failures. Do not assume every admin response is free of personal information.
For production, protect admin access, remove/rotate demo credentials, review
error exposure and logging, and decide how long raw and audit data are retained.

## 15. What would change for millions of members?

These are future improvements, not claims about what the demo already does:

- Store incoming exports in durable object storage instead of bundling files.
- Stream or page input instead of loading and splitting the entire file in memory.
- Use dedicated workers and an atomic job-deduplication mechanism.
- Bound queue size and apply backpressure: slow down or reject new work when
  workers cannot keep up.
- Implement real checkpoint-resume and explicit retry/dead-letter policies.
- Add concurrency protection around member merges and reconcile claims
  regardless of arrival order.
- Use suitable indexes and measured query plans; consider tenant partitioning,
  keyset pagination, and read replicas as load grows.

PostgreSQL is useful because consistency and uniqueness are straightforward.
The tradeoff is managing write load, connections, indexes, and storage as
volume grows. Read replicas can help reads but may return slightly stale data.

## 16. Where should I look in the code?

| Question | File |
| --- | --- |
| What runs when the API starts? | `backend/app/main.py`, `backend/app/bootstrap.py` |
| What does the ingest endpoint accept? | `backend/app/routers/ingest.py` |
| How do jobs get queued and executed? | `backend/app/worker/queue.py` |
| What makes a row valid? | `backend/app/ingest/validation.py` |
| How are rows processed in batches? | `backend/app/ingest/pipeline.py` |
| Which field wins? | `backend/app/ingest/merge.py` |
| How are records saved? | `backend/app/ingest/repository.py` |
| What tables exist? | `backend/app/models.py` |
| How do member reads and outcomes work? | `backend/app/routers/members.py` |
| How are tenant keys checked? | `backend/app/auth.py` |
| Where does dashboard data come from? | `backend/app/routers/admin.py`, `frontend/src/App.tsx` |
| How is deployment configured? | `docker-compose.yml`, `render.yaml` |

The pending **Lumenfield SMS export: minimum-necessary cut** is not implemented
or specified here. Its input schema and requirements must be supplied before
deciding what to retain, expose, or discard.
