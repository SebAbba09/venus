import os
import threading
from collections.abc import Sequence
from pathlib import Path


MODEL_NAME = 'Qwen/Qwen3-Embedding-0.6B'
MODEL_REVISION = '97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3'
EMBEDDING_DIMENSION = 1024
MAX_LENGTH = 8192
DEFAULT_HF_HOME = Path(r'D:\Venus_M2\.hf_cache')
REQUIRED_SNAPSHOT_FILES = ('config.json', 'tokenizer.json', 'tokenizer_config.json')
WEIGHT_PATTERNS = ('*.safetensors', 'pytorch_model*.bin')
QUERY_INSTRUCTION = (
    'Given a web search query, retrieve relevant passages that answer the query'
)


class EmbeddingModelUnavailableError(RuntimeError):
    pass


def _validate_texts(texts: Sequence[str]) -> list[str]:
    if isinstance(texts, (str, bytes)) or not isinstance(texts, Sequence):
        raise TypeError('texts must be a sequence of strings')
    result = list(texts)
    if any(not isinstance(text, str) or not text.strip() for text in result):
        raise ValueError('every text must be a non-empty string')
    return result


def pool_last_valid_token(last_hidden_state, attention_mask):
    import torch

    if last_hidden_state.ndim != 3 or attention_mask.ndim != 2:
        raise ValueError('Invalid tensor dimensions for last-token pooling.')
    if tuple(last_hidden_state.shape[:2]) != tuple(attention_mask.shape):
        raise ValueError('Hidden-state and attention-mask shapes do not match.')

    valid = attention_mask.to(dtype=torch.bool)
    positions = torch.arange(
        valid.shape[1], device=valid.device
    ).expand_as(valid)
    positions = positions.masked_fill(~valid, -1).max(dim=1).values
    if torch.any(positions < 0):
        raise ValueError('Attention mask contains an empty sequence.')

    batch = torch.arange(last_hidden_state.shape[0], device=valid.device)
    return last_hidden_state[batch, positions]


def _validate_tokenized_batch(encoded, expected_batch_size):
    import torch

    # BatchEncoding (transformers) is not a plain dict but supports key access
    # and membership testing. Check for required keys structurally.
    try:
        has_input_ids = 'input_ids' in encoded
        has_attention_mask = 'attention_mask' in encoded
    except TypeError:
        has_input_ids = False
        has_attention_mask = False

    if not has_input_ids:
        raise ValueError('Tokenizer output must contain input_ids.')
    if not has_attention_mask:
        raise ValueError('Tokenizer output must contain attention_mask.')

    input_ids = encoded['input_ids']
    attention_mask = encoded['attention_mask']
    if (
        not torch.is_tensor(input_ids)
        or not torch.is_tensor(attention_mask)
        or input_ids.ndim != 2
        or attention_mask.ndim != 2
        or tuple(input_ids.shape) != tuple(attention_mask.shape)
        or input_ids.shape[0] != expected_batch_size
    ):
        raise ValueError(
            'Tokenizer input_ids and attention_mask dimensions are incompatible.'
        )

    valid_mask = attention_mask.to(dtype=torch.bool)
    if not torch.all((attention_mask == 0) | (attention_mask == 1)):
        raise ValueError('Attention mask values must be zero or one.')
    lengths = valid_mask.sum(dim=1)
    if torch.any(lengths == 0):
        raise ValueError('Attention mask contains an empty sequence.')
    if torch.any(lengths > MAX_LENGTH):
        raise ValueError(
            f'Input exceeds the maximum supported length of {MAX_LENGTH} '
            'tokens; truncation is disabled.'
        )


def normalize_embeddings(embeddings):
    import torch
    import torch.nn.functional as functional

    if embeddings.ndim != 2:
        raise ValueError('Embeddings must be a two-dimensional tensor.')
    if embeddings.shape[1] != EMBEDDING_DIMENSION:
        raise ValueError(
            f'Expected embedding dimension {EMBEDDING_DIMENSION}, '
            f'got {embeddings.shape[1]}.'
        )
    if not torch.isfinite(embeddings).all():
        raise ValueError('Embedding values must be finite.')

    norms = torch.linalg.vector_norm(embeddings, ord=2, dim=1)
    if not torch.isfinite(norms).all() or torch.any(norms <= 0):
        raise ValueError('Embedding vectors must have a positive finite norm.')

    normalized = functional.normalize(embeddings, p=2, dim=1)
    if not torch.isfinite(normalized).all():
        raise ValueError('Normalized embeddings contain NaN or Inf values.')

    normalized_norms = torch.linalg.vector_norm(normalized, ord=2, dim=1)
    if (
        torch.any(normalized_norms <= 0)
        or not torch.allclose(
            normalized_norms,
            torch.ones_like(normalized_norms),
            rtol=1e-5,
            atol=1e-5,
        )
    ):
        raise ValueError('L2 normalization did not produce unit vectors.')
    return normalized


class Qwen3EmbeddingProvider:
    provider_name = 'qwen3'
    model_name = MODEL_NAME
    model_revision = MODEL_REVISION
    dimension = EMBEDDING_DIMENSION
    supports_persistence = True

    def __init__(self):
        from django.conf import settings

        self.batch_size = settings.M2_EMBEDDING_BATCH_SIZE
        self._tokenizer = None
        self._model = None
        self._device = None
        self._load_lock = threading.Lock()

    @staticmethod
    def _cache_home():
        from django.conf import settings

        configured = getattr(settings, 'M2_HF_HOME', None)
        if configured:
            return Path(configured)
        if os.environ.get('HF_HOME'):
            return Path(os.environ['HF_HOME'])
        return DEFAULT_HF_HOME

    @staticmethod
    def _resolve_local_snapshot(hub_cache):
        """Return the exact pinned snapshot directory of the local HF cache.

        Loading by repository id makes Transformers 4.57.x query the Hub
        (``model_info``) while patching large tokenizers, even when
        ``local_files_only=True``. Loading from the snapshot directory keeps
        the provider strictly offline and pinned to MODEL_REVISION.
        """
        repository = 'models--' + MODEL_NAME.replace('/', '--')
        snapshot = Path(hub_cache) / repository / 'snapshots' / MODEL_REVISION
        if not snapshot.is_dir():
            raise EmbeddingModelUnavailableError(
                'The exact Qwen model revision is not available in the '
                'configured local cache; network fallback is disabled.'
            )
        missing = [
            name for name in REQUIRED_SNAPSHOT_FILES
            if not (snapshot / name).is_file()
        ]
        has_weights = any(
            any(snapshot.glob(pattern)) for pattern in WEIGHT_PATTERNS
        )
        if missing or not has_weights:
            raise EmbeddingModelUnavailableError(
                'The local Qwen snapshot is incomplete; '
                f'missing files: {missing or "none"}; '
                f'weights present: {has_weights}.'
            )
        return snapshot

    @staticmethod
    def _resolve_device(torch):
        from django.conf import settings

        requested = getattr(settings, 'M2_EMBEDDING_DEVICE', 'cpu')
        if not isinstance(requested, str):
            raise ValueError('M2_EMBEDDING_DEVICE must be cpu or cuda.')
        requested = requested.lower()
        if requested == 'cpu':
            return torch.device('cpu')
        if requested == 'cuda':
            if not torch.cuda.is_available():
                raise RuntimeError(
                    'CUDA was requested by M2_EMBEDDING_DEVICE but is unavailable.'
                )
            return torch.device('cuda')
        raise ValueError('M2_EMBEDDING_DEVICE must be cpu or cuda.')

    def _load_model(self):
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return

            # Loading the model while memory is short crashed the web server
            # and PostgreSQL on the reference machine: refuse cleanly instead.
            from .memoire import verifier_memoire_pour_chargement
            verifier_memoire_pour_chargement('Qwen3-Embedding-0.6B')

            hf_home = self._cache_home()
            hub_cache = hf_home / 'hub'
            try:
                import torch
                from transformers import AutoModel, AutoTokenizer
            except ImportError as exc:
                raise EmbeddingModelUnavailableError(
                    'Qwen requires torch and transformers.'
                ) from exc

            device = self._resolve_device(torch)
            snapshot = self._resolve_local_snapshot(hub_cache)
            try:
                tokenizer = AutoTokenizer.from_pretrained(
                    str(snapshot),
                    local_files_only=True,
                    trust_remote_code=False,
                    padding_side='left',
                )
                model = AutoModel.from_pretrained(
                    str(snapshot),
                    local_files_only=True,
                    trust_remote_code=False,
                    dtype=torch.float32,
                )
            except OSError as exc:
                raise EmbeddingModelUnavailableError(
                    'The exact Qwen model revision is not available in the '
                    'configured local cache; network fallback is disabled.'
                ) from exc

            self._tokenizer = tokenizer
            self._model = model.to(device).eval()
            self._device = device

    def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        texts = _validate_texts(texts)
        if not texts:
            return []
        self._load_model()

        import torch

        vectors = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start:start + self.batch_size]
            encoded = self._tokenizer(
                batch,
                padding=True,
                truncation=False,
                return_tensors='pt',
            )
            _validate_tokenized_batch(encoded, len(batch))
            encoded = {
                name: tensor.to(self._device)
                for name, tensor in encoded.items()
            }
            with torch.no_grad():
                output = self._model(**encoded)
                pooled = pool_last_valid_token(
                    output.last_hidden_state,
                    encoded['attention_mask'],
                )
                normalized = normalize_embeddings(pooled)
            vectors.extend(normalized.to('cpu').tolist())

        if len(vectors) != len(texts):
            raise RuntimeError(
                'Embedding batch processing returned an unexpected number '
                'of vectors.'
            )
        return vectors

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(texts)

    def embed_queries(self, texts: Sequence[str]) -> list[list[float]]:
        texts = _validate_texts(texts)
        return self._embed([
            f'Instruct: {QUERY_INSTRUCTION}\nQuery:{text}' for text in texts
        ])

    def embed(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def embed_many(self, texts: Sequence[str]) -> list[list[float]]:
        return self.embed_documents(texts)
