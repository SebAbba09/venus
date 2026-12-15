"""Code screen (6 boxes, countdown) and e-mail failures (15/12/2026)."""
from datetime import timedelta
from smtplib import SMTPAuthenticationError
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from users.securite import MAX_RENVOIS
from users.test_securite_connexion import ConnexionMixin

ALERTE = 'n’a pas pu être envoyé'


@override_settings(M2_DOUBLE_AUTH=True)  # these tests check the e-mailed code
class EcranCodeTests(ConnexionMixin, TestCase):
    def _page(self):
        return self.client.get(reverse('users:verification'))

    def test_page_shows_six_boxes_countdown_and_script(self):
        self._mot_de_passe()
        page = self._page()
        self.assertEqual(page.content.decode().count('data-otp-case>'), 6)
        self.assertTrue(590 <= page.context['secondes_restantes'] <= 600)
        self.assertContains(page, 'data-otp-expire=')
        self.assertContains(page, 'js/venus-otp.js')
        self.assertContains(page, '@estm.sn')
        self.assertNotContains(page, ALERTE)

    def test_countdown_is_zero_once_expired(self):
        self._mot_de_passe()
        plus_tard = timezone.now() + timedelta(minutes=11)
        with mock.patch('django.utils.timezone.now', return_value=plus_tard):
            page = self._page()
        self.assertEqual(page.context['secondes_restantes'], 0)

    def test_resend_delay_and_remaining_resends_are_given(self):
        self._mot_de_passe()
        page = self._page()
        self.assertTrue(55 <= page.context['renvoi_dans'] <= 60)
        self.assertEqual(page.context['renvois_restants'], MAX_RENVOIS)

    def test_mail_failure_does_not_crash_the_login(self):
        erreur = SMTPAuthenticationError(535, b'Username and Password not accepted')
        with mock.patch('users.securite.send_mail', side_effect=erreur):
            reponse = self._mot_de_passe()
        self.assertRedirects(reponse, reverse('users:verification'), fetch_redirect_response=False)
        page = self._page()
        self.assertContains(page, ALERTE)
        self.assertEqual(page.context['renvoi_dans'], 0)
        self.assertFalse(self._connecte())

    def test_resend_after_a_failure_works_and_clears_the_alert(self):
        with mock.patch('users.securite.send_mail', side_effect=OSError('réseau coupé')):
            self._mot_de_passe()
        page = self.client.post(reverse('users:verification'), {'renvoyer': '1'}, follow=True)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotContains(page, ALERTE)
        self._verifier(self._code_envoye())
        self.assertTrue(self._connecte())

    def test_failed_resend_is_reported(self):
        self._mot_de_passe()
        plus_tard = timezone.now() + timedelta(seconds=61)
        with mock.patch('django.utils.timezone.now', return_value=plus_tard), \
                mock.patch('users.securite.send_mail', side_effect=OSError('réseau coupé')):
            page = self.client.post(reverse('users:verification'), {'renvoyer': '1'}, follow=True)
        self.assertContains(page, ALERTE)
