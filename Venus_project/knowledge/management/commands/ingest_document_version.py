import inspect

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from knowledge.access import record_document_event
from knowledge.models import DocumentAccessAudit, DocumentVersion
from knowledge.services import DocumentIngestionError, ingest_document_version

# Defaults are read from the service signature so that the command can never
# drift from the application configuration (800/120 at the time of writing).
_SERVICE_PARAMETERS = inspect.signature(ingest_document_version).parameters
DEFAULT_CHUNK_SIZE = _SERVICE_PARAMETERS['chunk_size'].default
DEFAULT_OVERLAP = _SERVICE_PARAMETERS['overlap'].default
TOKENIZER_NAME = 'WhitespaceTokenCounter'


def _current_version_id(document_id):
    """Use the same deterministic ordering as embedding persistence."""
    return (
        DocumentVersion.objects
        .filter(document_id=document_id)
        .order_by('-version_number', '-pk')
        .values_list('pk', flat=True)
        .first()
    )


def _validated_chunking(chunk_size, overlap):
    """Effective (chunk_size, overlap); refused before any database access."""
    chunk_size = DEFAULT_CHUNK_SIZE if chunk_size is None else chunk_size
    overlap = DEFAULT_OVERLAP if overlap is None else overlap
    if chunk_size <= 0:
        raise CommandError('--chunk-size must be a positive integer.')
    if overlap < 0:
        raise CommandError('--overlap cannot be negative.')
    if overlap >= chunk_size:
        raise CommandError('--overlap must be smaller than --chunk-size.')
    return chunk_size, overlap


def _record_cli_event(document, action, result):
    """CLI operations have no request user: the event is recorded with
    user=None so that ingestion appears in the audit trail.  A database
    failure while auditing must not hide the command's own outcome."""
    try:
        record_document_event(None, document, action=action, result=result)
    except DatabaseError:
        pass


class Command(BaseCommand):
    help = (
        'Extract text and create chunks for the current version of a document.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--document-version-id', type=int, required=True)
        parser.add_argument(
            '--chunk-size',
            type=int,
            default=None,
            help=(
                'Optional chunk size in whitespace tokens '
                f'(default: {DEFAULT_CHUNK_SIZE}).'
            ),
        )
        parser.add_argument(
            '--overlap',
            type=int,
            default=None,
            help=(
                'Optional overlap in whitespace tokens, smaller than the '
                f'chunk size (default: {DEFAULT_OVERLAP}).'
            ),
        )

    def handle(self, *args, **options):
        version_id = options['document_version_id']
        chunk_size, overlap = _validated_chunking(
            options.get('chunk_size'),
            options.get('overlap'),
        )

        try:
            version = DocumentVersion.objects.select_related('document').get(
                pk=version_id
            )
        except DocumentVersion.DoesNotExist as exc:
            raise CommandError(
                f'Document version {version_id} does not exist.'
            ) from exc

        if _current_version_id(version.document_id) != version.pk:
            raise CommandError(
                'Refusing to ingest an old document version.'
            )

        had_existing_chunks = version.chunks.exists()

        try:
            chunks = ingest_document_version(
                version,
                chunk_size=chunk_size,
                overlap=overlap,
            )
        except (DocumentIngestionError, DatabaseError) as exc:
            _record_cli_event(version.document, 'ingest_failed', DocumentAccessAudit.Result.DENIED)
            raise CommandError(str(exc)) from exc

        if _current_version_id(version.document_id) != version.pk:
            raise CommandError(
                'A newer document version was created during ingestion; '
                'the ingested version is no longer current.'
            )

        _record_cli_event(version.document, 'ingest', DocumentAccessAudit.Result.ALLOWED)
        self.stdout.write(f'Document version: {version.pk}')
        self.stdout.write(f'Chunks created: {len(chunks)}')
        self.stdout.write(
            f'Chunking: chunk_size={chunk_size} overlap={overlap} '
            f'tokenizer={TOKENIZER_NAME}'
        )
        if had_existing_chunks:
            self.stdout.write(self.style.WARNING(
                'Existing chunks were replaced. Re-run '
                'index_document_embeddings for this version before '
                'publication or republication.'
            ))
