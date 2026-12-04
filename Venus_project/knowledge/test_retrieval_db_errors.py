"""P1-F1: a database failure in the ACL gate is a technical error (503).

The gate (authorized_chunks_for_retrieval + .exists()) runs before any
similarity computation. Note that while QuerySets are normally lazily evaluated,
calling .exists() forces an immediate SQL query execution to check row presence.
A SQL failure there must surface as RetrievalError, hence HTTP 503
"retrieval_unavailable", and never as an empty result (which would be reported
as a documentary abstention) nor as an HTTP 500.

These tests simulate the failure; they need neither PostgreSQL nor a model.
"""
from unittest.mock import MagicMock, patch

from django.db import DatabaseError, InterfaceError, OperationalError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from chat.models import Conversation, Message
from chat.services import StubGenerator
from users.models import User

from .retrieval import RetrievalError, retrieve


GATE = 'knowledge.retrieval.authorized_chunks_for_retrieval'


def _gate_whose_exists_raises(error):
    queryset = MagicMock()
    queryset.exists.side_effect = error
    return queryset


class AclGateDatabaseErrorTests(SimpleTestCase):
    def setUp(self):
        self.provider = MagicMock()

    def test_sql_error_in_exists_becomes_retrieval_error(self):
        for error in (
            OperationalError('server closed the connection unexpectedly'),
            DatabaseError('relation "knowledge_document" is locked'),
            InterfaceError('connection already closed'),
        ):
            with self.subTest(error=type(error).__name__):
                with patch(GATE, return_value=_gate_whose_exists_raises(error)):
                    with self.assertRaises(RetrievalError) as raised:
                        retrieve('question', object(), provider=self.provider)
                self.assertIs(raised.exception.__cause__, error)
                # Verify message is generic and does not leak internal exception details
                self.assertEqual(
                    str(raised.exception),
                    'Database error during the authorisation check.',
                )
        self.provider.embed_queries.assert_not_called()

    def test_sql_error_while_building_the_gate_becomes_retrieval_error(self):
        error = OperationalError('could not obtain lock on auth_user_groups')
        with patch(GATE, side_effect=error):
            with self.assertRaises(RetrievalError) as raised:
                retrieve('question', object(), provider=self.provider)
            self.assertIs(raised.exception.__cause__, error)
            self.assertEqual(
                str(raised.exception),
                'Database error during the authorisation check.',
            )
        self.provider.embed_queries.assert_not_called()

    def test_non_database_error_is_not_masked(self):
        with patch(GATE, return_value=_gate_whose_exists_raises(ValueError('bug'))):
            with self.assertRaises(ValueError) as raised:
                retrieve('question', object(), provider=self.provider)
        self.assertNotIsInstance(raised.exception, RetrievalError)

    def test_empty_gate_is_still_an_empty_result_not_an_error(self):
        queryset = MagicMock()
        queryset.exists.return_value = False
        with patch(GATE, return_value=queryset):
            result = retrieve('question', object(), provider=self.provider)
        self.assertEqual(result, [])
        self.provider.embed_queries.assert_not_called()


class AclGateDatabaseErrorApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='gate_error_user', password='A secure password 123!'
        )
        self.client.force_login(self.user)
        self.url = reverse('chat:message')

    def test_api_returns_503_retrieval_unavailable_without_messages(self):
        """When no conversation_id is passed and retrieval fails (HTTP 503),
        conversation creation is deferred until RAG succeeds. Therefore,
        neither a conversation nor any message (user or assistant) is persisted.
        """
        error = OperationalError('server closed the connection unexpectedly')
        initial_conv_count = Conversation.objects.filter(user=self.user).count()
        initial_msg_count = Message.objects.filter(conversation__user=self.user).count()

        with patch('chat.views.get_generator', return_value=StubGenerator()):
            with patch(GATE, return_value=_gate_whose_exists_raises(error)):
                response = self.client.post(
                    self.url,
                    {'message': 'question'},
                    content_type='application/json',
                )

        self.assertEqual(response.status_code, 503)
        payload = response.json()
        self.assertEqual(payload.get('code'), 'retrieval_unavailable')

        # No conversation is created on 503 failure (no orphan conversation)
        final_conv_count = Conversation.objects.filter(user=self.user).count()
        self.assertEqual(final_conv_count, initial_conv_count)

        # No user or assistant message is persisted
        final_msg_count = Message.objects.filter(conversation__user=self.user).count()
        self.assertEqual(final_msg_count, initial_msg_count)
        self.assertEqual(Message.objects.count(), 0)

    def test_existing_conversation_keeps_its_messages_unchanged(self):
        conversation = Conversation.objects.create(user=self.user)
        Message.objects.create(
            conversation=conversation, role=Message.Role.USER, content='ancien'
        )
        initial_conv_count = Conversation.objects.filter(user=self.user).count()
        error = DatabaseError('table locked')

        with patch('chat.views.get_generator', return_value=StubGenerator()):
            with patch(GATE, return_value=_gate_whose_exists_raises(error)):
                response = self.client.post(
                    self.url,
                    {'message': 'nouveau', 'conversation_id': conversation.pk},
                    content_type='application/json',
                )

        self.assertEqual(response.status_code, 503)
        # Conversation count remains strictly unchanged
        self.assertEqual(Conversation.objects.filter(user=self.user).count(), initial_conv_count)
        # Message content remains strictly intact
        self.assertEqual(conversation.messages.count(), 1)
        self.assertEqual(conversation.messages.first().content, 'ancien')
