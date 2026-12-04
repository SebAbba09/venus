"""CSRF protection of the chat message endpoint.

The default Django test client bypasses CSRF checks; these tests use
``Client(enforce_csrf_checks=True)`` so that CsrfViewMiddleware really runs.
They need neither PostgreSQL nor a model (RAG and generator are mocked).
"""
import re
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse

from users.models import User

from .models import Conversation, Message
from .rag import RagOutcome
from .services import GeneratedResponse, StubGenerator


TOKEN_PATTERN = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


def _answered_outcome():
    return RagOutcome(
        "answered",
        GeneratedResponse(
            text="Réponse CSRF.",
            model_name="test-generator",
            backend="stub",
            sources=[],
        ),
        [],
        1,
    )


@patch("chat.views.get_generator", return_value=StubGenerator())
@patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
class MessageEndpointCsrfTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="csrf_user", password="A secure password 123!"
        )
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)
        self.url = reverse("chat:message")

    def _token_from_chat_page(self):
        page = self.client.get(reverse("chat:conversation"))
        self.assertEqual(page.status_code, 200)
        match = TOKEN_PATTERN.search(page.content.decode("utf-8"))
        self.assertIsNotNone(match, "csrfmiddlewaretoken not rendered")
        return match.group(1)

    def _post(self, **headers):
        return self.client.post(
            self.url,
            data={"message": "Bonjour"},
            content_type="application/json",
            headers=headers,
        )

    def _assert_nothing_persisted(self):
        self.assertFalse(Conversation.objects.filter(user=self.user).exists())
        self.assertFalse(Message.objects.filter(conversation__user=self.user).exists())

    def test_authenticated_post_without_token_is_rejected(self, rag, _):
        response = self._post()
        self.assertEqual(response.status_code, 403)
        rag.assert_not_called()
        self._assert_nothing_persisted()

    def test_authenticated_post_with_wrong_token_is_rejected(self, rag, _):
        self._token_from_chat_page()  # sets the CSRF cookie
        response = self._post(X_CSRFTOKEN="x" * 64)
        self.assertEqual(response.status_code, 403)
        rag.assert_not_called()
        self._assert_nothing_persisted()

    def test_authenticated_post_with_page_token_is_accepted(self, rag, _):
        token = self._token_from_chat_page()
        response = self._post(X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        rag.assert_called_once()
        self.assertEqual(Conversation.objects.filter(user=self.user).count(), 1)

    def test_token_without_csrf_cookie_is_rejected(self, rag, _):
        token = self._token_from_chat_page()
        self.client.cookies.pop("csrftoken", None)
        response = self._post(X_CSRFTOKEN=token)
        # With CSRF_USE_SESSIONS=False (default) the cookie is required.
        self.assertEqual(response.status_code, 403)
        rag.assert_not_called()
