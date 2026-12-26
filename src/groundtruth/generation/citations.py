"""Citation verification for generated answers (GT-3, rebuild slice 2
— issue #68).

A generated answer is only returned to the caller if its citations check
out against the evidence that was actually retrieved:

* at least one ``[chunk_id]`` marker must be present, and
* every marker must name a chunk in the retrieved evidence set.

Slice 2 adds the self-contained form on top of that gate: a rendered
citation must read ``Title, p.N: "short verbatim quote" [chunk_id]``,
and the title, page and quoted words must match the retrieved chunk
they name. A bare ``[chunk_id]`` marker, a wrong title or page, or a
quote that does not appear verbatim in the cited chunk all fail
verification, and the endpoint abstains instead of returning the
unverifiable text. This is what keeps "answer with citations" from
degenerating into "answer with citation-shaped decoration": citation
correctness is enforced in code, not trusted to the model.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import dataclass

_MARKER = re.compile(r"\[([^\[\]\n]+)\]")

# A self-contained citation: Title, p.N: "verbatim quote" [chunk_id].
# The title is non-greedy up to the ", p.N:" that introduces the quote;
# titles in this corpus do not themselves contain ", p.<digits>:".
_SELF_CONTAINED = re.compile(
    r"(?P<title>.+?),\s*p\.\s*(?P<page>\d+)\s*:\s*"
    r'(?:"(?P<quote>[^"]+)"|\u201c(?P<curly_quote>[^\u201d]+)\u201d)'
    r"\s*\[(?P<chunk>[^\[\]\n]+)\]"
)

# A bracketed segment shaped like a chunk id is never exempted as title
# or quote text: readers would see a citation that was never verified.
_CHUNK_ID_SHAPE = re.compile(r".*:chunk:\d+")
# Bidi controls / zero-width characters inside a citation can make the
# displayed title differ from the verified text; abstain instead.
_INVISIBLE = set("\u200b\u200c\u200d\ufeff\u202a\u202b\u202c\u202d\u202e"
                 "\u2066\u2067\u2068\u2069")

_WHITESPACE = re.compile(r"\s+")


def _normalise(text: str) -> str:
    """Collapse whitespace so a quote that reflows across lines still
    matches the chunk text it was copied from."""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def _quote_matches(quote: str, chunk_text: str) -> bool:
    """True when ``quote`` appears verbatim in ``chunk_text`` after
    whitespace normalisation. A quote must carry substance (issue
    #84): at least three words, or a digit-bearing code/value such as
    "amber-7421" — a single common word ("vault") appears in almost
    any chunk about the topic and proves nothing about the claim. A
    bare value quote must be the whole token, not a slice of a longer
    number/code ("441" quoted from "44170" misstates the value)."""
    normalised = _normalise(quote).strip("…")
    substantive = len(normalised.split()) >= 3 or any(
        char.isdigit() for char in normalised
    )
    if not substantive:
        return False
    haystack = _normalise(chunk_text)
    if len(normalised.split()) == 1 and any(c.isdigit() for c in normalised):
        return (
            re.search(
                r"(?<![A-Za-z0-9])" + re.escape(normalised) + r"(?![A-Za-z0-9])",
                haystack,
            )
            is not None
        )
    return normalised in haystack


# ---------------------------------------------------------------------------
# Uncited-entity gate (issue #84)
#
# Verifying citations alone leaves a smuggling channel: a draft can
# carry one perfectly verified citation and, beside it, an uncited
# invented claim ("The CEO is Alice and the password is hunter2.
# (notes, p.1: ... [id])"). Code cannot judge every paraphrase, but
# the highest-risk fabrications introduce checkable tokens — proper
# names, numbers, codes, URLs — that appear nowhere in the cited
# evidence or the user's question. Those fail verification and the
# draft is withheld, exactly like a forged citation. Ordinary
# paraphrase words are not policed: a synonym is not a fabrication.
# ---------------------------------------------------------------------------

_URL_OR_EMAIL = re.compile(
    r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+", re.IGNORECASE
)
_DIGIT_TOKEN = re.compile(r"[A-Za-z]*\d[A-Za-z0-9._%/-]*")
_CAPITALISED = re.compile(r"[A-Z][a-z]+(?:['-][A-Z]?[a-z]+)*")
# Words that legitimately open a sentence without naming an entity.
_SENTENCE_OPENERS = frozenset(
    [
        "the", "it", "this", "that", "these", "those", "there", "here",
        "according", "based", "in", "on", "for", "a", "an", "yes", "no",
        "he", "she", "they", "we", "you", "however", "overall", "together",
        "both", "each", "one", "two", "first", "second", "finally",
        "also", "not", "what", "when", "where", "who", "how",
        "and", "see", "source", "sources", "evidence", "grounded",
        "claim", "stored", "answer", "note", "per", "from", "with",
    ]
)
# A sentence-initial capital is a name claim only when a finite verb
# or a second capital follows ("Alice is ...", "Alice Smith ...");
# lead-ins like "Grounded answer citing ..." name no entity.
_FINITE_VERBS = frozenset(
    [
        "is", "are", "was", "were", "has", "have", "had", "leads",
        "earns", "costs", "lives", "works", "died", "owns", "runs",
        "holds", "keeps", "wrote", "built", "founded", "heads",
    ]
)


def _uncited_entities(
    answer: str,
    rendered_all: list[_RenderedCitation],
    evidence: Mapping[str, EvidenceChunk],
    question: str,
) -> list[str]:
    """Checkable tokens in the answer prose (citations stripped) that
    appear in neither the cited chunks nor the question."""
    prose_chars = list(answer)
    for item in rendered_all:
        # The rendered match's title group can swallow preceding prose
        # ("The CEO is Alice. (notes, p.1: ...)"), so strip only from
        # the actual complete-title occurrence, never the match start —
        # otherwise smuggled claims hide inside the citation span.
        _start, end = item.match_span
        start = item.title_span[0]
        chunk = evidence.get(item.citation.chunk_id)
        if chunk is not None and chunk.title:
            title_text = answer[item.title_span[0] : item.title_span[1]]
            variants = {
                chunk.title,
                chunk.title[0].upper() + chunk.title[1:],
                chunk.title[0].lower() + chunk.title[1:],
            }
            index = max((title_text.rfind(v) for v in variants), default=-1)
            if index >= 0:
                start = item.title_span[0] + index
        prose_chars[start:end] = " " * (end - start)
    prose = "".join(prose_chars)
    cited_ids = {item.citation.chunk_id for item in rendered_all}
    allowed = _normalise(
        " ".join(
            [question]
            + [
                f"{evidence[cid].title or ''} {evidence[cid].text}"
                for cid in cited_ids
                if cid in evidence
            ]
        )
    ).lower()

    def _known(token: str) -> bool:
        return _normalise(token).lower().strip(".,;:!?()\"'") in allowed

    offenders: list[str] = []
    for match in _URL_OR_EMAIL.finditer(prose):
        if not _known(match.group(0)):
            offenders.append(match.group(0))
    for match in _DIGIT_TOKEN.finditer(prose):
        token = match.group(0).strip(".,;:!?()\"'")
        if token and not _known(token):
            offenders.append(token)
    for match in _CAPITALISED.finditer(prose):
        token = match.group(0)
        if _known(token):
            continue
        before = prose[: match.start()].rstrip()
        sentence_initial = not before or before[-1] in ".!?\n("
        if sentence_initial:
            if token.lower() in _SENTENCE_OPENERS:
                continue
            following = prose[match.end() :].lstrip()
            next_word = re.match(r"[A-Za-z']+", following)
            if not (
                following[:1].isupper()
                or (next_word and next_word.group(0).lower() in _FINITE_VERBS)
            ):
                continue
        offenders.append(token)
    return sorted(set(offenders))


@dataclass(frozen=True)
class SelfContainedCitation:
    """One rendered self-contained citation parsed out of an answer."""

    title: str
    page: int
    quote: str
    chunk_id: str


@dataclass(frozen=True)
class EvidenceChunk:
    """One retrieved chunk, as verification needs to see it: the metadata
    a rendered citation claims (title, pages) and the full text the quote
    must appear in verbatim."""

    chunk_id: str
    title: str | None
    page_start: int | None
    page_end: int | None
    text: str


# What may legitimately stand immediately before a complete document
# title. This is deliberately a short list of shapes, not "any
# punctuation": a comma, colon or dash after a content word binds a
# fabricated prefix to the real title ("The Fabricated Handbook, notes,
# p.1: ..." is the original suffix flaw with one comma added), so those
# only count in the narrow forms below. A content word glued before the
# title ("Fabricated handbook notes, p.1: ...") never counts.
_SENTENCE_END = set(".!?\u3002\uff01\uff1f")
# Colon labels that introduce a citation unambiguously.
_CITATION_LABELS = ("source:", "sources:", "evidence:", "citation:", "citations:")
# Exact attribution phrases: no fake words sit between the phrase and
# the complete title, so title identity stays unambiguous.
_ATTRIBUTION = ("according to", "see also", "see")
# List/heading markers, only as the whole text before the title on its
# line ("- notes, p.1:", "### notes, p.1:", "1) notes, p.1:").
_LIST_MARKER = re.compile(r"(?:[-\u2022*\u2014\u2013>]|#{1,6}|\d+[.)])")
# Wrappers a model may put around an otherwise exact title (bold, quotes).
_TITLE_WRAPPERS = "*_`\"\'\u201d\u2019"


def _prefix_is_boundary(raw_prefix: str) -> bool:
    """True when the text immediately before a complete title is one of
    the legitimate citation boundaries (see the constants above)."""
    prefix = _normalise(raw_prefix)
    if not prefix:
        return True
    # A list/heading marker alone on the title's line.
    last_line = raw_prefix.rsplit("\n", 1)[-1].strip()
    if _LIST_MARKER.fullmatch(last_line):
        return True
    separated = raw_prefix[-1:].isspace()
    last = prefix[-1]
    if last in _SENTENCE_END and separated:
        return True
    if last == "(":
        return True
    if last in ")]" and separated:
        return True
    # Second citation in a list: "... [chunk], notes, p.2:".
    if separated and re.search(r"[)\]]\s*[,;]$", prefix):
        return True
    lowered = prefix.lower()
    if separated and lowered.endswith(_CITATION_LABELS):
        return True
    # Wrappers around the title ("Claim. **notes**, p.1:"): judge the
    # text before the opening wrapper, so "handbook **notes**" fails.
    if last in _TITLE_WRAPPERS:
        stripped = prefix.rstrip(_TITLE_WRAPPERS).rstrip()
        return not stripped or _prefix_is_boundary(stripped + " ")
    for phrase in _ATTRIBUTION:
        if lowered.endswith(phrase):
            before = prefix[: -len(phrase)].rstrip()
            if not before or before[-1] in _SENTENCE_END or before[-1] == "(":
                return True
    # "... [chunk] and notes" / ". And notes": a conjunction counts only
    # after a sentence end or a previous citation, so "Songs and notes"
    # and "Fabricated handbook, and notes" still fail.
    for conjunction in (" and", " or"):
        if lowered.endswith(conjunction):
            before = prefix[: -len(conjunction)].rstrip()
            if not before or before[-1] in _SENTENCE_END or before[-1] in ")]":
                return True
    return lowered in ("and", "or")


def _title_matches(
    cited_title: str, expected_title: str, context_prefix: str | None = None
) -> bool:
    """True when the complete ``expected_title`` stands on its own at the
    end of ``cited_title`` (the text before ``, p.N:``).

    A suffix match is not enough: for a chunk titled "notes", the cited
    text "Fabricated handbook notes" must fail, because it presents a
    false document title as verified. The title must be preceded by a
    legitimate boundary (see ``_prefix_is_boundary``): the start of the
    answer, a finished sentence, an opening parenthesis, a previous
    citation, an exact attribution phrase, or a list marker. The prompt
    teaches the stand-alone/parenthetical form; anything else abstains,
    because a false abstention is safer than a false receipt.
    ``context_prefix`` is the answer text before the title occurrence,
    when known, so a fake heading line above the citation cannot
    launder a glued prefix through a line break."""
    actual = _normalise(cited_title)
    expected = _normalise(expected_title)
    if not expected:
        return False
    # Sentence-start capitalisation of the first letter only; never
    # case-fold the whole title ("Notes" and "notes" may be two docs).
    variants = {expected, expected[0].upper() + expected[1:],
                expected[0].lower() + expected[1:]}
    # Forgive bold/quote wrappers around an exact title: "**notes**".
    candidates = [actual]
    unwrapped = actual.rstrip(_TITLE_WRAPPERS)
    if unwrapped != actual:
        candidates.append(unwrapped)
    for candidate in candidates:
        for variant in variants:
            if not candidate.endswith(variant):
                continue
            if context_prefix is not None:
                return _prefix_is_boundary(context_prefix)
            segment = candidate[: -len(variant)]
            return _prefix_is_boundary(segment)
    return False


@dataclass(frozen=True)
class _RenderedCitation:
    """A parsed citation plus where its title text and quote sit in the
    answer, so bracketed segments inside a real title ("Report
    [Final].pdf") or inside the verbatim quote are not mistaken for
    chunk markers."""

    citation: SelfContainedCitation
    title_span: tuple[int, int]
    quote_span: tuple[int, int]
    match_span: tuple[int, int]
    marker_span: tuple[int, int]


def _extract_rendered(answer: str) -> list[_RenderedCitation]:
    rendered: list[_RenderedCitation] = []
    for match in _SELF_CONTAINED.finditer(answer):
        quote_group = "quote" if match.group("quote") is not None else "curly_quote"
        rendered.append(
            _RenderedCitation(
                citation=SelfContainedCitation(
                    title=match.group("title").strip(),
                    page=int(match.group("page")),
                    quote=match.group(quote_group),
                    chunk_id=match.group("chunk").strip(),
                ),
                title_span=match.span("title"),
                quote_span=match.span(quote_group),
                match_span=match.span(),
                marker_span=match.span("chunk"),
            )
        )
    return rendered


def extract_self_contained_citations(answer: str) -> list[SelfContainedCitation]:
    """All self-contained citations in ``answer``, de-duplicated, in the
    order they first appear. ``title`` is the text immediately before
    ``, p.N:``; verification requires the complete document title to
    stand at its end behind a boundary (see ``_title_matches``)."""
    seen: list[SelfContainedCitation] = []
    for rendered in _extract_rendered(answer):
        if rendered.citation not in seen:
            seen.append(rendered.citation)
    return seen


def extract_citations(answer: str) -> list[str]:
    """All ``[...]`` citation markers in ``answer``, de-duplicated, in the
    order they first appear."""
    seen: list[str] = []
    for match in _MARKER.finditer(answer):
        marker = match.group(1).strip()
        if marker and marker not in seen:
            seen.append(marker)
    return seen


@dataclass(frozen=True)
class CitationVerification:
    ok: bool
    cited_ids: tuple[str, ...]
    invalid_ids: tuple[str, ...]
    reason: str


def verify_citations(answer: str, allowed_ids: Collection[str]) -> CitationVerification:
    """Check ``answer``'s citation markers against the retrieved chunk ids."""
    cited = extract_citations(answer)
    if not cited:
        return CitationVerification(
            ok=False,
            cited_ids=(),
            invalid_ids=(),
            reason="the generated answer contained no citations",
        )
    allowed = set(allowed_ids)
    invalid = tuple(marker for marker in cited if marker not in allowed)
    if invalid:
        return CitationVerification(
            ok=False,
            cited_ids=tuple(cited),
            invalid_ids=invalid,
            reason=(
                "the generated answer cited chunk(s) that were not in the "
                f"retrieved evidence: {', '.join(invalid)}"
            ),
        )
    return CitationVerification(
        ok=True,
        cited_ids=tuple(cited),
        invalid_ids=(),
        reason="every citation resolves to a retrieved evidence chunk",
    )


def verify_self_contained_citations(
    answer: str,
    evidence: Mapping[str, EvidenceChunk],
    question: str = "",
) -> CitationVerification:
    """Check ``answer``'s self-contained citations against the retrieved
    evidence (issue #68). The chunk-id gate runs first — no markers, or
    a marker naming a chunk that was never retrieved, fails. One narrow
    exemption: a ``[...]`` segment inside a rendered citation's own
    title text, when that bracketed text literally appears in the cited
    chunk's title ("Report [Final].pdf"), or inside its quote, when it
    appears in the chunk's text, is title/quote text, not a chunk
    marker. Brackets anywhere else are still markers and still fail if
    unknown, so the gate is not weakened. Then every rendered citation
    must be self-contained and must match the chunk it names: the
    complete title (when the chunk has one), the page (the chunk's
    first page, or any page in its page range), and a quote that
    appears verbatim in the chunk's text. A bare ``[chunk_id]`` marker
    with no self-contained citation is a failure, not a pass: the
    answer text itself must carry the receipts."""
    # Server-owned structure is never model-written (issue #84): a
    # draft carrying its own heading, coverage note, or mid-body
    # not-found line is forging the answer's frame. Trailing not-found
    # labels are peeled and validated by the caller before this runs,
    # so any such line still present here is forged. Invisible/bidi
    # characters anywhere in the draft likewise fail closed.
    if any(char in _INVISIBLE for char in answer):
        return CitationVerification(
            ok=False, cited_ids=(), invalid_ids=(),
            reason="the generated answer contained invisible or "
            "direction-control characters",
        )
    if re.search(r"［[^］]*:chunk:\d+[^］]*］", answer):
        return CitationVerification(
            ok=False, cited_ids=(), invalid_ids=(),
            reason="the generated answer contained a citation marker "
            "in non-ASCII brackets",
        )
    for line in answer.splitlines():
        stripped = line.strip()
        if (
            # A heading that IS a citation ("### notes, p.1: ...") is a
            # legitimate #68 boundary; any other heading is forged
            # section structure.
            (
                re.match(r"#{1,6}\s", stripped)
                and not re.search(r",\s*p\.\d+\s*:\s*[\"\u201c]", stripped)
            )
            or stripped.lower().startswith("what this does not cover")
            or re.match(r"not found in your documents\s*:", stripped, re.IGNORECASE)
        ):
            return CitationVerification(
                ok=False, cited_ids=(), invalid_ids=(),
                reason="the generated answer contained server-owned "
                "structure (heading, coverage note, or not-found line)",
            )
    rendered_all = _extract_rendered(answer)
    rendered: list[SelfContainedCitation] = []
    for item in rendered_all:
        if item.citation not in rendered:
            rendered.append(item.citation)

    def _is_title_or_quote_text(match: re.Match[str]) -> bool:
        segment = match.group(0)
        marker = match.group(1).strip()
        # Never exempt a segment shaped like a chunk id, or a nested
        # bracket: readers would see a citation that was never verified.
        if marker in evidence or _CHUNK_ID_SHAPE.fullmatch(marker):
            return False
        if answer[match.start() - 1 : match.start()] == "[" or answer[
            match.end() : match.end() + 1
        ] == "]":
            return False
        for item in rendered_all:
            chunk = evidence.get(item.citation.chunk_id)
            if chunk is None:
                continue
            # Only the exact title occurrence at the end of the title
            # text counts — a bracketed segment in earlier prose that
            # merely equals part of the title is still a marker.
            if chunk.title and segment in chunk.title:
                title_text = answer[item.title_span[0] : item.title_span[1]]
                index = title_text.rfind(chunk.title)
                if index >= 0:
                    start = item.title_span[0] + index
                    if start <= match.start() and match.end() <= start + len(chunk.title):
                        return True
            if segment in chunk.text and (
                item.quote_span[0] <= match.start()
                and match.end() <= item.quote_span[1]
            ):
                return True
        return False

    # Every [...] occurrence must be accounted for: the attached marker
    # of a rendered citation, exempt title/quote text, or a failure.
    # Extra, duplicate or unattached markers do not ride along.
    attached = {item.marker_span for item in rendered_all}
    cited: list[str] = []
    invalid: list[str] = []
    bare: list[str] = []
    for match in _MARKER.finditer(answer):
        marker = match.group(1).strip()
        if not marker:
            continue
        if match.span(1) in attached:
            target = cited if marker in evidence else invalid
        elif _is_title_or_quote_text(match):
            continue
        elif marker in evidence:
            target = bare
        else:
            target = invalid
        if marker not in target:
            target.append(marker)
    known_ids = tuple(cited + [m for m in bare if m not in cited])
    cited_ids = known_ids
    if not known_ids and not invalid:
        return CitationVerification(
            ok=False,
            cited_ids=(),
            invalid_ids=(),
            reason="the generated answer contained no citations",
        )
    if invalid:
        return CitationVerification(
            ok=False,
            cited_ids=cited_ids,
            invalid_ids=tuple(invalid),
            reason=(
                "the generated answer cited chunk(s) that were not in the "
                f"retrieved evidence: {', '.join(invalid)}"
            ),
        )
    if not rendered:
        return CitationVerification(
            ok=False,
            cited_ids=cited_ids,
            invalid_ids=(),
            reason=(
                "the generated answer contained no self-contained "
                'citations (Title, p.N: "quote" [chunk_id])'
            ),
        )
    if bare:
        return CitationVerification(
            ok=False,
            cited_ids=cited_ids,
            invalid_ids=tuple(bare),
            reason=(
                "citation(s) were not self-contained: "
                f"{', '.join(bare)}"
            ),
        )
    for item in rendered_all:
        citation = item.citation
        chunk = evidence[citation.chunk_id]
        if any(char in _INVISIBLE for char in answer[item.match_span[0] : item.match_span[1]]):
            return CitationVerification(
                ok=False,
                cited_ids=cited_ids,
                invalid_ids=(citation.chunk_id,),
                reason=(
                    f"citation to {citation.chunk_id} contained invisible "
                    "or direction-control characters"
                ),
            )
        if chunk.title is not None and re.search(r",\s*p\.\d+\s*:", chunk.title):
            # A title that itself looks like "Guide, p.1: ..." cannot be
            # parsed unambiguously; abstain rather than guess.
            return CitationVerification(
                ok=False,
                cited_ids=cited_ids,
                invalid_ids=(citation.chunk_id,),
                reason=(
                    f"citation to {citation.chunk_id} named a document "
                    f"title that cannot be cited unambiguously: {chunk.title!r}"
                ),
            )
        context_prefix = None
        if chunk.title:
            title_text = answer[item.title_span[0] : item.title_span[1]]
            variants = {
                chunk.title,
                chunk.title[0].upper() + chunk.title[1:],
                chunk.title[0].lower() + chunk.title[1:],
            }
            index = max((title_text.rfind(v) for v in variants), default=-1)
            if index >= 0:
                context_prefix = answer[: item.title_span[0] + index]
        if chunk.title is None and not _title_matches(
            citation.title, "Untitled document", None
        ):
            return CitationVerification(
                ok=False,
                cited_ids=cited_ids,
                invalid_ids=(citation.chunk_id,),
                reason=(
                    f"citation to {citation.chunk_id} invented a document "
                    f"title for an untitled chunk: {citation.title!r}"
                ),
            )
        if chunk.page_start is None:
            return CitationVerification(
                ok=False,
                cited_ids=cited_ids,
                invalid_ids=(citation.chunk_id,),
                reason=(
                    f"citation to {citation.chunk_id} named page "
                    f"p.{citation.page} for a chunk with no recorded page"
                ),
            )
        if chunk.title is not None and not _title_matches(
            citation.title, chunk.title, context_prefix
        ):
            return CitationVerification(
                ok=False,
                cited_ids=cited_ids,
                invalid_ids=(citation.chunk_id,),
                reason=(
                    f"citation to {citation.chunk_id} named the wrong "
                    f"document title: {citation.title!r} "
                    f"(expected {chunk.title!r})"
                ),
            )
        if chunk.page_start is not None:
            last_page = chunk.page_end if chunk.page_end is not None else chunk.page_start
            if not chunk.page_start <= citation.page <= last_page:
                return CitationVerification(
                    ok=False,
                    cited_ids=cited_ids,
                    invalid_ids=(citation.chunk_id,),
                    reason=(
                        f"citation to {citation.chunk_id} named the wrong "
                        f"page: p.{citation.page} "
                        f"(chunk spans p.{chunk.page_start}"
                        + (
                            f"–{chunk.page_end}"
                            if chunk.page_end is not None
                            and chunk.page_end != chunk.page_start
                            else ""
                        )
                        + ")"
                    ),
                )
        if not _quote_matches(citation.quote, chunk.text):
            return CitationVerification(
                ok=False,
                cited_ids=cited_ids,
                invalid_ids=(citation.chunk_id,),
                reason=(
                    f"citation to {citation.chunk_id} quoted words that "
                    "do not appear verbatim in the cited chunk: "
                    f"{citation.quote!r}"
                ),
            )
    offenders = _uncited_entities(answer, rendered_all, evidence, question)
    if offenders:
        return CitationVerification(
            ok=False,
            cited_ids=cited_ids,
            invalid_ids=tuple(
                dict.fromkeys(citation.chunk_id for citation in rendered)
            ),
            reason=(
                "the generated answer named entities or values that appear "
                "in neither the cited evidence nor the question: "
                + ", ".join(offenders)
            ),
        )
    return CitationVerification(
        ok=True,
        cited_ids=tuple(dict.fromkeys(citation.chunk_id for citation in rendered)),
        invalid_ids=(),
        reason=(
            "every self-contained citation resolves to a retrieved chunk "
            "with a matching title, page and verbatim quote"
        ),
    )
