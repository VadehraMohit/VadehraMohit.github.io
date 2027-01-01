"""Excel (.xlsx) reading, column auto-detection, and atomic styled output writing."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.models import RowResult, RowStatus, SheetInspection

OUTPUT_COLUMNS: Tuple[str, ...] = (
    "Extracted Name",
    "Extracted Title",
    "Extracted Company",
    "Extracted Location",
    "Confidence",
    "Extraction Status",
    "Extraction Notes",
)

_NAME_HEADER_EXACT = {
    "name",
    "full name",
    "fullname",
    "person",
    "person name",
    "contact",
    "contact name",
    "candidate",
    "candidate name",
    "profile name",
    "lead name",
    "member",
    "speaker",
}

_URL_HEADER_EXACT = {
    "url",
    "urls",
    "link",
    "links",
    "profile url",
    "profile link",
    "profile",
    "website",
    "homepage",
    "web",
    "webpage",
    "linkedin",
    "linkedin url",
    "source url",
    "page url",
}

_URL_VALUE_RE = re.compile(r"^https?://\S+", re.IGNORECASE)


@dataclass
class InputRow:
    row_index: int  # 1-based Excel worksheet row number (header is row 1)
    name: str
    url: str


def _normalize_header(value: object) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def _cell_to_str(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def detect_columns(
    headers: List[str], sample_rows: List[Dict[str, str]]
) -> Tuple[Optional[str], Optional[str]]:
    """Heuristically detect the Name and URL columns from headers and sample cell values."""
    detected_url: Optional[str] = None
    detected_name: Optional[str] = None

    lower_map = {h: h.lower().strip() for h in headers if h}

    # 1. Exact or substring match for URL header
    for header, low in lower_map.items():
        if low in _URL_HEADER_EXACT:
            detected_url = header
            break
    if detected_url is None:
        for header, low in lower_map.items():
            if any(tok in low for tok in ("url", "link", "website", "linkedin", "http", "profile")):
                detected_url = header
                break

    # 2. Value-based fallback for URL column if header names are generic
    if detected_url is None and sample_rows:
        best_header: Optional[str] = None
        best_hits = 0
        for header in headers:
            if not header:
                continue
            hits = sum(
                1 for row in sample_rows if _URL_VALUE_RE.match(row.get(header, "").strip())
            )
            if hits > best_hits:
                best_hits = hits
                best_header = header
        if best_hits > 0:
            detected_url = best_header

    # 3. Exact or substring match for Name header (excluding chosen URL column)
    for header, low in lower_map.items():
        if header == detected_url:
            continue
        if low in _NAME_HEADER_EXACT:
            detected_name = header
            break
    if detected_name is None:
        for header, low in lower_map.items():
            if header == detected_url:
                continue
            if "name" in low or "person" in low or "contact" in low:
                detected_name = header
                break

    return detected_name, detected_url


def inspect_workbook(path: Path, preview_limit: int = 5) -> Tuple[List[SheetInspection], str]:
    """Inspect all sheets of an .xlsx workbook and auto-detect Name/URL columns."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        inspections: List[SheetInspection] = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(values_only=True)
            raw_headers = next(rows_iter, None)
            if not raw_headers:
                inspections.append(
                    SheetInspection(
                        sheet_name=sheet_name,
                        headers=[],
                        row_count=0,
                        detected_name_column=None,
                        detected_url_column=None,
                        preview_rows=[],
                    )
                )
                continue

            headers: List[str] = []
            seen: Dict[str, int] = {}
            for idx, val in enumerate(raw_headers, start=1):
                base = _normalize_header(val) or f"Column {idx}"
                if base in seen:
                    seen[base] += 1
                    headers.append(f"{base} ({seen[base]})")
                else:
                    seen[base] = 1
                    headers.append(base)

            data_row_count = 0
            sample_for_detection: List[Dict[str, str]] = []
            preview_rows: List[Dict[str, str]] = []

            for raw_row in rows_iter:
                if not any(cell is not None and str(cell).strip() != "" for cell in raw_row):
                    continue
                data_row_count += 1
                if len(sample_for_detection) < 25:
                    row_dict = {
                        headers[i]: _cell_to_str(raw_row[i] if i < len(raw_row) else None)
                        for i in range(len(headers))
                    }
                    sample_for_detection.append(row_dict)
                    if len(preview_rows) < preview_limit:
                        preview_rows.append(row_dict)

            detected_name, detected_url = detect_columns(headers, sample_for_detection)
            inspections.append(
                SheetInspection(
                    sheet_name=sheet_name,
                    headers=headers,
                    row_count=data_row_count,
                    detected_name_column=detected_name,
                    detected_url_column=detected_url,
                    preview_rows=preview_rows,
                )
            )

        if not inspections:
            raise ValueError("Workbook contains no worksheets.")

        # Prefer first non-empty sheet with a detected URL column, else first non-empty sheet.
        default_sheet = inspections[0].sheet_name
        for insp in inspections:
            if insp.row_count > 0 and insp.detected_url_column:
                default_sheet = insp.sheet_name
                break
        else:
            for insp in inspections:
                if insp.row_count > 0:
                    default_sheet = insp.sheet_name
                    break

        return inspections, default_sheet
    finally:
        wb.close()


def read_input_rows(
    path: Path,
    sheet_name: str,
    url_column: str,
    name_column: Optional[str] = None,
) -> Tuple[List[str], List[InputRow]]:
    """Read non-empty data rows with exact 1-based Excel worksheet row indices."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name not in wb.sheetnames:
            raise ValueError(f"Worksheet '{sheet_name}' not found in workbook.")
        ws = wb[sheet_name]
        rows_iter = ws.iter_rows(values_only=True)
        raw_headers = next(rows_iter, None)
        if not raw_headers:
            raise ValueError(f"Worksheet '{sheet_name}' is empty.")

        headers: List[str] = []
        seen: Dict[str, int] = {}
        for idx, val in enumerate(raw_headers, start=1):
            base = _normalize_header(val) or f"Column {idx}"
            if base in seen:
                seen[base] += 1
                headers.append(f"{base} ({seen[base]})")
            else:
                seen[base] = 1
                headers.append(base)

        if url_column not in headers:
            raise ValueError(f"URL column '{url_column}' not found in worksheet '{sheet_name}'.")
        url_idx = headers.index(url_column)

        name_idx: Optional[int] = None
        if name_column:
            if name_column not in headers:
                raise ValueError(
                    f"Name column '{name_column}' not found in worksheet '{sheet_name}'."
                )
            name_idx = headers.index(name_column)

        input_rows: List[InputRow] = []
        for excel_row_num, raw_row in enumerate(rows_iter, start=2):
            if not any(cell is not None and str(cell).strip() != "" for cell in raw_row):
                continue
            url_val = _cell_to_str(raw_row[url_idx] if url_idx < len(raw_row) else None)
            name_val = (
                _cell_to_str(raw_row[name_idx] if name_idx < len(raw_row) else None)
                if name_idx is not None
                else ""
            )
            input_rows.append(InputRow(row_index=excel_row_num, name=name_val, url=url_val))

        return headers, input_rows
    finally:
        wb.close()


_HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
_HEADER_FONT = Font(color="FFFFFF", bold=True, size=11)
_STATUS_FILLS = {
    RowStatus.SUCCESS: PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
    RowStatus.BLOCKED: PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
    RowStatus.SKIPPED: PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid"),
    RowStatus.ERROR: PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
    RowStatus.PENDING: PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid"),
    RowStatus.PROCESSING: PatternFill(start_color="E0E7FF", end_color="E0E7FF", fill_type="solid"),
}


def write_results_workbook(
    source_path: Path,
    output_path: Path,
    sheet_name: str,
    results: List[RowResult],
) -> Path:
    """Write extracted results into a copy of the original workbook atomically.

    All original sheets and columns are preserved. Output columns are appended
    (or updated in place if they already exist) on the target worksheet.
    """
    wb = openpyxl.load_workbook(source_path)
    try:
        if sheet_name not in wb.sheetnames:
            raise ValueError(f"Worksheet '{sheet_name}' not found in source workbook.")
        ws = wb[sheet_name]

        # Map existing header names to 1-based column indices.
        existing_headers: Dict[str, int] = {}
        max_col = ws.max_column or 0
        for col_idx in range(1, max_col + 1):
            label = _normalize_header(ws.cell(row=1, column=col_idx).value)
            if label:
                existing_headers[label] = col_idx

        output_col_map: Dict[str, int] = {}
        next_col = max_col + 1
        for col_name in OUTPUT_COLUMNS:
            if col_name in existing_headers:
                col_idx = existing_headers[col_name]
            else:
                col_idx = next_col
                next_col += 1
                cell = ws.cell(row=1, column=col_idx, value=col_name)
                cell.fill = _HEADER_FILL
                cell.font = _HEADER_FONT
                cell.alignment = Alignment(vertical="center", horizontal="left")
            output_col_map[col_name] = col_idx

        for row_res in results:
            r = row_res.row_index
            values = {
                "Extracted Name": row_res.extracted_name or "",
                "Extracted Title": row_res.extracted_title or "",
                "Extracted Company": row_res.extracted_company or "",
                "Extracted Location": row_res.extracted_location or "",
                "Confidence": row_res.confidence or "",
                "Extraction Status": row_res.status.value,
                "Extraction Notes": row_res.notes or "",
            }
            for col_name, val in values.items():
                cell = ws.cell(row=r, column=output_col_map[col_name], value=val)
                cell.alignment = Alignment(vertical="top", wrap_text=(col_name == "Extraction Notes"))
                if col_name == "Extraction Status":
                    fill = _STATUS_FILLS.get(row_res.status)
                    if fill:
                        cell.fill = fill

        ws.freeze_panes = "A2"

        # Apply sensible column widths for output columns.
        widths = {
            "Extracted Name": 24,
            "Extracted Title": 30,
            "Extracted Company": 26,
            "Extracted Location": 24,
            "Confidence": 13,
            "Extraction Status": 18,
            "Extraction Notes": 44,
        }
        for col_name, width in widths.items():
            col_letter = get_column_letter(output_col_map[col_name])
            ws.column_dimensions[col_letter].width = width

        output_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp_output_", suffix=".xlsx", dir=str(output_path.parent)
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            wb.save(tmp_path)
            os.replace(tmp_path, output_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return output_path
    finally:
        wb.close()
