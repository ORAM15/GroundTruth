# PDF Loves Me — final parity audit (issue #116, slice 8e)

Clean-room audit against the publicly observable everyday-PDF-tool
catalogue recorded in the plan (merge, split, compress, convert,
edit, sign, OCR, AI, workflow — about 33 named tools). GroundTruth
implements these in its own design and words with open libraries;
no third-party code, text, branding, or design was copied, and no
other service's limits were bypassed. "Client" = runs in the
visitor's browser, file never uploads. "Server" = uploads to
GroundTruth, processed in memory, not stored or logged. "Text
upload" = the file stays in the browser; only extracted/pasted text
is sent (AI tools also send it on to Google Gemini).

| Catalogue tool | GroundTruth tool | Where | Fidelity / limits |
|---|---|---|---|
| Merge PDF | Merge PDF | Client | Bookmarks/form fields/metadata not carried over |
| Split PDF | Split / Extract pages | Client | Page ranges; same carry-over limit |
| Compress PDF | Compress PDF | Server | Light/balanced/strong; image downscale trade-off stated; no target size promised |
| Office to PDF | Office to PDF | Server | Basic fidelity (see below) |
| Word to PDF | Word to PDF | Server | Basic fidelity: headings/paragraphs/lists/tables/images; exact layout/fonts/design not kept; .docm/.doc refused |
| PowerPoint to PDF | PowerPoint to PDF | Server | Basic fidelity: slide title/text/tables/images; design/animations not kept |
| Excel to PDF | Excel to PDF | Server | Basic fidelity: sheets as tables; formulas show last calculated values, charts not kept |
| PDF to Word | PDF to Word | Server | Basic fidelity rebuild from text layer; columns/images/exact layout not kept |
| PDF to Word (OCR) | PDF to Word (OCR) | Client OCR + text upload | OCR best-effort (English/Hindi, 30 pages/run); basic fidelity |
| PDF to PowerPoint | PDF to PowerPoint | Server | One slide per page, title + bullets; design/images not kept |
| PDF to Excel | PDF to Excel | Server | One sheet per page, table-like rows split; basic fidelity |
| PDF to Excel (OCR) | PDF to Excel (OCR) | Client OCR + text upload | OCR best-effort; basic fidelity |
| OCR PDF | OCR PDF | Client | English/Hindi, 30 pages/run, ~7 MB first download; searchable PDF + text; names/numbers can be misread |
| PDF to JPG | PDF to JPG | Client | 200 pages/run; ZIP for many pages |
| Image to PDF | Image to PDF | Client | JPG/PNG, page size/orientation/margins |
| Add page numbers | Add page numbers | Client | Position/format/start; built-in font |
| Add watermark | Add watermark | Client | Text only, opacity/angle/tiled; built-in font |
| Rotate PDF | Rotate PDF | Client | All or named pages, 90/180/270 |
| Unlock PDF | Unlock PDF | Server | Only the typed password is tried; no guessing/cracking |
| Protect PDF | Protect PDF | Server | AES-256; print/copy flags are reader-honoured, not a lock |
| Remove PDF pages | Remove pages | Client | — |
| Reorder PDF pages | Organize pages | Client | Visual reorder/drop; first 200 shown for reordering |
| Organize PDF pages | Organize pages | Client | As above |
| PDF to PDF/A | PDF to PDF/A-style | Server | **Not certified PDF/A**: encryption/active content removed, metadata tidied; font embedding/colour profiles not validated |
| Repair PDF | Repair PDF | Server | Recovers readable pages; annotations/fields/attachments may not survive |
| Web to PDF | Web to PDF | Server | Public pages only, basic text layout; no design/images/JS/login pages; private-network addresses blocked |
| Edit PDF | Edit PDF | Client | Adds flattened text/image/shapes/highlight/drawing on top; existing text is not rewritten |
| Sign PDF | Sign PDF | Client | Visual e-signature image (draw/type/upload); **not a cryptographic digital signature**; no signature requests to other people |
| Scan to PDF | Scan to PDF | Client | Device camera or images; no perspective correction |
| Redact PDF | Redact PDF | Client | Marked pages flattened to images with solid boxes — covered text removed; flattened pages lose selectable text/links |
| Copy PDF | Copy PDF pages | Client | Duplicate named pages after original or at end |
| Compare PDF | Compare PDF | Client | Text-layer line diff page by page; layout/picture changes not detected |
| PDF Forms | Fill PDF forms | Client | AcroForm text/checkbox/radio/dropdown/option list, optional flatten; XFA not supported |
| Crop PDF | Crop PDF | Client | Trims visible page box; not redaction |
| Workflow | Workflow + "Use in another tool" | Client + labelled server steps | Queue 2–4 steps (merge/rotate/numbers/watermark/compress/repair/PDF/A-style/unlock/protect) with per-step status, stop-on-error; any PDF result can also feed a chosen next tool directly |
| AI Summarizer | AI Summarizer | Text upload → Gemini | Page-referenced structured summary, refs validated; 60 pages/60k chars cap stated; AI can misread — verify |
| Translate | Translate PDF | Text upload → Gemini | 12 languages, page-by-page; machine translation, numbers checked with warning; translated PDF for Latin/Devanagari scripts, .txt/.md always |
| PDF extract | PDF to text / Markdown | Client | Text layer only; scanned pages need OCR |
| PDF to Markdown | PDF to text / Markdown | Client | Basic size-based heading guess; tables/columns not reconstructed |

GroundTruth also ships PDF metadata view/edit and HTML to PDF,
which sit outside the catalogue above.

## Honest gaps (not claimed anywhere in the UI)

- **Certified PDF/A: no.** PDF/A-style only, labelled as such.
- **Exact Office layout: no.** No LibreOffice on the free tier;
  conversions are basic fidelity and say so on every card/result.
- **Cryptographic digital signature: no.** Signing stamps a
  signature picture; it does not prove identity or detect changes.
- **Signature requests to other people: no.** No sending, tracking,
  or countersigning flow.
- **Password cracking: no, by design.** Unlock tries only the
  password the user types.
- **OCR beyond English/Hindi: no.** Other languages are not offered
  rather than offered badly.
- **AI on scanned PDFs directly: no.** Run OCR first; the AI tools
  read a text layer or pasted text, capped at 60 pages/60,000
  characters on a shared free Gemini quota.
- **Very large files:** in-browser tools cap at 50 MB/file and
  2,000 pages; server tools at 25 MB. Premium-style gigabyte files
  are out of scope on the free tier.

## Privacy summary

Client tools never upload. Server tools process in memory, store
nothing, and log counts only (tool, sizes, pages, latency — never
filenames, passwords, URLs, or document text). AI tools send only
extracted/pasted text to GroundTruth and Google Gemini, not stored
or logged by GroundTruth (Google's own terms apply to Gemini
processing); the UI warns against personal/sensitive documents.
