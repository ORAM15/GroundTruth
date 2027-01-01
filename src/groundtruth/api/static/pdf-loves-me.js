/* PDF loves me tools (issues #108/#110/#112/#114/#116). Organize/edit/
 * sign/OCR tools run in this tab with vendored pdf-lib / PDF.js /
 * Tesseract.js and never upload the file. Secure/optimize and
 * Office/HTML conversion tools (server: true) upload to
 * GroundTruth's in-memory endpoints — labelled on their cards and
 * panels — and that upload code is fenced between the SERVER-TOOLS
 * markers below so tests can pin that no other tool can reach the
 * network. (OCR-to-Word/Excel run OCR here, then upload only the
 * extracted text; their cards say so.) User strings render via
 * textContent only. */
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
      runLabel: "Crop pages" },
    { id: "edit", icon: "EDIT", name: "Edit PDF", kind: "pdf", multiple: false, min: 1, stage: true,
      blurb: "Add text, an image, shapes, highlights, or freehand drawing on top of pages. Existing text is not rewritten.",
      runLabel: "Save edited PDF" },
    { id: "sign", icon: "SIGN", name: "Sign PDF", kind: "pdf", multiple: false, min: 1, stage: true,
      blurb: "Draw, type, or upload a signature and place it on the page. This is a visual e-signature image, not a cryptographic digital signature.",
      runLabel: "Save signed PDF" },
    { id: "redact", icon: "REDACT", name: "Redact PDF", kind: "pdf", multiple: false, min: 1, stage: true,
      blurb: "Black out sensitive areas for real: marked pages are flattened to images so covered text cannot be extracted.",
      runLabel: "Save redacted PDF" },
    { id: "forms", icon: "FORM", name: "Fill PDF forms", kind: "pdf", multiple: false, min: 1,
      blurb: "Detect fillable form fields, type your answers, and save — optionally flattened so answers cannot be changed.",
      runLabel: "Save filled form" },
    { id: "compare", icon: "DIFF", name: "Compare PDF", kind: "pdf", multiple: true, min: 2, max: 2,
      blurb: "See which lines of text were added or removed between two PDFs, page by page.",
      runLabel: "Compare PDFs" },
    { id: "extract-text", icon: "TEXT", name: "PDF to text / Markdown", kind: "pdf", multiple: false, min: 1,
      blurb: "Pull the text layer out of a PDF as plain text or basic Markdown. Scanned pages with no text layer come out empty — use OCR PDF for those.",
      runLabel: "Extract text" },
    { id: "metadata", icon: "META", name: "PDF metadata", kind: "pdf", multiple: false, min: 1,
      blurb: "View and edit the document title, author, subject, and keywords stored inside the PDF.",
      runLabel: "Save metadata" },
    { id: "scan", icon: "SCAN", name: "Scan to PDF", kind: "image", multiple: true, min: 1,
      blurb: "Photograph pages with your device camera, or add images, and combine them into one PDF. Camera video never leaves your device.",
      runLabel: "Create PDF" },
    { id: "copy-pages", icon: "COPY", name: "Copy PDF pages", kind: "pdf", multiple: false, min: 1,
      blurb: "Duplicate the pages you name, right after the original or at the end of the document.",
      runLabel: "Copy pages" },
    { id: "protect", icon: "LOCK", name: "Protect PDF", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "Set an open password with AES-256 encryption, and choose whether printing and copying are allowed.",
      runLabel: "Protect PDF" },
    { id: "unlock", icon: "UNLOCK", name: "Unlock PDF", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "Remove the password from a PDF you own, using the password you type. This tool never guesses or cracks passwords.",
      runLabel: "Unlock PDF" },
    { id: "compress", icon: "SHRINK", name: "Compress PDF", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "Make a PDF smaller at light, balanced, or strong level, with the before/after size shown honestly.",
      runLabel: "Compress PDF" },
    { id: "repair", icon: "REPAIR", name: "Repair PDF", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "Rebuild a damaged PDF and recover the pages that can still be read, with an honest report.",
      runLabel: "Repair PDF" },
    { id: "pdfa-style", icon: "ARCHIVE", name: "PDF to PDF/A-style", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "Make an archival-style copy: encryption and active content removed, metadata tidied. PDF/A-style, not certified PDF/A.",
      runLabel: "Make archival copy" },
    { id: "web-to-pdf", icon: "WEB→PDF", name: "Web to PDF", kind: "web", multiple: false, min: 0, server: true,
      blurb: "Turn a public web page into a basic text-layout PDF. Design, images, and login-only pages are not included.",
      runLabel: "Convert page" },
    { id: "word-to-pdf", icon: "WORD→PDF", name: "Word to PDF", kind: "docx", multiple: false, min: 1, server: true,
      blurb: "Convert a .docx with basic fidelity: headings, paragraphs, lists, tables, and images kept; exact layout and design are not.",
      runLabel: "Convert to PDF" },
    { id: "excel-to-pdf", icon: "XLS→PDF", name: "Excel to PDF", kind: "xlsx", multiple: false, min: 1, server: true,
      blurb: "Each sheet becomes a table (basic fidelity). Formulas show last calculated values; charts and exact layout are not kept.",
      runLabel: "Convert to PDF" },
    { id: "powerpoint-to-pdf", icon: "PPT→PDF", name: "PowerPoint to PDF", kind: "pptx", multiple: false, min: 1, server: true,
      blurb: "One page per slide with title, text, tables, and images (basic fidelity). Slide design and animations are not kept.",
      runLabel: "Convert to PDF" },
    { id: "office-to-pdf", icon: "OFFICE→PDF", name: "Office to PDF", kind: "office", multiple: false, min: 1, server: true,
      blurb: "One intake for Word, Excel, or PowerPoint files — converted to PDF with basic fidelity, exact layout not kept.",
      runLabel: "Convert to PDF" },
    { id: "pdf-to-word", icon: "PDF→WORD", name: "PDF to Word", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "Rebuild headings, paragraphs, lists, and simple tables as .docx (basic fidelity). Scanned PDFs need the OCR version below.",
      runLabel: "Convert to Word" },
    { id: "pdf-to-excel", icon: "PDF→XLS", name: "PDF to Excel", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "One sheet per page; table-like rows split into columns (basic fidelity). Scanned PDFs need the OCR version below.",
      runLabel: "Convert to Excel" },
    { id: "pdf-to-powerpoint", icon: "PDF→PPT", name: "PDF to PowerPoint", kind: "pdf", multiple: false, min: 1, server: true,
      blurb: "One slide per page with a title and text bullets (basic fidelity). Exact layout, design, and images are not kept.",
      runLabel: "Convert to PowerPoint" },
    { id: "ocr-pdf", icon: "OCR", name: "OCR PDF", kind: "ocr", multiple: false, min: 1,
      blurb: "Read scanned PDFs or images (English/Hindi) and make a searchable PDF plus a text file. Heavy one-time download (~7 MB) when you first run it.",
      runLabel: "Run OCR" },
    { id: "pdf-to-word-ocr", icon: "OCR→WORD", name: "PDF to Word (OCR)", kind: "ocr", multiple: false, min: 1, server: true,
      badge: "OCR in your browser · extracted text uploads, not stored",
      blurb: "For scanned PDFs: OCR reads the pages in your browser (heavy ~7 MB first download), then only the extracted text uploads to build the .docx. Basic fidelity.",
      runLabel: "OCR, then convert" },
    { id: "pdf-to-excel-ocr", icon: "OCR→XLS", name: "PDF to Excel (OCR)", kind: "ocr", multiple: false, min: 1, server: true,
      badge: "OCR in your browser · extracted text uploads, not stored",
      blurb: "For scanned PDFs: OCR reads the pages in your browser (heavy ~7 MB first download), then only the extracted text uploads to build the .xlsx. Basic fidelity.",
      runLabel: "OCR, then convert" },
    { id: "html-to-pdf", icon: "HTML→PDF", name: "HTML to PDF", kind: "html", multiple: false, min: 0, server: true,
      blurb: "Paste HTML or upload an .html file for a clean text-layout PDF. Scripts never run and nothing is fetched from the web.",
      runLabel: "Convert to PDF" },
    { id: "ai-summarizer", icon: "AI SUM", name: "AI Summarizer", kind: "ai", multiple: false, min: 0, server: true,
      badge: "Extracted text uploads to GroundTruth + Gemini · not stored",
      blurb: "Summarise a PDF or pasted text with page references on every point. The file stays here; only extracted text uploads.",
      runLabel: "Summarise" },
    { id: "translate", icon: "TRANSLATE", name: "Translate PDF", kind: "ai", multiple: false, min: 0, server: true,
      badge: "Extracted text uploads to GroundTruth + Gemini · not stored",
      blurb: "Machine-translate a PDF or pasted text page by page into Hindi, English, Spanish, and more. The file stays here; only extracted text uploads.",
      runLabel: "Translate" },
    { id: "workflow", icon: "WORKFLOW", name: "Workflow", kind: "workflow", multiple: true, min: 1,
      badge: "Chain tools · server steps labelled in the panel",
      blurb: "Queue 2-4 steps — like Merge, then Compress, then Protect — and run them one after another on the same file.",
      runLabel: "Run workflow" }
  ];

  /* Category grouping for the grid (issue #116). */
  var CATEGORIES = [
    ["Organize PDF", ["merge", "split", "remove", "organize", "rotate", "copy-pages"]],
    ["Convert PDF", ["image-to-pdf", "pdf-to-jpg", "word-to-pdf", "excel-to-pdf",
      "powerpoint-to-pdf", "office-to-pdf", "pdf-to-word", "pdf-to-excel",
      "pdf-to-powerpoint", "html-to-pdf", "web-to-pdf", "extract-text",
      "ocr-pdf", "pdf-to-word-ocr", "pdf-to-excel-ocr"]],
    ["Edit PDF", ["edit", "sign", "redact", "forms", "watermark",
      "page-numbers", "crop", "metadata", "scan", "compare"]],
    ["Secure & optimize", ["protect", "unlock", "compress", "repair", "pdfa-style"]],
    ["AI & workflow", ["ai-summarizer", "translate", "workflow"]]
  ];
  var toolById = {};
  TOOLS.forEach(function (tool) { toolById[tool.id] = tool; });
  CATEGORIES.forEach(function (cat) {
    cat[1].forEach(function (id) { if (toolById[id]) toolById[id].category = cat[0]; });
  });

  var state = {
    tool: null,
    files: [],        // {file, name, size, kind, bytes, pageCount, width, height}
    pageOrder: [],    // organize: 1-based page numbers in display order
    resultUrl: null,
    resultUrls: [],
    running: false,
    intaking: false,
    // Slice 8b (issue #110):
    stagePage: 1,             // page shown in the edit/sign/redact stage
    annotations: [],          // edit: {page,type,...} normalised coords
    marks: {},                // redact: {page: [{x,y,w,h}]}
    sigPlacement: null,       // sign: {page,x,y} normalised top-left
    sigImage: null,           // sign: {bytes,type,width,height}
    cameraStream: null,       // scan: MediaStream while camera is on
    preparedKey: "",          // forms/metadata: file identity prepared
    lastResultPdf: null       // issue #116: {blob, filename} for chaining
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

  /* ---------- tool grid (categories + search, issue #116) ---------- */
  var searchInput = document.getElementById("plm-tool-search");
  var searchCount = document.getElementById("plm-tool-count");

  function toolCard(tool) {
    var card = el("button", "plm-card");
    card.type = "button";
    card.setAttribute("aria-pressed",
      state.tool && state.tool.id === tool.id ? "true" : "false");
    card.dataset.tool = tool.id;
    card.appendChild(el("span", "plm-card-icon", tool.icon));
    card.appendChild(el("span", "plm-card-name", tool.name));
    card.appendChild(el("span", "plm-card-blurb", tool.blurb));
    card.appendChild(el("span", "plm-card-badge" + (tool.server ? " plm-card-badge-server" : ""),
      tool.badge || (tool.server ? "Uploads to GroundTruth · in memory, not stored"
                  : "Runs in your browser · no upload")));
    card.addEventListener("click", function () { selectTool(tool, true); });
    return card;
  }

  function renderGrid() {
    var query = searchInput ? searchInput.value.trim().toLowerCase() : "";
    grid.replaceChildren();
    var shown = 0;
    CATEGORIES.forEach(function (cat) {
      var tools = cat[1].map(function (id) { return toolById[id]; }).filter(Boolean)
        .filter(function (tool) {
          if (!query) return true;
          return (tool.name + " " + tool.blurb + " " + cat[0]).toLowerCase()
            .indexOf(query) >= 0;
        });
      if (!tools.length) return;
      shown += tools.length;
      var section = el("section", "plm-category");
      section.setAttribute("aria-label", cat[0]);
      section.appendChild(el("h3", "plm-category-title", cat[0]));
      var inner = el("div", "plm-grid");
      tools.forEach(function (tool) { inner.appendChild(toolCard(tool)); });
      section.appendChild(inner);
      grid.appendChild(section);
    });
    if (!shown) {
      grid.appendChild(el("p", "plm-page-note",
        "No tool matches that search. Try a word like merge, sign, or translate."));
    }
    if (searchCount) {
      searchCount.textContent = query
        ? shown + " of " + TOOLS.length + " tools match."
        : TOOLS.length + " tools.";
    }
  }
  if (searchInput) searchInput.addEventListener("input", renderGrid);
  renderGrid();

  document.getElementById("tool-close").addEventListener("click", function () {
    if (state.running || state.intaking) return;
    stopCamera();
    panel.hidden = true;
    grid.querySelectorAll(".plm-card").forEach(function (c) { c.setAttribute("aria-pressed", "false"); });
    state.tool = null;
    if (window.history && history.replaceState) history.replaceState(null, "", location.pathname);
    grid.scrollIntoView({ behavior: "smooth", block: "start" });
  });

  function selectTool(tool, scroll) {
    if (state.running || state.intaking) return;
    stopCamera();
    state.tool = tool;
    state.files = [];
    state.pageOrder = [];
    state.stagePage = 1;
    state.annotations = [];
    state.marks = {};
    state.sigPlacement = null;
    state.sigImage = null;
    state.preparedKey = "";
    grid.querySelectorAll(".plm-card").forEach(function (c) {
      c.setAttribute("aria-pressed", c.dataset.tool === tool.id ? "true" : "false");
    });
    title.textContent = tool.name;
    blurb.textContent = tool.blurb + (tool.kind === "ai"
      ? " Privacy, exactly: the PDF file stays in your browser; the text extracted from it (or text you paste) is sent to GroundTruth and on to Google Gemini to make the result. It is not stored or logged. Do not use this on personal or sensitive documents — try a synthetic or non-sensitive file first."
      : tool.id === "workflow"
      ? " Steps that run in your browser keep the file here; compress/protect/unlock/repair/PDF-A-style steps upload it to GroundTruth in memory, not stored."
      : tool.badge
      ? " The scanned file stays in your browser; only the text OCR extracts uploads, in memory, not stored."
      : tool.server
      ? " This tool uploads your file to GroundTruth, where it is processed in memory and not stored."
      : " Files stay in your browser — nothing uploads.");
    dropzone.hidden = tool.kind === "web";
    runBtn.textContent = tool.runLabel;
    var acceptByKind = {
      image: "image/jpeg,image/png,.jpg,.jpeg,.png",
      docx: ".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document",
      xlsx: ".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      pptx: ".pptx,application/vnd.openxmlformats-officedocument.presentationml.presentation",
      office: ".docx,.xlsx,.pptx",
      html: ".html,.htm,text/html",
      ocr: "application/pdf,.pdf,image/jpeg,image/png,.jpg,.jpeg,.png"
    };
    input.accept = acceptByKind[tool.kind] || "application/pdf,.pdf";
    input.multiple = tool.multiple;
    var dropByKind = {
      image: "Drop JPG or PNG images here, or choose images",
      docx: "Drop a Word .docx file here, or choose one",
      xlsx: "Drop an Excel .xlsx file here, or choose one",
      pptx: "Drop a PowerPoint .pptx file here, or choose one",
      office: "Drop a Word, Excel, or PowerPoint file here, or choose one",
      html: "Drop an .html file here, or choose one — or paste HTML below",
      ocr: "Drop a scanned PDF or image here, or choose one",
      ai: "Drop a PDF here, or choose one — or paste text below",
      workflow: "Drop PDFs here, or choose PDFs (several if step 1 is Merge)"
    };
    dropText.textContent = dropByKind[tool.kind]
      || (tool.multiple ? "Drop PDFs here, or choose PDFs" : "Drop a PDF here, or choose a PDF");
    buildOptions(tool);
    renderFiles();
    prepareTool();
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
  function passwordInput(id, autocomplete) {
    var i = el("input"); i.type = "password"; i.id = id;
    i.autocomplete = autocomplete || "current-password";
    i.maxLength = 128;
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
    } else if (tool.id === "edit") {
      add(field("Add", selectInput("opt-anno-type", [
        ["text", "Text"], ["rect", "Rectangle"], ["highlight", "Highlight"],
        ["draw", "Freehand drawing"], ["image", "Image"]], "text")));
      add(field("Text to add", textInput("opt-anno-text", "Type here", "")));
      var color = el("input"); color.type = "color"; color.id = "opt-anno-color"; color.value = "#d9483b";
      add(field("Colour", color));
      add(field("Text / line size", numberInput("opt-anno-size", 16, 6, 72, 1)));
      var imgFile = el("input"); imgFile.type = "file"; imgFile.id = "opt-anno-image";
      imgFile.accept = "image/jpeg,image/png,.jpg,.jpeg,.png";
      add(field("Image to place (for Image mode)", imgFile));
      add(field("Image width (% of page)", numberInput("opt-anno-imgw", 30, 5, 100, 1)));
      add(checkInput("opt-anno-all", "Put each new item on every page", false));
      add(note("Pick a file, then click or drag on the page below. Items are flattened into the PDF when you save. " +
        "Covering words with an item does not remove them — use Redact PDF for that."));
    } else if (tool.id === "sign") {
      add(field("Signature from", selectInput("opt-sig-mode", [
        ["draw", "Draw it"], ["type", "Type it"], ["upload", "Upload an image"]], "draw")));
      add(field("Type your name (for Type mode)", textInput("opt-sig-name", "Your name", "")));
      var sigFile = el("input"); sigFile.type = "file"; sigFile.id = "opt-sig-file";
      sigFile.accept = "image/jpeg,image/png,.jpg,.jpeg,.png";
      add(field("Signature image (for Upload mode)", sigFile));
      add(field("Signature width (% of page)", numberInput("opt-sig-width", 32, 8, 90, 1)));
      add(field("Name / date line under signature (optional)", textInput("opt-sig-caption", "Name — 2027-01-01", "")));
      add(checkInput("opt-sig-all", "Sign every page (same spot)", false));
      add(note("Draw in the box below, then click on the page to place the signature. " +
        "This stamps a picture of your signature — a visual e-signature, not a cryptographic digital signature, " +
        "so it does not prove who signed or detect later changes."));
    } else if (tool.id === "redact") {
      add(note("Drag boxes over anything sensitive, on any pages. When you save, every page " +
        "with a box is flattened into a picture with solid black boxes, so the covered words are " +
        "gone — not just hidden. Trade-off: flattened pages lose selectable/searchable text and links. " +
        "Pages without boxes keep their text. Check the result before sharing it."));
    } else if (tool.id === "forms") {
      add(checkInput("opt-flatten", "Flatten after filling (answers become fixed page content)", false));
      add(note("Fields found in your PDF appear below after you pick the file."));
    } else if (tool.id === "compare") {
      add(note("Add exactly two PDFs: the older one first, the newer one second. " +
        "Only the text layer is compared — scanned/image pages have no text to compare, " +
        "and layout or picture changes are not detected."));
    } else if (tool.id === "extract-text") {
      add(note("Headings in the Markdown are a basic size-based guess; tables and columns " +
        "are not reconstructed. Scanned pages need the OCR PDF tool."));
    } else if (tool.id === "metadata") {
      add(note("Current values appear below after you pick the file. Page count and creation date are view-only; " +
        "saving updates the modification date and removes embedded XMP metadata so old values do not linger."));
    } else if (tool.id === "scan") {
      add(field("Page size", selectInput("opt-size",
        [["a4", "A4"], ["letter", "Letter"], ["a5", "A5"], ["fit", "Fit each photo"]], "a4")));
      add(field("Margin (mm)", numberInput("opt-margin", 10, 0, 50, 1)));
      add(note("Use the camera button below, or drop photos/images like the Image to PDF tool. " +
        "Camera video stays on your device; only the photos you capture are used, in this tab."));
    } else if (tool.id === "copy-pages") {
      add(field("Pages to copy (like 1,3-5)", textInput("opt-pages", "1")));
      add(field("Where the copies go", selectInput("opt-copy-mode", [
        ["after", "Right after each original"], ["end", "At the end of the document"]], "after")));
    } else if (tool.id === "protect") {
      add(field("New password", passwordInput("opt-new-password", "new-password")));
      add(field("Type it again", passwordInput("opt-confirm-password", "new-password")));
      add(checkInput("opt-allow-print", "Allow printing", true));
      add(checkInput("opt-allow-copy", "Allow copying text/images", true));
      add(field("Current password (only if this PDF already has one)",
        passwordInput("opt-current-password", "current-password")));
      add(note("AES-256 encryption. Permission choices are honoured by most readers, " +
        "but they are not a lock against someone who has the password. " +
        "If you forget the password, nobody can recover the file for you."));
    } else if (tool.id === "unlock") {
      add(field("PDF password (blank if it only has restrictions)", passwordInput("opt-password", "current-password")));
      add(note("Only the password you type is tried — this tool does not guess, " +
        "brute-force, or crack passwords. Use it on PDFs you own or may open."));
    } else if (tool.id === "compress") {
      add(field("Level", selectInput("opt-level", [
        ["light", "Light — structure only, quality untouched"],
        ["balanced", "Balanced — images up to 1600px, metadata removed"],
        ["strong", "Strong — images up to 1024px, embedded files removed"]], "balanced")));
      add(field("Password (only if this PDF has one)",
        passwordInput("opt-password", "current-password")));
      add(note("Stronger levels shrink images more and can soften pictures. " +
        "If the result is not smaller, the tool says so and your original stays best."));
    } else if (tool.id === "repair") {
      add(field("Password (only if this PDF has one)",
        passwordInput("opt-password", "current-password")));
      add(note("Pages that can still be read are rebuilt into a clean copy. " +
        "Annotations, form fields, or embedded files may not survive even when pages do."));
    } else if (tool.id === "pdfa-style") {
      add(field("Password (only if this PDF has one)",
        passwordInput("opt-password", "current-password")));
      add(note("Encryption, JavaScript, automatic actions, and embedded files are removed " +
        "and metadata is tidied. This is PDF/A-style, not certified PDF/A: font embedding " +
        "and colour profiles are not validated."));
    } else if (tool.id === "web-to-pdf") {
      add(field("Web address (https://…)", textInput("opt-url", "https://example.com/article")));
      add(note("Public pages only — private-network addresses are blocked, and pages " +
        "behind a login cannot be converted. The PDF keeps the text layout, not the design or images."));
    }
    if (["word-to-pdf", "excel-to-pdf", "powerpoint-to-pdf", "office-to-pdf"].indexOf(tool.id) >= 0) {
      add(note("Basic fidelity, honestly: text and structure (headings, paragraphs, lists, " +
        "tables, slide text, images) are kept; exact layout, fonts, colours, and design are not. " +
        "Macro-enabled files (.docm/.xlsm/.pptm) and older .doc/.xls/.ppt files are refused."));
    } else if (["pdf-to-word", "pdf-to-excel", "pdf-to-powerpoint"].indexOf(tool.id) >= 0) {
      add(field("Password (only if this PDF has one)",
        passwordInput("opt-password", "current-password")));
      add(note("Basic fidelity, honestly: the text layer is rebuilt as headings, paragraphs, " +
        "lists, tables, or slides; exact layout, fonts, columns, and images are not kept. " +
        "Scanned PDFs have no text layer — use the OCR versions instead."));
    } else if (tool.kind === "ocr") {
      add(field("OCR language", selectInput("opt-ocr-lang", [
        ["eng", "English"], ["hin", "Hindi (हिन्दी)"],
        ["eng+hin", "English + Hindi"]], "eng")));
      add(field("Pages (blank = all, up to 30, or like 1-5)",
        textInput("opt-pages", "All pages")));
      add(note("Heads-up: the first OCR run downloads the OCR engine and language data " +
        "(about 7 MB for English, more for Hindi) from GroundTruth, then reads pages on " +
        "your device — the file itself never uploads. OCR is a best-effort reading: " +
        "check names and numbers against the original. At most 30 pages per run."));
    } else if (tool.id === "html-to-pdf") {
      var htmlArea = el("textarea", "plm-extract");
      htmlArea.id = "opt-html";
      htmlArea.rows = 8;
      htmlArea.placeholder = "<h1>Title</h1><p>Paste HTML here…</p>";
      htmlArea.setAttribute("aria-label", "Paste HTML");
      htmlArea.addEventListener("input", updateRunState);
      add(field("Paste HTML (or upload an .html file above)", htmlArea));
      add(note("Scripts never run, styles/images are not included, and nothing is fetched " +
        "from the web — links and image addresses in the HTML are ignored."));
    }
    if (tool.kind === "ai") {
      var aiArea = el("textarea", "plm-extract");
      aiArea.id = "opt-ai-text";
      aiArea.rows = 6;
      aiArea.placeholder = "…or paste text here instead of picking a PDF";
      aiArea.setAttribute("aria-label", "Paste text instead of a PDF");
      aiArea.addEventListener("input", updateRunState);
      add(field("Paste text (optional, instead of a PDF)", aiArea));
      if (tool.id === "ai-summarizer") {
        add(field("Summary length", selectInput("opt-ai-length", [
          ["short", "Short"], ["medium", "Medium"], ["detailed", "Detailed"]], "medium")));
        add(field("Summary language", selectInput("opt-ai-language", [
          ["en", "English"], ["hi", "Hindi (हिन्दी)"], ["es", "Spanish"],
          ["fr", "French"], ["de", "German"]], "en")));
        add(note("Every point carries the page it came from, checked before it is shown. " +
          "The summary uses only the supplied text — but AI can still misread, so check " +
          "important points against the original pages. At most 60 pages / 60,000 characters " +
          "per run; anything beyond that is cut and the result says so. Scanned PDFs have " +
          "no text layer — run OCR PDF first, then summarise the searchable copy."));
      } else {
        add(field("Translate into", selectInput("opt-ai-language", [
          ["hi", "Hindi (हिन्दी)"], ["en", "English"], ["es", "Spanish"],
          ["fr", "French"], ["de", "German"], ["ar", "Arabic"], ["ur", "Urdu"],
          ["bn", "Bengali (বাংলা)"], ["ta", "Tamil (தமிழ்)"], ["te", "Telugu (తెలుగు)"],
          ["mr", "Marathi (मराठी)"], ["pa", "Punjabi (ਪੰਜਾਬੀ)"]], "hi")));
        add(note("Machine translation: fluent, but it can mistranslate names, idioms, and " +
          "technical terms — check anything important against the original. Numbers and " +
          "names are asked to stay exact, and the result warns if numbers go missing. " +
          "At most 60 pages / 60,000 characters per run; anything beyond that is cut and " +
          "the result says so."));
      }
      add(note("Upload notice: only the extracted or pasted text is sent to GroundTruth " +
        "and Google Gemini, in memory, not stored or logged by GroundTruth " +
        "(Google\u2019s own terms apply to Gemini processing). The PDF file itself never " +
        "uploads. Do not use AI tools on personal or sensitive documents."));
    } else if (tool.id === "workflow") {
      var preset = selectInput("opt-workflow-preset", [
        ["custom", "Custom steps below"],
        ["merge-compress-protect", "Merge → Compress → Protect"],
        ["compress-protect", "Compress → Protect"],
        ["rotate-number", "Rotate → Page numbers"],
        ["watermark-protect", "Watermark → Protect"]], "custom");
      add(field("Preset chain", preset));
      var stepChoices = [
        ["none", "— no step —"], ["merge", "Merge PDFs (step 1, several files)"],
        ["rotate", "Rotate 90°"], ["page-numbers", "Add page numbers"],
        ["watermark", "Add watermark"], ["compress", "Compress (uploads)"],
        ["repair", "Repair (uploads)"], ["pdfa-style", "PDF/A-style (uploads)"],
        ["unlock", "Unlock with password (uploads)"],
        ["protect", "Protect with password (uploads)"]];
      for (var stepNo = 1; stepNo <= 4; stepNo++) {
        add(field("Step " + stepNo, selectInput("opt-step-" + stepNo, stepChoices,
          stepNo === 1 ? "merge" : stepNo === 2 ? "compress" : "none")));
      }
      add(field("Password (for Protect / Unlock steps)",
        passwordInput("opt-workflow-password", "new-password")));
      add(field("Watermark text (for Watermark step)",
        textInput("opt-workflow-watermark", "DRAFT", "DRAFT")));
      preset.addEventListener("change", function () {
        var chains = {
          "merge-compress-protect": ["merge", "compress", "protect", "none"],
          "compress-protect": ["compress", "protect", "none", "none"],
          "rotate-number": ["rotate", "page-numbers", "none", "none"],
          "watermark-protect": ["watermark", "protect", "none", "none"]
        };
        var chain = chains[preset.value];
        if (!chain) return;
        chain.forEach(function (value, i) {
          document.getElementById("opt-step-" + (i + 1)).value = value;
        });
      });
      add(note("Steps run in order on the same file, each feeding the next — no " +
        "download/re-upload between steps. If a step fails, the workflow stops there " +
        "and says which step failed; earlier steps are not silently kept as the result. " +
        "Browser steps (merge/rotate/numbers/watermark) never upload; compress/repair/" +
        "PDF/A-style/unlock/protect upload to GroundTruth in memory, not stored. " +
        "Protect must be the last step: a later step would open the protected file and save an unprotected result, so the workflow refuses that order."));
    }
    if (tool.server && tool.kind !== "ai") {
      add(note("Upload notice: this tool sends " +
        (tool.badge ? "only the text OCR extracts in your browser"
          : tool.id === "web-to-pdf" ? "the file address"
          : tool.id === "html-to-pdf" ? "your HTML"
          : "your file (and password, if typed)") +
        " to GroundTruth, where it is processed in memory and not stored. " +
        "Tools without an upload label run in your browser with no upload."));
    }
    if (tool.id === "forms" || tool.id === "metadata" || tool.id === "sign" || tool.id === "scan") {
      var dyn = el("div", "plm-dynamic");
      dyn.id = "plm-dynamic";
      add(dyn);
    }
  }

  function note(text) {
    return el("p", "plm-note-text", text);
  }

  /* ---------- file intake ---------- */
  function plainLoadError(err, name) {
    var msg = String(err && err.message || err || "");
    if (/encrypt/i.test(msg)) {
      return "“" + name + "” is password-protected, so this in-browser tool cannot open it. Use the Unlock PDF tool below first, then try again with the unlocked copy.";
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
    if (state.tool.max) {
      incoming = incoming.slice(0, Math.max(0, state.tool.max - state.files.length));
      if (!incoming.length) {
        showError("This tool uses exactly " + state.tool.max + " files. Remove one first.");
        return;
      }
    }
    var sizes = state.files.map(function (f) { return f.size; })
      .concat(incoming.map(function (f) { return f.size; }));
    var guard = Core.sizeGuardError(sizes);
    if (guard) { showError(guard); return; }

    for (var i = 0; i < incoming.length; i++) {
      var file = incoming[i];
      try {
        var bytes = new Uint8Array(await file.arrayBuffer());
        var looksImage = (bytes[0] === 0x89 && bytes[1] === 0x50) ||
          (bytes[0] === 0xff && bytes[1] === 0xd8);
        if (state.tool.kind === "image" ||
            (state.tool.kind === "ocr" && looksImage)) {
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
        } else if (["docx", "xlsx", "pptx", "office"].indexOf(state.tool.kind) >= 0) {
          var ext = (file.name.split(".").pop() || "").toLowerCase();
          if (["docm", "xlsm", "pptm"].indexOf(ext) >= 0) {
            showError("“" + file.name + "” is macro-enabled. Save a macro-free copy " +
              "(.docx/.xlsx/.pptx) and convert that instead.");
            continue;
          }
          var wanted = state.tool.kind === "office"
            ? ["docx", "xlsx", "pptx"] : [state.tool.kind];
          if (wanted.indexOf(ext) < 0) {
            showError("“" + file.name + "” is not a " +
              wanted.map(function (e) { return "." + e; }).join(" / ") +
              " file. Older .doc/.xls/.ppt files are not supported.");
            continue;
          }
          if (bytes[0] !== 0x50 || bytes[1] !== 0x4b) {
            showError("“" + file.name + "” does not look like a modern Office file.");
            continue;
          }
          if (file.size > 25 * 1024 * 1024) {
            showError("“" + file.name + "” is larger than the 25 MB server-tool limit.");
            continue;
          }
          state.files = [{ file: file, name: file.name, size: file.size,
            kind: "office", bytes: bytes, pageCount: 0 }];
        } else if (state.tool.kind === "html") {
          if (file.size > 2 * 1024 * 1024) {
            showError("“" + file.name + "” is larger than the 2 MB HTML limit.");
            continue;
          }
          state.files = [{ file: file, name: file.name, size: file.size,
            kind: "html", bytes: bytes, pageCount: 0 }];
        } else if (state.tool.server && state.tool.kind !== "ocr" && state.tool.kind !== "ai") {
          // Server tools must accept encrypted/damaged PDFs, so the
          // browser does not try to parse them here. Header + size
          // checks only; the server validates properly.
          var head = new TextDecoder("latin1").decode(bytes.slice(0, 1024));
          if (head.indexOf("%PDF-") === -1) {
            showError("“" + file.name + "” does not look like a PDF (no PDF header found).");
            continue;
          }
          if (file.size > 25 * 1024 * 1024) {
            showError("“" + file.name + "” is larger than the 25 MB server-tool limit.");
            continue;
          }
          var serverEntry = { file: file, name: file.name, size: file.size, kind: "pdf",
            bytes: bytes, pageCount: 0 };
          state.files = [serverEntry];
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
    if (state.tool.stage || state.tool.id === "forms" || state.tool.id === "metadata") {
      state.stagePage = 1;
      state.annotations = [];
      state.marks = {};
      state.sigPlacement = null;
      state.preparedKey = "";
    }
    clearResult();
    renderFiles();
    prepareTool();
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
          ? (entry.pageCount
              ? entry.pageCount + (entry.pageCount === 1 ? " page" : " pages") + " · "
              : "") + fmtSize(entry.size)
          : entry.kind === "image"
          ? entry.width + "×" + entry.height + " · " + fmtSize(entry.size)
          : fmtSize(entry.size)));
      var actions = el("span", "plm-file-actions");
      if (state.tool && state.tool.multiple) {
        actions.appendChild(miniButton("↑", "Move " + entry.name + " up", index === 0 || state.running, function () {
          state.files = Core.moveItem(state.files, index, index - 1); renderFiles();
        }));
        actions.appendChild(miniButton("↓", "Move " + entry.name + " down",
          index === state.files.length - 1 || state.running, function () {
            state.files = Core.moveItem(state.files, index, index + 1); renderFiles();
          }));
      }
      actions.appendChild(miniButton("Remove", "Remove " + entry.name, state.running, function () {
        state.files.splice(index, 1);
        if (state.tool.id === "organize") state.pageOrder = [];
        clearResult();
        renderFiles();
        prepareTool();
      }));
      li.appendChild(actions);
      fileList.appendChild(li);
    });
    renderPageEditor();
    renderStage();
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
    var blocked = false;
    if (state.tool) {
      if (state.tool.id === "organize" && state.pageOrder.length === 0) blocked = true;
      if (state.tool.id === "edit" && state.annotations.length === 0) blocked = true;
      if (state.tool.id === "redact" && Core.redactedPages(state.marks).length === 0) blocked = true;
      if (state.tool.id === "sign" && !state.sigPlacement) blocked = true;
    }
    runBtn.disabled = state.running || !state.tool ||
      (state.files.length < state.tool.min &&
        !(state.tool.id === "html-to-pdf" && opt("opt-html").trim())) || blocked;
    if (state.tool && state.tool.kind === "ai" && !state.running) {
      runBtn.disabled = !(state.files.length || opt("opt-ai-text").trim());
    }
    if (state.tool && state.files.length && state.files.length < state.tool.min) {
      setStatus("Add at least " + state.tool.min + " files for this tool.");
    } else if (!state.running) {
      var hint = "";
      if (state.files.length && state.tool.id === "edit" && !state.annotations.length) {
        hint = "Click or drag on the page to add something first.";
      } else if (state.files.length && state.tool.id === "redact" &&
          Core.redactedPages(state.marks).length === 0) {
        hint = "Drag a box over the sensitive area first.";
      } else if (state.files.length && state.tool.id === "sign" && !state.sigPlacement) {
        hint = "Click on the page where the signature should go.";
      }
      setStatus(hint || (state.files.length || (state.tool && state.tool.kind === "web")
        ? (state.tool.id === "workflow"
            ? "Ready — browser steps stay here; compress/repair/PDF/A-style/unlock/protect steps upload (in memory, not stored)."
            : state.tool.kind === "ai"
            ? "Ready — extracted text will upload to GroundTruth + Gemini (not stored by GroundTruth)."
            : state.tool.server
            ? "Ready — this tool uploads to GroundTruth (in memory, not stored)."
            : "Ready — runs in your browser.")
        : ""));
    }
  }

  function clearResult() {
    state.lastResultPdf = null;
    if (state.resultUrl) { URL.revokeObjectURL(state.resultUrl); state.resultUrl = null; }
    state.resultUrls.forEach(function (u) { URL.revokeObjectURL(u); });
    state.resultUrls = [];
    resultBox.replaceChildren();
    resultBox.hidden = true;
  }

  function showResult(blob, filename, noteText) {
    if (filename === state.files[0].name) {
      filename = outputName("-workflow", ".pdf");
    }
    showDownloads([{ blob: blob, filename: filename }], noteText);
  }

  /* downloads: [{blob, filename, label?}]; extra: optional node
   * (report/preview) shown above the download links. */
  function showDownloads(downloads, noteText, extra) {
    clearResult();
    resultBox.appendChild(el("p", null, noteText));
    if (extra) resultBox.appendChild(extra);
    var row = el("div", "plm-download-row");
    downloads.forEach(function (d) {
      var url = URL.createObjectURL(d.blob);
      state.resultUrls.push(url);
      if (!state.resultUrl) state.resultUrl = url;
      var a = el("a", "plm-download", d.label || ("Download " + d.filename));
      a.href = url;
      a.download = d.filename;
      row.appendChild(a);
    });
    resultBox.appendChild(row);
    /* Workflow chaining (issue #116): any PDF result can feed the
     * next tool directly, without download/re-upload. */
    var pdfDownload = downloads.filter(function (d) {
      return d.blob && d.blob.type === "application/pdf";
    })[0];
    if (pdfDownload) {
      state.lastResultPdf = { blob: pdfDownload.blob, filename: pdfDownload.filename };
      var chain = el("div", "plm-chain");
      chain.appendChild(el("span", "plm-chain-label", "Use in another tool:"));
      var target = el("select", "plm-chain-select");
      target.id = "plm-chain-target";
      target.setAttribute("aria-label", "Choose the next tool for this result");
      TOOLS.filter(function (tool) {
        return ["pdf", "ocr", "ai", "workflow"].indexOf(tool.kind) >= 0;
      }).forEach(function (tool) {
        var o = el("option", null, tool.name);
        o.value = tool.id;
        target.appendChild(o);
      });
      chain.appendChild(target);
      var go = el("button", "plm-mini", "Open with this file");
      go.type = "button";
      go.id = "plm-chain-go";
      go.addEventListener("click", async function () {
        var held = state.lastResultPdf;
        var next = toolById[target.value];
        if (!held || !next || state.running || state.intaking) return;
        var file = new File([held.blob], held.filename,
          { type: "application/pdf" });
        selectTool(next, true);
        await addFiles([file]);
        if (state.files.length) {
          setStatus("Result carried into " + next.name +
            " — no re-upload needed." +
            (next.min > 1 ? " Add at least one more file to run it." : ""));
        } else {
          setStatus("That result could not be opened by " + next.name +
            " — see the message above. Download it and pick a tool that accepts it.");
        }
      });
      chain.appendChild(go);
      resultBox.appendChild(chain);
    }
    resultBox.hidden = false;
  }

  /* ---------- slice 8b shared helpers (issue #110) ---------- */

  var pdfjsPromise = null;
  function loadPdfJs() {
    if (!pdfjsPromise) {
      pdfjsPromise = import("/static/vendor/pdf.min.mjs").then(function (pdfjs) {
        pdfjs.GlobalWorkerOptions.workerSrc = "/static/vendor/pdf.worker.min.mjs";
        return pdfjs;
      });
    }
    return pdfjsPromise;
  }

  async function openPdfJs(entry) {
    var pdfjs = await loadPdfJs();
    return pdfjs.getDocument({
      data: entry.bytes.slice(),
      cMapUrl: "/static/vendor/cmaps/",
      cMapPacked: true,
      standardFontDataUrl: "/static/vendor/standard_fonts/",
      isEvalSupported: false
    }).promise;
  }

  /* Render one page to a canvas at the given scale (capped pixels). */
  async function renderPageCanvas(pdf, pageNumber, scale, maxPixels) {
    var page = await pdf.getPage(pageNumber);
    var viewport = page.getViewport({ scale: scale });
    var cap = maxPixels || 40000000;
    var pixels = viewport.width * viewport.height;
    if (pixels > cap) {
      viewport = page.getViewport({ scale: scale * Math.sqrt(cap / pixels) });
    }
    var canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.ceil(viewport.width));
    canvas.height = Math.max(1, Math.ceil(viewport.height));
    var ctx = canvas.getContext("2d");
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    await page.render({ canvasContext: ctx, viewport: viewport }).promise;
    return { canvas: canvas, width: viewport.width / viewport.scale,
      height: viewport.height / viewport.scale };
  }

  /* Text layer per page: [{lines:[{text,size}]}]. Lines grouped by
   * vertical position; size from the text transform (for the basic
   * Markdown heading guess). Scanned pages yield no lines. */
  async function extractPages(entry, onPage, maxPages) {
    if (entry.pageCount > 500) {
      throw plainError("This PDF has " + entry.pageCount + " pages. Text tools here handle " +
        "at most 500 pages at a time — split it first, then extract each part.");
    }
    var pdf = await openPdfJs(entry);
    try {
      var pages = [];
      var limit = maxPages ? Math.min(pdf.numPages, maxPages) : pdf.numPages;
      for (var p = 1; p <= limit; p++) {
        var page = await pdf.getPage(p);
        var content = await page.getTextContent();
        var rows = [];
        content.items.forEach(function (item) {
          if (!item.str || !item.str.trim()) return;
          var x = item.transform[4];
          var y = item.transform[5];
          var size = Math.hypot(item.transform[2], item.transform[3]) || item.height || 0;
          var row = null;
          for (var i = 0; i < rows.length; i++) {
            if (Math.abs(rows[i].y - y) <= Math.max(2, size * 0.4)) { row = rows[i]; break; }
          }
          if (!row) { row = { y: y, parts: [], size: size }; rows.push(row); }
          row.parts.push({ x: x, str: item.str });
          row.size = Math.max(row.size, size);
        });
        rows.sort(function (a, b) { return b.y - a.y; });
        var lines = rows.map(function (row) {
          row.parts.sort(function (a, b) { return a.x - b.x; });
          var text = "";
          row.parts.forEach(function (part) {
            if (text && !/\s$/.test(text) && !/^\s/.test(part.str)) text += " ";
            text += part.str;
          });
          return { text: text.replace(/\s+/g, " ").trim(), size: row.size };
        }).filter(function (l) { return l.text; });
        pages.push({ lines: lines });
        if (onPage) onPage(p, pdf.numPages);
        await tick();
      }
      return pages;
    } finally {
      await pdf.destroy();
    }
  }

  /* ---------- page stage (edit / sign / redact) ---------- */
  var stageRenderToken = 0;

  function stageEntry() {
    return state.tool && state.tool.stage && state.files.length ? state.files[0] : null;
  }

  function renderStage() {
    if (!state.tool || !state.tool.stage) return;
    var entry = stageEntry();
    pageEditor.replaceChildren();
    if (!entry) {
      pageEditor.appendChild(el("p", "plm-page-note",
        "Pick a PDF above and its pages will appear here."));
      return;
    }
    var bar = el("div", "plm-stage-bar");
    bar.appendChild(miniButton("← Prev", "Previous page", state.stagePage <= 1, function () {
      state.stagePage--; renderStage();
    }));
    bar.appendChild(el("span", "plm-stage-label",
      "Page " + state.stagePage + " of " + entry.pageCount));
    bar.appendChild(miniButton("Next →", "Next page",
      state.stagePage >= entry.pageCount, function () {
        state.stagePage++; renderStage();
      }));
    var jump = numberInput("plm-stage-jump", state.stagePage, 1, entry.pageCount, 1);
    jump.setAttribute("aria-label", "Go to page");
    jump.addEventListener("change", function () {
      var v = Math.round(Core.clamp(parseFloat(jump.value), 1, entry.pageCount, state.stagePage));
      state.stagePage = v;
      renderStage();
    });
    bar.appendChild(jump);
    pageEditor.appendChild(bar);

    var stage = el("div", "plm-stage");
    stage.id = "plm-stage";
    var loading = el("p", "plm-page-note", "Rendering page…");
    stage.appendChild(loading);
    pageEditor.appendChild(stage);
    renderStageList();

    var token = ++stageRenderToken;
    var pageNumber = state.stagePage;
    (async function () {
      var pdf = null;
      try {
        pdf = await openPdfJs(entry);
        var rendered = await renderPageCanvas(pdf, pageNumber, 1.6, 12000000);
        if (token !== stageRenderToken || !stage.isConnected) return;
        rendered.canvas.className = "plm-stage-canvas";
        var overlay = el("div", "plm-stage-overlay");
        overlay.id = "plm-stage-overlay";
        stage.replaceChildren(rendered.canvas, overlay);
        drawOverlay(overlay);
        attachStagePointer(stage, overlay);
      } catch (err) {
        if (token === stageRenderToken && stage.isConnected) {
          stage.replaceChildren(el("p", "plm-page-note",
            "This page could not be rendered. The file may be damaged or password-protected."));
        }
      } finally {
        if (pdf) await pdf.destroy();
      }
    })();
  }

  function overlayBox(className, mark) {
    var box = el("div", className);
    box.style.left = (mark.x * 100) + "%";
    box.style.top = (mark.y * 100) + "%";
    box.style.width = (mark.w * 100) + "%";
    box.style.height = (mark.h * 100) + "%";
    return box;
  }

  function drawOverlay(overlay) {
    overlay = overlay || document.getElementById("plm-stage-overlay");
    if (!overlay) return;
    overlay.replaceChildren();
    var page = state.stagePage;
    if (state.tool.id === "redact") {
      (state.marks[page] || []).forEach(function (mark) {
        overlay.appendChild(overlayBox("plm-mark-redact", mark));
      });
    } else if (state.tool.id === "edit") {
      state.annotations.forEach(function (anno) {
        if (anno.page !== page && anno.page !== 0) return;
        if (anno.type === "text") {
          var t = el("div", "plm-mark-text", anno.text);
          t.style.left = (anno.x * 100) + "%";
          t.style.top = (anno.y * 100) + "%";
          t.style.color = anno.color;
          t.style.fontSize = Math.max(10, anno.size) + "px";
          overlay.appendChild(t);
        } else if (anno.type === "draw") {
          var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
          svg.setAttribute("class", "plm-mark-draw");
          svg.setAttribute("viewBox", "0 0 100 100");
          svg.setAttribute("preserveAspectRatio", "none");
          var line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
          line.setAttribute("points", anno.points.map(function (pt) {
            return (pt.x * 100) + "," + (pt.y * 100);
          }).join(" "));
          line.setAttribute("fill", "none");
          line.setAttribute("stroke", anno.color);
          line.setAttribute("stroke-width", "0.6");
          svg.appendChild(line);
          overlay.appendChild(svg);
        } else if (anno.type === "image") {
          var stageAspect = overlay.clientHeight
            ? overlay.clientWidth / overlay.clientHeight : 0.7;
          var imgBox = overlayBox("plm-mark-image",
            { x: anno.x, y: anno.y, w: anno.w, h: anno.h * stageAspect });
          imgBox.appendChild(el("span", null, "image"));
          overlay.appendChild(imgBox);
        } else {
          var box = overlayBox(
            anno.type === "highlight" ? "plm-mark-highlight" : "plm-mark-rect", anno);
          if (anno.type === "rect") box.style.borderColor = anno.color;
          if (anno.type === "highlight") box.style.background = anno.color + "59";
          overlay.appendChild(box);
        }
      });
    } else if (state.tool.id === "sign" && state.sigPlacement &&
        (state.sigPlacement.page === page || state.sigPlacement.page === 0)) {
      var widthPct = optNum("opt-sig-width", 32, 8, 90);
      var sigAspect = overlay.clientHeight
        ? overlay.clientWidth / overlay.clientHeight : 0.7;
      var sig = overlayBox("plm-mark-sig",
        { x: state.sigPlacement.x, y: state.sigPlacement.y, w: widthPct / 100,
          h: (widthPct / 100) * (200 / 640) * sigAspect });
      sig.appendChild(el("span", null, "signature here"));
      overlay.appendChild(sig);
    }
  }

  function renderStageList() {
    var old = document.getElementById("plm-stage-list");
    if (old) old.remove();
    if (!state.tool || !state.tool.stage || !state.files.length) return;
    var list = el("div", "plm-stage-list");
    list.id = "plm-stage-list";
    if (state.tool.id === "edit") {
      if (!state.annotations.length) {
        list.appendChild(el("p", "plm-page-note", "Nothing added yet."));
      }
      state.annotations.forEach(function (anno, index) {
        var row = el("div", "plm-file");
        row.appendChild(el("span", "plm-file-name",
          anno.type + (anno.text ? ": " + anno.text : "")));
        row.appendChild(el("span", "plm-file-meta",
          anno.page === 0 ? "every page" : "page " + anno.page));
        var actions = el("span", "plm-file-actions");
        actions.appendChild(miniButton("Remove", "Remove this item", false, function () {
          state.annotations.splice(index, 1);
          renderStage();
          updateRunState();
        }));
        row.appendChild(actions);
        list.appendChild(row);
      });
    } else if (state.tool.id === "redact") {
      var pages = Core.redactedPages(state.marks);
      if (!pages.length) {
        list.appendChild(el("p", "plm-page-note", "No redaction boxes yet."));
      }
      pages.forEach(function (p) {
        var row = el("div", "plm-file");
        row.appendChild(el("span", "plm-file-name",
          "Page " + p + ": " + state.marks[p].length + " box(es) — will be flattened"));
        var actions = el("span", "plm-file-actions");
        actions.appendChild(miniButton("Clear page", "Clear boxes on page " + p, false, function () {
          delete state.marks[p];
          renderStage();
          updateRunState();
        }));
        row.appendChild(actions);
        list.appendChild(row);
      });
    } else if (state.tool.id === "sign") {
      list.appendChild(el("p", "plm-page-note", state.sigPlacement
        ? "Signature will be placed on " +
          (state.sigPlacement.page === 0 ? "every page" : "page " + state.sigPlacement.page) +
          ". Click again to move it."
        : "Click on the page where the signature should go."));
    }
    pageEditor.appendChild(list);
  }

  function attachStagePointer(stage, overlay) {
    var drag = null;
    function normPoint(e) {
      var rect = overlay.getBoundingClientRect();
      return {
        x: Core.clamp((e.clientX - rect.left) / rect.width, 0, 1, 0),
        y: Core.clamp((e.clientY - rect.top) / rect.height, 0, 1, 0)
      };
    }
    overlay.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      overlay.setPointerCapture(e.pointerId);
      var pt = normPoint(e);
      drag = { start: pt, points: [pt], preview: null };
    });
    overlay.addEventListener("pointermove", function (e) {
      if (!drag) return;
      var pt = normPoint(e);
      drag.points.push(pt);
      var toolId = state.tool.id;
      var annoType = toolId === "edit" ? opt("opt-anno-type") : null;
      if (toolId === "redact" || annoType === "rect" || annoType === "highlight") {
        var mark = Core.normalizeMark(drag.start.x, drag.start.y, pt.x, pt.y);
        if (drag.preview) drag.preview.remove();
        drag.preview = null;
        if (mark) {
          drag.preview = overlayBox(
            toolId === "redact" ? "plm-mark-redact" :
            annoType === "highlight" ? "plm-mark-highlight" : "plm-mark-rect", mark);
          overlay.appendChild(drag.preview);
        }
      }
    });
    overlay.addEventListener("pointerup", function (e) {
      if (!drag) return;
      var start = drag.start;
      var points = drag.points;
      var end = normPoint(e);
      drag = null;
      finishStageGesture(start, end, points);
    });
    overlay.addEventListener("pointercancel", function () { drag = null; drawOverlay(overlay); });
  }

  async function finishStageGesture(start, end, points) {
    var page = state.stagePage;
    var gestureTool = state.tool;
    var gestureFile = state.files[0];
    // Async work below (text probe, image decode) must not land
    // on a different file/tool than the one gestured on.
    function gestureStillValid() {
      return state.tool === gestureTool && state.files[0] === gestureFile;
    }
    if (state.tool.id === "redact") {
      var mark = Core.normalizeMark(start.x, start.y, end.x, end.y);
      if (!mark) { drawOverlay(); return; }
      if (!state.marks[page]) state.marks[page] = [];
      state.marks[page].push(mark);
      renderStage();
      updateRunState();
      return;
    }
    if (state.tool.id === "sign") {
      var allPages = document.getElementById("opt-sig-all").checked;
      state.sigPlacement = { page: allPages ? 0 : page, x: start.x, y: start.y };
      renderStage();
      updateRunState();
      return;
    }
    if (state.tool.id !== "edit") return;
    if (state.annotations.length >= 200) {
      showError("That is 200 added items already. Save this PDF, then edit the result if you need more.");
      return;
    }
    var type = opt("opt-anno-type");
    var color = opt("opt-anno-color") || "#d9483b";
    var size = optNum("opt-anno-size", 16, 6, 72);
    var annoPage = document.getElementById("opt-anno-all").checked ? 0 : page;
    if (type === "text") {
      var text = opt("opt-anno-text").trim();
      if (!text) { showError("Type the text to add first, then click on the page."); return; }
      try {
        var probe = await (await PDFLib.PDFDocument.create())
          .embedFont(PDFLib.StandardFonts.Helvetica);
        probe.encodeText(text);
      } catch (err) {
        showError("That text has characters this tool cannot stamp yet — plain letters, numbers, and punctuation work.");
        return;
      }
      if (!gestureStillValid()) return;
      state.annotations.push({ page: annoPage, type: "text", text: text,
        x: start.x, y: start.y, color: color, size: size });
    } else if (type === "rect" || type === "highlight") {
      var rect = Core.normalizeMark(start.x, start.y, end.x, end.y);
      if (!rect) { drawOverlay(); return; }
      state.annotations.push({ page: annoPage, type: type, x: rect.x, y: rect.y,
        w: rect.w, h: rect.h, color: color, size: size });
    } else if (type === "draw") {
      if (points.length < 2) { drawOverlay(); return; }
      var stride = Math.max(1, Math.ceil(points.length / 400));
      var thinned = points.filter(function (_, i) { return i % stride === 0 || i === points.length - 1; });
      state.annotations.push({ page: annoPage, type: "draw", points: thinned,
        color: color, size: Math.max(1, size / 8) });
    } else if (type === "image") {
      var fileInput = document.getElementById("opt-anno-image");
      var file = fileInput && fileInput.files && fileInput.files[0];
      if (!file) { showError("Choose the image to place first, then click on the page."); return; }
      var normalized;
      try {
        normalized = await normalizeImageFile(file, "placed");
      } catch (err) {
        showError(err.plain ? err.message : "That image could not be read.");
        return;
      }
      if (!gestureStillValid()) return;
      var ratio = normalized.height / normalized.width;
      var w = optNum("opt-anno-imgw", 30, 5, 100) / 100;
      state.annotations.push({ page: annoPage, type: "image", x: start.x, y: start.y,
        w: w, h: w * ratio, bytes: normalized.bytes, imageType: normalized.type,
        color: color, size: size });
    }
    showError("");
    renderStage();
    updateRunState();
  }

  /* ---------- signature pad / typed / uploaded ---------- */
  var sigPad = null; // {canvas, dirty}

  function buildSignaturePad(host) {
    host.replaceChildren();
    host.appendChild(el("p", "plm-page-note",
      "Draw your signature in this box (finger, mouse, or stylus):"));
    var canvas = document.createElement("canvas");
    canvas.id = "plm-sig-pad";
    canvas.className = "plm-sig-pad";
    canvas.width = 640;
    canvas.height = 200;
    host.appendChild(canvas);
    var ctx = canvas.getContext("2d");
    ctx.lineWidth = 3;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.strokeStyle = "#1a1a2e";
    sigPad = { canvas: canvas, dirty: false };
    var drawing = false;
    var last = null;
    function pos(e) {
      var rect = canvas.getBoundingClientRect();
      return { x: (e.clientX - rect.left) * canvas.width / rect.width,
        y: (e.clientY - rect.top) * canvas.height / rect.height };
    }
    canvas.addEventListener("pointerdown", function (e) {
      e.preventDefault();
      canvas.setPointerCapture(e.pointerId);
      drawing = true;
      last = pos(e);
    });
    canvas.addEventListener("pointermove", function (e) {
      if (!drawing) return;
      var pt = pos(e);
      ctx.beginPath();
      ctx.moveTo(last.x, last.y);
      ctx.lineTo(pt.x, pt.y);
      ctx.stroke();
      last = pt;
      sigPad.dirty = true;
    });
    ["pointerup", "pointercancel"].forEach(function (type) {
      canvas.addEventListener(type, function () { drawing = false; });
    });
    var clear = miniButton("Clear signature", "Clear the drawn signature", false, function () {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      sigPad.dirty = false;
    });
    host.appendChild(clear);
  }

  /* Decode an uploaded image honouring EXIF orientation and
   * re-encode it, so EXIF (GPS/device) never rides into the
   * output PDF and rotated phone photos are not sideways.
   * Same caps as the 8a image intake. Throws plain errors. */
  async function normalizeImageFile(file, what) {
    if (file.size > Core.MAX_FILE_BYTES) {
      throw plainError("That " + what + " image is over 50 MB. Use a smaller image.");
    }
    var raw = new Uint8Array(await file.arrayBuffer());
    var isPng = raw[0] === 0x89 && raw[1] === 0x50;
    var isJpg = raw[0] === 0xff && raw[1] === 0xd8;
    if (!isPng && !isJpg) throw plainError("That " + what + " image is not a JPG or PNG.");
    var bitmap;
    try {
      bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    } catch (e) {
      throw plainError("That " + what + " image could not be read. It may be damaged.");
    }
    if (bitmap.width > 12000 || bitmap.height > 12000 ||
        bitmap.width * bitmap.height > 80000000) {
      bitmap.close();
      throw plainError("That " + what + " image is extremely large. Resize it smaller, then try again.");
    }
    var canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    canvas.getContext("2d").drawImage(bitmap, 0, 0);
    var dims = { width: bitmap.width, height: bitmap.height };
    bitmap.close();
    var blob = await new Promise(function (resolve) {
      canvas.toBlob(resolve, isPng ? "image/png" : "image/jpeg", 0.92);
    });
    if (!blob) throw plainError("That " + what + " image could not be prepared.");
    return { bytes: new Uint8Array(await blob.arrayBuffer()),
      type: isPng ? "png" : "jpg", width: dims.width, height: dims.height };
  }

  /* Signature image bytes from the chosen mode. Throws plain errors. */
  async function signatureImage() {
    var mode = opt("opt-sig-mode");
    if (mode === "upload") {
      var fileInput = document.getElementById("opt-sig-file");
      var file = fileInput && fileInput.files && fileInput.files[0];
      if (!file) throw plainError("Choose a signature image first (JPG or PNG).");
      return normalizeImageFile(file, "signature");
    }
    var canvas = document.createElement("canvas");
    canvas.width = 640;
    canvas.height = 200;
    var ctx = canvas.getContext("2d");
    if (mode === "type") {
      var name = opt("opt-sig-name").trim();
      if (!name) throw plainError("Type your name for the typed signature first.");
      ctx.fillStyle = "#1a1a2e";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      var fontSize = 72;
      ctx.font = "italic " + fontSize + "px 'Segoe Script','Brush Script MT','Apple Chancery',cursive";
      while (ctx.measureText(name).width > canvas.width - 40 && fontSize > 20) {
        fontSize -= 4;
        ctx.font = "italic " + fontSize + "px 'Segoe Script','Brush Script MT','Apple Chancery',cursive";
      }
      ctx.fillText(name, canvas.width / 2, canvas.height / 2);
    } else {
      if (!sigPad || !sigPad.dirty) {
        throw plainError("Draw your signature in the box first.");
      }
      ctx.drawImage(sigPad.canvas, 0, 0);
    }
    var blob = await new Promise(function (resolve) { canvas.toBlob(resolve, "image/png"); });
    if (!blob) throw plainError("The signature could not be prepared. Try drawing it again.");
    return { bytes: new Uint8Array(await blob.arrayBuffer()), type: "png",
      width: canvas.width, height: canvas.height };
  }

  /* ---------- scan: camera capture ---------- */
  var cameraGeneration = 0;
  function stopCamera() {
    cameraGeneration++;
    if (state.cameraStream) {
      state.cameraStream.getTracks().forEach(function (t) { t.stop(); });
      state.cameraStream = null;
    }
  }

  function buildScanControls(host) {
    host.replaceChildren();
    var row = el("div", "plm-download-row");
    var startBtn = el("button", "plm-mini", "Turn on camera");
    startBtn.type = "button";
    startBtn.id = "plm-camera-start";
    var captureBtn = el("button", "plm-mini", "Capture page");
    captureBtn.type = "button";
    captureBtn.id = "plm-camera-capture";
    captureBtn.disabled = true;
    var stopBtn = el("button", "plm-mini", "Turn off camera");
    stopBtn.type = "button";
    stopBtn.disabled = true;
    row.appendChild(startBtn);
    row.appendChild(captureBtn);
    row.appendChild(stopBtn);
    host.appendChild(row);
    var video = document.createElement("video");
    video.id = "plm-camera-video";
    video.className = "plm-camera-video";
    video.setAttribute("playsinline", "");
    video.muted = true;
    video.hidden = true;
    host.appendChild(video);

    startBtn.addEventListener("click", async function () {
      showError("");
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        showError("This browser does not offer camera access here. You can still add photos or images above.");
        return;
      }
      startBtn.disabled = true;
      var generation = ++cameraGeneration;
      try {
        var stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: "environment" }, audio: false
        });
        // Tool switched/closed (or camera stopped) while the
        // permission prompt was up: never leave a live stream
        // with no visible stop button.
        if (generation !== cameraGeneration || !state.tool ||
            state.tool.id !== "scan" || !video.isConnected) {
          stream.getTracks().forEach(function (t) { t.stop(); });
          return;
        }
        state.cameraStream = stream;
        video.srcObject = state.cameraStream;
        video.hidden = false;
        await video.play();
        captureBtn.disabled = false;
        stopBtn.disabled = false;
        setStatus("Camera on — frame the page, then Capture page. Video stays on your device.");
      } catch (err) {
        stopCamera();
        startBtn.disabled = false;
        var name = String(err && err.name || "");
        showError(name === "NotAllowedError" || name === "SecurityError"
          ? "Camera permission was denied, so scanning by camera cannot start. Allow camera access in your browser settings, or add photos/images above instead."
          : "The camera could not be started on this device. You can still add photos or images above.");
      }
    });
    captureBtn.addEventListener("click", async function () {
      if (!state.cameraStream || !video.videoWidth) return;
      var canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      var blob = await new Promise(function (resolve) {
        canvas.toBlob(resolve, "image/jpeg", 0.9);
      });
      if (!blob) { showError("That capture failed. Try again."); return; }
      if (state.files.length >= 100) {
        showError("That is 100 pages already — run the tool, then scan more into another PDF.");
        return;
      }
      var n = state.files.filter(function (f) { return f.captured; }).length + 1;
      state.files.push({
        name: "scan-page-" + n + ".jpg", size: blob.size, kind: "image",
        bytes: new Uint8Array(await blob.arrayBuffer()), imageType: "jpg",
        width: canvas.width, height: canvas.height, captured: true
      });
      renderFiles();
      setStatus("Captured page " + n + ". Capture more, or run the tool.");
    });
    stopBtn.addEventListener("click", function () {
      stopCamera();
      video.srcObject = null;
      video.hidden = true;
      captureBtn.disabled = true;
      stopBtn.disabled = true;
      startBtn.disabled = false;
      setStatus("");
    });
  }

  /* ---------- forms + metadata preparation ---------- */
  function formFieldKind(field) {
    if (field instanceof PDFLib.PDFTextField) return "text";
    if (field instanceof PDFLib.PDFCheckBox) return "checkbox";
    if (field instanceof PDFLib.PDFRadioGroup) return "radio";
    if (field instanceof PDFLib.PDFDropdown) return "dropdown";
    if (field instanceof PDFLib.PDFOptionList) return "optionlist";
    if (field instanceof PDFLib.PDFButton) return "button";
    if (field instanceof PDFLib.PDFSignature) return "signature";
    return "unknown";
  }

  async function prepareTool() {
    var dyn = document.getElementById("plm-dynamic");
    if (!dyn || !state.tool) return;
    if (state.tool.id === "sign") {
      if (!document.getElementById("plm-sig-pad")) buildSignaturePad(dyn);
      return;
    }
    if (state.tool.id === "scan") {
      if (!document.getElementById("plm-camera-start")) buildScanControls(dyn);
      return;
    }
    if (!state.files.length) { dyn.replaceChildren(); return; }
    var entry = state.files[0];
    var key = state.tool.id + ":" + entry.name + ":" + entry.size;
    if (state.preparedKey === key) return;
    state.preparedKey = key;
    dyn.replaceChildren(el("p", "plm-page-note", "Reading the PDF…"));
    try {
      var doc = await loadDoc(entry);
      if (state.preparedKey !== key) return;
      if (state.tool.id === "forms") buildFormFields(dyn, doc);
      else if (state.tool.id === "metadata") buildMetadataFields(dyn, doc, entry);
    } catch (err) {
      dyn.replaceChildren(el("p", "plm-page-note",
        "This PDF could not be read. It may be damaged or password-protected."));
    }
  }

  function buildFormFields(host, doc) {
    host.replaceChildren();
    var fields = [];
    try { fields = doc.getForm().getFields(); } catch (e) { fields = []; }
    if (!fields.length) {
      host.appendChild(el("p", "plm-note-text",
        "This PDF has no fillable form fields, so there is nothing to fill. " +
        "To write on it anyway, use Edit PDF or Sign PDF."));
      return;
    }
    host.appendChild(el("p", "plm-page-note",
      fields.length + " fillable field(s) found. Type your answers, then run the tool." +
      (fields.length > 200 ? " Showing the first 200 fields." : "")));
    fields.slice(0, 200).forEach(function (pdfField, index) {
      var kind = formFieldKind(pdfField);
      var name = pdfField.getName();
      var id = "plm-form-" + index;
      var control;
      if (kind === "text") {
        var value = "";
        try { value = pdfField.getText() || ""; } catch (e) { value = ""; }
        if (pdfField.isMultiline && pdfField.isMultiline()) {
          control = el("textarea");
          control.rows = 3;
          control.value = value;
        } else {
          control = textInput(id, "", value);
        }
        control.id = id;
        control.dataset.fieldName = name;
        control.dataset.fieldKind = kind;
        host.appendChild(field(name, control));
      } else if (kind === "checkbox") {
        var wrap = checkInput(id, name, pdfField.isChecked());
        var box = wrap.querySelector("input");
        box.dataset.fieldName = name;
        box.dataset.fieldKind = kind;
        host.appendChild(wrap);
      } else if (kind === "radio" || kind === "dropdown" || kind === "optionlist") {
        var options = [];
        try { options = pdfField.getOptions(); } catch (e) { options = []; }
        var selected = "";
        try {
          selected = kind === "radio" ? (pdfField.getSelected() || "")
            : ((pdfField.getSelected() || [])[0] || "");
        } catch (e) { selected = ""; }
        var pairs = [["", "(leave blank)"]].concat(options.map(function (o) { return [o, o]; }));
        control = selectInput(id, pairs, selected);
        control.dataset.fieldName = name;
        control.dataset.fieldKind = kind;
        host.appendChild(field(name, control));
      } else {
        host.appendChild(el("p", "plm-page-note",
          name + " — a " + kind + " field; this tool leaves it unchanged."));
      }
    });
  }

  function buildMetadataFields(host, doc, entry) {
    host.replaceChildren();
    function safe(fn) { try { return fn() || ""; } catch (e) { return ""; } }
    var created = safe(function () {
      var d = doc.getCreationDate(); return d ? d.toLocaleString() : "";
    });
    var modified = safe(function () {
      var d = doc.getModificationDate(); return d ? d.toLocaleString() : "";
    });
    host.appendChild(el("p", "plm-page-note",
      entry.pageCount + " page(s)" +
      (created ? " · created " + created : "") +
      (modified ? " · modified " + modified : "") +
      (safe(function () { return doc.getProducer(); })
        ? " · producer " + doc.getProducer() : "")));
    host.appendChild(field("Title", textInput("plm-meta-title", "",
      safe(function () { return doc.getTitle(); }))));
    host.appendChild(field("Author", textInput("plm-meta-author", "",
      safe(function () { return doc.getAuthor(); }))));
    host.appendChild(field("Subject", textInput("plm-meta-subject", "",
      safe(function () { return doc.getSubject(); }))));
    host.appendChild(field("Keywords (comma separated)", textInput("plm-meta-keywords", "",
      safe(function () { return doc.getKeywords(); }))));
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

  /* SERVER-TOOLS-BEGIN (issue #112): the only network upload code
   * on this page. Only the six server tools reach it; every other
   * tool is pinned no-network by tests. Passwords are sent once
   * over HTTPS to GroundTruth, processed in memory, never stored,
   * and cleared from the form after the run. */
  async function runServerTool(toolId) {
    try {
      return await runServerToolInner(toolId);
    } finally {
      // Clear password fields whatever happened, including a
      // rejected fetch (offline/abort).
      ["opt-new-password", "opt-confirm-password", "opt-current-password", "opt-password"]
        .forEach(function (id) {
          var node = document.getElementById(id);
          if (node) node.value = "";
        });
    }
  }

  async function runServerToolInner(toolId) {
    var entry = state.files[0];
    var response;
    if (toolId === "html-to-pdf" && opt("opt-html").trim()) {
      response = await fetch("/api/v1/pdf-tools/html-to-pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ html: opt("opt-html") })
      });
    } else if (toolId === "web-to-pdf") {
      var url = opt("opt-url").trim();
      if (!url) throw plainError("Paste a web address first, like https://example.com/article.");
      response = await fetch("/api/v1/pdf-tools/web-to-pdf", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url })
      });
    } else {
      var form = new FormData();
      form.append("file", new Blob([entry.bytes],
        { type: entry.kind === "pdf" ? "application/pdf" : "application/octet-stream" }),
        entry.name);
      if (toolId === "protect") {
        var problem = Core.validateNewPassword(opt("opt-new-password"), opt("opt-confirm-password"));
        if (problem) throw plainError(problem);
        form.append("password", opt("opt-new-password"));
        form.append("current_password", opt("opt-current-password"));
        form.append("allow_print", document.getElementById("opt-allow-print").checked ? "true" : "false");
        form.append("allow_copy", document.getElementById("opt-allow-copy").checked ? "true" : "false");
      } else if (toolId === "unlock") {
        form.append("password", opt("opt-password"));
      } else if (toolId === "compress") {
        form.append("level", opt("opt-level"));
        form.append("password", opt("opt-password"));
      } else if (["pdf-to-word", "pdf-to-excel", "pdf-to-powerpoint"].indexOf(toolId) >= 0) {
        form.append("password", opt("opt-password"));
      } else if (["word-to-pdf", "excel-to-pdf", "powerpoint-to-pdf",
                  "office-to-pdf", "html-to-pdf"].indexOf(toolId) >= 0) {
        // File only; nothing else to send.
      } else {
        form.append("password", opt("opt-password"));
      }
      response = await fetch("/api/v1/pdf-tools/" + toolId, { method: "POST", body: form });
    }

    if (!response.ok) {
      var detail = "";
      try {
        var payload = await response.json();
        detail = payload && payload.detail ? String(payload.detail) : "";
      } catch (e) { detail = ""; }
      throw plainError(detail ||
        "GroundTruth could not finish this tool run. Nothing was stored; try again in a minute.");
    }
    var blob = await response.blob();
    var disposition = response.headers.get("Content-Disposition") || "";
    var match = disposition.match(/filename="([^"]+)"/);
    var filename = match ? match[1] : "groundtruth-tool-result.pdf";
    var noteText = response.headers.get("X-GT-Note") || "Done.";
    var pages = response.headers.get("X-GT-Pages");
    if (pages) noteText += " (" + pages + (pages === "1" ? " page" : " pages") +
      ", " + fmtSize(blob.size) + ".)";
    noteText += " Processed on GroundTruth in memory — not stored.";
    var downloads = [{ blob: blob, filename: filename }];
    if (toolId === "compress") {
      var before = parseInt(response.headers.get("X-GT-Before-Bytes") || "0", 10);
      var after = parseInt(response.headers.get("X-GT-After-Bytes") || "0", 10);
      if (before && after) {
        noteText += " Before " + fmtSize(before) + ", after " + fmtSize(after) + ". " +
          Core.compressSummary(before, after);
      }
      if (response.headers.get("X-GT-Larger") === "1" && entry) {
        downloads.push({
          blob: new Blob([entry.bytes], { type: "application/pdf" }),
          filename: entry.name,
          label: "Download your original instead"
        });
      }
    }
    showDownloads(downloads, noteText);
  }

  /* OCR-to-Office: OCR ran in this tab; only the extracted text
   * lines upload (in memory, not stored) to build the file. */
  async function runOcrTextTool(toolId, pagesText, filename) {
    var endpoint = toolId === "pdf-to-word-ocr" ? "ocr-to-word" : "ocr-to-excel";
    var response = await fetch("/api/v1/pdf-tools/" + endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pages: pagesText })
    });
    if (!response.ok) {
      var detail = "";
      try {
        var payload = await response.json();
        detail = payload && payload.detail ? String(payload.detail) : "";
      } catch (e) { detail = ""; }
      throw plainError(detail ||
        "GroundTruth could not build that file from the OCR text. Nothing was stored.");
    }
    var blob = await response.blob();
    var disposition = response.headers.get("Content-Disposition") || "";
    var match = disposition.match(/filename="([^"]+)"/);
    var noteText = (response.headers.get("X-GT-Note") || "Done.") +
      " OCR ran in your browser; only the extracted text uploaded, in memory, not stored.";
    showDownloads([{ blob: blob,
      filename: match ? match[1] : "groundtruth-ocr-result" }], noteText);
  }
  /* Same-origin vendored font for the OCR text layer (not an
   * upload; fenced here so every fetch stays in one place). */
  async function fetchVendoredFont() {
    var response = await fetch(
      "/static/vendor/fonts/NotoSansDevanagari-Regular.ttf");
    if (!response.ok) throw plainError("Font download failed.");
    return response.arrayBuffer();
  }
  /* AI tools (issue #116): only extracted/pasted text uploads. */
  async function postAiTool(toolId, payload) {
    var response = await fetch("/api/v1/pdf-tools/" + toolId, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    var data = null;
    try { data = await response.json(); } catch (e) { data = null; }
    if (!response.ok) {
      throw plainError((data && typeof data.detail === "string" && data.detail) ||
        "GroundTruth could not finish this AI run. Nothing was stored; try again in a minute.");
    }
    return data;
  }

  /* Workflow server step (issue #116): one PDF blob in, one out. */
  async function postPdfToolBlob(toolId, blob, filename, fields) {
    var form = new FormData();
    form.append("file", blob, filename);
    Object.keys(fields || {}).forEach(function (key) {
      form.append(key, fields[key]);
    });
    var response = await fetch("/api/v1/pdf-tools/" + toolId,
      { method: "POST", body: form });
    if (!response.ok) {
      var detail = "";
      try {
        var payload = await response.json();
        detail = payload && payload.detail ? String(payload.detail) : "";
      } catch (e) { detail = ""; }
      throw plainError(detail ||
        "GroundTruth could not finish the " + toolId + " step. Nothing was stored.");
    }
    return response.blob();
  }
  /* SERVER-TOOLS-END */


  /* ---------- OCR (issue #114, client-side Tesseract.js) ----------
   * The engine + language data are vendored same-origin and loaded
   * lazily on first OCR run (~7 MB English). The scanned file never
   * uploads. WASM compilation needs the 'wasm-unsafe-eval' CSP
   * allowance scoped to this page + the vendored tesseract assets. */
  var tesseractPromise = null;
  function loadScriptOnce(src) {
    return new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = src;
      script.onload = resolve;
      script.onerror = function () {
        reject(plainError("The OCR engine could not be downloaded. " +
          "Check your connection and try again."));
      };
      document.head.appendChild(script);
    });
  }
  function loadTesseract() {
    if (!tesseractPromise) {
      tesseractPromise = loadScriptOnce("/static/vendor/tesseract/tesseract.min.js")
        .then(function () {
          if (!window.Tesseract) throw plainError("The OCR engine did not start.");
          return window.Tesseract;
        });
    }
    return tesseractPromise;
  }
  async function createOcrWorker(langs, onProgress) {
    var Tesseract = await loadTesseract();
    // Directory: the loader picks plain/SIMD/relaxed-SIMD LSTM
    // core for this device (all three vendored, issue #114).
    var core = "/static/vendor/tesseract";
    return Tesseract.createWorker(langs, 1, {
      workerPath: "/static/vendor/tesseract/worker.min.js",
      corePath: core,
      langPath: "/static/vendor/tesseract-lang",
      gzip: true,
      cacheMethod: "none",
      workerBlobURL: false,
      logger: function (m) {
        if (onProgress && m && typeof m.progress === "number") {
          onProgress(m.status || "", m.progress);
        }
      }
    });
  }
  function ocrWords(data) {
    var words = [];
    function take(list) {
      (list || []).forEach(function (w) {
        if (w && w.text && w.bbox) {
          words.push({ text: w.text, confidence: w.confidence || 0,
            x0: w.bbox.x0, y0: w.bbox.y0, x1: w.bbox.x1, y1: w.bbox.y1 });
        }
      });
    }
    if (data.words && data.words.length) take(data.words);
    (data.blocks || []).forEach(function (block) {
      (block.paragraphs || []).forEach(function (para) {
        (para.lines || []).forEach(function (line) { take(line.words); });
      });
    });
    return words;
  }
  /* OCR the chosen file. Returns [{text, lines, words, width, height,
   * pageNumber}] with canvas pixel coordinates for word boxes. */
  async function runOcr(entry) {
    var langValue = opt("opt-ocr-lang") || "eng";
    var langs = langValue.split("+");
    var pagesWanted = null;
    var pdf = null;
    var jobs = [];
    if (entry.kind === "image") {
      jobs.push({ pageNumber: 1, keepCanvas: true, render: async function () {
        var bitmap = await createImageBitmap(entry.file, { imageOrientation: "from-image" });
        var scale = Math.min(1, 3500 / Math.max(bitmap.width, bitmap.height));
        var canvas = document.createElement("canvas");
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        bitmap.close();
        return { canvas: canvas, width: canvas.width * 72 / 200,
          height: canvas.height * 72 / 200 };
      } });
    } else {
      pagesWanted = selectedPages(entry.pageCount, false);
      if (pagesWanted.length > 30) {
        throw plainError("OCR handles at most 30 pages per run — name a range " +
          "like 1-30, then run the rest separately.");
      }
      pdf = await openPdfJs(entry);
      pagesWanted.forEach(function (pageNumber) {
        jobs.push({ pageNumber: pageNumber, keepCanvas: false,
          render: function () {
            return renderPageCanvas(pdf, pageNumber, 2.8, 16000000);
          } });
      });
    }
    setStatus("Downloading the OCR engine (first run only, about 7 MB)…");
    var worker = null;
    try {
      worker = await createOcrWorker(langs, function (status, progress) {
        if (status.indexOf("recognizing") >= 0) return;
        setStatus("Preparing OCR: " + status + "…");
      });
      var results = [];
      for (var p = 0; p < jobs.length; p++) {
        setStatus("Reading page " + jobs[p].pageNumber + " with OCR (" +
          (p + 1) + " of " + jobs.length + ")…");
        // One page at a time: render, recognise, release the canvas
        // (retaining 30 full-page canvases can crash mobile tabs).
        var rendered = await jobs[p].render();
        var recognized = await worker.recognize(
          rendered.canvas, {}, { text: true, blocks: true });
        var data = recognized.data || {};
        var text = (data.text || "").trim();
        results.push({
          pageNumber: jobs[p].pageNumber,
          canvas: jobs[p].keepCanvas ? rendered.canvas : null,
          canvasWidth: rendered.canvas.width,
          canvasHeight: rendered.canvas.height,
          pageWidth: rendered.width,
          pageHeight: rendered.height,
          text: text,
          lines: text ? text.split(/\n+/).map(function (l) { return l.trim(); })
            .filter(Boolean) : [],
          words: ocrWords(data)
        });
        if (!jobs[p].keepCanvas) {
          rendered.canvas.width = 0;
          rendered.canvas.height = 0;
        }
        setProgress((p + 1) / jobs.length);
        await tick();
      }
      return results;
    } catch (err) {
      if (err && err.plain) throw err;
      throw plainError("OCR could not read this file. It may be too faint, " +
        "too small, or in a language other than the one chosen. Nothing was uploaded.");
    } finally {
      if (worker) { try { await worker.terminate(); } catch (e) { /* done */ } }
      if (pdf) { try { await pdf.destroy(); } catch (e) { /* done */ } }
    }
  }
  /* Searchable PDF: original pages (or the image) plus an invisible
   * text layer at each word's position, so search/copy work. */
  async function buildSearchablePdf(entry, results) {
    var out;
    var byPage = {};
    results.forEach(function (r) { byPage[r.pageNumber] = r; });
    if (entry.kind === "image") {
      out = await PDFLib.PDFDocument.create();
      var blob = await new Promise(function (resolve) {
        results[0].canvas.toBlob(resolve, "image/jpeg", 0.92);
      });
      var img = await out.embedJpg(new Uint8Array(await blob.arrayBuffer()));
      var page = out.addPage([results[0].pageWidth, results[0].pageHeight]);
      page.drawImage(img, { x: 0, y: 0,
        width: results[0].pageWidth, height: results[0].pageHeight });
    } else {
      out = await loadDoc(entry);
    }
    var font = await out.embedFont(PDFLib.StandardFonts.Helvetica);
    var devaFont = null;
    var needsDeva = results.some(function (r) {
      return /[\u0900-\u097F]/.test(r.text);
    });
    if (needsDeva) {
      try {
        await loadScriptOnce("/static/vendor/fontkit.umd.min.js");
        out.registerFontkit(window.fontkit);
        var fontBytes = await fetchVendoredFont();
        devaFont = await out.embedFont(fontBytes, { subset: true });
      } catch (e) { devaFont = null; }
    }
    var placed = 0;
    var skipped = 0;
    results.forEach(function (result) {
      var page = out.getPage(entry.kind === "image" ? 0 : result.pageNumber - 1);
      var box = page.getCropBox();
      var rotation = page.getRotation().angle || 0;
      var visual = Core.visualSize(box, rotation);
      var scaleX = visual.width / result.canvasWidth;
      var scaleY = visual.height / result.canvasHeight;
      result.words.forEach(function (word) {
        if (word.confidence && word.confidence < 30) return;
        var isDeva = /[\u0900-\u097F]/.test(word.text);
        var useFont = isDeva && devaFont ? devaFont : font;
        try { useFont.encodeText(word.text); } catch (e) { skipped++; return; }
        var size = Math.max(4, (word.y1 - word.y0) * scaleY * 0.9);
        var nx = word.x0 / result.canvasWidth;
        var ny = word.y1 / result.canvasHeight;
        var point = Core.normToPdf(nx, ny, box, rotation);
        try {
          page.drawText(word.text, {
            x: point.x, y: point.y, size: size, font: useFont,
            opacity: 0, rotate: PDFLib.degrees(rotation)
          });
          placed++;
        } catch (e) { skipped++; }
      });
    });
    return { doc: out, placed: placed, skipped: skipped };
  }

  /* ---------- AI tools + workflow (issue #116) ---------- */
  var AI_MAX_PAGES = 60;
  var AI_MAX_CHARS = 60000;

  /* Page-tagged text for the AI tools: from the picked PDF (text
   * extracted here) or pasted text as page 1. Caps applied here and
   * stated in the result; the server enforces the same caps. */
  async function aiPages() {
    var pasted = opt("opt-ai-text").trim();
    if (state.files.length && pasted) {
      throw plainError("You picked a PDF and pasted text — remove one so it is " +
        "clear which document to use.");
    }
    if (!state.files.length && pasted) {
      return { pages: [{ page: 1, text: pasted.slice(0, AI_MAX_CHARS) }],
        truncated: pasted.length > AI_MAX_CHARS, totalPages: 1, source: "pasted text" };
    }
    var entry = state.files[0];
    if (!entry) throw plainError("Pick a PDF or paste text first.");
    setStatus("Extracting text in your browser…");
    var extracted = await extractPages(entry, function (p, t) {
      setProgress(p / t * 0.5);
    }, AI_MAX_PAGES);
    var pages = [];
    var chars = 0;
    var truncated = extracted.length > AI_MAX_PAGES;
    for (var i = 0; i < Math.min(extracted.length, AI_MAX_PAGES); i++) {
      var text = extracted[i].lines.map(function (l) { return l.text; }).join("\n");
      if (chars + text.length > AI_MAX_CHARS) {
        text = text.slice(0, Math.max(0, AI_MAX_CHARS - chars));
        truncated = true;
      }
      chars += text.length;
      pages.push({ page: i + 1, text: text });
      if (chars >= AI_MAX_CHARS) { truncated = truncated || i + 1 < extracted.length; break; }
    }
    if (!pages.some(function (pg) { return pg.text.trim(); })) {
      throw plainError("This PDF has no text layer to read — it is probably scanned " +
        "images. Run the OCR PDF tool first, then use the searchable copy here.");
    }
    return { pages: pages, truncated: truncated || entry.pageCount > AI_MAX_PAGES,
      totalPages: entry.pageCount, source: entry.name };
  }

  function pageRefs(pages) {
    return "(p. " + pages.join(", ") + ")";
  }

  function summaryMarkdown(result, source, truncatedNote) {
    var lines = ["# Summary", "", result.overview, "", "## Key points", ""];
    result.key_points.forEach(function (point) {
      lines.push("- " + point.text + " " + pageRefs(point.pages));
    });
    result.sections.forEach(function (section) {
      lines.push("", "## " + section.heading, "");
      section.points.forEach(function (point) {
        lines.push("- " + point.text + " " + pageRefs(point.pages));
      });
    });
    lines.push("", "---", "AI summary of " + source +
      " by GroundTruth. Page references were checked against the supplied pages; " +
      "check important points against the original." +
      (truncatedNote ? " " + truncatedNote : ""));
    return lines.join("\n") + "\n";
  }

  async function runSummarizer() {
    var input = await aiPages();
    setStatus("Summarising — extracted text sent to GroundTruth + Gemini, not stored…");
    setProgress(0.6);
    var result = await postAiTool("ai-summarize", {
      pages: input.pages,
      length: opt("opt-ai-length") || "medium",
      language: opt("opt-ai-language") || "en"
    });
    setProgress(1);
    var truncatedNote = input.truncated
      ? "Only the first " + result.pages_used + " page(s) / " + AI_MAX_CHARS +
        " characters were summarised (AI cap) — the rest was cut. Split the PDF to summarise the remainder."
      : "";
    var wrap = el("div", "plm-ai-result");
    wrap.appendChild(el("h3", "plm-ai-heading", "Overview (AI-written — verify)"));
    wrap.appendChild(el("p", null, result.overview));
    if (result.key_points.length) {
      wrap.appendChild(el("h3", "plm-ai-heading", "Key points"));
      var list = el("ul", "plm-ai-points");
      result.key_points.forEach(function (point) {
        var li = el("li", null, point.text + " ");
        li.appendChild(el("span", "plm-page-ref", pageRefs(point.pages)));
        list.appendChild(li);
      });
      wrap.appendChild(list);
    }
    result.sections.forEach(function (section) {
      wrap.appendChild(el("h3", "plm-ai-heading", section.heading));
      var slist = el("ul", "plm-ai-points");
      section.points.forEach(function (point) {
        var li = el("li", null, point.text + " ");
        li.appendChild(el("span", "plm-page-ref", pageRefs(point.pages)));
        slist.appendChild(li);
      });
      wrap.appendChild(slist);
    });
    var markdown = summaryMarkdown(result, input.source, truncatedNote);
    var base = state.files.length ? outputName("-summary", "") : "summary";
    showDownloads([
      { blob: new Blob([markdown], { type: "text/markdown" }),
        filename: base + ".md", label: "Download summary (.md)" },
      { blob: new Blob([markdown.replace(/^#+ /gm, "")], { type: "text/plain" }),
        filename: base + ".txt", label: "Download summary (.txt)" }
    ], "Summary of " + result.pages_used + " page(s); every point\u2019s page " +
      "reference was checked to exist in the supplied pages. AI can still " +
      "misread — verify important points. " + truncatedNote,
      wrap);
  }

  /* Simple translated PDF when the script can be embedded: Latin via
   * Helvetica, Devanagari via the vendored Noto font. Other scripts
   * get .txt/.md only, stated honestly. */
  async function translatedPdf(pages, language) {
    var doc = await PDFLib.PDFDocument.create();
    var font = null;
    var deva = pages.some(function (pg) { return /[\u0900-\u097F]/.test(pg.text); });
    try {
      if (deva) {
        await loadScriptOnce("/static/vendor/fontkit.umd.min.js");
        doc.registerFontkit(window.fontkit);
        font = await doc.embedFont(await fetchVendoredFont(), { subset: true });
      } else {
        font = await doc.embedFont(PDFLib.StandardFonts.Helvetica);
      }
      pages.forEach(function (pg) {
        // Probe the FULL text: a PDF missing lines silently is
        // worse than no PDF (txt/md always carry everything).
        font.encodeText(pg.text.replace(/\s+/g, " "));
      });
    } catch (e) {
      return null;
    }
    var size = 11;
    var margin = 54;
    var maxWidth = 595 - margin * 2;
    pages.forEach(function (pg) {
      var page = doc.addPage([595, 842]);
      var y = 842 - margin;
      var heading = "Page " + pg.page;
      try {
        page.drawText(heading, { x: margin, y: y, size: 13, font: font });
      } catch (e) { /* heading is Latin; font covers it or page still made */ }
      y -= 24;
      pg.text.split(/\n+/).forEach(function (paragraph) {
        var words = paragraph.split(/\s+/).filter(Boolean);
        var line = "";
        var lines = [];
        words.forEach(function (word) {
          while (word.length > 60) {
            if (line) { lines.push(line); line = ""; }
            lines.push(word.slice(0, 60));
            word = word.slice(60);
          }
          var trial = line ? line + " " + word : word;
          var width;
          try { width = font.widthOfTextAtSize(trial, size); }
          catch (e) { width = trial.length * size * 0.5; }
          if (width > maxWidth && line) { lines.push(line); line = word; }
          else line = trial;
        });
        if (line) lines.push(line);
        lines.forEach(function (text) {
          if (y < margin) { page = doc.addPage([595, 842]); y = 842 - margin; }
          try {
            page.drawText(text, { x: margin, y: y, size: size, font: font });
          } catch (e) { /* unencodable line skipped; txt/md carry full text */ }
          y -= size * 1.45;
        });
        y -= size * 0.6;
      });
    });
    return new Blob([await doc.save()], { type: "application/pdf" });
  }

  async function runTranslate() {
    var input = await aiPages();
    setStatus("Translating — extracted text sent to GroundTruth + Gemini, not stored…");
    setProgress(0.6);
    var result = await postAiTool("ai-translate", {
      pages: input.pages,
      language: opt("opt-ai-language") || "hi"
    });
    setProgress(0.85);
    var truncatedNote = input.truncated
      ? "Only the first " + result.pages_used + " page(s) / " + AI_MAX_CHARS +
        " characters were translated (AI cap) — the rest was cut."
      : "";
    var wrap = el("div", "plm-ai-result");
    result.pages.forEach(function (pg) {
      wrap.appendChild(el("h3", "plm-ai-heading", "Page " + pg.page));
      pg.text.split(/\n+/).forEach(function (paragraph) {
        if (paragraph.trim()) wrap.appendChild(el("p", null, paragraph));
      });
    });
    var text = result.pages.map(function (pg) {
      return "--- Page " + pg.page + " ---\n" + pg.text;
    }).join("\n\n") + "\n\nMachine translation by GroundTruth — check names, " +
      "numbers, and important passages against the original." +
      (truncatedNote ? " " + truncatedNote : "") + "\n";
    var markdown = result.pages.map(function (pg) {
      return "## Page " + pg.page + "\n\n" + pg.text;
    }).join("\n\n") + "\n";
    var base = state.files.length ? outputName("-translated", "") : "translated";
    var downloads = [
      { blob: new Blob([text], { type: "text/plain" }),
        filename: base + ".txt", label: "Download translation (.txt)" },
      { blob: new Blob([markdown], { type: "text/markdown" }),
        filename: base + ".md", label: "Download translation (.md)" }
    ];
    var pdfBlob = await translatedPdf(result.pages, result.language);
    if (pdfBlob) {
      downloads.unshift({ blob: pdfBlob, filename: base + ".pdf",
        label: "Download translated PDF" });
    }
    setProgress(1);
    showDownloads(downloads,
      "Machine translation of " + result.pages_used + " page(s). " +
      (result.warnings || []).join(" ") +
      (pdfBlob ? "" : " A translated PDF is not offered for this script yet — the .txt/.md carry the full text. ") +
      truncatedNote, wrap);
  }

  /* Workflow: queue 2-4 steps, each feeding the next. Browser steps
   * use pdf-lib here; server steps upload in memory, not stored. */
  async function workflowStep(step, blob, filename) {
    var bytes = new Uint8Array(await blob.arrayBuffer());
    if (step === "rotate" || step === "page-numbers" || step === "watermark") {
      var doc = await PDFLib.PDFDocument.load(bytes);
      if (step === "rotate") {
        doc.getPages().forEach(function (page) {
          page.setRotation(PDFLib.degrees(((page.getRotation().angle || 0) + 90) % 360));
        });
      } else if (step === "page-numbers") {
        var font = await doc.embedFont(PDFLib.StandardFonts.Helvetica);
        var total = doc.getPageCount();
        doc.getPages().forEach(function (page, i) {
          var label = Core.formatPageNumber("n-of-total", i + 1, total);
          var box = page.getCropBox();
          var rotation = page.getRotation().angle || 0;
          var visual = Core.visualSize(box, rotation);
          var anchor = Core.pageNumberAnchor("bottom-center", visual.width,
            visual.height, font.widthOfTextAtSize(label, 11), 11, 36);
          var point = Core.visualToPdf(anchor.x, anchor.y, box, rotation);
          page.drawText(label, { x: point.x, y: point.y, size: 11, font: font,
            rotate: PDFLib.degrees(rotation), color: PDFLib.rgb(0.25, 0.25, 0.25) });
        });
      } else {
        var text = opt("opt-workflow-watermark").trim() || "DRAFT";
        var wfont = await doc.embedFont(PDFLib.StandardFonts.HelveticaBold);
        try { wfont.encodeText(text); } catch (e) {
          throw plainError("Watermark text can use plain letters, numbers, and punctuation for now.");
        }
        var width = wfont.widthOfTextAtSize(text, 48);
        var rad = 45 * Math.PI / 180;
        doc.getPages().forEach(function (page) {
          var box = page.getCropBox();
          var rotation = page.getRotation().angle || 0;
          var visual = Core.visualSize(box, rotation);
          var vx = visual.width / 2 - (width / 2) * Math.cos(rad) + 24 * Math.sin(rad);
          var vy = visual.height / 2 - (width / 2) * Math.sin(rad) - 24 * Math.cos(rad);
          var point = Core.visualToPdf(vx, vy, box, rotation);
          page.drawText(text, { x: point.x, y: point.y, size: 48, font: wfont,
            opacity: 0.25, rotate: PDFLib.degrees(45 + rotation),
            color: PDFLib.rgb(0.45, 0.45, 0.5) });
        });
      }
      return new Blob([await doc.save()], { type: "application/pdf" });
    }
    var password = opt("opt-workflow-password");
    if (step === "protect") {
      if (!password) throw plainError("Type a password for the Protect step first.");
      return postPdfToolBlob("protect", blob, filename, {
        password: password, current_password: "",
        allow_print: "true", allow_copy: "true" });
    }
    if (step === "unlock") {
      return postPdfToolBlob("unlock", blob, filename, { password: password });
    }
    if (step === "compress") {
      return postPdfToolBlob("compress", blob, filename,
        { level: "balanced", password: password });
    }
    return postPdfToolBlob(step, blob, filename, { password: password });
  }

  var WORKFLOW_LABELS = {
    "merge": "Merge PDFs", "rotate": "Rotate 90°",
    "page-numbers": "Add page numbers", "watermark": "Add watermark",
    "compress": "Compress", "repair": "Repair",
    "pdfa-style": "PDF/A-style", "unlock": "Unlock", "protect": "Protect"
  };

  async function runWorkflow() {
    var steps = [1, 2, 3, 4].map(function (n) { return opt("opt-step-" + n); })
      .filter(function (step) { return step && step !== "none"; });
    if (steps.length < 2) {
      throw plainError("Choose at least 2 steps for the workflow (or pick a preset).");
    }
    if (steps.indexOf("protect") >= 0 &&
        steps.indexOf("protect") !== steps.length - 1) {
      var pwEarly = document.getElementById("opt-workflow-password");
      if (pwEarly) pwEarly.value = "";
      throw plainError("Protect must be the last step — a later step would " +
        "open the protected file and save an unprotected result.");
    }
    if (steps.indexOf("merge") > 0) {
      throw plainError("Merge can only be step 1 — it combines your picked files first.");
    }
    if (steps[0] === "merge" && state.files.length < 2) {
      throw plainError("The Merge step needs at least 2 PDFs. Add more files, " +
        "or start the workflow with a different step.");
    }
    if (steps[0] !== "merge" && state.files.length !== 1) {
      throw plainError("Without a Merge step, the workflow works on exactly 1 PDF. " +
        "Remove extra files or start with Merge.");
    }
    var statusList = el("ol", "plm-workflow-status");
    var items = steps.map(function (step) {
      var li = el("li", null, WORKFLOW_LABELS[step] + " — waiting");
      statusList.appendChild(li);
      return li;
    });
    pageEditor.replaceChildren(statusList);
    var blob = null;
    var filename = state.files[0].name;
    try {
      for (var i = 0; i < steps.length; i++) {
        var step = steps[i];
        items[i].textContent = WORKFLOW_LABELS[step] + " — running…";
        setStatus("Workflow step " + (i + 1) + " of " + steps.length +
          ": " + WORKFLOW_LABELS[step] + "…");
        if (step === "merge") {
          var out = await PDFLib.PDFDocument.create();
          var totalPages = state.files.reduce(function (sum, f) {
            return sum + f.pageCount;
          }, 0);
          if (totalPages > Core.MAX_PAGES) {
            throw plainError("Together these PDFs have " + totalPages +
              " pages — over the 2,000-page in-browser limit.");
          }
          for (var f = 0; f < state.files.length; f++) {
            var pages = [];
            for (var p = 1; p <= state.files[f].pageCount; p++) pages.push(p);
            await copyPagesInto(out, state.files[f], pages, null);
          }
          blob = new Blob([await out.save()], { type: "application/pdf" });
          filename = outputName("-workflow", ".pdf");
        } else {
          if (!blob) {
            blob = new Blob([state.files[0].bytes], { type: "application/pdf" });
          }
          blob = await workflowStep(step, blob, filename);
        }
        items[i].textContent = WORKFLOW_LABELS[step] + " — done";
        setProgress((i + 1) / steps.length);
        await tick();
      }
    } catch (err) {
      var failedAt = items.findIndex(function (li) {
        return /running/.test(li.textContent);
      });
      if (failedAt >= 0) {
        items[failedAt].textContent =
          WORKFLOW_LABELS[steps[failedAt]] + " — failed, workflow stopped here";
      }
      var message = err && err.plain ? err.message
        : "This step could not finish with this file (it may be damaged or " +
          "password-protected — put Protect last).";
      throw plainError("Workflow stopped at step " + (failedAt + 1) + " (" +
        WORKFLOW_LABELS[steps[failedAt]] + "): " + message);
    } finally {
      var pw = document.getElementById("opt-workflow-password");
      if (pw) pw.value = "";
    }
    showDownloads([{ blob: blob, filename: filename }],
      "Workflow finished: " + steps.map(function (step) {
        return WORKFLOW_LABELS[step];
      }).join(" → ") + " (" + fmtSize(blob.size) + "). Server steps ran in " +
      "memory on GroundTruth, not stored; browser steps never uploaded.",
      statusList);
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
    },
    "edit": async function () {
      var entry = state.files[0];
      if (!state.annotations.length) throw plainError("Add something on the page first.");
      var doc = await loadDoc(entry);
      var font = await doc.embedFont(PDFLib.StandardFonts.Helvetica);
      var total = doc.getPageCount();
      for (var i = 0; i < state.annotations.length; i++) {
        var anno = state.annotations[i];
        var rgb = Core.hexToRgb(anno.color);
        var color = PDFLib.rgb(rgb.r, rgb.g, rgb.b);
        var image = null;
        if (anno.type === "image") {
          image = anno.imageType === "png"
            ? await doc.embedPng(anno.bytes) : await doc.embedJpg(anno.bytes);
        }
        var pages = anno.page === 0
          ? doc.getPages().map(function (_, idx) { return idx + 1; })
          : [anno.page];
        pages.forEach(function (p) {
          var page = doc.getPage(p - 1);
          var box = page.getCropBox();
          var rotation = page.getRotation().angle || 0;
          var visual = Core.visualSize(box, rotation);
          if (anno.type === "text") {
            var baselineY = anno.y + (anno.size * 0.85) / visual.height;
            var pt = Core.normToPdf(anno.x, baselineY, box, rotation);
            page.drawText(anno.text, { x: pt.x, y: pt.y, size: anno.size,
              font: font, color: color, rotate: PDFLib.degrees(rotation) });
          } else if (anno.type === "rect" || anno.type === "highlight") {
            var anchor = Core.normToPdf(anno.x, anno.y + anno.h, box, rotation);
            var opts = { x: anchor.x, y: anchor.y,
              width: anno.w * visual.width, height: anno.h * visual.height,
              rotate: PDFLib.degrees(rotation) };
            if (anno.type === "highlight") {
              opts.color = color;
              opts.opacity = 0.35;
            } else {
              opts.borderColor = color;
              opts.borderWidth = Math.max(1, anno.size / 8);
            }
            page.drawRectangle(opts);
          } else if (anno.type === "draw") {
            for (var s = 1; s < anno.points.length; s++) {
              var a = Core.normToPdf(anno.points[s - 1].x, anno.points[s - 1].y, box, rotation);
              var b = Core.normToPdf(anno.points[s].x, anno.points[s].y, box, rotation);
              page.drawLine({ start: a, end: b, thickness: anno.size,
                color: color, opacity: 0.95 });
            }
          } else if (anno.type === "image" && image) {
            var wPts = anno.w * visual.width;
            var hPts = wPts * (anno.h / anno.w);
            var imgAnchor = Core.normToPdf(anno.x,
              anno.y + hPts / visual.height, box, rotation);
            page.drawImage(image, { x: imgAnchor.x, y: imgAnchor.y,
              width: wPts, height: hPts, rotate: PDFLib.degrees(rotation) });
          }
        });
        setProgress((i + 1) / state.annotations.length);
        await tick();
      }
      await savePdf(doc, "-edited",
        "Saved with " + state.annotations.length + " added item(s) flattened into " +
        total + " page(s).");
    },
    "sign": async function () {
      var entry = state.files[0];
      if (!state.sigPlacement) throw plainError("Click on the page where the signature should go.");
      var sig = await signatureImage();
      var caption = opt("opt-sig-caption").trim();
      var doc = await loadDoc(entry);
      var font = await doc.embedFont(PDFLib.StandardFonts.Helvetica);
      if (caption) {
        try { font.encodeText(caption); } catch (e) {
          throw plainError("The name/date line has characters this tool cannot stamp yet — plain letters, numbers, and punctuation work.");
        }
      }
      var image = sig.type === "png"
        ? await doc.embedPng(sig.bytes) : await doc.embedJpg(sig.bytes);
      var widthPct = optNum("opt-sig-width", 32, 8, 90) / 100;
      var pages = state.sigPlacement.page === 0
        ? doc.getPages().map(function (_, idx) { return idx + 1; })
        : [state.sigPlacement.page];
      pages.forEach(function (p, idx) {
        var page = doc.getPage(p - 1);
        var box = page.getCropBox();
        var rotation = page.getRotation().angle || 0;
        var visual = Core.visualSize(box, rotation);
        var wPts = widthPct * visual.width;
        var hPts = wPts * sig.height / sig.width;
        var anchor = Core.normToPdf(state.sigPlacement.x,
          state.sigPlacement.y + hPts / visual.height, box, rotation);
        page.drawImage(image, { x: anchor.x, y: anchor.y, width: wPts,
          height: hPts, rotate: PDFLib.degrees(rotation) });
        if (caption) {
          var capY = state.sigPlacement.y + (hPts + 14) / visual.height;
          var capPt = Core.normToPdf(state.sigPlacement.x, capY, box, rotation);
          page.drawText(caption, { x: capPt.x, y: capPt.y, size: 10, font: font,
            color: PDFLib.rgb(0.15, 0.15, 0.2), rotate: PDFLib.degrees(rotation) });
        }
        setProgress((idx + 1) / pages.length);
      });
      await savePdf(doc, "-signed",
        "Signature placed on " + pages.length + " page(s). Remember: this is a visual " +
        "e-signature image, not a cryptographic digital signature.");
    },
    "redact": async function () {
      var entry = state.files[0];
      var affected = Core.redactedPages(state.marks);
      if (!affected.length) throw plainError("Drag a box over the sensitive area first.");
      if (affected.length > 100) {
        throw plainError("That is " + affected.length + " pages to flatten. Redact at most " +
          "100 marked pages at a time so your browser does not run out of memory.");
      }
      var affectedSet = {};
      affected.forEach(function (p) { affectedSet[p] = true; });
      var src = await loadDoc(entry);
      // Fresh document: original metadata (title included — it can
      // itself be sensitive), outlines, and attachments do not
      // carry into the redacted output.
      var out = await PDFLib.PDFDocument.create();
      var pdf = await openPdfJs(entry);
      try {
        for (var p = 1; p <= entry.pageCount; p++) {
          if (!affectedSet[p]) {
            var copied = await out.copyPages(src, [p - 1]);
            out.addPage(copied[0]);
          } else {
            // Flatten: render the page, paint solid black over the
            // marked areas, embed only the picture. The covered
            // text is not in the output at all.
            var rendered = await renderPageCanvas(pdf, p, 2, 25000000);
            var ctx = rendered.canvas.getContext("2d");
            ctx.fillStyle = "#000000";
            state.marks[p].forEach(function (mark) {
              ctx.fillRect(mark.x * rendered.canvas.width,
                mark.y * rendered.canvas.height,
                mark.w * rendered.canvas.width,
                mark.h * rendered.canvas.height);
            });
            var blob = await new Promise(function (resolve) {
              rendered.canvas.toBlob(resolve, "image/jpeg", 0.92);
            });
            if (!blob) throw plainError("Page " + p + " could not be flattened for redaction.");
            var img = await out.embedJpg(new Uint8Array(await blob.arrayBuffer()));
            var page = out.addPage([rendered.width, rendered.height]);
            page.drawImage(img, { x: 0, y: 0, width: rendered.width, height: rendered.height });
          }
          setProgress(p / entry.pageCount);
          setStatus("Redacting page " + p + " of " + entry.pageCount + "…");
          await tick();
        }
      } finally {
        await pdf.destroy();
      }
      await savePdf(out, "-redacted",
        "Redacted " + affected.length + " page(s) by flattening them to images — covered " +
        "text is removed, and those pages no longer have selectable text. " +
        "Please open the result and check it before sharing.");
    },
    "forms": async function () {
      var entry = state.files[0];
      var doc = await loadDoc(entry);
      var form = doc.getForm();
      var fields = form.getFields();
      if (!fields.length) {
        throw plainError("This PDF has no fillable form fields, so there is nothing to fill. " +
          "Use Edit PDF or Sign PDF to write on it.");
      }
      var controls = optionsBox.querySelectorAll("[data-field-name]");
      var filled = 0;
      controls.forEach(function (control) {
        var name = control.dataset.fieldName;
        var kind = control.dataset.fieldKind;
        try {
          if (kind === "text") {
            form.getTextField(name).setText(control.value);
            filled++;
          } else if (kind === "checkbox") {
            var box = form.getCheckBox(name);
            if (control.checked) box.check(); else box.uncheck();
            filled++;
          } else if (kind === "radio") {
            if (control.value) form.getRadioGroup(name).select(control.value);
            else form.getRadioGroup(name).clear();
            filled++;
          } else if (kind === "dropdown") {
            if (control.value) form.getDropdown(name).select(control.value);
            else form.getDropdown(name).clear();
            filled++;
          } else if (kind === "optionlist") {
            if (control.value) form.getOptionList(name).select(control.value);
            else form.getOptionList(name).clear();
            filled++;
          }
        } catch (e) {
          throw plainError("The field “" + name + "” would not accept that answer. " +
            "Check it and try again.");
        }
      });
      var flatten = document.getElementById("opt-flatten").checked;
      if (flatten) {
        try { form.flatten(); } catch (e) {
          throw plainError("This form could not be flattened. Save without flattening instead.");
        }
      }
      await savePdf(doc, "-filled",
        "Filled " + filled + " field(s)" + (flatten ? " and flattened the form." : "."));
    },
    "compare": async function () {
      if (state.files.length !== 2) throw plainError("Add exactly two PDFs to compare.");
      setStatus("Reading the first PDF…");
      var pagesA = await extractPages(state.files[0], function (p, t) {
        setProgress(p / (t * 2));
      });
      setStatus("Reading the second PDF…");
      var pagesB = await extractPages(state.files[1], function (p, t) {
        setProgress(0.5 + p / (t * 2));
      });
      var linesA = pagesA.map(function (pg) { return pg.lines.map(function (l) { return l.text; }); });
      var linesB = pagesB.map(function (pg) { return pg.lines.map(function (l) { return l.text; }); });
      var hasText = linesA.concat(linesB).some(function (l) { return l.length; });
      var result = Core.compareReport(state.files[0].name, state.files[1].name, linesA, linesB);
      var report = result.report + "\n\nCompared in your browser — neither file was uploaded. " +
        "Only the text layer is compared; scanned pages and picture/layout changes are not detected.\n";
      var pre = el("pre", "plm-report", report);
      var name = Core.outputFilename(state.files[0].name, "-compare-report", ".md");
      showDownloads(
        [{ blob: new Blob([report], { type: "text/markdown" }), filename: name }],
        hasText
          ? "Compared: " + result.added + " line(s) added, " + result.removed +
            " removed, " + result.changedPages + " page(s) changed."
          : "Neither PDF has a text layer (they may be scans), so there is no text to compare. " +
            "Use the OCR PDF tool for scanned pages.",
        pre);
    },
    "extract-text": async function () {
      var entry = state.files[0];
      var pages = await extractPages(entry, function (p, t) { setProgress(p / t); });
      var lineCount = pages.reduce(function (s, pg) { return s + pg.lines.length; }, 0);
      if (!lineCount) {
        throw plainError("This PDF has no text layer to extract — it is probably scanned images. " +
          "Use the OCR PDF tool to read scanned pages.");
      }
      var text = Core.textFromPages(pages);
      var markdown = Core.markdownFromPages(pages);
      var wrap = el("div", "plm-extract-wrap");
      var area = el("textarea", "plm-extract");
      area.readOnly = true;
      area.rows = 12;
      area.value = text;
      area.setAttribute("aria-label", "Extracted text");
      wrap.appendChild(area);
      var copyBtn = el("button", "plm-mini", "Copy text");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", async function () {
        try {
          await navigator.clipboard.writeText(text);
          setStatus("Copied to clipboard.");
        } catch (e) {
          area.select();
          setStatus("Clipboard was blocked — the text is selected, copy it manually.");
        }
      });
      wrap.appendChild(copyBtn);
      showDownloads([
        { blob: new Blob([text], { type: "text/plain" }),
          filename: outputName("-text", ".txt") },
        { blob: new Blob([markdown], { type: "text/markdown" }),
          filename: outputName("-text", ".md"),
          label: "Download Markdown (basic headings)" }
      ], "Extracted " + lineCount + " line(s) from " + pages.length +
        " page(s). Markdown headings are a basic size-based guess.", wrap);
    },
    "metadata": async function () {
      var entry = state.files[0];
      var doc = await loadDoc(entry);
      doc.setTitle(opt("plm-meta-title"));
      doc.setAuthor(opt("plm-meta-author"));
      doc.setSubject(opt("plm-meta-subject"));
      doc.setKeywords(Core.parseKeywords(opt("plm-meta-keywords")));
      doc.setModificationDate(new Date());
      // Remove any XMP metadata stream so old title/author values
      // cannot linger where readers look first.
      try { doc.catalog.delete(PDFLib.PDFName.of("Metadata")); } catch (e) { /* none */ }
      await savePdf(doc, "-metadata", "Metadata saved.");
    },
    "scan": async function () {
      var out = await PDFLib.PDFDocument.create();
      var size = opt("opt-size");
      var margin = optNum("opt-margin", 10, 0, 50) * 2.83465;
      for (var i = 0; i < state.files.length; i++) {
        var entry = state.files[i];
        var image = entry.imageType === "png"
          ? await out.embedPng(entry.bytes) : await out.embedJpg(entry.bytes);
        var layout = Core.imagePageLayout(image.width, image.height, size, "auto", margin);
        var page = out.addPage([layout.pageWidth, layout.pageHeight]);
        page.drawImage(image, { x: layout.x, y: layout.y, width: layout.width, height: layout.height });
        setProgress((i + 1) / state.files.length);
        await tick();
      }
      await savePdf(out, "-scanned",
        "Created a " + state.files.length + "-page PDF from your scans/photos.");
    },
    "copy-pages": async function () {
      var entry = state.files[0];
      var selected = selectedPages(entry.pageCount, true);
      var sequence = Core.copyPageSequence(entry.pageCount, selected, opt("opt-copy-mode"));
      if (sequence.length > Core.MAX_PAGES) {
        throw plainError("That would make " + sequence.length + " pages — over the " +
          "2,000-page in-browser limit.");
      }
      var out = await PDFLib.PDFDocument.create();
      await copyPagesInto(out, entry, sequence, function (d, t) { setProgress(d / t); });
      await savePdf(out, "-copied",
        "Copied page(s) " + selected.join(", ") + " — now " + sequence.length + " pages.");
    },
    "word-to-pdf": function () { return runServerTool("word-to-pdf"); },
    "excel-to-pdf": function () { return runServerTool("excel-to-pdf"); },
    "powerpoint-to-pdf": function () { return runServerTool("powerpoint-to-pdf"); },
    "office-to-pdf": function () { return runServerTool("office-to-pdf"); },
    "pdf-to-word": function () { return runServerTool("pdf-to-word"); },
    "pdf-to-excel": function () { return runServerTool("pdf-to-excel"); },
    "pdf-to-powerpoint": function () { return runServerTool("pdf-to-powerpoint"); },
    "html-to-pdf": function () { return runServerTool("html-to-pdf"); },
    "ocr-pdf": async function () {
      var entry = state.files[0];
      var results = await runOcr(entry);
      var totalLines = results.reduce(function (n, r) { return n + r.lines.length; }, 0);
      if (!totalLines) {
        throw plainError("OCR found no readable text. Try a sharper scan, " +
          "a larger image, or the other language. Nothing was uploaded.");
      }
      var built = await buildSearchablePdf(entry, results);
      var bytes = await built.doc.save();
      var text = results.map(function (r) {
        return "--- Page " + r.pageNumber + " ---\n" + r.text;
      }).join("\n\n") + "\n";
      var wrap = el("div", "plm-extract-wrap");
      var area = el("textarea", "plm-extract");
      area.readOnly = true;
      area.rows = 10;
      area.value = text;
      area.setAttribute("aria-label", "OCR text");
      wrap.appendChild(area);
      showDownloads([
        { blob: new Blob([bytes], { type: "application/pdf" }),
          filename: outputName("-searchable", ".pdf"),
          label: "Download searchable PDF" },
        { blob: new Blob([text], { type: "text/plain" }),
          filename: outputName("-ocr-text", ".txt"),
          label: "Download OCR text" }
      ], "OCR read " + totalLines + " line(s) from " + results.length +
        " page(s) in your browser — nothing was uploaded. The searchable PDF " +
        "keeps the original pages with an invisible text layer (" + built.placed +
        " words placed" + (built.skipped ? ", " + built.skipped + " skipped" : "") +
        "). OCR can misread names and numbers — check against the original.", wrap);
    },
    "pdf-to-word-ocr": async function () {
      var entry = state.files[0];
      var results = await runOcr(entry);
      await runOcrTextTool("pdf-to-word-ocr",
        results.map(function (r) { return r.lines; }), entry.name);
    },
    "pdf-to-excel-ocr": async function () {
      var entry = state.files[0];
      var results = await runOcr(entry);
      await runOcrTextTool("pdf-to-excel-ocr",
        results.map(function (r) { return r.lines; }), entry.name);
    },
    "protect": function () { return runServerTool("protect"); },
    "unlock": function () { return runServerTool("unlock"); },
    "compress": function () { return runServerTool("compress"); },
    "repair": function () { return runServerTool("repair"); },
    "pdfa-style": function () { return runServerTool("pdfa-style"); },
    "web-to-pdf": function () { return runServerTool("web-to-pdf"); },
    "ai-summarizer": runSummarizer,
    "translate": runTranslate,
    "workflow": runWorkflow
  };

  runBtn.addEventListener("click", async function () {
    if (!state.tool || state.running) return;
    showError("");
    clearResult();
    state.running = true;
    renderFiles();
    updateRunState();
    setProgress(0);
    setStatus(state.tool.id === "workflow"
      ? "Running workflow steps…"
      : state.tool.server
      ? "Uploading to GroundTruth — processed in memory, not stored…"
      : "Working in your browser…");
    try {
      await RUNNERS[state.tool.id]();
      setStatus("Done.");
    } catch (err) {
      var raw = String(err && err.message || err || "");
      var message;
      if (err && err.plain) {
        message = raw;
      } else if (/encrypt|password/i.test(raw)) {
        message = "This PDF is password-protected. Use the Unlock PDF tool first, " +
          "then try again with the unlocked copy.";
      } else if (state.tool && state.tool.server) {
        message = "GroundTruth could not finish this tool run. Nothing was stored; " +
          "check the file and try again.";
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
      renderFiles();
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
