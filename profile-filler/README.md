# Profile Filler v3 — Local Two-Pass Public Web-Search Enrichment

A local, cross-platform Python web application for filling Excel (`.xlsx`) workbooks with current **Title**, **Company / Employer**, **Location**, and provenance fields using free public web search and your own AI API key.

## Highlights (v3)

- **100% Local Web App**: Runs on `http://127.0.0.1:8000` with FastAPI + Uvicorn and a zero-CDN browser UI. Launch with `start_mac.command`, `start_windows.bat`, or `python run.py`.
- **Zero Key Persistence**: Your single BYO API key powers both page extraction and native web search, stays strictly in RAM during an active run, is wiped on completion/cancel, and is never written to logs, checkpoints, or Excel files.
- **Free-Only Two-Pass Waterfall**:
  - **Pass 1**: Public web search using candidate name, normalized URL hint, and read-only context columns.
  - **Pass 2**: Automatic fallback when Pass 1 is Partial, Unverified, or conflicted. Searches alternative public sources (team pages, filings, posts) before leaving uncertain fields blank.
  - Aggregator-only matches are capped at **Medium** confidence.
- **URL Hygiene & Identity Safety**:
  - Strips `/detail/contact-info/` and overlay suffixes, lowercases `/IN/`, upgrades `http` to `https`, and canonicalizes LinkedIn hosts.
  - Classifies public `/in/`, enterprise `/recruiter/profile/`, and legacy `/pub/` or `/profile/view` URLs.
  - Requires historical employer/domain overlap. Wrong-person slugs are tagged **Data Conflict** and found fields are left blank.
- **Three Enrichment Modes (`Auto` · `Web Search` · `Direct Fetch`)** plus native web search on OpenAI, Google Gemini, xAI Grok, and OpenRouter.
- **Provenance Output**: Writes `Location found`, `Job title found`, and `Employer found` (or appended columns) plus `Verification Status`, `Confidence`, `Changed vs JobAdder`, `Pass Resolved`, `Public LinkedIn URL`, `Source URL`, `Data Conflict`, and `Notes`.
- **Checkpointed Batches**: Configurable 50–100 row batches, per-row JSON + JSONL checkpoints stored outside git (`runtime/`), periodic `.xlsx` flushes, pilot `max_rows`, and resume after cancel or restart.

## What This App Does Not Do

- No paid enrichment APIs (Apollo, People Data Labs, Proxycurl, or paid LinkedIn products).
- No LinkedIn login, CAPTCHA bypass, or stealth scraping.
- No email notifications.
- No cloud hosting or JobAdder write-back. Review the exported `.xlsx` locally.

## Quick Start

See [QUICKSTART.md](QUICKSTART.md) for the non-developer macOS/Windows walkthrough.

### macOS
Double-click `start_mac.command`, or run in Terminal:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

### Windows
Double-click `start_windows.bat`, or run in PowerShell:
```powershell
py -3 -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

The launcher opens `http://127.0.0.1:8000` in Chrome (or your default browser).

Synthetic sample workbooks:
- `sample_profiles.xlsx` — generic public-page demo
- `sample_candidates.xlsx` — candidate-style columns and URL hygiene examples (no real PII)

### Optional Playwright JS Fallback
```bash
pip install playwright
playwright install chromium
```

## Running the Automated Test Suite

```bash
pytest -v
```
