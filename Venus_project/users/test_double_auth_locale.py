"""Login code switched off on a development machine (15/12/2026).

``M2_DOUBLE_AUTH=0`` in .env lets the author test the screens without the
e-mailed code; production always requires the code, whatever .env says.
"""
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from users import securite
from users.test_securite_connexion import ConnexionMixin


@override_settings(M2_DOUBLE_AUTH=False, IS_PRODUCTION=False)
class DoubleAuthDesactiveeTests(ConnexionMixin, TestCase):
    def test_password_alone_logs_in_without_a_code(self):
        reponse = self._mot_de_passe()
        self.assertRedirects(reponse, reverse('chat:conversation'), fetch_redirect_response=False)
        self.assertTrue(self._connecte())
        self.assertFalse([m for m in mail.outbox if 'code' in m.subject.lower()])
        self.assertNotIn(securite.CLE_SESSION, self.client.session)

    def test_safe_next_page_is_still_followed(self):
        reponse = self.client.post(reverse('users:login') + '?next=/informations/',
                                   {'username': 'agent', 'password': 'Un mot de passe long 2026 !'})
        self.assertRedirects(reponse, '/informations/', fetch_redirect_response=False)

    def test_wrong_password_still_counts_towards_the_lock(self):
        for _ in range(securite.MAX_ECHECS):
            self._mot_de_passe(mot_de_passe='faux')
        self._mot_de_passe()
        self.assertFalse(self._connecte())

    def test_login_page_says_the_code_is_off(self):
        page = self.client.get(reverse('users:login'))
        self.assertContains(page, 'Mode test')
        self.assertNotContains(page, 'Un code de vérification vous sera ensuite envoyé')


class DoubleAuthToujoursEnProductionTests(TestCase):
    @override_settings(M2_DOUBLE_AUTH=False, IS_PRODUCTION=True)
    def test_production_ignores_the_switch(self):
        self.assertTrue(securite.double_auth_active())

    @override_settings(M2_DOUBLE_AUTH=True, IS_PRODUCTION=False)
    def test_on_by_default(self):
        self.assertTrue(securite.double_auth_active())
