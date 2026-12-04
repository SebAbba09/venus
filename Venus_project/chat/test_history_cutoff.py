"""R1 — chat history cutoff (M2_CHAT_HISTORY_NOT_BEFORE), tests T-R1-1..T-R1-7.

Messages created before the confidentiality fix may quote private documents
that their recipient can no longer read: they must never be re-injected into
the generator context.  Nothing is deleted or modified in the database.
No model is loaded: generators are simulated.
"""
from datetime import datetime, timedelta, timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from users.models import User
from Venus_project.settings import _parse_chat_history_not_before

from .models import Conversation, Message
from .services import GeneratedResponse
from .views import _get_recent_messages

CUTOFF = datetime(2026, 1, 1, 12, 0, 0, tzinfo=dt_timezone.utc)
OLD_SECRET = 'ANCIEN-CONFIDENTIEL passage prive zq9 du document d autrui'


class RecordingGenerator:
    """Simulated generator recording every argument it receives."""

    backend_name = 'recording'

    def __init__(self):
        self.calls = []

    def generate(self, messages=None, context=None, **kwargs):
        self.calls.append({'messages': messages, 'context': context, **kwargs})
        return GeneratedResponse(
            text='Reponse simulee.', model_name='recording-generator',
            backend=self.backend_name, sources=[],
        )


def _public_result():
    document = SimpleNamespace(pk=1, title='Doc public')
    chunk = SimpleNamespace(
        pk=1, content='Passage public sans liste.',
        document_version=SimpleNamespace(document=document),
    )
    return SimpleNamespace(chunk=chunk, score=0.9)


@override_settings(M2_CHAT_HISTORY_NOT_BEFORE=CUTOFF, M2_CONTEXT_MESSAGE_LIMIT=8)
class HistoryCutoffTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('r1_user', password='A secure password 123!')
        self.client.force_login(self.user)
        self.conversation = Conversation.objects.create(user=self.user)

    def _message(self, content, created_at, role=Message.Role.USER):
        message = Message.objects.create(
            conversation=self.conversation, role=role, content=content,
        )
        Message.objects.filter(pk=message.pk).update(created_at=created_at)
        return Message.objects.get(pk=message.pk)

    def _contents(self):
        return [item['content'] for item in _get_recent_messages(self.conversation)]

    def test_t_r1_1_messages_before_cutoff_are_excluded(self):
        self._message(OLD_SECRET, CUTOFF - timedelta(days=30), Message.Role.ASSISTANT)
        self._message('ancien-juste-avant', CUTOFF - timedelta(microseconds=1))
        self._message('nouveau', CUTOFF + timedelta(hours=1))
        self.assertEqual(self._contents(), ['nouveau'])

    def test_t_r1_2_messages_after_cutoff_are_kept_in_chronological_order(self):
        self._message('n3', CUTOFF + timedelta(minutes=3))
        self._message('n1', CUTOFF + timedelta(minutes=1), Message.Role.ASSISTANT)
        self._message('n2', CUTOFF + timedelta(minutes=2))
        self.assertEqual(self._contents(), ['n1', 'n2', 'n3'])

    def test_t_r1_3_boundary_message_exactly_at_cutoff_is_included(self):
        self._message('avant', CUTOFF - timedelta(microseconds=1))
        self._message('frontiere', CUTOFF)
        self.assertEqual(self._contents(), ['frontiere'])

    def test_t_r1_4_resumed_conversation_never_sends_old_content_to_generator(self):
        self._message('question ancienne', CUTOFF - timedelta(days=2))
        self._message(OLD_SECRET, CUTOFF - timedelta(days=2) + timedelta(seconds=1),
                      Message.Role.ASSISTANT)
        self._message('question recente', CUTOFF + timedelta(minutes=5))
        generator = RecordingGenerator()
        with patch('chat.views.get_generator', return_value=generator), \
                patch('chat.rag.retrieve', return_value=[_public_result()]):
            response = self.client.post(
                reverse('chat:message'),
                data={'message': 'Et ensuite ?', 'conversation_id': self.conversation.pk},
                content_type='application/json',
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(generator.calls), 1)
        sent = generator.calls[0]
        everything_sent = repr(sent)
        self.assertNotIn(OLD_SECRET, everything_sent)
        self.assertNotIn('question ancienne', everything_sent)
        self.assertEqual(
            [item['content'] for item in sent['messages']],
            ['question recente', 'Et ensuite ?'],
        )

    def test_t_r1_5_old_messages_stay_unchanged_in_database(self):
        old = self._message(OLD_SECRET, CUTOFF - timedelta(days=10), Message.Role.ASSISTANT)
        snapshot = list(Message.objects.order_by('pk').values_list(
            'pk', 'conversation_id', 'role', 'content', 'created_at'))
        with patch('chat.views.get_generator', return_value=RecordingGenerator()), \
                patch('chat.rag.retrieve', return_value=[_public_result()]):
            self.client.post(
                reverse('chat:message'),
                data={'message': 'Suite', 'conversation_id': self.conversation.pk},
                content_type='application/json',
            )
        after = list(Message.objects.order_by('pk').values_list(
            'pk', 'conversation_id', 'role', 'content', 'created_at'))
        self.assertEqual(after[:len(snapshot)], snapshot)
        self.assertEqual(Message.objects.get(pk=old.pk).content, OLD_SECRET)
        self.assertTrue(Conversation.objects.filter(pk=self.conversation.pk).exists())

    def test_t_r1_6_limit_applies_after_filtering(self):
        for idx in range(10):
            self._message(f'old-{idx}', CUTOFF - timedelta(hours=1) + timedelta(minutes=idx))
        for idx in range(3):
            self._message(f'new-{idx}', CUTOFF + timedelta(minutes=idx))
        self.assertEqual(self._contents(), ['new-0', 'new-1', 'new-2'])
        for idx in range(3, 12):
            self._message(f'new-{idx}', CUTOFF + timedelta(minutes=idx))
        self.assertEqual(self._contents(), [f'new-{idx}' for idx in range(4, 12)])

    def test_t_r1_7b_no_silent_fallback_when_setting_is_missing_or_none(self):
        self._message('nouveau', CUTOFF + timedelta(minutes=1))
        with self.settings(M2_CHAT_HISTORY_NOT_BEFORE=None):
            with self.assertRaises(ValueError):
                _get_recent_messages(self.conversation)
        with self.settings():
            del settings.M2_CHAT_HISTORY_NOT_BEFORE
            with self.assertRaises(AttributeError):
                _get_recent_messages(self.conversation)


class HistoryCutoffConfigurationTests(SimpleTestCase):
    def test_t_r1_7_invalid_configurations_are_refused(self):
        for raw in (None, '', '   ', 'pas-une-date', '2026-13-01T00:00:00+00:00',
                    '2026-12-03T21:00:00', '2026-12-03'):
            with self.subTest(raw=raw):
                with self.assertRaises(ImproperlyConfigured):
                    _parse_chat_history_not_before(raw)

    def test_t_r1_7_explicit_offsets_are_accepted(self):
        utc = _parse_chat_history_not_before('2026-12-03T21:00:00.123456+00:00')
        self.assertEqual(utc, datetime(2026, 12, 3, 21, 0, 0, 123456, tzinfo=dt_timezone.utc))
        shifted = _parse_chat_history_not_before('2026-12-03T22:00:00+01:00')
        self.assertEqual(shifted, datetime(2026, 12, 3, 21, 0, 0, tzinfo=dt_timezone.utc))

    def test_t_r1_7_loaded_setting_is_timezone_aware(self):
        value = settings.M2_CHAT_HISTORY_NOT_BEFORE
        self.assertIsNotNone(value.utcoffset())
