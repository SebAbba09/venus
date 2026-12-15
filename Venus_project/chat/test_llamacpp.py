"""Generator backed by a local llama.cpp server (compressed Qwen2.5 model)."""
import json
from unittest import mock
from urllib.error import URLError

from django.test import SimpleTestCase, override_settings

from chat import services
from chat.services import (
    DEFAULT_ABSTENTION_MARKER,
    GeneratorConfigurationError,
    GeneratorUnavailableError,
    LlamaServerGenerator,
    build_chat_messages,
    get_generator,
    reset_generator_cache,
)

HISTORIQUE = [{'role': 'user', 'content': 'Quelle est la tolérance de retard ?'}]
EXTRAITS = "Article 12 : un retard de plus de 30 minutes n'est pas toléré."


def _reponse_serveur(contenu, fin='stop', jetons=12):
    corps = {
        'choices': [{'message': {'role': 'assistant', 'content': contenu}, 'finish_reason': fin}],
        'usage': {'completion_tokens': jetons, 'prompt_tokens': 300},
        'model': 'qwen2.5-1.5b-instruct-q8_0.gguf',
        'system_fingerprint': 'b13298-essai',
    }
    reponse = mock.MagicMock()
    reponse.__enter__.return_value.read.return_value = json.dumps(corps).encode('utf-8')
    return reponse


@override_settings(
    M2_GENERATOR_BACKEND='llamacpp',
    M2_LLAMACPP_URL='http://127.0.0.1:8020',
    M2_LLAMACPP_TIMEOUT=90,
    M2_GENERATOR_MAX_NEW_TOKENS=256,
)
class LlamaServerGeneratorTests(SimpleTestCase):
    def setUp(self):
        reset_generator_cache()
        self.addCleanup(reset_generator_cache)

    def _generer(self, reponse, **options):
        with mock.patch('chat.services.urlrequest.urlopen', return_value=reponse) as ouvrir:
            resultat = LlamaServerGenerator().generate(
                messages=HISTORIQUE, context=EXTRAITS, grounding_required=True,
                abstention_marker=DEFAULT_ABSTENTION_MARKER, **options,
            )
        return resultat, ouvrir

    def test_factory_returns_llama_server_generator(self):
        self.assertIsInstance(get_generator(), LlamaServerGenerator)

    def test_only_a_server_on_this_machine_is_accepted(self):
        for url in ('http://example.com:8020', 'http://10.0.0.5:8020', 'https://127.0.0.1:8020',
                    'ftp://127.0.0.1:8020', '127.0.0.1:8020', ''):
            with self.subTest(url=url), override_settings(M2_LLAMACPP_URL=url):
                reset_generator_cache()
                with self.assertRaises(GeneratorConfigurationError):
                    get_generator()
        for url in ('http://127.0.0.1:8020', 'http://localhost:8020/'):
            with self.subTest(url=url), override_settings(M2_LLAMACPP_URL=url):
                reset_generator_cache()
                self.assertIsInstance(get_generator(), LlamaServerGenerator)

    def test_timeout_must_stay_under_the_tunnel_limit(self):
        for delai in (0, -1, 100, 600):
            with self.subTest(delai=delai), override_settings(M2_LLAMACPP_TIMEOUT=delai):
                reset_generator_cache()
                with self.assertRaises(GeneratorConfigurationError):
                    get_generator()

    def test_sends_a_greedy_request_with_the_grounded_prompt(self):
        resultat, ouvrir = self._generer(_reponse_serveur('Un retard de plus de 30 minutes.'))
        requete = ouvrir.call_args.args[0]
        self.assertEqual(requete.full_url, 'http://127.0.0.1:8020/v1/chat/completions')
        self.assertEqual(requete.get_method(), 'POST')
        self.assertEqual(ouvrir.call_args.kwargs['timeout'], 90)
        corps = json.loads(requete.data.decode('utf-8'))
        self.assertEqual(corps['messages'], build_chat_messages(
            HISTORIQUE, EXTRAITS, True, DEFAULT_ABSTENTION_MARKER))
        self.assertEqual(corps['max_tokens'], 256)
        self.assertEqual(corps['temperature'], 0)
        self.assertEqual(corps['top_k'], 1)
        self.assertEqual(corps['seed'], 0)
        self.assertFalse(corps['stream'])
        self.assertEqual(resultat.text, 'Un retard de plus de 30 minutes.')
        self.assertEqual(resultat.backend, 'llamacpp')
        self.assertFalse(resultat.metadata['truncated'])
        self.assertEqual(resultat.metadata['generated_tokens'], 12)
        self.assertEqual(resultat.metadata['generator']['model_file'], 'qwen2.5-1.5b-instruct-q8_0.gguf')

    def test_cut_answer_is_marked_truncated(self):
        resultat, _ = self._generer(_reponse_serveur('Les absences :\n- justifiées\n-', fin='length', jetons=256))
        self.assertTrue(resultat.metadata['truncated'])
        self.assertEqual(resultat.text, 'Les absences :\n- justifiées')

    def test_grounded_refusal_becomes_the_abstention_marker(self):
        resultat, _ = self._generer(_reponse_serveur("Je suis désolé, les documents ne le précisent pas."))
        self.assertEqual(resultat.text, DEFAULT_ABSTENTION_MARKER)

    def test_unreachable_server_raises_unavailable(self):
        with mock.patch('chat.services.urlrequest.urlopen', side_effect=URLError('refused')):
            with self.assertRaises(GeneratorUnavailableError):
                LlamaServerGenerator().generate(messages=HISTORIQUE, context=EXTRAITS,
                                                grounding_required=True)

    def test_malformed_answer_raises_unavailable(self):
        reponse = mock.MagicMock()
        reponse.__enter__.return_value.read.return_value = b'{"choices": []}'
        with mock.patch('chat.services.urlrequest.urlopen', return_value=reponse):
            with self.assertRaises(GeneratorUnavailableError):
                LlamaServerGenerator().generate(messages=HISTORIQUE, context=EXTRAITS)

    def test_demo_banner_is_not_shown(self):
        from chat.views import _generation_disabled
        self.assertFalse(_generation_disabled())

    def test_services_module_does_not_import_llama_bindings(self):
        self.assertFalse(hasattr(services, 'llama_cpp'))
