"""
Retrieval service for Venus M2.

Encodes a query with the exact persistent Qwen3 embedding profile,
searches the ChunkEmbedding table with pgvector cosine similarity, and
returns authorised chunks ranked by relevance.

Security contract:
- Authorisation is enforced BEFORE any similarity computation via
  authorized_chunks_for_retrieval.  No chunk outside the authorised set
  ever reaches a ranking stage or the generator context.
- Embeddings from a different provider, model name, or revision are excluded
  from the candidate set to prevent cross-profile score contamination.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Sequence

from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, InterfaceError, OperationalError
from django.db.models import F

from .access import authorized_chunks_for_retrieval
from .embedding_service import (
    PIPELINE_VERSION,
    QWEN3_DIMENSION,
    QWEN3_MODEL_NAME,
    QWEN3_MODEL_REVISION,
    QWEN3_PROVIDER,
)
from .embeddings import get_embedding_provider
from .models import ChunkEmbedding, DocumentChunk

# Exceptions raised by get_embedding_provider() for an invalid or unusable
# configuration (unknown provider name, non-string value, invalid stub
# dimension, missing optional ML dependency).  They describe a technical
# unavailability, reported as HTTP 503; any other exception propagates.
PROVIDER_CONFIGURATION_ERRORS = (
    ValueError,
    TypeError,
    ImproperlyConfigured,
    ImportError,
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_TOP_K = 5
MAX_TOP_K = 50


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class RetrievalError(RuntimeError):
    """Base class for retrieval-layer errors."""


class RetrievalUnavailableError(RetrievalError):
    """The embedding provider or the vector store is unavailable."""


class RetrievalConfigurationError(RetrievalError):
    """The provider configuration is inconsistent with the storage schema."""


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class RetrievedChunk:
    chunk: DocumentChunk
    score: float          # cosine similarity in [-1, 1]; higher is more relevant
    model_name: str
    model_revision: str


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _validate_top_k(top_k: int) -> int:
    if not isinstance(top_k, int) or isinstance(top_k, bool):
        raise ValueError(f'top_k must be a positive integer, got {top_k!r}.')
    if top_k < 1:
        raise ValueError(f'top_k must be >= 1, got {top_k}.')
    if top_k > MAX_TOP_K:
        raise ValueError(f'top_k must be <= {MAX_TOP_K}, got {top_k}.')
    return top_k


def _validate_query(query: str) -> str:
    if not isinstance(query, str):
        raise TypeError(f'query must be a string, got {type(query).__name__}.')
    stripped = query.strip()
    if not stripped:
        raise ValueError('query must not be empty or whitespace-only.')
    return stripped


# Encoding a question costs about 265 ms on CPU with Qwen3; the vectors of
# recent questions are kept on the provider instance (deterministic model,
# so the same text always gives the same vector).  The cache lives and dies
# with the provider: a released or replaced model takes its cache with it.
TAILLE_CACHE_REQUETES = 256
_VERROU_CACHE_REQUETES = threading.Lock()


def _cache_requetes(provider):
    cache = getattr(provider, '_vm_cache_requetes', None)
    if cache is None:
        cache = OrderedDict()
        try:
            provider._vm_cache_requetes = cache
        except AttributeError:  # provider that refuses attributes: no cache
            return None
    return cache


def _encode_query(provider, query: str) -> list[float]:
    """Encode a single query string using embed_queries (with a small LRU cache).

    Raises RetrievalUnavailableError if the provider fails.
    """
    cache = _cache_requetes(provider)
    if cache is not None:
        with _VERROU_CACHE_REQUETES:
            if query in cache:
                cache.move_to_end(query)
                return list(cache[query])
    vector = _encode_query_uncached(provider, query)
    if cache is not None:
        with _VERROU_CACHE_REQUETES:
            cache[query] = tuple(vector)
            cache.move_to_end(query)
            while len(cache) > TAILLE_CACHE_REQUETES:
                cache.popitem(last=False)
    return list(vector)


def _encode_query_uncached(provider, query: str) -> list[float]:
    try:
        vectors = provider.embed_queries([query])
    except Exception as exc:
        raise RetrievalUnavailableError(
            f'Embedding provider failed to encode the query: {exc}'
        ) from exc

    if not vectors or len(vectors) != 1:
        raise RetrievalUnavailableError(
            'Embedding provider returned an unexpected number of vectors for the query.'
        )

    vector = vectors[0]
    if len(vector) != provider.dimension:
        raise RetrievalConfigurationError(
            f'Provider returned a vector of dimension {len(vector)}, '
            f'expected {provider.dimension}.'
        )
    return vector


def _check_qwen3_provider(provider, storage_dim: int) -> None:
    """Raise unless *provider* exactly matches the persistent Qwen3 profile."""
    if storage_dim != QWEN3_DIMENSION:
        raise RetrievalConfigurationError(
            f'ChunkEmbedding storage dimension ({storage_dim}) does not match '
            f'the required Qwen3 dimension ({QWEN3_DIMENSION}).'
        )
    if (
        getattr(provider, 'provider_name', None) != QWEN3_PROVIDER
        or getattr(provider, 'model_name', None) != QWEN3_MODEL_NAME
        or getattr(provider, 'model_revision', None) != QWEN3_MODEL_REVISION
        or getattr(provider, 'dimension', None) != QWEN3_DIMENSION
    ):
        raise RetrievalConfigurationError(
            'Retrieval requires the exact Qwen3 embedding profile.'
        )


def _storage_dimension() -> int:
    """Return the dimension declared on the ChunkEmbedding.embedding field."""
    dim = ChunkEmbedding._meta.get_field('embedding').dimensions
    if not isinstance(dim, int) or isinstance(dim, bool) or dim <= 0:
        raise RetrievalConfigurationError(
            'ChunkEmbedding.embedding has no valid dimension.'
        )
    return dim


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def retrieve(
    query: str,
    user,
    top_k: int = DEFAULT_TOP_K,
    provider=None,
) -> list[RetrievedChunk]:
    """Return up to *top_k* chunks relevant to *query*, accessible to *user*.

    Parameters
    ----------
    query:
        The raw user query text.  Must be non-empty after stripping.
    user:
        A Django user instance (or None).  Unauthenticated / None users always
        receive an empty list — this is not an error.
    top_k:
        Maximum number of chunks to return.  Must be in [1, MAX_TOP_K].
    provider:
        An EmbeddingProvider instance.  If None, ``get_embedding_provider()``
        is called.  Injecting a provider is useful in tests.

    Returns
    -------
    list[RetrievedChunk]
        Chunks ranked by cosine similarity, highest first.  Empty if no
        authorised embedding matches the query or if the user is
        unauthenticated.

    Raises
    ------
    TypeError / ValueError
        For invalid *query* or *top_k* arguments.
    RetrievalUnavailableError
        If the embedding provider cannot encode the query (model not loaded,
        etc.).
    RetrievalConfigurationError
        If the provider dimension is inconsistent with the storage schema.
    RetrievalError
        For unexpected database errors.
    """
    # ── 1. Argument validation ──────────────────────────────────────────────
    query = _validate_query(query)
    top_k = _validate_top_k(top_k)

    # ── 2. Authorisation gate (security-first) ──────────────────────────────
    # Returns an empty QuerySet for unauthenticated users — not an error.
    # Calling .exists() forces immediate SQL execution (unlike lazy querysets).
    # A database failure while evaluating the gate (role lookups inside
    # authorized_chunks_for_retrieval, then .exists()) is a technical error:
    # it becomes RetrievalError (HTTP 503 retrieval_unavailable), never an
    # empty result (which would be reported as a documentary abstention) nor an
    # HTTP 500. Non-database exceptions are deliberately not caught here.
    try:
        authorised_chunks_qs = authorized_chunks_for_retrieval(user)
        has_authorised_chunks = authorised_chunks_qs.exists()
    except (DatabaseError, InterfaceError) as exc:
        raise RetrievalError(
            'Database error during the authorisation check.'
        ) from exc
    if not has_authorised_chunks:
        return []

    # ── 3. Provider + dimension check ───────────────────────────────────────
    if provider is None:
        try:
            provider = get_embedding_provider()
        except PROVIDER_CONFIGURATION_ERRORS as exc:
            raise RetrievalConfigurationError(
                'The embedding provider configuration is invalid.'
            ) from exc

    storage_dim = _storage_dimension()
    _check_qwen3_provider(provider, storage_dim)

    # ── 5. Encode the query ─────────────────────────────────────────────────
    query_vector = _encode_query(provider, query)

    # ── 6. Build the candidate set: only embeddings that match this exact
    #       provider + model + revision + pipeline, and whose chunk is
    #       authorised. ──────────────────────────────────────────────────────
    #
    # Filtering is done at the database level:
    #   a) chunk__in = authorised_chunks_qs   → security boundary
    #   b) provider / model_name / model_revision → cross-profile exclusion
    #   c) pipeline_version                      → cross-pipeline exclusion
    #
    # No Python-level loop iterates over forbidden rows.

    try:
        from pgvector.django import CosineDistance

        candidates = (
            ChunkEmbedding.objects
            .filter(
                chunk__in=authorised_chunks_qs,
                embedding_provider=QWEN3_PROVIDER,
                model_name=QWEN3_MODEL_NAME,
                model_revision=QWEN3_MODEL_REVISION,
                pipeline_version=PIPELINE_VERSION,
                content_sha256=F('chunk__content_sha256'),
            )
            .annotate(distance=CosineDistance('embedding', query_vector))
            .select_related('chunk__document_version__document')
            .order_by('distance')       # ascending distance = descending similarity
            [:top_k]
        )

        results = []
        for row in candidates:
            # cosine similarity = 1 − cosine distance
            score = 1.0 - float(row.distance)
            results.append(RetrievedChunk(
                chunk=row.chunk,
                score=score,
                model_name=row.model_name,
                model_revision=row.model_revision,
            ))

    except (DatabaseError, InterfaceError, OperationalError) as exc:
        raise RetrievalError(
            'Database error during vector search.'
        ) from exc

    return results
