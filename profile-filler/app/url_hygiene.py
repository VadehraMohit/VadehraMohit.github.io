"""LinkedIn URL normalization, classification, and upfront hygiene statistics.

Lessons from the free-only 1,421-row run:
- Strip trailing overlays such as /detail/contact-info/ and /detail/overlay/.
- Lowercase /IN/ to /in/, upgrade http to https, and canonicalize the host.
- Classify public /in/, enterprise /recruiter/profile/, and legacy /pub/ or /profile/view URLs.
- Never treat a stored slug as proof of identity; later identity checks still apply.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

UrlType = str  # public_in | enterprise_recruiter | legacy_pub_or_profile | other | missing

_TRAILING_OVERLAYS = (
    "/detail/contact-info",
    "/detail/overlay",
    "/overlay/contact-info",
)

_LINKEDIN_HOSTS = {"linkedin.com", "www.linkedin.com"}


@dataclass
class NormalizedUrl:
    original: str
    normalized: str
    url_type: UrlType
    slug: str = ""
    fixes: List[str] = field(default_factory=list)


@dataclass
class UrlHygieneSummary:
    total_rows: int = 0
    url_type_counts: Dict[str, int] = field(default_factory=dict)
    normalization_fixes: Dict[str, int] = field(default_factory=dict)
    changed_count: int = 0

    def as_dict(self) -> Dict[str, object]:
        return {
            "total_rows": self.total_rows,
            "url_type_counts": dict(self.url_type_counts),
            "normalization_fixes": dict(self.normalization_fixes),
            "changed_count": self.changed_count,
        }


def _ensure_scheme(raw: str) -> Tuple[str, List[str]]:
    cleaned = raw.strip()
    fixes: List[str] = []
    if not cleaned:
        return "", fixes
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", cleaned):
        if "." in cleaned and " " not in cleaned:
            cleaned = f"https://{cleaned}"
            fixes.append("added_https_scheme")
        else:
            return cleaned, fixes
    return cleaned, fixes


def classify_linkedin_url(url: str) -> Tuple[UrlType, str]:
    """Return (url_type, public_slug_or_empty)."""
    if not url:
        return "missing", ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return "other", ""

    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return "other", ""

    first = segments[0].lower()
    if first == "in" and len(segments) >= 2:
        return "public_in", segments[1]
    if first == "recruiter" and len(segments) >= 2 and segments[1].lower() == "profile":
        return "enterprise_recruiter", ""
    if first == "talent":
        return "enterprise_recruiter", ""
    if first == "pub" or (first == "profile" and len(segments) >= 2 and segments[1].lower() == "view"):
        slug = segments[1] if first == "pub" and len(segments) >= 2 else ""
        return "legacy_pub_or_profile", slug
    return "other", ""


def normalize_profile_url(raw_url: str) -> NormalizedUrl:
    """Normalize a spreadsheet profile URL and classify LinkedIn URL types."""
    original = (raw_url or "").strip()
    if not original:
        return NormalizedUrl(original="", normalized="", url_type="missing")

    cleaned, fixes = _ensure_scheme(original)
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return NormalizedUrl(original=original, normalized=original, url_type="other")

    scheme = parsed.scheme.lower()
    if scheme == "http":
        scheme = "https"
        fixes.append("upgraded_http_to_https")

    host = parsed.netloc.lower()
    if host.startswith("www."):
        host_canon = host
    else:
        host_canon = host
    if host in {"linkedin.com", "www.linkedin.com"} or host.endswith(".linkedin.com"):
        if host != "www.linkedin.com":
            host_canon = "www.linkedin.com"
            fixes.append("canonicalized_host")

    path = parsed.path or ""
    # Lowercase LinkedIn /IN/ prefix while preserving the slug.
    if re.search(r"/IN/", path):
        path = re.sub(r"/IN/", "/in/", path, count=1)
        fixes.append("lowercased_in_prefix")
    path = re.sub(r"/in/", "/in/", path, flags=re.IGNORECASE) if "linkedin.com" in host else path

    stripped_path = path.rstrip("/")
    lower_path = stripped_path.lower()
    for overlay in _TRAILING_OVERLAYS:
        if lower_path.endswith(overlay):
            stripped_path = stripped_path[: -len(overlay)]
            if overlay.endswith("contact-info"):
                fixes.append("stripped_detail_contact_info")
            else:
                fixes.append("stripped_detail_overlay_view")
            break

    query = parsed.query
    if query:
        # LinkedIn profile identity never depends on query strings.
        if "linkedin.com" in host:
            query = ""
            fixes.append("stripped_query_params")
        else:
            tracking = {
                "trk", "trkinfo", "originalsubdomain", "lipi", "licu", "midtoken",
                "midsig", "eid", "otptoken", "refid", "trackingid", "utm_source",
                "utm_medium", "utm_campaign", "utm_content", "utm_term",
            }
            kept = [
                (k, v)
                for k, v in parse_qsl(query, keep_blank_values=True)
                if k.lower() not in tracking
            ]
            new_query = urlencode(kept) if kept else ""
            if new_query != parsed.query:
                query = new_query
                fixes.append("stripped_query_params")

    normalized = urlunparse((scheme, host_canon, stripped_path, "", query, ""))
    url_type, slug = classify_linkedin_url(normalized)
    # Deduplicate fix labels while preserving order.
    seen = set()
    ordered_fixes = []
    for item in fixes:
        if item not in seen:
            seen.add(item)
            ordered_fixes.append(item)
    if normalized == original:
        ordered_fixes = [f for f in ordered_fixes if f != "added_https_scheme"] or ordered_fixes

    return NormalizedUrl(
        original=original,
        normalized=normalized,
        url_type=url_type,
        slug=slug,
        fixes=ordered_fixes,
    )


def summarize_url_hygiene(urls: Iterable[str]) -> UrlHygieneSummary:
    summary = UrlHygieneSummary()
    type_counts: Dict[str, int] = {}
    fix_counts: Dict[str, int] = {}
    changed = 0
    total = 0
    for raw in urls:
        total += 1
        item = normalize_profile_url(raw)
        type_counts[item.url_type] = type_counts.get(item.url_type, 0) + 1
        if item.normalized and item.normalized != item.original:
            changed += 1
        for fix in item.fixes:
            fix_counts[fix] = fix_counts.get(fix, 0) + 1
    summary.total_rows = total
    summary.url_type_counts = type_counts
    summary.normalization_fixes = fix_counts
    summary.changed_count = changed
    return summary


def public_linkedin_url_from_text(*candidates: Optional[str]) -> Optional[str]:
    """Pick the first canonical public /in/ URL from candidate strings."""
    for raw in candidates:
        if not raw:
            continue
        item = normalize_profile_url(raw)
        if item.url_type == "public_in" and item.normalized:
            return item.normalized
        # Search free text for a LinkedIn /in/ URL.
        match = re.search(
            r"https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9_\-%]+/?",
            raw,
            flags=re.IGNORECASE,
        )
        if match:
            found = normalize_profile_url(match.group(0))
            if found.url_type == "public_in":
                return found.normalized
    return None
