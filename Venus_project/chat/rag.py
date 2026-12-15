"""RAG orchestration with explicit grounded-answer and abstention states."""
import logging
import re
import unicodedata
from dataclasses import dataclass

from django.conf import settings

from chat import file_generation, memoire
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


def nombre_passages():
    """Passages given to the model (M2_RAG_NOMBRE_PASSAGES, 3 by default)."""
    return max(1, int(getattr(settings, "M2_RAG_NOMBRE_PASSAGES", 3) or 3))


def taille_contexte():
    """Characters of passages given to the model (M2_RAG_CONTEXTE_MAX_CARACTERES)."""
    return max(500, int(getattr(settings, "M2_RAG_CONTEXTE_MAX_CARACTERES", MAX_CONTEXT_CHARS)
                        or MAX_CONTEXT_CHARS))


# A source reference written by the model: [Source 2], [Sources 1, 3],
# [Source 1 — Règlement…], but also leftovers such as [Source N] or [Source].
_MARQUE_SOURCE = re.compile(r"[ \t]*\[\s*(?:sources?|extraits?)\b([^\[\]\n]*)\]", re.IGNORECASE)
_NUMEROS_SOURCE = re.compile(
    r"^\s*(\d+(?:\s*(?:,|;|et|&)\s*\d+)*)\s*(?:[—–:-].*)?$", re.IGNORECASE)


def nettoyer_marques_sources(texte, nb_sources):
    """Keep the references to sources really given to the model, drop the others.

    The model sometimes copies the placeholder of its instructions ([Source N]) or
    cites a number that was not in its passages; those marks mean nothing to the
    reader and are removed.  Valid marks are written in one form: [Source 2].
    """
    def remplacer(trouve):
        numeros = _NUMEROS_SOURCE.match(trouve.group(1))
        if numeros:
            valeurs = [int(n) for n in re.findall(r"\d+", numeros.group(1))]
            if valeurs and all(1 <= n <= nb_sources for n in valeurs):
                liste = ", ".join(str(n) for n in dict.fromkeys(valeurs))
                return f" [Source{'s' if len(valeurs) > 1 else ''} {liste}]"
        return ""

    # The spaces before a removed mark go with it; the rest of the text (French
    # spacing before « : », list indentation) is left as written.
    texte = _MARQUE_SOURCE.sub(remplacer, texte)
    return "\n".join(ligne.rstrip() for ligne in texte.split("\n")).strip()


def _construire_contexte(results, max_context_chars=MAX_CONTEXT_CHARS):
    """Return the passages block and how many sources it holds."""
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
    return "\n\n".join(sections), len(sections)


def _build_context(results, max_context_chars=MAX_CONTEXT_CHARS):
    return _construire_contexte(results, max_context_chars)[0]


@dataclass
class Preparation:
    """What the generation needs once retrieval is done."""
    results: list
    context: str
    cle_memoire: str | None = None
    nb_sources: int = 0


def preparer_reponse(query, user, messages, generator, top_k=None, provider=None):
    """Everything before the model: retrieval, structured lists, remembered answers.

    Returns (outcome, None) when the answer is already known (error, no passage,
    structured list, remembered answer) or (None, preparation) when the model
    must write it.
    """
    if top_k is None:
        top_k = nombre_passages()
    try:
        results = retrieve(query, user, top_k=top_k, provider=provider)
    except RetrievalConfigurationError:
        logger.exception("RAG configuration error")
        return RagOutcome("error", None, [], 0, "retrieval_not_configured"), None
    except RetrievalError:
        logger.exception("RAG retrieval error")
        return RagOutcome("error", None, [], 0, "retrieval_unavailable"), None

    if not results:
        return RagOutcome("insufficient_context", None, [], 0), None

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
        ), None

    cle_memoire = memoire.cle(query, results, generator, messages)
    connue = memoire.lire(cle_memoire)
    if connue:
        response = None
        if connue["status"] == "answered":
            response = GeneratedResponse(
                text=connue["text"], model_name=connue["model_name"],
                backend=connue["backend"], sources=connue["sources"],
                metadata={"mode": "memoire"},
            )
        return RagOutcome(
            connue["status"], response, connue["sources"], len(results),
            coverage=connue.get("coverage"), mode="memoire",
        ), None
    context, nb_sources = _construire_contexte(results, taille_contexte())
    return None, Preparation(results, context, cle_memoire, nb_sources)


def finaliser_reponse(preparation, response):
    """Abstention, sources and coverage of a written answer; remember it if possible."""
    results = preparation.results
    if response is None or not (response.text or "").strip():
        logger.error("RAG generation returned an empty response")
        return RagOutcome("error", None, [], len(results), "generation_unavailable")

    if GROUNDED_ABSTENTION_MARKER not in response.text:
        response.text = nettoyer_marques_sources(
            response.text, preparation.nb_sources or len(results))
        if not response.text:
            logger.error("RAG generation contained only source marks")
            return RagOutcome("error", None, [], len(results), "generation_unavailable")

    if GROUNDED_ABSTENTION_MARKER in response.text:
        outcome = RagOutcome(
            "insufficient_context", None, [_source_for(item) for item in results],
            len(results),
        )
    else:
        response.sources = mark_text_matches(
            response.text, results, [_source_for(item) for item in results]
        )
        truncated = bool((getattr(response, "metadata", None) or {}).get("truncated"))
        outcome = RagOutcome(
            "answered", response, response.sources, len(results),
            coverage=answer_coverage(response.text), mode="generation",
            truncated=truncated,
        )
    if preparation.cle_memoire and not outcome.truncated:
        memoire.ecrire(preparation.cle_memoire, {
            "status": outcome.status,
            "text": response.text if outcome.status == "answered" else "",
            "model_name": response.model_name,
            "backend": response.backend,
            "sources": outcome.sources,
            "coverage": outcome.coverage,
        })
    return outcome


def generation_kwargs(preparation, messages):
    return {
        "messages": messages,
        "context": preparation.context,
        "grounding_required": True,
        "abstention_marker": GROUNDED_ABSTENTION_MARKER,
    }


def answer_with_retrieval(
    query, user, messages, generator, top_k=None, provider=None,
):
    """Return an explicit answered/insufficient_context/error outcome.

    Sufficiency is decided conservatively by the grounded generator: it must
    answer only from the supplied context or emit the abstention marker. A
    similarity score is not used as a standalone sufficiency threshold.
    """
    outcome, preparation = preparer_reponse(query, user, messages, generator, top_k, provider)
    if outcome is not None:
        return outcome
    file = file_generation.FILE_GENERATIONS
    ticket = file.entrer()
    try:
        file.essayer_demarrer(ticket, attente=None)
        response = generator.generate(**generation_kwargs(preparation, messages))
    except Exception:
        logger.exception("RAG generation error")
        return RagOutcome("error", None, [], len(preparation.results), "generation_unavailable")
    finally:
        file.sortir(ticket)
    return finaliser_reponse(preparation, response)
