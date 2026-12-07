(function () {
  "use strict";

  var PHOTO_COPY_PRICES = { 2: 30, 4: 40 };

  function $(id) { return document.getElementById(id); }

  var state = {
    filter: "all",
    search: "",
    dashboard: null,
    seenJobIds: null,
    pollTimer: null,
    editingJobId: null,
    editingJob: null,
    // PDF state
    pdfBatchStart: 1,
    pdfBatchSize: 12,
    pdfSelectedSet: new Set(),
    // Image editor state
    imgObj: null,
    imgDirty: false,
    imgRotate: 0,
    imgBrightness: 100,
    imgContrast: 100,
    imgCrop: null, // {x, y, w, h} normalized 0..1 on rotated image
    cropMode: false,
    dragStart: null,
    dragCurrent: null,
    canvasScaleInfo: null
  };

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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

  function showToast(msg, isError) {
    var el = $("global-toast");
    el.textContent = msg;
    el.className = isError ? "toast toast-err" : "toast";
    el.hidden = false;
    setTimeout(function () {
      el.hidden = true;
    }, 4500);
  }

  function apiPost(url, payload) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {})
    }).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) {
          throw new Error((data && data.error) || "Request failed");
        }
        return data;
      });
    });
  }

  // ---------------------------------------------------------------------------
  // Dashboard Fetching & Rendering
  // ---------------------------------------------------------------------------

  function fetchDashboard() {
    fetch("/api/admin/dashboard?filter=" + encodeURIComponent(state.filter))
      .then(function (r) {
        if (r.status === 401) {
          window.location.reload();
          return null;
        }
        return r.ok ? r.json() : null;
      })
      .then(function (data) {
        if (!data) return;
        if (state.seenJobIds === null) {
          state.seenJobIds = new Set((data.jobs || []).map(function (job) { return job.id; }));
        } else {
          (data.jobs || []).forEach(function (job) {
            if (state.seenJobIds.has(job.id)) return;
            state.seenJobIds.add(job.id);
            var title = job.upload_kind === "photo"
              ? ({
                  passport: "Passport photo",
                  stamp: "Stamp photo",
                  ask_admin: "Photo request"
                })[job.photo_kind] || "Photo request"
              : "New print request";
            showToast(title + " #" + job.token_number + " received.");
          });
        }
        state.dashboard = data;
        renderDashboard(data);
      })
      .catch(function () {
        $("live-status-text").textContent = "Reconnecting...";
      });
  }

  function renderDashboard(data) {
    $("live-status-text").textContent = "Live Queue Sync";
    $("shop-title").textContent = "Auto Print — Admin Counter";
    $("win32-warning").hidden = !!data.win32_available;
    renderShopLogo(!!data.settings.has_shop_logo);

    // Network & QR
    var net = data.network;
    $("wifi-url-display").textContent = net.local_url;
    var ipSel = $("lan-ip-select");
    if (ipSel.options.length !== net.available_ips.length || ipSel.value !== net.active_ip) {
      ipSel.innerHTML = "";
      net.available_ips.forEach(function (ip) {
        var opt = document.createElement("option");
        opt.value = ip;
        opt.textContent = ip + (ip === net.detected_ip ? " (Auto)" : "");
        if (ip === net.active_ip) opt.selected = true;
        ipSel.appendChild(opt);
      });
    }

    var expectedQrSrc = "/api/admin/qr.png?ip=" + encodeURIComponent(net.active_ip);
    if ($("qr-img").getAttribute("src") !== expectedQrSrc) {
      $("qr-img").setAttribute("src", expectedQrSrc);
    }

    // Today's Summary
    var sum = data.summary;
    $("summary-date").textContent = sum.date;
    $("sum-color-sheets").textContent = String(sum.color_sheets);
    $("sum-bw-sheets").textContent = String(sum.bw_sheets);
    $("sum-today-income").textContent = formatMoney(sum.total_income);
    $("sum-pending").textContent = sum.pending_jobs + " jobs (" + formatMoney(sum.pending_amount) + ")";

    // Cooldowns counter
    $("cooldown-count").textContent = String(data.cooldowns.length);

    renderPrinters(data.printers);
    renderQueue(data.jobs);
  }

  function updatePrinterLists(data) {
    if (!state.dashboard) return;
    state.dashboard.printers = data.printers || [];
    state.dashboard.all_printers = data.all_printers || [];
    renderPrinters(state.dashboard.printers);
    if (!$("settings-modal").hidden) renderManagePrinters(state.dashboard.all_printers);
  }

  function renderShopLogo(hasLogo) {
    var logoUrl = hasLogo ? "/shop-logo?v=" + Date.now() : "";
    $("brand-badge").innerHTML = hasLogo
      ? '<img src="' + logoUrl + '" alt="Shop logo">'
      : "CC";
    $("set-shop-logo-preview").src = logoUrl;
    $("set-shop-logo-preview").hidden = !hasLogo;
    $("set-shop-logo-empty").hidden = hasLogo;
    $("btn-remove-shop-logo").disabled = !hasLogo;
  }

  function renderPrinters(printers) {
    var container = $("printers-list");
    if (!printers || printers.length === 0) {
      container.innerHTML = '<p class="muted">No active printers. Assign, enable and resume an online printer in Settings.</p>';
      return;
    }

    container.innerHTML = printers.map(function (p) {
      return (
        '<div class="printer-row" data-printer="' + escapeHtml(p.name) + '">' +
          '<div class="printer-info">' +
            '<div class="printer-name" title="' + escapeHtml(p.name) + '">' + escapeHtml(p.name) + '</div>' +
            '<div class="printer-meta">' +
              '<span><strong>' + (p.role === "color" ? "Color" : "B&amp;W") + '</strong></span>' +
              '<span>Status: <strong>' + escapeHtml(p.windows_status_text) + '</strong></span>' +
              '<span>Queue: <strong>' + p.effective_queue_count + '</strong></span>' +
            '</div>' +
          '</div>' +
        '</div>'
      );
    }).join("");
  }

  function renderManagePrinters(printers) {
    var container = $("settings-printers-list");
    if (!printers || printers.length === 0) {
      container.innerHTML = '<p class="muted">No Windows printers detected. Click Detect Printers after connecting a printer.</p>';
      return;
    }

    container.innerHTML = printers.map(function (p) {
      var rowClass = "printer-row";
      if (p.is_disabled) rowClass += " printer-disabled";
      else if (p.is_paused) rowClass += " printer-paused";
      var statusBadge = p.is_disabled ? "Disabled" : (p.is_paused ? "Paused" : p.windows_status_text);

      return (
        '<div class="' + rowClass + '" data-printer="' + escapeHtml(p.name) + '">' +
          '<div class="printer-info">' +
            '<div class="printer-name" title="' + escapeHtml(p.name) + '">' + escapeHtml(p.name) + '</div>' +
            '<div class="printer-meta">' +
              '<span>Status: <strong>' + escapeHtml(statusBadge) + '</strong></span>' +
              '<span>Queue: <strong>' + p.effective_queue_count + '</strong></span>' +
            '</div>' +
          '</div>' +
          '<div class="printer-controls">' +
            '<select class="select-sm js-printer-role" data-name="' + escapeHtml(p.name) + '">' +
              '<option value="unassigned"' + (p.role === "unassigned" ? " selected" : "") + '>Unassigned</option>' +
              '<option value="bw"' + (p.role === "bw" ? " selected" : "") + '>B&amp;W Printer</option>' +
              '<option value="color"' + (p.role === "color" ? " selected" : "") + '>Color Printer</option>' +
            '</select>' +
            '<button type="button" class="btn btn-xs ' + (p.is_paused ? "btn-primary" : "btn-warning") + ' js-printer-pause" data-name="' + escapeHtml(p.name) + '" data-paused="' + (p.is_paused ? "1" : "0") + '">' +
              (p.is_paused ? "Resume" : "Pause") +
            '</button>' +
            '<button type="button" class="btn btn-xs ' + (p.is_disabled ? "btn-success" : "btn-secondary") + ' js-printer-disable" data-name="' + escapeHtml(p.name) + '" data-disabled="' + (p.is_disabled ? "1" : "0") + '">' +
              (p.is_disabled ? "Enable" : "Disable") +
            '</button>' +
          '</div>' +
        '</div>'
      );
    }).join("");
  }

  function statusClass(st) {
    return "st-" + String(st || "").toLowerCase().replace(/\s+/g, "-");
  }

  function renderQueue(jobs) {
    var tbody = $("queue-tbody");
    var q = state.search.trim().toLowerCase();
    var filtered = (jobs || []).filter(function (j) {
      if (!q) return true;
      var tok = ("#" + j.token_number).toLowerCase();
      return tok.indexOf(q) !== -1 || (j.original_filename || "").toLowerCase().indexOf(q) !== -1;
    });

    if (filtered.length === 0) {
      tbody.innerHTML = '<tr><td colspan="10" class="empty-cell">No print jobs match this filter.</td></tr>';
      return;
    }

    tbody.innerHTML = filtered.map(function (j) {
      var isActiveQueue = (
        j.status === "Waiting for Approval" ||
        j.status === "Approved" ||
        j.status === "Printing" ||
        j.status === "Paused"
      );

      var orderHtml = isActiveQueue
        ? '<div class="order-btns">' +
            '<button type="button" class="order-btn js-move" data-id="' + j.id + '" data-dir="up" title="Move Up">&#9650;</button>' +
            '<button type="button" class="order-btn js-move" data-id="' + j.id + '" data-dir="down" title="Move Down">&#9660;</button>' +
          '</div>'
        : '<span class="muted">-</span>';

      var fileTags = j.upload_kind === "photo"
        ? '<span class="sub-tag">Picture</span>'
        : '<span class="sub-tag">' + escapeHtml(j.file_ext.toUpperCase()) + ' · ' + j.total_pages + 'p</span>';
      if (j.upload_kind === "photo") {
        var photoLabel = ({
          passport: "Passport photo",
          stamp: "Stamp photo",
          ask_admin: "Photo · Ask admin"
        })[j.photo_kind] || "Photo request";
        fileTags += ' <span class="sub-tag tag-color">' + photoLabel + '</span>';
      }
      if (j.file_status !== "Available") {
        fileTags += ' <span class="sub-tag tag-deleted">' + escapeHtml(j.file_status) + '</span>';
      }
      if (j.edited_file_path) {
        fileTags += ' <span class="sub-tag tag-color">Edited</span>';
      }

      var pagesHtml = j.upload_kind === "photo"
        ? '<span class="sub-tag">Admin decides layout</span>'
        : (j.page_range_skipped
        ? '<div>All (' + j.total_pages + 'p)</div><span class="sub-tag tag-skipped">Skipped · Review</span>'
        : '<div>' + escapeHtml(j.page_range_str) + '</div><span class="time-sub">' + j.selected_pages_count + ' selected</span>');

      var modeTag = j.upload_kind === "photo"
        ? '<span class="sub-tag tag-color">Manual photo order</span>'
        : (j.color_mode === "color"
        ? '<span class="sub-tag tag-color">Color</span>'
        : '<span class="sub-tag tag-bw">B&amp;W</span>');
      var hasPricedPhotoPackage = j.upload_kind === "photo" &&
        Object.prototype.hasOwnProperty.call(PHOTO_COPY_PRICES, j.copies);
      var sideLabel = j.print_side === "double" ? "Double (দুই পিঠ)" : "Single (এক পিঠ)";

      var printerHtml = j.upload_kind === "photo"
        ? '<span class="muted">Manual photo order</span>'
        : (j.assigned_printer
        ? '<strong>' + escapeHtml(j.assigned_printer) + '</strong>'
        : (j.predicted_printer
            ? '<span class="muted">Auto &rarr; </span><strong>' + escapeHtml(j.predicted_printer) + '</strong>'
            : '<span class="sub-tag tag-deleted">No Active Printer</span>'));
      if (j.override_printer) {
        printerHtml += '<div class="time-sub">Override active</div>';
      }

      var actions = [];
      if (j.upload_kind === "photo" && j.status === "Waiting for Approval") {
        if (j.file_status === "Available") {
          actions.push('<a class="btn btn-xs btn-secondary" href="/api/admin/jobs/' + j.id + '/photo-download">Download Photo</a>');
        }
        actions.push('<button type="button" class="btn btn-xs btn-success js-photo-complete" data-id="' + j.id + '">Mark Done</button>');
        actions.push('<button type="button" class="btn btn-xs btn-danger js-reject" data-id="' + j.id + '">Reject</button>');
      } else if (j.upload_kind !== "photo" && j.file_status === "Available") {
        actions.push('<button type="button" class="btn btn-xs btn-secondary js-preview" data-id="' + j.id + '">Preview/Edit</button>');
      }
      if (j.upload_kind !== "photo" && j.status === "Waiting for Approval") {
        actions.push('<button type="button" class="btn btn-xs btn-success js-approve" data-id="' + j.id + '">Approve &amp; Print</button>');
        actions.push('<button type="button" class="btn btn-xs btn-warning js-pause" data-id="' + j.id + '">Pause</button>');
        actions.push('<button type="button" class="btn btn-xs btn-danger js-reject" data-id="' + j.id + '">Reject</button>');
      } else if (j.upload_kind !== "photo" && (j.status === "Approved" || j.status === "Printing")) {
        actions.push('<button type="button" class="btn btn-xs btn-warning js-pause" data-id="' + j.id + '">Pause</button>');
        actions.push('<button type="button" class="btn btn-xs btn-primary js-complete" data-id="' + j.id + '">Mark Done</button>');
        actions.push('<button type="button" class="btn btn-xs btn-danger js-cancel" data-id="' + j.id + '">Cancel</button>');
      } else if (j.upload_kind !== "photo" && j.status === "Paused") {
        actions.push('<button type="button" class="btn btn-xs btn-primary js-resume" data-id="' + j.id + '">Resume</button>');
        actions.push('<button type="button" class="btn btn-xs btn-success js-complete" data-id="' + j.id + '">Mark Done</button>');
        actions.push('<button type="button" class="btn btn-xs btn-danger js-cancel" data-id="' + j.id + '">Cancel</button>');
      }

      if (j.user_cooldown_remaining > 0) {
        actions.push(
          '<button type="button" class="btn btn-xs btn-secondary js-reset-limit" data-id="' + j.id + '" title="Reset 3-min cooldown for ' + escapeHtml(j.client_ip) + '">Reset Limit (' + formatMMSS(j.user_cooldown_remaining) + ')</button>'
        );
      }
      actions.push('<button type="button" class="btn btn-xs btn-danger js-delete" data-id="' + j.id + '">Delete</button>');

      return (
        '<tr>' +
          '<td>' + orderHtml + '</td>' +
          '<td><span class="token-pill">#' + j.token_number + '</span><span class="time-sub">' + escapeHtml(j.created_at) + '</span><span class="time-sub">' + escapeHtml(j.client_ip) + '</span></td>' +
          '<td class="filename-cell"><div>' + escapeHtml(j.original_filename) + '</div>' + fileTags + '</td>' +
          '<td>' + pagesHtml + '</td>' +
          '<td>' + (j.upload_kind === "photo"
            ? (hasPricedPhotoPackage ? '<strong>' + j.copies + ' copies</strong>' : '<span class="muted">Set by admin</span>')
            : '<strong>' + j.total_sheets + ' sheets</strong><span class="time-sub">' + j.sheets_per_copy + ' / copy</span>') + '</td>' +
          '<td>' + modeTag + (j.upload_kind === "photo" ? '' : ' × <strong>' + j.copies + '</strong><span class="time-sub">' + sideLabel + '</span>') + '</td>' +
          '<td><strong>' + (j.upload_kind === "photo" && !hasPricedPhotoPackage ? "At counter" : formatMoney(j.total_cost)) + '</strong></td>' +
          '<td>' + printerHtml + '</td>' +
          '<td><span class="badge-status ' + statusClass(j.status) + '">' + escapeHtml(j.status) + '</span>' +
            (j.status_note ? '<span class="time-sub">' + escapeHtml(j.status_note) + '</span>' : '') + '</td>' +
          '<td><div class="action-wrap">' + actions.join("") + '</div></td>' +
        '</tr>'
      );
    }).join("");
  }

  // ---------------------------------------------------------------------------
  // Preview, PDF Page Selector & Image Canvas Editor
  // ---------------------------------------------------------------------------

  function parsePageRangeAdmin(raw, totalPages) {
    var str = (raw || "").trim();
    if (!str || str.toUpperCase() === "ALL") {
      var all = [];
      for (var i = 1; i <= totalPages; i++) all.push(i);
      return { valid: true, pages: all, display: "ALL" };
    }
    var set = {};
    var parts = str.split(",");
    for (var p = 0; p < parts.length; p++) {
      var part = parts[p].trim();
      if (!part) return { valid: false, error: "Empty entry near comma." };
      if (part.indexOf("-") !== -1) {
        var b = part.split("-");
        if (b.length !== 2 || !/^\d+$/.test(b[0].trim()) || !/^\d+$/.test(b[1].trim())) {
          return { valid: false, error: "Invalid range '" + part + "'." };
        }
        var s = parseInt(b[0].trim(), 10);
        var e = parseInt(b[1].trim(), 10);
        if (s < 1 || e > totalPages || s > e) {
          return { valid: false, error: "Range '" + part + "' out of bounds (1-" + totalPages + ")." };
        }
        for (var k = s; k <= e; k++) set[k] = true;
      } else {
        if (!/^\d+$/.test(part)) return { valid: false, error: "Invalid page '" + part + "'." };
        var n = parseInt(part, 10);
        if (n < 1 || n > totalPages) return { valid: false, error: "Page " + n + " out of bounds." };
        set[n] = true;
      }
    }
    var pages = Object.keys(set).map(Number).sort(function (a, b) { return a - b; });
    if (pages.length === 0) return { valid: false, error: "Select at least 1 page." };
    return { valid: true, pages: pages, display: str };
  }

  function compactPagesString(pagesArr, totalPages) {
    var sorted = Array.from(pagesArr).sort(function (a, b) { return a - b; });
    if (sorted.length === totalPages) return "ALL";
    if (sorted.length === 0) return "";
    var out = [];
    var start = sorted[0], prev = sorted[0];
    for (var i = 1; i < sorted.length; i++) {
      if (sorted[i] === prev + 1) {
        prev = sorted[i];
      } else {
        out.push(start === prev ? String(start) : (start + "-" + prev));
        start = prev = sorted[i];
      }
    }
    out.push(start === prev ? String(start) : (start + "-" + prev));
    return out.join(", ");
  }

  function updateModalPricingCalc() {
    var job = state.editingJob;
    if (!job || !state.dashboard) return;
    var colorRate = Number(state.dashboard.settings.color_rate || 5);
    var bwRate = Number(state.dashboard.settings.bw_rate || 2);

    var parsed = parsePageRangeAdmin($("edit-page-range").value, job.total_pages);
    var pagesCount = parsed.valid ? parsed.pages.length : job.selected_pages_count;
    $("edit-pages-hint").textContent = parsed.valid
      ? (pagesCount + " of " + job.total_pages + " pages selected")
      : parsed.error;

    var colorMode = $("edit-color-mode").value;
    var printSide = $("edit-print-side").value;
    var copies = Math.max(1, parseInt($("edit-copies").value || "1", 10) || 1);
    var sheetsPerCopy = printSide === "double" ? Math.ceil(pagesCount / 2) : pagesCount;
    var totalSheets = sheetsPerCopy * copies;
    var rate = colorMode === "color" ? colorRate : bwRate;
    var totalBdt = Math.round(totalSheets * rate * 100) / 100;

    $("calc-pages").textContent = String(pagesCount);
    $("calc-sheets-copy").textContent = String(sheetsPerCopy);
    $("calc-total-sheets").textContent = String(totalSheets);
    $("calc-total-bdt").textContent = formatMoney(totalBdt);
  }

  function openPreviewModal(jobId) {
    if (!state.dashboard) return;
    var job = state.dashboard.jobs.find(function (x) { return x.id === jobId; });
    if (!job) return;

    state.editingJobId = job.id;
    state.editingJob = job;
    $("modal-error").hidden = true;
    $("modal-job-title").textContent = "Token #" + job.token_number + " — " + job.original_filename;
    $("modal-job-sub").textContent = "Uploaded " + job.created_at + " · IP: " + job.client_ip + " · Status: " + job.status;

    // Populate sidebar fields
    $("edit-page-range").value = job.page_range_str || "ALL";
    $("edit-color-mode").value = job.color_mode;
    $("edit-print-side").value = job.print_side;
    $("edit-copies").value = String(job.copies);

    var printerSel = $("edit-override-printer");
    printerSel.innerHTML = '<option value="">Auto-Route (Smart)</option>';
    (state.dashboard.printers || []).forEach(function (p) {
      if (!p.is_disabled) {
        var opt = document.createElement("option");
        opt.value = p.name;
        opt.textContent = p.name + " [" + p.role.toUpperCase() + (p.is_paused ? " - PAUSED" : "") + "]";
        if (job.override_printer === p.name) opt.selected = true;
        printerSel.appendChild(opt);
      }
    });

    var canEditOptions = (
      job.status === "Waiting for Approval" ||
      (job.status === "Paused" && !job.windows_job_id)
    );
    $("edit-page-range").disabled = !canEditOptions || job.file_type === "image";
    $("edit-color-mode").disabled = !canEditOptions;
    $("edit-print-side").disabled = !canEditOptions;
    $("edit-copies").disabled = !canEditOptions;
    $("edit-override-printer").disabled = !canEditOptions;
    $("btn-modal-save").disabled = !canEditOptions;
    $("btn-modal-approve").hidden = !canEditOptions || job.file_status !== "Available";

    updateModalPricingCalc();

    // Preview stage
    $("preview-unavailable").hidden = true;
    $("pdf-editor-area").hidden = true;
    $("image-editor-area").hidden = true;

    if (job.file_status !== "Available") {
      $("preview-unavailable").hidden = false;
    } else if (job.file_type === "pdf") {
      $("pdf-editor-area").hidden = false;
      $("pdf-large-preview").hidden = true;
      $("pdf-thumbs-grid").hidden = false;
      state.pdfSelectedSet = new Set(job.selected_pages || []);
      state.pdfBatchStart = 1;
      renderPdfThumbBatch();
    } else {
      $("image-editor-area").hidden = false;
      initImageEditorForJob(job);
    }

    $("preview-modal").hidden = false;
  }

  function renderPdfThumbBatch() {
    var job = state.editingJob;
    if (!job) return;
    var total = job.total_pages;
    var start = state.pdfBatchStart;
    var end = Math.min(total, start + state.pdfBatchSize - 1);
    $("pdf-batch-label").textContent = "Pages " + start + "–" + end + " of " + total;
    $("btn-pdf-prev-batch").disabled = start <= 1;
    $("btn-pdf-next-batch").disabled = end >= total;

    var cards = [];
    for (var p = start; p <= end; p++) {
      var isSel = state.pdfSelectedSet.has(p);
      cards.push(
        '<div class="pdf-thumb-card' + (isSel ? " selected" : "") + '" data-page="' + p + '">' +
          '<img src="/api/admin/jobs/' + job.id + '/preview/pdf/' + p + '?dpi=100" loading="lazy" class="js-pdf-zoom" data-page="' + p + '" alt="Page ' + p + '">' +
          '<label class="pdf-thumb-foot">' +
            '<span>Page ' + p + '</span>' +
            '<input type="checkbox" class="js-pdf-check" data-page="' + p + '"' + (isSel ? " checked" : "") + '>' +
          '</label>' +
        '</div>'
      );
    }
    $("pdf-thumbs-grid").innerHTML = cards.join("");
  }

  // Image Editor (Rotation, Drag-to-Crop, Brightness, Contrast)
  function initImageEditorForJob(job) {
    var ep = job.edit_params || {};
    state.imgRotate = Number(ep.rotate_deg || 0);
    state.imgBrightness = Math.round(Number(ep.brightness || 1.0) * 100);
    state.imgContrast = Math.round(Number(ep.contrast || 1.0) * 100);
    state.imgCrop = ep.crop || null;
    state.imgDirty = false;
    state.cropMode = true;
    state.dragStart = null;
    state.dragCurrent = null;

    $("slider-brightness").value = String(state.imgBrightness);
    $("slider-contrast").value = String(state.imgContrast);
    $("val-brightness").textContent = state.imgBrightness + "%";
    $("val-contrast").textContent = state.imgContrast + "%";
    updateCropLabel();

    var img = new Image();
    img.onload = function () {
      state.imgObj = img;
      drawImageCanvas();
    };
    img.src = "/api/admin/jobs/" + job.id + "/preview/image?source=original&t=" + Date.now();
  }

  function updateCropLabel() {
    if (!state.imgCrop) {
      $("crop-status-text").textContent = "Drag on image to crop (none active)";
    } else {
      $("crop-status-text").textContent =
        "Crop: " + Math.round(state.imgCrop.w * 100) + "% × " + Math.round(state.imgCrop.h * 100) + "%";
    }
  }

  function drawImageCanvas() {
    var canvas = $("image-editor-canvas");
    var img = state.imgObj;
    if (!canvas || !img) return;
    var ctx = canvas.getContext("2d");

    var rot = ((state.imgRotate % 360) + 360) % 360;
    var rotW = (rot === 90 || rot === 270) ? img.height : img.width;
    var rotH = (rot === 90 || rot === 270) ? img.width : img.height;

    var maxW = 760, maxH = 480;
    var scale = Math.min(1, maxW / rotW, maxH / rotH);
    var cw = Math.max(1, Math.round(rotW * scale));
    var ch = Math.max(1, Math.round(rotH * scale));
    canvas.width = cw;
    canvas.height = ch;

    ctx.clearRect(0, 0, cw, ch);
    ctx.save();
    ctx.filter = "brightness(" + state.imgBrightness + "%) contrast(" + state.imgContrast + "%)";
    ctx.translate(cw / 2, ch / 2);
    ctx.rotate((rot * Math.PI) / 180);
    var drawW = (rot === 90 || rot === 270) ? ch : cw;
    var drawH = (rot === 90 || rot === 270) ? cw : ch;
    ctx.drawImage(img, -drawW / 2, -drawH / 2, drawW, drawH);
    ctx.restore();

    // Draw crop overlay
    var activeBox = null;
    if (state.dragStart && state.dragCurrent) {
      var x0 = Math.min(state.dragStart.x, state.dragCurrent.x);
      var y0 = Math.min(state.dragStart.y, state.dragCurrent.y);
      var w0 = Math.abs(state.dragCurrent.x - state.dragStart.x);
      var h0 = Math.abs(state.dragCurrent.y - state.dragStart.y);
      activeBox = { x: x0, y: y0, w: w0, h: h0 };
    } else if (state.imgCrop) {
      activeBox = {
        x: state.imgCrop.x * cw,
        y: state.imgCrop.y * ch,
        w: state.imgCrop.w * cw,
        h: state.imgCrop.h * ch
      };
    }

    if (activeBox && activeBox.w > 4 && activeBox.h > 4) {
      ctx.save();
      ctx.fillStyle = "rgba(15, 23, 42, 0.45)";
      ctx.beginPath();
      ctx.rect(0, 0, cw, ch);
      ctx.rect(activeBox.x, activeBox.y, activeBox.w, activeBox.h);
      ctx.fill("evenodd");

      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 2;
      ctx.strokeRect(activeBox.x, activeBox.y, activeBox.w, activeBox.h);
      ctx.restore();
    }
  }

  function saveImageEditsIfNeeded() {
    var job = state.editingJob;
    if (!job || job.file_type !== "image" || !state.imgDirty) {
      return Promise.resolve();
    }
    return apiPost("/api/admin/jobs/" + job.id + "/image-edit", {
      rotate_deg: state.imgRotate,
      crop: state.imgCrop,
      brightness: state.imgBrightness / 100.0,
      contrast: state.imgContrast / 100.0
    }).then(function () {
      state.imgDirty = false;
    });
  }

  function gatherModalJobPayload() {
    var job = state.editingJob;
    var payload = {
      color_mode: $("edit-color-mode").value,
      print_side: $("edit-print-side").value,
      copies: Math.max(1, parseInt($("edit-copies").value || "1", 10) || 1),
      override_printer: $("edit-override-printer").value
    };
    if (job.file_type === "pdf") {
      var rawRange = $("edit-page-range").value.trim();
      // Preserve skipped flag if admin didn't touch page range
      if (!(job.page_range_skipped && (rawRange === "" || rawRange.toUpperCase() === "ALL"))) {
        payload.page_range_str = rawRange || "ALL";
      }
    }
    return payload;
  }

  // ---------------------------------------------------------------------------
  // Event Wiring
  // ---------------------------------------------------------------------------

  function bindEvents() {
    // Filter tabs & search
    document.querySelectorAll(".tab-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        document.querySelectorAll(".tab-btn").forEach(function (b) { b.classList.remove("active"); });
        btn.classList.add("active");
        state.filter = btn.dataset.filter;
        fetchDashboard();
      });
    });

    $("queue-search").addEventListener("input", function () {
      state.search = $("queue-search").value;
      if (state.dashboard) renderQueue(state.dashboard.jobs);
    });

    // QR & Network
    $("btn-copy-url").addEventListener("click", function () {
      var url = $("wifi-url-display").textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(url).then(function () {
          showToast("Copied Wi-Fi URL: " + url);
        });
      }
    });

    $("btn-open-mobile").addEventListener("click", function () {
      window.open("/", "_blank");
    });

    $("lan-ip-select").addEventListener("change", function () {
      apiPost("/api/admin/settings", { preferred_ip: $("lan-ip-select").value })
        .then(fetchDashboard)
        .catch(function (e) { showToast(e.message, true); });
    });

    $("btn-print-qr").addEventListener("click", function () {
      if (!state.dashboard) return;
      var url = state.dashboard.network.local_url;
      var qrSrc = "/api/admin/qr.png?ip=" + encodeURIComponent(state.dashboard.network.active_ip);
      var win = window.open("", "_blank", "width=520,height=660");
      if (!win) return;
      win.document.write(
        "<!DOCTYPE html><html><head><title>Auto Print Wi-Fi Print QR</title>" +
        "<style>body{font-family:system-ui,sans-serif;text-align:center;padding:30px;}img{width:280px;height:280px;border:2px solid #0f172a;padding:8px;border-radius:12px;}h1{margin-bottom:4px;}p{font-size:18px;color:#334155;}.url{font-size:22px;font-weight:800;color:#1e3a8a;background:#eff6ff;padding:10px 16px;border-radius:8px;display:inline-block;margin-top:10px;}</style>" +
        "</head><body>" +
        "<h1>" + escapeHtml(state.dashboard.settings.shop_name) + "</h1>" +
        "<p>1. Connect to Shop Wi-Fi<br>2. Scan QR or open link in your phone browser</p>" +
        "<img src='" + qrSrc + "' onload='setTimeout(function(){window.print();}, 250);'>" +
        "<div class='url'>" + escapeHtml(url) + "</div>" +
        "</body></html>"
      );
      win.document.close();
    });

    // Printers panel delegation
    $("btn-refresh-printers").addEventListener("click", function () {
      apiPost("/api/admin/printers/refresh", {})
        .then(function (data) {
          updatePrinterLists(data);
          showToast("Windows printers refreshed.");
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    $("settings-printers-list").addEventListener("change", function (ev) {
      if (!ev.target.classList.contains("js-printer-role")) return;
      var name = ev.target.dataset.name;
      apiPost("/api/admin/printers/update", { name: name, role: ev.target.value })
        .then(function (data) {
          updatePrinterLists(data);
          showToast("Updated role for " + name);
          fetchDashboard();
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    $("settings-printers-list").addEventListener("click", function (ev) {
      var pauseBtn = ev.target.closest(".js-printer-pause");
      if (pauseBtn) {
        var name = pauseBtn.dataset.name;
        var paused = pauseBtn.dataset.paused === "1";
        apiPost("/api/admin/printers/update", { name: name, is_paused: !paused })
          .then(function (data) {
            updatePrinterLists(data);
            showToast((paused ? "Resumed " : "Paused ") + name);
            fetchDashboard();
          })
          .catch(function (e) { showToast(e.message, true); });
        return;
      }
      var disBtn = ev.target.closest(".js-printer-disable");
      if (disBtn) {
        var pName = disBtn.dataset.name;
        var disabled = disBtn.dataset.disabled === "1";
        apiPost("/api/admin/printers/update", { name: pName, is_disabled: !disabled })
          .then(function (data) {
            updatePrinterLists(data);
            showToast((disabled ? "Enabled " : "Disabled ") + pName);
            fetchDashboard();
          })
          .catch(function (e) { showToast(e.message, true); });
      }
    });

    // Queue Table Actions delegation
    $("queue-tbody").addEventListener("click", function (ev) {
      var btn = ev.target.closest("button");
      if (!btn) return;
      var id = Number(btn.dataset.id);

      if (btn.classList.contains("js-preview")) {
        openPreviewModal(id);
      } else if (btn.classList.contains("js-approve")) {
        btn.disabled = true;
        apiPost("/api/admin/jobs/" + id + "/approve", {})
          .then(function (d) {
            showToast("Approved #" + d.job.token_number + " -> " + d.job.assigned_printer + "; confirm printer properties to print.");
            fetchDashboard();
          })
          .catch(function (e) { showToast(e.message, true); fetchDashboard(); });
      } else if (btn.classList.contains("js-photo-complete")) {
        if (!window.confirm("Mark this photo request done after you have prepared and printed it manually?")) return;
        apiPost("/api/admin/jobs/" + id + "/photo-complete", {})
          .then(function () { showToast("Photo request marked done."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-pause")) {
        apiPost("/api/admin/jobs/" + id + "/pause", {})
          .then(function () { showToast("Job paused."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-resume")) {
        apiPost("/api/admin/jobs/" + id + "/resume", {})
          .then(function () { showToast("Job resumed."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-complete")) {
        apiPost("/api/admin/jobs/" + id + "/complete", {})
          .then(function () { showToast("Marked Completed & logged to Excel."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-cancel")) {
        apiPost("/api/admin/jobs/" + id + "/cancel", {})
          .then(function () { showToast("Job cancelled."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-reject")) {
        var reason = window.prompt("Optional rejection reason:", "Rejected at counter");
        if (reason === null) return;
        apiPost("/api/admin/jobs/" + id + "/reject", { reason: reason })
          .then(function () { showToast("Job rejected."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-move")) {
        apiPost("/api/admin/jobs/" + id + "/move", { direction: btn.dataset.dir })
          .then(fetchDashboard)
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-reset-limit")) {
        apiPost("/api/admin/rate-limit/reset", { job_id: id })
          .then(function () { showToast("Customer 3-minute cooldown reset."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      } else if (btn.classList.contains("js-delete")) {
        if (!window.confirm("Delete this job and its uploaded file from disk? (Daily Excel logs are never deleted.)")) return;
        apiPost("/api/admin/jobs/" + id + "/delete", { mode: "full" })
          .then(function () { showToast("Job and uploaded file deleted."); fetchDashboard(); })
          .catch(function (e) { showToast(e.message, true); });
      }
    });

    // Preview Modal events
    $("btn-close-preview").addEventListener("click", function () { $("preview-modal").hidden = true; });
    ["edit-page-range", "edit-color-mode", "edit-print-side", "edit-copies"].forEach(function (id) {
      $(id).addEventListener("input", updateModalPricingCalc);
      $(id).addEventListener("change", updateModalPricingCalc);
    });

    $("edit-page-range").addEventListener("input", function () {
      if (!state.editingJob || state.editingJob.file_type !== "pdf") return;
      var parsed = parsePageRangeAdmin($("edit-page-range").value, state.editingJob.total_pages);
      if (parsed.valid) {
        state.pdfSelectedSet = new Set(parsed.pages);
        renderPdfThumbBatch();
      }
    });

    // PDF Thumbnail selection & zoom
    $("pdf-thumbs-grid").addEventListener("change", function (ev) {
      if (!ev.target.classList.contains("js-pdf-check")) return;
      var p = Number(ev.target.dataset.page);
      if (ev.target.checked) state.pdfSelectedSet.add(p);
      else state.pdfSelectedSet.delete(p);
      $("edit-page-range").value = compactPagesString(state.pdfSelectedSet, state.editingJob.total_pages) || "";
      renderPdfThumbBatch();
      updateModalPricingCalc();
    });

    $("pdf-thumbs-grid").addEventListener("click", function (ev) {
      if (!ev.target.classList.contains("js-pdf-zoom")) return;
      var p = Number(ev.target.dataset.page);
      $("pdf-large-title").textContent = "Page " + p + " of " + state.editingJob.total_pages;
      $("pdf-large-img").src = "/api/admin/jobs/" + state.editingJob.id + "/preview/pdf/" + p + "?dpi=180";
      $("pdf-thumbs-grid").hidden = true;
      $("pdf-large-preview").hidden = false;
    });

    $("btn-close-large-pdf").addEventListener("click", function () {
      $("pdf-large-preview").hidden = true;
      $("pdf-thumbs-grid").hidden = false;
    });

    $("btn-pdf-prev-batch").addEventListener("click", function () {
      state.pdfBatchStart = Math.max(1, state.pdfBatchStart - state.pdfBatchSize);
      renderPdfThumbBatch();
    });

    $("btn-pdf-next-batch").addEventListener("click", function () {
      if (!state.editingJob) return;
      if (state.pdfBatchStart + state.pdfBatchSize <= state.editingJob.total_pages) {
        state.pdfBatchStart += state.pdfBatchSize;
        renderPdfThumbBatch();
      }
    });

    $("btn-pdf-select-all").addEventListener("click", function () {
      if (!state.editingJob) return;
      state.pdfSelectedSet = new Set();
      for (var i = 1; i <= state.editingJob.total_pages; i++) state.pdfSelectedSet.add(i);
      $("edit-page-range").value = "ALL";
      renderPdfThumbBatch();
      updateModalPricingCalc();
    });

    $("btn-pdf-select-odd").addEventListener("click", function () {
      if (!state.editingJob) return;
      state.pdfSelectedSet = new Set();
      for (var i = 1; i <= state.editingJob.total_pages; i += 2) state.pdfSelectedSet.add(i);
      $("edit-page-range").value = compactPagesString(state.pdfSelectedSet, state.editingJob.total_pages);
      renderPdfThumbBatch();
      updateModalPricingCalc();
    });

    $("btn-pdf-select-even").addEventListener("click", function () {
      if (!state.editingJob) return;
      state.pdfSelectedSet = new Set();
      for (var i = 2; i <= state.editingJob.total_pages; i += 2) state.pdfSelectedSet.add(i);
      if (state.pdfSelectedSet.size === 0) state.pdfSelectedSet.add(1);
      $("edit-page-range").value = compactPagesString(state.pdfSelectedSet, state.editingJob.total_pages);
      renderPdfThumbBatch();
      updateModalPricingCalc();
    });

    // Image Editor controls
    $("btn-img-rot-left").addEventListener("click", function () {
      state.imgRotate = (state.imgRotate + 270) % 360;
      state.imgCrop = null;
      state.imgDirty = true;
      updateCropLabel();
      drawImageCanvas();
    });

    $("btn-img-rot-right").addEventListener("click", function () {
      state.imgRotate = (state.imgRotate + 90) % 360;
      state.imgCrop = null;
      state.imgDirty = true;
      updateCropLabel();
      drawImageCanvas();
    });

    $("btn-img-crop-clear").addEventListener("click", function () {
      state.imgCrop = null;
      state.imgDirty = true;
      updateCropLabel();
      drawImageCanvas();
    });

    $("slider-brightness").addEventListener("input", function () {
      state.imgBrightness = Number($("slider-brightness").value);
      $("val-brightness").textContent = state.imgBrightness + "%";
      state.imgDirty = true;
      drawImageCanvas();
    });

    $("slider-contrast").addEventListener("input", function () {
      state.imgContrast = Number($("slider-contrast").value);
      $("val-contrast").textContent = state.imgContrast + "%";
      state.imgDirty = true;
      drawImageCanvas();
    });

    $("btn-img-reset").addEventListener("click", function () {
      if (!state.editingJob) return;
      apiPost("/api/admin/jobs/" + state.editingJob.id + "/image-edit", { reset: true })
        .then(function () {
          state.imgRotate = 0;
          state.imgBrightness = 100;
          state.imgContrast = 100;
          state.imgCrop = null;
          state.imgDirty = false;
          $("slider-brightness").value = "100";
          $("slider-contrast").value = "100";
          $("val-brightness").textContent = "100%";
          $("val-contrast").textContent = "100%";
          updateCropLabel();
          drawImageCanvas();
          showToast("Image reverted to original.");
          fetchDashboard();
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    $("btn-img-save").addEventListener("click", function () {
      state.imgDirty = true;
      saveImageEditsIfNeeded()
        .then(function () {
          showToast("Image edits saved cleanly.");
          fetchDashboard();
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    // Drag-to-crop on canvas
    var canvas = $("image-editor-canvas");
    function getCanvasPt(ev) {
      var rect = canvas.getBoundingClientRect();
      var scaleX = canvas.width / Math.max(1, rect.width);
      var scaleY = canvas.height / Math.max(1, rect.height);
      return {
        x: Math.max(0, Math.min(canvas.width, (ev.clientX - rect.left) * scaleX)),
        y: Math.max(0, Math.min(canvas.height, (ev.clientY - rect.top) * scaleY))
      };
    }

    canvas.addEventListener("mousedown", function (ev) {
      if (!state.imgObj) return;
      state.dragStart = getCanvasPt(ev);
      state.dragCurrent = state.dragStart;
    });

    window.addEventListener("mousemove", function (ev) {
      if (!state.dragStart) return;
      state.dragCurrent = getCanvasPt(ev);
      drawImageCanvas();
    });

    window.addEventListener("mouseup", function () {
      if (!state.dragStart || !state.dragCurrent) return;
      var x0 = Math.min(state.dragStart.x, state.dragCurrent.x);
      var y0 = Math.min(state.dragStart.y, state.dragCurrent.y);
      var w0 = Math.abs(state.dragCurrent.x - state.dragStart.x);
      var h0 = Math.abs(state.dragCurrent.y - state.dragStart.y);
      state.dragStart = null;
      state.dragCurrent = null;

      if (w0 > 12 && h0 > 12 && canvas.width > 0 && canvas.height > 0) {
        state.imgCrop = {
          x: x0 / canvas.width,
          y: y0 / canvas.height,
          w: w0 / canvas.width,
          h: h0 / canvas.height
        };
        state.imgDirty = true;
        updateCropLabel();
      }
      drawImageCanvas();
    });

    // Save Changes / Save & Approve
    $("btn-modal-save").addEventListener("click", function () {
      if (!state.editingJob) return;
      $("modal-error").hidden = true;
      var payload = gatherModalJobPayload();
      saveImageEditsIfNeeded()
        .then(function () {
          return apiPost("/api/admin/jobs/" + state.editingJob.id + "/update", payload);
        })
        .then(function () {
          showToast("Job #" + state.editingJob.token_number + " updated.");
          $("preview-modal").hidden = true;
          fetchDashboard();
        })
        .catch(function (e) {
          $("modal-error").textContent = e.message;
          $("modal-error").hidden = false;
        });
    });

    $("btn-modal-approve").addEventListener("click", function () {
      if (!state.editingJob) return;
      $("modal-error").hidden = true;
      var payload = gatherModalJobPayload();
      saveImageEditsIfNeeded()
        .then(function () {
          return apiPost("/api/admin/jobs/" + state.editingJob.id + "/approve", payload);
        })
        .then(function (d) {
          showToast("Approved #" + d.job.token_number + " -> " + d.job.assigned_printer + "; confirm printer properties to print.");
          $("preview-modal").hidden = true;
          fetchDashboard();
        })
        .catch(function (e) {
          $("modal-error").textContent = e.message;
          $("modal-error").hidden = false;
        });
    });

    // Settings Modal
    $("btn-settings-modal").addEventListener("click", function () {
      if (!state.dashboard) return;
      var s = state.dashboard.settings;
      $("set-shop-name").value = s.shop_name || "City Computer";
      $("set-shop-logo").value = "";
      renderShopLogo(!!s.has_shop_logo);
      $("set-bw-rate").value = s.bw_rate || "2";
      $("set-color-rate").value = s.color_rate || "5";
      $("set-cooldown").value = s.cooldown_seconds || "180";
      $("set-autodelete").value = s.auto_delete_minutes || "60";
      $("set-auto-delete-enabled").checked = !!s.auto_delete_enabled;
      $("set-autodelete").disabled = !s.auto_delete_enabled;
      $("set-upload-directory").value = s.upload_directory || "";
      $("set-photo-directory").value = s.photo_upload_directory || "";
      $("set-start-with-windows").checked = !!s.start_with_windows;
      $("set-allow-remote").checked = !!s.allow_remote_admin;
      $("set-admin-pin").value = "";
      renderManagePrinters(state.dashboard.all_printers);
      $("settings-modal").hidden = false;
    });

    $("btn-manage-printers").addEventListener("click", function () {
      $("btn-settings-modal").click();
      $("settings-printers-list").scrollIntoView({ behavior: "smooth", block: "nearest" });
    });

    $("btn-close-settings").addEventListener("click", function () { $("settings-modal").hidden = true; });
    $("btn-cancel-settings").addEventListener("click", function () { $("settings-modal").hidden = true; });

    $("set-auto-delete-enabled").addEventListener("change", function () {
      $("set-autodelete").disabled = !this.checked;
    });

    $("btn-browse-upload-directory").addEventListener("click", function () {
      fetch("/api/admin/select-upload-directory", { method: "POST" })
        .then(function (response) {
          return response.json().then(function (data) {
            if (!response.ok) throw new Error((data && data.error) || "Could not choose upload folder.");
            return data;
          });
        })
        .then(function (data) {
          if (data.directory) $("set-upload-directory").value = data.directory;
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    $("btn-save-settings").addEventListener("click", function () {
      var payload = {
        shop_name: $("set-shop-name").value.trim(),
        bw_rate: $("set-bw-rate").value,
        color_rate: $("set-color-rate").value,
        cooldown_seconds: $("set-cooldown").value,
        auto_delete_minutes: $("set-autodelete").value,
        auto_delete_enabled: $("set-auto-delete-enabled").checked,
        upload_directory: $("set-upload-directory").value,
        start_with_windows: $("set-start-with-windows").checked,
        allow_remote_admin: $("set-allow-remote").checked
      };
      var pin = $("set-admin-pin").value.trim();
      if (pin) payload.admin_pin = pin;
      var logo = $("set-shop-logo").files[0];

      apiPost("/api/admin/settings", payload)
        .then(function () {
          if (!logo) return null;
          var formData = new FormData();
          formData.append("logo", logo, logo.name);
          return fetch("/api/admin/shop-logo", { method: "POST", body: formData })
            .then(function (response) {
              return response.json().then(function (data) {
                if (!response.ok) throw new Error((data && data.error) || "Logo upload failed.");
                return data;
              });
            });
        })
        .then(function () {
          $("settings-modal").hidden = true;
          showToast("Shop settings saved.");
          fetchDashboard();
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    $("btn-remove-shop-logo").addEventListener("click", function () {
      fetch("/api/admin/shop-logo", { method: "DELETE" })
        .then(function (response) {
          return response.json().then(function (data) {
            if (!response.ok) throw new Error((data && data.error) || "Could not remove logo.");
            return data;
          });
        })
        .then(function () {
          $("set-shop-logo").value = "";
          if (state.dashboard) state.dashboard.settings.has_shop_logo = false;
          renderShopLogo(false);
          showToast("Shop logo removed.");
        })
        .catch(function (e) { showToast(e.message, true); });
    });

    // Cooldowns Modal
    $("btn-cooldowns-modal").addEventListener("click", function () {
      renderCooldownsModal();
      $("cooldowns-modal").hidden = false;
    });
    $("btn-close-cooldowns").addEventListener("click", function () { $("cooldowns-modal").hidden = true; });

    $("btn-reset-all-cooldowns").addEventListener("click", function () {
      apiPost("/api/admin/rate-limit/reset", { all: true })
        .then(function () {
          showToast("All customer cooldowns cleared.");
          fetchDashboard();
          $("cooldowns-modal").hidden = true;
        });
    });

    $("cooldowns-list").addEventListener("click", function (ev) {
      var btn = ev.target.closest(".js-reset-single-cooldown");
      if (!btn) return;
      var payload = btn.dataset.kind === "IP"
        ? { client_ip: btn.dataset.val }
        : { device_id: btn.dataset.val };
      apiPost("/api/admin/rate-limit/reset", payload).then(function () {
        showToast("Cooldown reset for " + btn.dataset.val);
        fetchDashboard();
        setTimeout(renderCooldownsModal, 250);
      });
    });

    // Reports Modal
    $("btn-reports-modal").addEventListener("click", function () {
      var list = (state.dashboard && state.dashboard.reports) || [];
      $("reports-list").innerHTML = list.length === 0
        ? '<p class="muted">No Excel reports generated yet.</p>'
        : list.map(function (r) {
            return (
              '<div class="list-item-row">' +
                '<div><strong>' + escapeHtml(r.filename) + '</strong><div class="time-sub">Updated ' + escapeHtml(r.modified_at) + '</div></div>' +
                '<a href="/api/admin/reports/download/' + encodeURIComponent(r.filename) + '" class="btn btn-xs btn-success">Download .xlsx</a>' +
              '</div>'
            );
          }).join("");
      $("reports-modal").hidden = false;
    });
    $("btn-close-reports").addEventListener("click", function () { $("reports-modal").hidden = true; });
  }

  function renderCooldownsModal() {
    var list = (state.dashboard && state.dashboard.cooldowns) || [];
    $("cooldowns-list").innerHTML = list.length === 0
      ? '<p class="muted">No users are currently in cooldown.</p>'
      : list.map(function (c) {
          return (
            '<div class="list-item-row">' +
              '<div>' +
                '<strong>' + escapeHtml(c.kind) + ': ' + escapeHtml(c.value) + '</strong>' +
                '<div class="time-sub">Last Token: #' + (c.last_token_number || "-") + ' · Remaining: ' + formatMMSS(c.remaining_seconds) + '</div>' +
              '</div>' +
              '<button type="button" class="btn btn-xs btn-primary js-reset-single-cooldown" data-kind="' + escapeHtml(c.kind) + '" data-val="' + escapeHtml(c.value) + '">Reset</button>' +
            '</div>'
          );
        }).join("");
  }

  // Boot
  bindEvents();
  fetchDashboard();
  state.pollTimer = setInterval(fetchDashboard, 2500);
})();
