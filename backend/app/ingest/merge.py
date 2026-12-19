"""Event-time-wins golden-record merge.

A field from a new snapshot only replaces the existing golden value if:
  - there is no existing golden record yet, or
  - the new snapshot's event time is strictly newer than the value that is
    currently on record, or
  - the existing value has no event time recorded (a missing timestamp can
    never beat a timestamped value).
Equal source + equal event time retains the existing value. A single source
feeds this tenant today; a documented source-priority tiebreak is the
extension point noted in the README for when a second source is added.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from app.ingest.validation import MemberRecord

MERGE_FIELDS = [
    "first_name",
    "last_name",
    "sex",
    "birth_year",
    "preferred_language",
    "phone",
    "care_manager",
    "risk_tier",
    "open_gaps",
    "last_contact_at",
    "last_contact_outcome",
    "contact_phone_ok",
    "contact_sms_ok",
    "do_not_contact",
    "deceased_date",
]


@dataclass
class GoldenMember:
    fields: dict[str, Any]
    provenance: dict[str, dict[str, Optional[str]]] = field(default_factory=dict)


def _incoming_fields(record: MemberRecord) -> dict[str, Any]:
    phone = record.phone if record.phone else None
    return {
        "first_name": record.first_name,
        "last_name": record.last_name,
        "sex": record.sex,
        "birth_year": record.birth_year,
        "preferred_language": record.preferred_language,
        "phone": phone,
        "care_manager": record.care_manager,
        "risk_tier": record.risk_tier,
        "open_gaps": record.open_gaps or [],
        "last_contact_at": record.last_contact_at,
        "last_contact_outcome": record.last_contact_outcome,
        "contact_phone_ok": record.contact_prefs.phone,
        "contact_sms_ok": record.contact_prefs.sms,
        "do_not_contact": bool(record.contact_prefs.do_not_contact),
        "deceased_date": record.deceased_date,
    }


def merge_member_snapshot(
    existing: Optional[GoldenMember],
    incoming: MemberRecord,
    source: str,
    event_time: str,
    now: Optional[str] = None,
) -> GoldenMember:
    now = now or datetime.now(timezone.utc).isoformat()
    incoming_fields = _incoming_fields(incoming)

    if existing is None:
        provenance = {f: {"source": source, "event_time": event_time, "selected_at": now} for f in MERGE_FIELDS}
        incoming_fields["snapshot_date"] = event_time
        return GoldenMember(fields=incoming_fields, provenance=provenance)

    merged_fields = dict(existing.fields)
    merged_provenance = dict(existing.provenance)

    for f in MERGE_FIELDS:
        current_prov = existing.provenance.get(f) or {}
        current_event_time = current_prov.get("event_time")
        new_is_newer = current_event_time is None or event_time > current_event_time
        if new_is_newer:
            merged_fields[f] = incoming_fields[f]
            merged_provenance[f] = {"source": source, "event_time": event_time, "selected_at": now}
        # else: existing value wins; older/equal event time cannot overwrite.

    existing_snapshot_date = existing.fields.get("snapshot_date") or ""
    if event_time >= existing_snapshot_date:
        merged_fields["snapshot_date"] = event_time

    return GoldenMember(fields=merged_fields, provenance=merged_provenance)
