"""Performance helpers: query-vector cache and model preloading (14/12/2026)."""
from unittest import mock

from django.test import SimpleTestCase, override_settings

from . import prechargement
from .retrieval import _encode_query


class FournisseurCompteur:
    provider_name = 'qwen3'
    model_name = 'Qwen/Qwen3-Embedding-0.6B'
    model_revision = 'r'
    dimension = 3

    def __init__(self):
        self.appels = []

    def embed_queries(self, texts):
        self.appels.append(list(texts))
        return [[float(len(text)), 0.0, 1.0] for text in texts]


class CacheRequetesTests(SimpleTestCase):
    def test_same_question_is_encoded_once(self):
        fournisseur = FournisseurCompteur()
        premier = _encode_query(fournisseur, 'Combien coûte le rattrapage ?')
        second = _encode_query(fournisseur, 'Combien coûte le rattrapage ?')
        self.assertEqual(premier, second)
        self.assertEqual(len(fournisseur.appels), 1)

    def test_returned_vector_is_a_copy(self):
        fournisseur = FournisseurCompteur()
        vecteur = _encode_query(fournisseur, 'question')
        vecteur.append(99.0)
        self.assertEqual(len(_encode_query(fournisseur, 'question')), 3)

    def test_cache_is_per_provider_instance(self):
        premier, second = FournisseurCompteur(), FournisseurCompteur()
        _encode_query(premier, 'question')
        _encode_query(second, 'question')
        self.assertEqual(len(premier.appels), 1)
        self.assertEqual(len(second.appels), 1)

    def test_cache_is_bounded(self):
        fournisseur = FournisseurCompteur()
        with mock.patch('knowledge.retrieval.TAILLE_CACHE_REQUETES', 2):
            for question in ('a', 'b', 'c'):
                _encode_query(fournisseur, question)
            _encode_query(fournisseur, 'a')  # evicted: encoded again
        self.assertEqual([texts[0] for texts in fournisseur.appels], ['a', 'b', 'c', 'a'])

    def test_failing_provider_is_not_cached(self):
        fournisseur = FournisseurCompteur()
        with mock.patch.object(fournisseur, 'embed_queries', side_effect=RuntimeError('panne')):
            with self.assertRaises(Exception):
                _encode_query(fournisseur, 'question')
        _encode_query(fournisseur, 'question')
        self.assertEqual(len(fournisseur.appels), 1)


class PrechargementTests(SimpleTestCase):
    @override_settings(M2_PRECHARGER_EMBEDDINGS=False)
    def test_disabled_by_default_setting(self):
        with mock.patch('knowledge.prechargement.get_embedding_provider') as fabrique:
            self.assertIsNone(prechargement.demarrer_prechargement())
        fabrique.assert_not_called()

    @override_settings(M2_PRECHARGER_EMBEDDINGS=True)
    def test_enabled_loads_model_in_background_thread(self):
        with mock.patch('knowledge.prechargement.get_embedding_provider') as fabrique:
            thread = prechargement.demarrer_prechargement()
            thread.join(timeout=5)
        self.assertTrue(thread.daemon)
        fabrique.return_value.embed_queries.assert_called_once()

    @override_settings(M2_PRECHARGER_EMBEDDINGS=True)
    def test_preload_failure_is_logged_not_raised(self):
        with mock.patch('knowledge.prechargement.get_embedding_provider',
                        side_effect=OSError('mémoire insuffisante')):
            with self.assertLogs('knowledge.prechargement', level='WARNING'):
                thread = prechargement.demarrer_prechargement()
                thread.join(timeout=5)
