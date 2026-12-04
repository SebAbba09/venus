import hashlib
import math
import numbers

from django.db import IntegrityError, connection, transaction

from .models import ChunkEmbedding, Document, DocumentChunk, DocumentVersion


PIPELINE_VERSION = 'qwen3-doc-v1'
IDENTITY_CONSTRAINT = 'uniq_chunk_embedding_source_with_provider'
QWEN3_PROVIDER = 'qwen3'
QWEN3_MODEL_NAME = 'Qwen/Qwen3-Embedding-0.6B'
QWEN3_MODEL_REVISION = '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
QWEN3_DIMENSION = 1024


class EmbeddingPersistenceError(RuntimeError):
    pass


def storage_dimension():
    dimension = ChunkEmbedding._meta.get_field('embedding').dimensions
    if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
        raise EmbeddingPersistenceError(
            'The ChunkEmbedding embedding field has no valid dimension.'
        )
    return dimension


def validate_vector(values, dimension):
    if isinstance(values, (str, bytes)):
        raise ValueError('Embedding must be a numeric sequence.')
    try:
        vector = list(values)
    except TypeError as exc:
        raise ValueError('Embedding must be a numeric sequence.') from exc
    if len(vector) != dimension:
        raise ValueError(f'Expected {dimension} values, got {len(vector)}.')

    result = []
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise ValueError('Embedding values must be numeric.')
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('Embedding values must be finite.')
        result.append(number)

    norm = math.hypot(*result)
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError('Embedding vector must have a positive finite norm.')
    if not math.isclose(norm, 1.0, rel_tol=1e-5, abs_tol=1e-5):
        raise ValueError('Embedding vector must be L2-normalized.')
    return result


def _content_hash(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def _check_backend_and_extension():
    if connection.vendor == 'sqlite':
        raise EmbeddingPersistenceError(
            'Embedding persistence requires PostgreSQL; SQLite is not supported.'
        )
    if connection.vendor != 'postgresql':
        raise EmbeddingPersistenceError(
            f'Unsupported embedding database backend: {connection.vendor}.'
        )
    with connection.cursor() as cursor:
        cursor.execute(
            'SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = %s)',
            ['vector'],
        )
        if not cursor.fetchone()[0]:
            raise EmbeddingPersistenceError(
                "PostgreSQL extension 'vector' is not installed."
            )


def _identity_rows(chunk_id, identity, for_update=False):
    queryset = ChunkEmbedding.objects.filter(
        chunk_id=chunk_id,
        embedding_provider=identity['embedding_provider'],
        model_name=identity['model_name'],
        model_revision=identity['model_revision'],
        content_sha256=identity['content_sha256'],
        pipeline_version=identity['pipeline_version'],
    ).order_by('pk')
    if for_update:
        queryset = queryset.select_for_update()
    return list(queryset)


def _validate_existing(row, chunk, identity, dimension):
    if (
        row.chunk_id != chunk.pk
        or row.embedding_provider != identity['embedding_provider']
        or row.model_name != identity['model_name']
        or row.model_revision != identity['model_revision']
        or row.content_sha256 != identity['content_sha256']
        or row.pipeline_version != identity['pipeline_version']
        or row.content_sha256 != chunk.content_sha256
        or row.content_sha256 != _content_hash(chunk.content)
    ):
        raise EmbeddingPersistenceError(
            f'Embedding {row.pk} does not match the current chunk identity.'
        )
    try:
        validate_vector(row.embedding, dimension)
    except (TypeError, ValueError) as exc:
        raise EmbeddingPersistenceError(
            f'Existing embedding {row.pk} is invalid: {exc}'
        ) from exc


def _constraint_name(error):
    cause = error.__cause__ or error.__context__
    return getattr(getattr(cause, 'diag', None), 'constraint_name', None)


def _current_version_id(document_id):
    return (
        DocumentVersion.objects.filter(document_id=document_id)
        .order_by('-version_number', '-pk')
        .values_list('pk', flat=True)
        .first()
    )


def _validate_qwen3_provider(provider, dimension):
    if getattr(provider, 'supports_persistence', False) is not True:
        raise EmbeddingPersistenceError(
            f'Provider {getattr(provider, "provider_name", "unknown")} '
            'does not support persistence.'
        )

    provider_name = getattr(provider, 'provider_name', None)
    model_name = getattr(provider, 'model_name', None)
    model_revision = getattr(provider, 'model_revision', None)
    provider_dimension = getattr(provider, 'dimension', None)
    if (
        provider_name != QWEN3_PROVIDER
        or model_name != QWEN3_MODEL_NAME
        or model_revision != QWEN3_MODEL_REVISION
        or provider_dimension != QWEN3_DIMENSION
        or dimension != QWEN3_DIMENSION
    ):
        raise EmbeddingPersistenceError(
            'Persistent embeddings require the exact Qwen3 embedding profile.'
        )
    return provider_name, model_name, model_revision


def persist_document_version_embeddings(document_version_id, provider):
    _check_backend_and_extension()
    dimension = storage_dimension()
    provider_name, model_name, model_revision = _validate_qwen3_provider(
        provider,
        dimension,
    )

    try:
        version = DocumentVersion.objects.select_related('document').get(
            pk=document_version_id
        )
    except DocumentVersion.DoesNotExist as exc:
        raise EmbeddingPersistenceError(
            f'Document version {document_version_id} does not exist.'
        ) from exc
    if _current_version_id(version.document_id) != version.pk:
        raise EmbeddingPersistenceError(
            'Refusing to index an old document version.'
        )

    chunks = list(
        DocumentChunk.objects.filter(document_version_id=version.pk).order_by('pk')
    )
    if not chunks:
        raise EmbeddingPersistenceError(
            f'Document version {version.pk} has no chunks to index.'
        )
    if any(
        not isinstance(chunk.content, str) or not chunk.content.strip()
        for chunk in chunks
    ):
        raise EmbeddingPersistenceError(
            f'Document version {version.pk} has chunks without usable text.'
        )

    identities = []
    to_encode = []
    preexisting = set()
    for chunk in chunks:
        content_hash = _content_hash(chunk.content)
        if content_hash != chunk.content_sha256:
            raise EmbeddingPersistenceError(
                f'Chunk {chunk.pk} content hash is inconsistent.'
            )
        identity = {
            'embedding_provider': provider_name,
            'model_name': model_name,
            'model_revision': model_revision,
            'content_sha256': content_hash,
            'pipeline_version': PIPELINE_VERSION,
        }
        rows = _identity_rows(chunk.pk, identity)
        if len(rows) > 1:
            raise EmbeddingPersistenceError(
                f'Multiple compatible embeddings exist for chunk {chunk.pk}.'
            )
        if rows:
            _validate_existing(rows[0], chunk, identity, dimension)
            preexisting.add(chunk.pk)
        else:
            to_encode.append(chunk)
        identities.append((chunk.pk, content_hash, identity))

    try:
        encoded = list(
            provider.embed_documents([chunk.content for chunk in to_encode])
        )
    except TypeError as exc:
        raise EmbeddingPersistenceError(
            'Provider returned an invalid embedding batch.'
        ) from exc
    if len(encoded) != len(to_encode):
        raise EmbeddingPersistenceError(
            'Provider returned a different number of vectors than requested.'
        )
    try:
        vectors = [validate_vector(vector, dimension) for vector in encoded]
    except (TypeError, ValueError) as exc:
        raise EmbeddingPersistenceError(
            f'Provider returned an invalid embedding batch: {exc}'
        ) from exc
    vector_by_chunk = {
        chunk.pk: vector for chunk, vector in zip(to_encode, vectors)
    }

    created = 0
    reused = 0
    with transaction.atomic():
        try:
            Document.objects.select_for_update().get(pk=version.document_id)
        except Document.DoesNotExist as exc:
            raise EmbeddingPersistenceError(
                f'Document {version.document_id} disappeared during encoding.'
            ) from exc
        try:
            DocumentVersion.objects.select_for_update().get(
                pk=version.pk,
                document_id=version.document_id,
            )
        except DocumentVersion.DoesNotExist as exc:
            raise EmbeddingPersistenceError(
                f'Document version {version.pk} disappeared during encoding.'
            ) from exc
        if _current_version_id(version.document_id) != version.pk:
            raise EmbeddingPersistenceError(
                'Document version is no longer current; nothing was persisted.'
            )

        locked_chunks = list(
            DocumentChunk.objects.select_for_update()
            .filter(document_version_id=version.pk)
            .order_by('pk')
        )
        locked_by_id = {chunk.pk: chunk for chunk in locked_chunks}
        if (
            len(locked_chunks) != len(chunks)
            or set(locked_by_id) != {chunk.pk for chunk in chunks}
        ):
            raise EmbeddingPersistenceError(
                'The set of chunks changed during encoding; nothing was persisted.'
            )

        for chunk_id, encoded_hash, identity in identities:
            chunk = locked_by_id.get(chunk_id)
            if chunk is None:
                raise EmbeddingPersistenceError(
                    f'Chunk {chunk_id} disappeared during encoding.'
                )
            actual_hash = _content_hash(chunk.content)
            if actual_hash != chunk.content_sha256 or actual_hash != encoded_hash:
                raise EmbeddingPersistenceError(
                    f'Chunk {chunk_id} changed during encoding; '
                    'nothing was persisted.'
                )

            rows = _identity_rows(chunk_id, identity, for_update=True)
            if len(rows) > 1:
                raise EmbeddingPersistenceError(
                    f'Multiple compatible embeddings exist for chunk {chunk_id}.'
                )
            if chunk_id in preexisting:
                if not rows:
                    raise EmbeddingPersistenceError(
                        f'Embedding for chunk {chunk_id} disappeared; retry.'
                    )
                _validate_existing(rows[0], chunk, identity, dimension)
                reused += 1
                continue
            if rows:
                _validate_existing(rows[0], chunk, identity, dimension)
                reused += 1
                continue

            try:
                with transaction.atomic():
                    ChunkEmbedding.objects.create(
                        chunk=chunk,
                        embedding=vector_by_chunk[chunk_id],
                        **identity,
                    )
            except IntegrityError as exc:
                if _constraint_name(exc) != IDENTITY_CONSTRAINT:
                    raise
                conflict_rows = _identity_rows(
                    chunk_id,
                    identity,
                    for_update=True,
                )
                if len(conflict_rows) != 1:
                    raise
                _validate_existing(
                    conflict_rows[0],
                    chunk,
                    identity,
                    dimension,
                )
                reused += 1
            else:
                created += 1

    return {'total': len(chunks), 'created': created, 'reused': reused}
