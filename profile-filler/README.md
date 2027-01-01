# Profile Filler v2 — Personalized Data Extraction & Web-Search Enrichment Tool

A local, cross-platform Python web application for extracting structured profile fields (**Name**, **Title**, **Company**, **Location**, **Source URL**, **Confidence**, and **Notes**) from Excel (`.xlsx`) workbooks using your own AI API key.

## Highlights (v2)

- **100% Local Web App**: Runs on `http://127.0.0.1:8000` with FastAPI + Uvicorn and a zero-CDN browser UI.
- **Zero Key Persistence**: Your single BYO API key powers both page extraction and native web search, stays strictly in RAM during an active run, is wiped on completion/cancel, and is never written to logs, checkpoints, or Excel files.
- **Three Enrichment Modes (`Auto` · `Web Search` · `Direct Fetch`)**:
  - **Auto (default)**: Fetches normal public URLs politely and automatically routes LinkedIn/Recruiter/login-walled URLs (or blocked pages) to public web search using Candidate name + context hint columns + URL slug hints — never bypassing login walls or CAPTCHAs.
  - **Web Search**: Uses the chosen AI provider's built-in public web search on every row (ideal for LinkedIn-only spreadsheets).
  - **Direct Fetch**: Polite HTTP/Playwright public-page fetching only.
- **Native Web Search Across All 4 Providers** (single BYO API key, no separate search key):
  - **OpenAI**: Responses API (`/v1/responses`) with `web_search_preview`.
  - **Google Gemini**: `generateContent` with `google_search` grounding.
  - **xAI Grok**: Live Search (`search_parameters: {"mode": "on"}`).
  - **OpenRouter**: Web-search plugin (`plugins: [{"id": "web"}]`).
- **Smart Excel Auto-Mapping**:
  - Auto-detects empty destination columns (e.g., `Location found`, `Job title found`, `Employer found`) so results can write directly into your existing sheet layout (or append `Extracted *` columns, or skip fields).
  - Auto-detects optional **Context Hint Columns** (e.g., prior employer, title, location, industry evidence) for accurate disambiguation.
- **Large-Batch Durability (1,400+ rows)**:
  - Atomic per-row JSON checkpointing (`checkpoint.json`), batched `.xlsx` workbook flushing (default every 10 rows + on finish/cancel), **Pilot Row Limit** (`max_rows`), and **Resume from Checkpoint** (`POST /api/jobs/{id}/resume`).

## Quick Start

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

### Optional Playwright JS Fallback
```bash
pip install playwright
playwright install chromium
```

## Running the Automated Test Suite

```bash
pytest -v
```
