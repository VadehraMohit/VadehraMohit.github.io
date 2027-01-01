"""Tests for Excel workbook inspection, auto-detection, context/target mapping, and atomic writing."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from app.excel_io import (
    OUTPUT_COLUMNS,
    detect_columns,
    inspect_workbook,
    read_input_rows,
    write_results_workbook,
)
from app.models import RowResult, RowStatus, SKIP_TARGET, TargetColumnMapping
from tests.conftest import build_xlsx_bytes


def test_detect_columns_standard_headers() -> None:
    headers = ["ID", "Full Name", "Profile URL", "Notes"]
    name_col, url_col = detect_columns(headers, [])
    assert name_col == "Full Name"
    assert url_col == "Profile URL"


def test_detect_columns_value_fallback_for_generic_headers() -> None:
    headers = ["Col A", "Person", "Col C"]
    samples = [
        {"Col A": "1", "Person": "Jane Doe", "Col C": "https://example.com/jane"},
        {"Col A": "2", "Person": "John Smith", "Col C": "https://example.com/john"},
    ]
    name_col, url_col = detect_columns(headers, samples)
    assert name_col == "Person"
    assert url_col == "Col C"


def test_inspect_workbook_detects_empty_targets_context_and_linkedin_mode(tmp_path: Path) -> None:
    raw = build_xlsx_bytes(
        headers=[
            "Candidate",
            "JobAdder location",
            "JobAdder job title",
            "JobAdder employer",
            "Location found",
            "Job title found",
            "Employer found",
            "Renewables evidence",
            "JobAdder LinkedIn",
        ],
        rows=[
            [
                "Jane Example",
                "Austin, TX",
                "Project Director",
                "SunGrid LLC",
                None,
                None,
                None,
                "Utility solar",
                "https://www.linkedin.com/in/jane-example",
            ],
            [
                "John Sample",
                "Denver, CO",
                "Wind Engineer",
                "Breeze Power",
                None,
                None,
                None,
                "Onshore wind",
                "https://www.linkedin.com/recruiter/profile/999999,PTS,PTS",
            ],
        ],
        sheet_name="US",
    )
    path = tmp_path / "linkedin_batch.xlsx"
    path.write_bytes(raw)

    sheets, default_sheet = inspect_workbook(path)
    assert default_sheet == "US"
    s = sheets[0]
    assert s.detected_name_column == "Candidate"
    assert s.detected_url_column == "JobAdder LinkedIn"
    assert s.detected_target_columns == {
        "name": None,
        "title": "Job title found",
        "company": "Employer found",
        "location": "Location found",
    }
    assert s.detected_context_columns == [
        "JobAdder location",
        "JobAdder job title",
        "JobAdder employer",
        "Renewables evidence",
    ]
    assert s.linkedin_url_ratio == 1.0
    assert s.recommended_enrichment_mode == "web_search"
    assert s.url_hygiene["url_type_counts"]["public_in"] == 1
    assert s.url_hygiene["url_type_counts"]["enterprise_recruiter"] == 1


def test_inspect_workbook_multi_sheet_and_blank_rows(tmp_path: Path) -> None:
    raw = build_xlsx_bytes(
        headers=["Title", "Value"],
        rows=[["Summary", "No URLs here"]],
        sheet_name="Readme",
        extra_sheets={
            "Leads": (
                ["Contact Name", "Website", "Company"],
                [
                    ["Alice Chen", "https://alice.example.com", "Acme"],
                    [None, None, None],
                    ["Bob Patel", "https://bob.example.com", "Globex"],
                ],
            )
        },
    )
    path = tmp_path / "multi.xlsx"
    path.write_bytes(raw)

    sheets, default_sheet = inspect_workbook(path)
    assert len(sheets) == 2
    assert default_sheet == "Leads"

    leads = next(s for s in sheets if s.sheet_name == "Leads")
    assert leads.row_count == 2
    assert leads.detected_name_column == "Contact Name"
    assert leads.detected_url_column == "Website"
    assert leads.recommended_enrichment_mode == "auto"

    _, rows = read_input_rows(
        path,
        "Leads",
        url_column="Website",
        name_column="Contact Name",
        context_columns=["Company"],
    )
    assert [(r.row_index, r.name, r.url, r.context_hints) for r in rows] == [
        (2, "Alice Chen", "https://alice.example.com", {"Company": "Acme"}),
        (4, "Bob Patel", "https://bob.example.com", {"Company": "Globex"}),
    ]


def test_write_results_preserves_original_columns_and_is_idempotent(tmp_path: Path) -> None:
    raw = build_xlsx_bytes(
        headers=["Full Name", "Profile URL", "Internal ID"],
        rows=[
            ["Ada Lovelace", "https://example.org/ada", "EMP-01"],
            ["Alan Turing", "https://example.org/alan", "EMP-02"],
        ],
        extra_sheets={"Meta": (["Key", "Val"], [["Owner", "Mohit"]])},
    )
    src = tmp_path / "input.xlsx"
    out = tmp_path / "output.xlsx"
    src.write_bytes(raw)

    first_pass = [
        RowResult(
            row_index=2,
            input_name="Ada Lovelace",
            input_url="https://example.org/ada",
            status=RowStatus.SUCCESS,
            extracted_name="Ada Lovelace",
            extracted_title="Mathematician",
            extracted_company="Analytical Engine",
            extracted_location="London, UK",
            source_url="https://example.org/ada",
            confidence="high",
            notes="Extracted from public bio",
        ),
        RowResult(
            row_index=3,
            input_name="Alan Turing",
            input_url="https://example.org/alan",
            status=RowStatus.PENDING,
        ),
    ]
    write_results_workbook(src, out, "Contacts", first_pass)

    second_pass = [
        first_pass[0],
        RowResult(
            row_index=3,
            input_name="Alan Turing",
            input_url="https://example.org/alan",
            status=RowStatus.BLOCKED,
            notes="Access forbidden (HTTP 403)",
        ),
    ]
    write_results_workbook(out, out, "Contacts", second_pass)

    wb = openpyxl.load_workbook(out)
    try:
        assert "Meta" in wb.sheetnames
        ws = wb["Contacts"]
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        assert headers[:3] == ["Full Name", "Profile URL", "Internal ID"]
        assert headers[3:] == list(OUTPUT_COLUMNS)
        assert len(headers) == 3 + len(OUTPUT_COLUMNS)

        col_idx = {h: i + 1 for i, h in enumerate(headers)}
        assert ws.cell(row=2, column=col_idx["Internal ID"]).value == "EMP-01"
        assert ws.cell(row=2, column=col_idx["Extracted Title"]).value == "Mathematician"
        assert ws.cell(row=2, column=col_idx["Source URL"]).value == "https://example.org/ada"
        assert ws.cell(row=2, column=col_idx["Extraction Status"]).value == "success"
        assert ws.cell(row=3, column=col_idx["Extraction Status"]).value == "blocked"
        assert "403" in ws.cell(row=3, column=col_idx["Notes"]).value
    finally:
        wb.close()


def test_write_results_maps_directly_into_existing_target_columns_and_skips_name(
    tmp_path: Path,
) -> None:
    raw = build_xlsx_bytes(
        headers=["Candidate", "Location found", "Job title found", "Employer found"],
        rows=[["Jane Example", None, None, None]],
        sheet_name="US",
    )
    src = tmp_path / "in.xlsx"
    out = tmp_path / "out.xlsx"
    src.write_bytes(raw)

    mapping = TargetColumnMapping(
        name=SKIP_TARGET,
        title="Job title found",
        company="Employer found",
        location="Location found",
    )
    results = [
        RowResult(
            row_index=2,
            input_name="Jane Example",
            status=RowStatus.SUCCESS,
            extracted_name="Jane Example",
            extracted_title="VP Solar Development",
            extracted_company="Helios Renewables",
            extracted_location="Austin, TX",
            source_url="https://helios.example/team/jane",
            confidence="high",
            notes="Verified on company leadership page",
        )
    ]

    write_results_workbook(src, out, "US", results, target_columns=mapping)

    wb = openpyxl.load_workbook(out)
    try:
        ws = wb["US"]
        headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
        assert "Extracted Name" not in headers
        assert "Extracted Title" not in headers
        assert "Extracted Company" not in headers
        assert "Extracted Location" not in headers
        assert headers[:4] == [
            "Candidate",
            "Location found",
            "Job title found",
            "Employer found",
        ]
        assert "Verification Status" in headers
        assert "Changed vs JobAdder" in headers
        assert "Pass Resolved" in headers
        assert "Public LinkedIn URL" in headers
        assert "Data Conflict" in headers
        assert "Notes" in headers
        assert ws.cell(row=2, column=2).value == "Austin, TX"
        assert ws.cell(row=2, column=3).value == "VP Solar Development"
        assert ws.cell(row=2, column=4).value == "Helios Renewables"
        source_col = headers.index("Source URL") + 1
        assert ws.cell(row=2, column=source_col).value == "https://helios.example/team/jane"
    finally:
        wb.close()
