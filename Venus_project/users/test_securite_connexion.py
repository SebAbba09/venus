"""Login security (15/12/2026): lockout, mandatory e-mail code, hardening."""
import re
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from users.models import User, VerrouillageConnexion
from users.securite import BLOCAGE_SECONDES, MAX_ECHECS, MAX_ESSAIS_CODE

MOT_DE_PASSE = 'Un mot de passe long 2026 !'


def _code(message):
    return re.search(r'\b(\d{6})\b', message.body).group(1)


class ConnexionMixin:
    def setUp(self):
        self.user = User.objects.create_user(
            username='agent', password=MOT_DE_PASSE, email='agent@estm.sn')

    def _mot_de_passe(self, identifiant='agent', mot_de_passe=MOT_DE_PASSE, **extra):
        return self.client.post(reverse('users:login'),
                                {'username': identifiant, 'password': mot_de_passe}, **extra)

    def _code_envoye(self):
        self.assertTrue(mail.outbox, 'aucun e-mail envoyé')
        return _code(mail.outbox[-1])

    def _verifier(self, code):
        return self.client.post(reverse('users:verification'), {'code': code})

    def _connecte(self):
        return '_auth_user_id' in self.client.session


@override_settings(M2_DOUBLE_AUTH=True)  # these tests check the e-mailed code
class VerrouillageTests(ConnexionMixin, TestCase):
    def test_account_is_locked_after_too_many_failures(self):
        for _ in range(MAX_ECHECS):
            reponse = self._mot_de_passe(mot_de_passe='mauvais')
            self.assertContains(reponse, 'Identifiant ou mot de passe incorrect')
        reponse = self._mot_de_passe()  # right password, but locked
        self.assertContains(reponse, 'Trop de tentatives')
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(self._connecte())

    def test_lock_lasts_thirty_seconds(self):
        self.assertEqual(BLOCAGE_SECONDES, 30)
        for _ in range(MAX_ECHECS):
            self._mot_de_passe(mot_de_passe='mauvais')
        plus_tard = timezone.now() + timedelta(seconds=BLOCAGE_SECONDES + 1)
        with mock.patch('users.securite.timezone.now', return_value=plus_tard):
            reponse = self._mot_de_passe()
        self.assertRedirects(reponse, reverse('users:verification'), fetch_redirect_response=False)

    def test_unknown_usernames_are_locked_the_same_way(self):
        for _ in range(MAX_ECHECS):
            self._mot_de_passe(identifiant='inconnu', mot_de_passe='x')
        self.assertContains(self._mot_de_passe(identifiant='inconnu', mot_de_passe='x'), 'Trop de tentatives')
        self.assertTrue(VerrouillageConnexion.objects.filter(identifiant='inconnu').exists())

    def test_success_resets_the_counter(self):
        for _ in range(MAX_ECHECS - 1):
            self._mot_de_passe(mot_de_passe='mauvais')
        self._mot_de_passe()
        self._verifier(self._code_envoye())
        self.assertEqual(VerrouillageConnexion.objects.get(identifiant='agent').echecs, 0)


@override_settings(M2_DOUBLE_AUTH=True)  # these tests check the e-mailed code
class DoubleAuthentificationTests(ConnexionMixin, TestCase):
    def test_password_alone_does_not_log_in(self):
        reponse = self._mot_de_passe()
        self.assertRedirects(reponse, reverse('users:verification'), fetch_redirect_response=False)
        self.assertFalse(self._connecte())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['agent@estm.sn'])
        code = self._code_envoye()
        # Only a keyed hash of the code is kept in the session.
        self.assertNotIn(code, str(dict(self.client.session)))

    def test_right_code_logs_in_and_notifies_the_user(self):
        self._mot_de_passe()
        reponse = self._verifier(self._code_envoye())
        self.assertRedirects(reponse, reverse('chat:conversation'), fetch_redirect_response=False)
        self.assertTrue(self._connecte())
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('Nouvelle connexion', mail.outbox[1].subject)

    def test_code_is_single_use(self):
        self._mot_de_passe()
        code = self._code_envoye()
        self._verifier(code)
        self.client.logout()
        self.assertRedirects(self._verifier(code), reverse('users:login'), fetch_redirect_response=False)

    def test_too_many_wrong_codes_cancel_the_login(self):
        self._mot_de_passe()
        code = self._code_envoye()
        faux = '000000' if code != '000000' else '111111'
        for _ in range(MAX_ESSAIS_CODE):
            self._verifier(faux)
        self.assertRedirects(self._verifier(code), reverse('users:login'), fetch_redirect_response=False)
        self.assertFalse(self._connecte())

    def test_expired_code_is_refused(self):
        self._mot_de_passe()
        code = self._code_envoye()
        plus_tard = timezone.now() + timedelta(minutes=11)
        with mock.patch('users.securite.timezone.now', return_value=plus_tard):
            reponse = self._verifier(code)
        self.assertFalse(self._connecte())
        self.assertContains(reponse, 'expiré', status_code=200)

    def test_resend_waits_one_minute(self):
        self._mot_de_passe()
        premier = self._code_envoye()
        self.client.post(reverse('users:verification'), {'renvoyer': '1'})
        self.assertEqual(len(mail.outbox), 1)
        plus_tard = timezone.now() + timedelta(seconds=61)
        with mock.patch('users.securite.timezone.now', return_value=plus_tard):
            self.client.post(reverse('users:verification'), {'renvoyer': '1'})
        self.assertEqual(len(mail.outbox), 2)
        second = self._code_envoye()
        if second != premier:
            self._verifier(premier)
            self.assertFalse(self._connecte())

    def test_account_without_email_cannot_log_in(self):
        User.objects.create_user(username='sans_mail', password=MOT_DE_PASSE)
        reponse = self._mot_de_passe(identifiant='sans_mail')
        self.assertContains(reponse, 'Aucune adresse e-mail')
        self.assertEqual(len(mail.outbox), 0)

    def test_verification_page_needs_a_pending_login(self):
        self.assertRedirects(self.client.get(reverse('users:verification')), reverse('users:login'),
                             fetch_redirect_response=False)

    def test_admin_login_goes_through_the_two_steps(self):
        reponse = self.client.get('/admin/login/?next=/admin/')
        self.assertEqual(reponse.status_code, 302)
        self.assertTrue(reponse['Location'].startswith(reverse('users:login')))

    def test_safe_next_is_followed_unsafe_is_ignored(self):
        self.client.post(reverse('users:login') + '?next=/informations/',
                         {'username': 'agent', 'password': MOT_DE_PASSE})
        reponse = self._verifier(self._code_envoye())
        self.assertRedirects(reponse, '/informations/', fetch_redirect_response=False)
        self.client.logout()
        self.client.post(reverse('users:login') + '?next=https://pirate.example.com/',
                         {'username': 'agent', 'password': MOT_DE_PASSE})
        reponse = self._verifier(self._code_envoye())
        self.assertRedirects(reponse, reverse('chat:conversation'), fetch_redirect_response=False)


@override_settings(M2_DOUBLE_AUTH=True)  # these tests check the e-mailed code
class DurcissementTests(TestCase):
    def test_password_storage_and_rules(self):
        self.assertEqual(settings.PASSWORD_HASHERS[0], 'django.contrib.auth.hashers.Argon2PasswordHasher')
        longueur = next(v for v in settings.AUTH_PASSWORD_VALIDATORS if 'MinimumLength' in v['NAME'])
        self.assertGreaterEqual(longueur['OPTIONS']['min_length'], 12)

    def test_session_and_cookie_settings(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 30 * 60)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertTrue(settings.CSRF_COOKIE_HTTPONLY)
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)

    def test_security_headers(self):
        reponse = self.client.get(reverse('users:login'))
        csp = reponse['Content-Security-Policy']
        for directive in ("default-src 'self'", "script-src 'self'", "frame-ancestors 'none'",
                          "object-src 'none'", "form-action 'self'"):
            self.assertIn(directive, csp)
        self.assertIn('camera=()', reponse['Permissions-Policy'])
        self.assertEqual(reponse['X-Frame-Options'], 'DENY')
        self.assertEqual(reponse['X-Content-Type-Options'], 'nosniff')

    def test_absolute_session_lifetime(self):
        user = User.objects.create_user(username='longue', password=MOT_DE_PASSE, email='l@estm.sn')
        self.client.force_login(user)
        session = self.client.session
        session['vm_connecte_le'] = (timezone.now() - timedelta(hours=9)).isoformat()
        session.save()
        reponse = self.client.get(reverse('direction:informations'))
        self.assertEqual(reponse.status_code, 302)
        self.assertNotIn('_auth_user_id', self.client.session)


class LimiteInscriptionsTests(TestCase):
    """Sign-up attempts are limited per minute (per address and overall)."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        # One fixed minute: the sign-ups (Argon2) must not straddle two windows.
        horloge = mock.patch('users.securite.time.time', return_value=1_800_000_030)
        horloge.start()
        self.addCleanup(horloge.stop)

    def _inscrire(self, numero, ip='203.0.113.10'):
        return self.client.post(reverse('users:inscription'), {
            'username': f'nouveau{numero}', 'first_name': 'Awa', 'last_name': 'Diop',
            'email': f'awa{numero}@example.org',
            'password1': MOT_DE_PASSE, 'password2': MOT_DE_PASSE,
        }, REMOTE_ADDR=ip)

    def test_sixth_attempt_in_a_minute_from_one_address_is_refused(self):
        from users.securite import MAX_INSCRIPTIONS_PAR_IP
        for numero in range(MAX_INSCRIPTIONS_PAR_IP):
            self.assertEqual(self._inscrire(numero).status_code, 200)
        reponse = self._inscrire(99)
        self.assertEqual(reponse.status_code, 429)
        self.assertContains(reponse, 'Trop de demandes', status_code=429)
        self.assertFalse(User.objects.filter(username='nouveau99').exists())
        # Another address is not affected.
        self.assertEqual(self._inscrire(100, ip='198.51.100.7').status_code, 200)

    def test_limit_resets_the_next_minute(self):
        from users.securite import MAX_INSCRIPTIONS_PAR_IP
        debut = 1_800_000_000
        with mock.patch('users.securite.time.time', return_value=debut):
            for numero in range(MAX_INSCRIPTIONS_PAR_IP + 1):
                self._inscrire(numero)
        with mock.patch('users.securite.time.time', return_value=debut + 61):
            self.assertEqual(self._inscrire(200).status_code, 200)

    def test_overall_limit_across_addresses(self):
        from users.securite import MAX_INSCRIPTIONS_GLOBAL
        for numero in range(MAX_INSCRIPTIONS_GLOBAL):
            self._inscrire(numero, ip=f'192.0.2.{numero % 250}')
        self.assertEqual(self._inscrire(999, ip='192.0.2.251').status_code, 429)

    def test_showing_the_form_is_not_counted(self):
        from users.securite import MAX_INSCRIPTIONS_PAR_IP
        for _ in range(MAX_INSCRIPTIONS_PAR_IP + 3):
            self.assertEqual(self.client.get(reverse('users:inscription'), REMOTE_ADDR='203.0.113.10').status_code, 200)
