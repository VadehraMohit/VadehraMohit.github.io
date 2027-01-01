# Profile Filler v3 — Quick Start (macOS & Windows)

This guide walks you through running **Profile Filler v3** on your Mac or Windows computer. No coding experience is required.

---

## What Profile Filler v3 Does

Profile Filler reads an Excel spreadsheet (`.xlsx`) of people and profile links and fills in each person's current **Title**, **Employer**, **Location**, and a verifying **Source URL**.

- **LinkedIn-only lists are supported.** In **Auto** or **Web Search** mode, Profile Filler never logs into LinkedIn or bypasses a login wall. It uses your AI provider's built-in **free public web search** plus spreadsheet context (prior employer, title, location, industry notes).
- **Two-pass lookup.** Pass 1 searches broadly. If a row is still Partial, Unverified, or conflicted, Pass 2 runs a second public search before leaving uncertain fields blank.
- **URL cleanup.** Trailing `/detail/contact-info/` suffixes, `/IN/` casing, `http` links, and query strings are normalized up front. Recruiter and legacy URLs are classified so you can see what the sheet contains.
- **Identity safety.** A stored LinkedIn slug is treated as a hint, not proof. Matches need historical employer or domain overlap. Uncertain fields stay blank and are tagged **Data Conflict**.
- **Runs 100% on your computer** at `http://127.0.0.1:8000`.
- **One API key, never saved to disk.** The key stays in temporary memory while a batch runs.

Profile Filler does **not** use paid people-search APIs, send email, host anything in the cloud, or write back to JobAdder. You download an enriched `.xlsx` and review it yourself.

---

## Step 1: Install Python (One-Time Setup)

Profile Filler needs **Python 3.11 or newer**.

### On macOS
1. Open **Terminal**: press `Command + Space`, type `Terminal`, and press **Return**.
2. Run:
   ```bash
   python3 --version
   ```
3. If you see `Python 3.11.x` or higher, continue to Step 2.
4. Otherwise, install Python from [https://www.python.org/downloads/](https://www.python.org/downloads/), then close and reopen Terminal.

### On Windows
1. Open **PowerShell**: press the **Windows key**, type `PowerShell`, and press **Enter**.
2. Run:
   ```powershell
   py -3 --version
   ```
3. If you see `Python 3.11.x` or higher, continue to Step 2.
4. Otherwise, install Python from [https://www.python.org/downloads/](https://www.python.org/downloads/). On the first installer screen, check **"Add python.exe to PATH"**, click **Install Now**, then reopen PowerShell.

---

## Step 2: Launch Profile Filler

### Option A — One-Click Launcher (Easiest)
- **macOS**: Open the `profile-filler` folder in Finder and double-click **`start_mac.command`**.
  *(First time only: if macOS shows a security prompt, right-click `start_mac.command` → **Open** → **Open**.)*
- **Windows**: Open the `profile-filler` folder in File Explorer and double-click **`start_windows.bat`**.
  *(First time only: if SmartScreen appears, click **More info** → **Run anyway**.)*

The launcher creates a private `.venv` folder, installs dependencies on first run, starts the local server, and opens **`http://127.0.0.1:8000`**.

### Option B — Manual Terminal Commands

**macOS:**
```bash
cd /path/to/profile-filler
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

**Windows (PowerShell):**
```powershell
cd C:\path\to\profile-filler
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

Keep the terminal window open while using Profile Filler. When you are done, press `Ctrl + C` in that window to stop the app.

---

## Step 3: Get One AI API Key

Pick **one** provider. The same key powers page extraction and built-in public web search:

| Provider | Where to Create a Key | Key Format | Recommended Starting Model |
|---|---|---|---|
| **OpenAI** | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | `sk-...` | `gpt-4o-mini` |
| **Google Gemini** | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `AIza...` | `gemini-2.5-flash` |
| **xAI Grok** | [console.x.ai](https://console.x.ai/) | `xai-...` | `grok-3-mini` |
| **OpenRouter** | [openrouter.ai/keys](https://openrouter.ai/keys) | `sk-or-v1-...` | `openai/gpt-4o-mini` |

Web search uses the provider's built-in search. There is no separate paid enrichment key.

---

## Step 4: Run a Batch

1. **Upload your Excel file**, or click **Use candidate sample** to try a synthetic 4-row workbook first.
   - Profile Filler detects **Candidate**, **JobAdder LinkedIn**, empty destination columns (`Location found`, `Job title found`, `Employer found`), and context hints (`JobAdder location`, `JobAdder job title`, `JobAdder employer`, `Renewables evidence`).
   - The **URL hygiene** panel shows how many links were normalized and how many are public `/in/`, Recruiter, or legacy URLs.
2. **Confirm Enrichment Mode & AI Key**:
   - **Auto** *(default)*: Fetches public pages and switches to public web search for LinkedIn/Recruiter links.
   - **Web Search**: Runs public web search on every row (auto-selected when the file is mostly LinkedIn URLs).
   - **Direct Fetch**: Fetches public URLs only.
   - Select your provider, choose a model, and paste your API key.
3. **Open Card 3** if you want to change defaults:
   - **Automatic Pass 2 fallback** is on by default.
   - **Batch Size** defaults to 50 (range 50–100 for large files).
   - **Pilot Row Limit**: set `20` for a first look, then resume the rest.
   - **Row Timeout** defaults to 90 seconds because two-pass search can take longer.
4. Click **Start Extraction**. Watch **Verified**, **Partial**, **Pass 1 / Pass 2**, and **Conflicts** in the live monitor.
5. **Pause anytime & Download `.xlsx`**:
   - **Cancel Job** saves progress after every row in `runtime/` (`checkpoint.json` and `checkpoint.jsonl`) and keeps a partial `.xlsx` ready.
   - **Resume Pending** continues unfinished rows. Re-enter your API key; it is never stored.
   - **Download .xlsx** preserves original columns and writes mapped found-fields plus provenance columns.

For a 1,400-row file, run a 20-row pilot first, review conflicts and blanks, then resume with Pilot Row Limit `0`.

---

## Optional: Playwright for JavaScript-Heavy Public Pages

Only needed for **Direct Fetch** / **Auto** on public sites that render blank without JavaScript:

**macOS:**
```bash
cd /path/to/profile-filler
source .venv/bin/activate
pip install playwright
playwright install chromium
```

**Windows (PowerShell):**
```powershell
cd C:\path\to\profile-filler
.\.venv\Scripts\Activate.ps1
pip install playwright
playwright install chromium
```

Playwright never logs into LinkedIn or solves CAPTCHAs.

---

## Troubleshooting

| What You See | Likely Cause | How to Fix It |
|---|---|---|
| **"Port 8000 on 127.0.0.1 is already in use"** | Profile Filler is already open. | Visit `http://127.0.0.1:8000`, or run `python run.py --port 8010`. |
| **`python3: command not found`** or **`py` not recognized** | Python is missing or not on PATH. | Reinstall Python and reopen the terminal. |
| **PowerShell says "running scripts is disabled"** | Windows blocks `.ps1` scripts. | Double-click `start_windows.bat`, or run `.venv\Scripts\python.exe run.py`. |
| **Rows show `Error: ... API error (HTTP 401)`** | Wrong key or provider. | Match the provider to the key format and check billing. |
| **Spreadsheet has LinkedIn / Recruiter links** | Those pages are login-walled. | Use **Auto** or **Web Search** with Name + context hints. |
| **A row is blank with Data Conflict** | The public match did not overlap the historical employer. | Leave it blank or research that row manually. Do not trust the stored slug alone. |
| **Browser shows only 200 rows** | The live table is capped for speed. | Filter by status. Every row is still written to the downloaded `.xlsx`. |
| **File upload rejected** | File is `.csv` or `.xls`. | Save as **Excel Workbook (`.xlsx`)**. |
