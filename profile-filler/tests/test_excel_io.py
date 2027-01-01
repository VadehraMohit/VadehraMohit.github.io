"""Tests for Excel workbook inspection, auto-detection, and atomic result writing."""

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
from app.models import RowResult, RowStatus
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


def test_inspect_workbook_multi_sheet_and_blank_rows(tmp_path: Path) -> None:
    raw = build_xlsx_bytes(
        headers=["Title", "Value"],
        rows=[["Summary", "No URLs here"]],
        sheet_name="Readme",
        extra_sheets={
            "Leads": (
                ["Contact Name", "Website"],
                [
                    ["Alice Chen", "https://alice.example.com"],
                    [None, None],
                    ["Bob Patel", "https://bob.example.com"],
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

    _, rows = read_input_rows(path, "Leads", url_column="Website", name_column="Contact Name")
    # Blank row at Excel row 3 is skipped while row indices preserve exact Excel line numbers.
    assert [(r.row_index, r.name, r.url) for r in rows] == [
        (2, "Alice Chen", "https://alice.example.com"),
        (4, "Bob Patel", "https://bob.example.com"),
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

    # Second checkpoint pass updating row 3 must reuse output columns, not duplicate them.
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

        assert ws.cell(row=2, column=3).value == "EMP-01"
        assert ws.cell(row=2, column=5).value == "Mathematician"
        assert ws.cell(row=2, column=9).value == "success"
        assert ws.cell(row=3, column=3).value == "EMP-02"
        assert ws.cell(row=3, column=9).value == "blocked"
        assert "403" in ws.cell(row=3, column=10).value
    finally:
        wb.close()
