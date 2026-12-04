import hashlib
from functools import lru_cache
from typing import Protocol, Sequence, runtime_checkable

from django.conf import settings


@runtime_checkable
class EmbeddingProvider(Protocol):
    provider_name: str
    model_name: str | None
    model_revision: str | None
    dimension: int
    supports_persistence: bool

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        ...

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        ...

    def embed(self, text: str) -> list[float]:
        ...

    def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        ...


class StubEmbeddingProvider:
    """Deterministic offline provider intended for tests and local development."""

    provider_name = 'stub'
    model_name = None
    model_revision = None
    supports_persistence = False

    def __init__(self, dimension: int = 8):
        if dimension <= 0:
            raise ValueError('dimension must be greater than zero')
        self.dimension = dimension

    def _embed(self, text: str) -> list[float]:
        if not isinstance(text, str):
            raise TypeError('text must be a string')
        if not text:
            return [0.0] * self.dimension

        digest = hashlib.sha256(text.encode('utf-8')).digest()
        return [
            (digest[index % len(digest)] / 255.0) * 2.0 - 1.0
            for index in range(self.dimension)
        ]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in _validate_texts(texts)]

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return self.embed_documents(texts)

    def embed(self, text: str) -> list[float]:
        return self._embed(text)

    def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        return self.embed_documents(texts)


def _validate_texts(texts: Sequence[str]) -> list[str]:
    if isinstance(texts, (str, bytes)) or not isinstance(texts, Sequence):
        raise TypeError('texts must be a sequence of strings')
    result = list(texts)
    if any(not isinstance(text, str) for text in result):
        raise TypeError('every text must be a string')
    return result


@lru_cache(maxsize=1)
def get_embedding_provider() -> EmbeddingProvider:
    provider = getattr(
        settings,
        'M2_EMBEDDING_PROVIDER',
        getattr(settings, 'M2_EMBEDDING_PROVIDER_DEFAULT', 'stub'),
    )
    if not isinstance(provider, str):
        raise ValueError('M2_EMBEDDING_PROVIDER must be a string')
    provider = provider.lower()

    if provider == 'stub':
        dimension = getattr(settings, 'M2_EMBEDDING_DIMENSION', 8)
        return StubEmbeddingProvider(dimension=dimension)
    if provider == 'qwen3':
        from .qwen_embeddings import Qwen3EmbeddingProvider

        return Qwen3EmbeddingProvider()
    raise ValueError(f'Unsupported embedding provider: {provider}')


def reset_embedding_provider_cache():
    get_embedding_provider.cache_clear()
