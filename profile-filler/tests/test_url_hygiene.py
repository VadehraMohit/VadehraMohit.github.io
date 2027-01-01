"""Tests for LinkedIn URL normalization and classification."""

from app.url_hygiene import (
    classify_linkedin_url,
    normalize_profile_url,
    public_linkedin_url_from_text,
    summarize_url_hygiene,
)


def test_strips_contact_info_overlay_and_lowercases_in_prefix() -> None:
    item = normalize_profile_url(
        "http://linkedin.com/IN/jane-example-123/detail/contact-info/?trk=foo"
    )
    assert item.normalized == "https://www.linkedin.com/in/jane-example-123"
    assert item.url_type == "public_in"
    assert item.slug == "jane-example-123"
    assert "stripped_detail_contact_info" in item.fixes
    assert "lowercased_in_prefix" in item.fixes
    assert "upgraded_http_to_https" in item.fixes
    assert "canonicalized_host" in item.fixes
    assert "stripped_query_params" in item.fixes


def test_classifies_enterprise_recruiter_and_legacy_urls() -> None:
    recruiter = normalize_profile_url(
        "https://www.linkedin.com/recruiter/profile/12345,PTS,PTS"
    )
    assert recruiter.url_type == "enterprise_recruiter"
    legacy = normalize_profile_url("https://www.linkedin.com/pub/jane-example/1/2/3")
    assert legacy.url_type == "legacy_pub_or_profile"
    kind, slug = classify_linkedin_url("https://www.linkedin.com/in/jane-example")
    assert kind == "public_in"
    assert slug == "jane-example"


def test_summarize_url_hygiene_counts_types_and_fixes() -> None:
    summary = summarize_url_hygiene(
        [
            "https://www.linkedin.com/in/jane-example/detail/contact-info/",
            "https://www.linkedin.com/recruiter/profile/1,PTS,PTS",
            "https://www.linkedin.com/pub/legacy-person/x",
            "",
        ]
    )
    assert summary.total_rows == 4
    assert summary.url_type_counts["public_in"] == 1
    assert summary.url_type_counts["enterprise_recruiter"] == 1
    assert summary.url_type_counts["legacy_pub_or_profile"] == 1
    assert summary.url_type_counts["missing"] == 1
    assert summary.normalization_fixes["stripped_detail_contact_info"] == 1
    assert summary.changed_count >= 1


def test_public_linkedin_url_from_notes_text() -> None:
    found = public_linkedin_url_from_text(
        "See https://linkedin.com/in/Jane-Example-Public for the current profile."
    )
    assert found == "https://www.linkedin.com/in/Jane-Example-Public"
