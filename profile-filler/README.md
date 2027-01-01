# Profile Filler — Personalized Data Extraction Tool

A local, cross-platform Python web application for extracting structured profile fields (**Name**, **Title**, **Company**, **Location**, **Confidence**, and **Notes**) from public web pages listed in an Excel (`.xlsx`) spreadsheet using your own AI API key.

## Highlights

- **100% Local Web App**: Runs on `http://127.0.0.1:8000` with FastAPI + Uvicorn and a clean browser UI.
- **Zero Key Persistence**: Your API key is kept strictly in memory (`RAM`) during an active batch, wiped as soon as the job finishes or cancels, and never written to logs, checkpoints, or Excel exports.
- **AI-Agnostic Provider Layer**: Switch seamlessly between **OpenAI**, **xAI Grok**, **Google Gemini**, and **OpenRouter** (including custom model IDs).
- **Polite Public-Page Fetching**: Per-domain pacing, configurable randomized human-paced delays, exponential backoff on HTTP `429`/`503`, `robots.txt` respect, optional Playwright headless rendering for sparse public JS pages, and clean detection/reporting of login walls, CAPTCHAs, and `403`/`999` blocks (no bypass or evasion mechanisms).
- **Atomic Row Isolation & Checkpointing**: Every row runs inside its own timeout and exception boundary. Incremental JSON + `.xlsx` checkpoints save after every row so a failed URL never stops your spreadsheet and partial results are always downloadable.

## Quick Start

### macOS
1. Open Terminal in `profile-filler/`, or double-click `start_mac.command`.
2. Or run manually:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   python run.py
   ```

### Windows
1. Double-click `start_windows.bat`.
2. Or run in PowerShell / Command Prompt:
   ```powershell
   py -3 -m venv .venv
   .\.venv\Scripts\activate
   pip install -r requirements.txt
   python run.py
   ```

The launcher opens `http://127.0.0.1:8000` in Chrome (or your default browser).

### Optional Playwright JS Fallback
If you work with public JavaScript-rendered pages (SPAs), you can optionally enable Playwright:
```bash
pip install playwright
playwright install chromium
```

## Running the Automated Test Suite

```bash
pytest -v
```

## Project Layout

```text
profile-filler/
├── run.py                    # Cross-platform launcher (starts Uvicorn + opens browser)
├── start_mac.command         # macOS one-click launcher
├── start_windows.bat         # Windows one-click launcher
├── requirements.txt          # Core dependencies
├── sample_profiles.xlsx      # Ready-to-test sample workbook
├── scripts/
│   └── generate_sample.py    # Regenerates sample_profiles.xlsx
├── app/
│   ├── main.py               # FastAPI routes & static UI serving
│   ├── config.py             # Runtime paths & provider catalog
│   ├── models.py             # Pydantic schemas (ExtractedProfile, RowResult, etc.)
│   ├── excel_io.py           # .xlsx reader, auto-column detection, styled atomic writer
│   ├── fetcher.py            # Polite fetcher (pacing, backoff, robots.txt, block detection)
│   ├── processor.py          # Atomic batch processor, JSON/Excel checkpointing, SSE stream
│   ├── providers/            # AI-agnostic base class + OpenAI, Grok, Gemini, OpenRouter
│   └── static/               # Single-page web UI (index.html, styles.css, app.js)
└── tests/                    # Comprehensive pytest suite
```
