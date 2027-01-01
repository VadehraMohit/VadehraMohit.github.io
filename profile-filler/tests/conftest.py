"""Shared pytest fixtures and workbook builders."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import List, Sequence

import openpyxl
import pytest


def build_xlsx_bytes(
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
    sheet_name: str = "Contacts",
    extra_sheets: dict[str, tuple[Sequence[str], Sequence[Sequence[object]]]] | None = None,
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(list(headers))
    for row in rows:
        ws.append(list(row))

    if extra_sheets:
        for name, (s_headers, s_rows) in extra_sheets.items():
            extra_ws = wb.create_sheet(title=name)
            extra_ws.append(list(s_headers))
            for r in s_rows:
                extra_ws.append(list(r))

    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.fixture
def sample_xlsx_path(tmp_path: Path) -> Path:
    data = build_xlsx_bytes(
        headers=["Full Name", "Profile URL", "Region"],
        rows=[
            ["Ada Lovelace", "https://example.org/ada", "UK"],
            ["Alan Turing", "https://example.org/alan", "UK"],
            ["Grace Hopper", "https://example.org/grace", "US"],
        ],
    )
    path = tmp_path / "contacts.xlsx"
    path.write_bytes(data)
    return path
