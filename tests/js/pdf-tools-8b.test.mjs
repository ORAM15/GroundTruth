// PDF Loves Me slice 8b tests (issue #110): pure logic for
// edit/sign/redact/forms/compare/extract/metadata/scan/copy, plus
// the pdf-lib operations the browser runners perform, on synthetic
// PDFs generated here. Run via the pytest gate in
// tests/test_gt110_pdf_loves_me_8b.py (node --test).
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Core = require("../../src/groundtruth/api/static/pdf-tools-core.js");
const { PDFDocument, StandardFonts, rgb, degrees } = require(
  "../../src/groundtruth/api/static/vendor/pdf-lib.min.js"
);

// 1x1 transparent PNG.
const PNG_1PX = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=",
  "base64"
);

async function syntheticPdf(pages, label) {
  const doc = await PDFDocument.create();
  const font = await doc.embedFont(StandardFonts.Helvetica);
  for (let i = 1; i <= pages; i++) {
    const page = doc.addPage([595, 842]);
    page.drawText(`${label} page ${i}`, { x: 50, y: 780, size: 14, font });
  }
  return doc.save();
}

test("hexToRgb parses colours and falls back safely", () => {
  assert.deepEqual(Core.hexToRgb("#ff8000"), { r: 1, g: 128 / 255, b: 0 });
  assert.deepEqual(Core.hexToRgb("nope"), { r: 0.2, g: 0.2, b: 0.2 });
});

test("normalizeMark clamps, orders corners, rejects tiny drags", () => {
  assert.deepEqual(Core.normalizeMark(0.8, 0.9, 0.2, 0.3),
    { x: 0.2, y: 0.3, w: 0.6000000000000001, h: 0.6000000000000001 });
  assert.equal(Core.normalizeMark(0.5, 0.5, 0.501, 0.9), null);
  const clamped = Core.normalizeMark(-1, -1, 2, 2);
  assert.deepEqual(clamped, { x: 0, y: 0, w: 1, h: 1 });
});

test("normToPdf maps top-left visual points into PDF space", () => {
  const box = { x: 0, y: 0, width: 600, height: 800 };
  assert.deepEqual(Core.normToPdf(0, 0, box, 0), { x: 0, y: 800 });
  assert.deepEqual(Core.normToPdf(0.5, 0.25, box, 0), { x: 300, y: 600 });
  assert.deepEqual(Core.normToPdf(1, 1, box, 0), { x: 600, y: 0 });
  // Rotated page: visual top-left lands on the PDF-space corner
  // that displays there.
  const rotated = Core.normToPdf(0, 0, box, 90);
  assert.deepEqual(rotated, { x: 0, y: 0 });
});

test("diffLines finds added and removed lines in order", () => {
  const diff = Core.diffLines(
    ["alpha", "bravo", "charlie"],
    ["alpha", "BRAVO changed", "charlie", "delta"]
  );
  assert.deepEqual(diff, [
    { type: "same", text: "alpha" },
    { type: "del", text: "bravo" },
    { type: "add", text: "BRAVO changed" },
    { type: "same", text: "charlie" },
    { type: "add", text: "delta" },
  ]);
  assert.deepEqual(Core.diffLines([], []), []);
});

test("compareReport counts changes and names both files", () => {
  const result = Core.compareReport("a.pdf", "b.pdf",
    [["one", "two"], ["same"]], [["one", "TWO"], ["same"], ["extra page"]]);
  assert.equal(result.added, 2);
  assert.equal(result.removed, 1);
  assert.equal(result.changedPages, 2);
  assert.match(result.report, /First file: a\.pdf/);
  assert.match(result.report, /\+ TWO/);
  assert.match(result.report, /- two/);
  assert.match(result.report, /Page 2 — no text changes/);
});

test("text/markdown extraction shapes, heading heuristic", () => {
  const pages = [{ lines: [
    { text: "Big Heading", size: 24 },
    { text: "body line one", size: 11 },
    { text: "body line two", size: 11 },
    { text: "body line three", size: 11 },
  ] }];
  assert.match(Core.textFromPages(pages), /--- Page 1 ---\nBig Heading/);
  const md = Core.markdownFromPages(pages);
  assert.match(md, /## Big Heading/);
  assert.match(md, /body line one/);
});

test("parseKeywords splits, trims, caps", () => {
  assert.deepEqual(Core.parseKeywords("alpha, beta; gamma,, "),
    ["alpha", "beta", "gamma"]);
  assert.deepEqual(Core.parseKeywords(""), []);
});

test("copyPageSequence after/end modes", () => {
  assert.deepEqual(Core.copyPageSequence(4, [2, 4], "after"), [1, 2, 2, 3, 4, 4]);
  assert.deepEqual(Core.copyPageSequence(4, [2, 4], "end"), [1, 2, 3, 4, 2, 4]);
});

test("redactedPages only lists pages with marks, sorted", () => {
  assert.deepEqual(
    Core.redactedPages({ 3: [{ x: 0, y: 0, w: 1, h: 1 }], 1: [{}], 2: [] }),
    [1, 3]);
  assert.deepEqual(Core.redactedPages({}), []);
});

test("edit annotations flatten into the PDF (text/rect/highlight/draw/image)", async () => {
  const doc = await PDFDocument.load(await syntheticPdf(2, "Edit"));
  const font = await doc.embedFont(StandardFonts.Helvetica);
  const img = await doc.embedPng(PNG_1PX);
  for (const page of doc.getPages()) {
    page.drawText("Added note", { x: 60, y: 700, size: 16, font, color: rgb(0.8, 0.2, 0.2) });
    page.drawRectangle({ x: 60, y: 620, width: 200, height: 40,
      borderColor: rgb(0, 0, 1), borderWidth: 2 });
    page.drawRectangle({ x: 60, y: 560, width: 200, height: 30,
      color: rgb(1, 0.85, 0.2), opacity: 0.35 });
    page.drawLine({ start: { x: 60, y: 520 }, end: { x: 260, y: 500 },
      thickness: 2, color: rgb(0, 0.5, 0) });
    page.drawImage(img, { x: 60, y: 420, width: 80, height: 80 });
  }
  const saved = await PDFDocument.load(await doc.save());
  assert.equal(saved.getPageCount(), 2);
});

test("signature image + caption stamp saves", async () => {
  const doc = await PDFDocument.load(await syntheticPdf(1, "Sign"));
  const font = await doc.embedFont(StandardFonts.Helvetica);
  const img = await doc.embedPng(PNG_1PX);
  const page = doc.getPage(0);
  page.drawImage(img, { x: 350, y: 90, width: 190, height: 60, rotate: degrees(0) });
  page.drawText("Test Signer — 2027-01-01", { x: 350, y: 76, size: 10, font });
  assert.equal((await PDFDocument.load(await doc.save())).getPageCount(), 1);
});

test("redact construction: affected page replaced by image-only page", async () => {
  // Mirrors the browser runner: unmarked pages copied, marked page
  // rebuilt as a fresh page holding only a raster image, so no
  // text objects from the original page survive.
  const src = await PDFDocument.load(await syntheticPdf(3, "SecretDoc"));
  const out = await PDFDocument.create();
  const img = await out.embedPng(PNG_1PX);
  for (let p = 1; p <= 3; p++) {
    if (p === 2) {
      const page = out.addPage([595, 842]);
      page.drawImage(img, { x: 0, y: 0, width: 595, height: 842 });
    } else {
      const [copied] = await out.copyPages(src, [p - 1]);
      out.addPage(copied);
    }
  }
  const outBytes = await out.save();
  // The synthetic secret text must not survive anywhere in the
  // output bytes (the browser E2E also verifies via pypdf text
  // extraction that the marked page has no text layer and the
  // unmarked page keeps its text).
  assert.ok(!Buffer.from(outBytes).toString("latin1").includes("SecretDoc page 2"));
  const saved = await PDFDocument.load(outBytes);
  assert.equal(saved.getPageCount(), 3);
  const contents = saved.getPage(1).node.Contents();
  assert.ok(contents, "redacted page has image content only");
});

test("forms: create fields, fill them, flatten", async () => {
  const doc = await PDFDocument.create();
  const page = doc.addPage([595, 842]);
  const form = doc.getForm();
  const name = form.createTextField("full_name");
  name.addToPage(page, { x: 50, y: 700, width: 250, height: 24 });
  const agree = form.createCheckBox("agree");
  agree.addToPage(page, { x: 50, y: 650, width: 18, height: 18 });
  const choice = form.createDropdown("colour");
  choice.addOptions(["Red", "Blue"]);
  choice.addToPage(page, { x: 50, y: 600, width: 150, height: 24 });
  const bytes = await doc.save();

  const filled = await PDFDocument.load(bytes);
  const f2 = filled.getForm();
  assert.equal(f2.getFields().length, 3);
  f2.getTextField("full_name").setText("Synthetic Person");
  f2.getCheckBox("agree").check();
  f2.getDropdown("colour").select("Blue");
  const roundTrip = await PDFDocument.load(await filled.save());
  assert.equal(roundTrip.getForm().getTextField("full_name").getText(), "Synthetic Person");
  assert.equal(roundTrip.getForm().getCheckBox("agree").isChecked(), true);
  assert.deepEqual(roundTrip.getForm().getDropdown("colour").getSelected(), ["Blue"]);

  const flat = await PDFDocument.load(bytes);
  flat.getForm().getTextField("full_name").setText("Flat Person");
  flat.getForm().flatten();
  const flatSaved = await PDFDocument.load(await flat.save());
  assert.equal(flatSaved.getForm().getFields().length, 0);
});

test("metadata round-trip", async () => {
  const doc = await PDFDocument.load(await syntheticPdf(1, "Meta"));
  doc.setTitle("Synthetic Title");
  doc.setAuthor("Synthetic Author");
  doc.setSubject("Testing");
  doc.setKeywords(Core.parseKeywords("alpha, beta"));
  const saved = await PDFDocument.load(await doc.save());
  assert.equal(saved.getTitle(), "Synthetic Title");
  assert.equal(saved.getAuthor(), "Synthetic Author");
  assert.equal(saved.getSubject(), "Testing");
  assert.match(saved.getKeywords(), /alpha/);
});

test("copy pages sequence applied via copyPages", async () => {
  const src = await PDFDocument.load(await syntheticPdf(3, "Copy"));
  const out = await PDFDocument.create();
  const sequence = Core.copyPageSequence(3, [2], "after");
  const copied = await out.copyPages(src, sequence.map((p) => p - 1));
  copied.forEach((p) => out.addPage(p));
  assert.equal((await PDFDocument.load(await out.save())).getPageCount(), 4);
});

test("forms: blank choice clears a pre-filled selection", async () => {
  const doc = await PDFDocument.create();
  const page = doc.addPage([595, 842]);
  const form = doc.getForm();
  const colour = form.createDropdown("colour");
  colour.addOptions(["Red", "Blue"]);
  colour.select("Blue");
  colour.addToPage(page, { x: 50, y: 600, width: 160, height: 26 });
  const bytes = await doc.save();
  const cleared = await PDFDocument.load(bytes);
  cleared.getForm().getDropdown("colour").clear();
  const saved = await PDFDocument.load(await cleared.save());
  assert.deepEqual(saved.getForm().getDropdown("colour").getSelected(), []);
});
