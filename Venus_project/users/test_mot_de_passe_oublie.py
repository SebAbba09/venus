"""Forgotten password (15/12/2026): e-mailed link, valid once and for one hour."""
import re
from smtplib import SMTPException
from unittest import mock

from django.conf import settings
from django.contrib.auth import authenticate
from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from users import securite
from users.models import User, VerrouillageConnexion

ANCIEN = 'Ancien mot de passe 2026 !'
NOUVEAU = 'Nouveau mot de passe 2027 !'


class MotDePasseOublieTests(TestCase):
    def setUp(self):
        cache.clear()
        horloge = mock.patch('users.securite.time.time', return_value=1_800_000_030)
        horloge.start()
        self.addCleanup(horloge.stop)
        self.user = User.objects.create_user(username='agent', password=ANCIEN, email='agent@estm.sn')

    def _demander(self, email='agent@estm.sn', **extra):
        return self.client.post(reverse('users:mdp-oublie'), {'email': email}, **extra)

    def _lien(self):
        trouve = re.search(r'https?://[^/\s]+(/users/mot-de-passe/nouveau/\S+/)', mail.outbox[-1].body)
        self.assertIsNotNone(trouve, mail.outbox[-1].body)
        return trouve.group(1)

    def _changer(self, mot_de_passe=NOUVEAU):
        page = self.client.get(self._lien(), follow=True)
        return self.client.post(page.redirect_chain[-1][0] if page.redirect_chain else self._lien(),
                                {'new_password1': mot_de_passe, 'new_password2': mot_de_passe})

    def test_login_page_offers_the_link(self):
        self.assertContains(self.client.get(reverse('users:login')), reverse('users:mdp-oublie'))

    def test_known_address_receives_a_link(self):
        reponse = self._demander()
        self.assertRedirects(reponse, reverse('users:mdp-envoye'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['agent@estm.sn'])
        self.assertIn('/users/mot-de-passe/nouveau/', mail.outbox[0].body)

    def test_unknown_or_inactive_address_looks_the_same_and_sends_nothing(self):
        inactif = User.objects.create_user(username='parti', password=ANCIEN, email='parti@estm.sn',
                                           is_active=False)
        for email in ('inconnu@estm.sn', inactif.email):
            with self.subTest(email=email):
                reponse = self._demander(email)
                self.assertRedirects(reponse, reverse('users:mdp-envoye'))
        self.assertEqual(len(mail.outbox), 0)

    def test_link_changes_the_password_once(self):
        self._demander()
        lien = self._lien()
        reponse = self._changer()
        self.assertRedirects(reponse, reverse('users:mdp-modifie'))
        self.assertIsNone(authenticate(username='agent', password=ANCIEN))
        self.assertIsNotNone(authenticate(username='agent', password=NOUVEAU))
        self.assertIn('modifié', mail.outbox[-1].subject)
        # The same link no longer works.
        page = self.client.get(lien, follow=True)
        self.assertFalse(page.context['validlink'])

    def test_change_clears_the_login_lock(self):
        VerrouillageConnexion.objects.create(identifiant='agent', echecs=5)
        self._demander()
        self._changer()
        self.assertFalse(VerrouillageConnexion.objects.filter(identifiant='agent', echecs__gt=0).exists())

    def test_short_password_is_refused(self):
        self._demander()
        reponse = self._changer('court')
        self.assertEqual(reponse.status_code, 200)
        self.assertIsNotNone(authenticate(username='agent', password=ANCIEN))

    def test_link_lasts_one_hour(self):
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 3600)

    def test_too_many_requests_from_one_address_are_refused(self):
        for _ in range(securite.MAX_REINITIALISATIONS_PAR_IP):
            self._demander('inconnu@estm.sn')
        reponse = self._demander()
        self.assertEqual(reponse.status_code, 429)
        self.assertEqual(len(mail.outbox), 0)

    def test_one_address_cannot_be_flooded(self):
        for _ in range(securite.MAX_REINITIALISATIONS_PAR_EMAIL + 2):
            self._demander(REMOTE_ADDR=f'10.0.0.{_}')
        self.assertEqual(len(mail.outbox), securite.MAX_REINITIALISATIONS_PAR_EMAIL)

    def test_mail_failure_does_not_crash(self):
        with mock.patch('django.core.mail.EmailMultiAlternatives.send', side_effect=SMTPException('refus')):
            reponse = self._demander()
        self.assertRedirects(reponse, reverse('users:mdp-envoye'))
