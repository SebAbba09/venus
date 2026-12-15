"""Roles page and member cards (15/12/2026)."""
from django.contrib.auth.models import Group, Permission
from django.test import TestCase
from django.urls import reverse

from knowledge.access import DOCUMENT_ADMIN_GROUP, STUDENT_GROUP, TEACHER_GROUP
from users.models import User


class MembresTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='chef', password='p', email='chef@estm.sn')
        self.admin.user_permissions.add(Permission.objects.get(codename='change_user'))
        self.etudiants = Group.objects.get_or_create(name=STUDENT_GROUP)[0]
        self.enseignants = Group.objects.get_or_create(name=TEACHER_GROUP)[0]
        self.awa = User.objects.create_user(username='awa', password='p', email='awa@estm.sn', first_name='Awa')
        self.awa.groups.add(self.etudiants)
        self.attente = User.objects.create_user(username='nouveau', password='p', email='n@estm.sn', is_active=False)
        self.super = User.objects.create_superuser(username='racine', password='p', email='r@estm.sn')
        self.simple = User.objects.create_user(username='simple', password='p')
        self.simple.groups.add(self.etudiants)

    def test_pages_are_reserved_to_user_managers(self):
        self.client.force_login(self.simple)
        for nom in ('users:roles', 'users:membres'):
            with self.subTest(page=nom):
                self.assertEqual(self.client.get(reverse(nom)).status_code, 403)
        self.client.force_login(self.admin)
        for nom in ('users:roles', 'users:membres'):
            with self.subTest(page=nom):
                self.assertEqual(self.client.get(reverse(nom)).status_code, 200)

    def test_roles_table_counts_members(self):
        self.client.force_login(self.admin)
        reponse = self.client.get(reverse('users:roles'))
        lignes = {r['nom']: r for r in reponse.context['roles']}
        self.assertEqual(lignes['Étudiant']['membres'], 2)
        self.assertEqual(lignes['Enseignant']['membres'], 0)
        self.assertContains(reponse, 'ETUDIANT')

    def test_member_cards_show_role_and_pending_accounts(self):
        self.client.force_login(self.admin)
        reponse = self.client.get(reverse('users:membres'))
        self.assertContains(reponse, 'vm-membre--etudiant')
        self.assertContains(reponse, 'awa@estm.sn')
        self.assertContains(reponse, 'En attente')
        filtre = self.client.get(reverse('users:membres'), {'role': 'attente'})
        self.assertEqual([m['user'].username for m in filtre.context['membres']], ['nouveau'])

    def test_activate_a_pending_account_with_a_role(self):
        self.client.force_login(self.admin)
        reponse = self.client.post(reverse('users:membre-role', args=[self.attente.pk]), {'role': 'enseignant'})
        self.assertRedirects(reponse, reverse('users:membres'), fetch_redirect_response=False)
        self.attente.refresh_from_db()
        self.assertTrue(self.attente.is_active)
        self.assertEqual(list(self.attente.groups.values_list('name', flat=True)), [TEACHER_GROUP])

    def test_changing_role_replaces_the_previous_one(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('users:membre-role', args=[self.awa.pk]), {'role': 'admin-doc'})
        self.assertEqual(list(self.awa.groups.values_list('name', flat=True)), [DOCUMENT_ADMIN_GROUP])

    def test_unknown_role_is_refused(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('users:membre-role', args=[self.attente.pk]), {'role': 'superadmin'})
        self.attente.refresh_from_db()
        self.assertFalse(self.attente.is_active)
        self.assertFalse(self.attente.groups.exists())

    def test_superusers_and_oneself_cannot_be_changed_here(self):
        self.client.force_login(self.admin)
        for cible in (self.super, self.admin):
            with self.subTest(cible=cible.username):
                self.client.post(reverse('users:membre-role', args=[cible.pk]), {'role': 'etudiant'})
                self.client.post(reverse('users:membre-desactiver', args=[cible.pk]))
                cible.refresh_from_db()
                self.assertTrue(cible.is_active)
                self.assertFalse(cible.groups.filter(name=STUDENT_GROUP).exists())

    def test_deactivate_a_member(self):
        self.client.force_login(self.admin)
        self.client.post(reverse('users:membre-desactiver', args=[self.awa.pk]))
        self.awa.refresh_from_db()
        self.assertFalse(self.awa.is_active)

    def test_actions_need_post_and_permission(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('users:membre-role', args=[self.awa.pk])).status_code, 405)
        self.client.force_login(self.simple)
        self.assertEqual(self.client.post(reverse('users:membre-desactiver', args=[self.awa.pk])).status_code, 403)
        self.awa.refresh_from_db()
        self.assertTrue(self.awa.is_active)
