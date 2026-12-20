"""Pydantic models matched to the fields actually observed in
members_page_*.json / recent_claims.json and documented in metadata.json.
Extra/unknown fields are preserved (not stripped) per the "preserve unknown
fields" guidance from kickoff notes."""

from __future__ import annotations

from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ContactPrefs(BaseModel):
    model_config = ConfigDict(extra="allow")
    phone: Optional[bool] = None
    sms: Optional[bool] = None
    do_not_contact: Optional[bool] = None


class MemberRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    member_key: str = Field(min_length=1)
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    sex: Optional[str] = None
    birth_year: int
    preferred_language: Optional[str] = None
    phone: Optional[str] = None
    care_manager: Optional[str] = None
    risk_tier: int
    open_gaps: list[str] = Field(default_factory=list)
    last_contact_at: Optional[str] = None
    last_contact_outcome: Optional[str] = None
    contact_prefs: ContactPrefs = Field(default_factory=ContactPrefs)
    deceased_date: Optional[str] = None

    @field_validator("birth_year")
    @classmethod
    def birth_year_plausible(cls, v: int) -> int:
        # Upper bound is "this year" (computed at validation time, not a
        # hardcoded future year) -- a birth year in the future is never
        # plausible, regardless of when this code runs.
        if v < 1900 or v > date.today().year:
            raise ValueError("birth_year out of plausible range")
        return v


class MembersPage(BaseModel):
    snapshot_date: str
    page: int
    page_size: int
    total_pages: int
    next_page: Optional[str] = None
    data: list[Any]


class ClaimRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    member_key: str = Field(min_length=1)
    code: str = Field(min_length=1)
    service_date: str = Field(min_length=1)
    received_date: str = Field(min_length=1)
    note: Optional[str] = None


class ClaimsFile(BaseModel):
    data: list[Any]


class ValidationFailure(BaseModel):
    record_ref: str
    error_code: str
    reason: str
    retryable: bool
    raw: Any


def validate_member_record(raw: Any, index: int):
    try:
        record = MemberRecord.model_validate(raw)
        return True, record, None
    except Exception as exc:  # pydantic ValidationError or TypeError on non-dict input
        ref = raw.get("member_key") if isinstance(raw, dict) and raw.get("member_key") else f"record[{index}]"
        return (
            False,
            None,
            ValidationFailure(
                record_ref=str(ref),
                error_code="MEMBER_SCHEMA_INVALID",
                reason=str(exc),
                retryable=False,
                raw=raw,
            ),
        )


def validate_claim_record(raw: Any, index: int):
    try:
        record = ClaimRecord.model_validate(raw)
        return True, record, None
    except Exception as exc:
        ref = raw.get("member_key") if isinstance(raw, dict) and raw.get("member_key") else f"claim[{index}]"
        return (
            False,
            None,
            ValidationFailure(
                record_ref=str(ref),
                error_code="CLAIM_SCHEMA_INVALID",
                reason=str(exc),
                retryable=False,
                raw=raw,
            ),
        )
