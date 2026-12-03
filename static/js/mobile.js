(function () {
  "use strict";

  var boot = window.CITY_COMPUTER_BOOT || {};
  var DEVICE_KEY = "cc_device_id";
  var ACTIVE_JOB_KEY = "cc_active_job_uuid";
  var ACTIVE_TOKEN_KEY = "cc_active_token_display";
  var PHOTO_COPY_PRICES = { 2: 30, 4: 40 };

  function getDeviceId() {
    try {
      var existing = localStorage.getItem(DEVICE_KEY);
      if (existing) return existing;
      var generated = "dev_" + Math.random().toString(36).slice(2) + Date.now().toString(36);
      localStorage.setItem(DEVICE_KEY, generated);
      return generated;
    } catch (e) {
      return "dev_fallback";
    }
  }

  var deviceId = getDeviceId();

  var state = {
    step: 1,
    colorRate: Number(boot.colorRate || 5),
    bwRate: Number(boot.bwRate || 2),
    cooldownRemaining: 0,
    uploadToken: null,
    filename: "",
    fileSizeBytes: 0,
    fileType: "",
    uploadKind: "document",
    photoKind: "passport",
    photoCopies: 2,
    totalPages: 1,
    pageRangeStr: "ALL",
    pageRangeSkipped: true,
    selectedPagesCount: 1,
    colorMode: "bw",
    printSide: "single",
    copies: 1,
    isUploading: false,
    isSubmitting: false,
    activeJobUuid: boot.initialTicketUuid || "",
    statusPollTimer: null,
    cooldownTimer: null,
    cooldownPollTimer: null,
    fileCount: 1
  };

  // DOM helpers
  function $(id) { return document.getElementById(id); }

  function formatBytes(bytes) {
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(2) + " MB";
    return (bytes / (1024 * 1024 * 1024)).toFixed(2) + " GB";
  }

  function formatMoney(val) {
    var num = Number(val || 0);
    return (Number.isInteger(num) ? String(num) : num.toFixed(2)) + " BDT";
  }

  function formatMMSS(sec) {
    var s = Math.max(0, Math.floor(sec));
    var m = Math.floor(s / 60);
    var r = s % 60;
    return (m < 10 ? "0" : "") + m + ":" + (r < 10 ? "0" : "") + r;
  }

  function parsePageRangeClient(raw, totalPages) {
    var str = (raw || "").trim();
    if (!str || str.toUpperCase() === "ALL") {
      return { valid: true, count: totalPages, normalized: "ALL", skipped: true };
    }
    var set = {};
    var parts = str.split(",");
    for (var i = 0; i < parts.length; i++) {
      var part = parts[i].trim();
      if (!part) {
        return { valid: false, error: "Empty entry near comma." };
      }
      if (part.indexOf("-") !== -1) {
        var bounds = part.split("-");
        if (bounds.length !== 2 || !/^\d+$/.test(bounds[0].trim()) || !/^\d+$/.test(bounds[1].trim())) {
          return { valid: false, error: "Invalid range '" + part + "'. Example: 1-5" };
        }
        var a = parseInt(bounds[0].trim(), 10);
        var b = parseInt(bounds[1].trim(), 10);
        if (a < 1 || b > totalPages) {
          return { valid: false, error: "Range '" + part + "' is out of bounds (1-" + totalPages + ")." };
        }
        if (a > b) {
          return { valid: false, error: "Start page (" + a + ") cannot exceed end page (" + b + ")." };
        }
        for (var p = a; p <= b; p++) set[p] = true;
      } else {
        if (!/^\d+$/.test(part)) {
          return { valid: false, error: "Invalid page '" + part + "'." };
        }
        var n = parseInt(part, 10);
        if (n < 1 || n > totalPages) {
          return { valid: false, error: "Page " + n + " is out of bounds (1-" + totalPages + ")." };
        }
        set[n] = true;
      }
    }
    var count = Object.keys(set).length;
    if (count < 1) {
      return { valid: false, error: "Select at least 1 page." };
    }
    return { valid: true, count: count, normalized: str, skipped: false };
  }

  function computeSheetsAndCost() {
    var pages = Math.max(1, state.selectedPagesCount);
    var copies = Math.max(1, state.copies);
    var sheetsPerCopy = state.printSide === "double" ? Math.ceil(pages / 2) : pages;
    var totalSheets = sheetsPerCopy * copies;
    var rate = state.colorMode === "color" ? state.colorRate : state.bwRate;
    var totalCost = Math.round(totalSheets * rate * 100) / 100;
    return {
      sheetsPerCopy: sheetsPerCopy,
      totalSheets: totalSheets,
      rate: rate,
      totalCost: totalCost
    };
  }

  // Cooldown countdown management
  function startCooldownCountdown(seconds) {
    state.cooldownRemaining = Math.max(0, Math.ceil(seconds || 0));
    if (state.cooldownTimer) {
      clearInterval(state.cooldownTimer);
      state.cooldownTimer = null;
    }
    renderCooldownUI();
    if (state.cooldownRemaining <= 0) return;

    state.cooldownTimer = setInterval(function () {
      state.cooldownRemaining = Math.max(0, state.cooldownRemaining - 1);
      renderCooldownUI();
      if (state.cooldownRemaining <= 0) {
        clearInterval(state.cooldownTimer);
        state.cooldownTimer = null;
      }
    }, 1000);
    if (!state.cooldownPollTimer) {
      state.cooldownPollTimer = setInterval(function () {
        if (state.cooldownRemaining > 0) refreshCooldownFromServer();
        else {
          clearInterval(state.cooldownPollTimer);
          state.cooldownPollTimer = null;
        }
      }, 4000);
    }
  }

  function renderCooldownUI() {
    var active = state.cooldownRemaining > 0;
    var formatted = formatMMSS(state.cooldownRemaining);

    $("global-cooldown-banner").hidden = !active;
    $("global-cooldown-timer").textContent = formatted;

    $("submit-cooldown-box").hidden = !active;
    $("submit-cooldown-timer").textContent = formatted;

    var submitBtn = $("btn-submit-job");
    if (submitBtn) {
      submitBtn.disabled = active || state.isSubmitting;
    }
  }

  // Wizard Step Navigation
  function showStep(stepNum) {
    state.step = stepNum;
    for (var i = 1; i <= 6; i++) {
      $("step-" + i).hidden = i !== stepNum;
    }
    $("step-label").textContent = state.uploadKind === "photo" && stepNum === 5
      ? "Picture request · Copies"
      : (state.uploadKind === "photo" && stepNum === 6
        ? "Picture request · Review"
        : "Step " + stepNum + " of 6");
    $("progress-fill").style.width = ((stepNum / 6) * 100).toFixed(1) + "%";

    if (stepNum === 2) {
      $("step2-total-pages").textContent = String(state.totalPages);
      updatePageRangePreview();
    } else if (stepNum === 3) {
      updateRatesUI();
    } else if (stepNum === 4) {
      updateSidePreviews();
    } else if (stepNum === 5) {
      updateCopyOptions();
    } else if (stepNum === 6) {
      renderSummary();
      refreshCooldownFromServer();
    }
    window.scrollTo(0, 0);
  }

  function updateRatesUI() {
    var bwShort = Number.isInteger(state.bwRate) ? state.bwRate : state.bwRate.toFixed(2);
    var colShort = Number.isInteger(state.colorRate) ? state.colorRate : state.colorRate.toFixed(2);
    $("rate-pill").textContent = "B&W " + bwShort + "৳ · Color " + colShort + "৳";
    $("bw-rate-sub").textContent = bwShort + " BDT per paper sheet";
    $("color-rate-sub").textContent = colShort + " BDT per paper sheet";
  }

  function updatePageRangePreview() {
    var inputVal = $("page-range-input").value;
    var parsed = parsePageRangeClient(inputVal, state.totalPages);
    var hintEl = $("page-range-preview");
    var errEl = $("step2-error");

    if (!inputVal.trim()) {
      errEl.hidden = true;
      hintEl.textContent = "Leave empty or click Skip to print all " + state.totalPages + " page" + (state.totalPages === 1 ? "" : "s") + ".";
      return;
    }
    if (parsed.valid) {
      errEl.hidden = true;
      hintEl.textContent = "Selected: " + parsed.count + " page" + (parsed.count === 1 ? "" : "s") + " out of " + state.totalPages + ".";
    } else {
      hintEl.textContent = "";
      errEl.textContent = parsed.error;
      errEl.hidden = false;
    }
  }

  function updateSidePreviews() {
    var pages = Math.max(1, state.selectedPagesCount);
    var singleSheets = pages;
    var doubleSheets = Math.ceil(pages / 2);
    $("single-sheets-sub").textContent =
      singleSheets + " paper sheet" + (singleSheets === 1 ? "" : "s") + " per copy";
    $("double-sheets-sub").textContent =
      doubleSheets + " paper sheet" + (doubleSheets === 1 ? "" : "s") + " per copy (saves paper)";
  }

  function updateCopiesNote() {
    var calc = computeSheetsAndCost();
    $("copies-sheets-note").textContent =
      state.copies + " cop" + (state.copies === 1 ? "y" : "ies") +
      " = " + calc.totalSheets + " physical sheet" + (calc.totalSheets === 1 ? "" : "s") +
      " (" + formatMoney(calc.totalCost) + ")";
  }

  function updateCopyOptions() {
    var isPhoto = state.uploadKind === "photo";
    $("step5-title").textContent = isPhoto ? "Photo Print Copies" : "Number of Copies";
    $("step5-desc").textContent = isPhoto
      ? "Choose how many photo prints you need."
      : "How many copies do you need?";
    $("document-copy-options").hidden = isPhoto;
    $("photo-copy-options").hidden = !isPhoto;
    if (isPhoto) {
      Array.prototype.forEach.call(
        $("photo-copy-options").querySelectorAll("[data-photo-copies]"),
        function (button) {
          button.classList.toggle("selected", Number(button.dataset.photoCopies) === state.photoCopies);
        }
      );
      $("photo-copies-note").textContent =
        state.photoCopies + " copies · " + formatMoney(PHOTO_COPY_PRICES[state.photoCopies]);
    } else {
      updateCopiesNote();
    }
  }

  function renderSummary() {
    var isPhoto = state.uploadKind === "photo";
    $("document-summary").hidden = isPhoto;
    $("photo-summary").hidden = !isPhoto;
    $("document-submit-notice").hidden = isPhoto;
    $("photo-submit-notice").hidden = !isPhoto;
    $("btn-submit-job").textContent = isPhoto ? "Send Picture Request" : "Send Print Request";
    if (isPhoto) {
      var photoLabels = {
        passport: "Passport Size",
        stamp: "Stamp Size",
        ask_admin: "Other / Tell the Admin"
      };
      $("sum-photo-kind").textContent = photoLabels[state.photoKind] || "Tell the Admin";
      $("sum-photo-filename").textContent = state.filename;
      $("sum-photo-copies").textContent = state.photoCopies + " copies";
      $("sum-photo-total").textContent = formatMoney(PHOTO_COPY_PRICES[state.photoCopies]);
      renderCooldownUI();
      return;
    }

    var calc = computeSheetsAndCost();
    $("sum-filename").textContent = state.filename;
    if (state.pageRangeSkipped) {
      $("sum-pages").textContent = "All " + state.totalPages + " page" + (state.totalPages === 1 ? "" : "s") + " (Skipped)";
    } else {
      $("sum-pages").textContent = state.pageRangeStr + " (" + state.selectedPagesCount + " pages)";
    }
    $("sum-sheets").textContent =
      calc.sheetsPerCopy + " / copy × " + state.copies + " = " + calc.totalSheets + " sheet" + (calc.totalSheets === 1 ? "" : "s");
    $("sum-color").textContent = state.colorMode === "color" ? "Color" : "Black & White";
    $("sum-side").textContent = state.printSide === "double" ? "Double-Sided (দুই পিঠ)" : "Single-Sided (এক পিঠ)";
    $("sum-copies").textContent = String(state.copies);
    $("sum-total").textContent = formatMoney(calc.totalCost);
    renderCooldownUI();
  }

  // Step 1: File Upload via XHR (progress bar + no size limit)
  function handleFilesSelected(files) {
    if (!files || !files.length) return;
    $("step1-error").hidden = true;
    $("upload-file-info").hidden = true;
    $("btn-step1-next").disabled = true;
    state.isUploading = true;
    state.fileCount = files.length;

    $("upload-progress-wrap").hidden = false;
    $("upload-progress-fill").style.width = "0%";
    $("upload-progress-text").textContent = "Uploading... 0%";
    $("upload-main-text").textContent = files.length === 1
      ? files[0].name
      : files.length + " files selected";

    var formData = new FormData();
    formData.append("upload_kind", state.uploadKind);
    if (state.uploadKind === "photo") formData.append("photo_kind", state.photoKind);
    for (var i = 0; i < files.length; i++) {
      formData.append("files", files[i], files[i].name);
    }
    if (state.uploadToken) {
      formData.append("previous_upload_token", state.uploadToken);
    }

    var xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/customer/upload", true);
    xhr.setRequestHeader("X-Device-Id", deviceId);

    xhr.upload.onprogress = function (ev) {
      if (ev.lengthComputable && ev.total > 0) {
        var pct = Math.round((ev.loaded / ev.total) * 100);
        $("upload-progress-fill").style.width = pct + "%";
        $("upload-progress-text").textContent =
          pct < 100 ? ("Uploading... " + pct + "%") : "Counting pages...";
      }
    };

    xhr.onload = function () {
      state.isUploading = false;
      $("upload-progress-wrap").hidden = true;
      var resp = null;
      try {
        resp = JSON.parse(xhr.responseText);
      } catch (e) {
        resp = null;
      }

      if (xhr.status >= 200 && xhr.status < 300 && resp && resp.upload_token) {
        state.uploadToken = resp.upload_token;
        state.filename = resp.original_filename;
        state.fileSizeBytes = resp.file_size_bytes;
        state.fileType = resp.file_type;
        state.uploadKind = resp.upload_kind || state.uploadKind;
        state.photoKind = resp.photo_kind || state.photoKind;
        state.totalPages = resp.total_pages;
        state.selectedPagesCount = resp.total_pages;
        state.pageRangeStr = "ALL";
        state.pageRangeSkipped = true;
        $("page-range-input").value = "";

        $("upload-box").classList.add("has-file");
        $("info-filename").textContent = resp.original_filename;
        $("info-filesize").textContent = formatBytes(resp.file_size_bytes) +
          (resp.file_count > 1 ? " combined from " + resp.file_count + " files" : "");
        $("info-pages-label").textContent = state.uploadKind === "photo" ? "Request:" : "Detected Pages:";
        $("info-total-pages").textContent = state.uploadKind === "photo"
          ? (state.photoKind === "passport" ? "Passport size" : (state.photoKind === "stamp" ? "Stamp size" : "Ask admin"))
          : (resp.total_pages + " page" + (resp.total_pages === 1 ? "" : "s"));
        $("upload-file-info").hidden = false;
        $("btn-step1-next").disabled = false;
      } else {
        var errMsg = (resp && resp.error) ? resp.error : "Upload failed. Please try again.";
        $("step1-error").textContent = errMsg;
        $("step1-error").hidden = false;
        $("upload-main-text").textContent = "Tap to Choose File";
        $("upload-box").classList.remove("has-file");
      }
    };

    xhr.onerror = function () {
      state.isUploading = false;
      $("upload-progress-wrap").hidden = true;
      $("step1-error").textContent = "Network error while uploading over Wi-Fi. Please check connection.";
      $("step1-error").hidden = false;
    };

    xhr.send(formData);
  }

  // Submit print job
  function submitPrintRequest() {
    if (state.isSubmitting || state.cooldownRemaining > 0) return;
    $("step6-error").hidden = true;
    state.isSubmitting = true;
    $("btn-submit-job").disabled = true;
    $("btn-submit-job").textContent = "Sending...";

    fetch("/api/customer/submit", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Device-Id": deviceId
      },
      body: JSON.stringify({
        upload_token: state.uploadToken,
        upload_kind: state.uploadKind,
        photo_kind: state.uploadKind === "photo" ? state.photoKind : "",
        page_range: state.pageRangeSkipped ? "" : state.pageRangeStr,
        page_range_skipped: state.pageRangeSkipped,
        color_mode: state.colorMode,
        print_side: state.printSide,
        copies: state.uploadKind === "photo" ? state.photoCopies : state.copies
      })
    })
      .then(function (res) {
        return res.json().then(function (data) {
          return { status: res.status, data: data };
        });
      })
      .then(function (resObj) {
        state.isSubmitting = false;
        $("btn-submit-job").textContent = "Send Print Request";

        if (resObj.status === 429 && resObj.data && resObj.data.cooldown) {
          startCooldownCountdown(resObj.data.cooldown.retry_after_seconds);
          $("step6-error").textContent = resObj.data.error;
          $("step6-error").hidden = false;
          return;
        }

        if (resObj.status >= 200 && resObj.status < 300 && resObj.data && resObj.data.job) {
          var job = resObj.data.job;
          try {
            localStorage.setItem(ACTIVE_JOB_KEY, job.job_uuid);
            localStorage.setItem(ACTIVE_TOKEN_KEY, job.token_display);
          } catch (e) {}
          if (resObj.data.cooldown) {
            startCooldownCountdown(resObj.data.cooldown.retry_after_seconds);
          }
          // Reset upload token so back/new upload uses fresh token
          state.uploadToken = null;
          showStatusScreen(job);
        } else {
          $("btn-submit-job").disabled = state.cooldownRemaining > 0;
          $("step6-error").textContent = (resObj.data && resObj.data.error) || "Could not submit print request.";
          $("step6-error").hidden = false;
        }
      })
      .catch(function () {
        state.isSubmitting = false;
        $("btn-submit-job").textContent = "Send Print Request";
        $("btn-submit-job").disabled = state.cooldownRemaining > 0;
        $("step6-error").textContent = "Connection error. Please make sure you are on shop Wi-Fi.";
        $("step6-error").hidden = false;
      });
  }

  // Live Status Screen
  var STATUS_HELP_MAP = {
    "Waiting for Approval": "Please show this Token ID at the counter to pay and start printing.",
    "Approved": "Payment received! Your file is routed and preparing to print.",
    "Printing": "Your document is printing right now.",
    "Paused": "Printing is temporarily paused by the shop admin.",
    "Completed": "Printing finished! Please collect your pages from the counter.",
    "Cancelled": "This print request was cancelled.",
    "Rejected": "This print request was rejected by the shop admin.",
    "Auto-Deleted": "This unprinted request expired and the uploaded file was auto-deleted after 1 hour."
  };

  function statusCssClass(status) {
    return "status-" + String(status || "").toLowerCase().replace(/\s+/g, "-");
  }

  function renderStatusJob(job) {
    var effectiveStatus = job.status;
    var hasPricedPhotoPackage = job.upload_kind === "photo" &&
      Object.prototype.hasOwnProperty.call(PHOTO_COPY_PRICES, job.copies);
    $("status-token").textContent = job.token_display || ("#" + job.token_number);

    var badge = $("status-badge");
    badge.textContent = effectiveStatus;
    badge.className = "status-badge " + statusCssClass(effectiveStatus);

    $("status-help").textContent = job.upload_kind === "photo" && effectiveStatus === "Waiting for Approval"
      ? "Please show this Token ID at the counter. The admin will prepare your picture."
      : (job.upload_kind === "photo" && effectiveStatus === "Completed"
        ? "Your picture request is complete. Please collect it from the counter."
        : (STATUS_HELP_MAP[effectiveStatus] || ""));
    $("st-filename").textContent = job.original_filename;
    $("st-photo-request-row").hidden = job.upload_kind !== "photo";
    $("st-photo-copies-row").hidden = !hasPricedPhotoPackage;
    $("st-copies-row").hidden = job.upload_kind === "photo" && hasPricedPhotoPackage;
    $("st-photo-request").textContent = ({
      passport: "Passport Size",
      stamp: "Stamp Size",
      ask_admin: "Other / Tell the Admin"
    })[job.photo_kind] || "";
    $("st-photo-copies").textContent = hasPricedPhotoPackage ? job.copies + " copies" : "";
    $("st-pages").textContent = job.upload_kind === "photo"
      ? "Admin decides layout"
      : (job.page_range_skipped
      ? ("All " + job.total_pages + " pages (Skipped)")
      : (job.page_range_str + " (" + job.selected_pages_count + " pages)"));
    $("st-mode-side").textContent = job.upload_kind === "photo"
      ? (hasPricedPhotoPackage ? "Photo print · Manual preparation" : "Picture request · Admin will confirm price")
      : (
      (job.color_mode === "color" ? "Color" : "B&W") + " · " +
      (job.print_side === "double" ? "Double-Sided (দুই পিঠ)" : "Single-Sided (এক পিঠ)"));
    $("st-copies-sheets").textContent = job.upload_kind === "photo"
      ? (hasPricedPhotoPackage ? job.copies + " copies" : "Layout and copies decided at counter")
      : (
          job.copies + " cop" + (job.copies === 1 ? "y" : "ies") + " · " + job.total_sheets + " sheets"
        );

    if (job.assigned_printer) {
      $("st-printer-row").hidden = false;
      $("st-printer").textContent = job.assigned_printer;
    } else {
      $("st-printer-row").hidden = true;
    }

    $("st-total").textContent = job.upload_kind === "photo" && !hasPricedPhotoPackage
      ? "Confirm at counter"
      : formatMoney(job.total_cost);

    if (job.status_note) {
      $("st-note").hidden = false;
      $("st-note").textContent = job.status_note;
    } else {
      $("st-note").hidden = true;
    }

    if (job.file_status === "Auto-Deleted") {
      $("st-file-note").textContent = "Uploaded file was auto-deleted from the server after 1 hour.";
    } else if (job.file_status === "Deleted") {
      $("st-file-note").textContent = "Uploaded file was deleted from the server by the admin.";
    } else {
      $("st-file-note").textContent = "The shop keeps uploaded files according to its retention settings.";
    }
  }

  function pollJobStatus() {
    if (!state.activeJobUuid) return;
    fetch("/api/customer/jobs/" + encodeURIComponent(state.activeJobUuid))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (data && data.job) {
          renderStatusJob(data.job);
        }
      })
      .catch(function () {});
  }

  function showStatusScreen(job) {
    state.activeJobUuid = job.job_uuid;
    $("wizard-container").hidden = true;
    $("resume-ticket-bar").hidden = true;
    $("status-container").hidden = false;
    renderStatusJob(job);

    if (state.statusPollTimer) clearInterval(state.statusPollTimer);
    state.statusPollTimer = setInterval(pollJobStatus, 3000);
    window.scrollTo(0, 0);
  }

  function showWizardScreen() {
    if (state.statusPollTimer) {
      clearInterval(state.statusPollTimer);
      state.statusPollTimer = null;
    }
    $("status-container").hidden = true;
    $("wizard-container").hidden = false;

    // Reset wizard inputs for fresh request
    state.uploadToken = null;
    state.uploadKind = "document";
    state.photoKind = "passport";
    state.photoCopies = 2;
    state.filename = "";
    state.totalPages = 1;
    state.pageRangeStr = "ALL";
    state.pageRangeSkipped = true;
    state.selectedPagesCount = 1;
    state.colorMode = "bw";
    state.printSide = "single";
    state.copies = 1;

    $("file-input").value = "";
    selectUploadKind("document");
    $("upload-main-text").textContent = "Tap to Choose Document";
    $("upload-box").classList.remove("has-file");
    $("upload-file-info").hidden = true;
    $("btn-step1-next").disabled = true;
    $("step1-error").hidden = true;
    $("page-range-input").value = "";
    $("copies-input").value = "1";
    selectColorMode("bw");
    selectPrintSide("single");
    updateResumeBar();
    showStep(1);
  }

  function updateResumeBar() {
    try {
      var savedUuid = localStorage.getItem(ACTIVE_JOB_KEY);
      var savedTok = localStorage.getItem(ACTIVE_TOKEN_KEY);
      if (savedUuid && savedTok && $("status-container").hidden) {
        $("last-ticket-label").textContent = savedTok;
        $("resume-ticket-bar").hidden = false;
      } else {
        $("resume-ticket-bar").hidden = true;
      }
    } catch (e) {
      $("resume-ticket-bar").hidden = true;
    }
  }

  function selectColorMode(mode) {
    state.colorMode = mode === "color" ? "color" : "bw";
    $("choice-bw").classList.toggle("selected", state.colorMode === "bw");
    $("choice-color").classList.toggle("selected", state.colorMode === "color");
  }

  function selectPrintSide(side) {
    state.printSide = side === "double" ? "double" : "single";
    $("choice-single").classList.toggle("selected", state.printSide === "single");
    $("choice-double").classList.toggle("selected", state.printSide === "double");
  }

  function selectUploadKind(kind) {
    var nextKind = kind === "photo" ? "photo" : "document";
    if (nextKind !== state.uploadKind && state.uploadToken) {
      state.uploadToken = null;
      state.filename = "";
      $("file-input").value = "";
      $("upload-file-info").hidden = true;
      $("upload-box").classList.remove("has-file");
      $("btn-step1-next").disabled = true;
    }
    state.uploadKind = nextKind;
    $("choice-upload-document").classList.toggle("selected", state.uploadKind === "document");
    $("choice-upload-photo").classList.toggle("selected", state.uploadKind === "photo");
    $("photo-kind-options").hidden = state.uploadKind !== "photo";
    Array.prototype.forEach.call(
      $("photo-kind-options").querySelectorAll("[data-photo-kind]"),
      function (button) { button.classList.toggle("selected", button.dataset.photoKind === state.photoKind); }
    );
    $("file-input").multiple = state.uploadKind !== "photo";
    $("file-input").accept = state.uploadKind === "photo"
      ? ".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
      : ".doc,.docx,.pdf,application/msword,application/vnd.openxmlformats-officedocument.wordprocessingml.document,application/pdf";
    $("upload-main-text").textContent = state.uploadKind === "photo"
      ? "Tap to Choose Picture"
      : "Tap to Choose Document";
    $("upload-hint").textContent = state.uploadKind === "photo"
      ? "JPG, PNG, WEBP · One picture per request · Admin prepares the layout"
      : "DOC, DOCX, PDF · Select multiple files for one job";
    $("upload-icon").textContent = state.uploadKind === "photo" ? "IMG" : "DOC";
  }

  function refreshCooldownFromServer() {
    fetch("/api/customer/config", { headers: { "X-Device-Id": deviceId } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data) return;
        state.colorRate = Number(data.color_rate || state.colorRate);
        state.bwRate = Number(data.bw_rate || state.bwRate);
        updateRatesUI();
        if (state.step === 6) renderSummary();
        if (data.cooldown && !data.cooldown.allowed) {
          startCooldownCountdown(data.cooldown.retry_after_seconds);
        } else {
          startCooldownCountdown(0);
        }
      })
      .catch(function () {});
  }

  // Bind UI Events
  function bindEvents() {
    $("file-input").addEventListener("change", function (ev) {
      var files = ev.target.files;
      if (files && files.length) handleFilesSelected(files);
    });

    $("choice-upload-document").addEventListener("click", function () { selectUploadKind("document"); });
    $("choice-upload-photo").addEventListener("click", function () { selectUploadKind("photo"); });
    $("photo-kind-options").addEventListener("click", function (ev) {
      var choice = ev.target.closest("[data-photo-kind]");
      if (!choice) return;
      state.photoKind = choice.dataset.photoKind;
      Array.prototype.forEach.call(
        $("photo-kind-options").querySelectorAll("[data-photo-kind]"),
        function (button) { button.classList.toggle("selected", button === choice); }
      );
      if (state.uploadToken) {
        state.uploadToken = null;
        state.filename = "";
        $("file-input").value = "";
        $("upload-file-info").hidden = true;
        $("upload-box").classList.remove("has-file");
        $("btn-step1-next").disabled = true;
        $("upload-main-text").textContent = "Tap to Choose Picture";
      }
    });

    $("btn-step1-next").addEventListener("click", function () {
      if (state.uploadToken && !state.isUploading) showStep(state.uploadKind === "photo" ? 5 : 2);
    });

    $("page-range-input").addEventListener("input", updatePageRangePreview);

    $("btn-step2-back").addEventListener("click", function () { showStep(1); });

    $("btn-step2-skip").addEventListener("click", function () {
      state.pageRangeSkipped = true;
      state.pageRangeStr = "ALL";
      state.selectedPagesCount = state.totalPages;
      $("step2-error").hidden = true;
      showStep(3);
    });

    $("btn-step2-next").addEventListener("click", function () {
      var raw = $("page-range-input").value.trim();
      var parsed = parsePageRangeClient(raw, state.totalPages);
      if (!parsed.valid) {
        $("step2-error").textContent = parsed.error;
        $("step2-error").hidden = false;
        return;
      }
      state.pageRangeSkipped = parsed.skipped;
      state.pageRangeStr = parsed.normalized;
      state.selectedPagesCount = parsed.count;
      $("step2-error").hidden = true;
      showStep(3);
    });

    $("choice-bw").addEventListener("click", function () { selectColorMode("bw"); });
    $("choice-color").addEventListener("click", function () { selectColorMode("color"); });
    $("btn-step3-back").addEventListener("click", function () { showStep(2); });
    $("btn-step3-next").addEventListener("click", function () { showStep(4); });

    $("choice-single").addEventListener("click", function () { selectPrintSide("single"); });
    $("choice-double").addEventListener("click", function () { selectPrintSide("double"); });
    $("btn-step4-back").addEventListener("click", function () { showStep(3); });
    $("btn-step4-next").addEventListener("click", function () { showStep(5); });

    $("btn-copies-minus").addEventListener("click", function () {
      state.copies = Math.max(1, state.copies - 1);
      $("copies-input").value = String(state.copies);
      updateCopiesNote();
    });

    $("btn-copies-plus").addEventListener("click", function () {
      state.copies = Math.min(500, state.copies + 1);
      $("copies-input").value = String(state.copies);
      updateCopiesNote();
    });

    $("copies-input").addEventListener("input", function () {
      var val = parseInt($("copies-input").value, 10);
      if (!isNaN(val) && val >= 1) {
        state.copies = Math.min(500, val);
      } else {
        state.copies = 1;
      }
      updateCopiesNote();
    });

    $("copies-input").addEventListener("blur", function () {
      $("copies-input").value = String(Math.max(1, state.copies));
      updateCopiesNote();
    });

    $("photo-copy-options").addEventListener("click", function (ev) {
      var choice = ev.target.closest("[data-photo-copies]");
      if (!choice) return;
      state.photoCopies = Number(choice.dataset.photoCopies);
      updateCopyOptions();
    });

    $("btn-step5-back").addEventListener("click", function () {
      showStep(state.uploadKind === "photo" ? 1 : 4);
    });
    $("btn-step5-next").addEventListener("click", function () { showStep(6); });

    $("btn-step6-back").addEventListener("click", function () {
      showStep(5);
    });
    $("btn-submit-job").addEventListener("click", submitPrintRequest);

    $("btn-refresh-status").addEventListener("click", pollJobStatus);
    $("btn-new-request").addEventListener("click", showWizardScreen);

    $("btn-view-last-ticket").addEventListener("click", function () {
      try {
        var savedUuid = localStorage.getItem(ACTIVE_JOB_KEY);
        if (!savedUuid) return;
        fetch("/api/customer/jobs/" + encodeURIComponent(savedUuid))
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (data) {
            if (data && data.job) showStatusScreen(data.job);
          });
      } catch (e) {}
    });
  }

  // Initialization
  function init() {
    bindEvents();
    selectColorMode("bw");
    selectPrintSide("single");
    updateRatesUI();
    refreshCooldownFromServer();
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) refreshCooldownFromServer();
    });

    var ticketToLoad = boot.initialTicketUuid || "";
    if (!ticketToLoad) {
      try {
        ticketToLoad = localStorage.getItem(ACTIVE_JOB_KEY) || "";
      } catch (e) {}
    }

    if (ticketToLoad) {
      fetch("/api/customer/jobs/" + encodeURIComponent(ticketToLoad))
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (data && data.job && (boot.initialTicketUuid || (
            data.job.status !== "Completed" &&
            data.job.status !== "Cancelled" &&
            data.job.status !== "Rejected" &&
            data.job.status !== "Auto-Deleted"
          ))) {
            showStatusScreen(data.job);
          } else {
            showWizardScreen();
          }
        })
        .catch(function () {
          showWizardScreen();
        });
    } else {
      showWizardScreen();
    }
  }

  init();
})();
