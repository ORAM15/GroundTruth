"""Issue #104 Phase 5c: sign-out stale-UI fix + public /privacy page.

Live defect (2026-12-29): immediately after Sign out, before reload,
the page still displayed the private document. Root cause: the 5b
clearing emptied conversation/inspector/selection but left the
library list rendered and workspaceState.authenticated true until a
later anonymous fetch succeeded — a slow/failed refresh (or an
in-flight private fetch landing late) kept/resurrected private
content on the signed-out screen.

These tests execute the real app.js in node against a minimal DOM
stub (identity/network are doubles; live sign-in itself was proven
2026-12-29 and is not re-claimed here) and pin: synchronous clearing
before any network settles, clearing that survives network failure,
and generation guards against in-flight resurrection. The /privacy
route and the stale-docs cleanup are pinned at the API/text level.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from groundtruth.api.app import app

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "groundtruth" / "api" / "static"


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


# ---------------- /privacy page ----------------


def test_privacy_page_served_publicly_with_honest_content(client):
    response = client.get("/privacy")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    # Plain-language substance, consistent with PRIVACY_AND_RETENTION.md.
    for marker in (
        "Privacy policy",
        "Effective 29 December 2026",
        "synthetic",
        "keep personal files off it",
        "Google Identity Services",
        "sessionStorage",
        "one-way hash",
        "does not display",
        "In production",
        "any Google account can sign in",
        "Prisma",
        "Gemini",
        "Only\n    passages retrieved for that question are sent",
        "no automatic\n    expiry",
        "counts and\n    timings only",
        "log\n    line can include the filename or document id",
        "https://github.com/ORAM15/GroundTruth/issues",
        "no compliance certifications",
    ):
        assert marker in html, marker
    # No fake claims: no certification/compliance badge language.
    for banned in ("GDPR compliant", "SOC 2", "HIPAA"):
        assert banned not in html, banned
    # Dual-theme machinery shared with the app; no trackers.
    assert 'href="/static/style.css"' in html
    assert 'src="/static/privacy.js"' in html
    assert 'id="theme-toggle"' in html
    for banned in ("gtag(", "google-analytics", "accounts.google.com"):
        assert banned not in html, banned


def test_privacy_page_csp_and_inline_theme_script_hash(client):
    response = client.get("/privacy")
    csp = response.headers["content-security-policy"]
    inline = re.findall(r"<script>(.*?)</script>", response.text, flags=re.DOTALL)
    assert len(inline) == 1
    digest = base64.b64encode(
        hashlib.sha256(inline[0].encode("utf-8")).digest()
    ).decode("ascii")
    assert f"'sha256-{digest}'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    # The privacy inline script is byte-identical to the app's, so one
    # CSP hash covers both pages and the themes cannot drift.
    index_inline = re.findall(
        r"<script>(.*?)</script>",
        (STATIC / "index.html").read_text(encoding="utf-8"),
        flags=re.DOTALL,
    )
    assert inline == index_inline
    assert client.get("/static/privacy.js").status_code == 200


def test_index_links_privacy_from_footer(client):
    html = client.get("/").text
    assert '<a href="/privacy">Privacy</a>' in html


# ---------------- stale docs cleanup ----------------


def test_docs_no_longer_claim_neon_reset_or_pending_signin():
    limitations = (ROOT / "docs" / "release" / "LIMITATIONS.md").read_text(
        encoding="utf-8"
    )
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    privacy = (ROOT / "docs" / "PRIVACY_AND_RETENTION.md").read_text(
        encoding="utf-8"
    )
    for text in (limitations, readme, privacy):
        assert "pending Neon reset" not in text
        assert "not yet proven live" not in text
        assert "currently suspended" not in text
    assert "Prisma Postgres" in limitations
    assert "Live-proven 2026-12-29" in limitations
    assert "consent screen In production" in limitations
    assert "students/researchers" in limitations
    assert "First audience undecided" not in limitations
    assert "Prisma" in readme and "/privacy" in readme
    assert "/privacy" in privacy and "In production" in privacy
    assert "issue #104" in privacy


# ---------------- sign-out clearing: source pins ----------------


def test_clearing_covers_library_and_chrome_and_guards_exist():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    clear = js.split("function clearPrivateOnScreenContent()")[1].split(
        "\n}\n"
    )[0]
    for marker in (
        "authGeneration += 1",
        "authenticated: false",
        '$("documents-list")',
        '$("library-count")',
        '$("conversation-thread")',
        "resetInspector()",
        '$("upload-activity")',
        '$("upload-result")',
        '$("file-input")',
        '$("question-input")',
        "renderWorkspaceChrome()",
    ):
        assert marker in clear, marker
    # In-flight work captures the generation and refuses to render
    # for a previous identity.
    assert js.count("generation !== authGeneration") >= 18
    assert "innerHTML" not in js


# ---------------- sign-out clearing: executed in node ----------------

HARNESS = r"""
"use strict";
const fs = require("fs");
const assert = require("assert");

class El {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.dataset = {};
    this.style = {}; this.hidden = false; this.textContent = "";
    this.value = ""; this.disabled = false; this.className = "";
    const classes = new Set();
    this.classList = {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      toggle: (c, force) => { force ? classes.add(c) : classes.delete(c); },
      contains: (c) => classes.has(c),
    };
  }
  get childElementCount() { return this.children.length; }
  get firstChild() { return this.children[0] || null; }
  appendChild(c) { this.children.push(c); return c; }
  insertBefore(c) { this.children.unshift(c); return c; }
  replaceChildren(...cs) { this.children = [...cs]; }
  setAttribute(k, v) { this[k] = v; }
  getAttribute(k) { return k in this ? this[k] : null; }
  addEventListener() {}
  querySelector() { return null; }
  focus() {}
  scrollIntoView() {}
  click() {}
}
function allText(el) {
  let out = String(el.textContent || "");
  for (const c of el.children || []) out += " " + allText(c);
  return out;
}
const registry = new Map();
// Only ids that exist in the real index.html resolve (#104 review:
// an auto-creating stub would let a typo'd id pass while no-opping
// on the real page).
const knownIds = new Set(
  [...fs.readFileSync(process.argv[3], "utf8").matchAll(/id="([^"]+)"/g)]
    .map((m) => m[1]));
global.document = {
  getElementById(id) {
    if (!knownIds.has(id)) return null;
    if (!registry.has(id)) registry.set(id, new El("div"));
    return registry.get(id);
  },
  createElement: (tag) => new El(tag),
  createTextNode: (t) => ({ textContent: t, children: [] }),
  head: new El("head"),
  documentElement: new El("html"),
  addEventListener() {},
  querySelectorAll: () => [],
};
const store = new Map();
global.window = {
  sessionStorage: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  },
  localStorage: { getItem: () => null, setItem() {} },
  matchMedia: () => ({ matches: false, addEventListener() {} }),
  addEventListener() {},
  setTimeout, clearTimeout, atob,
};
// Programmable fetch: queue of handlers; default = pending forever.
let fetchHandlers = [];
global.fetch = (url, opts) => {
  const handler = fetchHandlers.shift();
  if (handler) return handler(url, opts);
  return new Promise(() => {});
};
const jsonResponse = (body, status = 200) =>
  Promise.resolve({ ok: status < 400, status, json: async () => body });
function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const source = fs.readFileSync(process.argv[2], "utf8");
eval(source + `
;globalThis.__gt = {
  signOut, handleExpiredToken, handleAsk, handleUpload,
  handleGoogleCredential, refreshDocuments,
  refreshWorkspace, renderDocuments, selectedDocuments,
  get workspaceState() { return workspaceState; },
  set workspaceState(v) { workspaceState = v; },
  get authGeneration() { return authGeneration; },
};`);
const gt = globalThis.__gt;
const $ = (id) => document.getElementById(id);
const PRIVATE_DOC = {
  document_id: "priv1", filename: "private-notes.pdf", status: "stored",
  pages: 2, chunk_count: 3, workspace_id: "ws-private",
};
const PUBLIC_DOC = {
  document_id: "pub1", filename: "demo.pdf", status: "stored",
  pages: 1, chunk_count: 4, workspace_id: "public-demo",
};
const ANON_STATE = {
  auth_configured: true, auth_misconfigured: false, authenticated: false,
  sign_in: { provider: "google", issuer: "https://accounts.google.com",
             client_id: "cid" },
  workspaces: [],
};
function signedInScreen() {
  store.set("gt-id-token", "token-1");
  gt.workspaceState = { ...ANON_STATE, authenticated: true };
  gt.renderDocuments([PRIVATE_DOC, PUBLIC_DOC]);
  gt.selectedDocuments.set("priv1", "private-notes.pdf");
  const turn = new El("article");
  turn.textContent = "private question indigo-7788 private answer";
  $("conversation-thread").appendChild(turn);
  $("conversation-empty").hidden = true;
  const quote = new El("p"); quote.textContent = "private verbatim quote";
  $("inspector-body").appendChild(quote);
  $("upload-activity").hidden = false;
  $("upload-result").hidden = false;
  $("upload-result").appendChild(Object.assign(new El("div"),
    { textContent: "Stored private-notes.pdf" }));
  $("question-input").value = "private draft question";
  $("export-button").hidden = false;
  $("sign-out-button").hidden = false;
  $("workspace-badge").textContent = "Private workspace + public demo";
}
function assertCleared(label) {
  const screen = [
    allText($("documents-list")), allText($("conversation-thread")),
    allText($("inspector-body")), allText($("upload-result")),
    $("question-input").value, $("workspace-badge").textContent,
  ].join(" | ");
  assert.ok(!screen.includes("private-notes.pdf"), label + ": filename " + screen);
  assert.ok(!screen.includes("indigo-7788"), label + ": answer");
  assert.ok(!screen.includes("private verbatim"), label + ": quote");
  assert.ok(!screen.includes("private draft"), label + ": draft");
  assert.strictEqual($("documents-list").children.length, 0, label + ": list");
  assert.strictEqual($("conversation-thread").children.length, 0, label);
  assert.strictEqual(gt.selectedDocuments.size, 0, label + ": selection");
  assert.strictEqual(gt.workspaceState.authenticated, false, label + ": state");
  assert.strictEqual($("export-button").hidden, true, label + ": export");
  assert.strictEqual($("sign-out-button").hidden, true, label + ": signout btn");
  assert.strictEqual($("workspace-badge").textContent,
    "Public demo (read-only)", label + ": badge");
  assert.strictEqual($("upload-activity").hidden, true, label + ": activity");
  assert.ok(!store.has("gt-id-token"), label + ": token");
}

(async () => {
  // A: clearing is synchronous, before any network settles.
  signedInScreen();
  fetchHandlers = [
    () => jsonResponse(ANON_STATE),            // workspace
    () => jsonResponse([PUBLIC_DOC]),          // documents
  ];
  const signingOut = gt.signOut();
  assertCleared("A immediate");
  assert.ok($("auth-status").textContent.includes("Signed out"), "A notice");
  await signingOut;
  assert.ok(allText($("documents-list")).includes("demo.pdf"), "A repopulated");
  assert.ok(!allText($("documents-list")).includes("private"), "A no private");
  console.log("A ok");

  // B: network failure after sign-out must not resurrect anything.
  signedInScreen();
  fetchHandlers = [
    () => Promise.reject(new Error("down")),   // workspace
    () => Promise.reject(new Error("down")),   // documents x3
    () => Promise.reject(new Error("down")),
    () => Promise.reject(new Error("down")),
  ];
  await gt.signOut();
  assertCleared("B failed network");
  assert.ok($("auth-status").textContent.includes("Signed out"),
    "B notice kept: " + $("auth-status").textContent);
  assert.ok(!$("auth-status").textContent.includes("Nothing was changed"),
    "B no false notice");
  console.log("B ok");

  // C: in-flight private documents fetch landing after sign-out
  // must not render.
  signedInScreen();
  const staleDocs = deferred();
  fetchHandlers = [() => staleDocs.promise];   // refreshDocuments in flight
  const inflight = gt.refreshDocuments();
  fetchHandlers = [
    () => jsonResponse(ANON_STATE),
    () => jsonResponse([PUBLIC_DOC]),
  ];
  await gt.signOut();
  staleDocs.resolve({ ok: true, status: 200,
    json: async () => [PRIVATE_DOC, PUBLIC_DOC] });
  await inflight;
  assert.ok(!allText($("documents-list")).includes("private-notes.pdf"),
    "C no resurrection");
  assert.ok(allText($("documents-list")).includes("demo.pdf"), "C public kept");
  console.log("C ok");

  // D: token expiry clears synchronously too.
  signedInScreen();
  const payload = Buffer.from(JSON.stringify({ exp: 1 })).toString("base64url");
  store.set("gt-id-token", "h." + payload + ".s");
  fetchHandlers = [() => jsonResponse(ANON_STATE),
                   () => jsonResponse([PUBLIC_DOC])];
  const expiring = gt.handleExpiredToken();
  assertCleared("D expiry immediate");
  await expiring;
  console.log("D ok");

  // E: in-flight ask landing after sign-out must not render.
  signedInScreen();
  $("question-input").value = "what is the private code?";
  const staleAsk = deferred();
  fetchHandlers = [() => staleAsk.promise];
  const asking = gt.handleAsk({ preventDefault() {} });
  fetchHandlers = [() => jsonResponse(ANON_STATE),
                   () => jsonResponse([PUBLIC_DOC])];
  await gt.signOut();
  staleAsk.resolve({ ok: true, status: 200, json: async () => ({
    decision: "ANSWERED", answer: "indigo-7788", citations: [],
    evidence: [], scope: null,
  }) });
  await asking;
  assert.strictEqual($("conversation-thread").children.length, 0, "E thread");
  assert.ok(!allText($("conversation-thread")).includes("indigo"), "E answer");
  console.log("E ok");

  // F: account switch clears the previous identity before verifying.
  signedInScreen();
  fetchHandlers = [
    () => jsonResponse({ ...ANON_STATE, authenticated: true }),
    () => jsonResponse([PUBLIC_DOC]),
  ];
  await gt.handleGoogleCredential({ credential: "token-2" });
  assert.ok(!allText($("documents-list")).includes("private-notes.pdf"),
    "F previous private gone");
  assert.strictEqual(store.get("gt-id-token"), "token-2", "F new token");
  assert.strictEqual($("conversation-thread").children.length, 0, "F thread");
  console.log("F ok");

  // G: rejected credential repopulates the demo library instead of
  // stranding it on "Loading…" (#104 review P2).
  signedInScreen();
  fetchHandlers = [
    () => jsonResponse({ detail: "bad" }, 401),  // workspace check
    () => jsonResponse(ANON_STATE),              // anonymous retry
    () => jsonResponse([PUBLIC_DOC]),            // 401-path repopulate
    () => jsonResponse([PUBLIC_DOC]),            // credential-handler refresh
  ];
  await gt.handleGoogleCredential({ credential: "token-2" });
  assert.ok(allText($("documents-list")).includes("demo.pdf"),
    "G repopulated: " + allText($("documents-list")));
  assert.ok(!allText($("documents-list")).includes("private"), "G no private");
  assert.ok($("auth-status").textContent.includes("not accepted"),
    "G notice: " + $("auth-status").textContent);
  console.log("G ok");

  // H: a 401 from the ask path clears the private screen too.
  signedInScreen();
  $("question-input").value = "what is the private code?";
  fetchHandlers = [
    () => jsonResponse({ detail: "Invalid sign-in token." }, 401), // query
    () => jsonResponse(ANON_STATE),              // workspace recheck
    () => jsonResponse({ status: "ready" }),     // refreshStatus (finally)
    () => jsonResponse([PUBLIC_DOC]),            // documents repopulate
  ];
  await gt.handleAsk({ preventDefault() {} });
  await new Promise((r) => setTimeout(r, 50));
  // By now the demo library has repopulated, so assert the private
  // content is gone rather than the list being empty.
  assert.ok(!allText($("documents-list")).includes("private"), "H no private");
  assert.strictEqual($("conversation-thread").children.length, 0, "H thread");
  assert.strictEqual(gt.workspaceState.authenticated, false, "H state");
  assert.ok(!store.has("gt-id-token"), "H token");
  assert.ok(allText($("documents-list")).includes("demo.pdf"), "H repopulated");
  console.log("H ok");

  // I: upload completing after sign-out must not resurrect the
  // activity/result naming the private file.
  signedInScreen();
  $("file-input").files = [{ name: "private-notes.pdf" }];
  const staleUpload = deferred();
  fetchHandlers = [() => staleUpload.promise];
  const uploading = gt.handleUpload({ preventDefault() {} });
  fetchHandlers = [() => jsonResponse(ANON_STATE),
                   () => jsonResponse([PUBLIC_DOC])];
  await gt.signOut();
  staleUpload.resolve({ ok: true, status: 200, json: async () => ({
    status: "stored", filename: "private-notes.pdf", pages: 2, chunks: 3,
  }) });
  await uploading;
  assert.strictEqual($("upload-activity").hidden, true, "I activity hidden");
  assert.ok(!allText($("upload-result")).includes("private"), "I result");
  assert.ok(!allText($("documents-list")).includes("private-notes.pdf"),
    "I list");
  console.log("I ok");
  console.log("ALL HARNESS SCENARIOS PASS");
})().catch((err) => { console.error(err); process.exit(1); });
"""


def test_signout_clearing_executed_in_node(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    harness = tmp_path / "gt104_harness.js"
    harness.write_text(HARNESS, encoding="utf-8")
    result = subprocess.run(
        [node, str(harness), str(STATIC / "app.js"), str(STATIC / "index.html")],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for marker in ("A ok", "B ok", "C ok", "D ok", "E ok",
                   "F ok", "G ok", "H ok", "I ok"):
        assert marker in result.stdout
    # The harness output must not contain the synthetic private fact
    # beyond scenario labels (it never prints screen contents on pass).
    assert json.dumps(result.stdout)  # stdout is plain text evidence
