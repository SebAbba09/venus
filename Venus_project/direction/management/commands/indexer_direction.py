"""Index, in one run, every active document of the assistant's corpus.

Covers the règlement intérieur and the documents generated from published
decisions and events.  For each one the current version is indexed with
``persist_document_version_embeddings``, which reuses the embeddings already
computed: running the command again is harmless.  It needs PostgreSQL with
pgvector and the exact Qwen3 profile, like ``index_document_embeddings``.

Versions without chunks (a règlement uploaded but not yet ingested) are
listed and skipped: run ``ingest_document_version`` for them first.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils import timezone

from knowledge.access import record_document_event
from knowledge.embedding_service import (
    EmbeddingPersistenceError,
    persist_document_version_embeddings,
)
from knowledge.embeddings import get_embedding_provider
from knowledge.models import IN_SCOPE_NATURES, Document, DocumentAccessAudit, DocumentVersion


class Command(BaseCommand):
    help = (
        'Indexe la version courante de chaque document actif du périmètre '
        '(règlement, décisions, événements).'
    )

    def handle(self, *args, **options):
        try:
            provider = get_embedding_provider()
        except (ValueError, TypeError, ImportError) as exc:
            raise CommandError(f'Fournisseur d’embeddings indisponible : {exc}') from exc

        documents = (
            Document.objects
            .filter(status=Document.Status.ACTIVE, nature__in=IN_SCOPE_NATURES)
            .order_by('nature', 'pk')
        )
        total = created = reused = failed = skipped = 0
        for document in documents:
            version = document.versions.order_by('-version_number', '-pk').first()
            if version is None or not version.chunks.exists():
                skipped += 1
                self.stdout.write(self.style.WARNING(
                    f'Document {document.pk} ({document.get_nature_display()}) : '
                    'aucun fragment, ingestion à faire.'
                ))
                continue
            try:
                stats = persist_document_version_embeddings(version.pk, provider)
            except (EmbeddingPersistenceError, ValueError, RuntimeError, DatabaseError) as exc:
                failed += 1
                self.stderr.write(f'Document {document.pk} : échec ({exc}).')
                try:
                    record_document_event(None, document, 'index_failed',
                                          DocumentAccessAudit.Result.DENIED)
                except DatabaseError:
                    pass
                continue
            total += stats['total']
            created += stats['created']
            reused += stats['reused']
            # The version is now usable by the assistant (knowledge.traitement).
            DocumentVersion.objects.filter(pk=version.pk).update(
                etat_traitement=DocumentVersion.EtatTraitement.PRETE,
                erreur_traitement='',
                etat_modifie_le=timezone.now(),
            )
            try:
                record_document_event(None, document, 'index',
                                      DocumentAccessAudit.Result.ALLOWED)
            except DatabaseError:
                pass

        self.stdout.write(
            f'Fragments : {total} (créés {created}, réutilisés {reused}) ; '
            f'documents sans fragment : {skipped} ; échecs : {failed}.'
        )
        if failed:
            raise CommandError(f'{failed} document(s) non indexé(s).')
