"""Lumenfield bulk-SMS file builder.

Minimum-necessary by construction: the only per-person data that leaves the
building is an opaque client_ref, a normalized mobile number, a language
code, a generic template code and the batch id. No names, no clinical data
(gaps, risk tier), no care-team name. Lumenfield does not check consent, so
every consent rule is enforced here and the default for anything unclear is
to leave the person out.
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import CareGapStatus, DuplicateCandidate, ExportRecipient, ExportRun, Member, OutreachOutcome

KIND = "lumenfield_sms"
COLUMNS = ["client_ref", "mobile_e164", "language", "template_code", "batch_id"]
# Only EN/ES templates are agreed with Lumenfield; other languages are left
# out (and counted) rather than sent in a language the member did not choose.
TEMPLATES = {"en": "ACO_REMINDER_EN", "es": "ACO_REMINDER_ES"}
# Reminders exist to close these before year end (Lucas Thorne). Used only as
# an internal filter: gap codes and "no open gap" never appear in the file.
ELIGIBLE_GAPS = {"CBP", "GSD", "BCS-E"}
BATCH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Order matters: each excluded member is counted once, under the first
# reason that applies.
REASONS = [
    "deceased",
    "do_not_contact",
    "sms_opt_out",
    "linked_record_restricted",
    "sms_consent_unknown",
    "no_open_gap",
    "unsupported_language",
    "invalid_phone",
    "phone_shared_with_opted_out_member",
    "phone_shared_between_eligible_members",
    "recently_contacted",
    "recently_exported",
]


def normalize_e164(phone: str | None) -> str | None:
    """US numbers only: 10 digits, or 11 starting with 1. Anything else
    (placeholders, truncated, foreign) is rejected, never guessed."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return None
    # NANP: area code and exchange cannot start with 0 or 1.
    if digits[0] in "01" or digits[3] in "01":
        return None
    return "+1" + digits


def normalize_language(lang: str | None) -> str | None:
    if not lang:
        return None
    code = lang.strip().lower().replace("_", "-").split("-")[0]
    return code if code in TEMPLATES else None


def client_ref(tenant_id, member_key: str) -> str:
    secret = (settings.export_ref_secret or settings.admin_api_key).encode()
    digest = hmac.new(secret, f"{tenant_id}:{member_key}".encode(), hashlib.sha256).hexdigest()
    return "m_" + digest[:24]


def _blocked(m: Member) -> bool:
    return bool(m.do_not_contact or m.deceased_date or m.contact_sms_ok is False)


@dataclass
class ExportResult:
    rows: list[dict]
    recipients: list[tuple[str, str]]  # (member_key, client_ref)
    members_considered: int
    excluded: dict[str, int]


def build_rows(
    db: Session,
    tenant_id,
    batch_id: str,
    suppress_days: int,
    now: datetime | None = None,
) -> ExportResult:
    now = now or datetime.now(timezone.utc)
    members = db.execute(select(Member).where(Member.tenant_id == tenant_id).order_by(Member.member_key)).scalars().all()

    # Consent from linked duplicates must also protect the surviving record:
    # merged-away rows, and both sides of a pair still awaiting review.
    linked: dict[str, set[str]] = {}
    for m in members:
        if m.is_merged and m.merged_into_member_key:
            linked.setdefault(m.merged_into_member_key, set()).add(m.member_key)
    for a, b in db.execute(
        select(DuplicateCandidate.member_key_a, DuplicateCandidate.member_key_b).where(
            DuplicateCandidate.tenant_id == tenant_id, DuplicateCandidate.status == "pending_review"
        )
    ).all():
        linked.setdefault(a, set()).add(b)
        linked.setdefault(b, set()).add(a)
    by_key = {m.member_key: m for m in members}

    # A number tied to anyone who said no (or died) is never texted, even
    # for a different member who shares it (e.g. a household line).
    blocked_phones = {normalize_e164(m.phone) for m in members if _blocked(m)} - {None}

    # Derived status wins over the snapshot: a claim that closed a gap means
    # we should not nudge the member about it.
    closed = {
        (k, c)
        for k, c in db.execute(
            select(CareGapStatus.member_key, CareGapStatus.code).where(
                CareGapStatus.tenant_id == tenant_id, CareGapStatus.status == "closed"
            )
        ).all()
    }

    recent_contact: set[str] = set()
    recent_export: set[str] = set()
    if suppress_days > 0:
        cutoff = now - timedelta(days=suppress_days)
        recent_contact = {
            m.member_key for m in members if m.last_contact_at is not None and m.last_contact_at >= cutoff
        }
        recent_contact |= set(
            db.execute(
                select(OutreachOutcome.member_key).where(
                    OutreachOutcome.tenant_id == tenant_id, OutreachOutcome.occurred_at >= cutoff
                )
            ).scalars()
        )
        recent_export = set(
            db.execute(
                select(ExportRecipient.member_key)
                .join(ExportRun, ExportRun.id == ExportRecipient.export_run_id)
                .where(
                    ExportRun.tenant_id == tenant_id,
                    ExportRun.kind == KIND,
                    ExportRun.dry_run.is_(False),
                    ExportRun.created_at >= cutoff,
                    ExportRun.batch_id != batch_id,
                )
            ).scalars()
        )

    excluded: Counter = Counter()
    considered = 0
    candidates: list[tuple[Member, str, str]] = []
    for m in members:
        if m.is_merged:
            continue
        considered += 1
        group = [m] + [by_key[k] for k in linked.get(m.member_key, ()) if k in by_key]
        phone = normalize_e164(m.phone)
        lang = normalize_language(m.preferred_language)

        open_gaps = {g for g in (m.open_gaps or []) if g in ELIGIBLE_GAPS and (m.member_key, g) not in closed}

        # Most restrictive wins across linked (merged / pending-duplicate)
        # records, evaluated now so it holds even if the merge ran earlier.
        linked_group = group[1:]
        reason = None
        if m.deceased_date:
            reason = "deceased"
        elif m.do_not_contact:
            reason = "do_not_contact"
        elif m.contact_sms_ok is False:
            reason = "sms_opt_out"
        elif any(_blocked(g) for g in linked_group):
            reason = "linked_record_restricted"
        elif m.contact_sms_ok is None:
            reason = "sms_consent_unknown"
        elif not open_gaps:
            reason = "no_open_gap"
        elif lang is None:
            reason = "unsupported_language"
        elif phone is None:
            reason = "invalid_phone"
        elif phone in blocked_phones:
            reason = "phone_shared_with_opted_out_member"
        elif m.member_key in recent_contact:
            reason = "recently_contacted"
        elif m.member_key in recent_export:
            reason = "recently_exported"

        if reason:
            excluded[reason] += 1
            continue
        candidates.append((m, phone, lang))

    # Two eligible people on one number: we cannot tell who it reaches, and
    # Lumenfield would text it twice. Leave all of them out and route to calls.
    phone_counts = Counter(p for _, p, _ in candidates)
    rows: list[dict] = []
    recipients: list[tuple[str, str]] = []
    for m, phone, lang in candidates:
        if phone_counts[phone] > 1:
            excluded["phone_shared_between_eligible_members"] += 1
            continue
        ref = client_ref(tenant_id, m.member_key)
        rows.append(
            {
                "client_ref": ref,
                "mobile_e164": phone,
                "language": lang,
                "template_code": TEMPLATES[lang],
                "batch_id": batch_id,
            }
        )
        recipients.append((m.member_key, ref))

    return ExportResult(rows, recipients, considered, {r: excluded[r] for r in REASONS if excluded[r]})


def render(rows: list[dict], fmt: str) -> bytes:
    if fmt == "json":
        return json.dumps(rows, separators=(",", ":")).encode("utf-8")
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")
