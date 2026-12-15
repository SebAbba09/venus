"""Remembered answers to frequent questions (15/12/2026).

Only the FIRST question of a conversation is remembered: a follow-up depends on
what was said before.  The key is made of the normalised question, the exact
passages retrieved for this user (chunk and version ids) and the model: a user
never receives an answer built on passages he could not read, and a new
version of a document gives new passages, hence a new answer.  Errors and
truncated answers are not kept.  M2_CACHE_REPONSES_SECONDES (default one day)
sets how long; 0 switches the memory off.
"""
import hashlib
import logging
import re

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

_PREFIXE = 'vm_memoire:v1:'
_ESPACES = re.compile(r'\s+')


def duree():
    try:
        return max(int(getattr(settings, 'M2_CACHE_REPONSES_SECONDES', 86400)), 0)
    except (TypeError, ValueError):
        return 0


def normaliser(question):
    texte = _ESPACES.sub(' ', (question or '').replace('’', "'")).strip().lower()
    return texte.rstrip(' ?!.').strip()


def cle(question, results, generator, messages):
    """Key of a remembered answer, or None when the answer must be generated."""
    if not duree():
        return None
    precedents = [m for m in (messages or []) if isinstance(m, dict)]
    if len(precedents) > 1:  # follow-up question: depends on the conversation
        return None
    passages = sorted(
        (getattr(r.chunk, 'pk', None), getattr(r.chunk, 'document_version_id', None)) for r in results
    )
    modele = f"{getattr(generator, 'backend_name', '')}:{getattr(generator, 'model_name', '')}"
    empreinte = hashlib.sha256(repr((normaliser(question), passages, modele)).encode('utf-8'))
    return _PREFIXE + empreinte.hexdigest()


def lire(cle_memoire):
    if not cle_memoire:
        return None
    try:
        return cache.get(cle_memoire)
    except Exception:  # a broken cache must never block an answer
        logger.exception('memoire_lecture_impossible')
        return None


def ecrire(cle_memoire, donnees):
    if not cle_memoire:
        return
    try:
        cache.set(cle_memoire, donnees, timeout=duree())
    except Exception:
        logger.exception('memoire_ecriture_impossible')
