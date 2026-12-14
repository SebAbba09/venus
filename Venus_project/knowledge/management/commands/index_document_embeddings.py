from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils import timezone

from knowledge.embedding_service import (
    PIPELINE_VERSION,
    EmbeddingPersistenceError,
    persist_document_version_embeddings,
)
from knowledge.access import record_document_event
from knowledge.embeddings import get_embedding_provider
from knowledge.models import DocumentAccessAudit, DocumentVersion
from knowledge.qwen_embeddings import EmbeddingModelUnavailableError


def _record_cli_event(document_version_id, action, result):
    """Audit a CLI indexing run (user=None); never masks the command result."""
    try:
        version = (
            DocumentVersion.objects.select_related('document')
            .filter(pk=document_version_id)
            .first()
        )
        record_document_event(
            None,
            version.document if version else None,
            action=action,
            result=result,
        )
    except DatabaseError:
        pass


class Command(BaseCommand):
    help = 'Persist embeddings for chunks of a current document version.'

    def add_arguments(self, parser):
        parser.add_argument('--document-version-id', type=int, required=True)

    def handle(self, *args, **options):
        try:
            provider = get_embedding_provider()
            self.stdout.write(f'Provider: {provider.provider_name}')
            self.stdout.write(f'Model name: {provider.model_name or "(none)"}')
            self.stdout.write(
                f'Model revision: {provider.model_revision or "(none)"}'
            )
            self.stdout.write(f'Pipeline version: {PIPELINE_VERSION}')
            stats = persist_document_version_embeddings(
                options['document_version_id'],
                provider,
            )
        except (
            ValueError,
            RuntimeError,
            DatabaseError,
        ) as exc:
            _record_cli_event(
                options['document_version_id'],
                'index_failed',
                DocumentAccessAudit.Result.DENIED,
            )
            raise CommandError(str(exc)) from exc

        _record_cli_event(
            options['document_version_id'],
            'index',
            DocumentAccessAudit.Result.ALLOWED,
        )
        # The version is now usable by the assistant (knowledge.traitement).
        DocumentVersion.objects.filter(pk=options['document_version_id']).update(
            etat_traitement=DocumentVersion.EtatTraitement.PRETE,
            erreur_traitement='',
            etat_modifie_le=timezone.now(),
        )

        self.stdout.write(f'Total: {stats["total"]}')
        self.stdout.write(f'Created: {stats["created"]}')
        self.stdout.write(f'Reused: {stats["reused"]}')
