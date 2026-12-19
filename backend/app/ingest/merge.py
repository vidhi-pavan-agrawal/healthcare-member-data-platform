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

Every per-field decision is also recorded on `GoldenMember.audit_events`
(what was proposed, from which source, whether it was applied, and why) so
callers can persist a merge audit trail. This dataclass only reflects the
decisions made by *this* call -- it is not an accumulated history.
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
    audit_events: list[dict[str, Any]] = field(default_factory=list)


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
    audit_events: list[dict[str, Any]] = []

    if existing is None:
        provenance = {f: {"source": source, "event_time": event_time, "selected_at": now} for f in MERGE_FIELDS}
        for f in MERGE_FIELDS:
            audit_events.append(
                {
                    "field_name": f,
                    "source": source,
                    "event_time": event_time,
                    "previous_value": None,
                    "new_value": incoming_fields[f],
                    "applied": True,
                    "reason": "initial_golden_record",
                }
            )
        incoming_fields["snapshot_date"] = event_time
        return GoldenMember(fields=incoming_fields, provenance=provenance, audit_events=audit_events)

    merged_fields = dict(existing.fields)
    merged_provenance = dict(existing.provenance)

    for f in MERGE_FIELDS:
        current_prov = existing.provenance.get(f) or {}
        current_event_time = current_prov.get("event_time")
        new_is_newer = current_event_time is None or event_time > current_event_time
        previous_value = existing.fields.get(f)
        new_value = incoming_fields[f]
        if new_is_newer:
            merged_fields[f] = new_value
            merged_provenance[f] = {"source": source, "event_time": event_time, "selected_at": now}
            reason = "existing_value_had_no_event_time" if current_event_time is None else "newer_event_time"
            audit_events.append(
                {
                    "field_name": f,
                    "source": source,
                    "event_time": event_time,
                    "previous_value": previous_value,
                    "new_value": new_value,
                    "applied": True,
                    "reason": reason,
                }
            )
        else:
            audit_events.append(
                {
                    "field_name": f,
                    "source": source,
                    "event_time": event_time,
                    "previous_value": previous_value,
                    "new_value": new_value,
                    "applied": False,
                    "reason": "kept_existing_newer_or_equal_event_time",
                }
            )
        # else: existing value wins; older/equal event time cannot overwrite.

    existing_snapshot_date = existing.fields.get("snapshot_date") or ""
    if event_time >= existing_snapshot_date:
        merged_fields["snapshot_date"] = event_time

    return GoldenMember(fields=merged_fields, provenance=merged_provenance, audit_events=audit_events)
