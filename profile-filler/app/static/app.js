(() => {
  "use strict";

  const state = {
    providers: [],
    selectedProviderId: "openai",
    upload: null, // UploadResponse
    jobId: null,
    jobStatus: "idle",
    rows: [],
    filter: "all",
    eventSource: null,
  };

  const els = {
    dropzone: document.getElementById("dropzone"),
    fileInput: document.getElementById("fileInput"),
    loadSampleBtn: document.getElementById("loadSampleBtn"),
    changeFileBtn: document.getElementById("changeFileBtn"),
    fileSummary: document.getElementById("fileSummary"),
    fileName: document.getElementById("fileName"),
    fileRowCount: document.getElementById("fileRowCount"),
    columnMapping: document.getElementById("columnMapping"),
    sheetSelect: document.getElementById("sheetSelect"),
    nameColSelect: document.getElementById("nameColSelect"),
    urlColSelect: document.getElementById("urlColSelect"),
    providerCards: document.getElementById("providerCards"),
    providerDocsLink: document.getElementById("providerDocsLink"),
    modelSelect: document.getElementById("modelSelect"),
    customModelField: document.getElementById("customModelField"),
    customModelInput: document.getElementById("customModelInput"),
    apiKeyInput: document.getElementById("apiKeyInput"),
    toggleKeyBtn: document.getElementById("toggleKeyBtn"),
    delayMinInput: document.getElementById("delayMinInput"),
    delayMaxInput: document.getElementById("delayMaxInput"),
    timeoutInput: document.getElementById("timeoutInput"),
    retriesInput: document.getElementById("retriesInput"),
    robotsCheckbox: document.getElementById("robotsCheckbox"),
    playwrightCheckbox: document.getElementById("playwrightCheckbox"),
    playwrightStatusTag: document.getElementById("playwrightStatusTag"),
    errorBanner: document.getElementById("errorBanner"),
    startBtn: document.getElementById("startBtn"),
    cancelBtn: document.getElementById("cancelBtn"),
    downloadBtn: document.getElementById("downloadBtn"),
    jobSubtitle: document.getElementById("jobSubtitle"),
    jobStatusPill: document.getElementById("jobStatusPill"),
    statTotal: document.getElementById("statTotal"),
    statSucceeded: document.getElementById("statSucceeded"),
    statBlocked: document.getElementById("statBlocked"),
    statErrors: document.getElementById("statErrors"),
    progressText: document.getElementById("progressText"),
    progressPct: document.getElementById("progressPct"),
    progressBar: document.getElementById("progressBar"),
    progressFill: document.getElementById("progressFill"),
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

  function updateStartButtonState() {
    const hasFile = Boolean(state.jobId && els.urlColSelect.value);
    const hasKey = Boolean(els.apiKeyInput.value.trim());
    const running = state.jobStatus === "running";
    els.startBtn.disabled = !(hasFile && hasKey) || running;
  }

  function setStatusPill(status) {
    state.jobStatus = status;
    els.jobStatusPill.textContent = status === "idle" ? "Ready" : status;
    els.jobStatusPill.className = `status-pill status-${status}`;
    const isRunning = status === "running";
    els.cancelBtn.classList.toggle("hidden", !isRunning);
    updateStartButtonState();
  }

  function updateStats(stats) {
    const total = stats.total || 0;
    const completed = stats.completed || 0;
    const succeeded = stats.succeeded || 0;
    const blocked = (stats.blocked || 0) + (stats.skipped || 0);
    const errors = stats.errors || 0;

    els.statTotal.textContent = String(total);
    els.statSucceeded.textContent = String(succeeded);
    els.statBlocked.textContent = String(blocked);
    els.statErrors.textContent = String(errors);

    const pct = total > 0 ? Math.round((completed / total) * 100) : 0;
    els.progressPct.textContent = `${pct}%`;
    els.progressBar.setAttribute("aria-valuenow", String(pct));
    els.progressFill.style.width = `${pct}%`;

    if (total === 0) {
      els.progressText.textContent = "Waiting for upload";
    } else if (state.jobStatus === "running") {
      els.progressText.textContent = `Processing row ${Math.min(completed + 1, total)} of ${total}…`;
    } else if (state.jobStatus === "completed") {
      els.progressText.textContent = `Completed ${completed} of ${total} rows`;
    } else if (state.jobStatus === "cancelled") {
      els.progressText.textContent = `Cancelled after ${completed} of ${total} rows (partial file ready)`;
    } else {
      els.progressText.textContent = `${total} rows ready for extraction`;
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

    const html = filtered
      .map((row) => {
        const safeUrl = escapeHtml(row.input_url || "");
        const urlMarkup = safeUrl
          ? `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer" title="${safeUrl}">${safeUrl}</a>`
          : `<span class="muted">—</span>`;
        const confBadge = row.confidence
          ? ` <span class="muted small">(${escapeHtml(row.confidence)})</span>`
          : "";

        return `
          <tr>
            <td>${escapeHtml(row.row_index)}</td>
            <td>${escapeHtml(row.input_name || "—")}</td>
            <td class="url-cell">${urlMarkup}</td>
            <td>${escapeHtml(row.extracted_name || "—")}</td>
            <td>${escapeHtml(row.extracted_title || "—")}</td>
            <td>${escapeHtml(row.extracted_company || "—")}</td>
            <td>${escapeHtml(row.extracted_location || "—")}</td>
            <td><span class="status-pill status-${escapeHtml(row.status)}">${escapeHtml(row.status)}</span>${confBadge}</td>
            <td class="notes-cell">${escapeHtml(row.notes || "")}</td>
          </tr>`;
      })
      .join("");

    els.resultsBody.innerHTML = html;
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

    updateStats({ total: sheet.row_count, completed: 0, succeeded: 0, blocked: 0, skipped: 0, errors: 0 });
    renderTable();
    updateStartButtonState();
  }

  function populateSheetControls(sheetName) {
    if (!state.upload) return;
    const sheet =
      state.upload.sheets.find((s) => s.sheet_name === sheetName) ||
      state.upload.sheets[0];
    if (!sheet) return;

    els.fileRowCount.textContent = `${sheet.row_count} row${sheet.row_count === 1 ? "" : "s"}`;

    const nameOptions = [`<option value="">(None — URL only)</option>`].concat(
      sheet.headers.map((h) => `<option value="${escapeHtml(h)}">${escapeHtml(h)}</option>`)
    );
    els.nameColSelect.innerHTML = nameOptions.join("");
    if (sheet.detected_name_column) {
      els.nameColSelect.value = sheet.detected_name_column;
    }

    const urlOptions = sheet.headers.map(
      (h) => `<option value="${escapeHtml(h)}">${escapeHtml(h)}</option>`
    );
    els.urlColSelect.innerHTML = urlOptions.join("");
    if (sheet.detected_url_column) {
      els.urlColSelect.value = sheet.detected_url_column;
    }

    renderPreviewRows(sheet);
  }

  function applyUploadResponse(data) {
    closeEventSource();
    state.upload = data;
    state.jobId = data.job_id;
    showError("");
    updateDownloadButton(false);

    els.dropzone.classList.add("hidden");
    els.fileSummary.classList.remove("hidden");
    els.columnMapping.classList.remove("hidden");
    els.fileName.textContent = data.filename;

    els.sheetSelect.innerHTML = data.sheets
      .map(
        (s) =>
          `<option value="${escapeHtml(s.sheet_name)}">${escapeHtml(s.sheet_name)} (${s.row_count} rows)</option>`
      )
      .join("");
    els.sheetSelect.value = data.default_sheet;

    setStatusPill("uploaded");
    els.jobSubtitle.textContent = `Loaded ${data.filename}. Confirm columns, enter your API key, and click Start Extraction.`;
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
      setStatusPill(snap.status);
      updateStats(snap.stats || {});
      updateDownloadButton(Boolean(snap.has_output));
      renderTable();
    });

    es.addEventListener("job_status", (evt) => {
      const data = JSON.parse(evt.data);
      if (data.status) setStatusPill(data.status);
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
      setStatusPill(data.status || "completed");
      if (data.stats) updateStats(data.stats);
      updateDownloadButton(Boolean(data.has_output));
      if (data.error_message) {
        showError(data.error_message);
      }
      els.jobSubtitle.textContent =
        data.status === "cancelled"
          ? "Job cancelled cleanly. Your partial enriched Excel file is ready to download."
          : "Extraction complete. Download your enriched Excel file below.";
      closeEventSource();
    });

    es.onerror = () => {
      if (state.jobStatus !== "running") {
        closeEventSource();
      }
    };
  }

  async function startJob() {
    showError("");
    if (!state.jobId) {
      showError("Please upload an Excel file first.");
      return;
    }

    const modelVal =
      els.modelSelect.value === "__custom__"
        ? els.customModelInput.value.trim()
        : els.modelSelect.value;

    if (!modelVal) {
      showError("Please enter a model ID.");
      return;
    }

    const apiKey = els.apiKeyInput.value.trim();
    if (!apiKey) {
      showError("Please enter your API key.");
      return;
    }

    const body = {
      sheet_name: els.sheetSelect.value,
      name_column: els.nameColSelect.value || null,
      url_column: els.urlColSelect.value,
      provider: state.selectedProviderId,
      model: modelVal,
      api_key: apiKey,
      delay_min_sec: Number(els.delayMinInput.value) || 0,
      delay_max_sec: Number(els.delayMaxInput.value) || 0,
      row_timeout_sec: Number(els.timeoutInput.value) || 45,
      max_retries: Number(els.retriesInput.value) || 0,
      respect_robots_txt: els.robotsCheckbox.checked,
      use_playwright_fallback: els.playwrightCheckbox.checked,
    };

    try {
      setStatusPill("running");
      els.jobSubtitle.textContent = `Running with ${state.selectedProviderId} (${modelVal})…`;
      const resp = await fetch(`/api/jobs/${encodeURIComponent(state.jobId)}/start`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const payload = await resp.json();
      if (!resp.ok) {
        setStatusPill("uploaded");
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

  async function cancelJob() {
    if (!state.jobId) return;
    els.cancelBtn.disabled = true;
    try {
      await fetch(`/api/jobs/${encodeURIComponent(state.jobId)}/cancel`, {
        method: "POST",
      });
    } catch (err) {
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
        if (health.playwright_installed) {
          els.playwrightStatusTag.textContent = "installed";
        } else {
          els.playwrightStatusTag.textContent = "optional · not installed";
        }
      }
    } catch (err) {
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

  els.changeFileBtn.addEventListener("click", () => {
    els.fileInput.click();
  });

  els.loadSampleBtn.addEventListener("click", loadSample);

  els.sheetSelect.addEventListener("change", () => {
    populateSheetControls(els.sheetSelect.value);
  });
  els.nameColSelect.addEventListener("change", () => {
    if (state.jobStatus === "uploaded" && state.upload) {
      const sheet = state.upload.sheets.find((s) => s.sheet_name === els.sheetSelect.value);
      if (sheet) renderPreviewRows(sheet);
    }
  });
  els.urlColSelect.addEventListener("change", () => {
    if (state.jobStatus === "uploaded" && state.upload) {
      const sheet = state.upload.sheets.find((s) => s.sheet_name === els.sheetSelect.value);
      if (sheet) renderPreviewRows(sheet);
    }
    updateStartButtonState();
  });

  els.modelSelect.addEventListener("change", () => {
    const isCustom = els.modelSelect.value === "__custom__";
    els.customModelField.classList.toggle("hidden", !isCustom);
    if (isCustom) els.customModelInput.focus();
  });

  els.apiKeyInput.addEventListener("input", updateStartButtonState);
  els.toggleKeyBtn.addEventListener("click", () => {
    const isPwd = els.apiKeyInput.type === "password";
    els.apiKeyInput.type = isPwd ? "text" : "password";
  });

  els.startBtn.addEventListener("click", startJob);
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
