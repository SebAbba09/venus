import hashlib
import unittest
from copy import deepcopy

from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder


class ChunkEmbeddingMigrationTests(unittest.TestCase):
    """Exercise 0003 and 0004 on an isolated, disposable SQLite database.

    The normal test database is already at the latest migration, so attempting
    to migrate it back to 0003 would correctly hit 0004's irreversible reverse
    callback. This isolated database starts at 0002 instead, allowing the
    forward migration to be tested without weakening that contract.

    unittest.TestCase avoids SimpleTestCase database guards. Do not declare
    databases: DiscoverRunner would then prepare the default test database.
    """

    database_alias = 'a1_provider_identity_migration'
    migrate_from = [('knowledge', '0002_document_access_policy')]
    migrate_to = [('knowledge', '0004_chunk_embedding_provider')]

    def setUp(self):
        self.connection = None
        self._alias_inserted = False
        super().setUp()
        self.addCleanup(self.close_isolated_database)

        if self.database_alias in connections.databases:
            raise RuntimeError(
                f'Isolated migration database alias already exists: '
                f'{self.database_alias}.'
            )
        if hasattr(connections._connections, self.database_alias):
            raise RuntimeError(
                f'Isolated migration database wrapper already exists: '
                f'{self.database_alias}.'
            )

        configuration = deepcopy(connections.databases['default'])
        configuration.update({
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
            'OPTIONS': {},
            'USER': '',
            'PASSWORD': '',
            'HOST': '',
            'PORT': '',
            'TEST': {},
        })
        connections.databases[self.database_alias] = configuration
        self._alias_inserted = True
        self.connection = connections[self.database_alias]

        self._migrate(self.migrate_from)
        old_apps = self._apps_at(self.migrate_from)
        Category = old_apps.get_model('knowledge', 'Category')
        Document = old_apps.get_model('knowledge', 'Document')
        DocumentVersion = old_apps.get_model('knowledge', 'DocumentVersion')
        DocumentChunk = old_apps.get_model('knowledge', 'DocumentChunk')

        category = Category.objects.using(self.database_alias).create(
            name='DEMO - Migration hash',
            slug='demo-migration-hash',
        )
        document = Document.objects.using(self.database_alias).create(
            title='DEMO - Migration hash document',
            category=category,
        )
        version = DocumentVersion.objects.using(self.database_alias).create(
            document=document,
            version_number=1,
            file='migration-fixture.txt',
            original_filename='migration-fixture.txt',
        )
        self.content = 'Contenu historique exact\n'
        chunk = DocumentChunk.objects.using(self.database_alias).create(
            document_version=version,
            chunk_index=0,
            content=self.content,
        )
        self.chunk_pk = chunk.pk
        self.content_sha256 = hashlib.sha256(
            self.content.encode('utf-8')
        ).hexdigest()

        self._migrate([('knowledge', '0003_chunk_embedding')])
        apps_0003 = self._apps_at([('knowledge', '0003_chunk_embedding')])
        ChunkEmbedding = apps_0003.get_model('knowledge', 'ChunkEmbedding')
        self.vector = [1.0] + [0.0] * 1023
        ChunkEmbedding.objects.using(self.database_alias).create(
            chunk_id=self.chunk_pk,
            embedding=self.vector,
            model_name='Qwen/Qwen3-Embedding-0.6B',
            model_revision='97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3',
            content_sha256=self.content_sha256,
            pipeline_version='qwen3-doc-v1',
        )

        self._migrate(self.migrate_to)

    def close_isolated_database(self):
        connection = self.connection
        self.connection = None

        try:
            if connection is not None:
                BaseDatabaseWrapper.close(connection)
        finally:
            if self._alias_inserted:
                try:
                    if hasattr(connections._connections, self.database_alias):
                        delattr(
                            connections._connections,
                            self.database_alias,
                        )
                finally:
                    connections.databases.pop(
                        self.database_alias,
                        None,
                    )
                    self._alias_inserted = False

    def _migrate(self, targets):
        MigrationExecutor(self.connection).migrate(targets)

    def _apps_at(self, targets):
        return MigrationExecutor(self.connection).loader.project_state(targets).apps

    def test_existing_chunk_hash_is_backfilled_from_exact_content(self):
        apps = self._apps_at(self.migrate_to)
        DocumentChunk = apps.get_model('knowledge', 'DocumentChunk')

        chunk = DocumentChunk.objects.using(self.database_alias).get(pk=self.chunk_pk)

        self.assertEqual(chunk.content_sha256, self.content_sha256)

    def test_provider_identity_migration_preserves_history_and_is_irreversible(self):
        apps = self._apps_at(self.migrate_to)
        ChunkEmbedding = apps.get_model('knowledge', 'ChunkEmbedding')
        row = ChunkEmbedding.objects.using(self.database_alias).get(
            chunk_id=self.chunk_pk
        )

        self.assertEqual(row.embedding_provider, '')
        self.assertEqual(list(row.embedding), self.vector)
        self.assertEqual(row.model_name, 'Qwen/Qwen3-Embedding-0.6B')
        self.assertEqual(
            row.model_revision,
            '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3',
        )
        self.assertEqual(row.content_sha256, self.content_sha256)
        self.assertEqual(row.pipeline_version, 'qwen3-doc-v1')

        recorder = MigrationRecorder(self.connection)
        self.assertTrue(
            recorder.migration_qs.filter(
                app='knowledge',
                name='0004_chunk_embedding_provider',
            ).exists()
        )

        with self.assertRaises(IrreversibleError):
            self._migrate([('knowledge', '0003_chunk_embedding')])

        executor = MigrationExecutor(self.connection)
        self.assertIn(
            ('knowledge', '0004_chunk_embedding_provider'),
            executor.loader.applied_migrations,
        )
        with self.connection.cursor() as cursor:
            columns = {
                column.name
                for column in self.connection.introspection.get_table_description(
                    cursor,
                    ChunkEmbedding._meta.db_table,
                )
            }
            constraints = self.connection.introspection.get_constraints(
                cursor,
                ChunkEmbedding._meta.db_table,
            )
        self.assertIn('embedding_provider', columns)
        self.assertIn('uniq_chunk_embedding_source_with_provider', constraints)
        provider_constraint = constraints[
            'uniq_chunk_embedding_source_with_provider'
        ]
        self.assertTrue(provider_constraint['unique'])
        self.assertEqual(
            provider_constraint['columns'],
            [
                'chunk_id',
                'embedding_provider',
                'model_name',
                'model_revision',
                'content_sha256',
                'pipeline_version',
            ],
        )
        self.assertNotIn('uniq_chunk_embedding_source', constraints)

        row = ChunkEmbedding.objects.using(self.database_alias).get(pk=row.pk)
        self.assertEqual(row.embedding_provider, '')
        self.assertEqual(list(row.embedding), self.vector)
