"""Load the embedding model when the web server starts (opt-in).

Loading Qwen3 and encoding a first query takes about 7 s on the reference
machine; without preloading the first user question pays it.  With
``M2_PRECHARGER_EMBEDDINGS=1`` the WSGI entry point (Venus_project/wsgi.py)
loads it in a background thread, so the server starts at once and the model
is ready a few seconds later.  The model stays in memory, as it would after
the first question anyway.
"""
import logging
import threading

from django.conf import settings

from .embeddings import get_embedding_provider


logger = logging.getLogger(__name__)


def _precharger():
    try:
        get_embedding_provider().embed_queries(['préchargement du modèle'])
    except Exception:  # never prevents the server from running
        logger.warning('Préchargement du modèle d’embeddings impossible.', exc_info=True)
    else:
        logger.info('Modèle d’embeddings préchargé.')


def demarrer_prechargement():
    """Start the background preload when enabled; return the thread or None."""
    if not getattr(settings, 'M2_PRECHARGER_EMBEDDINGS', False):
        return None
    thread = threading.Thread(target=_precharger, name='prechargement-embeddings', daemon=True)
    thread.start()
    return thread
