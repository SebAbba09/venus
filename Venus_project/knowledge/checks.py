"""System checks of the knowledge application (``manage.py check``)."""
from django.conf import settings
from django.core.checks import Warning, register

from .embedding_service import QWEN3_PROVIDER


@register()
def check_embedding_provider(app_configs, **kwargs):
    """Warn when the assistant cannot search the documents.

    Retrieval only accepts the exact Qwen3 profile (knowledge.retrieval):
    with any other provider, every question for which an authorised chunk
    exists is answered "recherche documentaire non configurée".
    """
    provider = getattr(settings, 'M2_EMBEDDING_PROVIDER', 'stub')
    if isinstance(provider, str) and provider.strip().lower() == QWEN3_PROVIDER:
        return []
    return [
        Warning(
            f'M2_EMBEDDING_PROVIDER vaut {provider!r} : la recherche documentaire '
            'de l’assistant est désactivée.',
            hint='Définir M2_EMBEDDING_PROVIDER=qwen3 avec PostgreSQL + pgvector, '
                 'puis lancer « manage.py lancer_worker » pour indexer les documents.',
            id='knowledge.W001',
        )
    ]
