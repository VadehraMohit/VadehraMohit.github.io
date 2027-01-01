"""Tests for employer overlap, aggregator capping, and two-pass merge rules."""

from app.identity import (
    apply_identity_guards,
    cap_confidence,
    changed_vs_jobadder,
    employer_overlap,
    merge_pass_results,
    needs_pass2,
    verification_status,
)
from app.models import ExtractedProfile


HINTS = {
    "JobAdder employer": "SunGrid LLC",
    "JobAdder job title": "Project Director",
    "JobAdder location": "Austin, TX",
    "Renewables evidence": "Utility solar",
}


def test_verification_status_buckets() -> None:
    assert verification_status("VP", "Helios", "Austin") == "Verified"
    assert verification_status("VP", None, "Austin") == "Partial"
    assert verification_status(None, None, None) == "Unverified"


def test_employer_overlap_accepts_historical_company_tokens() -> None:
    assert employer_overlap("SunGrid Development", HINTS) is True
    assert employer_overlap("Unrelated Bakery", HINTS, notes="no career overlap") is False


def test_aggregator_source_caps_high_confidence() -> None:
    assert cap_confidence("high", aggregator_only=True, data_conflict=False) == "medium"
    profile = ExtractedProfile(
        name="Jane Example",
        title="Director",
        company="SunGrid LLC",
        location="Austin, TX",
        source_url="https://www.zoominfo.com/p/Jane-Example/1",
        confidence="high",
        notes="Directory listing",
    )
    guarded = apply_identity_guards(
        profile,
        input_name="Jane Example",
        input_url="https://www.linkedin.com/in/jane-example",
        context_hints=HINTS,
    )
    assert guarded.confidence == "medium"
    assert guarded.aggregator_only is True


def test_wrong_person_without_overlap_is_data_conflict_and_fields_blanked() -> None:
    profile = ExtractedProfile(
        name="Jane Other",
        title="CEO",
        company="Ohio Software",
        location="Columbus, OH",
        source_url="https://www.linkedin.com/in/jane-other",
        public_linkedin_url="https://www.linkedin.com/in/jane-other",
        confidence="high",
        notes="Unrelated namesake in Ohio",
    )
    guarded = apply_identity_guards(
        profile,
        input_name="Jane Example",
        input_url="https://www.linkedin.com/in/jane-example",
        context_hints=HINTS,
    )
    assert guarded.data_conflict is True
    assert guarded.title is None
    assert guarded.company is None
    assert guarded.location is None
    assert needs_pass2(guarded) is True


def test_changed_vs_jobadder_detects_employer_move() -> None:
    assert (
        changed_vs_jobadder(
            title="VP Development",
            company="Helios Renewables",
            location="Denver, CO",
            hints=HINTS,
        )
        == "Yes"
    )
    assert (
        changed_vs_jobadder(
            title="Project Director",
            company="SunGrid LLC",
            location="Austin, TX",
            hints=HINTS,
        )
        == "No"
    )


def test_merge_pass_results_fills_blank_fields_from_pass2() -> None:
    pass1 = ExtractedProfile(
        title=None,
        company="SunGrid LLC",
        location="Austin, TX",
        confidence="medium",
        notes="Title missing",
        identity_overlap=True,
    )
    pass2 = ExtractedProfile(
        title="Project Director",
        company="SunGrid LLC",
        location="Austin, TX",
        source_url="https://sungrid.example/team",
        confidence="high",
        notes="Team page lists title",
        identity_overlap=True,
    )
    merged = merge_pass_results(pass1, pass2)
    assert merged.title == "Project Director"
    assert merged.company == "SunGrid LLC"
    assert "Pass 2" in merged.notes
