#!/usr/bin/env python3
"""Generate sample_profiles.xlsx for testing Profile Filler locally."""

from __future__ import annotations

from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

SAMPLE_ROWS = [
    (
        "Mohit Vadehra",
        "https://vadehramohit.github.io/",
        "Personal Site",
        "Public portfolio homepage",
    ),
    (
        "Guido van Rossum",
        "https://en.wikipedia.org/wiki/Guido_van_Rossum",
        "Public Bio",
        "Wikipedia public profile",
    ),
    (
        "Satya Nadella",
        "https://en.wikipedia.org/wiki/Satya_Nadella",
        "Executive Bio",
        "Public executive biography",
    ),
    (
        "Fei-Fei Li",
        "https://en.wikipedia.org/wiki/Fei-Fei_Li",
        "Academic Bio",
        "Public academic profile",
    ),
    (
        "Example Placeholder",
        "https://example.com/",
        "Minimal Page",
        "Demonstrates low-confidence handling when profile fields are absent",
    ),
    (
        "Missing Link Contact",
        "",
        "Edge Case",
        "Demonstrates clean atomic row skipping without halting the batch",
    ),
]


def generate_sample_workbook(destination: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Contacts"

    headers = ["Full Name", "Profile URL", "Category", "Notes"]
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)

    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=text)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center", horizontal="left")

    for row_idx, row_vals in enumerate(SAMPLE_ROWS, start=2):
        for col_idx, val in enumerate(row_vals, start=1):
            ws.cell(row=row_idx, column=col_idx, value=val)

    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 50
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 48
    ws.freeze_panes = "A2"

    destination.parent.mkdir(parents=True, exist_ok=True)
    wb.save(destination)
    return destination


CANDIDATE_HEADERS = [
    "Candidate",
    "JobAdder location",
    "JobAdder job title",
    "JobAdder employer",
    "Location found",
    "Job title found",
    "Employer found",
    "Renewables evidence",
    "JobAdder LinkedIn",
]

# Synthetic rows only — no real candidate PII.
CANDIDATE_ROWS = [
    (
        "Avery Chen",
        "Austin, TX",
        "Project Director",
        "SunGrid LLC",
        None,
        None,
        None,
        "Utility solar",
        "https://www.linkedin.com/in/avery-chen-example/detail/contact-info/",
    ),
    (
        "Jordan Hale",
        "Denver, CO",
        "Wind Engineer",
        "Breeze Power",
        None,
        None,
        None,
        "Onshore wind",
        "https://www.linkedin.com/recruiter/profile/100001,PTS,PTS",
    ),
    (
        "Samira Patel",
        "United States",
        "Development Manager",
        "Northline Storage",
        None,
        None,
        None,
        "Battery storage",
        "http://linkedin.com/IN/samira-patel-example",
    ),
    (
        "Chris Nguyen,",
        "Portland, OR",
        "Interconnection Lead",
        "Cascade Renewables",
        None,
        None,
        None,
        "Grid interconnection",
        "https://www.linkedin.com/pub/chris-nguyen-example/1/2/3",
    ),
]


def generate_candidate_sample_workbook(destination: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "US"
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=11)
    for col_idx, text in enumerate(CANDIDATE_HEADERS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=text)
        cell.fill = header_fill
        cell.font = header_font
    for row_idx, row_vals in enumerate(CANDIDATE_ROWS, start=2):
        for col_idx, val in enumerate(row_vals, start=1):
            ws.cell(row=row_idx, column=col_idx, value=val)
    ws.freeze_panes = "A2"
    destination.parent.mkdir(parents=True, exist_ok=True)
    wb.save(destination)
    return destination


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    out = root / "sample_profiles.xlsx"
    generate_sample_workbook(out)
    candidates = root / "sample_candidates.xlsx"
    generate_candidate_sample_workbook(candidates)
    print(f"Generated {out}")
    print(f"Generated {candidates}")
