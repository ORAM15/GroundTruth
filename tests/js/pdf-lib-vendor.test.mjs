// Vendored pdf-lib smoke tests (issue #108): the exact operations
// the browser tools perform, on synthetic PDFs generated here.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { PDFDocument, StandardFonts, degrees, rgb } = require(
  "../../src/groundtruth/api/static/vendor/pdf-lib.min.js"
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

test("merge copies pages from several PDFs in order", async () => {
  const a = await syntheticPdf(2, "Alpha");
  const b = await syntheticPdf(3, "Beta");
  const out = await PDFDocument.create();
  for (const bytes of [b, a]) { // reversed order on purpose
    const src = await PDFDocument.load(bytes);
    const copied = await out.copyPages(src, src.getPageIndices());
    copied.forEach((p) => out.addPage(p));
  }
  const merged = await PDFDocument.load(await out.save());
  assert.equal(merged.getPageCount(), 5);
});

test("extract/remove/organize via copyPages indices", async () => {
  const src = await PDFDocument.load(await syntheticPdf(5, "Doc"));
  const out = await PDFDocument.create();
  const copied = await out.copyPages(src, [4, 0, 2]); // organize order
  copied.forEach((p) => out.addPage(p));
  assert.equal((await PDFDocument.load(await out.save())).getPageCount(), 3);
});

test("rotate, crop, watermark, page numbers mutate and save", async () => {
  const doc = await PDFDocument.load(await syntheticPdf(2, "Doc"));
  const font = await doc.embedFont(StandardFonts.HelveticaBold);
  const [first, second] = doc.getPages();
  first.setRotation(degrees(90));
  second.setCropBox(30, 30, 535, 782);
  second.setMediaBox(30, 30, 535, 782);
  doc.getPages().forEach((page, i) => {
    page.drawText("DRAFT", { x: 150, y: 400, size: 48, font, opacity: 0.25, rotate: degrees(45), color: rgb(0.5, 0.5, 0.5) });
    page.drawText(String(i + 1), { x: 290, y: 36, size: 11, font });
  });
  const reloaded = await PDFDocument.load(await doc.save());
  assert.equal(reloaded.getPage(0).getRotation().angle, 90);
  assert.equal(Math.round(reloaded.getPage(1).getSize().width), 535);
});

test("image to PDF embeds a PNG", async () => {
  // 1x1 transparent PNG.
  const png = Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=",
    "base64"
  );
  const doc = await PDFDocument.create();
  const image = await doc.embedPng(png);
  const page = doc.addPage([595, 842]);
  page.drawImage(image, { x: 50, y: 50, width: 200, height: 200 });
  assert.equal((await PDFDocument.load(await doc.save())).getPageCount(), 1);
});

test("corrupt bytes are rejected, not silently accepted", async () => {
  await assert.rejects(() => PDFDocument.load(new Uint8Array([1, 2, 3, 4, 5])));
});
