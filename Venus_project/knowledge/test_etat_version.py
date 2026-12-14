"""Retrieval uses the latest *eligible* version of a document (14/12/2026).

A version is eligible when its processing state is ``prete`` (ingested and
indexed by the task queue) or ``historique`` (created before the state was
tracked, or outside the pipeline).  While a new version is received, being
processed or failed, the previous eligible version keeps being used.
"""
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.test import TestCase

from users.models import User

from .access import STUDENT_GROUP, authorized_chunks_for_retrieval
from .models import ETATS_ELIGIBLES, Category, Document, DocumentChunk, DocumentVersion

Etat = DocumentVersion.EtatTraitement


class EtatVersionRetrievalTests(TestCase):
    def setUp(self):
        group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        self.student = User.objects.create_user(username='etat_student', password='pass-123-abc')
        self.student.groups.add(group)
        category = Category.objects.create(name='États', slug='etats')
        self.document = Document.objects.create(
            title='Décision test', category=category,
            access_level=Document.AccessLevel.STUDENT, status=Document.Status.ACTIVE,
        )

    def make_version(self, number, etat=None):
        kwargs = {} if etat is None else {'etat_traitement': etat}
        version = DocumentVersion.objects.create(
            document=self.document, version_number=number,
            file=ContentFile(b'texte', name=f'v{number}.txt'),
            original_filename=f'v{number}.txt', **kwargs,
        )
        chunk = DocumentChunk.objects.create(
            document_version=version, chunk_index=0, content=f'Contenu v{number}',
        )
        return version, chunk

    def chunk_ids(self):
        return set(authorized_chunks_for_retrieval(self.student).values_list('pk', flat=True))

    def test_default_state_is_historique_and_eligible(self):
        version, _ = self.make_version(1)
        self.assertEqual(version.etat_traitement, Etat.HISTORIQUE)
        self.assertEqual(set(ETATS_ELIGIBLES), {Etat.PRETE, Etat.HISTORIQUE})

    def test_new_received_version_keeps_previous_ready_one(self):
        _, ancien = self.make_version(1, Etat.PRETE)
        self.make_version(2, Etat.RECUE)
        self.assertEqual(self.chunk_ids(), {ancien.pk})

    def test_failed_new_version_keeps_previous_ready_one(self):
        _, ancien = self.make_version(1, Etat.PRETE)
        self.make_version(2, Etat.ECHEC)
        self.assertEqual(self.chunk_ids(), {ancien.pk})

    def test_versions_in_progress_are_not_used(self):
        _, ancien = self.make_version(1, Etat.HISTORIQUE)
        self.make_version(2, Etat.INGESTION)
        self.make_version(3, Etat.INDEXATION)
        self.assertEqual(self.chunk_ids(), {ancien.pk})

    def test_new_ready_version_replaces_the_previous_one(self):
        self.make_version(1, Etat.PRETE)
        _, nouveau = self.make_version(2, Etat.PRETE)
        self.assertEqual(self.chunk_ids(), {nouveau.pk})

    def test_only_version_not_ready_gives_no_chunk(self):
        self.make_version(1, Etat.RECUE)
        self.assertEqual(self.chunk_ids(), set())

    def test_default_versions_keep_previous_behaviour(self):
        self.make_version(1)
        _, dernier = self.make_version(2)
        self.assertEqual(self.chunk_ids(), {dernier.pk})

    def test_inactive_document_stays_excluded_even_with_ready_version(self):
        self.make_version(1, Etat.PRETE)
        self.document.status = Document.Status.INACTIVE
        self.document.save()
        self.assertEqual(self.chunk_ids(), set())
