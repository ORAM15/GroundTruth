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

/* Issue #90 v2 theme: dark (ink navy/indigo/teal) and light (ivory/
 * coral/chartreuse). The inline head script sets data-theme before
 * first paint from the saved choice or prefers-color-scheme; this
 * toggle flips it and persists the choice. Labels name the theme the
 * button switches TO, aria-pressed marks light as the pressed state. */
const THEME_STORAGE_KEY = "gt-theme";

function currentTheme() {
  return document.documentElement.getAttribute("data-theme") === "light"
    ? "light" : "dark";
}

function syncThemeToggle() {
  const toggle = $("theme-toggle");
  if (!toggle) return;
  const light = currentTheme() === "light";
  toggle.textContent = light ? "Dark theme" : "Light theme";
  toggle.setAttribute(
    "aria-label",
    light ? "Switch to dark theme" : "Switch to light theme"
  );
}

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch (err) {
    /* Private mode / storage disabled: theme still applies this visit. */
  }
  syncThemeToggle();
}

function toggleTheme() {
  setTheme(currentTheme() === "light" ? "dark" : "light");
  /* Issue #102: the Google button is an iframe with its own theme;
   * re-render it so it matches the page theme just chosen. */
  if (typeof renderAuthArea === "function" && googleSignInConfig()) {
    gisClientId = null;
    renderAuthArea();
  }
}

/* Follow live OS theme flips only while the user has made no saved
 * choice; a saved choice always wins. Other tabs sync via storage. */
function watchThemeChanges() {
  if (window.matchMedia) {
    const media = window.matchMedia("(prefers-color-scheme: light)");
    const onChange = (event) => {
      let saved = null;
      try { saved = window.localStorage.getItem(THEME_STORAGE_KEY); } catch (err) { saved = null; }
      if (saved !== "dark" && saved !== "light") {
        document.documentElement.setAttribute(
          "data-theme", event.matches ? "light" : "dark");
        syncThemeToggle();
      }
    };
    if (media.addEventListener) media.addEventListener("change", onChange);
  }
  window.addEventListener("storage", (event) => {
    if (event.key === THEME_STORAGE_KEY &&
        (event.newValue === "dark" || event.newValue === "light")) {
      document.documentElement.setAttribute("data-theme", event.newValue);
      syncThemeToggle();
    }
  });
}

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

/* Issue #96: honest cold-start UX. The free Render instance sleeps
 * when idle; the first /ready request can hang for up to a minute
 * while it wakes. If the first check has not answered within a few
 * seconds we say so plainly (waking panel + elapsed counter +
 * retry), instead of leaving "checking status…" up with no
 * explanation. Any definitive answer (ready / store unavailable /
 * not configured / service error) hides the panel: waking is only
 * ever claimed while the request is genuinely still pending or
 * being retried after a network-level failure. */
const WAKING_SHOW_AFTER_MS = 2500;
const WAKING_MAX_ATTEMPTS = 6;
const WAKING_RETRY_DELAY_MS = 8000;
let wakingAttempts = 0;
let wakingStartedAt = null;
let wakingElapsedTimer = null;
let wakingRetryTimer = null;
let statusCheckSeq = 0;

function showWakingPanel(detail) {
  const panel = $("waking-panel");
  if (!panel) return;
  if (detail) $("waking-detail").textContent = detail;
  panel.hidden = false;
  $("status-dot").className = "status-dot status-waking";
  $("status-text").textContent = "Waking the demo server…";
  if (wakingStartedAt === null) wakingStartedAt = Date.now();
  const tick = () => {
    const seconds = Math.floor((Date.now() - wakingStartedAt) / 1000);
    $("waking-elapsed").textContent =
      seconds > 0 ? "Waiting " + seconds + "s" : "";
  };
  tick();
  if (!wakingElapsedTimer) wakingElapsedTimer = window.setInterval(tick, 1000);
}

function hideWakingPanel() {
  const panel = $("waking-panel");
  if (panel) panel.hidden = true;
  if (wakingElapsedTimer) window.clearInterval(wakingElapsedTimer);
  /* A pending auto-retry must not resurrect the panel after a
   * definitive answer already arrived (#96 review B3). */
  if (wakingRetryTimer) window.clearTimeout(wakingRetryTimer);
  wakingRetryTimer = null;
  wakingElapsedTimer = null;
  wakingStartedAt = null;
}

function scheduleWakingRetry() {
  if (wakingRetryTimer) return;
  wakingRetryTimer = window.setTimeout(() => {
    wakingRetryTimer = null;
    refreshStatus({ waking: true });
    refreshDocuments();
  }, WAKING_RETRY_DELAY_MS);
}

async function refreshStatus(options) {
  const waking = Boolean(options && options.waking);
  /* Generation counter (#96 review B4): overlapping checks (waking
   * retry, manual retry, post-ask refresh) resolve out of order;
   * only the newest check may touch the UI, stale resolutions are
   * dropped instead of resurrecting the waking panel over Ready. */
  const seq = ++statusCheckSeq;
  const dot = $("status-dot");
  const text = $("status-text");
  const banner = $("error-banner");
  let slowTimer = null;
  if (waking) {
    wakingAttempts += 1;
    slowTimer = window.setTimeout(() => {
      if (seq === statusCheckSeq) showWakingPanel();
    }, WAKING_SHOW_AFTER_MS);
  }
  try {
    const response = await fetch("/ready");
    if (slowTimer) window.clearTimeout(slowTimer);
    if (seq !== statusCheckSeq) return;
    hideWakingPanel();
    wakingAttempts = 0;
    if (response.ok) {
      dot.className = "status-dot status-ready";
      text.textContent = "Ready — evidence library available";
      /* Recovery clears any earlier store-unavailable banner: the
       * page must never claim the store is down under a working
       * answer (#90 review). */
      banner.hidden = true;
      banner.textContent = "";
      return;
    }
    let detail = "";
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") detail = body.detail;
    } catch (err) { /* detail stays empty */ }
    dot.className = "status-dot status-down";
    if (detail.toLowerCase().includes("not configured")) {
      text.textContent = "Not configured — the document store is not set up yet";
      banner.hidden = true;
      banner.textContent = "";
    } else if (response.status === 503) {
      /* Store exists but temporarily unreachable (e.g. free-tier
       * allowance exhausted): documents are not gone. This is a
       * definitive answer, not a cold start — no waking claim. */
      text.textContent = "Document store temporarily unavailable — please try again later";
      banner.textContent =
        "The document store is temporarily unavailable, so the library " +
        "and questions cannot load right now. Your documents are not " +
        "deleted — please try again later.";
      banner.hidden = false;
    } else {
      text.textContent = "Service error — please try again later";
    }
  } catch (err) {
    if (slowTimer) window.clearTimeout(slowTimer);
    if (seq !== statusCheckSeq) return;
    if (waking && wakingAttempts < WAKING_MAX_ATTEMPTS) {
      /* Network-level failure during wake-up (the sleeping instance
       * dropped the request): keep the honest waking state and
       * retry on a bounded schedule instead of declaring the
       * service unreachable. */
      showWakingPanel(
        "The free server sleeps when nobody is using it and may " +
        "still be waking up. Retrying automatically — the first visit can " +
        "take up to a minute. Your documents are stored separately " +
        "and are not affected."
      );
      scheduleWakingRetry();
      return;
    }
    hideWakingPanel();
    wakingAttempts = 0;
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
  if (documents.length === 0) {
    /* Only a loaded, genuinely empty list may claim emptiness; the
     * initial markup says "Loading…" so a cold start never reports
     * an empty library it has not seen yet (#96). */
    empty.textContent = "No documents stored yet. Upload a PDF to begin.";
  }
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
    if (doc.workspace_id && doc.workspace_id !== "public-demo") {
      side.appendChild(makeEl("span", "doc-status", "Private"));
      const del = makeEl("button", "doc-retry-button", "Delete");
      del.type = "button";
      del.setAttribute("aria-label", "Delete " + name);
      del.addEventListener("click", (event) => {
        event.stopPropagation();
        deleteDocument(doc);
      });
      side.appendChild(del);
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

/* Issues #94 + #102: workspace/auth state and browser sign-in.
 *
 * The server is the only authority: /api/v1/workspaces says whether
 * sign-in is configured, whether this browser is authenticated, and
 * (only for a fully configured Google issuer) the public client id
 * for Google Identity Services. Unconfigured deployments render no
 * login control at all and behave exactly as the legacy demo.
 *
 * The ID token lives in sessionStorage (tab-scoped, gone when the
 * tab closes) and is attached to API calls as a bearer token. Its
 * contents are never rendered — no email, no name, no claims; the
 * signed-in state is a neutral "Signed in" line plus the
 * server-driven workspace badge. The one claim read locally is
 * `exp`, only to clear an expired token promptly; the server still
 * verifies signature/issuer/audience/expiry on every call, and a
 * 401 clears the token and falls back to the read-only demo with an
 * honest message — never a fake signed-in state. */
const ID_TOKEN_STORAGE_KEY = "gt-id-token";
const GIS_SCRIPT_URL = "https://accounts.google.com/gsi/client";

function storedIdToken() {
  try {
    return window.sessionStorage.getItem(ID_TOKEN_STORAGE_KEY);
  } catch (e) {
    return null;
  }
}

function storeIdToken(token) {
  try {
    window.sessionStorage.setItem(ID_TOKEN_STORAGE_KEY, token);
  } catch (e) {
    /* Storage unavailable: the token still applies to this call
     * chain via refreshWorkspace's server check failing honestly. */
  }
}

function clearIdToken() {
  try {
    window.sessionStorage.removeItem(ID_TOKEN_STORAGE_KEY);
  } catch (e) {}
}

function authHeaders() {
  const token = storedIdToken();
  return token ? { Authorization: "Bearer " + token } : {};
}

let workspaceState = {
  auth_configured: false,
  auth_misconfigured: false,
  authenticated: false,
  sign_in: null,
};
/* One honest status line that survives a workspace refresh (expired
 * token, signed out, sign-in rejected) until the next auth change. */
let authNotice = "";
let gisLoadPromise = null;
let gisClientId = null;
let gisInitializedClientId = null;
let tokenExpiryTimer = null;
/* Refresh generation guard (same pattern as the waking retry): a
 * workspace refresh that resolves after a newer one started — e.g.
 * an in-flight check landing after sign-out — must not resurrect a
 * stale signed-in UI. */
let workspaceRefreshGeneration = 0;
let transientAuthNotice = false;
/* Issue #104: bumped whenever the signed-in identity leaves the
 * screen (sign-out, expiry, rejected token, account switch). Async
 * work captures it before fetching; a result that lands after the
 * bump belongs to the previous identity and must never render —
 * that resurrection is how private content survived sign-out. */
let authGeneration = 0;

function tokenExpiryMs(token) {
  /* Local expiry hint only — never trusted for identity. Returns
   * null for anything that is not a JWT-shaped string with a
   * numeric exp; the server remains the verifier. */
  try {
    const parts = String(token).split(".");
    if (parts.length !== 3) return null;
    const payload = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = payload + "=".repeat((4 - (payload.length % 4)) % 4);
    const claims = JSON.parse(window.atob(padded));
    return typeof claims.exp === "number" ? claims.exp * 1000 : null;
  } catch (e) {
    return null;
  }
}

function scheduleTokenExpiry() {
  if (tokenExpiryTimer !== null) {
    window.clearTimeout(tokenExpiryTimer);
    tokenExpiryTimer = null;
  }
  const token = storedIdToken();
  if (!token) return;
  const expiry = tokenExpiryMs(token);
  if (expiry === null) return;
  const delay = expiry - Date.now();
  if (delay <= 0) {
    handleExpiredToken();
    return;
  }
  tokenExpiryTimer = window.setTimeout(
    handleExpiredToken,
    Math.min(delay, 2147483647)
  );
}

function renderWorkspaceChrome() {
  /* Badge, export affordance, and the auth area all derive from
   * workspaceState; render them together so they can never disagree
   * (e.g. a "Private workspace" badge beside a sign-in button). */
  const badge = $("workspace-badge");
  if (badge) {
    badge.textContent = workspaceState.authenticated
      ? "Private workspace + public demo"
      : workspaceState.auth_configured
        ? "Public demo (read-only)"
        : "Public demo";
  }
  const exportButton = $("export-button");
  if (exportButton) exportButton.hidden = !workspaceState.authenticated;
  renderAuthArea();
}

function clearPrivateOnScreenContent() {
  /* Issue #104 — sign-out/expiry/account switch, synchronously and
   * regardless of what the network does next: the library list
   * itself (private filenames), the selection, the conversation,
   * the inspector quote, upload activity/result (private filename),
   * the chosen-file and question inputs, and the signed-in chrome
   * all leave the screen NOW. Before this fix only the
   * conversation/inspector/selection cleared; the library stayed
   * rendered until a later anonymous fetch happened to succeed, so
   * a slow or failed refresh left private documents visible after
   * sign-out until reload. The anonymous library is repopulated by
   * the refresh that follows; until it lands the panel honestly
   * says it is loading. */
  authGeneration += 1;
  workspaceState = { ...workspaceState, authenticated: false };
  selectedDocuments.clear();
  libraryHasNonStored = false;
  renderScopeBar();
  const list = $("documents-list");
  if (list) clearChildren(list);
  const count = $("library-count");
  if (count) count.textContent = "…";
  const docsEmpty = $("documents-empty");
  if (docsEmpty) {
    docsEmpty.textContent = "Loading the evidence library…";
    docsEmpty.hidden = false;
  }
  const docsError = $("documents-error");
  if (docsError) {
    docsError.textContent = "";
    docsError.hidden = true;
  }
  const thread = $("conversation-thread");
  if (thread) clearChildren(thread);
  const empty = $("conversation-empty");
  if (empty) empty.hidden = false;
  if (typeof resetInspector === "function") resetInspector();
  const activity = $("upload-activity");
  if (activity) activity.hidden = true;
  /* The activity card's text names the private file ("Stored: …");
   * hiding the card is not clearing it (#104 review). */
  for (const id of ["activity-label", "activity-detail", "upload-state"]) {
    const el = $(id);
    if (el) el.textContent = "";
  }
  const result = $("upload-result");
  if (result) {
    clearChildren(result);
    result.hidden = true;
  }
  const fileInput = $("file-input");
  if (fileInput) fileInput.value = "";
  const dropzoneText = $("dropzone-text");
  if (dropzoneText) dropzoneText.textContent = "Drop a PDF here, or choose a file";
  const question = $("question-input");
  if (question) question.value = "";
  const askState = $("ask-state");
  if (askState) askState.textContent = "";
  const errorBanner = $("error-banner");
  if (errorBanner) {
    clearChildren(errorBanner);
    errorBanner.hidden = true;
  }
  renderWorkspaceChrome();
}

function handleSessionRejected() {
  /* Issue #104 review: a 401 from ANY path (ask, upload, poll,
   * retry, export, delete — not just workspace/documents) means the
   * server no longer accepts this token (revocation, clock skew)
   * even if the local exp is still in the future. Treat it exactly
   * like expiry: clear the token and the private screen now, then
   * repopulate as the read-only demo. Returns false when there was
   * no token to reject (anonymous 401s keep their own handling). */
  if (!storedIdToken()) return false;
  clearIdToken();
  if (tokenExpiryTimer !== null) {
    window.clearTimeout(tokenExpiryTimer);
    tokenExpiryTimer = null;
  }
  authNotice =
    "Your sign-in expired or was not accepted — you are back on " +
    "the read-only public demo. Sign in again to use your " +
    "private workspace.";
  transientAuthNotice = false;
  clearPrivateOnScreenContent();
  refreshWorkspace().then(() => refreshDocuments());
  return true;
}

async function handleExpiredToken() {
  const token = storedIdToken();
  if (!token) return;
  /* Re-check on fire: the timer delay is capped, and a token that
   * is still valid must be rescheduled, not cleared. */
  const expiry = tokenExpiryMs(token);
  if (expiry !== null && expiry > Date.now()) {
    scheduleTokenExpiry();
    return;
  }
  clearIdToken();
  authNotice =
    "Your sign-in expired — you are back on the read-only public " +
    "demo. Sign in again to use your private workspace.";
  transientAuthNotice = false;
  clearPrivateOnScreenContent();
  await refreshWorkspace();
  await refreshDocuments();
}

function googleSignInConfig() {
  const signIn = workspaceState.sign_in;
  if (
    signIn &&
    signIn.provider === "google" &&
    typeof signIn.client_id === "string" &&
    signIn.client_id
  ) {
    return signIn;
  }
  return null;
}

function renderAuthArea() {
  const area = $("auth-area");
  if (!area) return;
  const buttonBox = $("google-signin-button");
  const status = $("auth-status");
  const signOut = $("sign-out-button");
  const signIn = googleSignInConfig();
  if (workspaceState.authenticated) {
    area.hidden = false;
    buttonBox.hidden = true;
    signOut.hidden = false;
    status.textContent =
      authNotice || "Signed in — uploads go to your private workspace.";
    return;
  }
  signOut.hidden = true;
  if (signIn) {
    area.hidden = false;
    buttonBox.hidden = false;
    status.textContent =
      authNotice || "Read-only demo — sign in to upload privately.";
    ensureGoogleButton(signIn);
    return;
  }
  buttonBox.hidden = true;
  const message =
    authNotice ||
    (workspaceState.auth_misconfigured
      ? "Sign-in is misconfigured on this deployment — the demo is read-only."
      : workspaceState.auth_configured
        ? "Sign-in is configured, but browser sign-in is not available " +
          "on this deployment — the demo is read-only."
        : "");
  status.textContent = message;
  area.hidden = !message;
}

function loadGoogleIdentityScript() {
  if (window.google && window.google.accounts && window.google.accounts.id) {
    return Promise.resolve();
  }
  if (!gisLoadPromise) {
    gisLoadPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = GIS_SCRIPT_URL;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = () => {
        gisLoadPromise = null;
        reject(new Error("Google sign-in script failed to load"));
      };
      document.head.appendChild(script);
    });
  }
  return gisLoadPromise;
}

async function ensureGoogleButton(signIn) {
  const buttonBox = $("google-signin-button");
  if (!buttonBox) return;
  if (gisClientId === signIn.client_id && buttonBox.childElementCount > 0) {
    return;
  }
  try {
    await loadGoogleIdentityScript();
  } catch (e) {
    if (!workspaceState.authenticated) {
      $("auth-status").textContent =
        "Could not load Google sign-in — check your connection and " +
        "reload. The demo remains read-only.";
    }
    return;
  }
  if (
    !window.google ||
    !window.google.accounts ||
    !window.google.accounts.id ||
    workspaceState.authenticated
  ) {
    return;
  }
  if (gisInitializedClientId !== signIn.client_id) {
    window.google.accounts.id.initialize({
      client_id: signIn.client_id,
      callback: handleGoogleCredential,
      auto_select: false,
    });
    gisInitializedClientId = signIn.client_id;
  }
  clearChildren(buttonBox);
  window.google.accounts.id.renderButton(buttonBox, {
    type: "standard",
    theme: currentTheme() === "light" ? "outline" : "filled_black",
    size: "large",
    text: "signin_with",
    shape: "pill",
  });
  gisClientId = signIn.client_id;
}

async function handleGoogleCredential(response) {
  const credential =
    response && typeof response.credential === "string"
      ? response.credential
      : "";
  if (!credential) {
    authNotice =
      "Google sign-in did not return a credential — you are still " +
      "on the read-only public demo.";
    renderAuthArea();
    return;
  }
  /* Account switch (#104): a different credential arriving while a
   * token is stored means the previous identity's private content
   * must leave the screen before the new one is verified — the same
   * clearing as sign-out, generation bump included. */
  const previousToken = storedIdToken();
  if (previousToken && previousToken !== credential) {
    clearPrivateOnScreenContent();
  }
  storeIdToken(credential);
  if (storedIdToken() !== credential) {
    authNotice =
      "Sign-in could not be kept because browser storage is " +
      "unavailable — you are still on the read-only public demo.";
    renderAuthArea();
    return;
  }
  authNotice = "";
  await refreshWorkspace();
  if (workspaceState.authenticated) {
    selectedDocuments.clear();
    renderScopeBar();
  }
  /* Repopulate either way (#104 review): a rejected credential
   * cleared the library in the 401 path, and leaving it on
   * "Loading…" forever is its own silent failure. */
  refreshDocuments();
  /* If the server rejected the token, refreshWorkspace's 401 path
   * has already cleared it and set the honest notice. */
}

async function signOut() {
  clearIdToken();
  if (tokenExpiryTimer !== null) {
    window.clearTimeout(tokenExpiryTimer);
    tokenExpiryTimer = null;
  }
  try {
    if (window.google && window.google.accounts && window.google.accounts.id) {
      window.google.accounts.id.disableAutoSelect();
    }
  } catch (e) {}
  authNotice = "Signed out — you are viewing the read-only public demo.";
  transientAuthNotice = false;
  clearPrivateOnScreenContent();
  await refreshWorkspace();
  await refreshDocuments();
}

async function refreshWorkspace() {
  const generation = ++workspaceRefreshGeneration;
  const sentToken = storedIdToken();
  try {
    const response = await fetch("/api/v1/workspaces", { headers: authHeaders() });
    if (generation !== workspaceRefreshGeneration) return;
    if (response.status === 401) {
      /* Expired/invalid token: clear it so the UI recovers as
       * anonymous instead of attaching a dead token forever, and
       * say so plainly instead of silently changing state. Only
       * clear the token this request actually sent — a stale 401
       * must never clear a fresh sign-in that landed meanwhile. */
      let clearedIdentity = false;
      if (sentToken && storedIdToken() === sentToken) {
        clearIdToken();
        authNotice =
          "Your sign-in expired or was not accepted — you are back on " +
          "the read-only public demo. Sign in again to use your " +
          "private workspace.";
        transientAuthNotice = false;
        clearPrivateOnScreenContent();
        clearedIdentity = true;
      }
      const retry = await fetch("/api/v1/workspaces");
      if (generation !== workspaceRefreshGeneration) return;
      if (!retry.ok) throw new Error("workspace check failed");
      const retryState = await retry.json();
      if (generation !== workspaceRefreshGeneration) return;
      workspaceState = retryState;
      if (clearedIdentity) {
        /* The clear above wiped the library (#104 review): a slow
         * workspace 401 landing after the documents list already
         * rendered must repopulate it as the demo, not strand the
         * panel on "Loading…" until reload. */
        await refreshDocuments();
      }
      if (!workspaceState.auth_configured && authNotice) {
        authNotice =
          "Your saved sign-in is no longer accepted on this " +
          "deployment — you are on the public demo.";
      }
    } else if (!response.ok) {
      throw new Error("workspace check failed");
    } else if (sentToken !== storedIdToken()) {
      /* The identity changed while this check was in flight (e.g.
       * sign-out cleared the token): applying an authenticated
       * response now would resurrect the signed-in UI. The newer
       * refresh owns the screen. */
      return;
    } else {
      const freshState = await response.json();
      if (
        generation !== workspaceRefreshGeneration ||
        sentToken !== storedIdToken()
      ) {
        return;
      }
      workspaceState = freshState;
      if (transientAuthNotice) {
        authNotice = "";
        transientAuthNotice = false;
      }
    }
  } catch (e) {
    if (generation !== workspaceRefreshGeneration) return;
    /* A failed check (provider 503, network drop) must not assert
     * "unconfigured legacy demo" on a configured deployment or
     * strand a stored token with no sign-out. With a token still
     * stored, keep the last-known state and say the check failed.
     * Issue #104: with NO token stored (sign-out/expiry already
     * cleared the screen) a failed check must never resurrect the
     * signed-in state or overwrite the sign-out notice with
     * "nothing was changed" — something WAS changed, locally and
     * deliberately, and it stays changed. */
    if (storedIdToken()) {
      authNotice =
        "Could not check your sign-in state just now — reload to " +
        "retry. Nothing was changed.";
      transientAuthNotice = true;
    } else {
      workspaceState = { ...workspaceState, authenticated: false };
      if (!authNotice && workspaceState.auth_configured) {
        authNotice =
          "Could not check your sign-in state just now — you are " +
          "viewing the public demo. Reload to retry.";
        transientAuthNotice = true;
      }
    }
  }
  renderWorkspaceChrome();
  scheduleTokenExpiry();
}

async function exportWorkspace() {
  const generation = authGeneration;
  const response = await fetch("/api/v1/export", { headers: authHeaders() });
  /* Signed out while the export was in flight (#104): do not hand
   * the private export to whoever is at the browser now. */
  if (generation !== authGeneration) return;
  if (response.status === 401 && handleSessionRejected()) return;
  if (!response.ok) return;
  const exportText = await response.text();
  if (generation !== authGeneration) return;
  const blob = new Blob([exportText], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "groundtruth-export.json";
  link.click();
  URL.revokeObjectURL(link.href);
}

async function deleteDocument(doc) {
  const generation = authGeneration;
  const response = await fetch(
    "/api/v1/documents/" + encodeURIComponent(doc.document_id),
    { method: "DELETE", headers: authHeaders() }
  );
  if (generation !== authGeneration) return;
  if (response.status === 401 && handleSessionRejected()) return;
  if (response.ok) {
    selectedDocuments.delete(doc.document_id);
    refreshDocuments();
  }
}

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
    const generation = authGeneration;
    try {
      const sentToken = storedIdToken();
      const response = await fetch("/api/v1/documents", { headers: authHeaders() });
      if (generation !== authGeneration || storedIdToken() !== sentToken) {
        /* Issue #104: this list was fetched for the previous
         * identity (sign-out/expiry landed mid-flight). Rendering
         * it would put private documents back on screen; the
         * refresh for the current identity owns the panel. */
        return;
      }
      if (
        response.status === 401 &&
        sentToken &&
        storedIdToken() === sentToken
      ) {
        /* Issue #102: an expired/rejected token must not strand the
         * library in a failed state (this races the workspace check
         * on first load). Clear it, surface the honest notice via
         * the workspace refresh, and retry as the read-only demo. */
        clearIdToken();
        authNotice =
          "Your sign-in expired or was not accepted — you are back " +
          "on the read-only public demo. Sign in again to use your " +
          "private workspace.";
        transientAuthNotice = false;
        clearPrivateOnScreenContent();
        refreshWorkspace();
        continue;
      }
      if (!response.ok) throw new Error(await readErrorDetail(response));
      const documents = await response.json();
      if (generation !== authGeneration || storedIdToken() !== sentToken) {
        return;
      }
      renderDocuments(documents);
      return;
    } catch (err) {
      if (generation !== authGeneration) return;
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
  const generation = authGeneration;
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
    if (generation !== authGeneration) {
      /* Signed out / account switched (#104): stop polling and
       * never write the private filename back into the activity
       * card for the next person at this browser. */
      stop();
      return;
    }
    inFlight = true;
    try {
      const response = await fetch(
        "/api/v1/documents/" + encodeURIComponent(documentId) + "/ingestion",
        { headers: authHeaders() }
      );
      if (generation !== authGeneration) {
        stop();
        return;
      }
      if (response.status === 401 && handleSessionRejected()) {
        stop();
        return;
      }
      if (!response.ok) throw new Error(await readErrorDetail(response));
      const job = await response.json();
      if (generation !== authGeneration) {
        stop();
        return;
      }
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
      if (generation !== authGeneration) {
        stop();
        return;
      }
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
  const generation = authGeneration;
  const name = doc.filename || doc.title || "document";
  button.disabled = true;
  setUploadActivity("", "Retrying: " + name, "Resuming processing…", null);
  try {
    const response = await fetch(
      "/api/v1/documents/" + encodeURIComponent(doc.document_id) + "/ingestion/retry",
      { method: "POST", headers: authHeaders() }
    );
    if (generation !== authGeneration) return;
    if (response.status === 401 && handleSessionRejected()) return;
    if (!response.ok) throw new Error(await readErrorDetail(response));
    const job = await response.json();
    if (generation !== authGeneration) return;
    await refreshDocuments();
    /* Sign-out during that refresh (#104 review): do not start a
     * poll under the new identity that resurrects the activity
     * card on the signed-out screen. */
    if (generation !== authGeneration) return;
    await pollIngestion(doc.document_id, {
      filename: name,
      pages: doc.pages,
      chunks: job.chunks_total || doc.chunks_total,
    });
  } catch (err) {
    if (generation !== authGeneration) return;
    setUploadActivity("alert", "Retry failed", err.message, null);
    await refreshDocuments();
  } finally {
    button.disabled = false;
  }
}

async function handleUpload(event) {
  event.preventDefault();
  const generation = authGeneration;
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
    const response = await fetch("/api/v1/documents", { method: "POST", body: formData, headers: authHeaders() });
    /* Signed out mid-upload (#104): the stored/failed result names
     * a private file — it must not reappear on the cleared screen. */
    if (generation !== authGeneration) return;
    if (response.status === 401 && handleSessionRejected()) return;
    if (!response.ok) {
      const rejection = await readUploadRejection(response);
      const error = new Error(rejection.reason);
      error.title = rejection.title;
      throw error;
    }
    const body = await response.json();
    if (generation !== authGeneration) return;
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
    if (generation !== authGeneration) return;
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
let askInFlight = false;

function evidenceCardId(turnId, chunkId) {
  return "evidence-card-" + turnId + "-" + chunkId;
}

/* Issue #90 evidence inspector: a citation click opens the exact
 * document, page and passage in the right zone (drawer/bottom sheet
 * on narrow screens) with the verified quote highlighted. Every
 * string renders via textContent/createTextNode and the highlight is
 * a <mark> element built in code — document text never becomes
 * markup, so a hostile passage cannot inject HTML here either. */
let inspectorReturnFocus = null;

/* gt90-pure:start -- quote/span logic, unit-tested via node */
/* All verified quotes for one chunk in an answer, in order. A chunk
 * cited twice with different quotes must not show the first quote
 * for both claims (#90 review blocker). */
function extractQuotes(answerText, chunkId) {
  if (!answerText) return [];
  const escaped = chunkId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const pattern = new RegExp(
    "(?:\"([^\"]+)\"|\u201c([^\u201d]+)\u201d)\\s*\\[" + escaped + "\\]",
    "g"
  );
  const quotes = [];
  let match;
  while ((match = pattern.exec(answerText)) !== null) {
    quotes.push(match[1] || match[2]);
  }
  return quotes;
}

/* The quote immediately before one specific citation marker, so an
 * inline chip shows its own claim's quote. */
function quoteBeforeMarker(textBeforeMarker) {
  const match = /(?:"([^"]+)"|\u201c([^\u201d]+)\u201d)\s*$/.exec(textBeforeMarker);
  return match ? match[1] || match[2] : null;
}

/* Exact raw span of a verified quote inside its passage, or null.
 * The server verifies quotes after whitespace normalisation, so the
 * raw passage may reflow; build a normalised->raw index map and map
 * the match back. Never approximate: a wrong highlight labelled
 * "verified" is worse than none (#90 review blocker). */
function findQuoteSpan(passage, quote) {
  if (!passage || !quote) return null;
  const exact = passage.indexOf(quote);
  if (exact >= 0) return [exact, exact + quote.length];
  const normChars = [];
  const rawIndex = [];
  let pendingSpaceRaw = -1;
  for (let i = 0; i < passage.length; i++) {
    const ch = passage[i];
    if (/\s/.test(ch)) {
      if (normChars.length > 0 && pendingSpaceRaw < 0) pendingSpaceRaw = i;
    } else {
      if (pendingSpaceRaw >= 0) {
        normChars.push(" ");
        rawIndex.push(pendingSpaceRaw);
        pendingSpaceRaw = -1;
      }
      normChars.push(ch);
      rawIndex.push(i);
    }
  }
  const normalised = normChars.join("");
  const needle = quote.replace(/\s+/g, " ").trim().replace(/^…/, "");
  if (!needle) return null;
  const at = normalised.indexOf(needle);
  if (at < 0) return null;
  const start = rawIndex[at];
  const end = rawIndex[at + needle.length - 1] + 1;
  return [start, end];
}
/* gt90-pure:end */

function renderPassageWithHighlight(container, passage, quote) {
  clearChildren(container);
  const text = passage || "";
  const span = findQuoteSpan(text, quote);
  if (!span) {
    container.appendChild(document.createTextNode(text));
    return false;
  }
  if (span[0] > 0) container.appendChild(document.createTextNode(text.slice(0, span[0])));
  container.appendChild(
    makeEl("mark", "inspector-highlight", text.slice(span[0], span[1]))
  );
  if (span[1] < text.length) {
    container.appendChild(document.createTextNode(text.slice(span[1])));
  }
  return true;
}

function openInspector(item, quotes, trigger) {
  const panel = $("inspector");
  const body = $("inspector-body");
  inspectorReturnFocus = trigger || document.activeElement;
  clearChildren(body);
  const title = item.title || item.filename || "Untitled document";
  body.appendChild(makeEl("h3", "inspector-title", title));
  const metaBits = [];
  if (item.filename && item.filename !== title) metaBits.push(item.filename);
  if (item.page_start != null) {
    metaBits.push(
      "Page " + item.page_start +
      (item.page_end && item.page_end !== item.page_start ? "–" + item.page_end : "")
    );
  }
  if (metaBits.length > 0) body.appendChild(makeEl("p", "inspector-meta", metaBits.join(" · ")));
  const quoteList = quotes || [];
  if (quoteList.length > 0) {
    body.appendChild(makeEl(
      "p", "inspector-label",
      quoteList.length === 1 ? "Verified quote" : "Verified quotes from this passage"
    ));
    quoteList.forEach((quote) =>
      body.appendChild(makeEl("blockquote", "inspector-quote", quote))
    );
  }
  body.appendChild(makeEl(
    "p", "inspector-label",
    quoteList.length > 0 ? "Passage it came from" : "Passage"
  ));
  const passage = makeEl("p", "inspector-passage");
  const highlighted = quoteList.length > 0 &&
    renderPassageWithHighlight(passage, item.passage || item.snippet || "", quoteList[0]);
  if (!highlighted) {
    clearChildren(passage);
    passage.appendChild(document.createTextNode(item.passage || item.snippet || ""));
  }
  body.appendChild(passage);
  if (highlighted) {
    /* Badge claims only what is on screen: an exact highlighted span. */
    body.insertBefore(
      makeEl("span", "inspector-badge", "Verbatim"), body.firstChild);
  }
  if (quoteList.length > 0 && !highlighted) {
    body.appendChild(makeEl(
      "p", "inspector-note",
      "The quote was verified against this passage; its exact span " +
      "could not be marked because the wording reflows across lines."
    ));
  }
  panel.classList.add("inspector-open");
  $("inspector-backdrop").hidden = false;
  $("inspector-heading").focus({ preventScroll: true });
}

function closeInspector() {
  $("inspector").classList.remove("inspector-open");
  $("inspector-backdrop").hidden = true;
  if (inspectorReturnFocus && inspectorReturnFocus.isConnected) {
    inspectorReturnFocus.focus({ preventScroll: true });
  }
  inspectorReturnFocus = null;
}

function resetInspector() {
  const body = $("inspector-body");
  clearChildren(body);
  body.appendChild(makeEl(
    "p", "inspector-empty",
    "Click a citation chip on an answer to check it here: the exact " +
    "document, page and quoted passage, highlighted."
  ));
  $("inspector").classList.remove("inspector-open");
  $("inspector-backdrop").hidden = true;
  inspectorReturnFocus = null;
}

/* Chips merge the citation with its evidence item: passage text is
 * sent once, on evidence, not duplicated per citation (#88/#90). */
function makeChip(turnId, item, label, quotes, evidenceByChunkId) {
  const chip = makeEl("button", "chip", label);
  chip.type = "button";
  chip.setAttribute("aria-label", "Inspect evidence " + label);
  chip.addEventListener("click", () => {
    const evidenceItem = evidenceByChunkId && evidenceByChunkId.get(item.chunk_id);
    const merged = evidenceItem && evidenceItem.passage
      ? Object.assign({}, item, { passage: evidenceItem.passage })
      : item;
    openInspector(merged, quotes || [], chip);
  });
  return chip;
}

function chipLabel(item, index) {
  const name = item.title || item.filename || "source";
  const pages = item.page_start != null
    ? "p. " + item.page_start + (item.page_end && item.page_end !== item.page_start ? "–" + item.page_end : "")
    : null;
  return "[" + (index + 1) + "] " + name + (pages ? ", " + pages : "");
}

function renderAnswerWithCitations(container, turnId, answerText, citationsByChunkId, evidenceIndexByChunkId, evidenceByChunkId) {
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
    const ownQuote = quoteBeforeMarker(answerText.slice(0, match.index));
    container.appendChild(makeChip(
      turnId, item, chipLabel(item, index),
      ownQuote ? [ownQuote] : extractQuotes(answerText, chunkId),
      evidenceByChunkId
    ));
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
function renderBroadSections(payload, turnId, byChunkId, evidenceIndex, evidenceByChunkId) {
  const broad = payload.broad;
  if (!broad || !broad.sections || broad.sections.length === 0) return null;
  const wrap = makeEl("div", "broad-sections");
  broad.sections.forEach((section) => {
    const block = makeEl("section", "broad-section broad-section-" + section.status);
    block.appendChild(makeEl("h4", "broad-section-heading", section.sub_question));
    const text = makeEl("p", "broad-section-text");
    renderAnswerWithCitations(text, turnId, section.text, byChunkId, evidenceIndex, evidenceByChunkId);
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
    const inspect = makeEl("button", "text-button evidence-inspect", "Inspect passage");
    inspect.type = "button";
    inspect.setAttribute(
      "aria-label",
      "Inspect passage from " + title +
        (item.page_start != null ? ", page " + item.page_start : "")
    );
    inspect.addEventListener("click", () => openInspector(item, [], inspect));
    card.appendChild(inspect);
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
  turn.scrollIntoView({
    behavior: window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
      ? "auto" : "smooth",
    block: "end",
  });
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
  if (askInFlight) {
    state.textContent = "A question is already searching — wait for it to finish.";
    return;
  }
  askInFlight = true;
  const generation = authGeneration;
  /* Previous turn's evidence must not sit beside a new answer. */
  resetInspector();
  const { turnId, body } = appendTurn(question);
  input.value = "";
  button.disabled = true;
  state.textContent = "Searching the stored evidence…";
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
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify(queryBody),
    });
    /* Issue #104: sign-out/expiry during the search cleared the
     * conversation; an answer (with private evidence) landing now
     * must not render into the signed-out screen. */
    if (generation !== authGeneration) return;
    if (!response.ok) {
      const error = new Error(await readErrorDetail(response));
      error.status = response.status;
      throw error;
    }
    const payload = await response.json();
    if (generation !== authGeneration) return;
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
      const evidenceByChunkId = new Map(evidence.map((item) => [item.chunk_id, item]));
      const broadSections = renderBroadSections(payload, turnId, byChunkId, evidenceIndex, evidenceByChunkId);
      if (broadSections) {
        answerBox.appendChild(broadSections);
      } else {
        const answerText = makeEl("p");
        renderAnswerWithCitations(answerText, turnId, payload.answer, byChunkId, evidenceIndex, evidenceByChunkId);
        answerBox.appendChild(answerText);
      }
      const chips = makeEl("div", "citation-chips");
      citations.forEach((item) =>
        chips.appendChild(makeChip(
          turnId, item,
          chipLabel(item, evidenceIndex.get(item.chunk_id) || 0),
          extractQuotes(payload.answer, item.chunk_id),
          evidenceByChunkId
        ))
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
        payload, turnId, new Map(), new Map(), new Map()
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
    if (generation !== authGeneration) return;
    if (err.status === 401 && handleSessionRejected()) return;
    clearChildren(body);
    body.appendChild(makeEl("div", "turn-error", "The question could not be answered: " + err.message));
    /* A scope rejection (unknown id / oversized selection) can mean
     * the selection went stale server-side; refreshing the library
     * prunes dead ids so the next question is not doomed to repeat
     * the same error. */
    if (err.status === 404 || err.status === 422) refreshDocuments();
  } finally {
    askInFlight = false;
    button.disabled = false;
    state.textContent = "";
    refreshStatus();
  }
}

/* ---------------- wiring ---------------- */

document.addEventListener("DOMContentLoaded", () => {
  syncThemeToggle();
  watchThemeChanges();
  $("theme-toggle").addEventListener("click", toggleTheme);
  $("upload-form").addEventListener("submit", handleUpload);
  $("ask-form").addEventListener("submit", handleAsk);
  $("file-input").addEventListener("change", showChosenFile);
  $("clear-conversation").addEventListener("click", () => {
    clearChildren($("conversation-thread"));
    $("conversation-empty").hidden = false;
    resetInspector();
  });
  $("inspector-close").addEventListener("click", closeInspector);
  $("inspector-backdrop").addEventListener("click", closeInspector);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && $("inspector").classList.contains("inspector-open")) {
      if (window.matchMedia("(max-width: 1180px)").matches) closeInspector();
      else resetInspector();
    }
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
  /* Landing receipt demo (#98): static, labelled synthetic example.
   * Toggling only reveals the pre-written inspector card; no data
   * is fetched and nothing is rendered from model/document text. */
  const receiptChip = $("receipt-chip");
  if (receiptChip && $("receipt-inspector")) {
    receiptChip.addEventListener("click", () => {
      const card = $("receipt-inspector");
      const open = card.hidden;
      card.hidden = !open;
      receiptChip.setAttribute("aria-expanded", String(open));
    });
  }
  $("export-button").addEventListener("click", exportWorkspace);
  $("sign-out-button").addEventListener("click", signOut);
  $("waking-retry").addEventListener("click", () => {
    /* Manual retry always acts, even while a check hangs: the new
     * check supersedes the in-flight one via the generation counter. */
    wakingAttempts = 0;
    refreshStatus({ waking: true });
    refreshDocuments();
  });
  refreshStatus({ waking: true });
  refreshWorkspace();
  refreshDocuments();
});
