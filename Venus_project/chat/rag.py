"""RAG orchestration with explicit grounded-answer and abstention states."""
import logging
import re
import unicodedata
from dataclasses import dataclass

from chat.services import GeneratedResponse
from chat.structured import structured_list_answer
from knowledge.retrieval import (
    RetrievalConfigurationError,
    RetrievalError,
    retrieve,
)


INSUFFICIENT_CONTEXT_MESSAGE = (
    "Les documents accessibles ne contiennent pas suffisamment d'informations "
    "pour répondre de manière fiable à cette question."
)
GROUNDED_ABSTENTION_MARKER = "[INSUFFICIENT_CONTEXT]"
MAX_CONTEXT_CHARS = 12000
logger = logging.getLogger(__name__)


@dataclass
class RagOutcome:
    status: str
    response: object | None
    sources: list[dict]
    retrieved_count: int
    error_code: str | None = None
    coverage: str | None = None
    mode: str | None = None
    truncated: bool = False


# A grounded answer that, after answering part of the question, states that the
# documents do not cover the rest is reported as a partial answer (status stays
# "answered"). Refusals at the very start are already turned into abstentions by
# the generator.
_PARTIAL_COVERAGE = re.compile(
    r"non couvert par les documents"
    r"|ne (?:trouve|dispose) (?:pas|d'aucune|d’aucune)"
    r"|(?:pas|aucune information)[^.]{0,80}(?:disponibles?|mentionn[ée]e?s?|pr[ée]cis[ée]e?s?|fournie?s?)"
    r"[^.]{0,40}(?:dans|par) (?:les|ces) documents"
    r"|(?:les|ces) documents(?: \w+){0,2} ne (?:contiennent|fournissent|mentionnent|pr[ée]cisent|permettent)",
    re.IGNORECASE,
)
_WORD = re.compile(r"[a-z0-9]+")
_MIN_SHARED_NGRAMS = 2
_NGRAM = 4


def _normalised_words(text):
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return _WORD.findall(text)


def _ngrams(words, n=_NGRAM):
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def mark_text_matches(answer, results, sources):
    """Flag each source whose passage shares distinctive wording with the answer.

    This is an automatic textual indicator, not proof that the generator relied
    on the passage.

    Deterministic lexical evidence: at least two 4-word sequences shared by the
    answer and this passage only (not repeated in another retrieved passage).
    No similarity score threshold on embeddings is involved.
    """
    answer_ngrams = _ngrams(_normalised_words(answer))
    passage_ngrams = [_ngrams(_normalised_words(r.chunk.content)) for r in results]
    # Wording repeated across several retrieved passages (page templates such as
    # "frais d'inscription ... par mois") is not evidence of use.
    seen, repeated = set(), set()
    for grams in passage_ngrams:
        repeated |= seen & grams
        seen |= grams
    for grams, source in zip(passage_ngrams, sources):
        shared = (answer_ngrams & grams) - repeated
        source["text_match"] = len(shared) >= _MIN_SHARED_NGRAMS
    return sources


def answer_coverage(answer):
    return "partial" if _PARTIAL_COVERAGE.search(answer) else "complete"


def _source_for(result):
    document = result.chunk.document_version.document
    return {
        "document_id": document.pk,
        "chunk_id": result.chunk.pk,
        "title": document.title,
        "score": result.score,
    }


def _build_context(results, max_context_chars=MAX_CONTEXT_CHARS):
    sections = []
    for index, result in enumerate(results, start=1):
        section = (
            f"[Source {index} — {result.chunk.document_version.document.title}]\n"
            f"{result.chunk.content}"
        )
        candidate = "\n\n".join(sections + [section])
        if len(candidate) > max_context_chars:
            remaining = max_context_chars - len("\n\n".join(sections)) - 2
            if remaining > 0:
                sections.append(section[:remaining])
            break
        sections.append(section)
    return "\n\n".join(sections)


def answer_with_retrieval(
    query, user, messages, generator, top_k=5, provider=None,
):
    """Return an explicit answered/insufficient_context/error outcome.

    Sufficiency is decided conservatively by the grounded generator: it must
    answer only from the supplied context or emit the abstention marker. A
    similarity score is not used as a standalone sufficiency threshold.
    """
    try:
        results = retrieve(query, user, top_k=top_k, provider=provider)
    except RetrievalConfigurationError:
        logger.exception("RAG configuration error")
        return RagOutcome("error", None, [], 0, "retrieval_not_configured")
    except RetrievalError:
        logger.exception("RAG retrieval error")
        return RagOutcome("error", None, [], 0, "retrieval_unavailable")

    if not results:
        return RagOutcome("insufficient_context", None, [], 0)

    structured = structured_list_answer(query, results)
    if structured is not None:
        response = GeneratedResponse(
            text=structured["text"], model_name="extraction-documentaire",
            backend="extraction", sources=[],
            metadata={"mode": "structured_list", "category": structured["category"],
                      "items": structured["items"],
                      "chunk_id": structured["result"].chunk.pk},
        )
        response.sources = mark_text_matches(
            response.text, results, [_source_for(item) for item in results]
        )
        return RagOutcome(
            "answered", response, response.sources, len(results),
            coverage="complete", mode="structured_list",
        )

    context = _build_context(results)
    try:
        response = generator.generate(
            messages=messages,
            context=context,
            grounding_required=True,
            abstention_marker=GROUNDED_ABSTENTION_MARKER,
        )
    except Exception:
        logger.exception("RAG generation error")
        return RagOutcome("error", None, [], len(results), "generation_unavailable")

    if not response.text.strip():
        logger.error("RAG generation returned an empty response")
        return RagOutcome("error", None, [], len(results), "generation_unavailable")

    if GROUNDED_ABSTENTION_MARKER in response.text:
        return RagOutcome(
            "insufficient_context", None, [_source_for(item) for item in results],
            len(results),
        )
    response.sources = mark_text_matches(
        response.text, results, [_source_for(item) for item in results]
    )
    truncated = bool((getattr(response, "metadata", None) or {}).get("truncated"))
    return RagOutcome(
        "answered", response, response.sources, len(results),
        coverage=answer_coverage(response.text), mode="generation",
        truncated=truncated,
    )
