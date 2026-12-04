"""
Tests ciblés sur le contrat JSON de l'API chat/message_view.

Couvre :
- réponse JSON complète avec champ `rag`
- status `answered`, `insufficient_context`, `error`
- HTTP 503 sur erreur retrieval
- absence de message orphelin en cas d'erreur (transaction)
- sources dans la réponse
- `backend` non null
- isolation des conversations
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from users.models import User
from .models import Conversation, Message
from .rag import INSUFFICIENT_CONTEXT_MESSAGE, RagOutcome
from .services import GeneratedResponse


def _answered_outcome(text="Réponse fondée.", sources=None):
    sources = sources or [{"document_id": 1, "chunk_id": 2, "title": "Doc", "score": 0.9}]
    response = GeneratedResponse(
        text=text, model_name="fake-model", backend="fake", sources=sources
    )
    return RagOutcome(
        status="answered",
        response=response,
        sources=sources,
        retrieved_count=len(sources),
    )


def _abstention_outcome():
    return RagOutcome(
        status="insufficient_context",
        response=None,
        sources=[],
        retrieved_count=0,
    )


def _error_outcome():
    return RagOutcome(
        status="error", response=None, sources=[], retrieved_count=0,
        error_code="retrieval_unavailable",
    )


def _generation_error_outcome():
    return RagOutcome(
        status="error", response=None, sources=[], retrieved_count=1,
        error_code="generation_unavailable",
    )


class MessageViewContractTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="view_test_user", password="A secure password 123!"
        )
        self.client.force_login(self.user)
        self.url = reverse("chat:message")

    def _post(self, message, conversation_id=None):
        data = {"message": message}
        if conversation_id:
            data["conversation_id"] = conversation_id
        return self.client.post(self.url, data=data, content_type="application/json")

    # ------------------------------------------------------------------
    # answered
    # ------------------------------------------------------------------

    @patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
    def test_answered_response_has_all_required_fields(self, _):
        response = self._post("Quelle est la date ?")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("conversation_id", data)
        self.assertIn("response", data)
        self.assertIn("model", data)
        self.assertIn("backend", data)
        self.assertIn("sources", data)
        self.assertIn("rag", data)

    @patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
    def test_answered_rag_status_and_count(self, _):
        response = self._post("Quelle est la date ?")
        rag = response.json()["rag"]
        self.assertEqual(rag["status"], "answered")
        self.assertEqual(rag["retrieved_count"], 1)

    @patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
    def test_answered_sources_are_present(self, _):
        response = self._post("Quelle est la date ?")
        sources = response.json()["sources"]
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["document_id"], 1)
        self.assertEqual(sources[0]["title"], "Doc")

    @patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
    def test_answered_backend_is_not_null(self, _):
        response = self._post("Quelle est la date ?")
        self.assertIsNotNone(response.json()["backend"])

    @patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
    def test_answered_both_messages_are_persisted(self, _):
        response = self._post("Quelle est la date ?")
        conv_id = response.json()["conversation_id"]
        conv = Conversation.objects.get(pk=conv_id)
        roles = list(conv.messages.values_list("role", flat=True))
        self.assertIn(Message.Role.USER, roles)
        self.assertIn(Message.Role.ASSISTANT, roles)

    # ------------------------------------------------------------------
    # insufficient_context
    # ------------------------------------------------------------------

    @patch("chat.views.answer_with_retrieval", return_value=_abstention_outcome())
    def test_insufficient_context_returns_abstention_message(self, _):
        response = self._post("Question sans réponse documentaire")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["rag"]["status"], "insufficient_context")
        self.assertEqual(data["response"], INSUFFICIENT_CONTEXT_MESSAGE)

    @patch("chat.views.answer_with_retrieval", return_value=_abstention_outcome())
    def test_insufficient_context_backend_is_not_null(self, _):
        response = self._post("Question sans réponse documentaire")
        self.assertIsNotNone(response.json()["backend"])

    @patch("chat.views.answer_with_retrieval", return_value=_abstention_outcome())
    def test_insufficient_context_persists_both_messages(self, _):
        response = self._post("Question sans réponse documentaire")
        conv_id = response.json()["conversation_id"]
        conv = Conversation.objects.get(pk=conv_id)
        self.assertEqual(conv.messages.count(), 2)

    @patch("chat.views.answer_with_retrieval", return_value=_abstention_outcome())
    def test_insufficient_context_sources_are_empty(self, _):
        response = self._post("Question sans réponse documentaire")
        self.assertEqual(response.json()["sources"], [])

    # ------------------------------------------------------------------
    # error → HTTP 503
    # ------------------------------------------------------------------

    @patch("chat.views.answer_with_retrieval", return_value=_error_outcome())
    def test_error_returns_503(self, _):
        response = self._post("Question en erreur")
        self.assertEqual(response.status_code, 503)

    @patch("chat.views.answer_with_retrieval", return_value=_error_outcome())
    def test_error_response_has_code_field(self, _):
        response = self._post("Question en erreur")
        data = response.json()
        self.assertIn("code", data)
        self.assertEqual(data["code"], "retrieval_unavailable")

    @patch("chat.views.answer_with_retrieval", return_value=_generation_error_outcome())
    def test_generation_error_is_not_returned_as_a_successful_empty_answer(self, _):
        initial_count = Message.objects.count()
        response = self._post("Question en erreur de génération")
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertEqual(data["code"], "generation_unavailable")
        self.assertNotIn("response", data)
        self.assertEqual(Message.objects.count(), initial_count)

    @patch("chat.views.answer_with_retrieval", return_value=_error_outcome())
    def test_error_does_not_persist_any_message(self, _):
        """En cas d'erreur retrieval, aucun message ne doit être persisté (transaction)."""
        initial_count = Message.objects.count()
        self._post("Question en erreur")
        self.assertEqual(Message.objects.count(), initial_count)

    @patch("chat.views.answer_with_retrieval", return_value=_error_outcome())
    def test_error_response_is_not_presented_as_abstention(self, _):
        """L'erreur technique ne doit pas retourner le message d'abstention documentaire."""
        response = self._post("Question en erreur")
        # 503 → pas de champ `response` qui soit INSUFFICIENT_CONTEXT_MESSAGE
        data = response.json()
        self.assertNotIn("response", data)

    # ------------------------------------------------------------------
    # Sécurité / isolation
    # ------------------------------------------------------------------

    def test_unauthenticated_request_is_rejected(self):
        self.client.logout()
        response = self._post("Bonjour")
        self.assertIn(response.status_code, [302, 401, 403])

    def test_cannot_use_another_user_conversation(self):
        other = User.objects.create_user(
            username="view_other", password="A secure password 123!"
        )
        other_conv = Conversation.objects.create(user=other)
        response = self._post("Bonjour", conversation_id=other_conv.id)
        self.assertEqual(response.status_code, 404)

    # ------------------------------------------------------------------
    # PostgreSQL end-to-end (skipped offline)
    # ------------------------------------------------------------------

    # NOTE: Les tests d'intégration réels (indexation Qwen → retrieval pgvector →
    # réponse answered/insufficient_context via vraie base PostgreSQL) sont couverts
    # par knowledge/test_embedding_service.py (PostgreSQLRetrievalTests) et
    # knowledge/test_retrieval.py (PostgreSQLRetrievalTests).
    # Ils s'exécutent automatiquement avec DJANGO_DB_ENGINE=postgresql.
