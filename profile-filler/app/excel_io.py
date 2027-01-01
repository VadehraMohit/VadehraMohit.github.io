"""Excel (.xlsx) reading, auto-detection of input/context/target columns, and atomic styled writing."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.models import (
    APPEND_TARGET,
    EnrichmentMode,
    RowResult,
    RowStatus,
    SKIP_TARGET,
    SheetInspection,
    TargetColumnMapping,
)
from app.url_hygiene import summarize_url_hygiene

OUTPUT_COLUMNS: Tuple[str, ...] = (
    "Extracted Name",
    "Extracted Title",
    "Extracted Company",
    "Extracted Location",
    "Verification Status",
    "Confidence",
    "Changed vs JobAdder",
    "Pass Resolved",
    "Public LinkedIn URL",
    "Source URL",
    "Data Conflict",
    "Extraction Status",
    "Notes",
)

FIELD_DEFAULT_HEADERS: Dict[str, str] = {
    "name": "Extracted Name",
    "title": "Extracted Title",
    "company": "Extracted Company",
    "location": "Extracted Location",
}

METADATA_OUTPUT_COLUMNS: Tuple[str, ...] = (
    "Verification Status",
    "Confidence",
    "Changed vs JobAdder",
    "Pass Resolved",
    "Public LinkedIn URL",
    "Source URL",
    "Data Conflict",
    "Extraction Status",
    "Notes",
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
    "jobadder linkedin",
    "source url",
    "page url",
}

_CONTEXT_KEYWORDS = (
    "location",
    "city",
    "state",
    "country",
    "region",
    "title",
    "role",
    "position",
    "employer",
    "company",
    "organization",
    "org",
    "firm",
    "industry",
    "sector",
    "evidence",
    "department",
    "bio",
    "summary",
    "skills",
    "category",
    "notes",
    "jobadder",
)

_TARGET_HINTS = {
    "location": ("location", "city", "region", "country", "geo"),
    "title": ("title", "role", "position", "designation"),
    "company": ("employer", "company", "organization", "org", "firm"),
    "name": ("name", "person", "candidate"),
}

_DESTINATION_BOOST_WORDS = ("found", "extracted", "new", "updated", "current", "verified", "enriched")

_URL_VALUE_RE = re.compile(r"^https?://\S+", re.IGNORECASE)


@dataclass
class InputRow:
    row_index: int  # 1-based Excel worksheet row number (header is row 1)
    name: str
    url: str
    context_hints: Dict[str, str] = field(default_factory=dict)


def _normalize_header(value: object) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def _cell_to_str(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _is_linkedin_url(value: str) -> bool:
    if not value:
        return False
    low = value.strip().lower()
    if "linkedin.com" not in low:
        return False
    parsed = urlparse(low if "://" in low else f"https://{low}")
    host = parsed.netloc.lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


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
            if any(tok in low for tok in ("name", "person", "contact", "candidate")):
                detected_name = header
                break

    return detected_name, detected_url


def detect_target_and_context_columns(
    headers: List[str],
    nonempty_counts: Dict[str, int],
    row_count: int,
    detected_name: Optional[str],
    detected_url: Optional[str],
) -> Tuple[Dict[str, Optional[str]], List[str], List[str]]:
    """Auto-detect empty destination columns and populated context hint columns."""
    empty_cols = [
        h for h in headers if row_count > 0 and nonempty_counts.get(h, 0) == 0
    ]

    detected_targets: Dict[str, Optional[str]] = {
        "name": None,
        "title": None,
        "company": None,
        "location": None,
    }
    claimed: set[str] = set()
    if detected_name:
        claimed.add(detected_name)
    if detected_url:
        claimed.add(detected_url)

    # Match empty columns against target field semantics (preferring 'found'/'extracted' headers)
    for field_key in ("location", "title", "company", "name"):
        keywords = _TARGET_HINTS[field_key]
        best_header: Optional[str] = None
        best_score = 0
        for h in empty_cols:
            if h in claimed:
                continue
            low = h.lower()
            if any(kw in low for kw in keywords):
                score = 2 if any(b in low for b in _DESTINATION_BOOST_WORDS) else 1
                if score > best_score:
                    best_score = score
                    best_header = h
        if best_header is not None:
            detected_targets[field_key] = best_header
            claimed.add(best_header)

    # Remaining populated columns matching context keywords become default context hints
    context_cols: List[str] = []
    for h in headers:
        if h in claimed:
            continue
        if nonempty_counts.get(h, 0) == 0:
            continue
        low = h.lower()
        if any(kw in low for kw in _CONTEXT_KEYWORDS):
            context_cols.append(h)

    return detected_targets, context_cols, empty_cols


def inspect_workbook(path: Path, preview_limit: int = 5) -> Tuple[List[SheetInspection], str]:
    """Inspect all sheets of an .xlsx workbook and auto-detect input, context, and target columns."""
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
            nonempty_counts: Dict[str, int] = {h: 0 for h in headers}
            sample_for_detection: List[Dict[str, str]] = []
            preview_rows: List[Dict[str, str]] = []
            url_values_per_col: Dict[int, List[str]] = {i: [] for i in range(len(headers))}

            for raw_row in rows_iter:
                if not any(cell is not None and str(cell).strip() != "" for cell in raw_row):
                    continue
                data_row_count += 1

                for i, h in enumerate(headers):
                    val = raw_row[i] if i < len(raw_row) else None
                    if val is not None and str(val).strip() != "":
                        nonempty_counts[h] += 1
                        url_values_per_col[i].append(str(val).strip())

                if len(sample_for_detection) < 25:
                    row_dict = {
                        headers[i]: _cell_to_str(raw_row[i] if i < len(raw_row) else None)
                        for i in range(len(headers))
                    }
                    sample_for_detection.append(row_dict)
                    if len(preview_rows) < preview_limit:
                        preview_rows.append(row_dict)

            detected_name, detected_url = detect_columns(headers, sample_for_detection)
            detected_targets, detected_context, empty_cols = detect_target_and_context_columns(
                headers=headers,
                nonempty_counts=nonempty_counts,
                row_count=data_row_count,
                detected_name=detected_name,
                detected_url=detected_url,
            )

            linkedin_ratio = 0.0
            url_hygiene: Dict[str, object] = {}
            if detected_url and detected_url in headers:
                u_idx = headers.index(detected_url)
                u_vals = url_values_per_col[u_idx]
                if u_vals:
                    li_hits = sum(1 for v in u_vals if _is_linkedin_url(v))
                    linkedin_ratio = round(li_hits / len(u_vals), 3)
                url_hygiene = summarize_url_hygiene(u_vals).as_dict()

            recommended_mode: EnrichmentMode = (
                "web_search" if linkedin_ratio >= 0.8 else "auto"
            )

            inspections.append(
                SheetInspection(
                    sheet_name=sheet_name,
                    headers=headers,
                    row_count=data_row_count,
                    detected_name_column=detected_name,
                    detected_url_column=detected_url,
                    detected_context_columns=detected_context,
                    detected_target_columns=detected_targets,
                    empty_columns=empty_cols,
                    linkedin_url_ratio=linkedin_ratio,
                    recommended_enrichment_mode=recommended_mode,
                    preview_rows=preview_rows,
                    url_hygiene=url_hygiene,
                )
            )

        if not inspections:
            raise ValueError("Workbook contains no worksheets.")

        default_sheet = inspections[0].sheet_name
        for insp in inspections:
            if insp.row_count > 0 and (insp.detected_url_column or insp.detected_name_column):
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
    url_column: Optional[str] = None,
    name_column: Optional[str] = None,
    context_columns: Sequence[str] = (),
) -> Tuple[List[str], List[InputRow]]:
    """Read non-empty data rows with exact 1-based Excel worksheet row indices and context hints."""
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

        url_idx: Optional[int] = None
        if url_column:
            if url_column not in headers:
                raise ValueError(
                    f"URL column '{url_column}' not found in worksheet '{sheet_name}'."
                )
            url_idx = headers.index(url_column)

        name_idx: Optional[int] = None
        if name_column:
            if name_column not in headers:
                raise ValueError(
                    f"Name column '{name_column}' not found in worksheet '{sheet_name}'."
                )
            name_idx = headers.index(name_column)

        ctx_indices: List[Tuple[str, int]] = []
        for col in context_columns:
            if col in headers:
                ctx_indices.append((col, headers.index(col)))

        input_rows: List[InputRow] = []
        for excel_row_num, raw_row in enumerate(rows_iter, start=2):
            if not any(cell is not None and str(cell).strip() != "" for cell in raw_row):
                continue
            url_val = (
                _cell_to_str(raw_row[url_idx] if url_idx < len(raw_row) else None)
                if url_idx is not None
                else ""
            )
            name_val = (
                _cell_to_str(raw_row[name_idx] if name_idx < len(raw_row) else None)
                if name_idx is not None
                else ""
            )
            hints: Dict[str, str] = {}
            for col_name, c_idx in ctx_indices:
                c_val = _cell_to_str(raw_row[c_idx] if c_idx < len(raw_row) else None)
                if c_val:
                    hints[col_name] = c_val

            input_rows.append(
                InputRow(
                    row_index=excel_row_num,
                    name=name_val,
                    url=url_val,
                    context_hints=hints,
                )
            )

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
    target_columns: Optional[TargetColumnMapping] = None,
) -> Path:
    """Write extracted results into a copy of the original workbook atomically.

    All original sheets and columns are preserved. Mapped fields can write directly
    into existing worksheet columns (e.g. 'Location found') or append/update the
    standard 'Extracted ...' columns, plus provenance/status columns.
    """
    mapping = target_columns or TargetColumnMapping()
    wb = openpyxl.load_workbook(source_path)
    try:
        if sheet_name not in wb.sheetnames:
            raise ValueError(f"Worksheet '{sheet_name}' not found in source workbook.")
        ws = wb[sheet_name]

        existing_headers: Dict[str, int] = {}
        max_col = ws.max_column or 0
        for col_idx in range(1, max_col + 1):
            label = _normalize_header(ws.cell(row=1, column=col_idx).value)
            if label and label not in existing_headers:
                existing_headers[label] = col_idx

        next_col = max_col + 1
        appended_cols: Dict[str, int] = {}

        def _resolve_col(header_name: str) -> int:
            nonlocal next_col
            if header_name in existing_headers:
                return existing_headers[header_name]
            col_idx = next_col
            next_col += 1
            cell = ws.cell(row=1, column=col_idx, value=header_name)
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT
            cell.alignment = Alignment(vertical="center", horizontal="left")
            existing_headers[header_name] = col_idx
            appended_cols[header_name] = col_idx
            return col_idx

        field_col_indices: Dict[str, Optional[int]] = {}
        for field_key in ("name", "title", "company", "location"):
            target = getattr(mapping, field_key)
            if target == SKIP_TARGET:
                field_col_indices[field_key] = None
            elif target == APPEND_TARGET:
                field_col_indices[field_key] = _resolve_col(FIELD_DEFAULT_HEADERS[field_key])
            else:
                field_col_indices[field_key] = _resolve_col(target)

        meta_col_indices: Dict[str, int] = {
            col_name: _resolve_col(col_name) for col_name in METADATA_OUTPUT_COLUMNS
        }

        for row_res in results:
            r = row_res.row_index
            field_vals = {
                "name": row_res.extracted_name or "",
                "title": row_res.extracted_title or "",
                "company": row_res.extracted_company or "",
                "location": row_res.extracted_location or "",
            }
            for field_key, col_idx in field_col_indices.items():
                if col_idx is None:
                    continue
                val = field_vals[field_key]
                # Only overwrite pending rows with blank if we didn't already have data
                if row_res.status == RowStatus.PENDING and not val:
                    continue
                cell = ws.cell(row=r, column=col_idx, value=val)
                cell.alignment = Alignment(vertical="top")

            conflict_label = ""
            if row_res.data_conflict is True:
                conflict_label = "Yes"
            elif row_res.data_conflict is False:
                conflict_label = "No"
            meta_vals = {
                "Verification Status": row_res.verification_status or "",
                "Confidence": row_res.confidence or "",
                "Changed vs JobAdder": row_res.changed_vs_jobadder or "",
                "Pass Resolved": row_res.pass_resolved or "",
                "Public LinkedIn URL": row_res.public_linkedin_url or "",
                "Source URL": row_res.source_url or "",
                "Data Conflict": conflict_label,
                "Extraction Status": row_res.status.value,
                "Notes": row_res.notes or "",
            }
            for col_name, val in meta_vals.items():
                cell = ws.cell(row=r, column=meta_col_indices[col_name], value=val)
                cell.alignment = Alignment(
                    vertical="top", wrap_text=(col_name == "Notes")
                )
                if col_name == "Extraction Status":
                    fill = _STATUS_FILLS.get(row_res.status)
                    if fill:
                        cell.fill = fill

        ws.freeze_panes = "A2"

        widths = {
            "Extracted Name": 24,
            "Extracted Title": 30,
            "Extracted Company": 26,
            "Extracted Location": 24,
            "Verification Status": 18,
            "Confidence": 13,
            "Changed vs JobAdder": 18,
            "Pass Resolved": 14,
            "Public LinkedIn URL": 36,
            "Source URL": 36,
            "Data Conflict": 14,
            "Extraction Status": 18,
            "Notes": 44,
        }
        for col_name, col_idx in appended_cols.items():
            width = widths.get(col_name, 24)
            ws.column_dimensions[get_column_letter(col_idx)].width = width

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
