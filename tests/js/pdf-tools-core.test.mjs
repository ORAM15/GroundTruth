// PDF Loves Me pure-logic tests (issue #108), run via pytest gate
// in tests/test_gt108_pdf_loves_me.py (node --test).
import { test } from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Core = require("../../src/groundtruth/api/static/pdf-tools-core.js");

test("parsePageRanges accepts ranges, singles, spaces, dedupes, sorts", () => {
  assert.deepEqual(Core.parsePageRanges("1-3,5", 10).pages, [1, 2, 3, 5]);
  assert.deepEqual(Core.parsePageRanges(" 8 - 10 , 2, 2-3 ", 10).pages, [2, 3, 8, 9, 10]);
  assert.deepEqual(Core.parsePageRanges("4", 4).pages, [4]);
});

test("parsePageRanges rejects nonsense in plain words", () => {
  for (const bad of ["", "abc", "3-1", "0", "1,,2", "1-", "-3", "1.5"]) {
    assert.ok(Core.parsePageRanges(bad, 10).error, bad);
  }
  assert.match(Core.parsePageRanges("9-11", 10).error, /has 10 pages/);
});

test("keptPages removes exactly the named pages", () => {
  assert.deepEqual(Core.keptPages(5, [2, 4]), [1, 3, 5]);
  assert.deepEqual(Core.keptPages(3, [1, 2, 3]), []);
});

test("moveItem reorders without mutating the original", () => {
  const list = ["a", "b", "c"];
  assert.deepEqual(Core.moveItem(list, 0, 2), ["b", "c", "a"]);
  assert.deepEqual(list, ["a", "b", "c"]);
  assert.deepEqual(Core.moveItem(list, 5, 0), ["a", "b", "c"]);
});

test("sanitizeFilename strips paths, controls, forces extension", () => {
  assert.equal(Core.sanitizeFilename("../../etc/passwd", "doc", ".pdf"), "etc passwd.pdf");
  assert.equal(Core.sanitizeFilename('a/b\\c:d*e?f"g<h>i|j.pdf', "doc", ".pdf"), "a b c d e f g h i j.pdf");
  assert.equal(Core.sanitizeFilename("", "merged", ".pdf"), "merged.pdf");
  assert.equal(Core.sanitizeFilename("report.PDF", "doc", ".zip"), "report.zip");
  assert.ok(Core.sanitizeFilename("x".repeat(200), "doc", ".pdf").length <= 84);
});

test("page number formats and anchors", () => {
  assert.equal(Core.formatPageNumber("n", 3, 9), "3");
  assert.equal(Core.formatPageNumber("page-n", 3, 9), "Page 3");
  assert.equal(Core.formatPageNumber("n-of-total", 3, 9), "3 / 9");
  const centre = Core.pageNumberAnchor("bottom-center", 600, 800, 20, 11, 36);
  assert.equal(centre.x, 290);
  assert.equal(centre.y, 36);
  const topRight = Core.pageNumberAnchor("top-right", 600, 800, 20, 11, 36);
  assert.equal(topRight.x, 544);
  assert.equal(topRight.y, 800 - 36 - 11);
});

test("watermark centres: single and tiled", () => {
  assert.deepEqual(Core.watermarkCentres(600, 800, false), [{ x: 300, y: 400 }]);
  const tiled = Core.watermarkCentres(600, 800, true);
  assert.equal(tiled.length, 12);
  assert.ok(tiled.every((c) => c.x > 0 && c.x < 600 && c.y > 0 && c.y < 800));
});

test("cropBox trims margins and refuses to erase the page", () => {
  assert.deepEqual(
    Core.cropBox(600, 800, { left: 10, right: 20, top: 30, bottom: 40 }),
    { x: 10, y: 40, width: 570, height: 730 }
  );
  assert.equal(Core.cropBox(100, 100, { left: 60, right: 60, top: 0, bottom: 0 }), null);
});

test("imagePageLayout contains and centres, honours orientation", () => {
  const portrait = Core.imagePageLayout(1000, 500, "a4", "auto", 0);
  assert.ok(portrait.pageWidth > portrait.pageHeight, "wide image -> landscape A4");
  assert.ok(portrait.width <= portrait.pageWidth && portrait.height <= portrait.pageHeight);
  const forced = Core.imagePageLayout(1000, 500, "a4", "portrait", 36);
  assert.ok(forced.pageWidth < forced.pageHeight);
  assert.ok(forced.width <= forced.pageWidth - 72 + 0.01);
  const fit = Core.imagePageLayout(640, 480, "fit", "auto", 0);
  assert.equal(fit.pageWidth, 640);
  assert.equal(fit.width, 640);
});

test("zipStore produces a readable store-only zip structure", () => {
  const enc = new TextEncoder();
  const zip = Core.zipStore([
    { name: "page-1.jpg", data: enc.encode("fake-jpeg-one") },
    { name: "page-2.jpg", data: enc.encode("fake-jpeg-two!") },
  ]);
  const view = new DataView(zip.buffer, zip.byteOffset, zip.byteLength);
  assert.equal(view.getUint32(0, true), 0x04034b50); // local header
  // End-of-central-directory is the last 22 bytes, count = 2.
  assert.equal(view.getUint32(zip.length - 22, true), 0x06054b50);
  assert.equal(view.getUint16(zip.length - 22 + 10, true), 2);
  const text = new TextDecoder().decode(zip);
  assert.ok(text.includes("page-1.jpg") && text.includes("fake-jpeg-two!"));
  // CRC of the well-known check string "123456789" is 0xCBF43926.
  assert.equal(Core.crc32(enc.encode("123456789")), 0xcbf43926);
});

test("sizeGuardError enforces per-file and total limits", () => {
  assert.equal(Core.sizeGuardError([1024, 2048]), null);
  assert.match(Core.sizeGuardError([51 * 1024 * 1024]), /over 50 MB/);
  assert.match(
    Core.sizeGuardError([40 * 1024 * 1024, 40 * 1024 * 1024, 40 * 1024 * 1024]),
    /over 100 MB/
  );
});

test("outputFilename keeps inner dots and suffix (review P1)", () => {
  assert.equal(Core.outputFilename("my.report.pdf", "-merged", ".pdf"), "my.report-merged.pdf");
  assert.equal(Core.outputFilename("a.b.c.pdf", "-page-2", ".jpg"), "a.b.c-page-2.jpg");
  assert.equal(Core.outputFilename("photo.final.jpg", "", ".pdf"), "photo.final.pdf");
  assert.notEqual(
    Core.outputFilename("my.report.pdf", "-page-1", ".jpg"),
    Core.outputFilename("my.report.pdf", "-page-2", ".jpg")
  );
  assert.equal(Core.outputFilename("CON.pdf", "-merged", ".pdf"), "CON-merged.pdf");
  assert.equal(Core.sanitizeFilename("CON", "doc", ".pdf"), "_CON.pdf");
  assert.ok(!Core.sanitizeFilename("evil\u202Efdp.pdf", "doc", ".pdf").includes("\u202E"));
});

test("visual transforms respect rotation and crop origin (review P2)", () => {
  const box = { x: 10, y: 20, width: 600, height: 800 };
  assert.deepEqual(Core.visualSize(box, 90), { width: 800, height: 600 });
  assert.deepEqual(Core.visualSize(box, 0), { width: 600, height: 800 });
  // Visual bottom-left corner maps to the displayed corner per rotation.
  assert.deepEqual(Core.visualToPdf(0, 0, box, 0), { x: 10, y: 20 });
  assert.deepEqual(Core.visualToPdf(0, 0, box, 90), { x: 610, y: 20 });
  assert.deepEqual(Core.visualToPdf(0, 0, box, 180), { x: 610, y: 820 });
  assert.deepEqual(Core.visualToPdf(0, 0, box, 270), { x: 10, y: 820 });
  // Crop trims visual sides and never widens the existing box.
  const cropped = Core.cropBoxVisual(box, 90, { left: 30, right: 0, top: 0, bottom: 0 });
  assert.deepEqual(cropped, { x: 10, y: 50, width: 600, height: 770 });
  const plain = Core.cropBoxVisual(box, 0, { left: 30, right: 10, top: 5, bottom: 15 });
  assert.deepEqual(plain, { x: 40, y: 35, width: 560, height: 780 });
  assert.equal(Core.cropBoxVisual(box, 0, { left: 400, right: 400, top: 0, bottom: 0 }), null);
});

test("clamp and fit-page cap (review P2)", () => {
  assert.equal(Core.clamp(-5, 0, 200, 10), 0);
  assert.equal(Core.clamp(9999, 0, 200, 10), 200);
  assert.equal(Core.clamp(NaN, 0, 200, 10), 10);
  const huge = Core.imagePageLayout(30000, 30000, "fit", "auto", 0);
  assert.ok(huge.pageWidth <= 14400 && huge.pageHeight <= 14400);
});
