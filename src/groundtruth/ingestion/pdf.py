from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from groundtruth.domain.models import Chunk, DocumentVersion, Section

# Size policy (issue #80, documented in README): uploads are capped by
# bytes at the API boundary and by page count here, before any text
# extraction runs, so a small-but-enormous PDF cannot turn one request
# into unbounded parsing work on the free tier.
MAX_PAGES = 2000

# OCR decision (issue #80): scanned/image-only PDFs get an honest
# "no extractable text" state; OCR is deliberately NOT built in. It is
# deferred until a real corpus needs it — adding an OCR engine (cost,
# accuracy, citation page fidelity) for a hypothetical corpus would
# weaken the receipts guarantee this product exists for.


class PdfIngestionError(ValueError):
    """A known-bad PDF the caller can report as an explicit state.

    ``state`` is the stable machine-readable ingestion state; the
    exception message is internal detail and must not be shown to
    users verbatim (the API maps states to plain-words reasons).
    """

    state = "malformed_pdf"


class EncryptedPdfError(PdfIngestionError):
    state = "encrypted_pdf"


class TooManyPagesError(PdfIngestionError):
    state = "too_many_pages"

    def __init__(self, page_count: int) -> None:
        super().__init__(f"PDF has {page_count} pages; limit is {MAX_PAGES}.")
        self.page_count = page_count
        self.limit = MAX_PAGES


@dataclass(frozen=True)
class ParsedBlock:
    text: str
    page: int | None = None
    kind: str = "text"
    heading_level: int | None = None


@dataclass(frozen=True)
class ParsedDocument:
    title: str
    source_uri: str
    blocks: tuple[ParsedBlock, ...]
    content_hash: str
    page_count: int = 0
    # Pages that yielded extractable text. ``page_count`` alone would
    # let a mostly-blank/scanned PDF masquerade as fully ingested;
    # the pair is the extraction proof surfaced in API + UI (#80).
    text_page_count: int = 0


class PdfLoader:
    """PDF adapter. Parser output is normalized into GroundTruth IR."""

    def load(self, path: str | Path) -> ParsedDocument:
        from pypdf import PdfReader

        source = Path(path)
        reader = PdfReader(str(source))
        return self._parse(reader, title=source.stem, source_uri=str(source))

    def load_bytes(
        self,
        data: bytes,
        *,
        filename: str = "document.pdf",
        source_uri: str | None = None,
    ) -> ParsedDocument:
        """Parse a PDF held in memory (e.g. an HTTP upload) with the same
        block extraction as :meth:`load`."""
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data))
        title = Path(filename).stem or "document"
        return self._parse(reader, title=title, source_uri=source_uri or filename)

    @staticmethod
    def _parse(reader, *, title: str, source_uri: str) -> ParsedDocument:
        if reader.is_encrypted:
            # An empty user password (owner-locked but readable) is
            # fine; anything else is an explicit encrypted state,
            # never a generic parse failure.
            try:
                unlocked = reader.decrypt("")
            except Exception as exc:
                raise EncryptedPdfError("PDF is password-protected.") from exc
            if not unlocked:
                raise EncryptedPdfError("PDF is password-protected.")
        page_count = len(reader.pages)
        if page_count > MAX_PAGES:
            raise TooManyPagesError(page_count)
        blocks: list[ParsedBlock] = []
        page_texts: list[str] = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            page_texts.append(text)
            if text:
                blocks.append(ParsedBlock(text=text, page=page_number))
        payload = "\n".join(page_texts)
        # A blank/whitespace filename stem would make the document
        # uncitable (citation verification names the title) and its
        # scope header blank; normalise once, at ingestion, so every
        # downstream surface sees the same readable title.
        # String(500) column: truncate here so a huge filename can
        # never turn ingestion into a generic 500 on Postgres (#80).
        title = (" ".join(title.split()) or "Untitled document")[:500]
        return ParsedDocument(
            title=title,
            source_uri=source_uri,
            blocks=tuple(blocks),
            content_hash=sha256(payload.encode("utf-8")).hexdigest(),
            page_count=page_count,
            text_page_count=sum(1 for text in page_texts if text),
        )


class StructureAwareChunker:
    """Conservative first-pass chunker preserving page and section lineage."""

    def __init__(self, max_chars: int = 1800, overlap_chars: int = 180) -> None:
        if max_chars <= overlap_chars or overlap_chars < 0:
            raise ValueError("max_chars must be greater than overlap_chars >= 0")
        self.max_chars = max_chars
        self.overlap_chars = overlap_chars

    def chunk(self, parsed: ParsedDocument, version_id: str) -> DocumentVersion:
        sections: list[Section] = []
        chunks: list[Chunk] = []
        current_section: Section | None = None
        section_counter = 0
        chunk_counter = 0

        for block in parsed.blocks:
            lines = [line.strip() for line in block.text.splitlines() if line.strip()]
            for line in lines:
                if self._looks_like_heading(line):
                    section_counter += 1
                    current_section = Section(
                        section_id=f"{version_id}:section:{section_counter}",
                        title=line,
                        level=1,
                        ordinal=section_counter,
                        structural_path=(line,),
                    )
                    sections.append(current_section)
                    continue
                for text in self._split(line):
                    chunk_counter += 1
                    chunks.append(
                        Chunk(
                            chunk_id=f"{version_id}:chunk:{chunk_counter}",
                            document_version_id=version_id,
                            text=text,
                            section_id=current_section.section_id if current_section else None,
                            ordinal=chunk_counter,
                            page_start=block.page,
                            page_end=block.page,
                            source_span={"type": "page_text", "page": block.page},
                            structural_path=current_section.structural_path if current_section else (),
                        )
                    )

        return DocumentVersion(
            version_id=version_id,
            document_id=version_id.split(":", 1)[0],
            version_label="initial",
            source_uri=parsed.source_uri,
            content_hash=parsed.content_hash,
            sections=tuple(sections),
            chunks=tuple(chunks),
        )

    def _split(self, text: str) -> Iterable[str]:
        if len(text) <= self.max_chars:
            yield text
            return
        start = 0
        while start < len(text):
            end = min(start + self.max_chars, len(text))
            piece = text[start:end].strip()
            if piece:
                yield piece
            if end == len(text):
                break
            start = end - self.overlap_chars

    @staticmethod
    def _looks_like_heading(line: str) -> bool:
        stripped = line.strip()
        if len(stripped) > 140 or len(stripped.split()) > 16:
            return False
        upper = stripped.upper()
        return (
            upper.startswith(("UNIT ", "CHAPTER ", "SECTION "))
            or stripped.endswith(":")
            or (stripped.isupper() and len(stripped.split()) <= 12)
        )
