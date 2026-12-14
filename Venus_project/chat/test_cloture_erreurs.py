"""Closure tests: technical configuration errors keep the 503 contract.

Scenarios S-27..S-29 of PLAN_TESTS_CIBLES_V2.md.  SQLite-compatible: the
failure happens before any vector search.
"""
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from knowledge.access import STUDENT_GROUP
from knowledge.embeddings import reset_embedding_provider_cache
from knowledge.models import Category, Document, DocumentChunk, DocumentVersion
from users.models import User

from .models import Message


class EmbeddingProviderConfigurationErrorTests(TestCase):
    def setUp(self):
        reset_embedding_provider_cache()
        self.addCleanup(reset_embedding_provider_cache)
        group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        self.user = User.objects.create_user('cl_err_student', password='pass-1234')
        self.user.groups.add(group)
        category = Category.objects.create(name='DEMO - Erreurs', slug='demo-erreurs')
        document = Document.objects.create(
            title='DEMO - Erreurs', category=category,
            access_level=Document.AccessLevel.STUDENT, status=Document.Status.ACTIVE,
        )
        version = DocumentVersion.objects.create(
            document=document, version_number=1, file='demo.txt',
            original_filename='demo.txt', checksum='e' * 64,
        )
        DocumentChunk.objects.create(document_version=version, chunk_index=0, content='texte')
        self.client.force_login(self.user)

    def _post(self):
        return self.client.post(
            reverse('chat:message'),
            data={'message': 'Question ?'},
            content_type='application/json',
        )

    @override_settings(M2_EMBEDDING_PROVIDER='unknown-provider', M2_GENERATOR_BACKEND='stub')
    def test_unknown_provider_returns_503_not_500(self):
        with self.assertLogs('chat.rag', level='ERROR') as captured:
            response = self._post()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['code'], 'retrieval_not_configured')
        self.assertIn('pas configurée', response.json()['error'])
        self.assertNotIn('unknown-provider', response.content.decode())
        self.assertTrue(any('RAG configuration error' in line for line in captured.output))
        self.assertFalse(Message.objects.exists())

    @override_settings(M2_EMBEDDING_PROVIDER='stub', M2_EMBEDDING_DIMENSION=0,
                       M2_GENERATOR_BACKEND='stub')
    def test_invalid_stub_dimension_returns_503(self):
        response = self._post()
        self.assertEqual(response.status_code, 503)

    @override_settings(M2_GENERATOR_BACKEND='stub')
    def test_unexpected_exception_is_not_converted_to_503(self):
        """A programming error must stay a traceable 500, not a fake outage."""
        with patch(
            'knowledge.retrieval.get_embedding_provider',
            side_effect=ZeroDivisionError('bug'),
        ):
            with self.assertRaises(ZeroDivisionError):
                self._post()
