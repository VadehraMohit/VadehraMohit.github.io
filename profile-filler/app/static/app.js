(() => {
  "use strict";

  const APPEND_TARGET = "__append__";
  const SKIP_TARGET = "__skip__";
  const MAX_RENDERED_ROWS = 200;

  const state = {
    providers: [],
    selectedProviderId: "openai",
    enrichmentMode: "auto",
    upload: null,
    jobId: null,
    jobStatus: "idle",
    canResume: false,
    selectedContextCols: new Set(),
    rows: [],
    filter: "all",
    eventSource: null,
  };

  const els = {
    dropzone: document.getElementById("dropzone"),
    fileInput: document.getElementById("fileInput"),
    loadSampleBtn: document.getElementById("loadSampleBtn"),
    loadCandidatesSampleBtn: document.getElementById("loadCandidatesSampleBtn"),
    urlHygienePanel: document.getElementById("urlHygienePanel"),
    changeFileBtn: document.getElementById("changeFileBtn"),
    fileSummary: document.getElementById("fileSummary"),
    fileName: document.getElementById("fileName"),
    fileRowCount: document.getElementById("fileRowCount"),
    linkedinNotice: document.getElementById("linkedinNotice"),
    columnMapping: document.getElementById("columnMapping"),
    sheetSelect: document.getElementById("sheetSelect"),
    nameColSelect: document.getElementById("nameColSelect"),
    urlColSelect: document.getElementById("urlColSelect"),
    contextChips: document.getElementById("contextChips"),
    targetSummaryMeta: document.getElementById("targetSummaryMeta"),
    targetNameSelect: document.getElementById("targetNameSelect"),
    targetTitleSelect: document.getElementById("targetTitleSelect"),
    targetCompanySelect: document.getElementById("targetCompanySelect"),
    targetLocationSelect: document.getElementById("targetLocationSelect"),
    modeButtons: Array.from(document.querySelectorAll(".mode-btn")),
    providerCards: document.getElementById("providerCards"),
    providerDocsLink: document.getElementById("providerDocsLink"),
    modelSelect: document.getElementById("modelSelect"),
    customModelField: document.getElementById("customModelField"),
    customModelInput: document.getElementById("customModelInput"),
    apiKeyInput: document.getElementById("apiKeyInput"),
    toggleKeyBtn: document.getElementById("toggleKeyBtn"),
    maxRowsInput: document.getElementById("maxRowsInput"),
    flushIntervalInput: document.getElementById("flushIntervalInput"),
    batchSizeInput: document.getElementById("batchSizeInput"),
    twoPassCheckbox: document.getElementById("twoPassCheckbox"),
    timeoutInputVisible: document.getElementById("timeoutInputVisible"),
    delayMinInput: document.getElementById("delayMinInput"),
    delayMaxInput: document.getElementById("delayMaxInput"),
    timeoutInput: document.getElementById("timeoutInput"),
    retriesInput: document.getElementById("retriesInput"),
    robotsCheckbox: document.getElementById("robotsCheckbox"),
    playwrightCheckbox: document.getElementById("playwrightCheckbox"),
    playwrightStatusTag: document.getElementById("playwrightStatusTag"),
    errorBanner: document.getElementById("errorBanner"),
    startBtn: document.getElementById("startBtn"),
    resumeBtn: document.getElementById("resumeBtn"),
    cancelBtn: document.getElementById("cancelBtn"),
    downloadBtn: document.getElementById("downloadBtn"),
    jobSubtitle: document.getElementById("jobSubtitle"),
    jobStatusPill: document.getElementById("jobStatusPill"),
    statTotal: document.getElementById("statTotal"),
    statVerified: document.getElementById("statVerified"),
    statPartial: document.getElementById("statPartial"),
    statPasses: document.getElementById("statPasses"),
    statConflicts: document.getElementById("statConflicts"),
    statErrors: document.getElementById("statErrors"),
    progressText: document.getElementById("progressText"),
    progressPct: document.getElementById("progressPct"),
    progressBar: document.getElementById("progressBar"),
    progressFill: document.getElementById("progressFill"),
    checkpointNote: document.getElementById("checkpointNote"),
    resultsBody: document.getElementById("resultsBody"),
    filterPills: Array.from(document.querySelectorAll(".filter-pill")),
  };

  function escapeHtml(text) {
    if (text === null || text === undefined) return "";
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showError(message) {
    if (!message) {
      els.errorBanner.classList.add("hidden");
      els.errorBanner.textContent = "";
      return;
    }
    els.errorBanner.textContent = message;
    els.errorBanner.classList.remove("hidden");
  }

  function currentSheet() {
    if (!state.upload) return null;
    return (
      state.upload.sheets.find((s) => s.sheet_name === els.sheetSelect.value) ||
      state.upload.sheets[0] ||
      null
    );
  }

  function setEnrichmentMode(mode) {
    state.enrichmentMode = mode;
    els.modeButtons.forEach((btn) => {
      const active = btn.dataset.mode === mode;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-checked", active ? "true" : "false");
    });
    updateActionButtons();
  }

  function updateActionButtons() {
    const hasUrl = Boolean(els.urlColSelect.value);
    const hasName = Boolean(els.nameColSelect.value);
    const validInput =
      state.enrichmentMode === "direct_fetch" ? hasUrl : hasUrl || hasName;
    const hasKey = Boolean(els.apiKeyInput.value.trim());
    const running = state.jobStatus === "running";

    els.startBtn.disabled = !(Boolean(state.jobId) && validInput && hasKey) || running;
    els.cancelBtn.classList.toggle("hidden", !running);
    els.resumeBtn.classList.toggle("hidden", !(state.canResume && !running));
    els.resumeBtn.disabled = !hasKey || running;
  }

  function setStatusPill(status, canResume) {
    state.jobStatus = status;
    if (typeof canResume === "boolean") {
      state.canResume = canResume;
    }
    els.jobStatusPill.textContent = status === "idle" ? "Ready" : status;
    els.jobStatusPill.className = `status-pill status-${status}`;
    updateActionButtons();
  }

  function updateStats(stats) {
    const total = stats.total || 0;
    const completed = stats.completed || 0;
    const succeeded = stats.succeeded || 0;
    const blocked = (stats.blocked || 0) + (stats.skipped || 0);
    const errors = stats.errors || 0;
    const pending = stats.pending || 0;
    const verified = stats.verified || 0;
    const partial = stats.partial || 0;
    const pass1 = stats.pass1_resolved || 0;
    const pass2 = stats.pass2_resolved || 0;
    const conflicts = stats.data_conflicts || 0;

    els.statTotal.textContent = String(total);
    els.statVerified.textContent = String(verified || succeeded);
    els.statPartial.textContent = String(partial);
    els.statPasses.textContent = `${pass1} / ${pass2}`;
    els.statConflicts.textContent = String(conflicts);
    els.statErrors.textContent = String(errors);

    const pct = total > 0 ? Math.round((completed / total) * 100) : 0;
    els.progressPct.textContent = `${pct}%`;
    els.progressBar.setAttribute("aria-valuenow", String(pct));
    els.progressFill.style.width = `${pct}%`;

    if (total === 0) {
      els.progressText.textContent = "Waiting for upload";
    } else if (state.jobStatus === "running") {
      const batchBit =
        stats.total_batches > 0
          ? ` · batch ${stats.current_batch || 1}/${stats.total_batches}`
          : "";
      els.progressText.textContent = `Processing row ${Math.min(completed + 1, total)} of ${total}${batchBit}…`;
    } else if (state.jobStatus === "completed" && pending > 0) {
      els.progressText.textContent = `Pilot batch finished (${completed}/${total} done; ${pending} pending — click Resume)`;
    } else if (state.jobStatus === "completed") {
      els.progressText.textContent = `Completed ${completed} of ${total} rows`;
    } else if (state.jobStatus === "cancelled") {
      els.progressText.textContent = `Paused after ${completed} of ${total} rows (${pending} pending — partial .xlsx ready)`;
    } else {
      els.progressText.textContent = `${total} rows ready (${state.enrichmentMode.replace("_", " ")} mode)`;
    }
  }

  function updateDownloadButton(hasOutput) {
    if (hasOutput && state.jobId) {
      els.downloadBtn.href = `/api/jobs/${encodeURIComponent(state.jobId)}/download`;
      els.downloadBtn.classList.remove("hidden");
    } else {
      els.downloadBtn.classList.add("hidden");
    }
  }

  function renderTable() {
    const filtered = state.rows.filter((row) => {
      if (state.filter === "all") return true;
      return row.status === state.filter;
    });

    if (filtered.length === 0) {
      const msg =
        state.rows.length === 0
          ? "Upload your Excel file or click <em>Use sample file</em> to inspect detected columns and start extracting."
          : `No rows match the "${escapeHtml(state.filter)}" filter.`;
      els.resultsBody.innerHTML = `
        <tr class="empty-row">
          <td colspan="9">
            <div class="empty-state">
              <p><strong>${state.rows.length === 0 ? "No rows loaded yet" : "No matching rows"}</strong></p>
              <p class="muted">${msg}</p>
            </div>
          </td>
        </tr>`;
      return;
    }

    const visible = filtered.slice(0, MAX_RENDERED_ROWS);
    const html = visible
      .map((row) => {
        const displayUrl = row.source_url || row.input_url || "";
        const safeUrl = escapeHtml(displayUrl);
        let urlLabel = displayUrl;
        try {
          if (displayUrl) urlLabel = new URL(displayUrl).hostname.replace(/^www\./, "");
        } catch (_e) {
          // keep raw label
        }
        const urlMarkup = safeUrl
          ? `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer" title="${safeUrl}">${escapeHtml(urlLabel)}</a>`
          : `<span class="muted">—</span>`;
        const confBadge = row.confidence
          ? ` <span class="muted small">(${escapeHtml(row.confidence)})</span>`
          : "";
        const verify = row.verification_status || row.status;
        const passLabel = row.current_pass || row.pass_resolved || "—";
        const conflictBit = row.data_conflict ? ` <span class="muted small">conflict</span>` : "";

        return `
          <tr>
            <td>${escapeHtml(row.row_index)}</td>
            <td>${escapeHtml(row.input_name || "—")}</td>
            <td>${escapeHtml(row.extracted_title || "—")}</td>
            <td>${escapeHtml(row.extracted_company || "—")}</td>
            <td>${escapeHtml(row.extracted_location || "—")}</td>
            <td><span class="status-pill status-${escapeHtml(row.status)}">${escapeHtml(verify)}</span>${confBadge}${conflictBit}</td>
            <td>${escapeHtml(passLabel)}</td>
            <td class="url-cell">${urlMarkup}</td>
            <td class="notes-cell">${escapeHtml(row.notes || "")}</td>
          </tr>`;
      })
      .join("");

    const overflowNote =
      filtered.length > MAX_RENDERED_ROWS
        ? `<tr class="empty-row"><td colspan="9" class="muted small" style="text-align:center;padding:8px;">Showing first ${MAX_RENDERED_ROWS} of ${filtered.length} matching rows. All rows are written to your downloaded .xlsx file.</td></tr>`
        : "";

    els.resultsBody.innerHTML = html + overflowNote;
  }

  function renderProviders() {
    els.providerCards.innerHTML = state.providers
      .map((p) => {
        const selected = p.id === state.selectedProviderId ? "selected" : "";
        return `
          <button type="button" class="provider-card ${selected}" data-provider="${escapeHtml(p.id)}" role="radio" aria-checked="${selected ? "true" : "false"}">
            <span class="provider-card-title">${escapeHtml(p.label)}</span>
            <span class="provider-card-desc">${escapeHtml(p.default_model)}</span>
          </button>`;
      })
      .join("");

    els.providerCards.querySelectorAll(".provider-card").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectProvider(btn.dataset.provider);
      });
    });
  }

  function selectProvider(providerId) {
    const spec = state.providers.find((p) => p.id === providerId) || state.providers[0];
    if (!spec) return;
    state.selectedProviderId = spec.id;
    renderProviders();

    els.apiKeyInput.placeholder = spec.api_key_placeholder || "Enter API key";
    els.providerDocsLink.href = spec.docs_url || "#";

    const options = spec.models.map(
      (m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`
    );
    if (spec.supports_custom_model) {
      options.push(`<option value="__custom__">Custom model ID…</option>`);
    }
    els.modelSelect.innerHTML = options.join("");
    els.modelSelect.value = spec.default_model;
    els.customModelField.classList.add("hidden");
  }

  function renderContextChips(sheet) {
    const nameCol = els.nameColSelect.value;
    const urlCol = els.urlColSelect.value;
    const emptySet = new Set(sheet.empty_columns || []);
    const candidates = sheet.headers.filter(
      (h) => h !== nameCol && h !== urlCol && !emptySet.has(h)
    );

    if (candidates.length === 0) {
      els.contextChips.innerHTML = `<span class="muted small">No extra context columns detected.</span>`;
      return;
    }

    els.contextChips.innerHTML = candidates
      .map((col) => {
        const sel = state.selectedContextCols.has(col) ? "selected" : "";
        return `<button type="button" class="chip ${sel}" data-col="${escapeHtml(col)}">${escapeHtml(col)}</button>`;
      })
      .join("");

    els.contextChips.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const col = chip.dataset.col;
        if (state.selectedContextCols.has(col)) {
          state.selectedContextCols.delete(col);
          chip.classList.remove("selected");
        } else {
          state.selectedContextCols.add(col);
          chip.classList.add("selected");
        }
      });
    });
  }

  function populateTargetDropdowns(sheet) {
    const detected = sheet.detected_target_columns || {};
    const fields = [
      { key: "name", el: els.targetNameSelect, defaultLabel: 'Append "Extracted Name"' },
      { key: "title", el: els.targetTitleSelect, defaultLabel: 'Append "Extracted Title"' },
      { key: "company", el: els.targetCompanySelect, defaultLabel: 'Append "Extracted Company"' },
      { key: "location", el: els.targetLocationSelect, defaultLabel: 'Append "Extracted Location"' },
    ];

    let directCount = 0;
    fields.forEach(({ key, el, defaultLabel }) => {
      const opts = [
        `<option value="${APPEND_TARGET}">${escapeHtml(defaultLabel)}</option>`,
        `<option value="${SKIP_TARGET}">Skip (do not write)</option>`,
      ].concat(
        sheet.headers.map(
          (h) => `<option value="${escapeHtml(h)}">Existing: ${escapeHtml(h)}</option>`
        )
      );
      el.innerHTML = opts.join("");
      if (detected[key]) {
        el.value = detected[key];
        directCount += 1;
      } else {
        el.value = APPEND_TARGET;
      }
    });

    els.targetSummaryMeta.textContent =
      directCount > 0
        ? `${directCount} existing column${directCount === 1 ? "" : "s"} mapped`
        : "Append standard columns";
  }

  function renderPreviewRows(sheet) {
    const nameCol = els.nameColSelect.value;
    const urlCol = els.urlColSelect.value;
    state.rows = (sheet.preview_rows || []).map((r, idx) => ({
      row_index: idx + 2,
      input_name: nameCol ? r[nameCol] || "" : "",
      input_url: urlCol ? r[urlCol] || "" : "",
      status: "pending",
      notes: "Preview (ready to run)",
    }));

    updateStats({
      total: sheet.row_count,
      completed: 0,
      succeeded: 0,
      blocked: 0,
      skipped: 0,
      errors: 0,
      pending: sheet.row_count,
    });
    renderTable();
    updateActionButtons();
  }

  function populateSheetControls(sheetName) {
    if (!state.upload) return;
    const sheet =
      state.upload.sheets.find((s) => s.sheet_name === sheetName) ||
      state.upload.sheets[0];
    if (!sheet) return;

    els.fileRowCount.textContent = `${sheet.row_count.toLocaleString()} row${sheet.row_count === 1 ? "" : "s"}`;

    const nameOptions = [`<option value="">(None — URL only)</option>`].concat(
      sheet.headers.map((h) => `<option value="${escapeHtml(h)}">${escapeHtml(h)}</option>`)
    );
    els.nameColSelect.innerHTML = nameOptions.join("");
    if (sheet.detected_name_column) {
      els.nameColSelect.value = sheet.detected_name_column;
    }

    const urlOptions = [`<option value="">(None — Name + Web Search)</option>`].concat(
      sheet.headers.map((h) => `<option value="${escapeHtml(h)}">${escapeHtml(h)}</option>`)
    );
    els.urlColSelect.innerHTML = urlOptions.join("");
    if (sheet.detected_url_column) {
      els.urlColSelect.value = sheet.detected_url_column;
    }

    state.selectedContextCols = new Set(sheet.detected_context_columns || []);
    renderContextChips(sheet);
    populateTargetDropdowns(sheet);

    const liPct = Math.round((sheet.linkedin_url_ratio || 0) * 100);
    if (liPct >= 50) {
      els.linkedinNotice.textContent = `Detected ${liPct}% LinkedIn URLs — switched to ${
        sheet.recommended_enrichment_mode === "web_search" ? "Web Search" : "Auto"
      } mode (public web search using Name + context hints, never bypassing logins).`;
      els.linkedinNotice.classList.remove("hidden");
    } else {
      els.linkedinNotice.classList.add("hidden");
    }

    setEnrichmentMode(sheet.recommended_enrichment_mode || "auto");
    renderUrlHygiene(sheet.url_hygiene || {});
    renderPreviewRows(sheet);
  }

  function renderUrlHygiene(hygiene) {
    if (!hygiene || !hygiene.total_rows) {
      els.urlHygienePanel.classList.add("hidden");
      els.urlHygienePanel.innerHTML = "";
      return;
    }
    const types = hygiene.url_type_counts || {};
    const fixes = hygiene.normalization_fixes || {};
    const typeBits = Object.keys(types)
      .map((k) => `${escapeHtml(k)}: ${types[k]}`)
      .join(" · ");
    const fixBits = Object.keys(fixes)
      .map((k) => `${escapeHtml(k.replace(/_/g, " "))}: ${fixes[k]}`)
      .join(" · ");
    els.urlHygienePanel.innerHTML = `
      <strong>URL hygiene</strong> — ${hygiene.changed_count || 0} of ${hygiene.total_rows} URLs normalized.
      <div>${typeBits || "No URL types detected."}</div>
      <div>${fixBits || "No URL cleanup needed."}</div>`;
    els.urlHygienePanel.classList.remove("hidden");
  }

  function applyUploadResponse(data) {
    closeEventSource();
    state.upload = data;
    state.jobId = data.job_id;
    state.canResume = false;
    showError("");
    updateDownloadButton(false);

    els.dropzone.classList.add("hidden");
    els.fileSummary.classList.remove("hidden");
    els.columnMapping.classList.remove("hidden");
    els.fileName.textContent = data.filename;

    els.sheetSelect.innerHTML = data.sheets
      .map(
        (s) =>
          `<option value="${escapeHtml(s.sheet_name)}">${escapeHtml(s.sheet_name)} (${s.row_count.toLocaleString()} rows)</option>`
      )
      .join("");
    els.sheetSelect.value = data.default_sheet;

    setStatusPill("uploaded", false);
    els.jobSubtitle.textContent = `Loaded ${data.filename}. Confirm mapping, enter your API key, and start extraction.`;
    populateSheetControls(data.default_sheet);
  }

  async function uploadFile(file) {
    showError("");
    if (!file || !file.name.toLowerCase().endsWith(".xlsx")) {
      showError("Please choose an Excel file ending in .xlsx.");
      return;
    }
    const form = new FormData();
    form.append("file", file);

    try {
      const resp = await fetch("/api/upload", { method: "POST", body: form });
      const payload = await resp.json();
      if (!resp.ok) {
        throw new Error(payload.detail || "Upload failed.");
      }
      applyUploadResponse(payload);
    } catch (err) {
      showError(err.message || "Could not upload Excel workbook.");
    }
  }

  async function loadSample() {
    showError("");
    try {
      const resp = await fetch("/api/upload/sample", { method: "POST" });
      const payload = await resp.json();
      if (!resp.ok) {
        throw new Error(payload.detail || "Could not load sample file.");
      }
      applyUploadResponse(payload);
    } catch (err) {
      showError(err.message || "Could not load sample workbook.");
    }
  }

  async function loadCandidateSample() {
    showError("");
    try {
      const resp = await fetch("/api/upload/sample-candidates", { method: "POST" });
      const payload = await resp.json();
      if (!resp.ok) {
        throw new Error(payload.detail || "Could not load candidate sample file.");
      }
      applyUploadResponse(payload);
    } catch (err) {
      showError(err.message || "Could not load candidate sample workbook.");
    }
  }

  function closeEventSource() {
    if (state.eventSource) {
      state.eventSource.close();
      state.eventSource = null;
    }
  }

  function connectSse(jobId) {
    closeEventSource();
    const es = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`);
    state.eventSource = es;

    es.addEventListener("snapshot", (evt) => {
      const snap = JSON.parse(evt.data);
      state.rows = snap.rows || [];
      setStatusPill(snap.status, Boolean(snap.can_resume));
      updateStats(snap.stats || {});
      updateDownloadButton(Boolean(snap.has_output));
      renderTable();
    });

    es.addEventListener("job_status", (evt) => {
      const data = JSON.parse(evt.data);
      if (data.status) setStatusPill(data.status, Boolean(data.can_resume));
      if (data.stats) updateStats(data.stats);
      if (typeof data.has_output === "boolean") updateDownloadButton(data.has_output);
    });

    es.addEventListener("row_update", (evt) => {
      const data = JSON.parse(evt.data);
      const updated = data.row;
      if (updated) {
        const idx = state.rows.findIndex((r) => r.row_index === updated.row_index);
        if (idx >= 0) {
          state.rows[idx] = updated;
        } else {
          state.rows.push(updated);
        }
      }
      if (data.stats) updateStats(data.stats);
      if (typeof data.has_output === "boolean") updateDownloadButton(data.has_output);
      renderTable();
    });

    es.addEventListener("done", (evt) => {
      const data = JSON.parse(evt.data);
      setStatusPill(data.status || "completed", Boolean(data.can_resume));
      if (data.stats) updateStats(data.stats);
      updateDownloadButton(Boolean(data.has_output));
      if (data.error_message) {
        showError(data.error_message);
      }
      if (data.status === "cancelled") {
        els.jobSubtitle.textContent =
          "Job paused cleanly. Download your partial .xlsx or click Resume Pending to continue.";
      } else if (data.can_resume) {
        els.jobSubtitle.textContent =
          "Pilot batch finished. Inspect results, download .xlsx, or click Resume Pending for remaining rows.";
      } else {
        els.jobSubtitle.textContent =
          "Extraction complete. Download your enriched Excel file below.";
      }
      closeEventSource();
    });

    es.onerror = () => {
      if (state.jobStatus !== "running") {
        closeEventSource();
      }
    };
  }

  function getSelectedModel() {
    return els.modelSelect.value === "__custom__"
      ? els.customModelInput.value.trim()
      : els.modelSelect.value;
  }

  async function startJob() {
    showError("");
    if (!state.jobId) {
      showError("Please upload an Excel file first.");
      return;
    }

    const modelVal = getSelectedModel();
    if (!modelVal) {
      showError("Please enter a model ID.");
      return;
    }

    const apiKey = els.apiKeyInput.value.trim();
    if (!apiKey) {
      showError("Please enter your API key.");
      return;
    }

    const flushEvery = Math.max(1, Number(els.flushIntervalInput.value) || 10);
    els.checkpointNote.textContent = `JSON checkpoint saves every row; Excel flushes every ${flushEvery} rows & on finish.`;

    const body = {
      sheet_name: els.sheetSelect.value,
      name_column: els.nameColSelect.value || null,
      url_column: els.urlColSelect.value || null,
      context_columns: Array.from(state.selectedContextCols),
      target_columns: {
        name: els.targetNameSelect.value || APPEND_TARGET,
        title: els.targetTitleSelect.value || APPEND_TARGET,
        company: els.targetCompanySelect.value || APPEND_TARGET,
        location: els.targetLocationSelect.value || APPEND_TARGET,
      },
      enrichment_mode: state.enrichmentMode,
      provider: state.selectedProviderId,
      model: modelVal,
      api_key: apiKey,
      delay_min_sec: Number(els.delayMinInput.value) || 0,
      delay_max_sec: Number(els.delayMaxInput.value) || 0,
      row_timeout_sec: Number(els.timeoutInputVisible.value || els.timeoutInput.value) || 90,
      max_retries: Number(els.retriesInput.value) || 0,
      max_rows: Math.max(0, Number(els.maxRowsInput.value) || 0),
      excel_flush_interval: flushEvery,
      enable_two_pass: Boolean(els.twoPassCheckbox.checked),
      batch_size: Math.min(100, Math.max(1, Number(els.batchSizeInput.value) || 50)),
      respect_robots_txt: els.robotsCheckbox.checked,
      use_playwright_fallback: els.playwrightCheckbox.checked,
    };

    try {
      setStatusPill("running", false);
      els.jobSubtitle.textContent = `Running (${state.enrichmentMode.replace("_", " ")}) with ${state.selectedProviderId} · ${modelVal}…`;
      const resp = await fetch(`/api/jobs/${encodeURIComponent(state.jobId)}/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const payload = await resp.json();
      if (!resp.ok) {
        setStatusPill("uploaded", false);
        throw new Error(payload.detail || "Could not start job.");
      }

      state.rows = payload.rows || [];
      updateStats(payload.stats || {});
      renderTable();
      connectSse(state.jobId);
    } catch (err) {
      showError(err.message || "Failed to start extraction.");
    }
  }

  async function resumeJob() {
    showError("");
    if (!state.jobId) return;
    const apiKey = els.apiKeyInput.value.trim();
    if (!apiKey) {
      showError("Please enter your API key to resume pending rows.");
      return;
    }

    const modelVal = getSelectedModel();
    const body = {
      api_key: apiKey,
      provider: state.selectedProviderId,
      model: modelVal || undefined,
      enrichment_mode: state.enrichmentMode,
      max_rows: Math.max(0, Number(els.maxRowsInput.value) || 0),
      excel_flush_interval: Math.max(1, Number(els.flushIntervalInput.value) || 10),
      enable_two_pass: Boolean(els.twoPassCheckbox.checked),
      batch_size: Math.min(100, Math.max(1, Number(els.batchSizeInput.value) || 50)),
    };

    try {
      setStatusPill("running", false);
      els.jobSubtitle.textContent = `Resuming pending rows with ${state.selectedProviderId} · ${modelVal}…`;
      const resp = await fetch(`/api/jobs/${encodeURIComponent(state.jobId)}/resume`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const payload = await resp.json();
      if (!resp.ok) {
        setStatusPill("cancelled", true);
        throw new Error(payload.detail || "Could not resume job.");
      }

      state.rows = payload.rows || [];
      updateStats(payload.stats || {});
      renderTable();
      connectSse(state.jobId);
    } catch (err) {
      showError(err.message || "Failed to resume job.");
    }
  }

  async function cancelJob() {
    if (!state.jobId) return;
    els.cancelBtn.disabled = true;
    try {
      await fetch(`/api/jobs/${encodeURIComponent(state.jobId)}/cancel`, {
        method: "POST",
      });
    } catch (_err) {
      showError("Could not cancel job.");
    } finally {
      els.cancelBtn.disabled = false;
    }
  }

  async function bootstrap() {
    try {
      const [provResp, healthResp] = await Promise.all([
        fetch("/api/providers"),
        fetch("/api/health"),
      ]);
      state.providers = await provResp.json();
      renderProviders();
      selectProvider("openai");

      if (healthResp.ok) {
        const health = await healthResp.json();
        els.playwrightStatusTag.textContent = health.playwright_installed
          ? "installed"
          : "optional · not installed";
      }
    } catch (_err) {
      showError("Could not reach local Profile Filler backend.");
    }
  }

  // Event bindings
  els.dropzone.addEventListener("click", () => els.fileInput.click());
  els.dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      els.fileInput.click();
    }
  });
  els.dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    els.dropzone.classList.add("drag-over");
  });
  els.dropzone.addEventListener("dragleave", () => {
    els.dropzone.classList.remove("drag-over");
  });
  els.dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    els.dropzone.classList.remove("drag-over");
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) uploadFile(file);
  });

  els.fileInput.addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    if (file) uploadFile(file);
    e.target.value = "";
  });

  els.changeFileBtn.addEventListener("click", () => els.fileInput.click());
  els.loadSampleBtn.addEventListener("click", loadSample);
  els.loadCandidatesSampleBtn.addEventListener("click", loadCandidateSample);

  els.sheetSelect.addEventListener("change", () => {
    populateSheetControls(els.sheetSelect.value);
  });

  els.nameColSelect.addEventListener("change", () => {
    const sheet = currentSheet();
    if (sheet) {
      renderContextChips(sheet);
      if (state.jobStatus === "uploaded") renderPreviewRows(sheet);
    }
    updateActionButtons();
  });

  els.urlColSelect.addEventListener("change", () => {
    const sheet = currentSheet();
    if (sheet) {
      renderContextChips(sheet);
      if (state.jobStatus === "uploaded") renderPreviewRows(sheet);
    }
    updateActionButtons();
  });

  els.modeButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      setEnrichmentMode(btn.dataset.mode);
      const sheet = currentSheet();
      if (sheet && state.jobStatus === "uploaded") {
        updateStats({
          total: sheet.row_count,
          completed: 0,
          succeeded: 0,
          blocked: 0,
          skipped: 0,
          errors: 0,
          pending: sheet.row_count,
        });
      }
    });
  });

  els.modelSelect.addEventListener("change", () => {
    const isCustom = els.modelSelect.value === "__custom__";
    els.customModelField.classList.toggle("hidden", !isCustom);
    if (isCustom) els.customModelInput.focus();
  });

  els.apiKeyInput.addEventListener("input", updateActionButtons);
  els.toggleKeyBtn.addEventListener("click", () => {
    els.apiKeyInput.type = els.apiKeyInput.type === "password" ? "text" : "password";
  });

  els.startBtn.addEventListener("click", startJob);
  els.resumeBtn.addEventListener("click", resumeJob);
  els.cancelBtn.addEventListener("click", cancelJob);

  els.filterPills.forEach((pill) => {
    pill.addEventListener("click", () => {
      state.filter = pill.dataset.filter || "all";
      els.filterPills.forEach((p) => p.classList.toggle("active", p === pill));
      renderTable();
    });
  });

  bootstrap();
})();
