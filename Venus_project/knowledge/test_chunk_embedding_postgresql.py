import hashlib
from unittest import skipUnless

from django.db import DataError, IntegrityError, connection, transaction
from django.test import TestCase

from .models import (
    Category,
    ChunkEmbedding,
    Document,
    DocumentChunk,
    DocumentVersion,
)


@skipUnless(
    connection.vendor == 'postgresql',
    'This test requires PostgreSQL with pgvector installed.',
)
class ChunkEmbeddingPostgreSQLTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT EXISTS ('
                'SELECT 1 FROM pg_extension WHERE extname = %s'
                ')',
                ['vector'],
            )
            extension_installed = cursor.fetchone()[0]

        if not extension_installed:
            raise RuntimeError(
                "The PostgreSQL test database must have the 'vector' "
                'extension provisioned before running these tests.'
            )

    def setUp(self):
        category = Category.objects.create(
            name='DEMO - Vector tests',
            slug='demo-vector-tests',
        )
        document = Document.objects.create(
            title='DEMO - Vector test document',
            category=category,
            status=Document.Status.ACTIVE,
        )
        version = DocumentVersion.objects.create(
            document=document,
            version_number=1,
            file='vector-fixture.txt',
            original_filename='vector-fixture.txt',
            checksum='d' * 64,
        )
        self.chunk = DocumentChunk.objects.create(
            document_version=version,
            chunk_index=0,
            content='Texte de test',
        )

    def create_embedding(self, **overrides):
        values = {
            'chunk': self.chunk,
            'embedding': [1.0] + [0.0] * 1023,
            'embedding_provider': 'demo',
            'model_name': 'DEMO - test model',
            'model_revision': 'test-revision',
            'content_sha256': self.chunk.content_sha256,
            'pipeline_version': 'test-pipeline-v1',
        }
        values.update(overrides)
        return ChunkEmbedding.objects.create(**values)

    def test_vector_persists_with_1024_dimensions(self):
        embedding = self.create_embedding()
        embedding.refresh_from_db()

        self.assertEqual(len(embedding.embedding), 1024)

    def test_postgresql_rejects_vector_with_wrong_dimension(self):
        with self.assertRaises(DataError):
            with transaction.atomic():
                self.create_embedding(embedding=[1.0, 0.0])

    def test_unique_source_constraint_rejects_duplicate_tuple(self):
        self.create_embedding()

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_embedding()

    def test_unique_source_constraint_allows_distinct_source_fields(self):
        self.create_embedding()
        self.create_embedding(model_name='DEMO - another model')
        self.create_embedding(model_revision='another-revision')
        self.create_embedding(content_sha256='a' * 64)
        self.create_embedding(pipeline_version='another-pipeline')
        self.create_embedding(embedding_provider='another-provider')

        another_chunk = DocumentChunk.objects.create(
            document_version=self.chunk.document_version,
            chunk_index=1,
            content='Autre texte de test',
        )
        self.create_embedding(
            chunk=another_chunk,
            content_sha256=another_chunk.content_sha256,
        )

    def test_unique_source_constraint_distinguishes_providers(self):
        first = self.create_embedding(embedding_provider='demo')
        second = self.create_embedding(embedding_provider='other-provider')

        self.assertNotEqual(first.pk, second.pk)

    def test_save_recalculates_hash_and_invalidates_changed_chunk_embeddings(self):
        embedding = self.create_embedding()
        another_chunk = DocumentChunk.objects.create(
            document_version=self.chunk.document_version,
            chunk_index=1,
            content='Texte inchangé',
        )
        another_embedding = self.create_embedding(
            chunk=another_chunk,
            content_sha256=another_chunk.content_sha256,
        )

        new_content = 'Nouveau contenu'
        self.chunk.content = new_content
        self.chunk.save()
        self.chunk.refresh_from_db()

        self.assertEqual(
            self.chunk.content_sha256,
            hashlib.sha256(new_content.encode('utf-8')).hexdigest(),
        )
        self.assertFalse(
            ChunkEmbedding.objects.filter(pk=embedding.pk).exists()
        )
        self.assertTrue(
            ChunkEmbedding.objects.filter(pk=another_embedding.pk).exists()
        )

    def test_update_fields_content_recalculates_hash_and_invalidates_embedding(self):
        embedding = self.create_embedding()
        new_content = 'Nouveau contenu via update_fields'

        self.chunk.content = new_content
        self.chunk.save(update_fields=('content',))
        self.chunk.refresh_from_db()

        self.assertEqual(
            self.chunk.content_sha256,
            hashlib.sha256(new_content.encode('utf-8')).hexdigest(),
        )
        self.assertFalse(
            ChunkEmbedding.objects.filter(pk=embedding.pk).exists()
        )
