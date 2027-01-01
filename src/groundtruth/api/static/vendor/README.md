# Vendored browser libraries (PDF Loves Me, issue #108)

Vendored into the repo so the tools have no CDN runtime dependency
and keep working under the same-origin Content-Security-Policy.

- `pdf-lib.min.js` — pdf-lib 1.17.1 (MIT, see `LICENSE-pdf-lib.txt`),
  from the `pdf-lib` npm package `dist/pdf-lib.min.js`.
- `pdf.min.mjs`, `pdf.worker.min.mjs` — PDF.js 4.10.38 (Apache-2.0,
  see `LICENSE-pdfjs.txt`), from the `pdfjs-dist` npm package
  `build/`. Loaded lazily, only for PDF-to-JPG rendering.
- `cmaps/`, `standard_fonts/` — PDF.js 4.10.38 character maps and
  standard-font data from the same package, fetched same-origin by
  PDF.js only when a rendered PDF needs them (non-embedded fonts).
  The optional WASM image decoders (JPEG 2000/JBIG2) are not
  vendored; such images may not render in PDF-to-JPG.

SHA-256 of the vendored bundles (pinned by test):
- `pdf-lib.min.js`: `0f9a5cad07941f0826586c94e089d89b918c46e5c17cf2d5a3c6f666e3bc694f`
- `pdf.min.mjs`: `27fc2a057a00f92a4334ad06e17dbd7259912954e9fb7f76400bcca5fd190a9c`
- `pdf.worker.min.mjs`: `1baa1844c89c80a5b2797c916e75ab29254be46d8e9cb53cb6364d7aad84be36`

To update: download the new npm package, replace the files, keep the
licence files, bump the versions above, and re-run the test suite
plus a browser check of Merge, Image to PDF, and PDF to JPG.
