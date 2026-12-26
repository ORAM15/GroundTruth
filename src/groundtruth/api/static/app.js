"use strict";

/*
 * GroundTruth production UI (issue #57).
 *
 * Security rule for this file: document-derived and API-derived strings
 * are rendered ONLY through textContent / createTextNode. Uploaded
 * documents are untrusted input; nothing from them (or from an answer
 * generated over them) may ever reach the DOM as markup.
 *
 * The API is unchanged: documents list, upload (200 stored / 202
 * processing), ingestion status polling, and query all behave exactly
 * as before. This file only presents them better: a document library,
 * a conversation thread, and upload states that never go silent.
 */

const $ = (id) => document.getElementById(id);

function clearChildren(el) {
  el.replaceChildren();
}

function makeEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

async function readErrorDetail(response) {
  try {
    const body = await response.json();
    if (body && typeof body.detail === "string") return body.detail;
  } catch (err) {
    /* fall through to the generic message */
  }
  return "Request failed with status " + response.status + ".";
}

/* Issue #80: upload rejections carry a stable state + plain-words
 * reason. The activity card titles each state honestly instead of a
 * generic "Upload failed" for every known-bad file. */
const UPLOAD_REJECTION_TITLES = {
  unsupported_type: "Not a PDF upload",
  not_a_pdf: "Not a PDF",
  empty_file: "Empty file",
  file_too_large: "File too large",
  too_many_pages: "Too many pages",
  too_many_chunks: "Document too large",
  malformed_pdf: "PDF could not be read",
  encrypted_pdf: "Password-protected PDF",
  no_extractable_text: "No extractable text",
  no_searchable_text: "No searchable text",
};

async function readUploadRejection(response) {
  try {
    const body = await response.json();
    if (body && typeof body.reason === "string") {
      return {
        title: UPLOAD_REJECTION_TITLES[body.state] || "Upload failed",
        reason: body.reason,
      };
    }
    if (body && typeof body.detail === "string") {
      return { title: "Upload failed", reason: body.detail };
    }
  } catch (err) {
    /* fall through to the generic message */
  }
  return {
    title: "Upload failed",
    reason: "Request failed with status " + response.status + ".",
  };
}

/* ---------------- status ---------------- */

async function refreshStatus() {
  const dot = $("status-dot");
  const text = $("status-text");
  try {
    const response = await fetch("/ready");
    if (response.ok) {
      dot.className = "status-dot status-ready";
      text.textContent = "Ready — evidence library available";
    } else {
      dot.className = "status-dot status-down";
      text.textContent = "Not configured — the document store is not set up yet";
    }
  } catch (err) {
    dot.className = "status-dot status-down";
    text.textContent = "Cannot reach the service — check your connection and try again";
  }
}

/* ---------------- documents ---------------- */

/* Issues #65/#70: document scope. Ticking library documents scopes
 * subsequent questions to exactly that set (the API then retrieves
 * ONLY those documents' chunks and rejects unknown ids); the
 * all-documents toggle / clear control empties the selection and
 * restores library-wide search. The scope bar above the composer
 * always names the current scope, and document names reach the DOM
 * only via textContent. */
const selectedDocuments = new Map();
let libraryHasNonStored = false;

function selectedNames() {
  return Array.from(selectedDocuments.values());
}

function renderScopeBar() {
  const names = selectedNames();
  const text = $("query-scope-text");
  const clear = $("clear-scope");
  const toggle = $("all-documents-toggle");
  const summary = $("scope-summary");
  if (names.length > 0) {
    text.textContent = "Searching only: " + names.join(", ");
    summary.textContent =
      names.length === 1
        ? "Searching 1 selected document"
        : "Searching " + names.length + " selected documents";
  } else if (libraryHasNonStored) {
    text.textContent = "Searching: all stored documents";
    summary.textContent = "Searching all stored documents";
  } else {
    text.textContent = "Searching: all documents";
    summary.textContent = "Searching all documents";
  }
  clear.hidden = names.length === 0;
  toggle.setAttribute("aria-pressed", String(names.length === 0));
  toggle.classList.toggle("scope-toggle-active", names.length === 0);
}

/* Reflect the selection map onto the rendered cards without
 * re-rendering the list (which would drop keyboard focus from the
 * checkbox the user just used). */
function syncSelectionUI() {
  document.querySelectorAll(".doc-card").forEach((card) => {
    const selected = selectedDocuments.has(card.dataset.documentId);
    card.classList.toggle("doc-card-selected", selected);
    const checkbox = card.querySelector(".doc-select-checkbox");
    if (checkbox) checkbox.checked = selected;
  });
  renderScopeBar();
}

/* The API accepts at most 100 ids per selection; ticking past that
 * would build a scope every question rejects, with no way out but
 * unticking blindly. Refuse the extra tick and say why. */
const MAX_SELECTED_DOCUMENTS = 100;

function toggleDocumentSelection(doc) {
  if (selectedDocuments.has(doc.document_id)) {
    selectedDocuments.delete(doc.document_id);
  } else if (selectedDocuments.size >= MAX_SELECTED_DOCUMENTS) {
    syncSelectionUI();
    $("scope-summary").textContent =
      "Selection limit reached (" + MAX_SELECTED_DOCUMENTS +
      " documents) — untick some to add more";
    return;
  } else {
    selectedDocuments.set(
      doc.document_id,
      doc.filename || doc.title || doc.document_id
    );
  }
  syncSelectionUI();
}

function clearScope() {
  selectedDocuments.clear();
  syncSelectionUI();
}

function renderDocuments(documents) {
  const list = $("documents-list");
  const empty = $("documents-empty");
  const count = $("library-count");
  /* A selected document that is no longer listed (deleted, or the
   * list changed under us) must not stay in the scope silently: the
   * API would 404 on it, so drop it here and say so via the bar. */
  /* Only stored documents are searchable, so only they may stay in
   * the scope: a document that left the list, or is processing /
   * failed, must not stay selected silently (#80). */
  const selectableIds = new Set(
    documents
      .filter((doc) => !doc.status || doc.status === "stored")
      .map((doc) => doc.document_id)
  );
  for (const docId of Array.from(selectedDocuments.keys())) {
    if (!selectableIds.has(docId)) selectedDocuments.delete(docId);
  }
  /* Refresh stored names too: a renamed/replaced document must not
   * keep its old filename in the scope bar while its card shows the
   * new one. */
  for (const doc of documents) {
    if (selectedDocuments.has(doc.document_id)) {
      selectedDocuments.set(
        doc.document_id,
        doc.filename || doc.title || doc.document_id
      );
    }
  }
  clearChildren(list);
  empty.hidden = documents.length > 0;
  libraryHasNonStored = documents.some(
    (doc) => doc.status && doc.status !== "stored"
  );
  /* "In evidence" counts only searchable documents (#80). */
  count.textContent = String(
    documents.filter((doc) => !doc.status || doc.status === "stored").length
  );
  for (const doc of documents) {
    const name = doc.filename || doc.title || doc.document_id;
    const item = makeEl("li", "doc-card");
    item.dataset.documentId = doc.document_id;
    if (selectedDocuments.has(doc.document_id)) {
      item.classList.add("doc-card-selected");
    }
    item.appendChild(makeEl("span", "doc-badge", "PDF"));
    const body = makeEl("div", "doc-body");
    body.appendChild(makeEl("div", "doc-name", name));
    const status = doc.status || "stored";
    const bits = [];
    if (doc.pages != null) bits.push(doc.pages + (doc.pages === 1 ? " page" : " pages"));
    if (doc.pages_with_text != null && doc.pages != null && doc.pages_with_text < doc.pages) {
      bits.push("text on " + doc.pages_with_text + " of " + doc.pages + " pages");
    }
    if ((status === "processing" || status === "failed") && doc.chunks_total) {
      bits.push((doc.chunks_done || 0) + " of " + doc.chunks_total + " chunks embedded");
    } else if (status === "stored") {
      bits.push(doc.chunk_count + (doc.chunk_count === 1 ? " chunk" : " chunks"));
    }
    if (doc.created_at) {
      bits.push(
        (status === "stored" ? "stored " : "uploaded ") +
          new Date(doc.created_at).toLocaleString()
      );
    }
    body.appendChild(makeEl("div", "doc-meta", bits.join(" · ")));
    if (doc.reason) body.appendChild(makeEl("div", "doc-reason", doc.reason));
    item.appendChild(body);
    const side = makeEl("div", "doc-side");
    if (status === "stored") {
      /* Issue #70: the selection chip — a real checkbox, so keyboard
       * and touch users get the same control as mouse users. The name
       * in the aria-label is set as a property, never as markup.
       * Processing/failed documents get no chip: they are not
       * searchable and must not look selectable (#80). */
      const chip = makeEl("label", "doc-select-chip");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "doc-select-checkbox";
      checkbox.checked = selectedDocuments.has(doc.document_id);
      checkbox.setAttribute("aria-label", "Search in " + name);
      checkbox.addEventListener("click", (event) => event.stopPropagation());
      checkbox.addEventListener("change", () => toggleDocumentSelection(doc));
      chip.appendChild(checkbox);
      chip.appendChild(makeEl("span", null, "Search"));
      chip.addEventListener("click", (event) => event.stopPropagation());
      side.appendChild(chip);
    }
    const statusLabel =
      status === "processing"
        ? "Processing"
        : status === "failed"
          ? "Failed"
          : status === "stored"
            ? "Stored"
            : "Not searchable";
    side.appendChild(makeEl("span", "doc-status doc-status-" + status, statusLabel));
    if (status === "failed" && doc.retryable) {
      /* Issue #82: resume from staged chunks, no re-upload needed.
       * The server claims the job atomically, so double clicks and
       * concurrent retries start exactly one worker. */
      const retry = makeEl("button", "doc-retry-button", "Retry");
      retry.type = "button";
      retry.setAttribute("aria-label", "Retry processing " + name);
      retry.addEventListener("click", (event) => {
        event.stopPropagation();
        retryDocument(doc, retry);
      });
      side.appendChild(retry);
    }
    item.appendChild(side);
    if (status === "stored") {
      /* Clicking the card body toggles selection too (#65 behaviour,
       * extended to a set by #70). */
      item.title = "Click to select or deselect this document for searching";
      item.addEventListener("click", () => toggleDocumentSelection(doc));
    } else {
      item.classList.add("doc-card-not-searchable");
      item.title = doc.reason || statusLabel;
    }
    list.appendChild(item);
  }
  renderScopeBar();
}

const sleep = (ms) => new Promise((resolve) => window.setTimeout(resolve, ms));

/* Bounded retries for the documents-list fetch (GT-44): a free-tier
 * instance can drop a single request while waking, and a one-shot
 * failure used to leave the panel showing "No documents stored yet"
 * when the list had simply never loaded. */
const DOCUMENTS_FETCH_ATTEMPTS = 3;
const DOCUMENTS_FETCH_RETRY_MS = 1000;

async function refreshDocuments() {
  const errorLine = $("documents-error");
  const empty = $("documents-empty");
  errorLine.hidden = true;
  let lastError = null;
  for (let attempt = 1; attempt <= DOCUMENTS_FETCH_ATTEMPTS; attempt++) {
    try {
      const response = await fetch("/api/v1/documents");
      if (!response.ok) throw new Error(await readErrorDetail(response));
      renderDocuments(await response.json());
      return;
    } catch (err) {
      lastError = err;
      if (attempt < DOCUMENTS_FETCH_ATTEMPTS) await sleep(DOCUMENTS_FETCH_RETRY_MS);
    }
  }
  /* A failed load is not an empty store: hide the empty-state claim so
   * the panel never reports "no documents" when it simply could not
   * load. A later successful refresh restores the correct state. */
  empty.hidden = true;
  errorLine.textContent = "Could not load the document list: " + lastError.message;
  errorLine.hidden = false;
}

/* ---------------- upload ---------------- */

/* Poll interval for background ingestion jobs (GT-11). Polling also
 * keeps a free-tier instance awake while a long job runs. */
const INGESTION_POLL_MS = 3000;

/* A single failed status check (e.g. the free-tier instance hiccuping
 * mid-job) used to stop polling forever (GT-44), orphaning the job
 * indicator and the list refresh that only runs on success. Tolerate
 * a few consecutive failures instead; only a sustained outage stops
 * the poll. */
const INGESTION_STATUS_MAX_FAILURES = 5;

/* The upload activity card is the one place that always says what an
 * upload is doing: uploading, processing with chunk progress, stored,
 * or interrupted with a retry prompt. It is never left blank mid-job. */
function setUploadActivity(kind, label, detail, progress) {
  const card = $("upload-activity");
  const labelEl = $("activity-label");
  const detailEl = $("activity-detail");
  const bar = $("upload-progress");
  const state = $("upload-state");
  card.hidden = false;
  card.className = "activity" + (kind ? " activity-" + kind : "");
  labelEl.textContent = label;
  detailEl.textContent = detail || "";
  if (progress == null) {
    bar.hidden = true;
  } else {
    bar.hidden = false;
    bar.value = progress;
  }
  state.textContent = detail || "";
}

function formatFileSize(bytes) {
  if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + " MB";
  if (bytes >= 1024) return Math.round(bytes / 1024) + " KB";
  return bytes + " bytes";
}

function showChosenFile() {
  const input = $("file-input");
  const text = $("dropzone-text");
  if (input.files && input.files.length > 0) {
    const file = input.files[0];
    text.textContent = file.name + " (" + formatFileSize(file.size) + ")";
  } else {
    text.textContent = "Drop a PDF here, or choose a file";
  }
}

async function pollIngestion(documentId, uploadBody) {
  let timer = null;
  let inFlight = false;
  let stopped = false;
  let consecutiveFailures = 0;
  const stop = () => {
    if (timer) window.clearInterval(timer);
    timer = null;
    stopped = true;
  };
  const tick = async () => {
    if (inFlight) return;
    inFlight = true;
    try {
      const response = await fetch(
        "/api/v1/documents/" + encodeURIComponent(documentId) + "/ingestion"
      );
      if (!response.ok) throw new Error(await readErrorDetail(response));
      const job = await response.json();
      consecutiveFailures = 0;
      if (job.status === "succeeded") {
        stop();
        const result = $("upload-result");
        clearChildren(result);
        const pageBit = uploadBody.pages != null
          ? uploadBody.pages + (uploadBody.pages === 1 ? " page" : " pages") + ", "
          : "";
        const lines = [
          "Stored " + (uploadBody.filename || "document") +
            ": " + pageBit + (job.chunks_done || uploadBody.chunks) +
            ((job.chunks_done || uploadBody.chunks) === 1 ? " chunk" : " chunks") + ".",
        ];
        for (const line of lines) result.appendChild(makeEl("div", null, line));
        result.hidden = false;
        setUploadActivity(
          "done",
          "Stored: " + (uploadBody.filename || "document"),
          lines[0],
          100
        );
        await refreshDocuments();
      } else if (job.status !== "processing") {
        /* Failed — or an unknown status, which must not poll forever
         * dressed as processing (#80). */
        stop();
        /* GT-53: a job recovered after an interrupted run must not look
         * like an endless processing indicator or a generic failure.
         * The backend marks such jobs with the "Ingestion was
         * interrupted" error prefix (see jobs.INTERRUPTED_ERROR_PREFIX);
         * when the job is retryable, Retry beside the document in the
         * library resumes where it stopped (#82). */
        if ((job.error || "").includes("Ingestion was interrupted")) {
          setUploadActivity(
            "alert",
            "Upload interrupted",
            job.retryable
              ? "Ingestion was interrupted — use Retry beside the document to continue where it stopped, or upload the document again to retry."
              : "Ingestion was interrupted — please upload the document again to retry.",
            null
          );
        } else {
          setUploadActivity(
            "alert",
            "Processing failed",
            job.error || "Processing failed — please upload the document again to retry.",
            null
          );
        }
        await refreshDocuments();
      } else {
        const done = job.chunks_done || 0;
        const total = job.chunks_total || uploadBody.chunks || 0;
        const pct = total > 0 ? Math.round((100 * done) / total) : 0;
        setUploadActivity(
          "",
          "Processing: " + (uploadBody.filename || "document"),
          "Processing " + (uploadBody.filename || "document") + "… " +
            done + " of " + total + " chunks. Large documents take a few minutes.",
          pct
        );
      }
    } catch (err) {
      consecutiveFailures += 1;
      if (consecutiveFailures >= INGESTION_STATUS_MAX_FAILURES) {
        stop();
        setUploadActivity(
          "alert",
          "Status check failed",
          "Could not check processing status: " + err.message,
          null
        );
      }
      /* Otherwise keep polling: the next tick retries the status
       * check, so a transient failure cannot orphan the job. */
    } finally {
      inFlight = false;
    }
  };
  await tick();
  if (!stopped) timer = window.setInterval(tick, INGESTION_POLL_MS);
}

async function retryDocument(doc, button) {
  const name = doc.filename || doc.title || "document";
  button.disabled = true;
  setUploadActivity("", "Retrying: " + name, "Resuming processing…", null);
  try {
    const response = await fetch(
      "/api/v1/documents/" + encodeURIComponent(doc.document_id) + "/ingestion/retry",
      { method: "POST" }
    );
    if (!response.ok) throw new Error(await readErrorDetail(response));
    const job = await response.json();
    await refreshDocuments();
    await pollIngestion(doc.document_id, {
      filename: name,
      pages: doc.pages,
      chunks: job.chunks_total || doc.chunks_total,
    });
  } catch (err) {
    setUploadActivity("alert", "Retry failed", err.message, null);
    await refreshDocuments();
  } finally {
    button.disabled = false;
  }
}

async function handleUpload(event) {
  event.preventDefault();
  const input = $("file-input");
  const button = $("upload-button");
  const result = $("upload-result");
  result.hidden = true;
  clearChildren(result);
  if (!input.files || input.files.length === 0) {
    setUploadActivity("alert", "No file chosen", "Choose a PDF file first.", null);
    return;
  }
  const formData = new FormData();
  formData.append("file", input.files[0]);
  button.disabled = true;
  setUploadActivity("", "Uploading…", "Uploading and processing…", 0);
  try {
    const response = await fetch("/api/v1/documents", { method: "POST", body: formData });
    if (!response.ok) {
      const rejection = await readUploadRejection(response);
      const error = new Error(rejection.reason);
      error.title = rejection.title;
      throw error;
    }
    const body = await response.json();
    if (response.status === 202 || body.status === "processing") {
      // Large document (GT-11): ingestion continues in the background.
      // The button is re-enabled by the finally block; polling owns
      // the activity card from here until the job succeeds or fails.
      setUploadActivity(
        "",
        "Processing: " + (body.filename || "document"),
        "Processing " + (body.filename || "document") + "… " +
          "this can take a few minutes for large documents.",
        0
      );
      await pollIngestion(body.document_id, body);
      return;
    }
    const lines = [
      "Stored " + (body.filename || "document") +
        ": " + body.pages + (body.pages === 1 ? " page" : " pages") +
        (body.pages_with_text != null && body.pages_with_text < body.pages
          ? " (text on " + body.pages_with_text + ")"
          : "") +
        ", " + body.chunks + (body.chunks === 1 ? " chunk" : " chunks") + ".",
    ];
    if (body.duplicate) {
      lines.push("This exact document was already stored; nothing was duplicated.");
    }
    for (const line of lines) result.appendChild(makeEl("div", null, line));
    result.hidden = false;
    setUploadActivity(
      "done",
      "Stored: " + (body.filename || "document"),
      lines.join(" "),
      100
    );
    await refreshDocuments();
  } catch (err) {
    setUploadActivity("alert", err.title || "Upload failed", err.message, null);
    /* A failed/processing row may now exist in the library; show its
     * honest state there too instead of leaving the list stale. */
    refreshDocuments();
  } finally {
    button.disabled = false;
  }
}

/* ---------------- conversation ---------------- */

let turnCounter = 0;

function evidenceCardId(turnId, chunkId) {
  return "evidence-card-" + turnId + "-" + chunkId;
}

function scrollToEvidence(turnId, chunkId) {
  const card = document.getElementById(evidenceCardId(turnId, chunkId));
  if (!card) return;
  card.scrollIntoView({ behavior: "smooth", block: "center" });
  card.classList.add("highlight");
  window.setTimeout(() => card.classList.remove("highlight"), 2000);
}

function makeChip(turnId, item, label) {
  const chip = makeEl("button", "chip", label);
  chip.type = "button";
  chip.addEventListener("click", () => scrollToEvidence(turnId, item.chunk_id));
  return chip;
}

function chipLabel(item, index) {
  const name = item.title || item.filename || "source";
  const pages = item.page_start != null
    ? "p. " + item.page_start + (item.page_end && item.page_end !== item.page_start ? "–" + item.page_end : "")
    : null;
  return "[" + (index + 1) + "] " + name + (pages ? ", " + pages : "");
}

function renderAnswerWithCitations(container, turnId, answerText, citationsByChunkId, evidenceIndexByChunkId) {
  clearChildren(container);
  const pattern = /\[([^\[\]]+)\]/g;
  let lastIndex = 0;
  let match;
  while ((match = pattern.exec(answerText)) !== null) {
    const chunkId = match[1];
    if (!citationsByChunkId.has(chunkId)) continue;
    if (match.index > lastIndex) {
      container.appendChild(document.createTextNode(answerText.slice(lastIndex, match.index)));
    }
    const item = citationsByChunkId.get(chunkId);
    const index = evidenceIndexByChunkId.get(chunkId) || 0;
    container.appendChild(makeChip(turnId, item, chipLabel(item, index)));
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < answerText.length) {
    container.appendChild(document.createTextNode(answerText.slice(lastIndex)));
  }
}

/* Issue #67: coverage strip — which documents the answer's evidence
 * came from, and how many chunks each contributed. The whole line is
 * one textContent string, so stored titles cannot inject markup. */
function renderCoverageStrip(coverage) {
  if (!coverage || coverage.length === 0) return null;
  const parts = coverage.map((entry) => {
    const name = entry.title || "source";
    const noun = entry.chunk_count === 1 ? " chunk" : " chunks";
    return name + " (" + entry.chunk_count + noun + ")";
  });
  const label = coverage.length === 1 ? "Evidence from 1 document: " : "Evidence from " + coverage.length + " documents: ";
  return makeEl("p", "coverage-strip", label + parts.join(" · "));
}

/* Issue #70: the scope header repeats what was searched at the top
 * of every turn ("Searched: A, B" / "Searched: all documents"), from
 * the server's scope object — never from client-side selection state,
 * so it cannot claim a scope the server did not use. textContent
 * only, like everything document-derived. */
function renderScopeHeader(payload) {
  if (!payload.scope || !payload.scope.label) return null;
  return makeEl("p", "scope-header", payload.scope.label);
}

/* Issue #71: a broad answer renders as sub-headed sections, one per
 * searched document, ending with the server's "what this does not
 * cover" note — never one flat summary. Section headings, text and
 * the note all render via textContent; citations inside a section
 * become the same evidence chips as a normal answer. Not-found and
 * unverified sections are labelled by their server-written text and
 * a muted style, so a document with no coverage reads as exactly
 * that, not as a gap in the layout. */
function renderBroadSections(payload, turnId, byChunkId, evidenceIndex) {
  const broad = payload.broad;
  if (!broad || !broad.sections || broad.sections.length === 0) return null;
  const wrap = makeEl("div", "broad-sections");
  broad.sections.forEach((section) => {
    const block = makeEl("section", "broad-section broad-section-" + section.status);
    block.appendChild(makeEl("h4", "broad-section-heading", section.sub_question));
    const text = makeEl("p", "broad-section-text");
    renderAnswerWithCitations(text, turnId, section.text, byChunkId, evidenceIndex);
    block.appendChild(text);
    wrap.appendChild(block);
  });
  if (broad.coverage_note) {
    const coverage = makeEl("div", "broad-coverage");
    coverage.appendChild(makeEl("h4", "broad-coverage-heading", "What this does not cover"));
    coverage.appendChild(makeEl(
      "p",
      "broad-coverage-note",
      broad.coverage_note.replace(/^What this does not cover:\s*/, "")
    ));
    wrap.appendChild(coverage);
  }
  return wrap;
}

function renderEvidenceInto(section, turnId, evidence) {
  clearChildren(section);
  if (evidence.length === 0) return;
  section.appendChild(makeEl("h3", null, "Evidence"));
  evidence.forEach((item, index) => {
    const card = makeEl("article", "evidence-card");
    card.id = evidenceCardId(turnId, item.chunk_id);
    const title = item.title || item.filename || item.document_id;
    card.appendChild(makeEl("h4", null, "[" + (index + 1) + "] " + title));
    const metaBits = [];
    if (item.filename && item.filename !== title) metaBits.push(item.filename);
    if (item.page_start != null) {
      metaBits.push(
        "pages " + item.page_start +
        (item.page_end && item.page_end !== item.page_start ? "–" + item.page_end : "")
      );
    }
    metaBits.push("score " + item.score.toFixed(3));
    if (item.dense_score != null) metaBits.push("dense " + item.dense_score.toFixed(3));
    metaBits.push(item.method);
    card.appendChild(makeEl("p", "card-meta", metaBits.join(" · ")));
    card.appendChild(makeEl("p", "snippet", item.snippet));
    section.appendChild(card);
  });
}

function appendTurn(question) {
  turnCounter += 1;
  const turnId = turnCounter;
  $("conversation-empty").hidden = true;
  const thread = $("conversation-thread");
  const turn = makeEl("article", "turn");
  turn.appendChild(makeEl("div", "turn-question", question));
  const body = makeEl("div", "turn-body");
  body.appendChild(makeEl("p", "state-line", "Searching the stored evidence…"));
  turn.appendChild(body);
  thread.appendChild(turn);
  turn.scrollIntoView({ behavior: "smooth", block: "end" });
  return { turnId, body };
}

async function handleAsk(event) {
  event.preventDefault();
  const input = $("question-input");
  const button = $("ask-button");
  const state = $("ask-state");
  state.textContent = "";
  const question = input.value.trim();
  if (!question) {
    state.textContent = "Type a question first.";
    return;
  }
  const { turnId, body } = appendTurn(question);
  input.value = "";
  button.disabled = true;
  try {
    /* Issues #65/#70: a ticked selection travels with the question
     * as document_ids; an empty selection sends no scope at all,
     * which is library-wide search. */
    const queryBody = { question: question, top_k: 10 };
    if (selectedDocuments.size > 0) {
      queryBody.document_ids = Array.from(selectedDocuments.keys());
    }
    const response = await fetch("/api/v1/query", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(queryBody),
    });
    if (!response.ok) {
      const error = new Error(await readErrorDetail(response));
      error.status = response.status;
      throw error;
    }
    const payload = await response.json();
    clearChildren(body);
    const evidence = payload.evidence || [];
    if ((payload.decision === "ANSWERED" || payload.decision === "PARTIAL") && payload.answer) {
      const citations = payload.citations || [];
      const byChunkId = new Map(citations.map((item) => [item.chunk_id, item]));
      // Chip numbers match the evidence card numbers (ranking order),
      // not the order citations happen to appear in the answer.
      const evidenceIndex = new Map(evidence.map((item, i) => [item.chunk_id, i]));
      const answerBox = makeEl("div", "turn-answer");
      const scopeHeader = renderScopeHeader(payload);
      if (scopeHeader) answerBox.appendChild(scopeHeader);
      /* Issue #69: a partial answer is labelled as one, in plain
       * words, above the supported part. The not-found part is also
       * labelled inside the answer text itself, so copy-paste keeps
       * the boundary. */
      if (payload.decision === "PARTIAL") {
        answerBox.appendChild(makeEl(
          "p",
          "partial-note",
          payload.broad
            ? "Partial answer — see the sections and the coverage note below for what was not covered."
            : "Partial answer — part of your question was not found in your documents."
        ));
      }
      /* Issue #71: broad answers render their labelled sections;
       * the flat answer text (same content, for copy-paste) is not
       * also shown, or the sections would appear twice. */
      const broadSections = renderBroadSections(payload, turnId, byChunkId, evidenceIndex);
      if (broadSections) {
        answerBox.appendChild(broadSections);
      } else {
        const answerText = makeEl("p");
        renderAnswerWithCitations(answerText, turnId, payload.answer, byChunkId, evidenceIndex);
        answerBox.appendChild(answerText);
      }
      const chips = makeEl("div", "citation-chips");
      citations.forEach((item) =>
        chips.appendChild(makeChip(turnId, item, chipLabel(item, evidenceIndex.get(item.chunk_id) || 0)))
      );
      answerBox.appendChild(chips);
      body.appendChild(answerBox);
      /* Issue #67: the coverage strip sits under the answer, above
       * the evidence cards, and only renders when the server sent
       * per-document counts for this answer. */
      const strip = renderCoverageStrip(payload.coverage || []);
      if (strip) body.appendChild(strip);
    } else if (payload.decision === "GUIDANCE") {
      // GT-61 objective 4: a topic-less question gets guidance, not a
      // bare decline and not an answer. Visually distinct from both:
      // the dashed guidance panel (shared with the empty-state box),
      // never the answer box or the decline box. All strings render
      // via textContent, so stored titles cannot inject markup; the
      // example buttons only fill the composer, they never ask.
      const guide = makeEl("div", "turn-guidance conversation-empty");
      const guideScope = renderScopeHeader(payload);
      if (guideScope) guide.appendChild(guideScope);
      guide.appendChild(makeEl("h3", null, "What is stored, and how to ask"));
      guide.appendChild(makeEl("p", null, payload.message));
      const docs = (payload.guidance && payload.guidance.documents) || [];
      if (docs.length > 0) {
        guide.appendChild(makeEl("p", null, "Stored documents:"));
        const list = makeEl("ul", null);
        docs.forEach((title) => list.appendChild(makeEl("li", null, title)));
        guide.appendChild(list);
      }
      const examples = (payload.guidance && payload.guidance.examples) || [];
      if (examples.length > 0) {
        guide.appendChild(makeEl("p", null, "Try asking:"));
        examples.forEach((example) => {
          const button = makeEl("button", "text-button", example);
          button.addEventListener("click", () => {
            $("question-input").value = example;
            $("question-input").focus();
          });
          guide.appendChild(button);
        });
      }
      body.appendChild(guide);
    } else if (payload.decision === "ABSTAIN") {
      const decline = makeEl("div", "turn-decline");
      const declineScope = renderScopeHeader(payload);
      if (declineScope) decline.appendChild(declineScope);
      decline.appendChild(makeEl("h3", null, "GroundTruth declined to answer"));
      // The server message is already plain language (see #51): no
      // internal ids reach the user.
      decline.appendChild(makeEl("p", null, payload.message));
      /* Issue #71: a broad decline still shows its labelled
       * per-document sections (each not found / withheld) and the
       * coverage note, so "nothing covers this topic" is shown per
       * document instead of as one bare refusal. */
      const broadDecline = renderBroadSections(
        payload, turnId, new Map(), new Map()
      );
      if (broadDecline) decline.appendChild(broadDecline);
      /* Issue #69 structured decline: what was searched, the closest
       * passage that was not enough, and narrower questions to try.
       * Every string renders via textContent; suggestion buttons only
       * fill the composer, they never ask on their own. */
      const info = payload.decline || {};
      const searched = info.documents_in_scope || [];
      /* The scope header above already names the searched set (the
       * server builds both from the same list); only fall back to
       * this line for older payloads without a scope object. */
      if (!declineScope && searched.length > 0) {
        decline.appendChild(makeEl(
          "p",
          "decline-searched",
          "Documents in scope: " + searched.join(", ")
        ));
      }
      if (info.closest) {
        const closest = info.closest;
        const page = closest.page_start != null
          ? ", p. " + closest.page_start +
            (closest.page_end && closest.page_end !== closest.page_start
              ? "–" + closest.page_end
              : "")
          : "";
        decline.appendChild(makeEl(
          "p",
          "decline-closest-label",
          "Closest passage (not enough to answer from): " + closest.title + page
        ));
        decline.appendChild(makeEl("p", "decline-closest", closest.snippet));
      }
      const suggestions = info.suggestions || [];
      if (suggestions.length > 0) {
        decline.appendChild(makeEl("p", null, "Try a narrower question:"));
        suggestions.forEach((suggestion) => {
          const button = makeEl("button", "text-button decline-suggestion", suggestion);
          button.addEventListener("click", () => {
            $("question-input").value = suggestion;
            $("question-input").focus();
          });
          decline.appendChild(button);
        });
      }
      if (suggestions.length === 0) {
        decline.appendChild(makeEl(
          "p",
          "decline-hint",
          "Why this happens: the answer could only come from stored evidence, and " +
            "what was retrieved was not enough to support one. A more specific " +
            "question, or uploading the document that covers it, usually helps."
        ));
      }
      body.appendChild(decline);
    } else {
      // e.g. EVIDENCE_FOUND without generation: show the message and the
      // evidence below; there is no answer text to present.
      const answerBox = makeEl("div", "turn-answer");
      const fallbackScope = renderScopeHeader(payload);
      if (fallbackScope) answerBox.appendChild(fallbackScope);
      answerBox.appendChild(makeEl("p", null, payload.message));
      body.appendChild(answerBox);
    }
    const evidenceSection = makeEl("div", "turn-evidence");
    renderEvidenceInto(evidenceSection, turnId, evidence);
    body.appendChild(evidenceSection);
  } catch (err) {
    clearChildren(body);
    body.appendChild(makeEl("div", "turn-error", "The question could not be answered: " + err.message));
    /* A scope rejection (unknown id / oversized selection) can mean
     * the selection went stale server-side; refreshing the library
     * prunes dead ids so the next question is not doomed to repeat
     * the same error. */
    if (err.status === 404 || err.status === 422) refreshDocuments();
  } finally {
    button.disabled = false;
  }
}

/* ---------------- wiring ---------------- */

document.addEventListener("DOMContentLoaded", () => {
  $("upload-form").addEventListener("submit", handleUpload);
  $("ask-form").addEventListener("submit", handleAsk);
  $("file-input").addEventListener("change", showChosenFile);
  $("clear-conversation").addEventListener("click", () => {
    clearChildren($("conversation-thread"));
    $("conversation-empty").hidden = false;
  });
  $("clear-scope").addEventListener("click", clearScope);
  /* Issue #70: the all-documents toggle is the one control that
   * clears the whole selection back to library-wide search. */
  $("all-documents-toggle").addEventListener("click", clearScope);
  renderScopeBar();
  const dropzone = $("dropzone");
  dropzone.addEventListener("dragover", (event) => {
    event.preventDefault();
    dropzone.classList.add("drag-over");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag-over"));
  dropzone.addEventListener("drop", (event) => {
    event.preventDefault();
    dropzone.classList.remove("drag-over");
    if (event.dataTransfer && event.dataTransfer.files.length > 0) {
      $("file-input").files = event.dataTransfer.files;
      showChosenFile();
    }
  });
  // Enter asks; Shift+Enter keeps a newline in the composer.
  $("question-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("ask-form").requestSubmit();
    }
  });
  refreshStatus();
  refreshDocuments();
});
