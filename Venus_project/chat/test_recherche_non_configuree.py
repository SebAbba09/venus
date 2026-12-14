"""Default configuration: the document search is announced as not configured.

Retrieval only accepts the exact Qwen3 profile.  With any other embedding
provider (the default is ``stub``) the chat page shows a banner, the API
answers 503 ``retrieval_not_configured`` with a readable French message, and
``manage.py check`` emits the warning ``knowledge.W001``.
"""
from unittest.mock import patch

from django.core.checks import run_checks
from django.test import TestCase, override_settings
from django.urls import reverse

from knowledge.retrieval import RetrievalConfigurationError
from users.models import User

BANNER = "Recherche documentaire non configurée"


class BandeauRechercheTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="bandeau", password="Mot de passe 2026!")
        self.client.force_login(self.user)

    @override_settings(M2_EMBEDDING_PROVIDER="stub")
    def test_banner_shown_with_default_provider(self):
        response = self.client.get(reverse("chat:conversation"))
        self.assertContains(response, BANNER)
        self.assertContains(response, 'data-retrieval-configured="false"')

    @override_settings(M2_EMBEDDING_PROVIDER=" Qwen3 ")
    def test_no_banner_with_qwen3(self):
        response = self.client.get(reverse("chat:conversation"))
        self.assertNotContains(response, BANNER)
        self.assertContains(response, 'data-retrieval-configured="true"')

    @patch("chat.rag.retrieve", side_effect=RetrievalConfigurationError("profil Qwen3 requis"))
    def test_api_answers_clear_not_configured_error(self, _):
        response = self.client.post(
            reverse("chat:message"), data={"message": "Quels sont les frais ?"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertEqual(data["code"], "retrieval_not_configured")
        self.assertIn("pas configurée", data["error"])
        self.assertNotIn("Qwen3 requis", response.content.decode())


class AvertissementDemarrageTests(TestCase):
    def _ids(self):
        return {message.id for message in run_checks()}

    @override_settings(M2_EMBEDDING_PROVIDER="stub")
    def test_warning_with_default_provider(self):
        self.assertIn("knowledge.W001", self._ids())

    @override_settings(M2_EMBEDDING_PROVIDER="qwen3")
    def test_no_warning_with_qwen3(self):
        self.assertNotIn("knowledge.W001", self._ids())
