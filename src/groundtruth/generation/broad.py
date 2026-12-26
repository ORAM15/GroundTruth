"""Broad questions as labelled sub-questions (issue #71).

A topic-scoped broad question — "what does this say about Zorath?",
"tell me everything about deployment" — used to go through one flat
retrieval + generation pass and come back as a single summary that
could silently sample only part of the corpus. The fix decomposes it
deterministically in code, the same way issue #69 splits compound
questions: one labelled sub-question per document in scope ("What
does <title> say about <topic>?"), each with its own retrieval, dense
gate, generation and citation verification. A document with no
supporting evidence gets a server-written not-found section — the
model is never asked to summarise a document that does not cover the
topic — and the answer ends with an explicit "what this does not
cover" note built from what actually happened per document.

Detection is deliberately conservative, like the topic-less guidance
in ``guidance.py``: only clear overview shapes route here. A specific
question ("What is the Zorath calibration key?") keeps the normal
single-answer path, and a topic-less question ("what do the documents
say about?") keeps guidance. When in doubt, the normal path wins: a
missed broad question is answered as before, but a misrouted specific
question would be decomposed into sections the user did not ask for.

Cost is bounded in code: at most ``MAX_BROAD_DOCUMENTS`` sections,
each sharing the requested ``top_k``. That bounds a broad question to
at most 6 embedding calls and 6 generation calls on the free tier,
and documents past the cap are named in the coverage note as not
sectioned instead of being silently skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from groundtruth.generation.declines import redact_internals

MAX_BROAD_DOCUMENTS = 6
MAX_TOPIC_WORDS = 10
_MAX_TOPIC_CHARS = 120

# Overview shapes with a captured topic. The subject of "what does X
# say about ..." is deliberately not captured: decomposition is per
# document in scope, so "this", "the documents" and a named document
# all section the same way, and scope (#70) decides which documents
# those are. A named document outside the selection is never pulled
# in by the wording.
_PATTERNS = (
    # "What does this say about Zorath?" / "What do the documents
    # mention about retrieval?"
    re.compile(
        r"^what (?:does|do) (.+?) (?:say|cover|mention|contain) about (.+)$",
        re.IGNORECASE,
    ),
    # "What is said/written/mentioned about Zorath?"
    re.compile(
        r"^what is (?:said|written|mentioned) about (.+)$", re.IGNORECASE
    ),
    # "Tell me about Zorath" / "Tell me everything about deployment" /
    # "Give me an overview of Zorath"
    re.compile(
        r"^(?:tell me|give me) (?:everything |all )?(?:about|on) (.+)$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:give me |provide )?(?:an? )?(?:overview|summary) "
        r"(?:of|about|on) (.+)$",
        re.IGNORECASE,
    ),
    # "Summarize what the documents say about Zorath" /
    # "Summarise the report about Zorath"
    re.compile(
        r"^summar(?:ize|ise) (?:.+? )?about (.+)$", re.IGNORECASE
    ),
)

# Topics that name no topic: guidance territory, never broad.
_EMPTY_TOPICS = frozenset(
    ["it", "this", "that", "them", "everything", "anything", "all", "..."]
)
_TOPIC_STOPWORDS = frozenset(
    ["the", "a", "an", "of", "in", "on", "for", "to", "and", "or", "about"]
)
# A topic made only of document-referring words names no topic:
# "tell me about this document" is guidance territory (GT-61), not a
# broad question about the topic "this document".
_DOCUMENT_WORDS = frozenset(
    [
        "this", "that", "these", "those", "the", "a", "an", "my", "our",
        "your", "document", "documents", "report", "reports", "file",
        "files", "pdf", "pdfs", "chapter", "section", "page", "pages",
    ]
)
# Clause topics ("about whether Zorath is safe", "about how to reset
# the password") are specific questions in broad clothing.
_CLAUSE_OPENERS = frozenset(
    ["whether", "how", "when", "why", "who", "whom", "what", "where", "which", "if"]
)
_WORD = re.compile(r"[^\W\d_][\w'-]*", re.UNICODE)
_CHUNK_ID_SHAPE = re.compile(r"[\w.-]*:v\d+:(?:chunk|section):\d+", re.IGNORECASE)
_LONG_HEX = re.compile(r"\b[0-9a-f]{32,}\b", re.IGNORECASE)


@dataclass(frozen=True)
class BroadQuestion:
    """A detected broad question and the topic it asks about, in the
    user's own words (cleaned only of surrounding quotes/articles)."""

    topic: str
    # The named subject of "what does X say about ..." when there is
    # one. Generic subjects ("this", "the documents") are normalised
    # to None; a named subject must match a stored title in scope or
    # the question stays on the normal path (a person subject must
    # not silently become per-document sections).
    subject: str | None = None


def _clean_topic(raw: str) -> str | None:
    topic = " ".join(raw.split()).strip(" ?.!,;:")
    topic = topic.strip("\"'\u201c\u201d")
    # "about the Zorath vault" -> topic "Zorath vault" reads better in
    # sub-questions and the coverage note; the user's words otherwise
    # stay untouched.
    topic = re.sub(r"^(?:the\s+)+", "", topic, flags=re.IGNORECASE)
    topic = re.sub(r"\s+please$", "", topic, flags=re.IGNORECASE)
    if not topic or len(topic) > _MAX_TOPIC_CHARS:
        return None
    if topic.lower() in _EMPTY_TOPICS:
        return None
    words = _WORD.findall(topic)
    if not words or len(words) > MAX_TOPIC_WORDS:
        return None
    if all(word.lower() in _TOPIC_STOPWORDS for word in words):
        return None
    if all(word.lower() in _DOCUMENT_WORDS for word in words):
        return None
    if words[0].lower() in _CLAUSE_OPENERS:
        return None
    # A second sentence inside the topic is an instruction or a new
    # question riding along, not part of an overview topic; markup
    # brackets likewise never belong in a server-echoed topic.
    if re.search(r"[.!;<>\[\](){}:]", topic):
        return None
    # A topic carrying an internal id is a lookup, not an overview;
    # the normal path handles it (and declines redact internals).
    if _CHUNK_ID_SHAPE.search(topic) or _LONG_HEX.search(topic):
        return None
    # A second question inside the topic means this is compound or
    # quoted text, not one broad question.
    if "?" in topic:
        return None
    return topic


def detect_broad_question(question: str) -> BroadQuestion | None:
    """Return the broad topic, or ``None`` for the normal path.

    Conservative by design (see module docstring): only the explicit
    overview shapes above match, the topic must be short and name
    something, and anything else — specific questions, comparisons,
    compound questions — returns ``None``.
    """
    text = " ".join(question.split()).strip()
    text = re.sub(r"^please\s+", "", text, flags=re.IGNORECASE)
    text = text.rstrip("?.!").strip()
    if not text:
        return None
    for pattern in _PATTERNS:
        match = pattern.match(text)
        if match is None:
            continue
        if match.lastindex == 2:
            subject = _clean_subject(match.group(1))
            raw_topic = match.group(2)
        else:
            subject = None
            raw_topic = match.group(1)
        topic = _clean_topic(raw_topic)
        if topic is not None:
            return BroadQuestion(topic=topic, subject=subject)
        return None
    return None


_GENERIC_SUBJECT = re.compile(
    r"^(?:this|that|it|the|these|those|my|our|your)?\s*"
    r"(?:documents?|reports?|files?|pdfs?|notes?|text|material|"
    r"library|collection)?$",
    re.IGNORECASE,
)


def _clean_subject(raw: str) -> str | None:
    """Normalise the subject of "what does X say about ...": generic
    document references become ``None`` (section everything in
    scope); anything else is a named subject the caller must match
    against stored titles."""
    subject = " ".join(raw.split()).strip(" \"'\u201c\u201d")
    if not subject or _GENERIC_SUBJECT.match(subject):
        return None
    return re.sub(r"^(?:the\s+)+", "", subject, flags=re.IGNORECASE)


def sub_question(title: str, topic: str) -> str:
    """The labelled sub-question for one document. Built only from a
    stored title and the user's topic, so the label asserts nothing
    about the document's content."""
    clean_title = redact_internals(" ".join(title.split())) or "Untitled document"
    return f'What does "{clean_title}" say about {topic}?'


def not_found_section_text(title: str, topic: str) -> str:
    """Server-written section body for a document with no supporting
    evidence. Never model-written: the model is not consulted for a
    document that does not cover the topic."""
    clean_title = redact_internals(" ".join(title.split())) or "Untitled document"
    return (
        f'Not found in your documents: no evidence about "{topic}" '
        f'was found in "{clean_title}".'
    )


def not_searched_section_text(title: str, topic: str) -> str:
    """Server-written section body for a document that could not be
    searched at all (still processing, no searchable text, or no
    embeddings). Saying "no evidence was found" would be false: the
    document was never actually searched."""
    clean_title = redact_internals(" ".join(title.split())) or "Untitled document"
    return (
        f'"{clean_title}" could not be searched yet, so whether it '
        f'covers "{topic}" is unknown. Try again once it has finished '
        "processing."
    )


def unverified_section_text(title: str, topic: str) -> str:
    """Server-written section body when a draft section could not be
    verified against its evidence and was withheld (issue #68 gate,
    applied per section)."""
    clean_title = redact_internals(" ".join(title.split())) or "Untitled document"
    return (
        f'The draft section for "{clean_title}" about "{topic}" could '
        "not be verified against the retrieved evidence, so it was "
        "withheld rather than shown unverified."
    )


def _quoted_titles(titles: list[str]) -> str:
    return ", ".join(
        f'"{redact_internals(" ".join(title.split())) or "Untitled document"}"'
        for title in titles
    )


def coverage_note(
    *,
    topic: str,
    not_found_titles: list[str],
    unverified_titles: list[str],
    excluded_titles: list[str],
    unsectioned_count: int,
    not_found_labels: list[str],
    scoped: bool = False,
) -> str:
    """The explicit "what this does not cover" line, built in code
    from the per-document outcomes. Always present on a broad answer,
    including when every searched document covered the topic: the
    boundary of the answer is stated either way."""
    parts: list[str] = []
    if not_found_titles:
        parts.append(
            f'no evidence about "{topic}" was found in '
            f"{_quoted_titles(not_found_titles)}"
        )
    if unverified_titles:
        parts.append(
            "a draft section could not be verified and was withheld "
            f"for {_quoted_titles(unverified_titles)}"
        )
    if excluded_titles:
        parts.append(
            f"{_quoted_titles(excluded_titles)} could not be searched yet"
        )
    if unsectioned_count:
        noun = "document was" if unsectioned_count == 1 else "documents were"
        parts.append(
            f"{unsectioned_count} more stored {noun} not sectioned in "
            f"this answer (broad answers cover at most "
            f"{MAX_BROAD_DOCUMENTS} documents at a time; "
            + (
                "ask with fewer documents selected to cover the rest)"
                if scoped
                else "select documents to narrow the set)"
            )
        )
    for label in not_found_labels:
        parts.append(f"not found in your documents: {label}")
    parts.append(
        f'each section is based on the passages retrieved from that '
        f'document about "{topic}", not a read of every page, and '
        "this does not cover other topics or documents outside the "
        "searched set"
    )
    return "What this does not cover: " + "; ".join(parts) + "."
