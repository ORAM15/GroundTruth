/* PDF loves me tools (issue #108). Everything runs in this tab:
 * files are read with File.arrayBuffer() and processed with the
 * vendored pdf-lib / PDF.js. No fetch/XHR uploads file data
 * anywhere; the only network loads are this page's own static
 * assets. User strings render via textContent only. */
(function () {
  "use strict";
  var Core = window.GTPdfCore;
  var PDFLib = window.PDFLib;

  /* ---------- theme toggle (shared gt-theme key) ---------- */
  var toggle = document.getElementById("theme-toggle");
  function syncToggle() {
    var theme = document.documentElement.getAttribute("data-theme") || "dark";
    toggle.textContent = theme === "dark" ? "Light theme" : "Dark theme";
    toggle.setAttribute("aria-label", theme === "dark" ? "Switch to light theme" : "Switch to dark theme");
  }
  toggle.addEventListener("click", function () {
    var next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    document.documentElement.style.colorScheme = next;
    try { window.localStorage.setItem("gt-theme", next); } catch (e) { /* private mode */ }
    syncToggle();
  });
  syncToggle();

  /* ---------- tool catalogue (own words, generic names) ---------- */
  var TOOLS = [
    { id: "merge", icon: "MERGE", name: "Merge PDF", kind: "pdf", multiple: true, min: 2,
      blurb: "Combine several PDFs into one, in the order you choose.",
      runLabel: "Merge PDFs" },
    { id: "split", icon: "SPLIT", name: "Split / Extract pages", kind: "pdf", multiple: false, min: 1,
      blurb: "Pull the pages you name — like 1-3,5 — into a new PDF.",
      runLabel: "Extract pages" },
    { id: "remove", icon: "REMOVE", name: "Remove pages", kind: "pdf", multiple: false, min: 1,
      blurb: "Delete the pages you name and keep the rest.",
      runLabel: "Remove pages" },
    { id: "organize", icon: "ORDER", name: "Organize pages", kind: "pdf", multiple: false, min: 1,
      blurb: "Reorder or drop pages visually, then save the new order.",
      runLabel: "Save new order" },
    { id: "rotate", icon: "ROTATE", name: "Rotate PDF", kind: "pdf", multiple: false, min: 1,
      blurb: "Turn all pages, or only the ones you name, by 90, 180, or 270 degrees.",
      runLabel: "Rotate pages" },
    { id: "image-to-pdf", icon: "IMG→PDF", name: "Image to PDF", kind: "image", multiple: true, min: 1,
      blurb: "Turn JPG or PNG images into a PDF, one image per page.",
      runLabel: "Create PDF" },
    { id: "pdf-to-jpg", icon: "PDF→JPG", name: "PDF to JPG", kind: "pdf", multiple: false, min: 1,
      blurb: "Render pages as JPG images — one file, or a ZIP for many pages.",
      runLabel: "Convert to JPG" },
    { id: "page-numbers", icon: "1 2 3", name: "Add page numbers", kind: "pdf", multiple: false, min: 1,
      blurb: "Stamp page numbers where you want them, starting where you say.",
      runLabel: "Add numbers" },
    { id: "watermark", icon: "MARK", name: "Add watermark", kind: "pdf", multiple: false, min: 1,
      blurb: "Lay a translucent text mark over every page, once or tiled.",
      runLabel: "Add watermark" },
    { id: "crop", icon: "CROP", name: "Crop PDF", kind: "pdf", multiple: false, min: 1,
      blurb: "Trim margins from each side of all pages, or only some.",
      runLabel: "Crop pages" }
  ];

  var state = {
    tool: null,
    files: [],        // {file, name, size, kind, bytes, pageCount, width, height}
    pageOrder: [],    // organize: 1-based page numbers in display order
    resultUrl: null,
    running: false,
    intaking: false
  };

  var grid = document.getElementById("tool-grid");
  var panel = document.getElementById("tool-panel");
  var title = document.getElementById("tool-title");
  var blurb = document.getElementById("tool-blurb");
  var input = document.getElementById("plm-file-input");
  var dropzone = document.getElementById("plm-dropzone");
  var dropText = document.getElementById("plm-dropzone-text");
  var fileList = document.getElementById("plm-file-list");
  var pageEditor = document.getElementById("plm-page-editor");
  var optionsBox = document.getElementById("plm-options");
  var runBtn = document.getElementById("plm-run");
  var status = document.getElementById("plm-status");
  var progress = document.getElementById("plm-progress");
  var progressBar = document.getElementById("plm-progress-bar");
  var errorBox = document.getElementById("plm-error");
  var resultBox = document.getElementById("plm-result");

  /* Errors we wrote for users; anything else gets a generic
   * plain-words message instead of raw library text. */
  function plainError(message) {
    var err = new Error(message);
    err.plain = true;
    return err;
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = !message;
  }
  function setStatus(text) { status.textContent = text || ""; }
  function setProgress(fraction) {
    if (fraction == null) { progress.hidden = true; progressBar.style.width = "0%"; return; }
    progress.hidden = false;
    progressBar.style.width = Math.round(Math.max(0, Math.min(1, fraction)) * 100) + "%";
  }
  function tick() { return new Promise(function (r) { setTimeout(r, 0); }); }

  function fmtSize(bytes) {
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  }

  /* ---------- tool grid ---------- */
  TOOLS.forEach(function (tool) {
    var card = el("button", "plm-card");
    card.type = "button";
    card.setAttribute("aria-pressed", "false");
    card.dataset.tool = tool.id;
    card.appendChild(el("span", "plm-card-icon", tool.icon));
    card.appendChild(el("span", "plm-card-name", tool.name));
    card.appendChild(el("span", "plm-card-blurb", tool.blurb));
    card.addEventListener("click", function () { selectTool(tool, true); });
    grid.appendChild(card);
  });

  document.getElementById("tool-close").addEventListener("click", function () {
    if (state.running || state.intaking) return;
    panel.hidden = true;
    grid.querySelectorAll(".plm-card").forEach(function (c) { c.setAttribute("aria-pressed", "false"); });
    state.tool = null;
    if (window.history && history.replaceState) history.replaceState(null, "", location.pathname);
    grid.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  function selectTool(tool, scroll) {
    if (state.running || state.intaking) return;
    state.tool = tool;
    state.files = [];
    state.pageOrder = [];
    grid.querySelectorAll(".plm-card").forEach(function (c) {
      c.setAttribute("aria-pressed", c.dataset.tool === tool.id ? "true" : "false");
    });
    title.textContent = tool.name;
    blurb.textContent = tool.blurb + " Files stay in your browser — nothing uploads.";
    runBtn.textContent = tool.runLabel;
    input.accept = tool.kind === "image" ? "image/jpeg,image/png,.jpg,.jpeg,.png" : "application/pdf,.pdf";
    input.multiple = tool.multiple;
    dropText.textContent = tool.kind === "image"
      ? "Drop JPG or PNG images here, or choose images"
      : (tool.multiple ? "Drop PDFs here, or choose PDFs" : "Drop a PDF here, or choose a PDF");
    buildOptions(tool);
    renderFiles();
    showError("");
    setStatus("");
    setProgress(null);
    clearResult();
    panel.hidden = false;
    if (window.history && history.replaceState) history.replaceState(null, "", "#" + tool.id);
    if (scroll) panel.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  /* ---------- options per tool ---------- */
  function field(labelText, control) {
    var wrap = el("label", "plm-field");
    wrap.appendChild(el("span", null, labelText));
    wrap.appendChild(control);
    return wrap;
  }
  function textInput(id, placeholder, value) {
    var i = el("input"); i.type = "text"; i.id = id; i.placeholder = placeholder || "";
    if (value != null) i.value = value;
    return i;
  }
  function numberInput(id, value, min, max, step) {
    var i = el("input"); i.type = "number"; i.id = id; i.value = value;
    if (min != null) i.min = min;
    if (max != null) i.max = max;
    if (step != null) i.step = step;
    return i;
  }
  function selectInput(id, pairs, value) {
    var s = el("select"); s.id = id;
    pairs.forEach(function (pair) {
      var o = el("option", null, pair[1]); o.value = pair[0];
      if (pair[0] === value) o.selected = true;
      s.appendChild(o);
    });
    return s;
  }
  function checkInput(id, labelText, checked) {
    var wrap = el("label", "plm-check");
    var i = el("input"); i.type = "checkbox"; i.id = id; i.checked = !!checked;
    wrap.appendChild(i);
    wrap.appendChild(el("span", null, labelText));
    return wrap;
  }
  function opt(id) { var n = document.getElementById(id); return n ? n.value : ""; }
  function optNum(id, fallback, min, max) {
    return Core.clamp(parseFloat(opt(id)), min, max, fallback);
  }

  function buildOptions(tool) {
    optionsBox.replaceChildren();
    var add = function (node) { optionsBox.appendChild(node); };
    if (tool.id === "split") {
      add(field("Pages to extract (like 1-3,5)", textInput("opt-pages", "1-3,5")));
    } else if (tool.id === "remove") {
      add(field("Pages to remove (like 2,4-6)", textInput("opt-pages", "2,4-6")));
    } else if (tool.id === "rotate") {
      add(field("Turn by", selectInput("opt-angle",
        [["90", "90° clockwise"], ["180", "180°"], ["270", "270° clockwise"]], "90")));
      add(field("Pages (blank = all, or like 1,3-5)", textInput("opt-pages", "All pages")));
    } else if (tool.id === "image-to-pdf") {
      add(field("Page size", selectInput("opt-size",
        [["a4", "A4"], ["letter", "Letter"], ["a5", "A5"], ["fit", "Fit each image"]], "a4")));
      add(field("Orientation", selectInput("opt-orientation",
        [["auto", "Auto (match image)"], ["portrait", "Portrait"], ["landscape", "Landscape"]], "auto")));
      add(field("Margin (mm)", numberInput("opt-margin", 10, 0, 50, 1)));
    } else if (tool.id === "pdf-to-jpg") {
      add(field("Pages (blank = all, or like 1-3)", textInput("opt-pages", "All pages")));
      add(field("Scale", selectInput("opt-scale",
        [["1", "1× (screen)"], ["1.5", "1.5×"], ["2", "2× (sharp)"], ["3", "3× (print)"]], "2")));
      var quality = el("input"); quality.type = "range"; quality.id = "opt-quality";
      quality.min = "40"; quality.max = "100"; quality.value = "90";
      add(field("JPG quality", quality));
    } else if (tool.id === "page-numbers") {
      add(field("Position", selectInput("opt-position", [
        ["bottom-center", "Bottom centre"], ["bottom-right", "Bottom right"],
        ["bottom-left", "Bottom left"], ["top-center", "Top centre"],
        ["top-right", "Top right"], ["top-left", "Top left"]], "bottom-center")));
      add(field("Format", selectInput("opt-format",
        [["n", "1"], ["page-n", "Page 1"], ["n-of-total", "1 / 10"]], "n")));
      add(field("Start numbering at", numberInput("opt-start", 1, 0, 100000, 1)));
      add(field("Text size", numberInput("opt-fontsize", 11, 6, 36, 1)));
    } else if (tool.id === "watermark") {
      add(field("Watermark text", textInput("opt-text", "DRAFT", "DRAFT")));
      var opacity = el("input"); opacity.type = "range"; opacity.id = "opt-opacity";
      opacity.min = "5"; opacity.max = "80"; opacity.value = "25";
      add(field("Opacity", opacity));
      add(field("Angle (degrees)", numberInput("opt-angle", 45, -90, 90, 5)));
      add(field("Text size", numberInput("opt-fontsize", 48, 10, 140, 2)));
      add(checkInput("opt-tiled", "Tile it across the page", false));
    } else if (tool.id === "crop") {
      add(field("Trim left (mm)", numberInput("opt-left", 10, 0, 200, 1)));
      add(field("Trim right (mm)", numberInput("opt-right", 10, 0, 200, 1)));
      add(field("Trim top (mm)", numberInput("opt-top", 10, 0, 200, 1)));
      add(field("Trim bottom (mm)", numberInput("opt-bottom", 10, 0, 200, 1)));
      add(field("Pages (blank = all, or like 1,3-5)", textInput("opt-pages", "All pages")));
    }
  }

  /* ---------- file intake ---------- */
  function plainLoadError(err, name) {
    var msg = String(err && err.message || err || "");
    if (/encrypt/i.test(msg)) {
      return "“" + name + "” is password-protected, so this tool cannot open it yet. Remove the password in the app that created it, then try again.";
    }
    return "“" + name + "” could not be read as a PDF. It may be damaged, or not really a PDF.";
  }

  async function addFiles(fileArray) {
    if (!state.tool || state.running || state.intaking) return;
    state.intaking = true;
    try {
      await addFilesLocked(fileArray);
    } finally {
      state.intaking = false;
      renderFiles();
    }
  }

  async function addFilesLocked(fileArray) {
    showError("");
    var incoming = Array.prototype.slice.call(fileArray);
    if (!state.tool.multiple) incoming = incoming.slice(0, 1);
    var sizes = state.files.map(function (f) { return f.size; })
      .concat(incoming.map(function (f) { return f.size; }));
    var guard = Core.sizeGuardError(sizes);
    if (guard) { showError(guard); return; }

    for (var i = 0; i < incoming.length; i++) {
      var file = incoming[i];
      try {
        var bytes = new Uint8Array(await file.arrayBuffer());
        if (state.tool.kind === "image") {
          var isPng = bytes[0] === 0x89 && bytes[1] === 0x50;
          var isJpg = bytes[0] === 0xff && bytes[1] === 0xd8;
          if (!isPng && !isJpg) {
            showError("“" + file.name + "” is not a JPG or PNG image.");
            continue;
          }
          // Honour EXIF orientation (phone photos) by decoding
          // oriented and re-encoding; embedding raw JPEG bytes
          // would lay portrait photos sideways.
          var bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
          if (bitmap.width > 12000 || bitmap.height > 12000 ||
              bitmap.width * bitmap.height > 80000000) {
            bitmap.close();
            showError("“" + file.name + "” is extremely large (" + bitmap.width + "×" +
              bitmap.height + "). Resize it smaller, then try again.");
            continue;
          }
          var canvas = document.createElement("canvas");
          canvas.width = bitmap.width;
          canvas.height = bitmap.height;
          canvas.getContext("2d").drawImage(bitmap, 0, 0);
          var oriented = await new Promise(function (resolve) {
            canvas.toBlob(resolve, isPng ? "image/png" : "image/jpeg", 0.92);
          });
          var entry = { file: file, name: file.name, size: file.size, kind: "image",
            bytes: oriented ? new Uint8Array(await oriented.arrayBuffer()) : bytes,
            imageType: isPng ? "png" : "jpg",
            width: bitmap.width, height: bitmap.height };
          bitmap.close();
          if (!state.tool.multiple) state.files = [entry]; else state.files.push(entry);
        } else {
          var doc = await PDFLib.PDFDocument.load(bytes);
          var count = doc.getPageCount();
          if (count === 0) {
            showError("“" + file.name + "” has no pages, so there is nothing to work on.");
            continue;
          }
          if (count > Core.MAX_PAGES) {
            showError("“" + file.name + "” has " + count + " pages — over the 2,000-page in-browser limit.");
            continue;
          }
          var pdfEntry = { file: file, name: file.name, size: file.size, kind: "pdf",
            bytes: bytes, pageCount: count };
          if (!state.tool.multiple) state.files = [pdfEntry]; else state.files.push(pdfEntry);
        }
      } catch (err) {
        showError(state.tool.kind === "image"
          ? "“" + file.name + "” could not be read as an image. It may be damaged."
          : plainLoadError(err, file.name));
      }
    }
    if (state.tool.id === "organize" && state.files.length) {
      state.pageOrder = [];
      for (var p = 1; p <= state.files[0].pageCount; p++) state.pageOrder.push(p);
    }
    renderFiles();
  }

  input.addEventListener("change", function () {
    addFiles(input.files);
    input.value = "";
  });
  ["dragenter", "dragover"].forEach(function (type) {
    dropzone.addEventListener(type, function (e) {
      e.preventDefault(); dropzone.classList.add("drag-over");
    });
  });
  ["dragleave", "drop"].forEach(function (type) {
    dropzone.addEventListener(type, function (e) {
      e.preventDefault(); dropzone.classList.remove("drag-over");
    });
  });
  dropzone.addEventListener("drop", function (e) {
    if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  });

  function miniButton(label, aria, disabled, onClick) {
    var b = el("button", "plm-mini", label);
    b.type = "button";
    b.setAttribute("aria-label", aria);
    b.disabled = !!disabled;
    b.addEventListener("click", onClick);
    return b;
  }

  function renderFiles() {
    fileList.replaceChildren();
    state.files.forEach(function (entry, index) {
      var li = el("li", "plm-file");
      li.appendChild(el("span", "plm-file-name", entry.name));
      li.appendChild(el("span", "plm-file-meta",
        entry.kind === "pdf"
          ? entry.pageCount + (entry.pageCount === 1 ? " page" : " pages") + " · " + fmtSize(entry.size)
          : entry.width + "×" + entry.height + " · " + fmtSize(entry.size)));
      var actions = el("span", "plm-file-actions");
      if (state.tool && state.tool.multiple) {
        actions.appendChild(miniButton("↑", "Move " + entry.name + " up", index === 0, function () {
          state.files = Core.moveItem(state.files, index, index - 1); renderFiles();
        }));
        actions.appendChild(miniButton("↓", "Move " + entry.name + " down",
          index === state.files.length - 1, function () {
            state.files = Core.moveItem(state.files, index, index + 1); renderFiles();
          }));
      }
      actions.appendChild(miniButton("Remove", "Remove " + entry.name, false, function () {
        state.files.splice(index, 1);
        if (state.tool.id === "organize") state.pageOrder = [];
        renderFiles();
      }));
      li.appendChild(actions);
      fileList.appendChild(li);
    });
    renderPageEditor();
    updateRunState();
  }

  function renderPageEditor() {
    pageEditor.replaceChildren();
    if (!state.tool || state.tool.id !== "organize" || !state.files.length) return;
    pageEditor.appendChild(el("p", "plm-page-note",
      "Pages in the order they will be saved. Move or drop pages, then run the tool."));
    var wrap = el("div", "plm-pages");
    if (state.pageOrder.length > 200) {
      pageEditor.appendChild(el("p", "plm-page-note",
        "Showing the first 200 pages for reordering; all " + state.pageOrder.length +
        " pages are saved in order."));
    }
    state.pageOrder.slice(0, 200).forEach(function (page, index) {
      var chip = el("div", "plm-page-chip");
      chip.appendChild(el("span", "plm-page-label", "Page " + page));
      var actions = el("span", "plm-file-actions");
      actions.appendChild(miniButton("←", "Move page " + page + " earlier", index === 0, function () {
        state.pageOrder = Core.moveItem(state.pageOrder, index, index - 1); renderFiles();
      }));
      actions.appendChild(miniButton("→", "Move page " + page + " later",
        index === state.pageOrder.length - 1, function () {
          state.pageOrder = Core.moveItem(state.pageOrder, index, index + 1); renderFiles();
        }));
      actions.appendChild(miniButton("✕", "Drop page " + page, state.pageOrder.length === 1, function () {
        state.pageOrder.splice(index, 1); renderFiles();
      }));
      chip.appendChild(actions);
      wrap.appendChild(chip);
    });
    pageEditor.appendChild(wrap);
  }

  function updateRunState() {
    runBtn.disabled = state.running || !state.tool || state.files.length < state.tool.min ||
      (state.tool.id === "organize" && state.pageOrder.length === 0);
    if (state.tool && state.files.length && state.files.length < state.tool.min) {
      setStatus("Add at least " + state.tool.min + " files for this tool.");
    } else if (!state.running) {
      setStatus(state.files.length ? "Ready — runs in your browser." : "");
    }
  }

  function clearResult() {
    if (state.resultUrl) { URL.revokeObjectURL(state.resultUrl); state.resultUrl = null; }
    resultBox.replaceChildren();
    resultBox.hidden = true;
  }

  function showResult(blob, filename, note) {
    clearResult();
    state.resultUrl = URL.createObjectURL(blob);
    resultBox.appendChild(el("p", null, note));
    var a = el("a", "plm-download", "Download " + filename);
    a.href = state.resultUrl;
    a.download = filename;
    resultBox.appendChild(a);
    resultBox.hidden = false;
  }

  /* ---------- PDF operations (pdf-lib) ---------- */
  function loadDoc(entry) { return PDFLib.PDFDocument.load(entry.bytes); }

  async function copyPagesInto(out, entry, pages1Based, onPage) {
    var src = await loadDoc(entry);
    var indices = pages1Based.map(function (p) { return p - 1; });
    var copied = await out.copyPages(src, indices);
    copied.forEach(function (page, i) {
      out.addPage(page);
      if (onPage) onPage(i + 1, copied.length);
    });
    return out;
  }

  function selectedPages(pageCount, required) {
    var text = opt("opt-pages").trim();
    if (!text) {
      if (required) throw plainError("Type the pages first, like 1-3,5.");
      var all = [];
      for (var p = 1; p <= pageCount; p++) all.push(p);
      return all;
    }
    var parsed = Core.parsePageRanges(text, pageCount);
    if (parsed.error) throw plainError(parsed.error);
    return parsed.pages;
  }

  function outputName(suffix, extension) {
    var first = state.files[0] ? state.files[0].name : "document";
    return Core.outputFilename(first, suffix, extension);
  }

  async function savePdf(doc, suffix, note) {
    var bytes = await doc.save();
    var name = outputName(suffix, ".pdf");
    showResult(new Blob([bytes], { type: "application/pdf" }), name,
      note + " (" + fmtSize(bytes.length) + "). Made in your browser — nothing was uploaded.");
  }

  var RUNNERS = {
    "merge": async function () {
      var out = await PDFLib.PDFDocument.create();
      var totalPages = state.files.reduce(function (s, f) { return s + f.pageCount; }, 0);
      if (totalPages > Core.MAX_PAGES) {
        throw plainError("Together these PDFs have " + totalPages + " pages — over the " +
          "2,000-page in-browser limit. Merge fewer files at a time.");
      }
      var done = 0;
      for (var i = 0; i < state.files.length; i++) {
        var entry = state.files[i];
        var pages = [];
        for (var p = 1; p <= entry.pageCount; p++) pages.push(p);
        await copyPagesInto(out, entry, pages, function () {
          done++; setProgress(done / totalPages);
        });
        setStatus("Merged " + (i + 1) + " of " + state.files.length + " files…");
        await tick();
      }
      await savePdf(out, "-merged", "Merged " + state.files.length + " PDFs into " + totalPages + " pages.");
    },
    "split": async function () {
      var entry = state.files[0];
      var pages = selectedPages(entry.pageCount, true);
      var out = await PDFLib.PDFDocument.create();
      await copyPagesInto(out, entry, pages, function (d, t) { setProgress(d / t); });
      await savePdf(out, "-pages", "Extracted " + pages.length + (pages.length === 1 ? " page." : " pages."));
    },
    "remove": async function () {
      var entry = state.files[0];
      var remove = selectedPages(entry.pageCount, true);
      var kept = Core.keptPages(entry.pageCount, remove);
      if (!kept.length) throw plainError("That would remove every page. Keep at least one.");
      var out = await PDFLib.PDFDocument.create();
      await copyPagesInto(out, entry, kept, function (d, t) { setProgress(d / t); });
      await savePdf(out, "-trimmed", "Removed " + remove.length + " page(s); " + kept.length + " remain.");
    },
    "organize": async function () {
      var entry = state.files[0];
      var out = await PDFLib.PDFDocument.create();
      await copyPagesInto(out, entry, state.pageOrder, function (d, t) { setProgress(d / t); });
      await savePdf(out, "-organized", "Saved " + state.pageOrder.length + " pages in your new order.");
    },
    "rotate": async function () {
      var entry = state.files[0];
      var angle = parseInt(opt("opt-angle"), 10) || 90;
      var pages = selectedPages(entry.pageCount, false);
      var doc = await loadDoc(entry);
      pages.forEach(function (p, i) {
        var page = doc.getPage(p - 1);
        var current = page.getRotation().angle || 0;
        page.setRotation(PDFLib.degrees((current + angle) % 360));
        setProgress((i + 1) / pages.length);
      });
      await savePdf(doc, "-rotated", "Rotated " + pages.length + " page(s) by " + angle + "°.");
    },
    "image-to-pdf": async function () {
      var out = await PDFLib.PDFDocument.create();
      var size = opt("opt-size");
      var orientation = opt("opt-orientation");
      var margin = optNum("opt-margin", 10, 0, 50) * 2.83465;
      for (var i = 0; i < state.files.length; i++) {
        var entry = state.files[i];
        var image = entry.imageType === "png"
          ? await out.embedPng(entry.bytes)
          : await out.embedJpg(entry.bytes);
        var layout = Core.imagePageLayout(image.width, image.height, size, orientation, margin);
        var page = out.addPage([layout.pageWidth, layout.pageHeight]);
        page.drawImage(image, { x: layout.x, y: layout.y, width: layout.width, height: layout.height });
        setProgress((i + 1) / state.files.length);
        setStatus("Placed image " + (i + 1) + " of " + state.files.length + "…");
        await tick();
      }
      await savePdf(out, "", "Created a " + state.files.length + "-page PDF from your images.");
    },
    "pdf-to-jpg": async function () {
      var entry = state.files[0];
      var pages = selectedPages(entry.pageCount, false);
      if (pages.length > 200) {
        throw plainError("That is " + pages.length + " pages. Convert at most 200 pages " +
          "at a time so your browser does not run out of memory — name a range like 1-200.");
      }
      var scale = parseFloat(opt("opt-scale")) || 2;
      var quality = (parseInt(opt("opt-quality"), 10) || 90) / 100;
      setStatus("Loading the page renderer…");
      var pdfjs = await import("/static/vendor/pdf.min.mjs");
      pdfjs.GlobalWorkerOptions.workerSrc = "/static/vendor/pdf.worker.min.mjs";
      var pdf = await pdfjs.getDocument({
        data: entry.bytes.slice(),
        cMapUrl: "/static/vendor/cmaps/",
        cMapPacked: true,
        standardFontDataUrl: "/static/vendor/standard_fonts/",
        isEvalSupported: false
      }).promise;
      var entries = [];
      try {
        for (var i = 0; i < pages.length; i++) {
          var page = await pdf.getPage(pages[i]);
          var viewport = page.getViewport({ scale: scale });
          // Canvas memory guard: cap at ~40 megapixels per page.
          var pixels = viewport.width * viewport.height;
          if (pixels > 40000000) {
            viewport = page.getViewport({ scale: scale * Math.sqrt(40000000 / pixels) });
          }
          var canvas = document.createElement("canvas");
          canvas.width = Math.ceil(viewport.width);
          canvas.height = Math.ceil(viewport.height);
          var ctx = canvas.getContext("2d");
          ctx.fillStyle = "#ffffff";
          ctx.fillRect(0, 0, canvas.width, canvas.height);
          await page.render({ canvasContext: ctx, viewport: viewport }).promise;
          var blob = await new Promise(function (resolve) {
            canvas.toBlob(resolve, "image/jpeg", quality);
          });
          if (!blob) throw plainError("Page " + pages[i] + " could not be rendered as a JPG.");
          entries.push({
            name: Core.outputFilename(entry.name, "-page-" + pages[i], ".jpg"),
            data: new Uint8Array(await blob.arrayBuffer())
          });
          setProgress((i + 1) / pages.length);
          setStatus("Rendered page " + pages[i] + " (" + (i + 1) + " of " + pages.length + ")…");
          await tick();
        }
      } finally {
        await pdf.destroy();
      }
      if (entries.length === 1) {
        showResult(new Blob([entries[0].data], { type: "image/jpeg" }), entries[0].name,
          "Rendered 1 page as JPG. Made in your browser — nothing was uploaded.");
      } else {
        var zip = Core.zipStore(entries);
        var zipName = outputName("-jpg-pages", ".zip");
        showResult(new Blob([zip], { type: "application/zip" }), zipName,
          "Rendered " + entries.length + " pages as JPGs in one ZIP (" + fmtSize(zip.length) +
          "). Made in your browser — nothing was uploaded.");
      }
    },
    "page-numbers": async function () {
      var entry = state.files[0];
      var doc = await loadDoc(entry);
      var font = await doc.embedFont(PDFLib.StandardFonts.Helvetica);
      var position = opt("opt-position");
      var format = opt("opt-format");
      var start = Math.round(optNum("opt-start", 1, 0, 100000));
      var fontSize = optNum("opt-fontsize", 11, 6, 36);
      var total = doc.getPageCount();
      doc.getPages().forEach(function (page, i) {
        var label = Core.formatPageNumber(format, start + i, start + total - 1);
        // Visual space: respect crop box origin and /Rotate so the
        // number lands where the reader sees it, upright.
        var box = page.getCropBox();
        var rotation = page.getRotation().angle || 0;
        var visual = Core.visualSize(box, rotation);
        var anchor = Core.pageNumberAnchor(position, visual.width, visual.height,
          font.widthOfTextAtSize(label, fontSize), fontSize, 36);
        var point = Core.visualToPdf(anchor.x, anchor.y, box, rotation);
        page.drawText(label, { x: point.x, y: point.y, size: fontSize, font: font,
          rotate: PDFLib.degrees(rotation),
          color: PDFLib.rgb(0.25, 0.25, 0.25) });
        setProgress((i + 1) / total);
      });
      await savePdf(doc, "-numbered", "Numbered " + total + " pages starting at " + start + ".");
    },
    "watermark": async function () {
      var entry = state.files[0];
      var text = opt("opt-text").trim();
      if (!text) throw plainError("Type the watermark text first.");
      var doc = await loadDoc(entry);
      var font = await doc.embedFont(PDFLib.StandardFonts.HelveticaBold);
      var opacity = (parseInt(opt("opt-opacity"), 10) || 25) / 100;
      var angle = optNum("opt-angle", 45, -90, 90);
      var fontSize = optNum("opt-fontsize", 48, 10, 140);
      var tiled = document.getElementById("opt-tiled").checked;
      try { font.encodeText(text); } catch (e) {
        throw plainError("Watermark text can use plain letters, numbers, and punctuation for now — some characters are not supported yet.");
      }
      var textWidth = font.widthOfTextAtSize(text, fontSize);
      var rad = angle * Math.PI / 180;
      var total = doc.getPageCount();
      doc.getPages().forEach(function (page, i) {
        var box = page.getCropBox();
        var rotation = page.getRotation().angle || 0;
        var visual = Core.visualSize(box, rotation);
        Core.watermarkCentres(visual.width, visual.height, tiled).forEach(function (centre) {
          // Anchor in visual space, then map into PDF space; text
          // rotation adds the page rotation so it reads at the
          // chosen angle on the displayed page.
          var vx = centre.x - (textWidth / 2) * Math.cos(rad) + (fontSize / 2) * Math.sin(rad);
          var vy = centre.y - (textWidth / 2) * Math.sin(rad) - (fontSize / 2) * Math.cos(rad);
          var point = Core.visualToPdf(vx, vy, box, rotation);
          page.drawText(text, {
            x: point.x, y: point.y,
            size: fontSize, font: font, opacity: opacity,
            rotate: PDFLib.degrees(angle + rotation), color: PDFLib.rgb(0.45, 0.45, 0.5)
          });
        });
        setProgress((i + 1) / total);
      });
      await savePdf(doc, "-watermarked", "Watermarked " + total + " pages.");
    },
    "crop": async function () {
      var entry = state.files[0];
      var mm = 2.83465;
      var margins = {
        left: optNum("opt-left", 0, 0, 200) * mm, right: optNum("opt-right", 0, 0, 200) * mm,
        top: optNum("opt-top", 0, 0, 200) * mm, bottom: optNum("opt-bottom", 0, 0, 200) * mm
      };
      if (!margins.left && !margins.right && !margins.top && !margins.bottom) {
        throw plainError("Set at least one margin to trim.");
      }
      var pages = selectedPages(entry.pageCount, false);
      var doc = await loadDoc(entry);
      pages.forEach(function (p, i) {
        var page = doc.getPage(p - 1);
        // Trim the visible (crop) box in visual sides; never widen
        // it, so content hidden by an existing crop stays hidden.
        var current = page.getCropBox();
        var rotation = page.getRotation().angle || 0;
        var visual = Core.visualSize(current, rotation);
        var box = Core.cropBoxVisual(current, rotation, margins);
        if (!box) {
          throw plainError("Those margins would erase page " + p + " (" +
            Math.round(visual.width / mm) + "×" + Math.round(visual.height / mm) +
            " mm). Trim less.");
        }
        page.setCropBox(box.x, box.y, box.width, box.height);
        setProgress((i + 1) / pages.length);
      });
      await savePdf(doc, "-cropped", "Cropped " + pages.length + " page(s).");
    }
  };

  runBtn.addEventListener("click", async function () {
    if (!state.tool || state.running) return;
    showError("");
    clearResult();
    state.running = true;
    updateRunState();
    setProgress(0);
    setStatus("Working in your browser…");
    try {
      await RUNNERS[state.tool.id]();
      setStatus("Done.");
    } catch (err) {
      var raw = String(err && err.message || err || "");
      var message;
      if (err && err.plain) {
        message = raw;
      } else if (/encrypt|password/i.test(raw)) {
        message = "This PDF is password-protected, so the tool cannot open it yet.";
      } else {
        message = "The tool could not finish with this file. It may be damaged, " +
          "password-protected, or use features this in-browser tool does not support yet. " +
          "Nothing was uploaded.";
      }
      showError(message);
      setStatus("");
    } finally {
      state.running = false;
      setProgress(null);
      updateRunState();
    }
  });

  /* Deep link: /pdf-loves-me#merge opens that tool; hash changes
   * (back/forward, edited URL) switch tools too. */
  function toolFromHash() {
    return TOOLS.filter(function (t) { return "#" + t.id === location.hash; })[0];
  }
  var initial = toolFromHash();
  if (initial) selectTool(initial, false);
  window.addEventListener("hashchange", function () {
    var tool = toolFromHash();
    if (tool && (!state.tool || state.tool.id !== tool.id)) selectTool(tool, false);
  });
})();
