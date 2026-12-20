# Lumenfield SMS Export: Strategy and Plan

Status: **planning only. Nothing here is approved or deployed.**
Requester: Lucas Thorne. Deadline: Monday (file due to Lumenfield).
Spec: `data/lumenfield_sms_intake_spec.md` (v1.3).

> Note on current repo state: a first draft of the export (router, builder,
> migration, 13 tests) was started before this plan was requested. It is
> **uncommitted, undeployed and unreviewed**. Treat it as a prototype to
> check against the decisions below, not as the answer.

---

## 1. The problem

The ACO signed Lumenfield Health to send reminder texts before the measure
year closes. Lumenfield needs a bulk file of recipients from our golden
records.

The hard part is not formatting a CSV. It is **deciding who must never be
texted**, because:

- Lumenfield does not check consent. The spec says so explicitly: "The
  sender is responsible." We are the only safety net.
- A wrong row is a harm that cannot be undone. A text to someone who opted
  out, or to the family of a deceased member, cannot be recalled.
- A missing row is cheap by comparison: that person gets a call or a later
  batch.

So the design principle is **when unsure, leave them out**, and report
every exclusion as a count so nobody is surprised.

## 2. Target users

| User | What they need |
|---|---|
| **Lucas Thorne** (requester) | A file by Monday he can trust, and clear numbers on who was left out and why. |
| **Rachel** (ruled on content) | Nothing clinical leaves the building. |
| **Lumenfield** (vendor) | A file that passes their intake: unique `client_ref`, valid E.164, `en`/`es`, agreed `template_code`, one `batch_id`. |
| **Members** | Not being texted against their wishes; not being texted twice. |
| **Care managers** | Existing lookups and ingestion unaffected while the export runs. |

## 3. Decisions already made (from Lucas / Rachel)

| # | Decision | Source |
|---|---|---|
| D1 | No `gap_name`, nothing clinical. Only a generic template code plus language. | Rachel |
| D2 | Template codes are `ACO_REMINDER_EN` and `ACO_REMINDER_ES`. | Lucas |
| D3 | `do_not_contact: true` is excluded. No exceptions. | Lucas |
| D4 | `deceased_date` set is excluded. No exceptions. | Original request |
| D5 | `sms: false` is read as "no texting". We state this as an assumption. | Lucas |
| D6 | zh / ht / vi handling: we pick and document it. | Lucas |
| D7 | A gated download is enough. No SFTP. | Lucas |
| D8 | Batch ID, recency suppression and audit design are our call, with reasons. | Lucas |
| D9 | Existing lookups and ingestion keep working during an export. | Original request |

## 4. What the data tells us (aggregates only, no PHI)

Profiled from the bundled export (115 members, 114 after identity merges):

| Finding | Count | Impact |
|---|---|---|
| `do_not_contact: true` | 8 | Excluded (D3). 4 of them still have `sms: true`, so the flags conflict. DNC wins. |
| `sms: false` with DNC false | 66 | Excluded (D5). This is the **single biggest cut**. |
| `deceased_date` set | 0 | Rule still required; exercised by tests only. |
| Languages other than en/es | 4 (2 after merges) | Cannot be sent a template. See Q4. |
| Unusable phones | 5 raw, 2 after cleaning | Empty, `N/A`, 7 digits, 9 digits. Never guessed. |
| Phone shared by 2+ members | 26 numbers | See Q6: this rule alone removed 17 otherwise-eligible people in the draft. |
| Members with SMS-eligible status | roughly 40 before other filters | The draft currently yields **18** rows. |

**Takeaway:** the file will be small (tens of people, not hundreds). Most of
the member base is not reachable by text, and that is the right outcome
given consent data. Lucas should hear this before Monday, not on Monday.

## 5. Main limitations and risks

1. **Consent is thin.** We only have three booleans. No timestamp, no source,
   no proof of consent. We cannot show *when* someone agreed to texts.
2. **`sms: false` vs missing.** `false` is clear. `null`/absent is ambiguous.
   Draft treats ambiguous as "no".
3. **Shared phone numbers.** A household line may belong to one person who
   opted out and another who did not. Texting that number reaches the person
   who said no.
4. **Duplicate humans.** The same person can sit under two `member_key`s. If
   one record opted out, the other must not be texted. (Handled by linking
   merged and pending-review pairs.)
5. **Stale file.** Consent and deceased status can change between export and
   send. A file is a snapshot.
6. **Batch replacement.** Spec: resubmitting a `batch_id` *replaces* it. A
   careless rerun could re-text people or overwrite a good batch.
7. **No inbound path.** The spec has no STOP / opt-out return channel. If
   someone replies STOP, nothing flows back to our records.
8. **Language.** Sending English to a Haitian Creole speaker is poor care but
   texting nothing means no reminder. Only `en`/`es` templates exist.
9. **Demo-mode deployment.** Admin endpoints are unauthenticated and there
   is no application-level encryption at rest. This endpoint carries phone
   numbers, so it must not inherit the demo-mode bypass.
10. **Time.** 40 minutes of build, a Monday deadline, and the chance that
    answers to Section 8 change the rules late.

## 6. Design principles

1. **Fail closed.** Any doubt excludes the member.
2. **Minimum necessary.** Only what is needed to text a person:
   `client_ref`, `mobile_e164`, `language`, `template_code`, `batch_id`.
   No names, no last name, no birth year, no risk tier, no gaps, no care
   manager.
3. **Opaque identifiers.** `client_ref` is a keyed hash of the member, not the
   real `member_key`, so Lumenfield cannot link it to our data.
4. **Counts, not people, in logs and audit.** Never PHI in logs.
5. **Read-only and lock-free.** A consistent snapshot read so ingestion and
   lookups are never blocked.
6. **Reproducible.** Same data plus same `batch_id` gives the same file.
7. **Explainable.** Every exclusion reason is counted and shown.

## 7. Step-by-step plan, highest impact and lowest effort first

| Step | Action | Impact | Effort | Depends on |
|---|---|---|---|---|
| 1 | **Get Lucas's answers to the Must-answer questions (Section 8)** | Very high: prevents rework and a wrong rule | Very low | none |
| 2 | **Lock the exclusion rules** (DNC, deceased, sms false/unknown, linked duplicates) and show Lucas the resulting counts | Very high: this is the "no exceptions" requirement | Low | Step 1 |
| 3 | **Dry-run endpoint returning counts only** | High: lets Lucas sanity-check the audience before any file exists | Low | Step 2 |
| 4 | **Build the file with the minimum fields**, CSV by default, JSON optional | High: the deliverable | Low | Step 2 |
| 5 | **Phone normalisation to E.164**, reject rather than guess | High: invalid numbers are rejected by the vendor anyway | Low | none |
| 6 | **Language handling** for zh/ht/vi, per the Q4 answer | Medium: affects a handful of members | Low | Step 1 |
| 7 | **Gated access**: tenant key required, never covered by the admin demo bypass | High: file contains phone numbers | Low | none |
| 8 | **Audit trail**: counts, checksum, batch id, who was exported (member to `client_ref`), no PHI | Medium: answers "was X texted?" | Medium | Step 4 |
| 9 | **Concurrency check**: confirm lookups and ingestion work during an export | High: stated requirement | Low | Step 4 |
| 10 | **Recency suppression** (default 7 days, tunable, 0 disables) | Medium: avoids double-texting | Low | Step 8 |
| 11 | **Tests**: every exclusion case, minimum fields, reproducibility, auth | High: proves "no exceptions" | Medium | Steps 2 to 10 |
| 12 | **Docs**: README endpoint entry, assumptions, data issues, limits | Medium | Low | all |
| 13 | **Redeploy, run the migration, verify live** with a dry run | Required deliverable | Low | all |
| 14 | **Hand Lucas the dry-run numbers plus the unresolved caveats** | High: no surprises Monday | Very low | Step 13 |

**Deferred / not in scope unless Lucas asks:** SFTP push, inbound STOP
handling, consent-evidence capture, a UI for the export, scheduled exports.

## 8. Questions for Lucas

Grouped by how much they block. **Must-answer** items change the file
contents. Please answer these first.

### Must-answer (changes who is in the file)

**Q1. Unknown SMS consent.** Some members have no `sms` value at all (not
true, not false). Do we treat "unknown" as *do not text*? We propose yes.

**Q2. Shared phone numbers.** If a number is shared by two members and either
one is opted out (or has DNC), we propose **not texting that number for
anyone**. This is the safest reading, but it removes about 17 otherwise
eligible people from a pool of roughly 35. Is that acceptable, or should we
only exclude the opted-out person?

**Q3. Duplicate people.** If one record of a person opted out and another
record of the same person did not, we exclude the person. Confirm.

**Q4. zh / ht / vi members** (only English and Spanish templates exist).
Options:
- **A. Skip them and report the count (our recommendation).** No text is better than a text in a language they did not choose. They go to a call list.
- B. Send in English. Reaches them, but in a language they did not choose.
- C. Ask Lumenfield whether they will add templates.

Which do you want? Is there any contractual duty to reach every member?

**Q5. Who is in scope?** Everyone who is eligible, or only members with an
open care gap? Note: using "has an open gap" as a *filter* is fine, but we
must not send the gap itself (Rachel). Is the filter itself acceptable?

### Should-answer (changes behaviour or defaults)

**Q6. Batch ID.** Our default is `<tenant>-<UTC date>`, because resubmitting a
batch_id *replaces* it at Lumenfield, so a same-day rerun safely replaces
rather than duplicates. Do you want a different convention? Who decides when
a new batch (not a replacement) is intended?

**Q7. Recency suppression.** Our default is to skip anyone contacted by us, or
included in a *different* earlier batch, within 7 days, with 0 to disable.
Is 7 days right? Does a phone call count as "contact" for this purpose?

**Q8. File format.** CSV by default. Does Lumenfield prefer JSON?

**Q9. Who may download it?** We propose: holders of the tenant API key only,
not the open admin view. Who should hold the key, and should every download
be attributed to a named person?

**Q10. Re-download.** Should we be able to regenerate the *exact* same file
later (same batch, same contents) for investigation, or is a fresh export
each time acceptable? (A fresh export may differ if consent changed.)

### Good-to-know (affects risk, not Monday's file)

**Q11. Opt-outs coming back.** When someone replies STOP to Lumenfield, how do
we hear about it? The spec has no return channel. Who owns updating
`sms` in our records, and how fast?

**Q12. Consent evidence.** Do we need to keep proof of when and how a member
agreed to texts? Our data holds a boolean only.

**Q13. Send window.** Lumenfield sends on their schedule. If the gap between
our export and their send is days, a member could opt out in between.
What is the acceptable delay, and who re-checks?

**Q14. Retention.** How long may we keep the exported-recipient log? It maps
`client_ref` to member, which is sensitive.

**Q15. Compliance review.** Has anyone at the ACO (privacy/compliance) signed
off on sharing phone numbers with Lumenfield, and is there a BAA in place?
The current deployment is a demo (open admin, no app-level encryption);
is it acceptable to run a real PHI export from it, or must it move first?

**Q16. Measure-year close date.** What is the actual deadline for the texts
to have an effect? This tells us how much slack there is for a second batch.

## 9. Assumptions we will state if Lucas does not answer

1. `do_not_contact` or `deceased_date` means exclude, always.
2. `sms: false` means exclude. Unknown also means exclude.
3. Merged-away duplicate records never appear; their consent still protects
   the surviving record.
4. US numbers only (+1). Anything that is not exactly 10 digits is dropped
   and counted, never repaired by guessing.
5. Only `en` and `es` are sent. Other languages are skipped and counted.
6. `client_ref` is an opaque keyed hash, not the member key.
7. No names, no gap names, no care team name, no clinical data.
8. Default batch id is `<tenant>-<UTC date>`; default suppression is 7 days.
9. The endpoint requires the tenant key and is not covered by demo-mode.

## 10. Success criteria

- A file Lumenfield accepts: unique `client_ref`, valid E.164, `en`/`es`, one
  `batch_id`, agreed template codes.
- **Zero** DNC, deceased, opted-out or unknown-consent members in any file.
- Per-reason exclusion counts reported to Lucas.
- Lookups and ingestion unaffected during a run.
- No PHI in logs or in the audit table.
- Re-running the same batch gives the same file.
- Redeployed, with the export live and verified with a dry run.

## 11. Open risks to raise with Lucas now

1. The eligible audience is small. Expect roughly 18 to 35 people, not a
   mass mailing, because most members have `sms: false`.
2. Consent data has no timestamps or proof.
3. There is no STOP return path.
4. The service is currently a demo deployment holding member data.

## 12. Next step

Send Section 8 to Lucas. Once Q1 to Q5 are answered, review the prototype
against Sections 3, 6 and 9, adjust the rules, then proceed from Step 2 of
the plan. **No implementation changes until the answers arrive.**

## Status update: Lucas answered Q1-Q5 (implemented)

- Q1 unknown SMS consent: excluded, own reason `sms_consent_unknown`.
- Q2 shared phones: our call. Blocked if any user on the number opted out/DNC/deceased (own reason, with count). Two eligible members on one number are both skipped. Data check: 61 of 109 members share a number, none by surname or birth year, so it is data quality, not households.
- Q3 duplicates: most restrictive wins, applied at export time, counted as `linked_record_restricted`.
- Q4 zh/ht/vi: skipped, counted, routed to call list; contract covers en/es only.
- Q5 audience: open CBP/GSD/BCS-E gap only; `no_open_gap` stays in our manifest.
- Batch id: required, human-chosen; same id = same batch (rerun is idempotent), new id is a deliberate decision.
