"""Upload by the staff of the school, then validation by the document administrator."""
import tempfile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from knowledge.access import (
    COMMUNICATION_GROUP,
    DIRECTION_GROUP,
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    TEACHER_GROUP,
    can_view_document,
    peut_televerser,
)
from knowledge.models import Category, Document, Televersement
from taches.models import Tache

User = get_user_model()
PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n'


def _pdf(nom='note.pdf'):
    return SimpleUploadedFile(nom, PDF, content_type='application/pdf')


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class TeleversementTests(TestCase):
    def setUp(self):
        def membre(nom, groupe):
            utilisateur = User.objects.create_user(username=nom, password='pass-1234')
            if groupe:
                utilisateur.groups.add(Group.objects.get_or_create(name=groupe)[0])
            return utilisateur

        self.etudiant = membre('tv_etudiant', STUDENT_GROUP)
        self.enseignant = membre('tv_enseignant', TEACHER_GROUP)
        self.personnel = membre('tv_personnel', STAFF_GROUP)
        self.admin_doc = membre('tv_admin_doc', DOCUMENT_ADMIN_GROUP)

    def _televerser(self, utilisateur, **donnees):
        self.client.force_login(utilisateur)
        corps = {'titre': 'Charte informatique', 'description': 'Version 2026', 'fichier': _pdf()}
        corps.update(donnees)
        return self.client.post(reverse('knowledge:televerser'), corps)

    # --- Who may upload ---------------------------------------------------

    def test_staff_roles_may_upload_students_may_not(self):
        for groupe in (STAFF_GROUP, TEACHER_GROUP, DIRECTION_GROUP, COMMUNICATION_GROUP,
                       DOCUMENT_ADMIN_GROUP):
            with self.subTest(groupe=groupe):
                utilisateur = User.objects.create_user(username=f'u_{groupe[:6]}', password='p')
                utilisateur.groups.add(Group.objects.get_or_create(name=groupe)[0])
                self.assertTrue(peut_televerser(utilisateur))
        self.assertFalse(peut_televerser(self.etudiant))
        self.client.force_login(self.etudiant)
        self.assertEqual(self.client.get(reverse('knowledge:televerser')).status_code, 403)
        self.client.force_login(self.enseignant)
        self.assertEqual(self.client.get(reverse('knowledge:televerser')).status_code, 200)

    # --- Upload -----------------------------------------------------------

    def test_upload_creates_a_pending_draft_and_queues_its_preparation(self):
        reponse = self._televerser(self.enseignant)
        self.assertRedirects(reponse, reverse('knowledge:televerser'))
        document = Document.objects.get(title='Charte informatique')
        self.assertEqual(document.status, Document.Status.DRAFT)
        self.assertEqual(document.nature, Document.Nature.HORS_PERIMETRE)
        self.assertEqual(document.owner, self.enseignant)
        self.assertEqual(document.versions.count(), 1)
        envoi = document.televersement
        self.assertEqual(envoi.statut, Televersement.Statut.EN_ATTENTE)
        self.assertEqual(envoi.soumis_par, self.enseignant)
        self.assertEqual(Tache.objects.count(), 1)
        # A pending upload is visible to nobody but the document administrator.
        self.assertFalse(can_view_document(self.etudiant, document))

    def test_invalid_file_is_refused_and_nothing_is_created(self):
        faux = SimpleUploadedFile('virus.pdf', b'MZ\x90\x00 not a pdf', content_type='application/pdf')
        reponse = self._televerser(self.enseignant, fichier=faux)
        self.assertEqual(reponse.status_code, 200)
        self.assertContains(reponse, 'PDF valide')
        self.assertFalse(Document.objects.exists())
        self.assertFalse(Televersement.objects.exists())

    def test_uploader_sees_the_status_of_their_uploads(self):
        self._televerser(self.enseignant)
        reponse = self.client.get(reverse('knowledge:televerser'))
        self.assertContains(reponse, 'Charte informatique')
        self.assertContains(reponse, 'En attente de validation')
        self.client.force_login(self.personnel)
        self.assertNotContains(self.client.get(reverse('knowledge:televerser')), 'Charte informatique')

    # --- Validation -------------------------------------------------------

    def test_only_document_administrators_validate(self):
        self._televerser(self.enseignant)
        self.client.force_login(self.enseignant)
        self.assertEqual(self.client.get(reverse('knowledge:validation')).status_code, 403)
        self.client.force_login(self.admin_doc)
        reponse = self.client.get(reverse('knowledge:validation'))
        self.assertContains(reponse, 'Charte informatique')
        self.assertContains(reponse, 'tv_enseignant')

    def _valider(self, **donnees):
        self._televerser(self.enseignant)
        envoi = Televersement.objects.get()
        self.client.force_login(self.admin_doc)
        corps = {'decision': 'publier', 'classement': 'reference', 'acces': Document.AccessLevel.STUDENT}
        corps.update(donnees)
        self.client.post(reverse('knowledge:valider', args=[envoi.pk]), corps)
        envoi.refresh_from_db()
        envoi.document.refresh_from_db()
        return envoi

    def test_publish_as_reference_text_feeds_the_assistant(self):
        envoi = self._valider()
        document = envoi.document
        self.assertEqual(envoi.statut, Televersement.Statut.PUBLIE)
        self.assertEqual(envoi.traite_par, self.admin_doc)
        self.assertEqual(document.status, Document.Status.ACTIVE)
        self.assertEqual(document.nature, Document.Nature.REGLEMENT)
        self.assertTrue(can_view_document(self.etudiant, document))

    def test_publish_for_consultation_only_stays_out_of_the_assistant(self):
        from knowledge.models import IN_SCOPE_NATURES
        envoi = self._valider(classement='consultation', acces=Document.AccessLevel.STAFF)
        document = envoi.document
        self.assertEqual(document.nature, Document.Nature.CONSULTATION)
        self.assertNotIn(document.nature, IN_SCOPE_NATURES)
        self.assertTrue(can_view_document(self.personnel, document))
        self.assertFalse(can_view_document(self.etudiant, document))

    def test_refusal_requires_a_reason_and_archives_the_document(self):
        envoi = self._valider(decision='refuser', motif='')
        self.assertEqual(envoi.statut, Televersement.Statut.EN_ATTENTE)
        envoi = Televersement.objects.get()
        self.client.post(reverse('knowledge:valider', args=[envoi.pk]),
                         {'decision': 'refuser', 'motif': 'Doublon de la charte 2025.'})
        envoi.refresh_from_db()
        self.assertEqual(envoi.statut, Televersement.Statut.REFUSE)
        self.assertEqual(envoi.motif_refus, 'Doublon de la charte 2025.')
        self.assertEqual(envoi.document.status, Document.Status.ARCHIVED)
        self.client.force_login(self.enseignant)
        self.assertContains(self.client.get(reverse('knowledge:televerser')), 'Doublon de la charte 2025.')

    def test_legacy_out_of_scope_documents_stay_hidden(self):
        categorie = Category.objects.create(name='Archives', slug='archives')
        ancien = Document.objects.create(
            title='Ancien document', category=categorie, status=Document.Status.ACTIVE,
            nature=Document.Nature.HORS_PERIMETRE, access_level=Document.AccessLevel.STUDENT,
        )
        self.assertFalse(can_view_document(self.etudiant, ancien))

    def test_published_documents_are_listed_on_the_information_page(self):
        self._valider(classement='consultation')
        self.client.force_login(self.etudiant)
        reponse = self.client.get(reverse('direction:informations'))
        self.assertContains(reponse, 'Charte informatique')
        document = Document.objects.get(title='Charte informatique')
        self.assertContains(reponse, reverse('knowledge:document-download', args=[document.pk]))
