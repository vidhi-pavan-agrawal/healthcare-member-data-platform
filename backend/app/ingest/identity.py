"""Deterministic, rule-based identity resolution: deciding whether two
different `member_key`s actually represent the same human.

This is explicitly NOT fuzzy/phonetic/ML matching -- it is a small, fully
explainable set of field-match rules, consistent with the rest of this
system's "deterministic merge" philosophy. Two real examples from the
Coastal Bend export motivated this (verified by hand, not hypothetical):

  - SYN-M-148539 "Cliff Castellano" / SYN-M-140984 "Clifford Castellano"
  - SYN-M-942630 "Mike Montalvo"   / SYN-M-606115 "Michael Montalvo"

Both pairs: identical normalized phone, identical birth_year, identical
sex, identical last_name, first name is a known nickname variant of the
other's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from nicknames import NickNamer

# Nickname equivalence is NOT derivable by regex/substring/edit-distance:
# "Peggy"/"Margaret" and "Bob"/"Robert" share no character overlap at all --
# these pairings come from centuries of naming convention, not spelling, so
# only a lookup table can catch them. Rather than hand-maintain a small
# dictionary (which only covers names we happen to think of), this uses the
# `nicknames` package: a community-maintained dataset derived from genealogy
# records (~a few thousand name/nickname pairs). Documented limitation:
# English-given-name conventions only, no transliteration/multilingual
# coverage -- see cut list.
_NICK_NAMER = NickNamer()


def normalize_phone(phone: Optional[str]) -> Optional[str]:
    """Strips everything but digits. Returns None for empty/placeholder
    phone numbers so they never form a false-positive blocking key (an
    empty string or "N/A" matching another empty string must not look like
    a phone-number match)."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    if not digits or digits == "0" * len(digits):
        # Empty or all-zero placeholders (e.g. "000-000-0000") must never
        # form a false-positive blocking key.
        return None
    if len(digits) < 7:
        # Too short to be a real phone number.
        return None
    return digits


def names_equivalent(first_a: Optional[str], first_b: Optional[str]) -> bool:
    """True if the two first names are identical (case-insensitive) or
    known nickname variants of each other, per the `nicknames` dataset."""
    a = (first_a or "").strip().lower()
    b = (first_b or "").strip().lower()
    if not a or not b:
        return False
    if a == b:
        return True
    # Check both directions: a's canonical names include b (or one of b's
    # nicknames), and vice versa, so "Peggy"->"Margaret" and
    # "Margaret"->"Peggy" both resolve regardless of which one is the
    # "formal" name in this particular record.
    a_canonicals = _NICK_NAMER.canonicals_of(a) | {a}
    b_canonicals = _NICK_NAMER.canonicals_of(b) | {b}
    if a_canonicals & b_canonicals:
        return True
    return b in _NICK_NAMER.nicknames_of(a) or a in _NICK_NAMER.nicknames_of(b)


def _names_match(first_a, last_a, first_b, last_b) -> tuple[bool, str]:
    last_match = bool(last_a) and bool(last_b) and last_a.strip().lower() == last_b.strip().lower()
    if not last_match:
        return False, "last_name_mismatch"
    if (first_a or "").strip().lower() == (first_b or "").strip().lower():
        return True, "exact_name_match"
    if names_equivalent(first_a, first_b):
        return True, "nickname_equivalent_name"
    return False, "first_name_mismatch"


@dataclass
class MatchResult:
    tier: Optional[str]  # "A", "B", or None (ignore)
    matched_fields: dict
    reason: str


def classify_pair(member_a, member_b) -> MatchResult:
    """`member_a`/`member_b` are app.models.Member rows (or any object with
    the same attribute names). Only called for pairs that already share a
    normalized-phone blocking key."""
    phone_match = True  # guaranteed by the blocking key the caller used
    birth_year_match = member_a.birth_year is not None and member_a.birth_year == member_b.birth_year
    sex_match = bool(member_a.sex) and bool(member_b.sex) and member_a.sex == member_b.sex
    name_match, name_reason = _names_match(
        member_a.first_name, member_a.last_name, member_b.first_name, member_b.last_name
    )

    matched_fields = {
        "phone": phone_match,
        "birth_year": birth_year_match,
        "sex": sex_match,
        "name": name_match,
        "name_detail": name_reason,
    }

    if phone_match and birth_year_match and sex_match and name_match:
        return MatchResult(
            tier="A",
            matched_fields=matched_fields,
            reason=(
                f"Same phone, birth_year ({member_a.birth_year}) and sex ({member_a.sex}); "
                f"name match: {name_reason}."
            ),
        )

    if phone_match and birth_year_match:
        # Strong partial signal (phone + birth year) but name/sex don't
        # clearly line up -- could be a real duplicate (typo'd last name,
        # data-entry sex error) or a coincidental shared household phone.
        # Not confident enough to auto-merge; park for a human to decide.
        return MatchResult(
            tier="B",
            matched_fields=matched_fields,
            reason="Same phone and birth_year, but sex and/or name do not clearly match.",
        )

    if phone_match and name_match and sex_match:
        # Name/sex match on a shared phone but birth_year differs -- plausibly
        # a data-entry birth-year typo on one of the two records. Park it.
        return MatchResult(
            tier="B",
            matched_fields=matched_fields,
            reason="Same phone, sex, and name, but birth_year differs.",
        )

    return MatchResult(tier=None, matched_fields=matched_fields, reason="insufficient_signal")
