"""Production settings used by the remote access (ouvrir_acces.ps1).

Settings are read once per process, so each mode is loaded in a subprocess.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

BASE_DIR = Path(__file__).resolve().parent.parent

_LIRE_REGLAGES = (
    "import json, django; django.setup(); from django.conf import settings; "
    "print(json.dumps({'debug': settings.DEBUG, 'middleware': settings.MIDDLEWARE, "
    "'hosts': settings.ALLOWED_HOSTS}))"
)


def _reglages(**env):
    environnement = {**os.environ, 'DJANGO_SETTINGS_MODULE': 'Venus_project.settings',
                     'DJANGO_DB_ENGINE': 'sqlite', 'M2_EMBEDDING_PROVIDER': 'stub',
                     'PYTHONUTF8': '1', **env}
    sortie = subprocess.run(
        [sys.executable, '-c', _LIRE_REGLAGES], cwd=BASE_DIR, env=environnement,
        capture_output=True, text=True, timeout=120, check=True,
    )
    return json.loads(sortie.stdout.strip().splitlines()[-1])


class ModeProductionTests(SimpleTestCase):
    def test_production_serves_static_files_with_whitenoise(self):
        reglages = _reglages(
            DJANGO_ENV='production',
            DJANGO_SECRET_KEY='cle-de-test-' + 'x' * 50,
            DJANGO_ALLOWED_HOSTS='127.0.0.1,localhost,.trycloudflare.com',
            EMAIL_HOST_USER='envoi@example.com',
            EMAIL_HOST_PASSWORD='factice',
        )
        self.assertFalse(reglages['debug'])
        self.assertEqual(reglages['middleware'][0], 'django.middleware.security.SecurityMiddleware')
        self.assertEqual(reglages['middleware'][1], 'whitenoise.middleware.WhiteNoiseMiddleware')
        self.assertIn('.trycloudflare.com', reglages['hosts'])

    def test_production_refuses_to_start_without_email(self):
        # The login codes of the mandatory double authentication go by e-mail.
        with self.assertRaises(subprocess.CalledProcessError) as erreur:
            _reglages(
                DJANGO_ENV='production',
                DJANGO_SECRET_KEY='cle-de-test-' + 'x' * 50,
                DJANGO_ALLOWED_HOSTS='127.0.0.1',
                EMAIL_HOST_USER='', EMAIL_HOST_PASSWORD='',
            )
        self.assertIn('EMAIL_HOST_USER', erreur.exception.stderr)

    def test_development_does_not_use_whitenoise(self):
        reglages = _reglages(DJANGO_ENV='development')
        self.assertNotIn('whitenoise.middleware.WhiteNoiseMiddleware', reglages['middleware'])


class ServeurProductionTests(SimpleTestCase):
    def test_serves_on_loopback_and_trusts_only_local_proxy(self):
        from unittest import mock

        import servir_production

        with mock.patch('waitress.serve') as serve:
            servir_production.main(['--port', '8123', '--threads', '3'])
        (application,), options = serve.call_args
        self.assertTrue(callable(application))
        self.assertEqual(options['host'], '127.0.0.1')
        self.assertEqual(options['port'], 8123)
        self.assertEqual(options['threads'], 3)
        self.assertEqual(options['trusted_proxy'], '127.0.0.1')
        self.assertEqual(set(options['trusted_proxy_headers']),
                         {'x-forwarded-proto', 'x-forwarded-for'})
        self.assertTrue(options['clear_untrusted_proxy_headers'])
