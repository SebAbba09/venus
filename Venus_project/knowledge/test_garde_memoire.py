"""Memory guard before loading the Qwen3 model (14/12/2026).

On the reference machine, loading Qwen3 (about 2.8 GB) while memory was
short crashed the web server and PostgreSQL.  The model now refuses to load
when less than M2_MEMOIRE_MIN_CHARGEMENT_MO megabytes are available, with a
clear error, and loads normally otherwise.
"""
from unittest import mock

from django.test import SimpleTestCase, override_settings

from . import memoire
from .qwen_embeddings import EmbeddingModelUnavailableError, Qwen3EmbeddingProvider


class GardeMemoireTests(SimpleTestCase):
    @override_settings(M2_MEMOIRE_MIN_CHARGEMENT_MO=3500)
    def test_refuses_to_load_when_memory_is_short(self):
        provider = Qwen3EmbeddingProvider()
        with mock.patch('knowledge.memoire.memoire_disponible_mo', return_value=1200), \
                mock.patch.object(provider, '_resolve_local_snapshot') as snapshot:
            with self.assertRaises(EmbeddingModelUnavailableError) as ctx:
                provider._load_model()
        self.assertIn('1200', str(ctx.exception))
        self.assertIn('3500', str(ctx.exception))
        snapshot.assert_not_called()
        self.assertIsNone(provider._model)

    @override_settings(M2_MEMOIRE_MIN_CHARGEMENT_MO=0)
    def test_guard_can_be_disabled(self):
        with mock.patch('knowledge.memoire.memoire_disponible_mo') as mesure:
            memoire.verifier_memoire_pour_chargement('Qwen3')
        mesure.assert_not_called()

    @override_settings(M2_MEMOIRE_MIN_CHARGEMENT_MO=3500)
    def test_enough_memory_passes(self):
        with mock.patch('knowledge.memoire.memoire_disponible_mo', return_value=4500):
            memoire.verifier_memoire_pour_chargement('Qwen3')

    @override_settings(M2_MEMOIRE_MIN_CHARGEMENT_MO=3500)
    def test_unknown_memory_does_not_block(self):
        with mock.patch('knowledge.memoire.memoire_disponible_mo', return_value=None):
            memoire.verifier_memoire_pour_chargement('Qwen3')

    def test_measure_returns_a_positive_number_on_this_system(self):
        valeur = memoire.memoire_disponible_mo()
        self.assertTrue(valeur is None or valeur > 0)
