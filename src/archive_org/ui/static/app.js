/**
 * Chungba Wildlife Archive Organizer — Studio UI Client Application
 */

(function () {
  "use strict";

  // Application State
  const state = {
    activeTab: "workspace",
    selectedPath: null,
    selectedDriveLabel: "",
    activeDriveId: null,
    lastRenameRunId: null,
    workspaceFiles: [],
    scanLimit: 25,
    engineStatus: { reachable: false, managed_by_ui: false, logs: [] },
    currentJob: null,
    explore: {
      query: "",
      category: "",
      mediaType: "",
      minScore: null,
      reelWorthy: null,
      hasAudio: null,
      driveLabel: "",
      sort: "captured_desc",
      page: 1,
      pageSize: 48,
      totalPages: 1,
    },
    activeAssetId: null,
    folderBrowser: {
      currentPath: "",
      parentPath: null,
      atRoot: true,
      target: "workspace",
    },
  };

  // DOM Elements
  const el = {
    tabs: document.querySelectorAll(".nav-tab"),
    views: document.querySelectorAll(".view"),
    enginePill: document.getElementById("enginePill"),
    engineDot: document.getElementById("engineDot"),
    engineText: document.getElementById("engineText"),
    engineToggleBtn: document.getElementById("engineToggleBtn"),
    engineTestBtn: document.getElementById("engineTestBtn"),
    pickFolderBtn: document.getElementById("pickFolderBtn"),
    manualPathInput: document.getElementById("manualPathInput"),
    applyPathBtn: document.getElementById("applyPathBtn"),
    quickDrivesList: document.getElementById("quickDrivesList"),
    selectedPathDisplay: document.getElementById("selectedPathDisplay"),
    driveLabelInput: document.getElementById("driveLabelInput"),
    scopeControl: document.getElementById("scopeControl"),
    startScanBtn: document.getElementById("startScanBtn"),
    startTagBtn: document.getElementById("startTagBtn"),
    includeAudioCheck: document.getElementById("includeAudioCheck"),
    retryErrorsCheck: document.getElementById("retryErrorsCheck"),
    forceRetagCheck: document.getElementById("forceRetagCheck"),
    batchRenameBtn: document.getElementById("batchRenameBtn"),
    undoRenameBtn: document.getElementById("undoRenameBtn"),
    selectAllFilesCheck: document.getElementById("selectAllFilesCheck"),
    batchRenameModal: document.getElementById("batchRenameModal"),
    closeBatchRenameModalBtn: document.getElementById("closeBatchRenameModalBtn"),
    cancelBatchRenameBtn: document.getElementById("cancelBatchRenameBtn"),
    confirmBatchRenameBtn: document.getElementById("confirmBatchRenameBtn"),
    batchRenameSummary: document.getElementById("batchRenameSummary"),
    batchRenameDiffBody: document.getElementById("batchRenameDiffBody"),
    toggleNamingToolsBtn: document.getElementById("toggleNamingToolsBtn"),
    namingToolsBar: document.getElementById("namingToolsBar"),
    bulkTemplateInput: document.getElementById("bulkTemplateInput"),
    applyBulkTemplateBtn: document.getElementById("applyBulkTemplateBtn"),
    bulkFindInput: document.getElementById("bulkFindInput"),
    bulkReplaceInput: document.getElementById("bulkReplaceInput"),
    applyBulkFindReplaceBtn: document.getElementById("applyBulkFindReplaceBtn"),
    bulkPrefixInput: document.getElementById("bulkPrefixInput"),
    bulkSuffixInput: document.getElementById("bulkSuffixInput"),
    applyBulkAffixBtn: document.getElementById("applyBulkAffixBtn"),
    resetBulkNamesBtn: document.getElementById("resetBulkNamesBtn"),
    orgDriveSelect: document.getElementById("orgDriveSelect"),
    orgTargetRootInput: document.getElementById("orgTargetRootInput"),
    orgBrowseTargetBtn: document.getElementById("orgBrowseTargetBtn"),
    orgModeSelect: document.getElementById("orgModeSelect"),
    orgPatternInput: document.getElementById("orgPatternInput"),
    orgMinScoreSelect: document.getElementById("orgMinScoreSelect"),
    orgCategorySelect: document.getElementById("orgCategorySelect"),
    orgOnlyTaggedCheck: document.getElementById("orgOnlyTaggedCheck"),
    orgPreviewBtn: document.getElementById("orgPreviewBtn"),
    orgExecuteBtn: document.getElementById("orgExecuteBtn"),
    orgPreviewBox: document.getElementById("orgPreviewBox"),
    orgPreviewKpis: document.getElementById("orgPreviewKpis"),
    orgPreviewTableBody: document.getElementById("orgPreviewTableBody"),
    refreshOrgHistoryBtn: document.getElementById("refreshOrgHistoryBtn"),
    orgHistoryTableBody: document.getElementById("orgHistoryTableBody"),
    exportHighlightsCsvBtn: document.getElementById("exportHighlightsCsvBtn"),
    writeXmpSidecarsBtn: document.getElementById("writeXmpSidecarsBtn"),
    refreshCleanupBtn: document.getElementById("refreshCleanupBtn"),
    cleanupDuplicatesSummary: document.getElementById("cleanupDuplicatesSummary"),
    cleanupNonHeroesSummary: document.getElementById("cleanupNonHeroesSummary"),
    cleanupDuplicatesBtn: document.getElementById("cleanupDuplicatesBtn"),
    cleanupNonHeroesBtn: document.getElementById("cleanupNonHeroesBtn"),
    activityStrip: document.getElementById("activityStrip"),
    activityTitle: document.getElementById("activityTitle"),
    activityTypeBadge: document.getElementById("activityTypeBadge"),
    activitySpinner: document.getElementById("activitySpinner"),
    activityProgressBar: document.getElementById("activityProgressBar"),
    actProcessed: document.getElementById("actProcessed"),
    actSpeed: document.getElementById("actSpeed"),
    actEta: document.getElementById("actEta"),
    actFile: document.getElementById("actFile"),
    stopJobBtn: document.getElementById("stopJobBtn"),
    liveTagPreview: document.getElementById("liveTagPreview"),
    liveThumb: document.getElementById("liveThumb"),
    liveSpecies: document.getElementById("liveSpecies"),
    liveScore: document.getElementById("liveScore"),
    liveCaption: document.getElementById("liveCaption"),
    liveAudio: document.getElementById("liveAudio"),
    kpiTotalAssets: document.getElementById("kpiTotalAssets"),
    kpiBurstHeroes: document.getElementById("kpiBurstHeroes"),
    kpiTagged: document.getElementById("kpiTagged"),
    kpiReelWorthy: document.getElementById("kpiReelWorthy"),
    searchInput: document.getElementById("searchInput"),
    clearSearchBtn: document.getElementById("clearSearchBtn"),
    workspaceFilesPanel: document.getElementById("workspaceFilesPanel"),
    scannedFilesCountBadge: document.getElementById("scannedFilesCountBadge"),
    scannedFilesFolderHint: document.getElementById("scannedFilesFolderHint"),
    refreshScannedFilesBtn: document.getElementById("refreshScannedFilesBtn"),
    workspaceFilesTable: document.getElementById("workspaceFilesTable"),
    workspaceFilesTableBody: document.getElementById("workspaceFilesTableBody"),
    workspaceFilesEmptyState: document.getElementById("workspaceFilesEmptyState"),
    categoryPills: document.getElementById("categoryPills"),
    driveSelectFilter: document.getElementById("driveSelectFilter"),
    sortSelect: document.getElementById("sortSelect"),
    galleryGrid: document.getElementById("galleryGrid"),
    emptyState: document.getElementById("emptyState"),
    paginationBar: document.getElementById("paginationBar"),
    prevPageBtn: document.getElementById("prevPageBtn"),
    nextPageBtn: document.getElementById("nextPageBtn"),
    pageInfo: document.getElementById("pageInfo"),
    drivesGrid: document.getElementById("drivesGrid"),
    depsTable: document.getElementById("depsTable"),
    refreshHealthBtn: document.getElementById("refreshHealthBtn"),
    logsToggleHeader: document.getElementById("logsToggleHeader"),
    logsChevron: document.getElementById("logsChevron"),
    logsDrawer: document.getElementById("logsDrawer"),
    logsBadge: document.getElementById("logsBadge"),
    logsTerminal: document.getElementById("logsTerminal"),
    copyLogsBtn: document.getElementById("copyLogsBtn"),
    clearLogsViewBtn: document.getElementById("clearLogsViewBtn"),
    resetArchiveBtn: document.getElementById("resetArchiveBtn"),
    folderBrowserModal: document.getElementById("folderBrowserModal"),
    closeFolderModalBtn: document.getElementById("closeFolderModalBtn"),
    cancelFolderModalBtn: document.getElementById("cancelFolderModalBtn"),
    folderUpBtn: document.getElementById("folderUpBtn"),
    folderBreadcrumbs: document.getElementById("folderBreadcrumbs"),
    nativePickerFallbackBtn: document.getElementById("nativePickerFallbackBtn"),
    folderBrowserList: document.getElementById("folderBrowserList"),
    folderModalCurrentPath: document.getElementById("folderModalCurrentPath"),
    selectCurrentFolderBtn: document.getElementById("selectCurrentFolderBtn"),
    lightboxModal: document.getElementById("lightboxModal"),
    closeLightboxBtn: document.getElementById("closeLightboxBtn"),
    mediaViewport: document.getElementById("mediaViewport"),
    burstStripWrap: document.getElementById("burstStripWrap"),
    burstThumbnails: document.getElementById("burstThumbnails"),
    inspectOfflineBanner: document.getElementById("inspectOfflineBanner"),
    inspectOfflineDriveLabel: document.getElementById("inspectOfflineDriveLabel"),
    inspectSpecies: document.getElementById("inspectSpecies"),
    inspectScore: document.getElementById("inspectScore"),
    inspectConfidenceBar: document.getElementById("inspectConfidenceBar"),
    inspectConfidenceText: document.getElementById("inspectConfidenceText"),
    chipCategory: document.getElementById("chipCategory"),
    chipBehavior: document.getElementById("chipBehavior"),
    chipLighting: document.getElementById("chipLighting"),
    chipFraming: document.getElementById("chipFraming"),
    inspectCaption: document.getElementById("inspectCaption"),
    inspectAudioSection: document.getElementById("inspectAudioSection"),
    inspectAudioSummary: document.getElementById("inspectAudioSummary"),
    inspectAudioChips: document.getElementById("inspectAudioChips"),
    inspectSpeechBox: document.getElementById("inspectSpeechBox"),
    inspectSpeechText: document.getElementById("inspectSpeechText"),
    inspectVideoHighlightsSection: document.getElementById("inspectVideoHighlightsSection"),
    inspectHighlightsList: document.getElementById("inspectHighlightsList"),
    exifCamera: document.getElementById("exifCamera"),
    exifLens: document.getElementById("exifLens"),
    exifFocal: document.getElementById("exifFocal"),
    exifExposure: document.getElementById("exifExposure"),
    exifCaptured: document.getElementById("exifCaptured"),
    exifDim: document.getElementById("exifDim"),
    exifFolder: document.getElementById("exifFolder"),
    revealInExplorerBtn: document.getElementById("revealInExplorerBtn"),
    toastContainer: document.getElementById("toastContainer"),
  };

  // Toast Notification Helper
  function showToast(message, type = "info") {
    const toast = document.createElement("div");
    toast.className = `toast ${type}`;
    toast.textContent = message;
    el.toastContainer.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      setTimeout(() => toast.remove(), 250);
    }, 3500);
  }

  // Format Helper
  function formatBytes(bytes) {
    if (!bytes || bytes === 0) return "0 B";
    const k = 1024;
    const sizes = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + " " + sizes[i];
  }

  function formatDuration(sec) {
    if (!sec) return "0:00";
    const s = Math.round(sec);
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${m}:${rem.toString().padStart(2, "0")}`;
  }

  function renderStars(score) {
    const s = Math.round(score || 0);
    return "★".repeat(Math.min(5, Math.max(0, s))) + "☆".repeat(Math.max(0, 5 - s));
  }

  // ==================== NAVIGATION TABS ====================
  function switchTab(tabName) {
    state.activeTab = tabName;
    el.tabs.forEach((t) => t.classList.toggle("active", t.dataset.tab === tabName));
    el.views.forEach((v) => v.classList.toggle("active", v.id === `view-${tabName}`));

    if (tabName === "workspace") {
      fetchHealthAndKPIs();
      loadAvailableDrives();
    } else if (tabName === "explore") {
      fetchDrivesList();
      fetchAssets();
    } else if (tabName === "organize") {
      loadOrganizeDrives().then(loadCleanupCandidates);
      loadOrganizeHistory();
    } else if (tabName === "drives") {
      fetchDrivesList();
      fetchHealthAndKPIs();
      fetchEngineStatus();
      loadAvailableDrives();
    }
  }

  el.tabs.forEach((tab) => {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  });

  // ==================== ENGINE MANAGEMENT ====================
  async function fetchEngineStatus() {
    try {
      const res = await fetch("/api/engine/status");
      const data = await res.json();
      state.engineStatus = data;

      if (data.reachable) {
        el.engineDot.className = "status-dot running";
        if (data.compute_device) {
          const parts = data.compute_device.split(":");
          const devName = parts[1] ? parts[1].trim().split("(")[0].trim() : parts[0];
          el.engineText.textContent = `GPU: ${devName}`;
        } else {
          el.engineText.textContent = data.managed_by_ui ? "Running (Managed)" : "Running (External)";
        }
        el.engineToggleBtn.textContent = "Stop";
        el.engineToggleBtn.className = "btn-xs btn-outline btn-danger";
      } else {
        el.engineDot.className = "status-dot stopped";
        el.engineText.textContent = "Engine Stopped";
        el.engineToggleBtn.textContent = "Start";
        el.engineToggleBtn.className = "btn-xs btn-outline";
      }

      // Update logs in drawer
      if (data.logs && data.logs.length > 0) {
        el.logsBadge.textContent = `${data.logs.length} lines`;
        el.logsTerminal.textContent = data.logs.join("\n");
        el.logsTerminal.scrollTop = el.logsTerminal.scrollHeight;
      }
    } catch (e) {
      el.engineDot.className = "status-dot stopped";
      el.engineText.textContent = "Offline";
    }
  }

  el.engineToggleBtn.addEventListener("click", async () => {
    const isRunning = state.engineStatus.reachable;
    el.engineDot.className = "status-dot starting";
    el.engineText.textContent = isRunning ? "Stopping..." : "Starting...";
    el.engineToggleBtn.disabled = true;

    try {
      const endpoint = isRunning ? "/api/engine/stop" : "/api/engine/start";
      const res = await fetch(endpoint, { method: "POST" });
      const data = await res.json();
      showToast(data.message, data.success ? "success" : "error");
    } catch (e) {
      showToast(`Engine operation failed: ${e}`, "error");
    } finally {
      el.engineToggleBtn.disabled = false;
      await fetchEngineStatus();
    }
  });

  el.engineTestBtn.addEventListener("click", async () => {
    showToast("Running LFM3 Omni multimodal smoke test...", "info");
    try {
      const res = await fetch("/api/engine/self-test", { method: "POST" });
      const data = await res.json();
      if (data.passed) {
        showToast(`⚡ Test Passed! Latency: ${data.latency_ms}ms (${data.species})`, "success");
      } else {
        showToast(`❌ Test Failed: ${data.message}`, "error");
      }
    } catch (e) {
      showToast(`Test request failed: ${e}`, "error");
    }
  });

  // ==================== WORKSPACE (SCAN & TAG) ====================

  // Set and validate selected path state
  function setSelectedPathState(resolvedPath, suggestedLabel, serial) {
    state.selectedPath = resolvedPath;
    if (el.manualPathInput) {
      el.manualPathInput.value = resolvedPath;
    }
    if (el.selectedPathDisplay) {
      el.selectedPathDisplay.textContent = `✓ Selected: ${resolvedPath}${serial ? ` (Serial: ${serial})` : ""}`;
      el.selectedPathDisplay.title = resolvedPath;
      el.selectedPathDisplay.classList.add("confirmed");
    }
    if (suggestedLabel) {
      el.driveLabelInput.value = suggestedLabel;
      state.selectedDriveLabel = suggestedLabel;
    }
    updateActiveDrivePill(resolvedPath);
    loadWorkspaceFiles();
  }

  async function applyManualPath(inputPath) {
    const raw = (inputPath || "").trim();
    if (!raw) {
      showToast("Please enter a valid directory path.", "error");
      return false;
    }
    try {
      const res = await fetch("/api/system/resolve-path", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: raw }),
      });
      const data = await res.json();
      if (data.valid && data.path) {
        setSelectedPathState(data.path, data.suggested_drive_label, data.volume_serial);
        showToast(`Path confirmed: ${data.path}`, "success");
        return true;
      } else {
        showToast(`Invalid path: ${data.error || "Directory not found"}`, "error");
        return false;
      }
    } catch (e) {
      showToast(`Failed to validate path: ${e}`, "error");
      return false;
    }
  }

  // In-Studio Instant Folder Browser + Native Windows Fallback
  async function loadFolderBrowserDir(targetPath) {
    if (!el.folderBrowserList) return;
    el.folderBrowserList.innerHTML = '<div class="folder-modal-empty">Loading folders...</div>';
    try {
      const qs = targetPath ? `?path=${encodeURIComponent(targetPath)}` : "";
      const res = await fetch(`/api/system/list-dirs${qs}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Unable to list folder");

      state.folderBrowser.currentPath = data.current_path || "";
      state.folderBrowser.parentPath = data.parent_path || null;
      state.folderBrowser.atRoot = Boolean(data.at_root);

      // Update Up & Select buttons
      if (el.folderUpBtn) {
        el.folderUpBtn.disabled = Boolean(data.at_root);
      }
      if (el.selectCurrentFolderBtn) {
        el.selectCurrentFolderBtn.disabled = !data.current_path;
      }
      if (el.folderModalCurrentPath) {
        el.folderModalCurrentPath.textContent = data.current_path || "Select a drive or folder above";
        el.folderModalCurrentPath.title = data.current_path || "";
      }

      // Render Breadcrumbs
      if (el.folderBreadcrumbs) {
        el.folderBreadcrumbs.innerHTML = "";
        const rootCrumb = document.createElement("button");
        rootCrumb.type = "button";
        rootCrumb.className = "crumb-btn";
        rootCrumb.textContent = "💻 Drives";
        rootCrumb.addEventListener("click", () => loadFolderBrowserDir(""));
        el.folderBreadcrumbs.appendChild(rootCrumb);

        (data.breadcrumbs || []).forEach((b) => {
          const sep = document.createElement("span");
          sep.className = "crumb-sep";
          sep.textContent = "/";
          el.folderBreadcrumbs.appendChild(sep);

          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "crumb-btn";
          btn.textContent = b.name;
          btn.addEventListener("click", () => loadFolderBrowserDir(b.path));
          el.folderBreadcrumbs.appendChild(btn);
        });
      }

      // Render List
      el.folderBrowserList.innerHTML = "";
      if (data.at_root) {
        if (data.drives && data.drives.length > 0) {
          const lbl = document.createElement("div");
          lbl.className = "folder-section-label";
          lbl.textContent = "Drives & Volumes";
          el.folderBrowserList.appendChild(lbl);

          data.drives.forEach((d) => {
            const row = document.createElement("button");
            row.type = "button";
            row.className = "folder-row";
            row.innerHTML = `
              <span class="folder-row-left">
                <span>💾</span>
                <span class="folder-row-name">${d.letter}\\ — ${d.label}</span>
              </span>
              <span class="folder-row-meta">${d.free_gb} GB free / ${d.total_gb} GB</span>
            `;
            row.addEventListener("click", () => loadFolderBrowserDir(d.path));
            el.folderBrowserList.appendChild(row);
          });
        }

        if (data.shortcuts && data.shortcuts.length > 0) {
          const lbl = document.createElement("div");
          lbl.className = "folder-section-label";
          lbl.textContent = "Quick Folders";
          el.folderBrowserList.appendChild(lbl);

          data.shortcuts.forEach((s) => {
            const row = document.createElement("button");
            row.type = "button";
            row.className = "folder-row";
            row.innerHTML = `
              <span class="folder-row-left">
                <span>📂</span>
                <span class="folder-row-name">${s.name}</span>
              </span>
              <span class="folder-row-meta text-truncate" style="max-width: 260px;">${s.path}</span>
            `;
            row.addEventListener("click", () => loadFolderBrowserDir(s.path));
            el.folderBrowserList.appendChild(row);
          });
        }
      } else {
        if (!data.directories || data.directories.length === 0) {
          el.folderBrowserList.innerHTML = '<div class="folder-modal-empty">No subfolders inside this directory. Click <strong>Use This Folder</strong> below to scan it.</div>';
        } else {
          data.directories.forEach((dir) => {
            const row = document.createElement("button");
            row.type = "button";
            row.className = "folder-row";
            row.innerHTML = `
              <span class="folder-row-left">
                <span>📁</span>
                <span class="folder-row-name">${dir.name}</span>
              </span>
              <span class="folder-row-meta">Open →</span>
            `;
            row.addEventListener("click", () => loadFolderBrowserDir(dir.path));
            el.folderBrowserList.appendChild(row);
          });
        }
      }
    } catch (e) {
      el.folderBrowserList.innerHTML = `<div class="folder-modal-empty">Could not open folder: ${e.message}. <button type="button" class="btn btn-xs btn-outline" id="retryRootBrowseBtn">Back to Drives</button></div>`;
      const retryBtn = document.getElementById("retryRootBrowseBtn");
      if (retryBtn) {
        retryBtn.addEventListener("click", () => loadFolderBrowserDir(""));
      }
    }
  }

  function openFolderBrowserModal() {
    if (!el.folderBrowserModal) return;
    el.folderBrowserModal.classList.remove("hidden");
    const currentVal = state.selectedPath || (el.manualPathInput ? el.manualPathInput.value.trim() : "");
    loadFolderBrowserDir(currentVal || "");
  }

  function closeFolderBrowserModal() {
    if (!el.folderBrowserModal) return;
    el.folderBrowserModal.classList.add("hidden");
  }

  async function launchNativePickerDialog() {
    const targetBtn = el.nativePickerFallbackBtn || el.pickFolderBtn;
    const origHtml = targetBtn.innerHTML;
    targetBtn.disabled = true;
    targetBtn.textContent = "Opening Windows dialog...";
    const abortCtrl = new AbortController();
    const timeoutId = setTimeout(() => abortCtrl.abort(), 45000);
    try {
      const currentVal = state.folderBrowser.currentPath || state.selectedPath || (el.manualPathInput ? el.manualPathInput.value.trim() : null);
      const res = await fetch("/api/system/pick-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ initial_path: currentVal }),
        signal: abortCtrl.signal,
      });
      const data = await res.json();
      if (data.path) {
        setSelectedPathState(data.path, data.suggested_drive_label, data.volume_serial);
        closeFolderBrowserModal();
        showToast(`Selected: ${data.path}`, "success");
      } else if (data.busy) {
        showToast("A Windows folder dialog is already open.", "info");
      } else if (data.cancelled) {
        showToast("Windows folder selection cancelled.", "info");
      } else {
        showToast("No folder chosen.", "info");
      }
    } catch (e) {
      if (e.name === "AbortError") {
        showToast("Windows dialog timed out. Use the in-Studio browser above.", "info");
      } else {
        showToast(`Picker error: ${e}`, "error");
      }
    } finally {
      clearTimeout(timeoutId);
      targetBtn.disabled = false;
      targetBtn.innerHTML = origHtml;
    }
  }

  el.pickFolderBtn.addEventListener("click", () => {
    openFolderBrowserModal();
  });

  if (el.closeFolderModalBtn) {
    el.closeFolderModalBtn.addEventListener("click", closeFolderBrowserModal);
  }
  if (el.cancelFolderModalBtn) {
    el.cancelFolderModalBtn.addEventListener("click", closeFolderBrowserModal);
  }
  if (el.folderBrowserModal) {
    el.folderBrowserModal.addEventListener("click", (e) => {
      if (e.target === el.folderBrowserModal) closeFolderBrowserModal();
    });
  }
  if (el.folderUpBtn) {
    el.folderUpBtn.addEventListener("click", () => {
      if (state.folderBrowser.atRoot) return;
      loadFolderBrowserDir(state.folderBrowser.parentPath || "");
    });
  }
  if (el.selectCurrentFolderBtn) {
    el.selectCurrentFolderBtn.addEventListener("click", async () => {
      const chosen = state.folderBrowser.currentPath;
      if (!chosen) return;
      if (state.folderBrowser.target === "organize") {
        if (el.orgTargetRootInput) el.orgTargetRootInput.value = chosen;
        state.folderBrowser.target = "workspace";
        closeFolderBrowserModal();
        return;
      }
      el.selectCurrentFolderBtn.disabled = true;
      const ok = await applyManualPath(chosen);
      el.selectCurrentFolderBtn.disabled = false;
      if (ok) {
        closeFolderBrowserModal();
      }
    });
  }
  if (el.nativePickerFallbackBtn) {
    el.nativePickerFallbackBtn.addEventListener("click", launchNativePickerDialog);
  }

  if (el.applyPathBtn) {
    el.applyPathBtn.addEventListener("click", () => {
      applyManualPath(el.manualPathInput ? el.manualPathInput.value : "");
    });
  }

  if (el.manualPathInput) {
    el.manualPathInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        applyManualPath(el.manualPathInput.value);
      }
    });
  }

  async function loadAvailableDrives() {
    if (!el.quickDrivesList) return;
    try {
      const res = await fetch("/api/system/available-drives");
      const data = await res.json();
      const drives = data.drives || [];
      if (!drives.length) {
        el.quickDrivesList.innerHTML = '<span class="text-muted text-xs">No external drives detected</span>';
        return;
      }
      el.quickDrivesList.innerHTML = "";
      drives.forEach((d) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "drive-pill";
        btn.dataset.path = d.path;
        btn.title = `${d.label} (${d.free_gb} GB free of ${d.total_gb} GB)`;
        btn.innerHTML = `<span>💾 ${d.letter}\\</span><span class="drive-size">${d.free_gb}GB</span>`;
        btn.addEventListener("click", () => {
          setSelectedPathState(d.path, null, d.volume_serial);
          applyManualPath(d.path);
        });
        el.quickDrivesList.appendChild(btn);
      });
      if (state.selectedPath) {
        updateActiveDrivePill(state.selectedPath);
      }
    } catch (e) {
      console.error("Failed to fetch available drives", e);
    }
  }

  function updateActiveDrivePill(currentPath) {
    if (!el.quickDrivesList) return;
    const normalized = (currentPath || "").toLowerCase();
    el.quickDrivesList.querySelectorAll(".drive-pill").forEach((pill) => {
      const p = (pill.dataset.path || "").toLowerCase();
      if (normalized.startsWith(p)) {
        pill.classList.add("active");
      } else {
        pill.classList.remove("active");
      }
    });
  }

  el.driveLabelInput.addEventListener("input", (e) => {
    state.selectedDriveLabel = e.target.value.trim();
  });

  // Segmented Control for Scope
  el.scopeControl.addEventListener("click", (e) => {
    const btn = e.target.closest(".segment");
    if (!btn) return;
    el.scopeControl.querySelectorAll(".segment").forEach((s) => s.classList.remove("active"));
    btn.classList.add("active");
    const lim = btn.dataset.limit;
    state.scanLimit = lim === "all" ? null : parseInt(lim, 10);
  });

  function setJobActionButtons(isRunning, jobType = "scan") {
    if (isRunning) {
      el.startScanBtn.disabled = true;
      el.startTagBtn.disabled = true;
      if (jobType === "scan") {
        el.startScanBtn.textContent = "Scan Running...";
        el.startTagBtn.textContent = "Run Multimodal Tagging";
      } else {
        el.startScanBtn.textContent = "Start Read-Only Scan";
        el.startTagBtn.textContent = "Tagging Running...";
      }
    } else {
      el.startScanBtn.disabled = false;
      el.startTagBtn.disabled = false;
      el.startScanBtn.textContent = "Start Read-Only Scan";
      el.startTagBtn.textContent = "Run Multimodal Tagging";
    }
  }

  // Start Read-Only Scan
  el.startScanBtn.addEventListener("click", async () => {
    if (el.startScanBtn.disabled) return;
    el.startScanBtn.disabled = true;
    el.startScanBtn.textContent = "Starting Scan...";

    try {
      if (!state.selectedPath && el.manualPathInput && el.manualPathInput.value.trim()) {
        const ok = await applyManualPath(el.manualPathInput.value.trim());
        if (!ok) {
          setJobActionButtons(false);
          return;
        }
      }
      if (!state.selectedPath) {
        showToast("Please choose a folder or drive first.", "error");
        setJobActionButtons(false);
        return;
      }
      const label = el.driveLabelInput.value.trim() || "DRIVE_01";

      // Optimistically show live progress strip & lock buttons immediately
      setJobActionButtons(true, "scan");
      el.activityStrip.classList.remove("hidden");
      el.activitySpinner.classList.remove("hidden");
      el.stopJobBtn.classList.remove("hidden");
      el.stopJobBtn.disabled = false;
      el.activityTitle.textContent = "Starting Read-Only Scan...";
      el.activityTypeBadge.textContent = "SCAN";
      el.activityProgressBar.style.width = "0%";
      el.actProcessed.textContent = "Counting files...";
      el.actFile.textContent = state.selectedPath;

      // Clear or set scanning state in workspace files panel so stale files never linger
      if (el.scannedFilesCountBadge) {
        el.scannedFilesCountBadge.textContent = "Scanning...";
      }
      if (el.scannedFilesFolderHint) {
        el.scannedFilesFolderHint.textContent = `📁 ${state.selectedPath}`;
      }
      if (el.workspaceFilesTable) el.workspaceFilesTable.classList.add("hidden");
      if (el.workspaceFilesTableBody) el.workspaceFilesTableBody.innerHTML = "";
      if (el.workspaceFilesEmptyState) {
        el.workspaceFilesEmptyState.textContent = "Scanning directory... Discovered files will appear here.";
        el.workspaceFilesEmptyState.classList.remove("hidden");
      }

      const res = await fetch("/api/jobs/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          folder_path: state.selectedPath,
          drive_label: label,
          limit: state.scanLimit,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to start scan");
      showToast("Read-only scan started.", "success");
    } catch (e) {
      setJobActionButtons(false);
      el.activitySpinner.classList.add("hidden");
      el.activityTitle.textContent = "Scan Failed to Start";
      showToast(e.message, "error");
    }
  });

  // Start Multimodal Tagging
  el.startTagBtn.addEventListener("click", async () => {
    if (el.startTagBtn.disabled) return;
    if (!state.engineStatus.reachable) {
      const startNow = confirm("LFM3 Omni Engine is stopped. Start it now before tagging?");
      if (startNow) {
        el.engineToggleBtn.click();
      }
      return;
    }

    const label = el.driveLabelInput.value.trim() || null;
    const includeAudio = el.includeAudioCheck.checked;
    const retryErrors = el.retryErrorsCheck.checked;
    const forceRetag = el.forceRetagCheck ? el.forceRetagCheck.checked : false;

    setJobActionButtons(true, "tag");
    el.activityStrip.classList.remove("hidden");
    el.activitySpinner.classList.remove("hidden");
    el.activityTitle.textContent = "Starting Multimodal Tagging...";
    el.activityTypeBadge.textContent = "TAG";

    try {
      const res = await fetch("/api/jobs/tag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          drive_label: label,
          drive_root: state.selectedPath || null,
          media_type: "all",
          limit: state.scanLimit,
          include_audio: includeAudio,
          retry_errors: retryErrors,
          force_retag: forceRetag,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to start tagging");
      showToast("Multimodal tagging started.", "success");
    } catch (e) {
      setJobActionButtons(false);
      el.activitySpinner.classList.add("hidden");
      showToast(e.message, "error");
    }
  });

  // Safe Stop Job
  el.stopJobBtn.addEventListener("click", async () => {
    el.stopJobBtn.disabled = true;
    el.stopJobBtn.textContent = "Stopping...";
    try {
      const res = await fetch("/api/jobs/stop", { method: "POST" });
      const data = await res.json();
      showToast(data.message, "info");
    } catch (e) {
      showToast(`Stop failed: ${e}`, "error");
    } finally {
      el.stopJobBtn.disabled = false;
      el.stopJobBtn.textContent = "Safe Stop";
    }
  });

  // ==================== SSE LIVE UPDATES ====================
  function initSSE() {
    const evtSource = new EventSource("/api/jobs/stream");

    evtSource.onmessage = (event) => {
      try {
        const job = JSON.parse(event.data);
        renderJobProgress(job);
      } catch (e) {
        // Keepalive comment or parse issue
      }
    };

    evtSource.onerror = () => {
      // Auto-reconnects natively
    };
  }

  function renderJobProgress(job) {
    if (!job) return;
    state.currentJob = job;

    if (job.status === "running" || job.status === "stopping") {
      setJobActionButtons(true, job.type);
      el.activityStrip.classList.remove("hidden");
      el.activitySpinner.classList.remove("hidden");
      el.stopJobBtn.classList.remove("hidden");
      el.stopJobBtn.disabled = job.status === "stopping";
      el.activityTitle.textContent =
        job.status === "stopping"
          ? "Stopping safely after current file..."
          : job.phase === "counting"
          ? "Counting media files..."
          : job.type === "scan"
          ? "Scanning & Deduplicating..."
          : "Analyzing with LFM3 Omni 2B...";
      el.activityTypeBadge.textContent = job.type.toUpperCase();

      // Progress bar
      if (job.phase === "counting") {
        el.activityProgressBar.style.width = "10%";
        el.actProcessed.textContent = "Counting files...";
      } else if (job.total && job.total > 0) {
        const pct = Math.min(100, Math.round((job.processed / job.total) * 100));
        el.activityProgressBar.style.width = `${pct}%`;
        el.actProcessed.textContent = `${job.processed} / ${job.total} (${pct}%)`;
      } else {
        el.activityProgressBar.style.width = "100%";
        el.actProcessed.textContent = `${job.processed} files`;
      }

      el.actSpeed.textContent = `${job.rate_per_min || 0} / min`;
      if (job.eta_sec) {
        const m = Math.floor(job.eta_sec / 60);
        const s = job.eta_sec % 60;
        el.actEta.textContent = `${m}m ${s}s`;
      } else {
        el.actEta.textContent = "--";
      }

      el.actFile.textContent = job.current_file || "--";

      // Live Card
      if (job.last_tag_preview) {
        el.liveTagPreview.classList.remove("hidden");
        const p = job.last_tag_preview;
        if (p.asset_id) {
          el.liveThumb.src = `/api/media/${p.asset_id}/thumb`;

          // Live update row in workspace files table if visible
          const rowNameCell = document.getElementById(`ws-new-name-${p.asset_id}`);
          const rowDescCell = document.getElementById(`ws-desc-${p.asset_id}`);
          const rowElem = document.getElementById(`ws-file-row-${p.asset_id}`);

          if (rowElem) {
            rowElem.classList.add("row-just-tagged");
            setTimeout(() => rowElem.classList.remove("row-just-tagged"), 1800);
          }
          if (rowNameCell && (p.new_file_name || p.suggested_filename)) {
            const cleanFull = p.new_file_name || p.suggested_filename;
            const input = rowNameCell.querySelector(".new-name-input");
            if (input) {
              if (document.activeElement !== input) {
                const ext = input.dataset.ext || "";
                const stem = ext && cleanFull.toLowerCase().endsWith(ext.toLowerCase())
                  ? cleanFull.slice(0, -ext.length)
                  : cleanFull;
                input.value = stem;
                input.dataset.origStem = stem;
              }
            } else {
              rowNameCell.innerHTML = `<span class="new-filename-badge">${escapeHtml(cleanFull)}</span>`;
            }
          }
          if (rowDescCell && (p.description || p.caption)) {
            const desc = p.description || p.caption;
            rowDescCell.innerHTML = `<span class="description-text">${escapeHtml(desc)}</span>`;
          }
        }
        el.liveSpecies.textContent = p.species || "Identified Asset";
        el.liveScore.textContent = `★ ${p.score || 0}/5`;
        el.liveCaption.textContent = p.caption || "--";
        el.liveAudio.textContent = p.audio_summary ? `🔊 ${p.audio_summary}` : "";
      }
    } else if (job.status === "completed" || job.status === "cancelled" || job.status === "error") {
      setJobActionButtons(false);
      el.activitySpinner.classList.add("hidden");
      el.stopJobBtn.classList.add("hidden");

      if (!el.activityStrip.classList.contains("hidden")) {
        if (job.status === "error") {
          const errMsg = (job.summary && job.summary.error) || "Unknown job error";
          el.activityTitle.textContent = `Job Failed: ${errMsg}`;
          el.activityProgressBar.style.width = "100%";
          el.actEta.textContent = "Error";
          showToast(`Job error: ${errMsg}`, "error");
        } else {
          el.activityProgressBar.style.width = "100%";
          if (job.status === "cancelled") {
            el.activityTitle.textContent = "Job Stopped by User";
          } else if (job.type === "tag" && job.processed === 0 && (job.errors_count || 0) === 0) {
            const skip = (job.summary && job.summary.skip_summary) || {};
            const parts = [];
            if (skip.skipped_duplicate) parts.push(`${skip.skipped_duplicate} skipped as duplicates`);
            if (skip.already_done) parts.push(`${skip.already_done} already tagged`);
            if (skip.skipped_non_hero) parts.push(`${skip.skipped_non_hero} burst non-heroes`);
            if (skip.errored) parts.push(`${skip.errored} errored`);
            const detail = parts.length
              ? `0 pending files — ${parts.join(", ")}. Check "Force Re-tag" to analyze them again.`
              : '0 pending files to tag. Check "Force Re-tag" to re-analyze existing files.';
            el.activityTitle.textContent = detail;
            showToast(detail, "info");
          } else {
            el.activityTitle.textContent = `Job Completed: ${job.processed} file${job.processed === 1 ? "" : "s"} processed`;
          }
          el.actProcessed.textContent = `${job.processed} / ${job.processed} (100%)`;
          el.actEta.textContent = "Done";
        }

        setTimeout(() => {
          fetchHealthAndKPIs();
          loadWorkspaceFiles();
          if (state.activeTab === "explore") fetchAssets();
        }, 400);
      }
    }
  }

  // ==================== SYSTEM HEALTH & KPIS ====================
  async function fetchHealthAndKPIs(refresh = false) {
    try {
      const url = refresh ? "/api/system/health?refresh=true" : "/api/system/health";
      const res = await fetch(url);
      const data = await res.json();

      // Update KPIs
      const kpis = data.kpis || {};
      el.kpiTotalAssets.textContent = kpis.total_assets?.toLocaleString() || "0";
      el.kpiBurstHeroes.textContent = kpis.burst_hero_count?.toLocaleString() || "0";
      el.kpiTagged.textContent = kpis.tagged_count?.toLocaleString() || "0";
      el.kpiReelWorthy.textContent = kpis.reel_worthy_count?.toLocaleString() || "0";

      // Render Dependencies Table
      if (data.dependencies) {
        el.depsTable.innerHTML = "";
        data.dependencies.forEach((dep) => {
          const row = document.createElement("div");
          row.className = "dep-row";

          const statusClass = dep.status.toLowerCase();
          row.innerHTML = `
            <span class="dep-name">${dep.name}</span>
            <span class="dep-details" title="${dep.details}">${dep.version} — ${dep.details}</span>
            <span class="status-badge ${statusClass}">${dep.status}</span>
          `;
          el.depsTable.appendChild(row);
        });
      }
    } catch (e) {
      console.error("Failed to load health/KPIs:", e);
    }
  }

  el.refreshHealthBtn.addEventListener("click", async () => {
    showToast("Refreshing system status...", "info");
    await Promise.all([fetchHealthAndKPIs(true), fetchEngineStatus()]);
  });

  async function fetchEngineLogs(tail = 200) {
    try {
      const res = await fetch(`/api/engine/logs?tail=${tail}`);
      if (!res.ok) return;
      const data = await res.json();
      if (data.logs && data.logs.length > 0) {
        el.logsBadge.textContent = `${data.total_buffered} lines`;
        el.logsTerminal.textContent = data.logs.join("\n");
        el.logsTerminal.scrollTop = el.logsTerminal.scrollHeight;
      }
    } catch (e) {
      // Non-blocking log poll
    }
  }

  // Collapsible Logs Drawer
  el.logsToggleHeader.addEventListener("click", () => {
    const isOpen = el.logsDrawer.classList.toggle("open");
    el.logsChevron.classList.toggle("open", isOpen);
    if (isOpen) {
      fetchEngineStatus();
      fetchEngineLogs(200);
    }
  });

  el.copyLogsBtn.addEventListener("click", () => {
    navigator.clipboard.writeText(el.logsTerminal.textContent);
    showToast("Logs copied to clipboard.", "success");
  });

  el.clearLogsViewBtn.addEventListener("click", () => {
    el.logsTerminal.textContent = "Cleared view.";
  });

  // ==================== DRIVES MANAGEMENT ====================
  async function fetchDrivesList() {
    try {
      const res = await fetch("/api/drives");
      const data = await res.json();
      const drives = data.drives || [];

      // Update Drive Filter Dropdown in Explore
      const currentSelected = el.driveSelectFilter.value;
      el.driveSelectFilter.innerHTML = '<option value="">All Drives</option>';
      drives.forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.label;
        opt.textContent = `${d.label} (${d.total_assets} files)`;
        if (d.label === currentSelected) opt.selected = true;
        el.driveSelectFilter.appendChild(opt);
      });

      // Render Drive Cards in Drives View
      el.drivesGrid.innerHTML = "";
      if (drives.length === 0) {
        el.drivesGrid.innerHTML = `
          <div class="empty-state">
            <div class="empty-title">No drives scanned yet</div>
            <div class="empty-desc text-muted">Use the Workspace tab to scan your first external drive or folder.</div>
          </div>
        `;
        return;
      }

      drives.forEach((d) => {
        const card = document.createElement("div");
        card.className = "drive-card";

        const mountIndicator = d.is_mounted
          ? '<span class="status-badge pass">Mounted</span>'
          : '<span class="status-badge fail">Offline</span>';

        card.innerHTML = `
          <div class="drive-card-header">
            <div class="drive-label-title">${d.label}</div>
            ${mountIndicator}
          </div>
          <div class="drive-stats-list">
            <div class="drive-stat-row">
              <span>Volume Serial:</span>
              <span>${d.volume_serial || "N/A"}</span>
            </div>
            <div class="drive-stat-row">
              <span>Total Assets:</span>
              <span>${d.total_assets} (${formatBytes(d.total_bytes)})</span>
            </div>
            <div class="drive-stat-row">
              <span>Media Breakdown:</span>
              <span>${d.raw_count} RAW · ${d.photo_count} JPG · ${d.video_count} Video</span>
            </div>
            <div class="drive-stat-row">
              <span>Exact Duplicates:</span>
              <span>${d.duplicate_count} (${formatBytes(d.duplicate_bytes)} saved)</span>
            </div>
            <div class="drive-stat-row">
              <span>Burst Grouping:</span>
              <span>${d.bursts_count} bursts (${d.burst_savings})</span>
            </div>
            <div class="drive-stat-row">
              <span>Last Known Mount:</span>
              <span class="text-truncate" style="max-width: 180px;" title="${d.mount_point_last}">${d.mount_point_last || "Unknown"}</span>
            </div>
          </div>
        `;
        el.drivesGrid.appendChild(card);
      });
    } catch (e) {
      console.error("Failed to load drives:", e);
    }
  }

  // ==================== EXPLORE GALLERY ====================
  async function fetchAssets() {
    const params = new URLSearchParams({
      page: state.explore.page,
      page_size: state.explore.pageSize,
      sort: state.explore.sort,
    });

    if (state.explore.query) params.append("q", state.explore.query);
    if (state.explore.category) params.append("category", state.explore.category);
    if (state.explore.mediaType) params.append("media_type", state.explore.mediaType);
    if (state.explore.minScore) params.append("min_score", state.explore.minScore);
    if (state.explore.reelWorthy !== null) params.append("reel_worthy", state.explore.reelWorthy);
    if (state.explore.hasAudio !== null) params.append("has_audio", state.explore.hasAudio);
    if (state.explore.driveLabel) params.append("drive_label", state.explore.driveLabel);

    try {
      const res = await fetch(`/api/assets?${params.toString()}`);
      const data = await res.json();
      state.explore.totalPages = data.total_pages;

      renderGallery(data.items, data.total);
    } catch (e) {
      console.error("Failed to fetch assets:", e);
    }
  }

  function renderGallery(items, total) {
    el.galleryGrid.innerHTML = "";

    if (!items || items.length === 0) {
      el.emptyState.classList.remove("hidden");
      el.paginationBar.classList.add("hidden");
      return;
    }

    el.emptyState.classList.add("hidden");
    el.paginationBar.classList.remove("hidden");
    el.pageInfo.textContent = `Page ${state.explore.page} of ${state.explore.totalPages} (${total} items)`;
    el.prevPageBtn.disabled = state.explore.page <= 1;
    el.nextPageBtn.disabled = state.explore.page >= state.explore.totalPages;

    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = "asset-card";
      card.dataset.id = item.id;

      const isVideo = item.media_type === "video";
      const mediaBadgeClass = isVideo ? "media-badge video" : "media-badge";
      const mediaBadgeText = isVideo
        ? `VID ${formatDuration(item.duration_sec)} ${item.has_audio ? "🔊" : ""}`
        : item.media_type === "raw_photo"
        ? "RAW"
        : "JPG";

      const stars = renderStars(item.aesthetic_score);

      card.innerHTML = `
        <div class="asset-thumb-wrap">
          <img src="/api/media/${item.id}/thumb" alt="${item.file_name}" loading="lazy">
          <div class="asset-overlay">
            <div class="overlay-top">
              <span class="${mediaBadgeClass}">${mediaBadgeText}</span>
              ${item.is_burst_hero ? '<span class="badge" title="Burst Hero Frame">HERO</span>' : ""}
            </div>
            <div class="overlay-bottom">
              <div class="overlay-species">${item.species_common || "Untagged"}</div>
              <div class="overlay-meta">
                <span class="overlay-stars">${stars}</span>
                <span>${item.drive_label}</span>
              </div>
            </div>
          </div>
        </div>
      `;

      card.addEventListener("click", () => openLightbox(item.id));
      el.galleryGrid.appendChild(card);
    });
  }

  // Filter Pills Handling
  el.categoryPills.addEventListener("click", (e) => {
    const pill = e.target.closest(".pill");
    if (!pill) return;

    el.categoryPills.querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
    pill.classList.add("active");

    // Reset filters
    state.explore.category = pill.dataset.category || "";
    state.explore.mediaType = pill.dataset.type || "";
    state.explore.reelWorthy = pill.dataset.reel ? true : null;
    state.explore.hasAudio = pill.dataset.audio ? true : null;
    state.explore.page = 1;

    fetchAssets();
  });

  // Search Input Debouncing
  let searchTimeout = null;
  el.searchInput.addEventListener("input", (e) => {
    const val = e.target.value.trim();
    el.clearSearchBtn.classList.toggle("hidden", val === "");
    clearTimeout(searchTimeout);
    searchTimeout = setTimeout(() => {
      state.explore.query = val;
      state.explore.page = 1;
      fetchAssets();
    }, 300);
  });

  el.clearSearchBtn.addEventListener("click", () => {
    el.searchInput.value = "";
    el.clearSearchBtn.classList.add("hidden");
    state.explore.query = "";
    state.explore.page = 1;
    fetchAssets();
  });

  el.driveSelectFilter.addEventListener("change", (e) => {
    state.explore.driveLabel = e.target.value;
    state.explore.page = 1;
    fetchAssets();
  });

  el.sortSelect.addEventListener("change", (e) => {
    state.explore.sort = e.target.value;
    state.explore.page = 1;
    fetchAssets();
  });

  el.prevPageBtn.addEventListener("click", () => {
    if (state.explore.page > 1) {
      state.explore.page--;
      fetchAssets();
    }
  });

  el.nextPageBtn.addEventListener("click", () => {
    if (state.explore.page < state.explore.totalPages) {
      state.explore.page++;
      fetchAssets();
    }
  });

  // ==================== LIGHTBOX & INSPECTOR ====================
  async function openLightbox(assetId) {
    state.activeAssetId = assetId;
    el.lightboxModal.classList.remove("hidden");
    el.mediaViewport.innerHTML = '<div class="spinner"></div>';

    try {
      const res = await fetch(`/api/assets/${assetId}`);
      if (!res.ok) throw new Error("Could not load asset details");
      const asset = await res.json();

      renderInspector(asset);
    } catch (e) {
      showToast(`Error opening asset: ${e}`, "error");
      closeLightbox();
    }
  }

  function renderInspector(asset) {
    const isVideo = asset.media_type === "video";
    const tags = asset.effective_tags || {};
    const isMounted = asset.is_mounted !== false;

    // Disconnected Drive Warning
    if (!isMounted) {
      if (el.inspectOfflineBanner) {
        el.inspectOfflineBanner.classList.remove("hidden");
        el.inspectOfflineDriveLabel.textContent = `"${asset.drive_label}"`;
      }
      if (el.revealInExplorerBtn) {
        el.revealInExplorerBtn.disabled = true;
        el.revealInExplorerBtn.title = `Source drive "${asset.drive_label}" is disconnected.`;
        el.revealInExplorerBtn.style.opacity = "0.5";
      }
    } else {
      if (el.inspectOfflineBanner) {
        el.inspectOfflineBanner.classList.add("hidden");
      }
      if (el.revealInExplorerBtn) {
        el.revealInExplorerBtn.disabled = false;
        el.revealInExplorerBtn.title = "";
        el.revealInExplorerBtn.style.opacity = "1";
      }
    }

    // Media Viewport
    el.mediaViewport.innerHTML = "";
    if (isVideo) {
      if (!isMounted) {
        el.mediaViewport.innerHTML = `
          <div class="video-offline-placeholder">
            <svg xmlns="http://www.w3.org/2000/svg" width="480" height="320" viewBox="0 0 480 320">
              <rect width="480" height="320" fill="#16191F"/>
              <circle cx="240" cy="140" r="36" fill="#242933"/>
              <polygon points="234,125 254,140 234,155" fill="#8E96A4"/>
              <text x="240" y="200" font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif" font-size="14" fill="#8E96A4" text-anchor="middle" font-weight="500">Video Offline (Drive Unmounted)</text>
            </svg>
            <div class="offline-overlay-text">Connect drive <strong>${asset.drive_label}</strong> to play video.</div>
          </div>
        `;
      } else {
        const video = document.createElement("video");
        video.controls = true;
        video.autoplay = true;
        video.src = `/api/media/${asset.id}/video`;
        video.id = "inspectorVideoPlayer";
        el.mediaViewport.appendChild(video);
      }
    } else {
      const img = document.createElement("img");
      img.src = `/api/media/${asset.id}/preview`;
      img.alt = asset.file_name;
      el.mediaViewport.appendChild(img);
    }

    // Burst Siblings Strip
    if (asset.burst_siblings && asset.burst_siblings.length > 1) {
      el.burstStripWrap.classList.remove("hidden");
      el.burstThumbnails.innerHTML = "";
      asset.burst_siblings.forEach((s) => {
        const item = document.createElement("div");
        item.className = `burst-thumb-item ${s.id === asset.id ? "active" : ""}`;
        item.innerHTML = `
          <img src="/api/media/${s.id}/thumb" alt="${s.file_name}">
          ${s.is_burst_hero ? '<span class="burst-hero-star">★</span>' : ""}
        `;
        item.addEventListener("click", () => openLightbox(s.id));
        el.burstThumbnails.appendChild(item);
      });
    } else {
      el.burstStripWrap.classList.add("hidden");
    }

    // Inspector Metadata
    el.inspectSpecies.textContent = tags.species_common || "Untagged";
    el.inspectScore.textContent = renderStars(tags.aesthetic_score);

    const confPct = Math.round((tags.species_confidence || 0) * 100);
    el.inspectConfidenceBar.style.width = `${confPct}%`;
    el.inspectConfidenceText.textContent = `${confPct}% species confidence`;

    // Chips
    el.chipCategory.textContent = tags.category || "category: auto";
    el.chipBehavior.textContent = tags.behavior || "behavior: n/a";
    el.chipLighting.textContent = tags.lighting_mood || "lighting: n/a";
    el.chipFraming.textContent = tags.shot_framing || "framing: n/a";

    // Caption
    el.inspectCaption.textContent = tags.visual_caption || "No visual caption recorded.";

    // Audio Insights
    el.inspectAudioSummary.textContent = tags.audio_summary || "No ambient audio summary.";
    el.inspectAudioChips.innerHTML = "";
    if (tags.audio_events && tags.audio_events.length > 0) {
      tags.audio_events.forEach((evt) => {
        const chip = document.createElement("span");
        chip.className = "chip";
        chip.textContent = `🔊 ${evt}`;
        el.inspectAudioChips.appendChild(chip);
      });
    }

    if (tags.speech_transcript) {
      el.inspectSpeechBox.classList.remove("hidden");
      el.inspectSpeechText.textContent = `"${tags.speech_transcript}"`;
    } else {
      el.inspectSpeechBox.classList.add("hidden");
    }

    // Video Highlights
    if (isVideo && asset.video_segments && asset.video_segments.length > 0) {
      el.inspectVideoHighlightsSection.classList.remove("hidden");
      el.inspectHighlightsList.innerHTML = "";
      asset.video_segments.forEach((seg) => {
        const btn = document.createElement("button");
        btn.className = "highlight-btn";
        btn.innerHTML = `
          <span>
            <span class="highlight-time">${formatDuration(seg.start_sec)} - ${formatDuration(seg.end_sec)}</span>
            <span>${seg.action_summary || "Highlight segment"}</span>
          </span>
          <span>▶</span>
        `;
        btn.addEventListener("click", () => {
          const v = document.getElementById("inspectorVideoPlayer");
          if (v) {
            v.currentTime = seg.start_sec;
            v.play();
          }
        });
        el.inspectHighlightsList.appendChild(btn);
      });
    } else {
      el.inspectVideoHighlightsSection.classList.add("hidden");
    }

    // EXIF Grid
    el.exifCamera.textContent = `${asset.camera_make || ""} ${asset.camera_model || "--"}`.trim();
    el.exifLens.textContent = asset.lens_model || "--";
    el.exifFocal.textContent = asset.focal_length_mm ? `${asset.focal_length_mm} mm` : "--";

    const exp = [];
    if (asset.iso) exp.push(`ISO ${asset.iso}`);
    if (asset.shutter_speed) exp.push(asset.shutter_speed);
    if (asset.aperture) exp.push(`f/${asset.aperture}`);
    el.exifExposure.textContent = exp.join(" · ") || "--";

    el.exifCaptured.textContent = asset.captured_at_utc ? asset.captured_at_utc.replace("T", " ") : "--";
    el.exifDim.textContent = asset.width && asset.height ? `${asset.width} × ${asset.height}` : "--";
    el.exifFolder.textContent = `${asset.drive_label}: ${asset.rel_path}`;
    el.exifFolder.title = `${asset.drive_label}: ${asset.rel_path}`;
  }

  function closeLightbox() {
    el.lightboxModal.classList.add("hidden");
    el.mediaViewport.innerHTML = "";
    state.activeAssetId = null;
  }

  el.closeLightboxBtn.addEventListener("click", closeLightbox);
  el.lightboxModal.addEventListener("click", (e) => {
    if (e.target === el.lightboxModal) closeLightbox();
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (el.folderBrowserModal && !el.folderBrowserModal.classList.contains("hidden")) {
        closeFolderBrowserModal();
      } else if (!el.lightboxModal.classList.contains("hidden")) {
        closeLightbox();
      }
    }
  });

  // Reveal in Explorer
  el.revealInExplorerBtn.addEventListener("click", async () => {
    if (!state.activeAssetId) return;
    try {
      const res = await fetch(`/api/media/${state.activeAssetId}/reveal`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not reveal file");
      showToast("Opened in Windows File Explorer.", "success");
    } catch (e) {
      showToast(e.message, "error");
    }
  });

  // Reset Archive Data
  if (el.resetArchiveBtn) {
    el.resetArchiveBtn.addEventListener("click", async () => {
      const confirmed = confirm(
        "Are you sure you want to reset all archive database records and cached previews?\n\n" +
        "This will clear all scanned files, drives, bursts, and tags in the studio.\n" +
        "Source files on your drives are NEVER touched or deleted."
      );
      if (!confirmed) return;

      el.resetArchiveBtn.disabled = true;
      el.resetArchiveBtn.textContent = "Resetting...";
      try {
        const res = await fetch("/api/system/reset-archive", { method: "POST" });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Reset failed");
        showToast(data.message || "Archive reset successfully.", "success");
        await fetchHealthAndKPIs();
        await fetchDrivesList();
        if (state.activeTab === "explore") {
          state.explore.page = 1;
          await fetchAssets();
        }
      } catch (e) {
        showToast(`Reset error: ${e}`, "error");
      } finally {
        el.resetArchiveBtn.disabled = false;
        el.resetArchiveBtn.textContent = "🗑️ Reset Archive Data";
      }
    });
  }

  // ==================== SCANNED WORKSPACE FILES ====================
  function escapeHtml(str) {
    if (!str) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#039;");
  }

  async function loadWorkspaceFiles() {
    try {
      const folder = state.selectedPath || (el.manualPathInput ? el.manualPathInput.value.trim() : "");
      const label = el.driveLabelInput ? el.driveLabelInput.value.trim() : "";

      if (!folder && !label) {
        if (el.workspaceFilesPanel) {
          el.workspaceFilesPanel.classList.add("hidden");
        }
        return;
      }

      const params = new URLSearchParams();
      if (label) params.append("drive_label", label);
      if (folder) params.append("folder_path", folder);

      const res = await fetch(`/api/workspace/files?${params.toString()}`);
      if (!res.ok) return;
      const data = await res.json();

      state.activeDriveId = data.drive_id || null;
      state.workspaceFiles = data.files || [];
      renderWorkspaceFilesTable(state.workspaceFiles, data.drive_root || folder);
    } catch (err) {
      console.warn("Could not load workspace files:", err);
    }
  }

  function renderWorkspaceFilesTable(files, folderPath) {
    if (!el.workspaceFilesPanel) return;

    if (!folderPath && (!files || files.length === 0)) {
      el.workspaceFilesPanel.classList.add("hidden");
      return;
    }

    el.workspaceFilesPanel.classList.remove("hidden");

    if (el.scannedFilesCountBadge) {
      el.scannedFilesCountBadge.textContent = `${files.length} file${files.length === 1 ? "" : "s"}`;
    }
    if (el.scannedFilesFolderHint) {
      el.scannedFilesFolderHint.textContent = folderPath ? `📁 ${folderPath}` : "";
    }

    if (!files || files.length === 0) {
      if (el.workspaceFilesTable) el.workspaceFilesTable.classList.add("hidden");
      if (el.workspaceFilesEmptyState) {
        el.workspaceFilesEmptyState.textContent = 'No files found for this folder yet. Click "Start Read-Only Scan" above to discover files.';
        el.workspaceFilesEmptyState.classList.remove("hidden");
      }
      if (el.workspaceFilesTableBody) el.workspaceFilesTableBody.innerHTML = "";
      updateBatchRenameButton();
      return;
    }

    if (el.workspaceFilesTable) el.workspaceFilesTable.classList.remove("hidden");
    if (el.workspaceFilesEmptyState) el.workspaceFilesEmptyState.classList.add("hidden");

    el.workspaceFilesTableBody.innerHTML = "";
    files.forEach((f) => {
      const tr = document.createElement("tr");
      tr.id = `ws-file-row-${f.id}`;
      tr.className = "ws-file-row";

      const isError = f.tag_status === "error";
      const isDuplicate = f.tag_status === "skipped_duplicate";
      const errMsg = f.error_message || "Tagging failed";
      const dupTarget = f.duplicate_of_name
        ? `${f.duplicate_of_label ? f.duplicate_of_label + "/" : ""}${f.duplicate_of_name}`
        : "an earlier scanned file";

      const stemVal = f.suggested_stem || "";
      const extVal = f.ext || "";
      const isEligible = Boolean(f.new_file_name && f.new_file_name !== f.file_name);

      const badgeHtml = isError
        ? `<span class="tag-error-badge" title="${escapeHtml(errMsg)}">⚠ Error</span>`
        : isDuplicate && !f.new_file_name
        ? `<span class="tag-duplicate-badge" title="Duplicate of ${escapeHtml(dupTarget)}">Duplicate</span>`
        : "";

      const newNameDisplay = `
        <div class="new-name-cell-wrap">
          <div class="new-name-editor ${f.is_custom_name ? "is-custom" : ""}">
            <input
              type="text"
              class="new-name-input"
              data-asset-id="${f.id}"
              data-ext="${escapeHtml(extVal)}"
              data-orig-stem="${escapeHtml(stemVal)}"
              value="${escapeHtml(stemVal)}"
              placeholder="Enter new name..."
            />
            <span class="new-name-ext">${escapeHtml(extVal)}</span>
          </div>
          ${badgeHtml}
        </div>
      `;

      const descDisplay = isError
        ? `<span class="tag-error-badge" title="${escapeHtml(errMsg)}">${escapeHtml(errMsg)}</span>`
        : f.description
        ? `<span class="description-text">${escapeHtml(f.description)}</span>`
        : isDuplicate
        ? `<span class="tag-duplicate-badge" title="Duplicate of ${escapeHtml(dupTarget)}">Duplicate of ${escapeHtml(dupTarget)}</span>`
        : `<span class="col-blank-hint">-</span>`;

      tr.innerHTML = `
        <td class="col-select">
          <input
            type="checkbox"
            class="ws-file-check"
            data-asset-id="${f.id}"
            ${isEligible ? "checked" : "disabled"}
          />
        </td>
        <td class="col-file-name" title="${escapeHtml(f.rel_path)}">
          <div class="file-name-cell">
            <span class="file-type-icon">${f.media_type === "video" ? "🎬" : "📷"}</span>
            <span class="file-name-text">${escapeHtml(f.file_name)}</span>
          </div>
        </td>
        <td class="col-size">${escapeHtml(f.file_size_formatted || "-")}</td>
        <td class="col-date">${escapeHtml(f.date_created_formatted || "-")}</td>
        <td class="col-metadata" title="${escapeHtml(f.metadata?.summary || "")}">
          <span class="meta-pill">${escapeHtml(f.metadata?.summary || "-")}</span>
        </td>
        <td class="col-exif" title="${escapeHtml(f.exif?.summary || "")}">
          <span class="exif-text">${escapeHtml(f.exif?.summary || "-")}</span>
        </td>
        <td class="col-new-name" id="ws-new-name-${f.id}">${newNameDisplay}</td>
        <td class="col-description" id="ws-desc-${f.id}">${descDisplay}</td>
        <td class="col-actions">
          <button class="btn-row-retag" data-asset-id="${f.id}" title="Re-tag this file with LFM3 Omni">↻</button>
        </td>
      `;

      const checkEl = tr.querySelector(".ws-file-check");
      if (checkEl) {
        checkEl.addEventListener("change", () => {
          syncSelectAllCheckbox();
          updateBatchRenameButton();
        });
      }

      const nameInput = tr.querySelector(".new-name-input");
      if (nameInput) {
        nameInput.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            nameInput.blur();
          }
        });
        nameInput.addEventListener("blur", () => {
          saveInlineFilename(f, nameInput, tr);
        });
      }

      const retagBtn = tr.querySelector(".btn-row-retag");
      if (retagBtn) {
        retagBtn.addEventListener("click", () => retagSingleAsset(f.id, retagBtn));
      }
      el.workspaceFilesTableBody.appendChild(tr);
    });

    syncSelectAllCheckbox();
    updateBatchRenameButton();
  }

  async function saveInlineFilename(fileObj, inputEl, rowEl) {
    const newVal = inputEl.value.trim();
    const origStem = inputEl.dataset.origStem || "";
    if (newVal === origStem) return;

    try {
      const res = await fetch(`/api/assets/${fileObj.id}/filename`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ new_stem: newVal }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to save filename");

      inputEl.value = data.effective_stem || "";
      inputEl.dataset.origStem = data.effective_stem || "";
      fileObj.suggested_stem = data.effective_stem || "";
      fileObj.new_file_name = data.new_file_name || "";
      fileObj.is_custom_name = Boolean(data.is_custom);

      const editorWrap = inputEl.closest(".new-name-editor");
      if (editorWrap) {
        editorWrap.classList.toggle("is-custom", Boolean(data.is_custom));
      }

      inputEl.classList.add("saved-flash");
      setTimeout(() => inputEl.classList.remove("saved-flash"), 900);

      const checkEl = rowEl.querySelector(".ws-file-check");
      if (checkEl) {
        const eligible = Boolean(fileObj.new_file_name && fileObj.new_file_name !== fileObj.file_name);
        checkEl.disabled = !eligible;
        checkEl.checked = eligible;
      }

      // If grouped, refresh table so RAW+JPG siblings stay synced
      if (fileObj.group_id) {
        await loadWorkspaceFiles();
      } else {
        syncSelectAllCheckbox();
        updateBatchRenameButton();
      }
    } catch (e) {
      showToast(e.message || "Invalid filename", "error");
      inputEl.value = origStem;
    }
  }

  function getSelectedRenameAssetIds() {
    if (!el.workspaceFilesTableBody) return [];
    const checks = el.workspaceFilesTableBody.querySelectorAll(".ws-file-check:checked:not(:disabled)");
    return Array.from(checks).map((c) => parseInt(c.dataset.assetId, 10)).filter((n) => !Number.isNaN(n));
  }

  function syncSelectAllCheckbox() {
    if (!el.selectAllFilesCheck || !el.workspaceFilesTableBody) return;
    const enabled = el.workspaceFilesTableBody.querySelectorAll(".ws-file-check:not(:disabled)");
    const checked = el.workspaceFilesTableBody.querySelectorAll(".ws-file-check:checked:not(:disabled)");
    if (enabled.length === 0) {
      el.selectAllFilesCheck.checked = false;
      el.selectAllFilesCheck.disabled = true;
    } else {
      el.selectAllFilesCheck.disabled = false;
      el.selectAllFilesCheck.checked = checked.length === enabled.length;
    }
  }

  function updateBatchRenameButton() {
    if (!el.batchRenameBtn) return;
    const ids = getSelectedRenameAssetIds();
    el.batchRenameBtn.disabled = ids.length === 0 || !state.activeDriveId;
    el.batchRenameBtn.textContent = ids.length > 0 ? `Batch Rename (${ids.length})` : "Batch Rename";
  }

  if (el.selectAllFilesCheck) {
    el.selectAllFilesCheck.addEventListener("change", () => {
      if (!el.workspaceFilesTableBody) return;
      const checked = el.selectAllFilesCheck.checked;
      el.workspaceFilesTableBody.querySelectorAll(".ws-file-check:not(:disabled)").forEach((c) => {
        c.checked = checked;
      });
      updateBatchRenameButton();
    });
  }

  function closeBatchRenameModal() {
    if (el.batchRenameModal) el.batchRenameModal.classList.add("hidden");
  }

  if (el.closeBatchRenameModalBtn) el.closeBatchRenameModalBtn.addEventListener("click", closeBatchRenameModal);
  if (el.cancelBatchRenameBtn) el.cancelBatchRenameBtn.addEventListener("click", closeBatchRenameModal);
  if (el.batchRenameModal) {
    el.batchRenameModal.addEventListener("click", (e) => {
      if (e.target === el.batchRenameModal) closeBatchRenameModal();
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && el.batchRenameModal && !el.batchRenameModal.classList.contains("hidden")) {
      closeBatchRenameModal();
    }
  });

  if (el.batchRenameBtn) {
    el.batchRenameBtn.addEventListener("click", async () => {
      const ids = getSelectedRenameAssetIds();
      if (!state.activeDriveId || ids.length === 0) return;

      el.batchRenameBtn.disabled = true;
      try {
        const res = await fetch("/api/workspace/batch-rename/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ drive_id: state.activeDriveId, asset_ids: ids }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Preview failed");

        if (!data.operations || data.operations.length === 0) {
          showToast("No files need renaming (all selected files already match target names).", "info");
          return;
        }

        if (el.batchRenameSummary) {
          const colText = data.collisions_resolved
            ? ` • ${data.collisions_resolved} collision${data.collisions_resolved === 1 ? "" : "s"} auto-numbered`
            : "";
          el.batchRenameSummary.textContent = `${data.total_assets} file${data.total_assets === 1 ? "" : "s"} across ${data.total_groups} group${data.total_groups === 1 ? "" : "s"}${colText}`;
        }

        if (el.batchRenameDiffBody) {
          el.batchRenameDiffBody.innerHTML = data.operations
            .map((op) => {
              const colBadge = op.collision_resolved ? `<span class="collision-pill">auto-numbered</span>` : "";
              return `
                <tr>
                  <td class="text-muted">${escapeHtml(op.old_name)}</td>
                  <td class="diff-arrow">→</td>
                  <td><span class="new-filename-badge">${escapeHtml(op.new_name)}</span> ${colBadge}</td>
                </tr>
              `;
            })
            .join("");
        }

        if (el.confirmBatchRenameBtn) {
          el.confirmBatchRenameBtn.dataset.assetIds = JSON.stringify(ids);
        }
        if (el.batchRenameModal) el.batchRenameModal.classList.remove("hidden");
      } catch (e) {
        showToast(e.message || "Batch rename preview failed", "error");
      } finally {
        updateBatchRenameButton();
      }
    });
  }

  if (el.confirmBatchRenameBtn) {
    el.confirmBatchRenameBtn.addEventListener("click", async () => {
      if (!state.activeDriveId) return;
      let ids = [];
      try {
        ids = JSON.parse(el.confirmBatchRenameBtn.dataset.assetIds || "[]");
      } catch (_) {
        ids = getSelectedRenameAssetIds();
      }

      el.confirmBatchRenameBtn.disabled = true;
      el.confirmBatchRenameBtn.textContent = "Renaming...";
      try {
        const res = await fetch("/api/workspace/batch-rename/execute", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ drive_id: state.activeDriveId, asset_ids: ids }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Batch rename failed");

        closeBatchRenameModal();
        if (data.success_count > 0) {
          state.lastRenameRunId = data.run_id;
          if (el.undoRenameBtn) el.undoRenameBtn.classList.remove("hidden");
        }
        showToast(
          `Renamed ${data.success_count} file${data.success_count === 1 ? "" : "s"}${data.failed_count ? ` (${data.failed_count} failed)` : ""}.`,
          data.failed_count ? "info" : "success"
        );
        await loadWorkspaceFiles();
        fetchHealthAndKPIs();
      } catch (e) {
        showToast(e.message || "Batch rename failed", "error");
      } finally {
        el.confirmBatchRenameBtn.disabled = false;
        el.confirmBatchRenameBtn.textContent = "Confirm & Rename";
      }
    });
  }

  if (el.undoRenameBtn) {
    el.undoRenameBtn.addEventListener("click", async () => {
      if (!state.lastRenameRunId) return;
      if (!confirm("Undo the last batch rename and restore original filenames?")) return;

      el.undoRenameBtn.disabled = true;
      try {
        const res = await fetch("/api/organize/rollback", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ run_id: state.lastRenameRunId }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Undo failed");

        showToast(`Restored ${data.restored_count} original filename${data.restored_count === 1 ? "" : "s"}.`, "success");
        state.lastRenameRunId = null;
        el.undoRenameBtn.classList.add("hidden");
        await loadWorkspaceFiles();
        fetchHealthAndKPIs();
      } catch (e) {
        showToast(e.message || "Undo failed", "error");
      } finally {
        el.undoRenameBtn.disabled = false;
      }
    });
  }

  async function retagSingleAsset(assetId, btnEl) {
    if (!state.engineStatus.reachable) {
      showToast("LFM3 Omni Engine is stopped. Start it before re-tagging.", "error");
      return;
    }
    const origText = btnEl.textContent;
    btnEl.disabled = true;
    btnEl.textContent = "…";
    try {
      const res = await fetch(`/api/assets/${assetId}/retag`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ include_audio: el.includeAudioCheck ? el.includeAudioCheck.checked : true }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Re-tag failed");
      showToast(`Re-tagged: ${data.new_file_name || data.species_common || "done"}`, "success");
      await loadWorkspaceFiles();
      fetchHealthAndKPIs();
    } catch (e) {
      showToast(e.message || "Re-tag failed", "error");
    } finally {
      btnEl.disabled = false;
      btnEl.textContent = origText;
    }
  }

  if (el.refreshScannedFilesBtn) {
    el.refreshScannedFilesBtn.addEventListener("click", () => {
      loadWorkspaceFiles();
    });
  }

  // ==================== PHASE 3: BULK NAMING TOOLS & ORGANIZE TAB ====================
  if (el.toggleNamingToolsBtn && el.namingToolsBar) {
    el.toggleNamingToolsBtn.addEventListener("click", () => {
      el.namingToolsBar.classList.toggle("hidden");
    });
  }

  document.querySelectorAll(".naming-preset-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      if (el.bulkTemplateInput) el.bulkTemplateInput.value = pill.dataset.template || "";
    });
  });

  async function runBulkName(payload, emptyMsg) {
    const ids = getSelectedRenameAssetIds();
    if (!state.activeDriveId || ids.length === 0) {
      showToast(emptyMsg || "Select at least one file first.", "info");
      return;
    }
    try {
      const res = await fetch("/api/workspace/bulk-name", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ drive_id: state.activeDriveId, asset_ids: ids, ...payload }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Bulk rename update failed");
      showToast(`Updated ${data.updated_count} group${data.updated_count === 1 ? "" : "s"}${data.skipped_count ? ` (${data.skipped_count} skipped)` : ""}.`, "success");
      await loadWorkspaceFiles();
    } catch (e) {
      showToast(e.message || "Bulk naming failed", "error");
    }
  }

  if (el.applyBulkTemplateBtn) {
    el.applyBulkTemplateBtn.addEventListener("click", () => {
      const tpl = el.bulkTemplateInput ? el.bulkTemplateInput.value.trim() : "";
      if (!tpl) {
        showToast("Enter or pick a template first.", "info");
        return;
      }
      runBulkName({ mode: "template", template: tpl });
    });
  }

  if (el.applyBulkFindReplaceBtn) {
    el.applyBulkFindReplaceBtn.addEventListener("click", () => {
      const findText = el.bulkFindInput ? el.bulkFindInput.value : "";
      const replaceText = el.bulkReplaceInput ? el.bulkReplaceInput.value : "";
      if (!findText) {
        showToast("Enter text to find.", "info");
        return;
      }
      runBulkName({ mode: "find_replace", find_text: findText, replace_text: replaceText });
    });
  }

  if (el.applyBulkAffixBtn) {
    el.applyBulkAffixBtn.addEventListener("click", () => {
      const prefix = el.bulkPrefixInput ? el.bulkPrefixInput.value : "";
      const suffix = el.bulkSuffixInput ? el.bulkSuffixInput.value : "";
      if (!prefix && !suffix) {
        showToast("Enter a prefix or suffix.", "info");
        return;
      }
      runBulkName({ mode: "affix", prefix, suffix });
    });
  }

  if (el.resetBulkNamesBtn) {
    el.resetBulkNamesBtn.addEventListener("click", () => {
      runBulkName({ mode: "reset" });
    });
  }

  // Organize Tab
  async function loadOrganizeDrives() {
    if (!el.orgDriveSelect) return;
    try {
      const res = await fetch("/api/drives");
      if (!res.ok) return;
      const data = await res.json();
      const prev = el.orgDriveSelect.value;
      el.orgDriveSelect.innerHTML = '<option value="">Select a scanned drive...</option>';
      (data.drives || []).forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.id;
        opt.textContent = `${d.label} (${d.total_assets} files) — ${d.mount_point_last || ""}`;
        el.orgDriveSelect.appendChild(opt);
      });
      if (prev) el.orgDriveSelect.value = prev;
      else if (state.activeDriveId) el.orgDriveSelect.value = String(state.activeDriveId);
    } catch (e) {
      console.warn("Could not load drives for organize tab:", e);
    }
  }

  if (el.orgBrowseTargetBtn) {
    el.orgBrowseTargetBtn.addEventListener("click", () => {
      state.folderBrowser.target = "organize";
      openFolderBrowserModal(el.orgTargetRootInput ? el.orgTargetRootInput.value.trim() : "");
    });
  }

  document.querySelectorAll(".org-pattern-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      if (el.orgPatternInput) el.orgPatternInput.value = pill.dataset.pattern || "";
    });
  });

  function getOrganizeRequestPayload() {
    const driveId = el.orgDriveSelect ? parseInt(el.orgDriveSelect.value, 10) : NaN;
    const targetRoot = el.orgTargetRootInput ? el.orgTargetRootInput.value.trim() : "";
    const minScoreRaw = el.orgMinScoreSelect ? el.orgMinScoreSelect.value : "";
    return {
      drive_id: Number.isNaN(driveId) ? null : driveId,
      target_root: targetRoot,
      mode: el.orgModeSelect ? el.orgModeSelect.value : "copy",
      pattern: el.orgPatternInput ? el.orgPatternInput.value.trim() || null : null,
      only_tagged: el.orgOnlyTaggedCheck ? el.orgOnlyTaggedCheck.checked : true,
      min_score: minScoreRaw ? parseFloat(minScoreRaw) : null,
      category_filter: el.orgCategorySelect && el.orgCategorySelect.value ? el.orgCategorySelect.value : null,
    };
  }

  if (el.orgPreviewBtn) {
    el.orgPreviewBtn.addEventListener("click", async () => {
      const payload = getOrganizeRequestPayload();
      if (!payload.drive_id) {
        showToast("Select a source drive first.", "info");
        return;
      }
      if (!payload.target_root) {
        showToast("Enter or browse a target root folder.", "info");
        return;
      }
      el.orgPreviewBtn.disabled = true;
      el.orgPreviewBtn.textContent = "Planning...";
      try {
        const res = await fetch("/api/organize/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Preview failed");

        if (el.orgPreviewBox) el.orgPreviewBox.classList.remove("hidden");
        if (el.orgPreviewKpis) {
          el.orgPreviewKpis.innerHTML = `
            <span class="meta-pill">Assets: <strong>${data.total_assets}</strong></span>
            <span class="meta-pill">Groups: <strong>${data.total_groups}</strong></span>
            <span class="meta-pill">Collisions Resolved: <strong>${data.collisions_resolved}</strong></span>
            <span class="meta-pill">Skipped: <strong>${data.skipped_count}</strong></span>
          `;
        }
        if (el.orgPreviewTableBody) {
          const ops = data.sample_operations || [];
          if (ops.length === 0) {
            el.orgPreviewTableBody.innerHTML = '<tr><td colspan="3" class="text-muted">No matching assets to organize.</td></tr>';
          } else {
            el.orgPreviewTableBody.innerHTML = ops
              .map((op) => {
                const colBadge = op.collision_resolved ? '<span class="collision-pill">_01</span>' : "";
                return `
                  <tr>
                    <td class="text-muted text-xs">${escapeHtml(op.old_path)}</td>
                    <td class="diff-arrow">→</td>
                    <td class="text-xs"><span class="new-filename-badge">${escapeHtml(op.new_path)}</span> ${colBadge}</td>
                  </tr>
                `;
              })
              .join("");
          }
        }
        if (el.orgExecuteBtn) el.orgExecuteBtn.disabled = data.total_assets === 0;
      } catch (e) {
        showToast(e.message || "Organization preview failed", "error");
      } finally {
        el.orgPreviewBtn.disabled = false;
        el.orgPreviewBtn.textContent = "Preview Plan (Dry Run)";
      }
    });
  }

  if (el.orgExecuteBtn) {
    el.orgExecuteBtn.addEventListener("click", async () => {
      const payload = getOrganizeRequestPayload();
      if (!payload.drive_id || !payload.target_root) return;
      if (!confirm(`Execute ${payload.mode.toUpperCase()} organization to:\n${payload.target_root}?`)) return;

      el.orgExecuteBtn.disabled = true;
      el.orgExecuteBtn.textContent = "Executing...";
      try {
        const res = await fetch("/api/organize/execute", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Execution failed");

        showToast(
          `Organization complete: ${data.success_count} succeeded${data.failed_count ? `, ${data.failed_count} failed` : ""}.`,
          data.failed_count ? "info" : "success"
        );
        await loadOrganizeHistory();
        fetchHealthAndKPIs();
      } catch (e) {
        showToast(e.message || "Execution failed", "error");
      } finally {
        el.orgExecuteBtn.textContent = "Execute Plan";
      }
    });
  }

  async function loadOrganizeHistory() {
    if (!el.orgHistoryTableBody) return;
    try {
      const res = await fetch("/api/organize/history");
      if (!res.ok) return;
      const data = await res.json();
      const runs = data.runs || [];
      if (runs.length === 0) {
        el.orgHistoryTableBody.innerHTML = '<tr><td colspan="6" class="text-muted">No rename or relocation runs recorded yet.</td></tr>';
        return;
      }
      el.orgHistoryTableBody.innerHTML = "";
      runs.forEach((r) => {
        const tr = document.createElement("tr");
        const canRollback = (r.success_count || 0) > 0;
        tr.innerHTML = `
          <td class="text-xs"><code>${escapeHtml(r.run_id)}</code></td>
          <td><span class="meta-pill">${escapeHtml(r.mode || "move")}</span></td>
          <td class="text-xs text-muted">${escapeHtml((r.completed_at || r.started_at || "").slice(0, 19).replace("T", " "))}</td>
          <td class="text-xs">${r.success_count || 0} / ${r.total_operations || 0}</td>
          <td class="text-xs">${r.rolled_back_count || 0}</td>
          <td>
            ${canRollback ? `<button class="btn btn-xs btn-outline org-rollback-btn" data-run-id="${escapeHtml(r.run_id)}">↩ Rollback</button>` : '<span class="text-muted text-xs">Rolled back</span>'}
          </td>
        `;
        const rbBtn = tr.querySelector(".org-rollback-btn");
        if (rbBtn) {
          rbBtn.addEventListener("click", async () => {
            if (!confirm(`Rollback run ${r.run_id}?`)) return;
            rbBtn.disabled = true;
            try {
              const rbRes = await fetch("/api/organize/rollback", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ run_id: r.run_id }),
              });
              const rbData = await rbRes.json();
              if (!rbRes.ok) throw new Error(rbData.detail || "Rollback failed");
              showToast(`Rolled back ${rbData.restored_count} file${rbData.restored_count === 1 ? "" : "s"}.`, "success");
              await loadOrganizeHistory();
              loadWorkspaceFiles();
              fetchHealthAndKPIs();
            } catch (err) {
              showToast(err.message || "Rollback failed", "error");
              rbBtn.disabled = false;
            }
          });
        }
        el.orgHistoryTableBody.appendChild(tr);
      });
    } catch (e) {
      console.warn("Could not load organize history:", e);
    }
  }

  if (el.refreshOrgHistoryBtn) {
    el.refreshOrgHistoryBtn.addEventListener("click", loadOrganizeHistory);
  }

  // ==================== PHASE 4: EXPORTS & SAFE QUARANTINE ====================
  if (el.exportHighlightsCsvBtn) {
    el.exportHighlightsCsvBtn.addEventListener("click", () => {
      const params = new URLSearchParams();
      if (state.explore.driveLabel) params.append("drive_label", state.explore.driveLabel);
      window.location.href = `/api/export/highlights.csv?${params.toString()}`;
    });
  }

  if (el.writeXmpSidecarsBtn) {
    el.writeXmpSidecarsBtn.addEventListener("click", async () => {
      let targetDriveId = state.activeDriveId;
      if (!targetDriveId && el.orgDriveSelect && el.orgDriveSelect.value) {
        targetDriveId = parseInt(el.orgDriveSelect.value, 10);
      }
      if (!targetDriveId) {
        try {
          const dr = await fetch("/api/drives").then((r) => r.json());
          const drives = dr.drives || [];
          const matched = state.explore.driveLabel
            ? drives.find((d) => d.label === state.explore.driveLabel)
            : drives[0];
          if (matched) targetDriveId = matched.id;
        } catch (_) {}
      }
      if (!targetDriveId) {
        showToast("Select or scan a drive first before writing XMP sidecars.", "info");
        return;
      }
      if (!confirm("Write non-destructive .xmp sidecar files next to tagged photos/RAWs on this drive?")) return;

      el.writeXmpSidecarsBtn.disabled = true;
      try {
        const res = await fetch("/api/export/xmp", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ drive_id: targetDriveId, only_tagged: true }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "XMP export failed");
        showToast(`Wrote ${data.written} XMP sidecar${data.written === 1 ? "" : "s"}${data.skipped ? ` (${data.skipped} skipped)` : ""}.`, "success");
      } catch (e) {
        showToast(e.message || "XMP export failed", "error");
      } finally {
        el.writeXmpSidecarsBtn.disabled = false;
      }
    });
  }

  function formatBytesShort(bytes) {
    const b = Number(bytes || 0);
    if (b >= 1024 * 1024 * 1024) return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
    if (b >= 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${b} B`;
  }

  async function loadCleanupCandidates() {
    const driveId = el.orgDriveSelect ? parseInt(el.orgDriveSelect.value, 10) : NaN;
    if (Number.isNaN(driveId)) {
      if (el.cleanupDuplicatesSummary) el.cleanupDuplicatesSummary.textContent = "Select a drive above to inspect duplicates.";
      if (el.cleanupNonHeroesSummary) el.cleanupNonHeroesSummary.textContent = "Select a drive above to inspect burst non-heroes.";
      if (el.cleanupDuplicatesBtn) el.cleanupDuplicatesBtn.disabled = true;
      if (el.cleanupNonHeroesBtn) el.cleanupNonHeroesBtn.disabled = true;
      return;
    }
    try {
      const res = await fetch(`/api/cleanup/candidates?drive_id=${driveId}`);
      if (!res.ok) return;
      const data = await res.json();
      const dups = data.duplicates || [];
      const nh = data.burst_non_heroes || [];

      if (el.cleanupDuplicatesSummary) {
        el.cleanupDuplicatesSummary.textContent = `${dups.length} exact duplicate${dups.length === 1 ? "" : "s"} (${formatBytesShort(data.duplicate_bytes)} reclaimable)`;
      }
      if (el.cleanupNonHeroesSummary) {
        el.cleanupNonHeroesSummary.textContent = `${nh.length} burst non-hero${nh.length === 1 ? "" : "es"} (${formatBytesShort(data.non_hero_bytes)} reclaimable)`;
      }
      if (el.cleanupDuplicatesBtn) el.cleanupDuplicatesBtn.disabled = dups.length === 0;
      if (el.cleanupNonHeroesBtn) el.cleanupNonHeroesBtn.disabled = nh.length === 0;
    } catch (e) {
      console.warn("Could not load cleanup candidates:", e);
    }
  }

  async function runQuarantine(targetType) {
    const driveId = el.orgDriveSelect ? parseInt(el.orgDriveSelect.value, 10) : NaN;
    if (Number.isNaN(driveId)) return;
    try {
      const prevRes = await fetch("/api/cleanup/quarantine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ drive_id: driveId, target_type: targetType, dry_run: true }),
      });
      const prev = await prevRes.json();
      if (!prevRes.ok) throw new Error(prev.detail || "Quarantine preview failed");
      if (!prev.total_assets) {
        showToast("No eligible files to quarantine.", "info");
        return;
      }
      if (!confirm(`Move ${prev.total_assets} file${prev.total_assets === 1 ? "" : "s"} into _Foldy_Quarantine/${targetType}/?\n\nYou can undo this anytime from Rename & Relocation History.`)) {
        return;
      }
      const execRes = await fetch("/api/cleanup/quarantine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ drive_id: driveId, target_type: targetType, dry_run: false }),
      });
      const execData = await execRes.json();
      if (!execRes.ok) throw new Error(execData.detail || "Quarantine failed");

      showToast(`Quarantined ${execData.success_count} file${execData.success_count === 1 ? "" : "s"} to _Foldy_Quarantine/.`, "success");
      await loadCleanupCandidates();
      await loadOrganizeHistory();
      loadWorkspaceFiles();
      fetchHealthAndKPIs();
    } catch (e) {
      showToast(e.message || "Quarantine failed", "error");
    }
  }

  if (el.orgDriveSelect) {
    el.orgDriveSelect.addEventListener("change", loadCleanupCandidates);
  }
  if (el.refreshCleanupBtn) {
    el.refreshCleanupBtn.addEventListener("click", loadCleanupCandidates);
  }
  if (el.cleanupDuplicatesBtn) {
    el.cleanupDuplicatesBtn.addEventListener("click", () => runQuarantine("duplicates"));
  }
  if (el.cleanupNonHeroesBtn) {
    el.cleanupNonHeroesBtn.addEventListener("click", () => runQuarantine("burst_non_heroes"));
  }

  // ==================== INITIALIZATION ====================
  async function syncCurrentJob() {
    try {
      const res = await fetch("/api/jobs/current");
      if (!res.ok) return;
      const data = await res.json();
      if (data.job) {
        renderJobProgress(data.job);
      }
    } catch (e) {
      // Non-fatal
    }
  }

  function scheduleEnginePoll() {
    setTimeout(async () => {
      await fetchEngineStatus();
      scheduleEnginePoll();
    }, 6000);
  }

  async function init() {
    initSSE();
    await Promise.all([
      fetchEngineStatus(),
      fetchHealthAndKPIs(),
      fetchDrivesList(),
      loadAvailableDrives(),
      syncCurrentJob(),
    ]);
    scheduleEnginePoll();
  }

  init();
})();
