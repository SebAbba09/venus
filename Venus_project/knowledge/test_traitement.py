"""Task ``preparer_version``: ingestion then indexing, through the task queue."""
from io import StringIO
from unittest import mock

from django.core.files.base import ContentFile
from django.core.management import call_command
from django.db import DatabaseError
from django.test import TestCase
from django.utils import timezone

from taches import services as taches
from taches.models import Tache

from .embedding_service import EmbeddingPersistenceError
from .models import Category, Document, DocumentChunk, DocumentVersion
from .traitement import TACHE_PREPARER_VERSION, enfiler_preparation

Etat = DocumentVersion.EtatTraitement
STATS = {'total': 1, 'created': 1, 'reused': 0}


class PreparerVersionTests(TestCase):
    def setUp(self):
        category = Category.objects.create(name='Traitement', slug='traitement')
        self.document = Document.objects.create(
            title='Note', category=category, status=Document.Status.ACTIVE,
        )
        provider_patch = mock.patch('knowledge.traitement.get_embedding_provider',
                                    return_value=object())
        self.get_provider = provider_patch.start()
        self.addCleanup(provider_patch.stop)
        persist_patch = mock.patch('knowledge.traitement.persist_document_version_embeddings',
                                   return_value=STATS)
        self.persist = persist_patch.start()
        self.addCleanup(persist_patch.stop)

    def make_version(self, number=1, content=b'Premier paragraphe du texte de la note.'):
        return DocumentVersion.objects.create(
            document=self.document, version_number=number,
            file=ContentFile(content, name=f'note_v{number}.txt'),
            original_filename=f'note_v{number}.txt',
        )

    def run_queue(self):
        while taches.executer_prochaine_tache() is not None:
            pass

    def test_task_type_is_registered(self):
        self.assertIn(TACHE_PREPARER_VERSION, taches._REGISTRE)

    def test_enqueue_marks_version_received(self):
        version = self.make_version()
        tache = enfiler_preparation(version)
        version.refresh_from_db()
        self.assertEqual(version.etat_traitement, Etat.RECUE)
        self.assertEqual(tache.type_tache, TACHE_PREPARER_VERSION)
        self.assertEqual(tache.parametres, {'version_id': version.pk})

    def test_version_without_chunks_is_ingested_then_indexed(self):
        version = self.make_version()
        enfiler_preparation(version)
        self.run_queue()
        version.refresh_from_db()
        self.assertEqual(version.etat_traitement, Etat.PRETE)
        self.assertEqual(version.erreur_traitement, '')
        self.assertIsNotNone(version.etat_modifie_le)
        self.assertTrue(version.chunks.exists())
        self.persist.assert_called_once_with(version.pk, self.get_provider.return_value)
        self.assertEqual(Tache.objects.get().etat, Tache.Etat.TERMINEE)

    def test_existing_chunks_are_not_ingested_again(self):
        version = self.make_version()
        chunk = DocumentChunk.objects.create(document_version=version, chunk_index=0,
                                             content='Article 1 : découpage propre.')
        enfiler_preparation(version)
        self.run_queue()
        self.assertEqual(list(version.chunks.values_list('pk', flat=True)), [chunk.pk])
        version.refresh_from_db()
        self.assertEqual(version.etat_traitement, Etat.PRETE)

    def test_unreadable_document_fails_at_once(self):
        version = self.make_version(content=b'   ')
        enfiler_preparation(version)
        self.run_queue()
        version.refresh_from_db()
        tache = Tache.objects.get()
        self.assertEqual(version.etat_traitement, Etat.ECHEC)
        self.assertIn('Découpage impossible', version.erreur_traitement)
        self.assertEqual(tache.etat, Tache.Etat.ECHEC)
        self.assertEqual(tache.tentatives, 1)
        self.persist.assert_not_called()

    def test_indexing_refused_by_backend_fails_with_message(self):
        self.persist.side_effect = EmbeddingPersistenceError(
            'Embedding persistence requires PostgreSQL; SQLite is not supported.'
        )
        version = self.make_version()
        enfiler_preparation(version)
        self.run_queue()
        version.refresh_from_db()
        self.assertEqual(version.etat_traitement, Etat.ECHEC)
        self.assertIn('PostgreSQL', version.erreur_traitement)
        self.assertEqual(Tache.objects.get().tentatives, 1)

    def test_provider_configuration_error_fails_at_once(self):
        self.get_provider.side_effect = ValueError('Unsupported embedding provider: x')
        version = self.make_version()
        enfiler_preparation(version)
        self.run_queue()
        version.refresh_from_db()
        self.assertEqual(version.etat_traitement, Etat.ECHEC)
        self.assertIn('Fournisseur', version.erreur_traitement)

    def test_superseded_version_is_marked_replaced(self):
        ancienne = self.make_version(1)
        enfiler_preparation(ancienne)
        self.make_version(2)
        self.run_queue()
        ancienne.refresh_from_db()
        self.assertEqual(ancienne.etat_traitement, Etat.REMPLACEE)
        self.assertEqual(Tache.objects.get().etat, Tache.Etat.TERMINEE)
        self.persist.assert_not_called()

    def test_ready_version_is_left_untouched(self):
        version = self.make_version()
        enfiler_preparation(version)
        DocumentVersion.objects.filter(pk=version.pk).update(etat_traitement=Etat.PRETE)
        self.run_queue()
        self.persist.assert_not_called()

    def test_deleted_version_ends_task_without_error(self):
        version = self.make_version()
        enfiler_preparation(version)
        version.delete()
        self.run_queue()
        self.assertEqual(Tache.objects.get().etat, Tache.Etat.TERMINEE)

    def test_transient_error_is_retried_then_marks_failure(self):
        self.persist.side_effect = DatabaseError('connexion perdue')
        version = self.make_version()
        enfiler_preparation(version)
        tache = Tache.objects.get()
        for attempt in range(1, 4):
            Tache.objects.filter(pk=tache.pk).update(executer_apres=timezone.now())
            taches.executer_prochaine_tache()
            version.refresh_from_db()
            if attempt < 3:
                self.assertEqual(version.etat_traitement, Etat.INDEXATION)
        tache.refresh_from_db()
        self.assertEqual(tache.etat, Tache.Etat.ECHEC)
        self.assertEqual(version.etat_traitement, Etat.ECHEC)
        self.assertIn('connexion perdue', version.erreur_traitement)


class IndexationManuelleTests(TestCase):
    """The manual indexing commands also mark the version ready."""

    def setUp(self):
        category = Category.objects.create(name='Manuelle', slug='manuelle')
        self.document = Document.objects.create(
            title='Règlement', category=category, status=Document.Status.ACTIVE,
            nature=Document.Nature.REGLEMENT,
        )
        self.version = DocumentVersion.objects.create(
            document=self.document, version_number=1,
            file=ContentFile(b'texte', name='r.txt'), original_filename='r.txt',
            etat_traitement=Etat.RECUE,
        )
        DocumentChunk.objects.create(document_version=self.version, chunk_index=0,
                                     content='Article 1.')

    def test_index_document_embeddings_marks_ready(self):
        with mock.patch(
            'knowledge.management.commands.index_document_embeddings.get_embedding_provider'
        ), mock.patch(
            'knowledge.management.commands.index_document_embeddings.'
            'persist_document_version_embeddings', return_value=STATS,
        ):
            call_command('index_document_embeddings',
                         f'--document-version-id={self.version.pk}', stdout=StringIO())
        self.version.refresh_from_db()
        self.assertEqual(self.version.etat_traitement, Etat.PRETE)

    def test_indexer_direction_marks_ready(self):
        with mock.patch(
            'direction.management.commands.indexer_direction.get_embedding_provider'
        ), mock.patch(
            'direction.management.commands.indexer_direction.'
            'persist_document_version_embeddings', return_value=STATS,
        ):
            call_command('indexer_direction', stdout=StringIO())
        self.version.refresh_from_db()
        self.assertEqual(self.version.etat_traitement, Etat.PRETE)
