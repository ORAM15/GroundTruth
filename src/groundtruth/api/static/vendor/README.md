# Vendored browser libraries (PDF Loves Me, issues #108/#114)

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

- `tesseract/tesseract.min.js`, `tesseract/worker.min.js` —
  Tesseract.js 7.0.0 (Apache-2.0, see
  `tesseract/LICENSE-tesseract-js.txt`), loaded lazily on first OCR
  run. `tesseract/tesseract-core-{,simd-,relaxedsimd-}lstm.wasm.js`
  — tesseract.js-core 7.0.0 (Apache-2.0, see
  `tesseract/LICENSE-tesseract-core.txt`), the version
  Tesseract.js 7.0.0 depends on; corePath is the directory and
  the loader picks plain/SIMD/relaxed-SIMD for the device,
  LSTM-only (oem=1) either way. WASM compilation needs the
  'wasm-unsafe-eval' CSP allowance scoped to /pdf-loves-me and
  these assets.
- `tesseract-lang/eng.traineddata.gz` (2.9 MB) and
  `hin.traineddata.gz` (1.4 MB) — @tesseract.js-data 1.0.0
  best_int language data (MIT), fetched same-origin on first OCR
  run for the chosen language; cacheMethod 'none' (no IndexedDB
  copy kept).
- `fontkit.umd.min.js` — @pdf-lib/fontkit 1.1.1 (MIT), loaded
  lazily only when OCR text contains Devanagari, to embed the
  searchable-layer font. `fonts/NotoSansDevanagari-*.ttf` — Noto
  Sans Devanagari 2.002 (SIL OFL 1.1, see `fonts/LICENSE-OFL.txt`),
  also used server-side by Office-to-PDF rendering.

SHA-256 of the slice-8d vendored bundles (pinned by test):
- `tesseract/tesseract.min.js`: `000c27d9cd0def655f77b36c72a389c0ab13793aa31cb4d7aab56d09c0afbc7e`
- `tesseract/worker.min.js`: `576b7df7e3393e137e51849357c9adb53fe7ac1bb69bfa06cf3d61520f182c6d`
- `tesseract/tesseract-core-simd-lstm.wasm.js`: `c58b46a4c796c0b8afccf77591d5b875b6896b45d402bbce8caa6f5362447b38`
- `tesseract/tesseract-core-lstm.wasm.js`: `eef5f8b2f8e20e150680b20adaec4a60babafee3adbe8a94583c81fee46e8680`
- `tesseract/tesseract-core-relaxedsimd-lstm.wasm.js`: `861a536cf9ef8e63cb644d57bab39c388f37f7d6b6f60024b741c5f6b39a59b3`
- `fontkit.umd.min.js`: `d8df561b9fba98e24f2e5130e40948809281bbbc55a20c412359f1a0a5eb35a6`
- `tesseract-lang/eng.traineddata.gz`: `45b4cb346724ac1774f1c36f42f182b887bcdb28ebe63e6fff90ac41f3fcff91`
- `tesseract-lang/hin.traineddata.gz`: `f3b6a0d320df38d886178cdd727b90dbf9df3db053adb32bd9cf73f0463cda07`
