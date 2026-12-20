# Lumenfield SMS export: decision log

Change request from Lucas Thorne: produce Lumenfield Health's bulk SMS file from golden records, excluding opted-out and deceased members, with only the minimum fields needed to text someone. Endpoint: `POST /v1/exports/lumenfield-sms` (see README for usage). No PHI in this file; counts are aggregates.

## A. Decisions confirmed by Lucas / Rachel

| # | Decision | Source |
|---|----------|--------|
| D1 | No `gap_name` or anything clinical goes to Lumenfield. Only a generic template code (`ACO_REMINDER_EN` / `ACO_REMINDER_ES`) plus language. | Rachel, via Lucas |
| D2 | `do_not_contact` is excluded, no exceptions. `sms:false` is read as "do not text". | Lucas |
| D3 | A gated authenticated download is enough; no SFTP. | Lucas |
| D4 | Unknown SMS consent (flag missing): leave out, reported as its own reason. If the bucket is large, Lucas takes it to Rachel after Monday. | Lucas (Q1) |
| D5 | Merged source records that disagree: most restrictive wins. Any opt-out, DNC or `deceased_date` excludes the whole golden record. Applied at export time even if the merge already ran, counted separately. | Lucas, Rachel signed off (Q3) |
| D6 | zh / ht / vi members are skipped, counted as their own reason, and routed to the call list. The vendor contract covers EN and ES templates only. Lucas will raise a third option with Lumenfield after Monday. | Lucas (Q4) |
| D7 | Audience is members with at least one open CBP, GSD or BCS-E gap. The gap is an internal filter only; "no open gap" never appears in anything sent to Lumenfield. | Lucas (Q5) |
| D8 | A new batch is a deliberate human decision (Lucas or a care-team delegate), never an automatic rerun. | Lucas |

## B. Calls delegated to us (made and documented)

| # | Decision | Reason |
|---|----------|--------|
| C1 | Shared phone numbers (Q2): a number tied to any opted-out, DNC or deceased member is never texted; reason `phone_shared_with_opted_out_member` with its own count. | Texting a number where someone opted out is the worse failure; the count is visible so Lucas can reverse it. |
| C2 | Two eligible members on one number are both skipped (`phone_shared_between_eligible_members`). | We cannot tell who the number reaches, and Lumenfield would text it twice. |
| C3 | `batch_id` is a required parameter, chosen by a person. Same id = same batch: rerun rebuilds the same file and never suppresses its own recipients; a new id is a new batch. No date-derived default. | Lucas warned that a date key turns a Monday rerun of Friday's data into a new batch and double-texts people. |
| C4 | Recency suppression defaults to 7 days (`suppress_days`, 0 disables). It covers `last_contact_at`, logged outreach outcomes and earlier non-dry-run exports under a different batch. | Avoids texting people we just reached. |
| C5 | A gap closed by a claim (derived `care_gap_status`) counts as closed. | Do not nudge about a gap we know is closed. |
| C6 | `client_ref` is an opaque HMAC (`m_<24 hex>`) keyed by `EXPORT_REF_SECRET` (falls back to the admin key). It is stable per member, and `GET /v1/exports/lookup/{client_ref}` maps replies back. | Member keys never leave our side. |
| C7 | Build the file in a separate read-only REPEATABLE READ snapshot with no row locks. | Lookups and ingestion keep working during an export. |
| C8 | Runs store counts and a file SHA-256 only. Logs carry counts, never names or numbers. | No PHI in audit or logs. |
| C9 | The endpoint requires the tenant Bearer key; the demo-mode admin bypass does not apply. | The file contains phone numbers. |

## C. Assumptions (not confirmed by anyone)

1. US numbers only: exactly 10 digits (or 11 with leading 1), valid NANP area code and exchange. Anything else is dropped as `invalid_phone`, never guessed.
2. `sms: false` means no texting. Treating it as such was stated to Lucas and accepted, but the field's exact meaning was never formally documented.
3. Only `en` and `es` are sent; language is taken from `preferred_language`.
4. Merged-away duplicate rows never appear; both sides of a pending-review duplicate pair propagate restrictions to each other.
5. Output columns are only `client_ref, mobile_e164, language, template_code, batch_id`. `first_name` and `care_team_name` (optional in Lumenfield's spec) are not sent.
6. We assume Lumenfield replaces a batch when the same `batch_id` is resubmitted (per spec v1.3) and that it does not check consent.
7. We are not aware of a contractual duty to text every member (Lucas).

## D. Exclusion reasons (each member counted once, first match)

`deceased`, `do_not_contact`, `sms_opt_out`, `linked_record_restricted`, `sms_consent_unknown`, `no_open_gap`, `unsupported_language`, `invalid_phone`, `phone_shared_with_opted_out_member`, `phone_shared_between_eligible_members`, `recently_contacted`, `recently_exported`.

Counts appear only in our manifest (`GET /v1/exports`, the run response, and dry-run), never in the file.

## E. Data findings

- 61 of 109 active members share a phone number with someone else (26 numbers). None of those groups share a surname or birth year, so they look like placeholder or mis-keyed numbers, not households. Lucas guessed this too.
- Consent flags conflict for some members (DNC true while `sms:true`); DNC wins.
- Most members have `sms:false`, so the file is small relative to the member count. Set that expectation with Lucas.
- A handful of phones are empty, "N/A", truncated or in another format.

## F. Known gaps and risks (not solved)

- **Stale file:** a file is a point-in-time snapshot. A member who opts out after export but before Lumenfield sends can still be texted. Mitigation: send soon after generating; rerun the same `batch_id` to replace the batch.
- **STOP replies:** nothing yet ingests Lumenfield opt-out replies back into our consent flags. The lookup endpoint only helps a human map `client_ref` to a member.
- **Demerge** reverses the identity decision, not copied field values.
- **Encryption at rest** is provider-managed and unverified; this is not HIPAA-ready (see README).
- Questions Q6 to Q16 in `LUMENFIELD_SMS_EXPORT_PLAN.md` (retention of exports, delivery logistics, reply handling, ownership) are unanswered; the assumptions above apply until Lucas replies.

## G. Open items for Lucas after Monday

1. Take the size of the `sms_consent_unknown` bucket to Rachel.
2. Raise a template for zh/ht/vi with Lumenfield.
3. Review the shared-phone rules (C1, C2) once the counts are visible.
4. Decide how STOP replies flow back into consent.
