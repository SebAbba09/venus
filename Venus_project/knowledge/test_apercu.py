"""Preview of a document before download (15/12/2026)."""
import tempfile

import fitz
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from knowledge.access import DOCUMENT_ADMIN_GROUP, STUDENT_GROUP
from knowledge.models import Category, Document, DocumentAccessAudit, DocumentVersion

User = get_user_model()


def _pdf(pages=2):
    doc = fitz.open()
    for numero in range(1, pages + 1):
        doc.new_page().insert_text((72, 72), f'Charte page {numero}')
    contenu = doc.tobytes()
    doc.close()
    return contenu


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class ApercuTests(TestCase):
    def setUp(self):
        self.etudiant = User.objects.create_user(username='ap_etudiant', password='p')
        self.etudiant.groups.add(Group.objects.get_or_create(name=STUDENT_GROUP)[0])
        self.admin_doc = User.objects.create_user(username='ap_admin', password='p')
        self.admin_doc.groups.add(Group.objects.get_or_create(name=DOCUMENT_ADMIN_GROUP)[0])
        categorie = Category.objects.create(name='Règlements', slug='reglements')
        self.public_pdf = self._document('Charte', categorie, 'charte.pdf', _pdf(3), Document.Status.ACTIVE)
        self.public_txt = self._document('Horaires', categorie, 'horaires.txt',
                                         'Ouverture à 8 h.\nFermeture à 18 h.'.encode('utf-8'),
                                         Document.Status.ACTIVE)
        self.brouillon = self._document('Brouillon', categorie, 'brouillon.pdf', _pdf(1), Document.Status.DRAFT)

    def _document(self, titre, categorie, nom, contenu, statut):
        document = Document.objects.create(
            title=titre, category=categorie, status=statut,
            access_level=Document.AccessLevel.STUDENT, nature=Document.Nature.REGLEMENT,
        )
        DocumentVersion.objects.create(
            document=document, version_number=1, original_filename=nom,
            file=SimpleUploadedFile(nom, contenu),
        )
        return document

    def test_login_is_required(self):
        reponse = self.client.get(reverse('knowledge:document-apercu', args=[self.public_pdf.pk]))
        self.assertEqual(reponse.status_code, 302)

    def test_pdf_preview_shows_pages_as_images(self):
        self.client.force_login(self.etudiant)
        reponse = self.client.get(reverse('knowledge:document-apercu', args=[self.public_pdf.pk]))
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.context['nb_pages'], 3)
        self.assertContains(reponse, reverse('knowledge:document-apercu-page', args=[self.public_pdf.pk, 1]))
        self.assertContains(reponse, reverse('knowledge:document-download', args=[self.public_pdf.pk]))
        self.assertTrue(DocumentAccessAudit.objects.filter(action='preview', result='allowed').exists())

    def test_pdf_page_is_a_png_image(self):
        self.client.force_login(self.etudiant)
        reponse = self.client.get(reverse('knowledge:document-apercu-page', args=[self.public_pdf.pk, 2]))
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse['Content-Type'], 'image/png')
        self.assertTrue(reponse.content.startswith(b'\x89PNG'))
        self.assertIn('private', reponse['Cache-Control'])

    def test_page_out_of_range_is_404(self):
        self.client.force_login(self.etudiant)
        for page in (0, 4, 99):
            with self.subTest(page=page):
                reponse = self.client.get(reverse('knowledge:document-apercu-page', args=[self.public_pdf.pk, page]))
                self.assertEqual(reponse.status_code, 404)

    def test_text_preview_for_txt(self):
        self.client.force_login(self.etudiant)
        reponse = self.client.get(reverse('knowledge:document-apercu', args=[self.public_txt.pk]))
        self.assertContains(reponse, 'Ouverture à 8 h.')
        self.assertEqual(reponse.context['nb_pages'], 0)

    def test_no_access_means_404_for_page_and_image(self):
        self.client.force_login(self.etudiant)
        for nom, args in (('knowledge:document-apercu', [self.brouillon.pk]),
                          ('knowledge:document-apercu-page', [self.brouillon.pk, 1])):
            with self.subTest(vue=nom):
                self.assertEqual(self.client.get(reverse(nom, args=args)).status_code, 404)
        self.assertTrue(DocumentAccessAudit.objects.filter(action='preview', result='denied').exists())

    def test_document_admin_previews_a_draft(self):
        self.client.force_login(self.admin_doc)
        reponse = self.client.get(reverse('knowledge:document-apercu', args=[self.brouillon.pk]))
        self.assertEqual(reponse.status_code, 200)

    def test_preview_links_in_library_and_validation(self):
        self.client.force_login(self.admin_doc)
        bibliotheque = self.client.get(reverse('knowledge:document-list'))
        self.assertContains(bibliotheque, reverse('knowledge:document-apercu', args=[self.public_pdf.pk]))
