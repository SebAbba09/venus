"""Error pages in the Venus style (15/12/2026): 403, 404 and 500."""
from django.contrib.auth.models import Group
from django.template import loader
from django.test import TestCase, override_settings
from django.urls import reverse

from knowledge.access import STUDENT_GROUP
from users.models import User


class PagesErreurTests(TestCase):
    def setUp(self):
        self.etudiant = User.objects.create_user(username='pe_etudiant', password='p', email='e@estm.sn')
        self.etudiant.groups.add(Group.objects.get_or_create(name=STUDENT_GROUP)[0])
        self.client.force_login(self.etudiant)

    def test_refusals_use_the_403_page_with_their_reason(self):
        cas = {
            'knowledge:document-list': 'Accès réservé aux Administrateurs documentaires.',
            'knowledge:televerser': 'Téléversement réservé aux membres du personnel',
            'users:membres': 'Page réservée aux administrateurs des comptes.',
        }
        for nom, raison in cas.items():
            with self.subTest(page=nom):
                reponse = self.client.get(reverse(nom))
                self.assertEqual(reponse.status_code, 403)
                self.assertTemplateUsed(reponse, '403.html')
                self.assertContains(reponse, raison, status_code=403)
                self.assertContains(reponse, reverse('chat:conversation'), status_code=403)

    @override_settings(DEBUG=False)
    def test_unknown_page_uses_the_404_page(self):
        reponse = self.client.get('/cette-page-n-existe-pas/')
        self.assertEqual(reponse.status_code, 404)
        self.assertTemplateUsed(reponse, '404.html')
        self.assertContains(reponse, 'Page introuvable', status_code=404)

    def test_500_page_renders_without_any_context(self):
        html = loader.get_template('500.html').render()
        self.assertIn('Erreur 500', html)
        self.assertIn('/static/css/venus.css', html)
        self.assertNotIn('{%', html)


class EnteteTests(TestCase):
    """Header of narrow screens (15/12/2026): page name and two shortcuts."""

    def setUp(self):
        self.etudiant = User.objects.create_user(username='en_etudiant', password='p', email='e@estm.sn')
        self.etudiant.groups.add(Group.objects.get_or_create(name=STUDENT_GROUP)[0])
        self.client.force_login(self.etudiant)

    def test_page_name_is_shown_in_the_header(self):
        for nom, titre in (('direction:informations', 'Informations'),
                           ('direction:reglement', 'Règlement'),
                           ('chat:recherche', 'Rechercher')):
            with self.subTest(page=nom):
                page = self.client.get(reverse(nom))
                self.assertContains(page, f'<span class="vm-entete-titre" >{titre}</span>', html=False)

    def test_assistant_header_follows_the_conversation_title(self):
        page = self.client.get(reverse('chat:conversation'))
        self.assertEqual(page.content.decode().count('data-vm-titre'), 2)
        self.assertContains(page, 'Nouvelle conversation')
        self.assertContains(page, 'aria-label="Rechercher une conversation"')
