"""Deterministic provider doubles for evaluation ONLY.

These classes exist so the GT-5 golden evaluation can run end-to-end with
no API key and produce reproducible numbers. They are evaluation doubles,
exactly like the fakes in the test suites:

* :class:`BagOfWordsEmbeddingProvider` is a lexical bag-of-words embedding
  (stopword-filtered, with a naive plural stemmer). It is NOT a semantic
  embedding: it measures whether the pipeline's gate, ranking and wiring
  behave correctly when similarity is driven by shared vocabulary. It says
  nothing about how Gemini embeddings will score the same texts.
* :class:`TopEvidenceGenerationProvider` is a *scripted compliant model*:
  it answers by quoting the top-ranked evidence block from the prompt and
  citing it, which is the behaviour the production prompt asks a real
  model for. It never refuses on content grounds and never paraphrases, so
  "answered" in an evaluation run means "the retrieval gate passed and the
  returned citations verified" — not "a real model judged this answerable".

Neither class is referenced by the API application or any production code
path; the harness injects them through the same FastAPI dependency
overrides the tests use. Production runs use the Gemini providers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_TOKEN = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset(
    {
        "a", "about", "after", "all", "am", "an", "and", "any", "are", "as",
        "at", "be", "been", "before", "being", "by", "did", "do", "does",
        "during", "each", "every", "for", "from", "had", "has", "have", "he",
        "her", "here", "him", "his", "how", "i", "if", "in", "into", "is",
        "it", "its", "me", "my", "no", "not", "of", "on", "or", "our", "over",
        "per", "she", "so", "than", "that", "the", "their", "them", "then",
        "there", "these", "they", "this", "those", "to", "under", "us", "was",
        "we", "were", "what", "when", "where", "which", "who", "whom", "with",
        "you", "your",
    }
)


def tokenize(text: str) -> list[str]:
    """Lowercase alphanumeric tokens, stopwords removed, with a naive
    plural stem (trailing ``s`` stripped for tokens longer than 3 chars
    that do not end in ``ss``) applied consistently to every text."""
    tokens = []
    for token in _TOKEN.findall(text.lower()):
        if token in STOPWORDS:
            continue
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.append(token)
    return tokens


class BagOfWordsEmbeddingProvider:
    """Bag-of-words vectors over a fixed vocabulary built from the corpus
    and the case questions, so cosine similarity is fully deterministic
    and driven only by shared content words."""

    provider_name = "evaluation-double"
    model_name = "bow-eval-v1"

    def __init__(self, vocabulary_texts: Sequence[str]) -> None:
        vocabulary: set[str] = set()
        for text in vocabulary_texts:
            vocabulary.update(tokenize(text))
        self._vocabulary = sorted(vocabulary)

    @property
    def vocabulary(self) -> list[str]:
        return list(self._vocabulary)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            counts: dict[str, float] = {}
            for token in tokenize(text):
                counts[token] = counts.get(token, 0.0) + 1.0
            vectors.append([counts.get(word, 0.0) for word in self._vocabulary])
        return vectors


_EVIDENCE_BLOCK = re.compile(r'<evidence id="([^"]+)">\n(.*?)\n</evidence>', re.DOTALL)


class TopEvidenceGenerationProvider:
    """Scripted compliant-model double: answers by quoting the top-ranked
    evidence block in the prompt and citing it self-containedly (issue
    #68: Title, p.N: "verbatim quote" [chunk_id]) — the behaviour the
    production prompt instructs a real model to follow. The full passage
    follows the citation so the golden key-fact check, which looks for a
    short fact anywhere in the answer, still measures the same thing."""

    provider_name = "evaluation-double"
    model_name = "scripted-top-evidence-v1"

    def __init__(self) -> None:
        self.calls = 0
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        matches = list(_EVIDENCE_BLOCK.finditer(prompt))
        if not matches:
            return "The evidence does not answer the question."
        # Issue #92 multi-document cases: a compound prompt (two
        # question marks in the QUESTION region) is answered from the
        # top block of each of up to two distinct documents, the
        # scripted analogue of a compliant model answering both parts.
        question_region = prompt.split("QUESTION:", 1)[-1]
        if question_region.count("?") >= 2:
            # One block per question part: the block sharing the most
            # content tokens with that part (ties keep prompt order),
            # never reusing a block. This mirrors a compliant model
            # answering each part from its own evidence; it does not
            # judge answerability (the gate already did).
            parts = [part for part in question_region.split("?") if part.strip()]
            chosen, used = [], set()
            for part in parts[:2]:
                part_tokens = set(tokenize(part))
                best, best_overlap = None, -1
                for match in matches:
                    if match.group(1) in used:
                        continue
                    overlap = len(part_tokens & set(tokenize(match.group(2))))
                    if overlap > best_overlap:
                        best, best_overlap = match, overlap
                if best is not None and best_overlap > 0:
                    used.add(best.group(1))
                    chosen.append(best)
            if len(chosen) == 2:
                return "\n\n".join(self._answer_block(m) for m in chosen)
        return self._answer_block(matches[0])

    def _answer_block(self, match) -> str:
        chunk_id, block = match.group(1), match.group(2).strip()
        lines = block.splitlines()
        title, page, text = "Untitled document", None, block
        if lines and lines[0].startswith("Source: "):
            source_match = re.match(r"^Source: (.*), p\.(\d+)$", lines[0])
            if source_match:
                title, page = source_match.group(1), int(source_match.group(2))
            else:
                title = lines[0][len("Source: "):]
            text = "\n".join(lines[1:]).strip()
        collapsed = " ".join(text.split())
        # The first sentence, punctuation included — never add a period
        # the chunk text does not have, or the quote stops being verbatim.
        end = collapsed.find(". ")
        quote = collapsed if end == -1 else collapsed[: end + 1]
        if page is None:
            return f"Based on the evidence: {text} [{chunk_id}]"
        return (
            f'Based on the evidence: {title}, p.{page}: "{quote}" '
            f"[{chunk_id}]\n\n{text}"
        )
