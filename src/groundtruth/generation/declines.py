"""Structured declines and partial answers (issue #69).

Two honest-failure shapes replace the old bare ABSTAIN:

* A *structured decline* says, in plain words, what was searched, the
  closest passage that still was not enough (when one exists), and 2-3
  narrower questions to try. It is built deterministically in code —
  the decline paths never call the generation provider, so a decline
  cannot fabricate content, and narrower questions are templates made
  only from the user's own words and stored document titles (the same
  rule the topic-less guidance in ``guidance.py`` follows).
* A *partial answer* covers compound questions. Detection is in code,
  not trusted to the model: a question that visibly asks two things
  ("What is X, and what is Y?") is split into parts, each part goes
  through retrieval and the dense gate on its own, and only the parts
  that clear the gate are ever sent to generation. Parts that fail are
  labelled "not found in your documents" by the server. As a second
  line for single-clause questions the model cannot fully support
  ("What are X and Y?" where only X is documented), the prompt asks
  for an exact trailing ``Not found in your documents: ...`` line;
  that line is parsed and validated here, and the supported part must
  still pass citation verification unchanged before anything is shown.

Nothing here weakens a trust gate: unsupported parts never reach the
model as questions to answer, and a partial answer's supported part is
verified exactly like a full answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Internal identifiers must never reach user-facing decline/partial
# text (GT-51). Titles, snippets and the user's own words are all
# document/user-derived, so chunk-id-shaped substrings are redacted
# wherever they could be echoed back.
_CHUNK_ID_SHAPE = re.compile(r"[\w.-]*:v\d+:(?:chunk|section):\d+", re.IGNORECASE)
_LONG_HEX = re.compile(r"\b[0-9a-f]{32,}\b", re.IGNORECASE)


def redact_internals(text: str) -> str:
    """Remove chunk-id-shaped substrings from user-facing text."""
    text = _CHUNK_ID_SHAPE.sub("a passage", text)
    return _LONG_HEX.sub("a document", text)


# ---------------------------------------------------------------------------
# Compound-question splitting
# ---------------------------------------------------------------------------

_INTERROGATIVE = (
    r"(?:what|who|whom|whose|when|where|why|how|which|is|are|was|were|"
    r"do|does|did|can|could|will|would|has|have|should)"
)
# "What is X? What is Y?" — a new sentence after a question mark.
_SENTENCE_SPLIT = re.compile(r"(?<=\?)\s+(?=[A-Z\"'])")
# "What is X; what is Y?" / "What is X, and what is Y?" /
# "What is X and also who leads Y?" — the part after the joiner must
# itself start like a question. That guard is what keeps
# "What does the document say about retrieval and citations?" whole:
# "citations" does not start a question, so nothing is split.
_CLAUSE_SPLIT = re.compile(
    r"(?:\s*;\s*|\s*,?\s+and\s+(?:also\s+)?|\s+also\s+)"
    rf"(?={_INTERROGATIVE}\b)",
    re.IGNORECASE,
)

MAX_QUESTION_PARTS = 4


def _tidy_part(part: str) -> str:
    part = " ".join(part.split()).strip(" ,;")
    # "What is X? And what is Y?" — the joiner is not part of the
    # second question when it is shown back or retrieved.
    part = re.sub(r"^(?:and|also)\s+", "", part, flags=re.IGNORECASE)
    if part and not part.endswith(("?", ".", "!")):
        part += "?"
    # Sentence-case the first letter so a split-off clause reads as a
    # question of its own when it is shown back to the user.
    return part[0].upper() + part[1:] if part else part


def split_question_parts(question: str) -> list[str]:
    """Split a visibly compound question into its parts.

    Deliberately conservative, like the topic-less detection in
    ``guidance.py``: only clear multi-question shapes split, every
    part must be at least three words, and at most
    ``MAX_QUESTION_PARTS`` parts are returned (any remainder stays
    joined to the last part). Anything else returns ``[question]``
    and takes the ordinary single-question path. A missed split is
    safe — the whole question is retrieved and gated as before, and
    the model's not-found line is the fallback; a wrong split would
    answer a question the user did not ask, so when in doubt, don't.
    """
    text = " ".join(question.split())
    if not text:
        return [question]
    # Quoted question text is being asked ABOUT, not asked: splitting
    # inside a quote would mangle the question. Conservative: any
    # double-quoted span, or a single-quoted span containing a
    # question mark, keeps the question whole.
    if '"' in text or "\u201c" in text or re.search(r"'[^']*\?[^']*'", text):
        return [question]
    segments: list[str] = []
    for sentence in _SENTENCE_SPLIT.split(text):
        segments.extend(_CLAUSE_SPLIT.split(sentence))
    parts = [_tidy_part(segment) for segment in segments if segment.strip()]
    if len(parts) < 2:
        return [question]
    if any(len(part.split()) < 3 for part in parts):
        return [question]
    # Anaphora guard: a later part that leans on a pronoun ("and how
    # does it work?", "and when was it published?") has no retrieval
    # signal on its own and would falsely report "not found". Keep
    # such questions whole; the model's not-found line is the
    # fallback for them.
    pronouns = {"it", "its", "they", "them", "their", "he", "she", "his", "her"}
    for part in parts[1:]:
        words = {word.lower().strip("?.,") for word in part.split()}
        if words & pronouns:
            return [question]
    # Subordinate guard: "the difference between X and how Y..." is
    # one comparison question, and a first part ending in a
    # preposition is a fragment, not a question.
    first_lower = parts[0].lower()
    if "difference between" in first_lower or "compare" in first_lower:
        return [question]
    if first_lower.rstrip("?").split()[-1:] and first_lower.rstrip("?").split()[-1] in {
        "between", "of", "for", "with", "about", "and", "or",
    }:
        return [question]
    if len(parts) > MAX_QUESTION_PARTS:
        parts = parts[: MAX_QUESTION_PARTS - 1] + [
            " ".join(parts[MAX_QUESTION_PARTS - 1 :])
        ]
    return parts


# ---------------------------------------------------------------------------
# Model not-found line (single-clause partial fallback)
# ---------------------------------------------------------------------------

_NOT_FOUND_LINE = re.compile(
    r"^not found in your documents\s*:\s*(.+?)\s*$", re.IGNORECASE
)
_MAX_NOT_FOUND_CHARS = 300


@dataclass(frozen=True)
class NotFoundSplit:
    """A generated answer separated into its supported body and the
    parts the model labelled not found. ``valid`` is False when a
    not-found line is malformed (carries a citation marker, an
    internal id, or is implausibly long) — the caller must then
    withhold the whole draft, exactly like a verification failure."""

    body: str
    not_found: tuple[str, ...]
    valid: bool


def extract_not_found_parts(answer: str) -> NotFoundSplit:
    """Peel trailing ``Not found in your documents: ...`` lines off a
    generated answer. Only trailing lines count — the prompt asks for
    them at the end, and a matching phrase mid-answer is prose, not a
    label the server should act on."""
    lines = answer.rstrip().splitlines()
    not_found: list[str] = []
    while lines:
        match = _NOT_FOUND_LINE.match(lines[-1].strip())
        if match is None:
            break
        not_found.append(match.group(1).strip())
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    not_found.reverse()
    body = "\n".join(lines).strip()
    valid = all(
        part
        and len(part) <= _MAX_NOT_FOUND_CHARS
        and "[" not in part
        and "]" not in part
        and not _CHUNK_ID_SHAPE.search(part)
        and not _LONG_HEX.search(part)
        for part in not_found
    )
    return NotFoundSplit(body=body, not_found=tuple(not_found), valid=valid)


GENERIC_NOT_FOUND = "another part of your question"
_MAX_NOT_FOUND_LABELS = 3
# Finite verbs make a label an assertion, not a topic: "the CEO is
# Alice" must never ride into an answer on a not-found line.
_LABEL_VERBS = frozenset(
    ["is", "are", "was", "were", "has", "have", "had", "earns", "costs", "lives", "works", "died", "born", "visit", "click", "buy", "send", "call", "email"]
)
_URL_SHAPE = re.compile(r"https?://|www\.|\b[\w-]+\.(?:com|net|org|io|example)\b", re.IGNORECASE)


def sanitize_not_found_labels(labels, question: str) -> list[str]:
    """Constrain model-written not-found labels to safe topics.

    A label is shown verbatim only when it is a short topic phrase
    made of the user's own question words (plus stopwords): at most
    8 words, no finite verbs, no URLs, no internal ids, no scores.
    Anything else — a claim, an instruction, an injection the model
    was talked into trailing — is replaced by one generic label, so
    the supported part can still be shown without an unverified
    free-text channel into the answer. At most 3 labels survive."""
    question_words = {word.lower() for word in _WORD.findall(question)}
    safe: list[str] = []
    generic_needed = False
    for label in labels:
        words = _WORD.findall(label)
        lowered = [word.lower() for word in words]
        ok = (
            0 < len(words) <= 8
            and len(label) <= 120
            and not any(char.isdigit() for char in label)
            and not any(
                char in "\u200b\u200c\u200d\ufeff\u202a\u202b\u202c\u202d\u202e"
                for char in label
            )
            and not _URL_SHAPE.search(label)
            and not _CHUNK_ID_SHAPE.search(label)
            and not _LONG_HEX.search(label)
            and not (set(lowered) & _LABEL_VERBS)
            and "dense" not in lowered
            and "threshold" not in lowered
            and all(
                word in question_words or word in _STOPWORDS
                for word in lowered
            )
        )
        if ok:
            # Rebuild from validated word tokens only: the raw label
            # may carry symbols/markdown the word check never saw.
            cleaned = " ".join(words)
            if cleaned.lower() not in {item.lower() for item in safe}:
                safe.append(cleaned)
        else:
            generic_needed = True
    if generic_needed and GENERIC_NOT_FOUND not in safe:
        safe.append(GENERIC_NOT_FOUND)
    return safe[:_MAX_NOT_FOUND_LABELS]


# ---------------------------------------------------------------------------
# Structured decline content
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    [
    "what", "who", "whom", "whose", "when", "where", "why", "how", "which", "is", "are", "was",
    "were", "do", "does", "did", "can", "could", "will", "would", "has", "have", "should",
    "the", "a", "an", "and", "or", "of", "in", "on", "for", "to", "from", "with", "about",
    "into", "tell", "me", "say", "says", "said", "document", "documents", "this", "that",
    "these", "those", "it", "its", "their", "there", "here", "please", "give", "list", "name",
    ]
)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")


def _question_keywords(question: str, limit: int = 3) -> list[str]:
    """Content words from the user's own question, in order, deduped.
    Only these words (plus stored titles) may appear in suggested
    narrower questions, so a suggestion asserts nothing new."""
    keywords: list[str] = []
    cleaned = _LONG_HEX.sub("", _CHUNK_ID_SHAPE.sub("", question))
    for word in _WORD.findall(cleaned.lower()):
        if len(word) < 3 or word in _STOPWORDS or word in keywords:
            continue
        if _LONG_HEX.search(word):
            continue
        keywords.append(word)
        if len(keywords) >= limit:
            break
    return keywords


def narrower_questions(question: str, searched_titles: list[str]) -> list[str]:
    """2-3 narrower questions to try after a decline.

    Templates only: a stored title plus one of the user's own content
    words, or the guidance-style ellipsis template when the question
    has no usable keywords. With nothing stored, the suggestions say
    what to do instead (upload, then ask narrowly)."""
    titles = [
        redact_internals(
            re.sub(r'[\[\]"<>\u200b-\u200d\ufeff\u202a-\u202e]', "", " ".join(title.split()))
        ).strip()
        for title in searched_titles
        if title
    ]
    titles = [title for title in titles if title]
    if not titles:
        return [
            (
                "Upload a PDF that covers this topic, then ask what it "
                "says about one specific point."
            ),
            (
                "Ask about one specific fact, name, or date instead of "
                "the whole topic."
            ),
        ]
    suggestions: list[str] = []
    for index, keyword in enumerate(_question_keywords(question)):
        title = titles[index % len(titles)]
        suggestions.append(f'What does "{title}" say about {keyword}?')
    if len(suggestions) < 2:
        for title in titles:
            template = f'What does "{title}" say about ...?'
            if template not in suggestions:
                suggestions.append(template)
            if len(suggestions) >= 2:
                break
    if len(suggestions) < 2:
        suggestions.append(
            "Ask about one specific fact, name, date, or page instead "
            "of the whole topic."
        )
    return suggestions[:3]


@dataclass(frozen=True)
class ClosestPassage:
    """The closest passage that still was not enough, in plain terms:
    document title, page, and a short snippet. No ids, no scores."""

    title: str
    page_start: int | None
    page_end: int | None
    snippet: str


@dataclass(frozen=True)
class DeclineData:
    message: str
    searched_documents: tuple[str, ...]
    closest: ClosestPassage | None
    suggestions: tuple[str, ...]


_MESSAGES = {
    "weak_evidence": (
        "I searched your documents, but nothing in them is close "
        "enough to answer that question. I won't guess — try one of "
        "the narrower questions below, or upload a document that "
        "covers it."
    ),
    "empty": (
        "The evidence store is empty — no documents have been "
        "uploaded yet, so there is nothing to search. Upload a PDF "
        "first, then ask again."
    ),
    "processing": (
        "That document is still being processed (or its processing "
        "failed), so it cannot be searched yet. Wait for it to "
        "finish, or upload it again if it failed."
    ),
    "no_chunks": (
        "That document has no searchable text stored, so there is "
        "nothing in it to answer from. Uploading it again, or a "
        "different document, may help."
    ),
    "no_embeddings": (
        "Your documents are stored but cannot be searched yet, so I "
        "cannot check them for an answer. Please try again later."
    ),
    # GT-51 wording, kept verbatim: existing tests and users rely on
    # this sentence meaning "withheld, not shown unverified".
    "verification_failed": (
        "The draft answer could not be verified against the "
        "retrieved evidence (citation verification failed), so it "
        "was withheld rather than shown unverified."
    ),
    "not_configured": (
        "No authorized evidence store is configured; GroundTruth "
        "will not fabricate an answer."
    ),
    # Issue #71: some documents could not be searched at all while
    # the searched ones came up short. Neither the weak-evidence nor
    # the no-embeddings wording alone would be true.
    "partially_unsearchable": (
        "Some of your documents could not be searched yet, and the "
        "ones that were searched did not contain enough evidence to "
        "answer that question. I won't guess — try again once every "
        "document has finished processing, or ask a narrower "
        "question."
    ),
    # Issue #84: the gate found evidence but the model produced no
    # supported draft. "Not found in your documents" would be false.
    "unsupported_draft": (
        "I found passages that look relevant, but no answer could be "
        "supported and verified from them, so I won't guess. A "
        "narrower question may help."
    ),
    "not_found": (
        "I searched your documents, but what you asked about was "
        "not found in your documents, so there is no grounded "
        "answer to give. A narrower question may help."
    ),
}


def build_decline(
    *,
    question: str,
    kind: str,
    searched_titles: list[str],
    closest: ClosestPassage | None = None,
) -> DeclineData:
    """Assemble one structured decline. ``kind`` selects the plain
    message; unknown kinds fall back to the weak-evidence wording,
    which is the honest default for "searched, not enough"."""
    searched_list = [
        (redact_internals(" ".join(title.split())) or "Untitled document")[:120]
        for title in searched_titles
        if title
    ]
    if len(searched_list) > 10:
        searched_list = searched_list[:10] + [
            f"and {len(searched_list) - 10} more documents"
        ]
    searched = tuple(searched_list)
    safe_closest = None
    if closest is not None:
        safe_closest = ClosestPassage(
            title=redact_internals(closest.title) or "Untitled document",
            page_start=closest.page_start,
            page_end=closest.page_end,
            snippet=redact_internals(closest.snippet),
        )
    # Suggestions must be actions that can actually help for this
    # kind: narrower questions only make sense when documents were
    # searched and came up short.
    if kind == "processing":
        suggestions = (
            "Wait for processing to finish, then ask again.",
            "If processing failed, upload the document again to retry.",
        )
    elif kind == "no_embeddings":
        suggestions = (
            "Try again later, once the documents can be searched.",
            "Ask about one specific fact, name, or date when you retry.",
        )
    elif kind == "no_chunks":
        suggestions = (
            ("Upload the document again, or a different document that "
            "covers this topic."),
            ("Ask about one specific fact, name, or date instead of "
            "the whole topic."),
        )
    else:
        suggestions = tuple(narrower_questions(question, list(searched)))
    return DeclineData(
        message=_MESSAGES.get(kind, _MESSAGES["weak_evidence"]),
        searched_documents=searched,
        closest=safe_closest,
        suggestions=suggestions,
    )
