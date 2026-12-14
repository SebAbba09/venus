import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import torch
from django.conf import settings
from django.test import SimpleTestCase, override_settings

from .embeddings import (
    StubEmbeddingProvider,
    get_embedding_provider,
    reset_embedding_provider_cache,
)
from .qwen_embeddings import (
    DEFAULT_HF_HOME,
    EmbeddingModelUnavailableError,
    MAX_LENGTH,
    MODEL_NAME,
    MODEL_REVISION,
    Qwen3EmbeddingProvider,
    normalize_embeddings,
    pool_last_valid_token,
)


def _make_qwen_snapshot(hf_home, files=(
    'config.json',
    'tokenizer.json',
    'tokenizer_config.json',
    'model.safetensors',
)):
    snapshot = (
        Path(hf_home)
        / 'hub'
        / 'models--Qwen--Qwen3-Embedding-0.6B'
        / 'snapshots'
        / MODEL_REVISION
    )
    snapshot.mkdir(parents=True)
    for name in files:
        (snapshot / name).write_text('{}', encoding='utf-8')
    return snapshot


class EmbeddingFactoryTests(SimpleTestCase):
    def tearDown(self):
        reset_embedding_provider_cache()

    def test_project_default_selects_stub(self):
        reset_embedding_provider_cache()
        self.assertEqual(settings.M2_EMBEDDING_PROVIDER_DEFAULT, 'stub')
        with patch(
            'knowledge.embeddings.settings',
            SimpleNamespace(
                M2_EMBEDDING_PROVIDER_DEFAULT='stub',
                M2_EMBEDDING_DIMENSION=8,
            ),
        ):
            reset_embedding_provider_cache()
            self.assertIsInstance(get_embedding_provider(), StubEmbeddingProvider)

    @override_settings(M2_EMBEDDING_PROVIDER='stub', M2_EMBEDDING_DIMENSION=4)
    def test_explicit_stub_selection_uses_configured_dimension(self):
        reset_embedding_provider_cache()
        provider = get_embedding_provider()
        self.assertIsInstance(provider, StubEmbeddingProvider)
        self.assertEqual(provider.dimension, 4)
        self.assertFalse(provider.supports_persistence)

    def test_stub_wrappers_are_deterministic(self):
        provider = StubEmbeddingProvider(dimension=4)
        self.assertEqual(provider.embed('x'), provider.embed_many(['x'])[0])
        self.assertEqual(
            provider.embed_documents(['x']),
            provider.embed_queries(['x']),
        )

    @override_settings(M2_EMBEDDING_PROVIDER='qwen3')
    def test_qwen_factory_is_lazy(self):
        reset_embedding_provider_cache()
        with patch.object(Qwen3EmbeddingProvider, '_load_model') as load:
            provider = get_embedding_provider()
        self.assertIsInstance(provider, Qwen3EmbeddingProvider)
        load.assert_not_called()


# The real memory guard (knowledge.memoire) is tested in test_garde_memoire;
# here the loaders are mocked, so the guard must not depend on this machine.
@override_settings(M2_MEMOIRE_MIN_CHARGEMENT_MO=0)
class QwenConfigurationTests(SimpleTestCase):
    def test_cache_precedence(self):
        with override_settings(M2_HF_HOME='C:/configured-hf'):
            with patch.dict(os.environ, {'HF_HOME': 'C:/environment-hf'}):
                self.assertEqual(
                    Qwen3EmbeddingProvider._cache_home(),
                    Path('C:/configured-hf'),
                )
        with override_settings(M2_HF_HOME=None):
            with patch.dict(os.environ, {'HF_HOME': 'C:/environment-hf'}):
                self.assertEqual(
                    Qwen3EmbeddingProvider._cache_home(),
                    Path('C:/environment-hf'),
                )
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    Qwen3EmbeddingProvider._cache_home(),
                    DEFAULT_HF_HOME,
                )

    @override_settings(M2_EMBEDDING_DEVICE='cpu')
    def test_cpu_device(self):
        self.assertEqual(
            Qwen3EmbeddingProvider._resolve_device(torch).type,
            'cpu',
        )

    @override_settings(M2_EMBEDDING_DEVICE='cuda')
    def test_unavailable_cuda_is_an_error(self):
        with patch.object(torch.cuda, 'is_available', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'CUDA was requested'):
                Qwen3EmbeddingProvider._resolve_device(torch)

    def _fake_transformers(self, tokenizer_loader=None, model_loader=None):
        model = MagicMock()
        model.to.return_value = model
        model.eval.return_value = model
        return SimpleNamespace(
            AutoTokenizer=SimpleNamespace(
                from_pretrained=tokenizer_loader
                or MagicMock(return_value=MagicMock())
            ),
            AutoModel=SimpleNamespace(
                from_pretrained=model_loader or MagicMock(return_value=model)
            ),
        )

    def test_load_parameters_are_pinned_offline_float32_and_left_padded(self):
        with tempfile.TemporaryDirectory() as hf_home:
            snapshot = _make_qwen_snapshot(hf_home)
            transformers = self._fake_transformers()
            with override_settings(M2_EMBEDDING_DEVICE='cpu', M2_HF_HOME=hf_home):
                provider = Qwen3EmbeddingProvider()
                with patch.dict(sys.modules, {'transformers': transformers}):
                    provider._load_model()

        tokenizer_call = transformers.AutoTokenizer.from_pretrained.call_args
        model_call = transformers.AutoModel.from_pretrained.call_args
        for call in (tokenizer_call, model_call):
            # The exact pinned snapshot directory is loaded, never the
            # repository id, so Transformers performs no Hub lookup.
            self.assertEqual(call.args[0], str(snapshot))
            self.assertEqual(Path(call.args[0]).name, MODEL_REVISION)
            self.assertNotEqual(call.args[0], MODEL_NAME)
            self.assertNotIn('revision', call.kwargs)
            self.assertNotIn('cache_dir', call.kwargs)
            self.assertTrue(call.kwargs['local_files_only'])
            self.assertFalse(call.kwargs['trust_remote_code'])
        self.assertEqual(tokenizer_call.kwargs['padding_side'], 'left')
        self.assertEqual(model_call.kwargs['dtype'], torch.float32)

    def test_missing_local_model_has_no_network_fallback(self):
        tokenizer_loader = MagicMock()
        model_loader = MagicMock()
        transformers = self._fake_transformers(tokenizer_loader, model_loader)
        with tempfile.TemporaryDirectory() as hf_home:
            with override_settings(M2_EMBEDDING_DEVICE='cpu', M2_HF_HOME=hf_home):
                provider = Qwen3EmbeddingProvider()
                with patch.dict(sys.modules, {'transformers': transformers}):
                    with self.assertRaises(EmbeddingModelUnavailableError):
                        provider._load_model()
        tokenizer_loader.assert_not_called()
        model_loader.assert_not_called()

    def test_incomplete_snapshot_is_refused_before_loading(self):
        tokenizer_loader = MagicMock()
        model_loader = MagicMock()
        transformers = self._fake_transformers(tokenizer_loader, model_loader)
        for files in (
            ('config.json', 'tokenizer_config.json', 'model.safetensors'),
            ('config.json', 'tokenizer.json', 'tokenizer_config.json'),
        ):
            with self.subTest(files=files):
                with tempfile.TemporaryDirectory() as hf_home:
                    _make_qwen_snapshot(hf_home, files=files)
                    with override_settings(
                        M2_EMBEDDING_DEVICE='cpu', M2_HF_HOME=hf_home
                    ):
                        provider = Qwen3EmbeddingProvider()
                        with patch.dict(
                            sys.modules, {'transformers': transformers}
                        ):
                            with self.assertRaises(
                                EmbeddingModelUnavailableError
                            ):
                                provider._load_model()
        tokenizer_loader.assert_not_called()
        model_loader.assert_not_called()

    def test_unreadable_snapshot_maps_to_unavailable_error(self):
        tokenizer_loader = MagicMock(side_effect=OSError('corrupted'))
        model_loader = MagicMock()
        transformers = self._fake_transformers(tokenizer_loader, model_loader)
        with tempfile.TemporaryDirectory() as hf_home:
            snapshot = _make_qwen_snapshot(hf_home)
            with override_settings(M2_EMBEDDING_DEVICE='cpu', M2_HF_HOME=hf_home):
                provider = Qwen3EmbeddingProvider()
                with patch.dict(sys.modules, {'transformers': transformers}):
                    with self.assertRaises(EmbeddingModelUnavailableError):
                        provider._load_model()
        tokenizer_loader.assert_called_once()
        self.assertEqual(tokenizer_loader.call_args.args[0], str(snapshot))
        self.assertTrue(tokenizer_loader.call_args.kwargs['local_files_only'])
        model_loader.assert_not_called()
        self.assertIsNone(provider._model)


class QwenPoolingAndEncodingTests(SimpleTestCase):
    def test_pooling_left_padding(self):
        hidden = torch.tensor([[[1.0], [2.0], [3.0]]])
        self.assertEqual(
            pool_last_valid_token(hidden, torch.tensor([[0, 1, 1]])).item(),
            3.0,
        )

    def test_pooling_right_padding(self):
        hidden = torch.tensor([[[1.0], [2.0], [3.0]]])
        self.assertEqual(
            pool_last_valid_token(hidden, torch.tensor([[1, 1, 0]])).item(),
            2.0,
        )

    def test_pooling_heterogeneous_batch(self):
        hidden = torch.tensor([
            [[1.0], [2.0], [3.0]],
            [[4.0], [5.0], [6.0]],
        ])
        mask = torch.tensor([[1, 1, 0], [0, 1, 1]])
        self.assertEqual(
            pool_last_valid_token(hidden, mask).flatten().tolist(),
            [2.0, 6.0],
        )

    def test_pooling_rejects_empty_mask(self):
        with self.assertRaisesRegex(ValueError, 'empty sequence'):
            pool_last_valid_token(
                torch.tensor([[[1.0], [2.0]]]),
                torch.tensor([[0, 0]]),
            )

    def test_pooling_rejects_incompatible_tensor_dimensions(self):
        with self.assertRaisesRegex(ValueError, 'shapes do not match'):
            pool_last_valid_token(
                torch.zeros((1, 3, 4)),
                torch.ones((1, 2), dtype=torch.long),
            )

    def test_normalization_and_invalid_outputs(self):
        normalized = normalize_embeddings(
            torch.tensor([[3.0] + [0.0] * 1023])
        )
        self.assertTrue(torch.allclose(
            torch.linalg.vector_norm(normalized, dim=1),
            torch.ones(1),
            rtol=1e-5,
            atol=1e-5,
        ))
        for value in (float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                normalize_embeddings(
                    torch.tensor([[value] + [0.0] * 1023])
                )
        with self.assertRaises(ValueError):
            normalize_embeddings(torch.zeros((1, 1024)))

    def test_oversized_input_is_not_truncated_or_sent_to_model(self):
        class FakeTokenizer:
            def __init__(self):
                self.kwargs = None

            def __call__(self, texts, **kwargs):
                self.kwargs = kwargs
                return {
                    'input_ids': torch.ones(
                        (len(texts), MAX_LENGTH + 1),
                        dtype=torch.long,
                    ),
                    'attention_mask': torch.ones(
                        (len(texts), MAX_LENGTH + 1),
                        dtype=torch.long,
                    ),
                }

        class FakeModel:
            def __init__(self):
                self.called = False

            def __call__(self, **kwargs):
                self.called = True
                raise AssertionError('Model must not receive oversized input.')

        provider = Qwen3EmbeddingProvider()
        provider._device = torch.device('cpu')
        provider._tokenizer = FakeTokenizer()
        provider._model = FakeModel()

        with self.assertRaisesRegex(
            ValueError,
            'Input exceeds the maximum supported length of 8192 tokens; '
            'truncation is disabled.',
        ):
            provider.embed_documents(['long input'])

        self.assertTrue(provider._tokenizer.kwargs['padding'])
        self.assertFalse(provider._tokenizer.kwargs['truncation'])
        self.assertNotIn('max_length', provider._tokenizer.kwargs)
        self.assertFalse(provider._model.called)

    def test_batches_are_bounded_and_keep_output_order(self):
        class FakeTokenizer:
            def __init__(self):
                self.batches = []

            def __call__(self, texts, **kwargs):
                self.batches.append(list(texts))
                ids = torch.tensor([[ord(text[0])] for text in texts])
                return {
                    'input_ids': ids,
                    'attention_mask': torch.ones_like(ids),
                }

        class FakeModel:
            def __call__(self, input_ids, attention_mask):
                hidden = torch.zeros((input_ids.shape[0], 1, 1024))
                hidden[:, :, 0] = input_ids.to(torch.float32)
                hidden[:, :, 1] = 1.0
                return SimpleNamespace(last_hidden_state=hidden)

        provider = Qwen3EmbeddingProvider()
        provider.batch_size = 2
        provider._device = torch.device('cpu')
        provider._tokenizer = FakeTokenizer()
        provider._model = FakeModel()
        texts = ['a', 'bb', 'ccc', 'dddd', 'eeeee']
        vectors = provider.embed_documents(texts)
        self.assertEqual(
            provider._tokenizer.batches,
            [['a', 'bb'], ['ccc', 'dddd'], ['eeeee']],
        )
        self.assertEqual(len(vectors), len(texts))
        self.assertEqual(
            [vector[0] for vector in vectors],
            sorted(vector[0] for vector in vectors),
        )

    def test_instruction_is_only_added_to_queries(self):
        class FakeTokenizer:
            def __init__(self):
                self.texts = []

            def __call__(self, texts, **kwargs):
                self.texts.extend(texts)
                ids = torch.ones((len(texts), 1), dtype=torch.long)
                return {
                    'input_ids': ids,
                    'attention_mask': torch.ones_like(ids),
                }

        class FakeModel:
            def __call__(self, input_ids, attention_mask):
                return SimpleNamespace(
                    last_hidden_state=torch.ones(
                        (input_ids.shape[0], 1, 1024)
                    )
                )

        provider = Qwen3EmbeddingProvider()
        provider._device = torch.device('cpu')
        provider._tokenizer = FakeTokenizer()
        provider._model = FakeModel()
        provider.embed_documents(['document'])
        self.assertEqual(provider._tokenizer.texts, ['document'])
        provider._tokenizer.texts.clear()
        provider.embed_queries(['question'])
        self.assertIn('Instruct:', provider._tokenizer.texts[0])
        self.assertIn('Query:question', provider._tokenizer.texts[0])
