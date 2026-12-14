"""
End-to-end contract tests for the Venus M2 RAG pipeline.

An artificial provider uses the exact A1 metadata
(qwen3 / Qwen/Qwen3-Embedding-0.6B / pinned revision / 1024), but its
vectors are deterministic fixtures, not embeddings calculated by Qwen.
No Qwen or Transformers model is ever loaded and this module executes
no SQL at import time.

PostgreSQL prerequisite: migration knowledge.0003 only checks that the
``vector`` extension is present and aborts otherwise; it never creates it.
The test database must be created from a template that already provides
``vector`` (template1 or M2_TEST_DATABASE_TEMPLATE). Without it, test
database setup fails during migrate instead of skipping these tests.

The main fixture document is PRIVATE and owned by a group-less user, so the
corpus authorised for that user is exactly the fixture whatever else the
test database contains. Persistence assertions are scoped to fixture rows.
Reserved user identifiers and the category name/slug must be absent:
setUpTestData fails explicitly before any fixture creation on collision.

Retrieval has no relevance threshold. Unrelated queries may still return
candidates; the empty-result orchestration test explicitly mocks retrieval.
"""
import hashlib
import math
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth.models import Group
from django.db import connection
from django.db.models import Q
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from chat.models import Conversation, Message
from chat.rag import (
    GROUNDED_ABSTENTION_MARKER,
    INSUFFICIENT_CONTEXT_MESSAGE,
    MAX_CONTEXT_CHARS,
    answer_with_retrieval,
)
from chat.services import (
    GeneratedResponse,
    GeneratorConfigurationError,
    TransformersGenerator,
)
from users.models import User

from .access import (
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    authorized_chunks_for_retrieval,
    can_view_document,
)
from .embedding_service import PIPELINE_VERSION, persist_document_version_embeddings
from .models import (
    Category,
    ChunkEmbedding,
    Document,
    DocumentChunk,
    DocumentVersion,
)
from .qwen_embeddings import Qwen3EmbeddingProvider
from .retrieval import MAX_TOP_K, RetrievalError, retrieve


A1_PROVIDER = 'qwen3'
A1_MODEL_NAME = 'Qwen/Qwen3-Embedding-0.6B'
A1_MODEL_REVISION = '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
A1_DIMENSION = 1024
RESERVED_DIMENSIONS = 3

DOCUMENT_TITLE = 'DEMO - Règlement des examens ESTM'
FORBIDDEN_TITLE = 'DEMO - Dossier du personnel ESTM'
STUDENT_TITLE = 'DEMO - Calendrier étudiant ESTM'

CHUNK_CONTENTS = (
    "Les examens de l'ESTM ont lieu en janvier et en juin.",
    "Une absence injustifiée à un examen entraîne la note de zéro.",
    "La durée standard d'un examen écrit à l'ESTM est de deux heures.",
)

QUERY_CALENDAR = "Quand ont lieu les examens de l'ESTM ?"
QUERY_ABSENCE = "Quelle sanction pour une absence injustifiée ?"
QUERY_DURATION = "Quelle est la durée standard d'un examen écrit ?"
QUERY_RANKING = "examens ESTM"
QUERY_UNRELATED = "recette de cuisine au chocolat"

RANKING_WEIGHTS = (3.0, 2.0, 1.0)
RANKING_SCORES = tuple(weight / math.sqrt(14.0) for weight in RANKING_WEIGHTS)


def _unit(weights):
    norm = math.sqrt(sum(weight * weight for weight in weights))
    vector = [0.0] * A1_DIMENSION
    for index, weight in enumerate(weights):
        vector[index] = weight / norm
    return vector


def _fallback_vector(text):
    digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
    span = A1_DIMENSION - RESERVED_DIMENSIONS
    dimension = RESERVED_DIMENSIONS + int(digest[:8], 16) % span
    vector = [0.0] * A1_DIMENSION
    vector[dimension] = 1.0
    return vector


_KNOWN_VECTORS = {
    CHUNK_CONTENTS[0]: _unit((1.0, 0.0, 0.0)),
    CHUNK_CONTENTS[1]: _unit((0.0, 1.0, 0.0)),
    CHUNK_CONTENTS[2]: _unit((0.0, 0.0, 1.0)),
    QUERY_CALENDAR: _unit((1.0, 0.0, 0.0)),
    QUERY_ABSENCE: _unit((0.0, 1.0, 0.0)),
    QUERY_DURATION: _unit((0.0, 0.0, 1.0)),
    QUERY_RANKING: _unit(RANKING_WEIGHTS),
}


def deterministic_vector(text):
    if text in _KNOWN_VECTORS:
        return list(_KNOWN_VECTORS[text])
    return _fallback_vector(text)


def _norm(vector):
    return math.sqrt(sum(value * value for value in vector))


def _non_zero_dimensions(vector):
    return {index for index, value in enumerate(vector) if value != 0.0}


class DeterministicQwen3Provider:
    provider_name = A1_PROVIDER
    model_name = A1_MODEL_NAME
    model_revision = A1_MODEL_REVISION
    dimension = A1_DIMENSION
    supports_persistence = True

    def __init__(self):
        self.document_calls = []
        self.query_calls = []

    def embed_documents(self, texts):
        texts = list(texts)
        self.document_calls.append(texts)
        return [deterministic_vector(text) for text in texts]

    def embed_queries(self, texts):
        texts = list(texts)
        self.query_calls.append(texts)
        return [deterministic_vector(text) for text in texts]

    def embed(self, text):
        return self.embed_documents([text])[0]

    def embed_many(self, texts):
        return self.embed_documents(texts)


class ExplodingQueryProvider(DeterministicQwen3Provider):
    def embed_queries(self, texts):
        raise RuntimeError('embedding backend unreachable')


class RecordingGenerator:
    backend_name = 'e2e-generator'
    model_name = 'e2e-generator'

    def __init__(self, text='Réponse documentaire E2E.', error=None):
        self.text = text
        self.error = error
        self.calls = []

    def generate(self, messages=None, context=None, **kwargs):
        self.calls.append({'messages': messages, 'context': context, **kwargs})
        if self.error is not None:
            raise self.error
        return GeneratedResponse(
            text=self.text,
            model_name=self.model_name,
            backend=self.backend_name,
            sources=[],
        )


_requires_pg = skipUnless(
    connection.vendor == 'postgresql',
    'Requires PostgreSQL whose test database template already provides the '
    'vector extension; migration 0003 only checks for it.',
)


class _E2EBase(TestCase):
    INDEX_IN_TEST_DATA = True

    @classmethod
    def setUpTestData(cls):
        reserved_usernames = (
            'e2e_owner', 'e2e_student', 'e2e_staff', 'e2e_other', 'e2e_admin',
        )
        collisions = list(
            User.objects.filter(username__in=reserved_usernames)
            .order_by('username')
            .values_list('username', flat=True)
        )
        category_collision = Category.objects.filter(
            Q(slug='demo-e2e-rag') | Q(name='DEMO - E2E RAG')
        ).exists()
        if collisions or category_collision:
            raise RuntimeError(
                'E2E fixture precondition failed: reserved identifiers already '
                f'exist (users={collisions!r}, category={category_collision}). '
                'Use a test database without these reserved identifiers; '
                'no pre-existing data will be reused, changed or deleted.'
            )

        cls.student_group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        cls.staff_group, _ = Group.objects.get_or_create(name=STAFF_GROUP)
        cls.admin_group, _ = Group.objects.get_or_create(name=DOCUMENT_ADMIN_GROUP)

        cls.owner = User.objects.create_user(
            username='e2e_owner', password='E2ePass123!'
        )
        cls.student = User.objects.create_user(
            username='e2e_student', password='E2ePass123!'
        )
        cls.student.groups.add(cls.student_group)
        cls.staff = User.objects.create_user(
            username='e2e_staff', password='E2ePass123!'
        )
        cls.staff.groups.add(cls.staff_group)
        cls.other = User.objects.create_user(
            username='e2e_other', password='E2ePass123!'
        )

        cls.admin = User.objects.create_user(
            username='e2e_admin', password='E2ePass123!'
        )
        cls.admin.groups.add(cls.admin_group)

        cls.category = Category.objects.create(
            slug='demo-e2e-rag',
            name='DEMO - E2E RAG',
        )
        cls.document = Document.objects.create(
            title=DOCUMENT_TITLE,
            category=cls.category,
            access_level=Document.AccessLevel.PRIVATE,
            owner=cls.owner,
            status=Document.Status.ACTIVE,
        )
        cls.version = DocumentVersion.objects.create(
            document=cls.document,
            version_number=1,
            file='demo-e2e-reglement.txt',
            original_filename='demo-e2e-reglement.txt',
            checksum='d' * 64,
        )
        cls.chunks = [
            DocumentChunk.objects.create(
                document_version=cls.version,
                chunk_index=index,
                content=content,
            )
            for index, content in enumerate(CHUNK_CONTENTS)
        ]

        cls.provider = DeterministicQwen3Provider()
        if cls.INDEX_IN_TEST_DATA:
            cls.index_stats = persist_document_version_embeddings(
                cls.version.pk, cls.provider
            )

    def setUp(self):
        self.provider.document_calls.clear()
        self.provider.query_calls.clear()
        for target, attribute in (
            (Qwen3EmbeddingProvider, '_load_model'),
            (TransformersGenerator, '_load'),
        ):
            patcher = patch.object(
                target,
                attribute,
                side_effect=AssertionError('The E2E suite must not load a model.'),
            )
            tripwire = patcher.start()
            self.addCleanup(patcher.stop)
            # retrieval.py and rag.py swallow provider/generator exceptions,
            # so the side effect alone could go unnoticed.
            self.addCleanup(
                self._assert_tripwire_untouched,
                tripwire,
                f'{target.__name__}.{attribute}',
            )

    def _assert_tripwire_untouched(self, tripwire, label):
        self.assertFalse(tripwire.called, f'{label} was called.')

    def _fixture_embeddings(self):
        return ChunkEmbedding.objects.filter(chunk__document_version=self.version)

    def _retrieve(self, query, user, top_k=5, provider=None):
        return retrieve(
            query,
            user,
            top_k=top_k,
            provider=provider or self.provider,
        )

    def _answer(self, query, user, generator, top_k=5, provider=None):
        return answer_with_retrieval(
            query,
            user,
            messages=[{'role': 'user', 'content': query}],
            generator=generator,
            top_k=top_k,
            provider=provider or self.provider,
        )


class DeterministicProviderContractTests(SimpleTestCase):
    def test_provider_matches_the_a1_identity(self):
        provider = DeterministicQwen3Provider()
        self.assertEqual(provider.provider_name, 'qwen3')
        self.assertEqual(provider.model_name, 'Qwen/Qwen3-Embedding-0.6B')
        self.assertEqual(provider.model_revision, A1_MODEL_REVISION)
        self.assertEqual(provider.dimension, 1024)
        self.assertIs(provider.supports_persistence, True)

    def test_reserved_dimensions_carry_one_hot_vectors(self):
        vectors = DeterministicQwen3Provider().embed_documents(CHUNK_CONTENTS)
        self.assertEqual(len(vectors), 3)
        for expected_dimension, vector in enumerate(vectors):
            self.assertEqual(len(vector), A1_DIMENSION)
            self.assertEqual(_non_zero_dimensions(vector), {expected_dimension})
            self.assertEqual(vector[expected_dimension], 1.0)
            self.assertAlmostEqual(_norm(vector), 1.0, places=12)

    def test_every_query_has_a_deterministic_normalised_vector(self):
        provider = DeterministicQwen3Provider()
        for query in (
            QUERY_CALENDAR,
            QUERY_ABSENCE,
            QUERY_DURATION,
            QUERY_RANKING,
            QUERY_UNRELATED,
        ):
            with self.subTest(query=query):
                first = provider.embed_queries([query])[0]
                second = provider.embed_queries([query])[0]
                self.assertEqual(first, second)
                self.assertEqual(len(first), A1_DIMENSION)
                self.assertAlmostEqual(_norm(first), 1.0, places=12)
                self.assertTrue(all(math.isfinite(value) for value in first))

    def test_fallback_vectors_stay_outside_reserved_dimensions(self):
        for text in (QUERY_UNRELATED, 'azerty', 'texte inconnu'):
            with self.subTest(text=text):
                vector = DeterministicQwen3Provider().embed_queries([text])[0]
                dimensions = _non_zero_dimensions(vector)
                self.assertEqual(len(dimensions), 1)
                self.assertGreaterEqual(min(dimensions), RESERVED_DIMENSIONS)
                self.assertLess(max(dimensions), A1_DIMENSION)

    def test_ranking_scores_are_normalised_and_descending(self):
        provider = DeterministicQwen3Provider()
        query_vector = provider.embed_queries([QUERY_RANKING])[0]
        self.assertAlmostEqual(_norm(query_vector), 1.0, places=12)
        chunk_vectors = provider.embed_documents(CHUNK_CONTENTS)
        scores = [
            sum(a * b for a, b in zip(query_vector, chunk_vector))
            for chunk_vector in chunk_vectors
        ]
        for expected, actual in zip(RANKING_SCORES, scores):
            self.assertAlmostEqual(actual, expected, places=12)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertGreater(scores[0], scores[1])
        self.assertGreater(scores[1], scores[2])


@_requires_pg
class IndexationE2ETests(_E2EBase):
    INDEX_IN_TEST_DATA = False

    def test_indexation_starts_empty_then_creates_three_embeddings(self):
        self.assertEqual(self._fixture_embeddings().count(), 0)
        stats = persist_document_version_embeddings(self.version.pk, self.provider)
        self.assertEqual(stats, {'total': 3, 'created': 3, 'reused': 0})
        self.assertEqual(self._fixture_embeddings().count(), 3)
        self.assertEqual(self.provider.document_calls, [list(CHUNK_CONTENTS)])

    def test_indexation_stores_the_exact_a1_identity(self):
        persist_document_version_embeddings(self.version.pk, self.provider)
        rows = self._fixture_embeddings().order_by('chunk_id')
        self.assertEqual(rows.count(), 3)
        for row in rows:
            self.assertEqual(row.embedding_provider, A1_PROVIDER)
            self.assertEqual(row.model_name, A1_MODEL_NAME)
            self.assertEqual(row.model_revision, A1_MODEL_REVISION)
            self.assertEqual(row.pipeline_version, PIPELINE_VERSION)

    def test_indexation_stores_unit_vectors(self):
        persist_document_version_embeddings(self.version.pk, self.provider)
        for index, chunk in enumerate(self.chunks):
            row = ChunkEmbedding.objects.get(chunk=chunk)
            self.assertEqual(len(row.embedding), A1_DIMENSION)
            self.assertAlmostEqual(_norm(row.embedding), 1.0, places=5)
            self.assertEqual(row.embedding, deterministic_vector(chunk.content))
            self.assertEqual(_non_zero_dimensions(row.embedding), {index})

    def test_indexation_stores_the_content_hash(self):
        persist_document_version_embeddings(self.version.pk, self.provider)
        for chunk in self.chunks:
            row = ChunkEmbedding.objects.get(chunk=chunk)
            expected = hashlib.sha256(chunk.content.encode('utf-8')).hexdigest()
            self.assertEqual(row.content_sha256, expected)
            self.assertEqual(row.content_sha256, chunk.content_sha256)

    def test_reindexing_is_idempotent_and_does_not_reencode(self):
        first = persist_document_version_embeddings(self.version.pk, self.provider)
        second = persist_document_version_embeddings(self.version.pk, self.provider)
        self.assertEqual(first, {'total': 3, 'created': 3, 'reused': 0})
        self.assertEqual(second, {'total': 3, 'created': 0, 'reused': 3})
        self.assertEqual(self._fixture_embeddings().count(), 3)
        self.assertEqual(self.provider.document_calls, [list(CHUNK_CONTENTS), []])


@_requires_pg
class RetrievalE2ETests(_E2EBase):
    def _create_document_chunk(self, title, access_level, checksum):
        document = Document.objects.create(
            title=title,
            category=self.category,
            access_level=access_level,
            status=Document.Status.ACTIVE,
        )
        version = DocumentVersion.objects.create(
            document=document,
            version_number=1,
            file=f'demo-e2e-{access_level}.txt',
            original_filename=f'demo-e2e-{access_level}.txt',
            checksum=checksum,
        )
        return DocumentChunk.objects.create(
            document_version=version,
            chunk_index=0,
            content=CHUNK_CONTENTS[0],
        )

    def _create_staff_document(self):
        return self._create_document_chunk(
            FORBIDDEN_TITLE, Document.AccessLevel.STAFF, 'e' * 64
        )

    def _create_student_document(self):
        return self._create_document_chunk(
            STUDENT_TITLE, Document.AccessLevel.STUDENT, 'f' * 64
        )

    def _scores_by_chunk(self, query, user):
        return {
            result.chunk.pk: result.score
            for result in self._retrieve(query, user, top_k=MAX_TOP_K)
        }

    def test_indexed_fixture_has_three_matching_embeddings(self):
        self.assertEqual(self.index_stats, {'total': 3, 'created': 3, 'reused': 0})
        self.assertEqual(self._fixture_embeddings().count(), 3)
        for index, chunk in enumerate(self.chunks):
            row = ChunkEmbedding.objects.get(chunk=chunk)
            self.assertEqual(row.embedding, deterministic_vector(chunk.content))
            self.assertEqual(row.content_sha256, chunk.content_sha256)
            self.assertEqual(_non_zero_dimensions(row.embedding), {index})

    def test_targeted_query_ranks_its_chunk_first(self):
        for query, index in (
            (QUERY_CALENDAR, 0),
            (QUERY_ABSENCE, 1),
            (QUERY_DURATION, 2),
        ):
            with self.subTest(query=query):
                results = self._retrieve(query, self.owner)
                self.assertEqual(len(results), 3)
                self.assertEqual(results[0].chunk.pk, self.chunks[index].pk)
                self.assertAlmostEqual(results[0].score, 1.0, places=5)

    def test_ranking_query_scores_are_exact_and_descending(self):
        results = self._retrieve(QUERY_RANKING, self.owner)
        self.assertEqual(len(results), 3)
        scores = [result.score for result in results]
        for expected, actual in zip(RANKING_SCORES, scores):
            self.assertAlmostEqual(actual, expected, places=5)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(
            [result.chunk.pk for result in results],
            [chunk.pk for chunk in self.chunks],
        )

    def test_results_carry_the_exact_a1_identity(self):
        results = self._retrieve(QUERY_RANKING, self.owner)
        self.assertEqual(len(results), 3)
        for result in results:
            self.assertEqual(result.model_name, A1_MODEL_NAME)
            self.assertEqual(result.model_revision, A1_MODEL_REVISION)

    def test_scores_are_finite_and_within_cosine_bounds(self):
        results = self._retrieve(QUERY_RANKING, self.owner)
        self.assertEqual(len(results), 3)
        for result in results:
            self.assertTrue(math.isfinite(result.score))
            self.assertGreaterEqual(result.score, -1.0 - 1e-6)
            self.assertLessEqual(result.score, 1.0 + 1e-6)

    def test_top_k_returns_exactly_one_result(self):
        results = self._retrieve(QUERY_CALENDAR, self.owner, top_k=1)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].chunk.pk, self.chunks[0].pk)

    def test_query_is_encoded_once_through_embed_queries(self):
        self._retrieve(QUERY_CALENDAR, self.owner)
        self.assertEqual(self.provider.query_calls, [[QUERY_CALENDAR]])

    def test_unauthenticated_user_gets_no_result_and_no_encoding(self):
        self.assertEqual(self._retrieve(QUERY_CALENDAR, None), [])
        self.assertEqual(self.provider.query_calls, [])

    def test_unauthorised_user_gets_no_result_and_no_encoding(self):
        self.assertEqual(self._retrieve(QUERY_CALENDAR, self.other), [])
        self.assertEqual(self.provider.query_calls, [])

    def test_acl_excludes_tied_chunks_outside_role_or_ownership(self):
        forbidden_chunk = self._create_staff_document()
        student_chunk = self._create_student_document()
        for chunk in (forbidden_chunk, student_chunk):
            persist_document_version_embeddings(
                chunk.document_version_id, self.provider
            )
        fixture_ids = {chunk.pk for chunk in self.chunks}

        student_scores = self._scores_by_chunk(QUERY_CALENDAR, self.student)
        self.assertNotIn(forbidden_chunk.pk, student_scores)
        self.assertIn(student_chunk.pk, student_scores)
        self.assertAlmostEqual(student_scores[student_chunk.pk], 1.0, places=5)
        self.assertTrue(fixture_ids.isdisjoint(student_scores))

        staff_scores = self._scores_by_chunk(QUERY_CALENDAR, self.staff)
        self.assertIn(forbidden_chunk.pk, staff_scores)
        self.assertIn(student_chunk.pk, staff_scores)
        self.assertAlmostEqual(staff_scores[forbidden_chunk.pk], 1.0, places=5)
        self.assertTrue(fixture_ids.isdisjoint(staff_scores))

        owner_scores = self._scores_by_chunk(QUERY_CALENDAR, self.owner)
        self.assertEqual(set(owner_scores), fixture_ids)

    def test_admin_acl_includes_active_current_chunks_but_not_foreign_private(self):
        student_chunk = self._create_student_document()
        staff_chunk = self._create_staff_document()
        old_admin_chunk = self._create_document_chunk(
            'DEMO - Administration ESTM', Document.AccessLevel.ADMIN, 'a' * 64
        )
        admin_version = DocumentVersion.objects.create(
            document=old_admin_chunk.document_version.document,
            version_number=2,
            file='demo-e2e-admin-v2.txt',
            original_filename='demo-e2e-admin-v2.txt',
            checksum='b' * 64,
        )
        current_admin_chunk = DocumentChunk.objects.create(
            document_version=admin_version,
            chunk_index=0,
            content=CHUNK_CONTENTS[0],
        )
        inactive_chunk = self._create_document_chunk(
            'DEMO - Document inactif ESTM', Document.AccessLevel.STAFF, 'c' * 64
        )
        inactive_document = inactive_chunk.document_version.document
        inactive_document.status = Document.Status.INACTIVE
        inactive_document.save(update_fields=['status'])

        self.assertFalse(self.admin.is_superuser)
        self.assertTrue(can_view_document(self.admin, inactive_document))
        admin_ids = set(
            authorized_chunks_for_retrieval(self.admin)
            .filter(document_version__document__category=self.category)
            .values_list('pk', flat=True)
        )
        # self.chunks belong to a PRIVATE document owned by self.owner: the
        # document administrator must never retrieve them (closure V2).
        self.assertEqual(
            admin_ids,
            {student_chunk.pk, staff_chunk.pk, current_admin_chunk.pk},
        )
        self.assertTrue(
            {chunk.pk for chunk in self.chunks}.isdisjoint(admin_ids)
        )
        self.assertNotIn(old_admin_chunk.pk, admin_ids)
        self.assertNotIn(inactive_chunk.pk, admin_ids)
        for user, expected_ids in (
            (self.student, {student_chunk.pk}),
            (self.staff, {student_chunk.pk, staff_chunk.pk}),
            (self.other, set()),
        ):
            with self.subTest(user=user.username):
                actual_ids = set(
                    authorized_chunks_for_retrieval(user)
                    .filter(document_version__document__category=self.category)
                    .values_list('pk', flat=True)
                )
                self.assertEqual(actual_ids, expected_ids)

    def test_foreign_identity_embeddings_are_excluded(self):
        chunk = self.chunks[0]
        vector = deterministic_vector(chunk.content)
        variants = (
            {
                'embedding_provider': 'other',
                'model_name': A1_MODEL_NAME,
                'model_revision': A1_MODEL_REVISION,
                'pipeline_version': PIPELINE_VERSION,
            },
            {
                'embedding_provider': A1_PROVIDER,
                'model_name': 'other/model',
                'model_revision': A1_MODEL_REVISION,
                'pipeline_version': PIPELINE_VERSION,
            },
            {
                'embedding_provider': A1_PROVIDER,
                'model_name': A1_MODEL_NAME,
                'model_revision': '0' * 40,
                'pipeline_version': PIPELINE_VERSION,
            },
            {
                'embedding_provider': A1_PROVIDER,
                'model_name': A1_MODEL_NAME,
                'model_revision': A1_MODEL_REVISION,
                'pipeline_version': 'other-pipeline',
            },
        )
        for identity in variants:
            ChunkEmbedding.objects.create(
                chunk=chunk,
                embedding=vector,
                content_sha256=chunk.content_sha256,
                **identity,
            )

        results = self._retrieve(QUERY_CALENDAR, self.owner)
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0].chunk.pk, self.chunks[0].pk)
        self.assertEqual(
            {result.chunk.pk for result in results},
            {chunk.pk for chunk in self.chunks},
        )
        self.assertEqual(
            {result.model_revision for result in results},
            {A1_MODEL_REVISION},
        )

    def test_stale_content_hash_embedding_is_excluded(self):
        chunk = self.chunks[0]
        ChunkEmbedding.objects.create(
            chunk=chunk,
            embedding=deterministic_vector(chunk.content),
            embedding_provider=A1_PROVIDER,
            model_name=A1_MODEL_NAME,
            model_revision=A1_MODEL_REVISION,
            content_sha256='0' * 64,
            pipeline_version=PIPELINE_VERSION,
        )
        results = self._retrieve(QUERY_CALENDAR, self.owner)
        self.assertEqual(len(results), 3)
        self.assertEqual(
            {result.chunk.pk for result in results},
            {chunk.pk for chunk in self.chunks},
        )


@_requires_pg
class RagOrchestrationE2ETests(_E2EBase):
    def test_empty_retrieval_abstains_without_calling_generator(self):
        generator = RecordingGenerator()
        with patch('chat.rag.retrieve', return_value=[]) as mocked_retrieve:
            with patch.object(generator, 'generate') as mocked_generate:
                outcome = self._answer(QUERY_CALENDAR, self.owner, generator)
        mocked_retrieve.assert_called_once_with(
            QUERY_CALENDAR, self.owner, top_k=5, provider=self.provider
        )
        self.assertEqual(outcome.status, 'insufficient_context')
        self.assertEqual(outcome.retrieved_count, 0)
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.sources, [])
        mocked_generate.assert_not_called()
        self.assertEqual(generator.calls, [])

    def test_answered_outcome_carries_exact_sources_and_response(self):
        generator = RecordingGenerator()
        outcome = self._answer(QUERY_RANKING, self.owner, generator)
        self.assertEqual(outcome.status, 'answered')
        self.assertEqual(outcome.response.text, generator.text)
        self.assertEqual(outcome.retrieved_count, 3)
        self.assertEqual(len(outcome.sources), 3)
        self.assertEqual(
            [source['chunk_id'] for source in outcome.sources],
            [chunk.pk for chunk in self.chunks],
        )
        for source, expected_score in zip(outcome.sources, RANKING_SCORES):
            self.assertEqual(source['document_id'], self.document.pk)
            self.assertEqual(source['title'], DOCUMENT_TITLE)
            self.assertAlmostEqual(source['score'], expected_score, places=5)

    def test_generator_receives_exact_context_and_grounding_flags(self):
        generator = RecordingGenerator()
        self._answer(QUERY_RANKING, self.owner, generator)
        self.assertEqual(len(generator.calls), 1)
        call = generator.calls[0]
        expected_context = "\n\n".join(
            f"[Source {index} — {DOCUMENT_TITLE}]\n{content}"
            for index, content in enumerate(CHUNK_CONTENTS, start=1)
        )
        self.assertLessEqual(len(expected_context), MAX_CONTEXT_CHARS)
        self.assertEqual(call['context'], expected_context)
        self.assertEqual(
            call['messages'],
            [{'role': 'user', 'content': QUERY_RANKING}],
        )
        self.assertIs(call['grounding_required'], True)
        self.assertEqual(call['abstention_marker'], GROUNDED_ABSTENTION_MARKER)

    def test_marker_in_generation_produces_insufficient_context(self):
        generator = RecordingGenerator(
            text=f"Indéterminé. {GROUNDED_ABSTENTION_MARKER}"
        )
        outcome = self._answer(QUERY_RANKING, self.owner, generator)
        self.assertEqual(outcome.status, 'insufficient_context')
        self.assertIsNone(outcome.response)
        self.assertEqual(len(outcome.sources), 3)
        self.assertEqual(outcome.retrieved_count, 3)

    def test_unauthenticated_user_gets_insufficient_context(self):
        generator = RecordingGenerator()
        outcome = self._answer(QUERY_CALENDAR, None, generator)
        self.assertEqual(outcome.status, 'insufficient_context')
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.sources, [])
        self.assertEqual(outcome.retrieved_count, 0)
        self.assertEqual(generator.calls, [])

    def test_unauthorised_user_gets_insufficient_context(self):
        generator = RecordingGenerator()
        outcome = self._answer(QUERY_CALENDAR, self.other, generator)
        self.assertEqual(outcome.status, 'insufficient_context')
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.sources, [])
        self.assertEqual(outcome.retrieved_count, 0)
        self.assertEqual(generator.calls, [])

    def test_retrieval_error_produces_retrieval_error_code(self):
        generator = RecordingGenerator()
        outcome = self._answer(
            QUERY_CALENDAR,
            self.owner,
            generator,
            provider=ExplodingQueryProvider(),
        )
        self.assertEqual(outcome.status, 'error')
        self.assertEqual(outcome.error_code, 'retrieval_unavailable')
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.sources, [])
        self.assertEqual(generator.calls, [])

    def test_general_retrieval_error_aborts_without_calling_generator(self):
        generator = RecordingGenerator()
        with patch(
            'chat.rag.retrieve', side_effect=RetrievalError('db down')
        ) as mocked_retrieve:
            with patch.object(generator, 'generate') as mocked_generate:
                outcome = self._answer(QUERY_CALENDAR, self.owner, generator)
        mocked_retrieve.assert_called_once_with(
            QUERY_CALENDAR, self.owner, top_k=5, provider=self.provider
        )
        self.assertEqual(outcome.status, 'error')
        self.assertEqual(outcome.error_code, 'retrieval_unavailable')
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.sources, [])
        self.assertEqual(outcome.retrieved_count, 0)
        mocked_generate.assert_not_called()
        self.assertEqual(generator.calls, [])

    def test_configuration_error_produces_retrieval_error_code(self):
        provider = DeterministicQwen3Provider()
        provider.model_revision = '0' * 40
        outcome = self._answer(
            QUERY_CALENDAR,
            self.owner,
            RecordingGenerator(),
            provider=provider,
        )
        self.assertEqual(outcome.status, 'error')
        self.assertEqual(outcome.error_code, 'retrieval_not_configured')
        self.assertEqual(outcome.retrieved_count, 0)
        self.assertEqual(provider.query_calls, [])

    def test_generator_exception_produces_generation_error_code(self):
        generator = RecordingGenerator(error=RuntimeError('OOM'))
        outcome = self._answer(QUERY_RANKING, self.owner, generator)
        self.assertEqual(outcome.status, 'error')
        self.assertEqual(outcome.error_code, 'generation_unavailable')
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.sources, [])
        self.assertEqual(outcome.retrieved_count, 3)
        self.assertEqual(len(generator.calls), 1)

    def test_empty_generation_produces_generation_error_code(self):
        generator = RecordingGenerator(text='   ')
        outcome = self._answer(QUERY_RANKING, self.owner, generator)
        self.assertEqual(outcome.status, 'error')
        self.assertEqual(outcome.error_code, 'generation_unavailable')
        self.assertEqual(outcome.sources, [])
        self.assertEqual(outcome.retrieved_count, 3)


@_requires_pg
class ApiContractE2ETests(_E2EBase):
    def _post(self, message, generator, user=None, provider=None):
        self.client.force_login(user or self.owner)
        with patch('chat.views.get_generator', return_value=generator):
            with patch(
                'knowledge.retrieval.get_embedding_provider',
                return_value=provider or self.provider,
            ):
                return self.client.post(
                    reverse('chat:message'),
                    data={'message': message},
                    content_type='application/json',
                )

    def _messages_of(self, user):
        return Message.objects.filter(conversation__user=user)

    def _conversations_of(self, user):
        return Conversation.objects.filter(user=user)

    def test_api_answered_returns_200_with_exact_payload(self):
        generator = RecordingGenerator()
        response = self._post(QUERY_RANKING, generator)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            data['conversation_id'],
            self._conversations_of(self.owner).get().pk,
        )
        self.assertEqual(data['response'], generator.text)
        self.assertEqual(data['model'], generator.model_name)
        self.assertEqual(data['backend'], generator.backend_name)
        self.assertEqual(
            data['rag'],
            {'status': 'answered', 'retrieved_count': 3, 'coverage': 'complete', 'mode': 'generation', 'truncated': False},
        )
        self.assertEqual(
            [source['chunk_id'] for source in data['sources']],
            [chunk.pk for chunk in self.chunks],
        )
        for source, expected_score in zip(data['sources'], RANKING_SCORES):
            self.assertEqual(source['document_id'], self.document.pk)
            self.assertEqual(source['title'], DOCUMENT_TITLE)
            self.assertAlmostEqual(source['score'], expected_score, places=5)

    def test_api_answered_persists_both_messages(self):
        generator = RecordingGenerator()
        response = self._post(QUERY_RANKING, generator)
        self.assertEqual(response.status_code, 200)
        messages = list(self._messages_of(self.owner).order_by('pk'))
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].role, Message.Role.USER)
        self.assertEqual(messages[0].content, QUERY_RANKING)
        self.assertEqual(messages[1].role, Message.Role.ASSISTANT)
        self.assertEqual(messages[1].content, generator.text)
        self.assertEqual(
            {message.conversation_id for message in messages},
            {response.json()['conversation_id']},
        )

    def test_api_routes_one_query_through_provider_and_generator(self):
        generator = RecordingGenerator()
        self._post(QUERY_CALENDAR, generator)
        self.assertEqual(self.provider.query_calls, [[QUERY_CALENDAR]])
        self.assertEqual(len(generator.calls), 1)

    def test_api_marker_abstention_returns_200_insufficient_context(self):
        generator = RecordingGenerator(text=GROUNDED_ABSTENTION_MARKER)
        response = self._post(QUERY_RANKING, generator)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['response'], INSUFFICIENT_CONTEXT_MESSAGE)
        self.assertEqual(data['model'], 'rag-abstention')
        self.assertEqual(data['backend'], 'rag-abstention')
        self.assertEqual(
            data['rag'],
            {'status': 'insufficient_context', 'retrieved_count': 3, 'coverage': None, 'mode': None, 'truncated': False},
        )
        self.assertEqual(len(data['sources']), 3)
        messages = self._messages_of(self.owner)
        self.assertEqual(messages.count(), 2)
        self.assertEqual(
            messages.get(role=Message.Role.ASSISTANT).content,
            INSUFFICIENT_CONTEXT_MESSAGE,
        )

    def test_api_unauthorised_user_returns_200_abstention(self):
        generator = RecordingGenerator()
        response = self._post(QUERY_CALENDAR, generator, user=self.other)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            data['rag'],
            {'status': 'insufficient_context', 'retrieved_count': 0, 'coverage': None, 'mode': None, 'truncated': False},
        )
        self.assertEqual(data['sources'], [])
        self.assertEqual(data['response'], INSUFFICIENT_CONTEXT_MESSAGE)
        self.assertEqual(generator.calls, [])
        self.assertEqual(self._messages_of(self.other).count(), 2)

    def test_api_retrieval_error_returns_503_without_messages(self):
        response = self._post(
            QUERY_CALENDAR,
            RecordingGenerator(),
            provider=ExplodingQueryProvider(),
        )
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertEqual(data['code'], 'retrieval_unavailable')
        self.assertNotIn('response', data)
        self.assertEqual(self._messages_of(self.owner).count(), 0)
        # Contract: persistence happens only after a successful RAG outcome,
        # so a 503 leaves no conversation behind (see chat/views.py).
        self.assertEqual(self._conversations_of(self.owner).count(), 0)

    def test_api_generation_error_returns_503_without_messages(self):
        generator = RecordingGenerator(error=RuntimeError('OOM'))
        response = self._post(QUERY_RANKING, generator)
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertEqual(data['code'], 'generation_unavailable')
        self.assertNotIn('response', data)
        self.assertEqual(self._messages_of(self.owner).count(), 0)
        self.assertEqual(len(generator.calls), 1)
        self.assertEqual(self._conversations_of(self.owner).count(), 0)

    def test_api_generator_configuration_error_returns_503(self):
        self.client.force_login(self.owner)
        with patch(
            'chat.views.get_generator',
            side_effect=GeneratorConfigurationError('bad configuration'),
        ):
            response = self.client.post(
                reverse('chat:message'),
                data={'message': QUERY_CALENDAR},
                content_type='application/json',
            )
        self.assertEqual(response.status_code, 503)
        data = response.json()
        self.assertEqual(data['code'], 'generator_configuration_error')
        self.assertNotIn('response', data)
        self.assertEqual(self._messages_of(self.owner).count(), 0)
        self.assertEqual(self._conversations_of(self.owner).count(), 0)

    def test_api_requires_authentication(self):
        conversations_before = Conversation.objects.count()
        messages_before = Message.objects.count()
        response = self.client.post(
            reverse('chat:message'),
            data={'message': QUERY_CALENDAR},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Conversation.objects.count(), conversations_before)
        self.assertEqual(Message.objects.count(), messages_before)


@_requires_pg
class PrivateDocumentRagLeakE2ETests(_E2EBase):
    """Closure V2, S-25 and S-26 (PLAN_TESTS_CIBLES_V2.md): passages, title and
    id of a private document never reach the generator context, the sources
    or the API payload of a non-owner, whatever the role."""

    SHARED_CONTENT = "Le calendrier public de l'ESTM est affiché au secrétariat."

    def setUp(self):
        super().setUp()
        shared = Document.objects.create(
            title=STUDENT_TITLE,
            category=self.category,
            access_level=Document.AccessLevel.STUDENT,
            status=Document.Status.ACTIVE,
        )
        version = DocumentVersion.objects.create(
            document=shared,
            version_number=1,
            file='demo-e2e-shared.txt',
            original_filename='demo-e2e-shared.txt',
            checksum='9' * 64,
        )
        self.shared_chunk = DocumentChunk.objects.create(
            document_version=version, chunk_index=0, content=self.SHARED_CONTENT,
        )
        persist_document_version_embeddings(version.pk, self.provider)
        self.super_admin = User.objects.create_superuser(
            username='e2e_cloture_super_admin', password='E2ePass123!',
        )
        self.super_admin.groups.add(self.admin_group)

    def _non_owners(self):
        return (self.admin, self.super_admin, self.student, self.other)

    def _assert_no_private_trace(self, text):
        self.assertNotIn(DOCUMENT_TITLE, text)
        for content in CHUNK_CONTENTS:
            self.assertNotIn(content, text)

    def test_generator_context_and_sources_exclude_private_document(self):
        for user in self._non_owners():
            with self.subTest(user=user.username):
                generator = RecordingGenerator()
                outcome = self._answer(QUERY_CALENDAR, user, generator)
                self._assert_no_private_trace(
                    ' '.join(str(call.get('context') or '') for call in generator.calls)
                )
                self.assertNotIn(
                    self.document.pk,
                    {source['document_id'] for source in outcome.sources},
                )
                self.assertNotIn(
                    DOCUMENT_TITLE, {source['title'] for source in outcome.sources},
                )

    def test_owner_still_receives_the_private_document(self):
        generator = RecordingGenerator()
        outcome = self._answer(QUERY_CALENDAR, self.owner, generator)
        self.assertIn(
            self.document.pk, {source['document_id'] for source in outcome.sources},
        )

    def test_api_payload_of_non_owners_has_no_private_trace(self):
        for user in self._non_owners():
            with self.subTest(user=user.username):
                self.client.force_login(user)
                with patch('chat.views.get_generator', return_value=RecordingGenerator()):
                    with patch(
                        'knowledge.retrieval.get_embedding_provider',
                        return_value=self.provider,
                    ):
                        response = self.client.post(
                            reverse('chat:message'),
                            data={'message': QUERY_CALENDAR},
                            content_type='application/json',
                        )
                self.assertEqual(response.status_code, 200)
                data = response.json()
                self._assert_no_private_trace(repr(data))
                self.assertNotIn(
                    self.document.pk,
                    [source['document_id'] for source in data['sources']],
                )
