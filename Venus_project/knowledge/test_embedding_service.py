import math
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, IntegrityError, connection
from django.test import SimpleTestCase, TestCase

from . import embedding_service
from .embedding_service import (
    PIPELINE_VERSION,
    EmbeddingPersistenceError,
    persist_document_version_embeddings,
    storage_dimension,
    validate_vector,
)
from .embeddings import StubEmbeddingProvider
from .models import Category, ChunkEmbedding, Document, DocumentChunk, DocumentVersion


class VectorValidationTests(SimpleTestCase):
    def test_dimension_is_read_from_model_field(self):
        self.assertEqual(
            storage_dimension(),
            ChunkEmbedding._meta.get_field('embedding').dimensions,
        )

    def test_unit_vector_is_accepted(self):
        self.assertEqual(validate_vector([1.0, 0.0], 2), [1.0, 0.0])

    def test_invalid_vectors_are_rejected(self):
        for vector in (
            [1.0],
            ['1.0', 0.0],
            [True, 0.0],
            [2.0, 0.0],
            [float('nan'), 0.0],
            [float('inf'), 0.0],
            [0.0, 0.0],
        ):
            with self.subTest(vector=vector):
                with self.assertRaises(ValueError):
                    validate_vector(vector, 2)


class SQLitePersistenceTests(TestCase):
    def test_sqlite_is_refused(self):
        if connection.vendor != 'sqlite':
            self.skipTest('SQLite-specific test.')
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'SQLite is not supported',
        ):
            persist_document_version_embeddings(1, FakePersistentProvider())


class DocumentChunkWriteGuardTests(TestCase):
    def setUp(self):
        category = Category.objects.create(
            name='DEMO - Chunk write guard',
            slug='demo-chunk-write-guard',
        )
        document = Document.objects.create(
            title='DEMO - Chunk write guard',
            category=category,
        )
        version = DocumentVersion.objects.create(
            document=document,
            version_number=1,
            file='demo-write-guard.txt',
            original_filename='demo-write-guard.txt',
            checksum='d' * 64,
        )
        self.chunk = DocumentChunk.objects.create(
            document_version=version,
            chunk_index=0,
            content='DEMO - Texte initial.',
        )

    def test_save_rejects_hash_only_update(self):
        original_hash = self.chunk.content_sha256
        self.chunk.content_sha256 = 'a' * 64

        with self.assertRaisesMessage(
            ValueError,
            'cannot be updated without saving content',
        ):
            self.chunk.save(update_fields=('content_sha256',))

        self.chunk.refresh_from_db()
        self.assertEqual(self.chunk.content_sha256, original_hash)

    def test_queryset_update_and_bulk_update_reject_content_and_hash_changes(self):
        original_content = self.chunk.content
        original_hash = self.chunk.content_sha256
        for field, value in (
            ('content', 'DEMO - Texte modifié.'),
            ('content_sha256', 'a' * 64),
        ):
            with self.subTest(field=field):
                with self.assertRaisesMessage(
                    ValueError,
                    'must be updated through save()',
                ):
                    DocumentChunk.objects.filter(pk=self.chunk.pk).update(
                        **{field: value}
                    )
                self.chunk.refresh_from_db()
                setattr(self.chunk, field, value)
                with self.assertRaisesMessage(
                    ValueError,
                    'must be updated through save()',
                ):
                    DocumentChunk.objects.bulk_update([self.chunk], [field])
        self.chunk.refresh_from_db()
        self.assertEqual(self.chunk.content, original_content)
        self.assertEqual(self.chunk.content_sha256, original_hash)


@skipUnless(
    connection.vendor == 'postgresql',
    'Requires PostgreSQL and pgvector.',
)
class EmbeddingServicePostgreSQLTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = %s)',
                ['vector'],
            )
            if not cursor.fetchone()[0]:
                raise RuntimeError(
                    "The PostgreSQL test database requires the 'vector' extension."
                )

    def setUp(self):
        category = Category.objects.create(
            name='DEMO - Embedding service',
            slug='demo-embedding-service',
        )
        self.document = Document.objects.create(
            title='DEMO - Embedding service',
            category=category,
        )
        self.version = self.create_version(1)
        self.chunk = self.create_chunk(
            self.version,
            0,
            'DEMO - Texte de test.',
        )
        self.provider = FakeQwen3PersistentProvider()

    def create_version(self, number):
        return DocumentVersion.objects.create(
            document=self.document,
            version_number=number,
            file=f'demo-v{number}.txt',
            original_filename=f'demo-v{number}.txt',
            checksum='d' * 64,
        )

    def create_chunk(self, version, index, content):
        return DocumentChunk.objects.create(
            document_version=version,
            chunk_index=index,
            content=content,
        )

    def index(self):
        return persist_document_version_embeddings(
            self.version.pk,
            self.provider,
        )

    def test_pgvector_absence_is_explicit(self):
        cursor_context = MagicMock()
        cursor_context.__enter__.return_value.fetchone.return_value = (False,)
        with patch.object(
            embedding_service.connection,
            'cursor',
            return_value=cursor_context,
        ):
            with self.assertRaisesMessage(
                EmbeddingPersistenceError,
                "extension 'vector' is not installed",
            ):
                embedding_service._check_backend_and_extension()

    def test_stub_is_refused(self):
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'does not support persistence',
        ):
            persist_document_version_embeddings(
                self.version.pk,
                StubEmbeddingProvider(),
            )

    def test_missing_provider_metadata_is_refused(self):
        self.provider.model_revision = ''
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'exact Qwen3 embedding profile',
        ):
            self.index()

    def test_non_qwen_provider_is_refused(self):
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'exact Qwen3 embedding profile',
        ):
            persist_document_version_embeddings(
                self.version.pk,
                FakePersistentProvider(),
            )

    def test_incorrect_model_is_refused(self):
        self.provider.model_name = 'Qwen/Qwen3-Embedding-4B'
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'exact Qwen3 embedding profile',
        ):
            self.index()

    def test_incorrect_revision_is_refused(self):
        self.provider.model_revision = '0' * 40
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'exact Qwen3 embedding profile',
        ):
            self.index()

    def test_incorrect_dimension_is_refused(self):
        self.provider.dimension = 512
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'exact Qwen3 embedding profile',
        ):
            self.index()

    def test_old_version_is_refused(self):
        self.create_version(2)
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'old document version',
        ):
            self.index()

    def test_current_draft_and_inactive_versions_are_accepted(self):
        for status in (Document.Status.DRAFT, Document.Status.INACTIVE):
            with self.subTest(status=status):
                self.document.status = status
                self.document.save(update_fields=('status',))
                self.assertEqual(self.index()['total'], 1)
                ChunkEmbedding.objects.filter(chunk=self.chunk).delete()

    def test_version_without_chunks_is_refused(self):
        self.chunk.delete()
        with self.assertRaisesMessage(EmbeddingPersistenceError, 'no chunks'):
            self.index()

    def test_inconsistent_chunk_hash_is_refused_before_encoding(self):
        table = connection.ops.quote_name(DocumentChunk._meta.db_table)
        pk_column = connection.ops.quote_name(DocumentChunk._meta.pk.column)
        with connection.cursor() as cursor:
            cursor.execute(
                f'UPDATE {table} SET content_sha256 = %s WHERE {pk_column} = %s',
                ['a' * 64, self.chunk.pk],
            )

        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'content hash is inconsistent',
        ):
            self.index()
        self.provider.assert_not_called()

    def test_other_identity_is_not_reused(self):
        ChunkEmbedding.objects.create(
            chunk=self.chunk,
            embedding=self.provider.vector(),
            embedding_provider='demo',
            model_name='other-model',
            model_revision='other-revision',
            content_sha256=self.chunk.content_sha256,
            pipeline_version=PIPELINE_VERSION,
        )
        self.assertEqual(
            self.index(),
            {'total': 1, 'created': 1, 'reused': 0},
        )
        self.assertEqual(
            ChunkEmbedding.objects.filter(chunk=self.chunk).count(),
            2,
        )

    def test_existing_embedding_is_validated_and_reused(self):
        self.assertEqual(self.index(), {'total': 1, 'created': 1, 'reused': 0})
        row = ChunkEmbedding.objects.get(chunk=self.chunk)
        row.refresh_from_db()
        self.assertEqual(len(row.embedding), 1024)
        self.assertTrue(math.isclose(
            math.sqrt(sum(value * value for value in row.embedding)),
            1.0,
            abs_tol=1e-5,
        ))
        self.assertEqual(self.index(), {'total': 1, 'created': 0, 'reused': 1})

    def test_reindex_after_content_change_preserves_unchanged_chunk_embedding(self):
        unchanged_chunk = self.create_chunk(
            self.version,
            1,
            'DEMO - Chunk inchangé.',
        )
        self.assertEqual(
            self.index(),
            {'total': 2, 'created': 2, 'reused': 0},
        )
        changed_embedding = ChunkEmbedding.objects.get(chunk=self.chunk)
        unchanged_embedding = ChunkEmbedding.objects.get(chunk=unchanged_chunk)

        self.chunk.content = 'DEMO - Contenu modifié.'
        self.chunk.save(update_fields=('content',))

        self.assertFalse(
            ChunkEmbedding.objects.filter(pk=changed_embedding.pk).exists()
        )
        self.assertTrue(
            ChunkEmbedding.objects.filter(pk=unchanged_embedding.pk).exists()
        )
        self.assertEqual(
            self.index(),
            {'total': 2, 'created': 1, 'reused': 1},
        )
        self.assertEqual(
            ChunkEmbedding.objects.filter(chunk=self.chunk).count(),
            1,
        )
        self.assertEqual(
            ChunkEmbedding.objects.get(chunk=self.chunk).content_sha256,
            self.chunk.content_sha256,
        )
        self.assertEqual(
            ChunkEmbedding.objects.get(chunk=unchanged_chunk).pk,
            unchanged_embedding.pk,
        )

    def test_existing_zero_vector_is_rejected_without_overwrite(self):
        row = ChunkEmbedding.objects.create(
            chunk=self.chunk,
            embedding=[0.0] * 1024,
            embedding_provider='qwen3',
            model_name=self.provider.model_name,
            model_revision=self.provider.model_revision,
            content_sha256=self.chunk.content_sha256,
            pipeline_version=PIPELINE_VERSION,
        )
        with self.assertRaisesMessage(EmbeddingPersistenceError, 'is invalid'):
            self.index()
        row.refresh_from_db()
        self.assertEqual(row.embedding, [0.0] * 1024)

    def test_invalid_batch_inserts_nothing(self):
        self.create_chunk(self.version, 1, 'DEMO - Second chunk.')
        self.provider.vectors = [
            self.provider.vector(),
            [float('nan')] + [0.0] * 1023,
        ]
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'invalid embedding batch',
        ):
            self.index()
        self.assertEqual(ChunkEmbedding.objects.count(), 0)

    def test_chunk_change_during_encoding_is_rejected(self):
        def mutate(_texts):
            self.chunk.content = 'DEMO - modified text'
            self.chunk.save(update_fields=('content',))
        self.provider.on_encode = mutate
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'changed during encoding',
        ):
            self.index()
        self.assertEqual(ChunkEmbedding.objects.count(), 0)

    def test_chunk_disappearance_during_encoding_is_rejected(self):
        self.provider.on_encode = lambda _texts: self.chunk.delete()
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'set of chunks changed',
        ):
            self.index()

    def test_version_disappearance_during_encoding_is_rejected(self):
        self.provider.on_encode = lambda _texts: self.version.delete()
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'disappeared during encoding',
        ):
            self.index()

    def test_new_version_during_encoding_invalidates_batch(self):
        self.provider.on_encode = lambda _texts: self.create_version(2)
        with self.assertRaisesMessage(
            EmbeddingPersistenceError,
            'no longer current',
        ):
            self.index()
        self.assertEqual(ChunkEmbedding.objects.count(), 0)

    def test_unrelated_integrity_error_is_not_swallowed(self):
        error = IntegrityError('unrelated')
        cause = Exception('database driver error')
        cause.diag = SimpleNamespace(constraint_name='another_constraint')
        error.__cause__ = cause
        with patch.object(ChunkEmbedding.objects, 'create', side_effect=error):
            with self.assertRaises(IntegrityError):
                self.index()


class FakePersistentProvider:
    provider_name = 'fake'
    model_name = 'fake-model'
    model_revision = 'fake-revision'
    dimension = 1024
    supports_persistence = True

    def __init__(self):
        self.vectors = None
        self.on_encode = None
        self.calls = 0

    @staticmethod
    def vector():
        return [1.0] + [0.0] * 1023

    def assert_not_called(self):
        if self.calls:
            raise AssertionError('Provider should not have been called.')

    def embed_documents(self, texts):
        self.calls += 1
        if self.on_encode is not None:
            self.on_encode(texts)
        if self.vectors is not None:
            return self.vectors
        return [self.vector() for _ in texts]

    def embed_queries(self, texts):
        return self.embed_documents(texts)


class FakeQwen3PersistentProvider(FakePersistentProvider):
    provider_name = 'qwen3'
    model_name = 'Qwen/Qwen3-Embedding-0.6B'
    model_revision = '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
    dimension = 1024


class IndexDocumentEmbeddingsCommandTests(TestCase):
    def setUp(self):
        category = Category.objects.create(
            name='DEMO - Index command',
            slug='demo-index-command',
        )
        self.document = Document.objects.create(
            title='DEMO - Index command',
            category=category,
            status=Document.Status.DRAFT,
        )
        self.version = DocumentVersion.objects.create(
            document=self.document,
            version_number=1,
            file='demo-command.txt',
            original_filename='demo-command.txt',
            checksum='d' * 64,
        )
        self.chunk = DocumentChunk.objects.create(
            document_version=self.version,
            chunk_index=0,
            content='DEMO - Command chunk.',
        )

    def test_document_version_option_is_required(self):
        with self.assertRaises(CommandError):
            call_command('index_document_embeddings')

    def test_success_reports_identity_and_statistics_without_status_change(self):
        provider = FakePersistentProvider()
        with (
            patch(
                'knowledge.management.commands.index_document_embeddings.'
                'get_embedding_provider',
                return_value=provider,
            ),
            patch(
                'knowledge.management.commands.index_document_embeddings.'
                'persist_document_version_embeddings',
                return_value={'total': 1, 'created': 1, 'reused': 0},
            ),
        ):
            from io import StringIO
            output = StringIO()
            call_command(
                'index_document_embeddings',
                document_version_id=self.version.pk,
                stdout=output,
            )
        for expected in (
            'Provider: fake',
            'Model name: fake-model',
            'Model revision: fake-revision',
            'Pipeline version: qwen3-doc-v1',
            'Total: 1',
            'Created: 1',
            'Reused: 0',
        ):
            self.assertIn(expected, output.getvalue())
        self.document.refresh_from_db()
        self.assertEqual(self.document.status, Document.Status.DRAFT)

    def test_persistence_error_is_converted_to_command_error(self):
        with (
            patch(
                'knowledge.management.commands.index_document_embeddings.'
                'get_embedding_provider',
                return_value=FakePersistentProvider(),
            ),
            patch(
                'knowledge.management.commands.index_document_embeddings.'
                'persist_document_version_embeddings',
                side_effect=EmbeddingPersistenceError('persistence failed'),
            ),
        ):
            with self.assertRaisesMessage(CommandError, 'persistence failed'):
                call_command(
                    'index_document_embeddings',
                    document_version_id=self.version.pk,
                )
