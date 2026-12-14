"""Task ``preparer_version``: make a document version usable by the assistant.

Run by the task queue (``taches``, worker ``manage.py lancer_worker``):

1. a version that is no longer the most recent one of its document is
   marked ``remplacee`` (it will never be used);
2. ``ingestion``: the file is split into chunks, unless chunks already exist
   (règlement articles, decision and event texts are split when created);
3. ``indexation``: Qwen3 embeddings are computed and stored
   (``persist_document_version_embeddings``, PostgreSQL + pgvector only);
4. ``prete``: the assistant answers from this version from now on
   (``knowledge.access.authorized_chunks_for_retrieval``).

Errors that retrying cannot fix (unreadable file, provider or database that
does not support indexing) fail at once; other errors are retried by the
queue.  On a final failure the version is marked ``echec`` with the message,
and the previous eligible version keeps being used.
"""
import logging

from django.db import DatabaseError
from django.utils import timezone

from taches import services as taches

from .access import record_document_event
from .embedding_service import EmbeddingPersistenceError, persist_document_version_embeddings
from .embeddings import get_embedding_provider, reset_embedding_provider_cache
from .models import DocumentAccessAudit, DocumentVersion
from .services import DocumentIngestionError, ingest_document_version


logger = logging.getLogger(__name__)

TACHE_PREPARER_VERSION = 'preparer_version'
Etat = DocumentVersion.EtatTraitement
_ERREURS_FOURNISSEUR = (ValueError, TypeError, ImportError)


def marquer_etat(version, etat, erreur=''):
    """Store the processing state of *version* (and keep the instance in step)."""
    maintenant = timezone.now()
    DocumentVersion.objects.filter(pk=version.pk).update(
        etat_traitement=etat, erreur_traitement=erreur[:4000], etat_modifie_le=maintenant,
    )
    version.etat_traitement = etat
    version.erreur_traitement = erreur[:4000]
    version.etat_modifie_le = maintenant


def enfiler_preparation(version):
    """Mark *version* received and enqueue its preparation (caller's transaction)."""
    marquer_etat(version, Etat.RECUE)
    return taches.enfiler(TACHE_PREPARER_VERSION, {'version_id': version.pk})


def _est_la_plus_recente(version):
    plus_recente = (
        DocumentVersion.objects.filter(document_id=version.document_id)
        .order_by('-version_number', '-pk').values_list('pk', flat=True).first()
    )
    return plus_recente == version.pk


def _journaliser(version, action, resultat):
    try:
        record_document_event(None, version.document, action, resultat)
    except DatabaseError:
        logger.exception('Audit impossible pour la version %s', version.pk)


def preparer_version(parametres):
    try:
        version = DocumentVersion.objects.select_related('document').get(
            pk=parametres['version_id']
        )
    except DocumentVersion.DoesNotExist:
        return  # deleted meanwhile: nothing left to prepare
    if version.etat_traitement == Etat.PRETE:
        return
    if not _est_la_plus_recente(version):
        marquer_etat(version, Etat.REMPLACEE)
        return

    marquer_etat(version, Etat.INGESTION)
    if not version.chunks.exists():
        try:
            ingest_document_version(version)
        except DocumentIngestionError as exc:
            raise taches.ErreurDefinitive(f'Découpage impossible : {exc}') from exc

    marquer_etat(version, Etat.INDEXATION)
    try:
        provider = get_embedding_provider()
    except _ERREURS_FOURNISSEUR as exc:
        raise taches.ErreurDefinitive(f'Fournisseur d’embeddings indisponible : {exc}') from exc
    try:
        persist_document_version_embeddings(version.pk, provider)
    except EmbeddingPersistenceError as exc:
        if not _est_la_plus_recente(version):
            marquer_etat(version, Etat.REMPLACEE)
            return
        raise taches.ErreurDefinitive(f'Indexation impossible : {exc}') from exc

    marquer_etat(version, Etat.PRETE)
    _journaliser(version, 'index', DocumentAccessAudit.Result.ALLOWED)


def preparation_en_echec(parametres, message):
    """Final failure of the task: the version is marked ``echec``."""
    version = DocumentVersion.objects.select_related('document').filter(
        pk=parametres.get('version_id')
    ).first()
    if version is None or version.etat_traitement in (Etat.PRETE, Etat.REMPLACEE):
        return
    marquer_etat(version, Etat.ECHEC, message)
    _journaliser(version, 'index_failed', DocumentAccessAudit.Result.DENIED)


def enregistrer_taches():
    taches.enregistrer(TACHE_PREPARER_VERSION, preparer_version, en_echec=preparation_en_echec)
    # The worker drops the cached embedding model when it is idle.
    taches.enregistrer_liberation(reset_embedding_provider_cache)
