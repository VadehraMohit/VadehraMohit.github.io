"""Identity overlap, aggregator capping, verification status, and JobAdder change flags.

Empirical rules from the 20-row pilot, 50-row pilot, and 1,421-row free-only run:
- Require historical employer or industry-domain overlap before trusting a match.
- Stored /in/ slugs can be stale, vanity-renamed, or belong to a different person.
- Aggregator-only matches (Wiza, ContactOut, RocketReach, ZoomInfo, SignalHire, etc.)
  lag real moves and must be capped at Medium confidence.
- Leave uncertain fields blank; tag Data Conflict instead of guessing.
- Prefer dated primary sources (indexed profiles, posts, team pages, filings).
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from app.models import ExtractedProfile
from app.url_hygiene import normalize_profile_url, public_linkedin_url_from_text

AGGREGATOR_HOST_MARKERS = (
    "wiza.co",
    "contactout.com",
    "rocketreach.co",
    "zoominfo.com",
    "signalhire.com",
    "apollo.io",
    "peopledatalabs.com",
    "lusha.com",
    "seamless.ai",
    "hunter.io",
    "connectplex.com",
    "icebreaker.xyz",
    "refolk.ai",
    "clay.com",
    "leadiq.com",
    "bold.pro",
    "adapt.io",
    "snov.io",
    "kaspr.io",
)

_STOP_TOKENS = {
    "the", "and", "of", "for", "inc", "llc", "ltd", "corp", "corporation", "company",
    "co", "group", "plc", "lp", "llp", "limited", "energy", "power", "usa", "us",
}

_EMPLOYER_HINT_KEYS = (
    "jobadder employer",
    "employer",
    "company",
    "organization",
    "prior employer",
    "current employer",
)

_TITLE_HINT_KEYS = (
    "jobadder job title",
    "job title",
    "title",
    "role",
    "position",
)

_LOCATION_HINT_KEYS = (
    "jobadder location",
    "location",
    "city",
    "region",
)

_INDUSTRY_HINT_KEYS = (
    "renewables evidence",
    "industry",
    "sector",
    "evidence",
)


def _norm_text(value: Optional[str]) -> str:
    if not value:
        return ""
    text = str(value).strip().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokenize_org(value: Optional[str]) -> List[str]:
    tokens = [tok for tok in _norm_text(value).split() if tok and tok not in _STOP_TOKENS and len(tok) > 1]
    return tokens


def _hint_value(hints: Dict[str, str], keys: Sequence[str]) -> str:
    lowered = {k.lower().strip(): v for k, v in hints.items() if v}
    for key in keys:
        if key in lowered and lowered[key].strip():
            return lowered[key].strip()
    for header, value in lowered.items():
        if any(key in header for key in keys) and value.strip():
            return value.strip()
    return ""


def historical_employer(hints: Dict[str, str]) -> str:
    return _hint_value(hints, _EMPLOYER_HINT_KEYS)


def historical_title(hints: Dict[str, str]) -> str:
    return _hint_value(hints, _TITLE_HINT_KEYS)


def historical_location(hints: Dict[str, str]) -> str:
    return _hint_value(hints, _LOCATION_HINT_KEYS)


def industry_evidence(hints: Dict[str, str]) -> str:
    return _hint_value(hints, _INDUSTRY_HINT_KEYS)


def host_of(url: Optional[str]) -> str:
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def is_aggregator_url(url: Optional[str]) -> bool:
    host = host_of(url)
    if not host:
        return False
    return any(host == marker or host.endswith("." + marker) for marker in AGGREGATOR_HOST_MARKERS)


def employer_overlap(found_company: Optional[str], hints: Dict[str, str], notes: str = "") -> bool:
    """True when found employer, notes, or industry evidence overlaps historical context."""
    prior = historical_employer(hints)
    evidence = industry_evidence(hints)
    haystack = " ".join(
        part for part in (found_company or "", notes or "", evidence or "") if part
    )
    hay_tokens = set(tokenize_org(haystack))
    prior_tokens = set(tokenize_org(prior))
    if prior_tokens and hay_tokens and prior_tokens.intersection(hay_tokens):
        return True
    # Domain-style overlap: "Clearway Energy Group" vs "Clearway"
    prior_norm = _norm_text(prior)
    hay_norm = _norm_text(haystack)
    if prior_norm and hay_norm and (prior_norm in hay_norm or hay_norm in prior_norm):
        return True
    # If there is no historical employer, do not fail the overlap gate.
    if not prior_norm:
        return True
    return False


def names_loosely_match(input_name: str, extracted_name: Optional[str]) -> bool:
    left = set(_norm_text(input_name).split())
    right = set(_norm_text(extracted_name or "").split())
    if not left or not right:
        return True
    # Drop single-letter initials and credential-like tokens.
    left = {t for t in left if len(t) > 1}
    right = {t for t in right if len(t) > 1}
    if not left or not right:
        return True
    return bool(left.intersection(right))


def filled_count(title: Optional[str], company: Optional[str], location: Optional[str]) -> int:
    return sum(1 for value in (title, company, location) if value and str(value).strip())


def verification_status(title: Optional[str], company: Optional[str], location: Optional[str]) -> str:
    count = filled_count(title, company, location)
    if count == 3:
        return "Verified"
    if count >= 1:
        return "Partial"
    return "Unverified"


def _values_differ(found: Optional[str], prior: str) -> Optional[bool]:
    if not found or not prior:
        return None
    a = _norm_text(found)
    b = _norm_text(prior)
    if not a or not b:
        return None
    if a == b or a in b or b in a:
        return False
    a_toks = set(tokenize_org(found) or a.split())
    b_toks = set(tokenize_org(prior) or b.split())
    if a_toks and b_toks and a_toks.intersection(b_toks):
        # Shared tokens can still be a refinement (US -> Austin, TX).
        if a_toks.issubset(b_toks) or b_toks.issubset(a_toks):
            return False
        return True
    return True


def changed_vs_jobadder(
    *,
    title: Optional[str],
    company: Optional[str],
    location: Optional[str],
    hints: Dict[str, str],
) -> str:
    comparisons = [
        _values_differ(title, historical_title(hints)),
        _values_differ(company, historical_employer(hints)),
        _values_differ(location, historical_location(hints)),
    ]
    known = [c for c in comparisons if c is not None]
    if not known:
        return "Unclear"
    if any(known):
        return "Yes"
    if filled_count(title, company, location) < 3:
        return "Unclear"
    return "No"


def cap_confidence(confidence: Optional[str], *, aggregator_only: bool, data_conflict: bool) -> str:
    current = (confidence or "low").lower()
    if current not in {"high", "medium", "low"}:
        current = "low"
    if aggregator_only and current == "high":
        current = "medium"
    if data_conflict and current == "high":
        current = "medium"
    return current


def detect_data_conflict(
    *,
    input_name: str,
    input_url: str,
    extracted_name: Optional[str],
    found_company: Optional[str],
    public_linkedin_url: Optional[str],
    hints: Dict[str, str],
    notes: str,
    overlap: bool,
) -> Tuple[bool, str]:
    reasons: List[str] = []
    if extracted_name and input_name and not names_loosely_match(input_name, extracted_name):
        reasons.append("extracted name does not match spreadsheet name")

    stored = normalize_profile_url(input_url)
    public = normalize_profile_url(public_linkedin_url or "")
    if (
        stored.url_type == "public_in"
        and public.url_type == "public_in"
        and stored.slug
        and public.slug
        and stored.slug.lower() != public.slug.lower()
        and not overlap
    ):
        reasons.append("stored public slug resolved to a different profile without employer overlap")

    if historical_employer(hints) and found_company and not overlap:
        reasons.append("no historical employer or domain overlap")

    notes_l = (notes or "").lower()
    if any(tok in notes_l for tok in ("wrong person", "unrelated", "different person", "namesake")):
        reasons.append("notes indicate a possible wrong-person match")

    if reasons:
        return True, "; ".join(reasons)
    return False, ""


def apply_identity_guards(
    profile: ExtractedProfile,
    *,
    input_name: str,
    input_url: str,
    context_hints: Dict[str, str],
) -> ExtractedProfile:
    """Post-process a model result with overlap, aggregator, and conflict rules."""
    notes = profile.notes or ""
    source = profile.source_url
    public_li = profile.public_linkedin_url or public_linkedin_url_from_text(
        profile.public_linkedin_url, source, notes, input_url
    )
    overlap = employer_overlap(profile.company, context_hints, notes=notes)
    aggregator_only = bool(profile.aggregator_only) or (
        is_aggregator_url(source) and not public_li
    )
    # If the only cited source is an aggregator, cap confidence even when a LI URL exists.
    if is_aggregator_url(source):
        aggregator_only = True

    conflict, conflict_reason = detect_data_conflict(
        input_name=input_name,
        input_url=input_url,
        extracted_name=profile.name,
        found_company=profile.company,
        public_linkedin_url=public_li,
        hints=context_hints,
        notes=notes,
        overlap=overlap,
    )
    if profile.data_conflict:
        conflict = True

    # Wrong-person / no-overlap: do not trust filled fields blindly.
    title = profile.title
    company = profile.company
    location = profile.location
    if conflict and not overlap:
        title = None
        company = None
        # Keep location only when it is independently useful? Safer to blank all found fields.
        location = None
        public_li = None

    confidence = cap_confidence(
        profile.confidence,
        aggregator_only=aggregator_only,
        data_conflict=conflict,
    )
    extra_notes = []
    if aggregator_only:
        extra_notes.append("Aggregator-only source; confidence capped at Medium.")
    if conflict:
        extra_notes.append(f"Data Conflict: {conflict_reason or 'identity not corroborated'}.")
    if overlap and historical_employer(context_hints):
        extra_notes.append("Historical employer/domain overlap confirmed.")
    merged_notes = " ".join(part for part in [notes, *extra_notes] if part).strip()

    return ExtractedProfile(
        name=profile.name,
        title=title,
        company=company,
        location=location,
        source_url=source,
        public_linkedin_url=public_li,
        confidence=confidence,  # type: ignore[arg-type]
        notes=merged_notes[:500],
        identity_overlap=overlap,
        aggregator_only=aggregator_only,
        data_conflict=conflict,
    )


def merge_pass_results(pass1: ExtractedProfile, pass2: ExtractedProfile) -> ExtractedProfile:
    """Fill Pass 1 blanks from Pass 2 without overwriting corroborated Pass 1 fields."""
    def pick(a: Optional[str], b: Optional[str]) -> Optional[str]:
        return a if a else b

    # If Pass 1 was a conflict/no-overlap blank slate, prefer Pass 2 when it has overlap.
    if pass1.data_conflict and not pass1.identity_overlap and pass2.identity_overlap:
        chosen = pass2
    elif pass2.data_conflict and not pass2.identity_overlap and pass1.identity_overlap:
        chosen = pass1
    else:
        chosen = ExtractedProfile(
            name=pick(pass1.name, pass2.name),
            title=pick(pass1.title, pass2.title),
            company=pick(pass1.company, pass2.company),
            location=pick(pass1.location, pass2.location),
            source_url=pick(pass2.source_url, pass1.source_url) if not pass1.title or not pass1.company or not pass1.location else (pass1.source_url or pass2.source_url),
            public_linkedin_url=pick(pass1.public_linkedin_url, pass2.public_linkedin_url),
            confidence=pass2.confidence if filled_count(pass2.title, pass2.company, pass2.location) > filled_count(pass1.title, pass1.company, pass1.location) else pass1.confidence,
            notes=" | ".join(part for part in (pass1.notes, f"Pass 2: {pass2.notes}" if pass2.notes else "") if part),
            identity_overlap=bool(pass1.identity_overlap or pass2.identity_overlap),
            aggregator_only=bool(pass1.aggregator_only and pass2.aggregator_only),
            data_conflict=bool(pass1.data_conflict and pass2.data_conflict),
        )
    return chosen


def needs_pass2(profile: ExtractedProfile) -> bool:
    status = verification_status(profile.title, profile.company, profile.location)
    if status in {"Partial", "Unverified"}:
        return True
    if profile.data_conflict:
        return True
    if profile.identity_overlap is False:
        return True
    return False
