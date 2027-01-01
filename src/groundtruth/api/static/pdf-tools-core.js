/* PDF Loves Me pure logic (issue #108): page-range parsing, filename
 * sanitising, page-order operations, crop/watermark/page-number
 * geometry, and a store-only ZIP writer for PDF-to-JPG results.
 * No DOM, no network, no file access — unit-tested in Node
 * (tests/js/pdf-tools-core.test.mjs) and loaded as a plain script in
 * the browser (window.GTPdfCore). */
(function (global) {
  "use strict";

  var MAX_FILE_BYTES = 50 * 1024 * 1024; // per file, in-browser guard
  var MAX_TOTAL_BYTES = 100 * 1024 * 1024;
  var MAX_PAGES = 2000;

  /* Parse "1-3,5, 8 - 10" into sorted unique 1-based page numbers.
   * Returns {pages:[...]} or {error:"plain words"}. */
  function parsePageRanges(text, pageCount) {
    if (typeof text !== "string" || !text.trim()) {
      return { error: "Type the pages you want, like 1-3,5." };
    }
    var pages = [];
    var seen = {};
    var parts = text.split(",");
    for (var i = 0; i < parts.length; i++) {
      var part = parts[i].trim();
      if (!part) return { error: "There is an empty entry in the page list." };
      var m = part.match(/^(\d+)\s*(?:-\s*(\d+))?$/);
      if (!m) return { error: "“" + part + "” is not a page or range like 2-4." };
      var start = parseInt(m[1], 10);
      var end = m[2] ? parseInt(m[2], 10) : start;
      if (start < 1 || end < start) {
        return { error: "Range “" + part + "” does not make sense — pages start at 1." };
      }
      if (pageCount && end > pageCount) {
        return { error: "This document has " + pageCount + " pages, so page " + end + " does not exist." };
      }
      for (var p = start; p <= end; p++) {
        if (!seen[p]) { seen[p] = true; pages.push(p); }
      }
    }
    pages.sort(function (a, b) { return a - b; });
    if (!pages.length) return { error: "No pages selected." };
    return { pages: pages };
  }

  /* Pages kept after removing `removePages` (1-based) from pageCount. */
  function keptPages(pageCount, removePages) {
    var drop = {};
    removePages.forEach(function (p) { drop[p] = true; });
    var kept = [];
    for (var p = 1; p <= pageCount; p++) if (!drop[p]) kept.push(p);
    return kept;
  }

  /* Move item at index from one position to another (new array). */
  function moveItem(list, from, to) {
    var out = list.slice();
    if (from < 0 || from >= out.length || to < 0 || to >= out.length) return out;
    var item = out.splice(from, 1)[0];
    out.splice(to, 0, item);
    return out;
  }

  /* Safe download filename: strip paths/control chars, cap length,
   * guarantee the wanted extension. */
  function cleanFilenameChars(name) {
    return String(name || "")
      // Path separators, Windows-illegal chars, C0/C1 controls, DEL,
      // and bidi override/isolate marks (filename spoofing).
      .replace(/[\\/:*?"<>|\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .replace(/^[\s.]+/, "")
      .replace(/[\s.]+$/, "");
  }

  function sanitizeFilename(name, fallback, extension) {
    var base = cleanFilenameChars(name);
    if (extension) {
      var dot = base.lastIndexOf(".");
      if (dot > 0) base = base.slice(0, dot);
      base = base.trim() || fallback;
      base = base.slice(0, 80).trim() || fallback;
      if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(base)) base = "_" + base;
      return base + extension;
    }
    return (base.slice(0, 80).trim() || fallback);
  }

  /* Output name from an original filename: strip ONLY its final
   * extension, keep inner dots ("my.report.pdf" + "-merged" ->
   * "my.report-merged.pdf"), append suffix, force extension. */
  function outputFilename(original, suffix, extension) {
    var stem = String(original || "").replace(/\.[^.\\/]+$/, "");
    var base = cleanFilenameChars(stem + (suffix || ""));
    base = base.slice(0, 90).trim() || "document" + (suffix || "");
    if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(base)) base = "_" + base;
    return base + extension;
  }

  function clamp(value, min, max, fallback) {
    var v = typeof value === "number" ? value : parseFloat(value);
    if (isNaN(v)) return fallback;
    return Math.max(min, Math.min(max, v));
  }

  function formatPageNumber(format, n, total) {
    if (format === "page-n") return "Page " + n;
    if (format === "n-of-total") return n + " / " + total;
    return String(n);
  }

  /* Anchor point for a page-number label. position: one of
   * top-left/top-center/top-right/bottom-left/bottom-center/
   * bottom-right. Returns {x,y} = left baseline of the text. */
  function pageNumberAnchor(position, pageW, pageH, textW, fontSize, margin) {
    var m = margin == null ? 36 : margin;
    var x = m;
    if (position.indexOf("center") >= 0) x = (pageW - textW) / 2;
    if (position.indexOf("right") >= 0) x = pageW - m - textW;
    var y = position.indexOf("top") === 0 ? pageH - m - fontSize : m;
    return { x: x, y: y };
  }

  /* Watermark label positions: one centred, or a tiled grid.
   * Returns [{x,y}] centres. */
  function watermarkCentres(pageW, pageH, tiled) {
    if (!tiled) return [{ x: pageW / 2, y: pageH / 2 }];
    var centres = [];
    var cols = 3, rows = 4;
    for (var r = 0; r < rows; r++) {
      for (var c = 0; c < cols; c++) {
        centres.push({ x: (pageW * (c + 0.5)) / cols, y: (pageH * (r + 0.5)) / rows });
      }
    }
    return centres;
  }

  /* Crop box after trimming margins (points) from each side.
   * Returns null when the margins would erase the page. */
  function cropBox(pageW, pageH, margins) {
    var left = Math.max(0, margins.left || 0);
    var right = Math.max(0, margins.right || 0);
    var top = Math.max(0, margins.top || 0);
    var bottom = Math.max(0, margins.bottom || 0);
    var w = pageW - left - right;
    var h = pageH - top - bottom;
    if (w < 36 || h < 36) return null;
    return { x: left, y: bottom, width: w, height: h };
  }

  /* Displayed (visual) page size for a crop box + /Rotate value.
   * Stamps and crop margins are specified in visual space so they
   * land where the reader sees them, even on rotated scans. */
  function visualSize(box, rotation) {
    var r = ((rotation % 360) + 360) % 360;
    return r === 90 || r === 270
      ? { width: box.height, height: box.width }
      : { width: box.width, height: box.height };
  }

  /* Map a visual point (origin bottom-left of the displayed page)
   * to PDF user-space coordinates inside the crop box. */
  function visualToPdf(vx, vy, box, rotation) {
    var r = ((rotation % 360) + 360) % 360;
    var x, y;
    if (r === 90) { x = box.width - vy; y = vx; }
    else if (r === 180) { x = box.width - vx; y = box.height - vy; }
    else if (r === 270) { x = vy; y = box.height - vx; }
    else { x = vx; y = vy; }
    return { x: box.x + x, y: box.y + y };
  }

  /* New crop box after trimming VISUAL margins from the current
   * crop box (never widening it, so previously hidden content
   * stays hidden). Null when margins would erase the page. */
  function cropBoxVisual(box, rotation, margins) {
    var visual = visualSize(box, rotation);
    var inner = cropBox(visual.width, visual.height, margins);
    if (!inner) return null;
    var r = ((rotation % 360) + 360) % 360;
    var left = Math.max(0, margins.left || 0);
    var right = Math.max(0, margins.right || 0);
    var top = Math.max(0, margins.top || 0);
    var bottom = Math.max(0, margins.bottom || 0);
    // Visual side -> PDF side insets, per rotation.
    var inset;
    if (r === 90) inset = { left: top, right: bottom, top: right, bottom: left };
    else if (r === 180) inset = { left: right, right: left, top: bottom, bottom: top };
    else if (r === 270) inset = { left: bottom, right: top, top: left, bottom: right };
    else inset = { left: left, right: right, top: top, bottom: bottom };
    return {
      x: box.x + inset.left,
      y: box.y + inset.bottom,
      width: box.width - inset.left - inset.right,
      height: box.height - inset.top - inset.bottom
    };
  }

  var PAGE_SIZES = {
    a4: { width: 595.28, height: 841.89 },
    letter: { width: 612, height: 792 },
    a5: { width: 419.53, height: 595.28 }
  };

  /* Page box + image placement for Image to PDF. size: a4/letter/a5/
   * fit (page = image size). orientation: portrait/landscape/auto.
   * margin in points. Image is contained, centred. */
  function imagePageLayout(imgW, imgH, size, orientation, margin) {
    var page;
    if (size === "fit" || !PAGE_SIZES[size]) {
      page = { width: imgW, height: imgH };
    } else {
      page = { width: PAGE_SIZES[size].width, height: PAGE_SIZES[size].height };
      var landscape = orientation === "landscape" ||
        (orientation === "auto" && imgW > imgH);
      if (landscape && page.width < page.height) {
        page = { width: page.height, height: page.width };
      }
      if (!landscape && orientation === "portrait" && page.width > page.height) {
        page = { width: page.height, height: page.width };
      }
    }
    // PDF pages max out at 14,400 pt per side; scale "fit" down.
    var cap = Math.min(1, 14400 / page.width, 14400 / page.height);
    if (cap < 1) { page = { width: page.width * cap, height: page.height * cap }; }
    var m = Math.max(0, margin || 0);
    var availW = Math.max(10, page.width - 2 * m);
    var availH = Math.max(10, page.height - 2 * m);
    var scale = Math.min(availW / imgW, availH / imgH);
    var w = imgW * scale, h = imgH * scale;
    return {
      pageWidth: page.width, pageHeight: page.height,
      x: (page.width - w) / 2, y: (page.height - h) / 2,
      width: w, height: h
    };
  }

  /* ---- store-only ZIP (JPGs are already compressed) ---- */
  var CRC_TABLE = null;
  function crc32(bytes) {
    if (!CRC_TABLE) {
      CRC_TABLE = [];
      for (var n = 0; n < 256; n++) {
        var c = n;
        for (var k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
        CRC_TABLE[n] = c >>> 0;
      }
    }
    var crc = 0xffffffff;
    for (var i = 0; i < bytes.length; i++) {
      crc = CRC_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8);
    }
    return (crc ^ 0xffffffff) >>> 0;
  }

  /* entries: [{name, data:Uint8Array}] -> Uint8Array zip bytes. */
  function zipStore(entries) {
    var encoder = new TextEncoder();
    var chunks = [];
    var central = [];
    var offset = 0;
    entries.forEach(function (entry) {
      var nameBytes = encoder.encode(entry.name);
      var crc = crc32(entry.data);
      var local = new DataView(new ArrayBuffer(30));
      local.setUint32(0, 0x04034b50, true);
      local.setUint16(4, 20, true);
      local.setUint16(6, 0x0800, true); // UTF-8 filenames
      local.setUint16(8, 0, true); // store
      local.setUint16(12, 0x21, true); // DOS date 1980-01-01 (valid minimum)
      local.setUint32(14, crc, true);
      local.setUint32(18, entry.data.length, true);
      local.setUint32(22, entry.data.length, true);
      local.setUint16(26, nameBytes.length, true);
      chunks.push(new Uint8Array(local.buffer), nameBytes, entry.data);

      var cen = new DataView(new ArrayBuffer(46));
      cen.setUint32(0, 0x02014b50, true);
      cen.setUint16(4, 20, true);
      cen.setUint16(6, 20, true);
      cen.setUint16(8, 0x0800, true);
      cen.setUint16(10, 0, true);
      cen.setUint16(14, 0x21, true); // DOS date 1980-01-01
      cen.setUint32(16, crc, true);
      cen.setUint32(20, entry.data.length, true);
      cen.setUint32(24, entry.data.length, true);
      cen.setUint16(28, nameBytes.length, true);
      cen.setUint32(42, offset, true);
      central.push(new Uint8Array(cen.buffer), nameBytes);
      offset += 30 + nameBytes.length + entry.data.length;
    });
    var centralSize = central.reduce(function (s, c) { return s + c.length; }, 0);
    var end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true);
    end.setUint16(8, entries.length, true);
    end.setUint16(10, entries.length, true);
    end.setUint32(12, centralSize, true);
    end.setUint32(16, offset, true);
    var all = chunks.concat(central, [new Uint8Array(end.buffer)]);
    var total = all.reduce(function (s, c) { return s + c.length; }, 0);
    var out = new Uint8Array(total);
    var pos = 0;
    all.forEach(function (c) { out.set(c, pos); pos += c.length; });
    return out;
  }

  /* Plain-words size guard message, or null when acceptable. */
  function sizeGuardError(fileSizes) {
    var total = 0;
    for (var i = 0; i < fileSizes.length; i++) {
      total += fileSizes[i];
      if (fileSizes[i] > MAX_FILE_BYTES) {
        return "One file is over 50 MB. These tools run in your browser, so very large files can freeze the tab — try a smaller file or split it first.";
      }
    }
    if (total > MAX_TOTAL_BYTES) {
      return "Together these files are over 100 MB. These tools run in your browser — add fewer files at a time.";
    }
    return null;
  }

  /* ---- slice 8b pure logic (issue #110) ---- */

  /* "#rrggbb" -> {r,g,b} in 0..1, or fallback grey. */
  function hexToRgb(hex) {
    var m = String(hex || "").match(/^#([0-9a-f]{6})$/i);
    if (!m) return { r: 0.2, g: 0.2, b: 0.2 };
    var n = parseInt(m[1], 16);
    return { r: ((n >> 16) & 255) / 255, g: ((n >> 8) & 255) / 255, b: (n & 255) / 255 };
  }

  /* Normalised mark (fractions of the displayed page, origin
   * top-left) from two drag corners, clamped to the page. Null
   * when the drag is too small to be a deliberate mark. */
  function normalizeMark(x1, y1, x2, y2) {
    var x = clamp(Math.min(x1, x2), 0, 1, 0);
    var y = clamp(Math.min(y1, y2), 0, 1, 0);
    var w = clamp(Math.max(x1, x2), 0, 1, 0) - x;
    var h = clamp(Math.max(y1, y2), 0, 1, 0) - y;
    if (w < 0.005 || h < 0.005) return null;
    return { x: x, y: y, w: w, h: h };
  }

  /* Normalised top-left point -> PDF user-space point, honouring
   * crop box and /Rotate (visual space, like the 8a stamps). */
  function normToPdf(nx, ny, box, rotation) {
    var visual = visualSize(box, rotation);
    return visualToPdf(nx * visual.width, (1 - ny) * visual.height, box, rotation);
  }

  /* Line diff (LCS) for Compare: returns [{type:"same"|"add"|"del",
   * text}] in document order. Bounded: falls back to a coarse
   * whole-block replace when a page is huge, so the tab cannot
   * hang on a pathological page. */
  function diffLines(before, after) {
    var a = before || [], b = after || [];
    if (a.length * b.length > 400000) {
      var out = [];
      a.forEach(function (t) { out.push({ type: "del", text: t }); });
      b.forEach(function (t) { out.push({ type: "add", text: t }); });
      return out;
    }
    var dp = [];
    for (var i = 0; i <= a.length; i++) dp.push(new Array(b.length + 1).fill(0));
    for (i = a.length - 1; i >= 0; i--) {
      for (var j = b.length - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1
          : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    var result = [];
    i = 0; j = 0;
    while (i < a.length && j < b.length) {
      if (a[i] === b[j]) { result.push({ type: "same", text: a[i] }); i++; j++; }
      else if (dp[i + 1][j] >= dp[i][j + 1]) { result.push({ type: "del", text: a[i] }); i++; }
      else { result.push({ type: "add", text: b[j] }); j++; }
    }
    while (i < a.length) { result.push({ type: "del", text: a[i] }); i++; }
    while (j < b.length) { result.push({ type: "add", text: b[j] }); j++; }
    return result;
  }

  /* Plain-text/Markdown compare report. pagesA/pagesB are arrays of
   * line arrays. Returns {report, added, removed, changedPages}. */
  function compareReport(nameA, nameB, pagesA, pagesB) {
    var lines = ["# Compare PDF report", "",
      "- First file: " + nameA, "- Second file: " + nameB,
      "- Pages: " + pagesA.length + " vs " + pagesB.length, ""];
    var added = 0, removed = 0, changedPages = 0;
    var total = Math.max(pagesA.length, pagesB.length);
    for (var p = 0; p < total; p++) {
      var diff = diffLines(pagesA[p] || [], pagesB[p] || []);
      var changes = diff.filter(function (d) { return d.type !== "same"; });
      if (!changes.length) {
        lines.push("## Page " + (p + 1) + " — no text changes", "");
        continue;
      }
      changedPages++;
      lines.push("## Page " + (p + 1) + " — changed", "");
      diff.forEach(function (d) {
        if (d.type === "add") { added++; lines.push("+ " + d.text); }
        else if (d.type === "del") { removed++; lines.push("- " + d.text); }
      });
      lines.push("");
    }
    lines.splice(5, 0, "- Lines added: " + added + ", lines removed: " + removed +
      ", pages changed: " + changedPages + " of " + total);
    return { report: lines.join("\n"), added: added, removed: removed,
      changedPages: changedPages };
  }

  /* Extracted pages: [{lines:[{text,size}]}] -> plain text. */
  function textFromPages(pages) {
    return pages.map(function (page, i) {
      var body = page.lines.map(function (l) { return l.text; }).join("\n");
      return "--- Page " + (i + 1) + " ---\n" + body;
    }).join("\n\n") + "\n";
  }

  /* Basic Markdown: lines set much larger than the page's typical
   * line become headings. Honestly a heuristic — layout, tables,
   * and columns are not reconstructed. */
  function markdownFromPages(pages) {
    var out = [];
    pages.forEach(function (page, i) {
      out.push("<!-- Page " + (i + 1) + " -->", "");
      var sizes = page.lines.map(function (l) { return l.size || 0; })
        .filter(function (s) { return s > 0; }).sort(function (a, b) { return a - b; });
      var typical = sizes.length ? sizes[Math.floor(sizes.length / 2)] : 0;
      page.lines.forEach(function (line) {
        var text = line.text.trim();
        if (!text) return;
        if (typical && line.size >= typical * 1.6 && text.length <= 120) {
          out.push("## " + text, "");
        } else if (typical && line.size >= typical * 1.3 && text.length <= 120) {
          out.push("### " + text, "");
        } else {
          out.push(text, "");
        }
      });
    });
    return out.join("\n");
  }

  /* Keywords field <-> list ("a, b" <-> ["a","b"]). */
  function parseKeywords(text) {
    return String(text || "").split(/[,;]/)
      .map(function (k) { return k.trim(); })
      .filter(function (k) { return k.length > 0; })
      .slice(0, 50);
  }

  /* Copy-pages sequence (1-based): mode "after" inserts a copy of
   * each selected page right after the original; "end" appends
   * copies of the selected pages at the end, in order. */
  function copyPageSequence(pageCount, selected, mode) {
    var chosen = {};
    selected.forEach(function (p) { chosen[p] = true; });
    var seq = [];
    for (var p = 1; p <= pageCount; p++) {
      seq.push(p);
      if (mode === "after" && chosen[p]) seq.push(p);
    }
    if (mode === "end") selected.forEach(function (p) { seq.push(p); });
    return seq;
  }

  /* Redaction plan: marksByPage {pageNumber: [marks]} -> sorted
   * affected page numbers (only pages with at least one mark get
   * rasterized; the rest keep their selectable text). */
  function redactedPages(marksByPage) {
    return Object.keys(marksByPage || {})
      .map(function (k) { return parseInt(k, 10); })
      .filter(function (p) { return p >= 1 && (marksByPage[p] || []).length > 0; })
      .sort(function (a, b) { return a - b; });
  }

  /* Slice 8c (issue #112) pure helpers for the server tools. */
  function validateNewPassword(password, confirm) {
    if (!password) return "Type a new password first.";
    if (password.length < 4) {
      return "Use a password of at least 4 characters — longer is much safer.";
    }
    if (password.length > 128) return "That password is too long (over 128 characters).";
    if (password !== confirm) return "The two passwords do not match. Type them again.";
    return null;
  }

  /* Honest before/after summary; never invents a saving. */
  function compressSummary(before, after) {
    if (!before || !after) return "";
    if (after >= before) {
      return "No saving this time — the rebuilt copy is not smaller than your original.";
    }
    var pct = Math.round(100 * (1 - after / before));
    return "About " + pct + "% smaller than the original.";
  }

  var api = {
    MAX_FILE_BYTES: MAX_FILE_BYTES,
    MAX_TOTAL_BYTES: MAX_TOTAL_BYTES,
    MAX_PAGES: MAX_PAGES,
    PAGE_SIZES: PAGE_SIZES,
    parsePageRanges: parsePageRanges,
    keptPages: keptPages,
    moveItem: moveItem,
    sanitizeFilename: sanitizeFilename,
    outputFilename: outputFilename,
    clamp: clamp,
    visualSize: visualSize,
    visualToPdf: visualToPdf,
    cropBoxVisual: cropBoxVisual,
    formatPageNumber: formatPageNumber,
    pageNumberAnchor: pageNumberAnchor,
    watermarkCentres: watermarkCentres,
    cropBox: cropBox,
    imagePageLayout: imagePageLayout,
    crc32: crc32,
    zipStore: zipStore,
    sizeGuardError: sizeGuardError,
    hexToRgb: hexToRgb,
    normalizeMark: normalizeMark,
    normToPdf: normToPdf,
    diffLines: diffLines,
    compareReport: compareReport,
    textFromPages: textFromPages,
    markdownFromPages: markdownFromPages,
    parseKeywords: parseKeywords,
    copyPageSequence: copyPageSequence,
    redactedPages: redactedPages,
    validateNewPassword: validateNewPassword,
    compressSummary: compressSummary
  };

  if (typeof module !== "undefined" && module.exports) module.exports = api;
  global.GTPdfCore = api;
})(typeof window !== "undefined" ? window : globalThis);
