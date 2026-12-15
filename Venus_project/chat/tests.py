import json
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from users.models import User

from .models import Conversation, Message
from .rag import RagOutcome
from .services import (
    GeneratedResponse,
    GeneratorConfigurationError,
    StubGenerator,
    TransformersGenerator,
    get_generator,
    reset_generator_cache,
)


MODEL_NAME = "Qwen/Qwen2.5-1.5B-Instruct"
MODEL_REVISION = "989aa7980e4cf806f80c7fef2b1adb7bc71aa306"


def _make_snapshot(cache_root, model_name, revision):
    namespace, repository = model_name.split("/")
    snapshot = (
        Path(cache_root)
        / f"models--{namespace}--{repository}"
        / "snapshots"
        / revision
    )
    snapshot.mkdir(parents=True)
    return snapshot


class ChatBaselineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            password="A secure password 123!",
        )
        self.client.force_login(self.user)
        reset_generator_cache()

    @patch("chat.views.answer_with_retrieval")
    @patch("chat.views.get_generator")
    def test_message_endpoint_reuses_conversation_and_persists_both_turns(self, get_generator, answer_with_retrieval):
        get_generator.return_value.generate.return_value = GeneratedResponse(
            text="Réponse de baseline.",
            model_name="test-generator",
            backend="stub",
            sources=[],
        )
        answer_with_retrieval.return_value = RagOutcome(
            "answered", get_generator.return_value.generate.return_value, [], 1
        )

        response = self.client.post(
            reverse("chat:message"),
            data={"message": "Bonjour"},
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["response"], "Réponse de baseline.")
        conversation_id = response.json()["conversation_id"]
        self.assertIsNotNone(conversation_id)
        self.assertEqual(Conversation.objects.filter(user=self.user).count(), 1)

        follow_up_response = self.client.post(
            reverse("chat:message"),
            data={"message": "Question de suivi", "conversation_id": conversation_id},
            content_type="application/json",
        )

        self.assertEqual(follow_up_response.status_code, 200)
        self.assertEqual(follow_up_response.json()["conversation_id"], conversation_id)
        self.assertEqual(Conversation.objects.filter(user=self.user).count(), 1)
        conversation = Conversation.objects.get(user=self.user)
        self.assertEqual(
            list(conversation.messages.values_list("role", "content")),
            [
                (Message.Role.USER, "Bonjour"),
                (Message.Role.ASSISTANT, "Réponse de baseline."),
                (Message.Role.USER, "Question de suivi"),
                (Message.Role.ASSISTANT, "Réponse de baseline."),
            ],
        )

    def test_message_endpoint_rejects_invalid_json(self):
        response = self.client.post(
            reverse("chat:message"),
            data="not-json",
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Invalid JSON", response.json()["error"])

    def test_message_endpoint_rejects_empty_message(self):
        response = self.client.post(
            reverse("chat:message"),
            data={"message": "   "},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_message_endpoint_requires_authentication(self):
        self.client.logout()
        response = self.client.post(
            reverse("chat:message"),
            data={"message": "Bonjour"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 302)

    def test_stub_backend_is_offline_and_deterministic(self):
        backend = StubGenerator()
        result = backend.generate(messages=[{"role": "user", "content": "Bonjour"}])
        self.assertEqual(result.backend, "stub")
        self.assertIn("Bonjour", result.text)
        self.assertEqual(result.sources, [])

    def test_generator_backend_default_is_stub(self):
        reset_generator_cache()
        settings.M2_GENERATOR_BACKEND = "stub"
        generator = get_generator()
        self.assertEqual(generator.backend_name, "stub")

    @patch.object(TransformersGenerator, "validate_configuration")
    def test_generator_cache_refreshes_after_backend_change(self, _):
        previous_backend = settings.M2_GENERATOR_BACKEND
        settings.M2_GENERATOR_BACKEND = "stub"
        reset_generator_cache()
        self.assertEqual(get_generator().backend_name, "stub")

        settings.M2_GENERATOR_BACKEND = "transformers"
        reset_generator_cache()
        self.assertEqual(get_generator().backend_name, "transformers")

        settings.M2_GENERATOR_BACKEND = previous_backend
        reset_generator_cache()

    @patch("chat.services.settings", SimpleNamespace())
    def test_missing_backend_setting_defaults_to_stub(self):
        reset_generator_cache()
        try:
            self.assertEqual(get_generator().backend_name, "stub")
        finally:
            reset_generator_cache()

    def test_unknown_generator_backend_is_rejected(self):
        previous_backend = settings.M2_GENERATOR_BACKEND
        settings.M2_GENERATOR_BACKEND = "transfomers"
        reset_generator_cache()
        try:
            with self.assertRaisesRegex(
                GeneratorConfigurationError, "Unsupported M2_GENERATOR_BACKEND"
            ):
                get_generator()
        finally:
            settings.M2_GENERATOR_BACKEND = previous_backend
            reset_generator_cache()

    def test_transformers_generator_is_instantiable_without_loading_model(self):
        generator = TransformersGenerator(model_name="test-model")
        self.assertEqual(generator.backend_name, "transformers")
        self.assertEqual(generator.model_name, "test-model")
        self.assertIsNone(generator._model)
        self.assertIsNone(generator._tokenizer)

    def test_transformers_load_uses_local_snapshot_and_logs_provenance(self):
        with TemporaryDirectory(dir=settings.BASE_DIR) as cache_root:
            snapshot = _make_snapshot(cache_root, MODEL_NAME, MODEL_REVISION)
            generator = TransformersGenerator(
                model_name=MODEL_NAME,
                model_path=str(snapshot),
                model_revision=MODEL_REVISION,
            )
            fake_model = Mock(dtype="torch.float32", device="cpu")
            fake_model.to.return_value = fake_model
            fake_tokenizer = Mock(chat_template="{{ messages }}")
            with (
                patch(
                    "transformers.AutoTokenizer.from_pretrained",
                    return_value=fake_tokenizer,
                ) as tokenizer_loader,
                patch(
                    "transformers.AutoModelForCausalLM.from_pretrained",
                    return_value=fake_model,
                ) as model_loader,
                self.assertLogs("chat.services", level="INFO") as captured,
            ):
                generator._load()

            expected_path = str(snapshot.resolve())
            tokenizer_loader.assert_called_once_with(
                expected_path, local_files_only=True
            )
            model_loader.assert_called_once_with(
                expected_path, dtype="float32", local_files_only=True
            )
            fake_model.to.assert_called_once_with("cpu")
            fake_model.eval.assert_called_once_with()
            self.assertEqual(generator.snapshot_path, snapshot.resolve())
            event = json.loads(captured.records[0].getMessage())
            self.assertEqual(event["event"], "transformers_model_loaded")
            self.assertEqual(event["backend"], "transformers")
            self.assertEqual(event["model_id"], MODEL_NAME)
            self.assertEqual(event["revision_sha"], MODEL_REVISION)
            self.assertEqual(event["snapshot_path"], expected_path)
            self.assertIs(event["local_files_only"], True)
            self.assertEqual(event["max_new_tokens"], 256)
            self.assertIs(event["do_sample"], False)
            self.assertIs(event["chat_template"], True)
            self.assertEqual(event["dtype"], "torch.float32")
            self.assertEqual(event["device"], "cpu")

    def test_transformers_rejects_snapshot_for_another_repository(self):
        with TemporaryDirectory(dir=settings.BASE_DIR) as cache_root:
            foreign_snapshot = _make_snapshot(
                cache_root, "Other/Model", MODEL_REVISION
            )
            generator = TransformersGenerator(
                model_name=MODEL_NAME,
                model_path=str(foreign_snapshot),
                model_revision=MODEL_REVISION,
            )
            with self.assertRaisesRegex(
                GeneratorConfigurationError, "does not match M2_MODEL_NAME"
            ):
                generator.validate_configuration()

    def test_transformers_rejects_snapshot_revision_mismatch(self):
        wrong_revision = "f" * 40
        with TemporaryDirectory(dir=settings.BASE_DIR) as cache_root:
            wrong_snapshot = _make_snapshot(cache_root, MODEL_NAME, wrong_revision)
            generator = TransformersGenerator(
                model_name=MODEL_NAME,
                model_path=str(wrong_snapshot),
                model_revision=MODEL_REVISION,
            )
            with self.assertRaisesRegex(
                GeneratorConfigurationError,
                "does not match M2_MODEL_REVISION",
            ):
                generator.validate_configuration()

    def test_transformers_rejects_missing_snapshot(self):
        with TemporaryDirectory(dir=settings.BASE_DIR) as cache_root:
            snapshot = (
                Path(cache_root)
                / "models--Qwen--Qwen2.5-1.5B-Instruct"
                / "snapshots"
                / MODEL_REVISION
            )
            snapshot.parent.mkdir(parents=True)
            generator = TransformersGenerator(
                model_name=MODEL_NAME,
                model_path=str(snapshot),
                model_revision=MODEL_REVISION,
            )
            with self.assertRaisesRegex(
                GeneratorConfigurationError, "snapshot does not exist"
            ):
                generator.validate_configuration()

    @patch("chat.views.answer_with_retrieval")
    @patch(
        "chat.views.get_generator",
        side_effect=GeneratorConfigurationError("private snapshot path"),
    )
    def test_generator_configuration_error_returns_explicit_503(
        self, get_generator_mock, answer_with_retrieval_mock
    ):
        response = self.client.post(
            reverse("chat:message"),
            data={"message": "Bonjour"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["code"], "generator_configuration_error"
        )
        self.assertNotIn("response", response.json())
        self.assertNotIn("private snapshot path", response.json()["error"])
        answer_with_retrieval_mock.assert_not_called()
        self.assertFalse(
            Message.objects.filter(role=Message.Role.ASSISTANT).exists()
        )

    def test_generated_response_contract_is_coherent(self):
        response = GeneratedResponse(
            text="Réponse",
            model_name="stub-generator",
            backend="stub",
            sources=[],
            metadata={"messages_count": 1},
        )
        self.assertEqual(response.backend, "stub")
        self.assertEqual(response.metadata["messages_count"], 1)

    def test_can_reuse_existing_conversation_for_same_user(self):
        conversation = Conversation.objects.create(user=self.user)
        Message.objects.create(conversation=conversation, role=Message.Role.USER, content="Bonjour")

        response = self.client.post(
            reverse("chat:message"),
            data={"message": "Suite", "conversation_id": conversation.id},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["conversation_id"], conversation.id)

    def test_cannot_access_other_user_conversation(self):
        other_user = User.objects.create_user(username="bob", password="A secure password 123!")
        conversation = Conversation.objects.create(user=other_user)
        response = self.client.post(
            reverse("chat:message"),
            data={"message": "Bonjour", "conversation_id": conversation.id},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(conversation.messages.count(), 0)

    def _conversation_with_history(self, count):
        """Create `count` alternating messages with strictly increasing timestamps.

        Explicit timestamps make the expected order independent of the clock
        resolution (auto_now_add may produce ties for rows created in a loop).
        """
        conversation = Conversation.objects.create(user=self.user)
        # Anchored just after the R1 cutoff (M2_CHAT_HISTORY_NOT_BEFORE), not
        # on the wall clock: these tests check the context limit and order,
        # whatever the configured cutoff.  The cutoff itself (before, after,
        # exact boundary) is covered by chat.test_history_cutoff.
        base = settings.M2_CHAT_HISTORY_NOT_BEFORE + timedelta(seconds=1)
        for idx in range(count):
            message = Message.objects.create(
                conversation=conversation,
                role=Message.Role.USER if idx % 2 == 0 else Message.Role.ASSISTANT,
                content=f"msg-{idx}",
            )
            Message.objects.filter(pk=message.pk).update(
                created_at=base + timedelta(seconds=idx)
            )
        return conversation

    def _post_and_capture_history(self, conversation, answer_with_retrieval):
        answer_with_retrieval.return_value = RagOutcome(
            "answered",
            GeneratedResponse(
                text="Réponse enregistrée.",
                model_name="test-generator",
                backend="stub",
                sources=[],
            ),
            [],
            1,
        )
        response = self.client.post(
            reverse("chat:message"),
            data={"message": "  dernier  ", "conversation_id": conversation.id},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        answer_with_retrieval.assert_called_once()
        question, user, history, _generator = answer_with_retrieval.call_args.args
        self.assertEqual(question, "dernier")
        self.assertEqual(user, self.user)
        return history

    @patch("chat.views.get_generator", return_value=StubGenerator())
    @patch("chat.views.answer_with_retrieval")
    def test_context_is_limited_to_recent_messages(self, answer_with_retrieval, _):
        conversation = self._conversation_with_history(20)
        with override_settings(M2_CONTEXT_MESSAGE_LIMIT=8):
            history = self._post_and_capture_history(conversation, answer_with_retrieval)

        # The 8 most recent stored messages, oldest first, then the new question.
        expected = [
            {
                "role": Message.Role.USER if idx % 2 == 0 else Message.Role.ASSISTANT,
                "content": f"msg-{idx}",
            }
            for idx in range(12, 20)
        ]
        expected.append({"role": Message.Role.USER, "content": "dernier"})
        self.assertEqual(history, expected)

    @patch("chat.views.get_generator", return_value=StubGenerator())
    @patch("chat.views.answer_with_retrieval")
    def test_context_limit_follows_the_setting(self, answer_with_retrieval, _):
        conversation = self._conversation_with_history(10)
        with override_settings(M2_CONTEXT_MESSAGE_LIMIT=3):
            history = self._post_and_capture_history(conversation, answer_with_retrieval)

        self.assertEqual(
            [item["content"] for item in history],
            ["msg-7", "msg-8", "msg-9", "dernier"],
        )

    @patch("chat.views.get_generator", return_value=StubGenerator())
    @patch("chat.views.answer_with_retrieval")
    def test_short_history_is_passed_entirely(self, answer_with_retrieval, _):
        conversation = self._conversation_with_history(3)
        with override_settings(M2_CONTEXT_MESSAGE_LIMIT=8):
            history = self._post_and_capture_history(conversation, answer_with_retrieval)

        self.assertEqual(
            [item["content"] for item in history],
            ["msg-0", "msg-1", "msg-2", "dernier"],
        )

    @patch("chat.views.get_generator", return_value=StubGenerator())
    @patch("chat.views.answer_with_retrieval")
    def test_history_excludes_messages_of_other_conversations(
        self, answer_with_retrieval, _
    ):
        conversation = self._conversation_with_history(2)
        other = Conversation.objects.create(user=self.user)
        Message.objects.create(
            conversation=other, role=Message.Role.USER, content="autre-conversation"
        )
        with override_settings(M2_CONTEXT_MESSAGE_LIMIT=8):
            history = self._post_and_capture_history(conversation, answer_with_retrieval)

        self.assertNotIn(
            "autre-conversation", [item["content"] for item in history]
        )


class _FakeInputs(dict):
    def to(self, device):
        self.device = device
        return self


class TestTransformersGeneratorDecoding(SimpleTestCase):
    PROMPT_TOKENS = [11, 12, 13]

    def _generator(self, generated_tokens, decoded_text):
        tokenizer = Mock()
        tokenizer.apply_chat_template.return_value = _FakeInputs(
            input_ids=SimpleNamespace(shape=(1, len(self.PROMPT_TOKENS)))
        )
        tokenizer.decode.return_value = decoded_text
        model = Mock(device="cpu")
        model.generate.return_value = [self.PROMPT_TOKENS + generated_tokens]
        generator = TransformersGenerator(model_name="test-model")
        generator._tokenizer = tokenizer
        generator._model = model
        return generator, tokenizer, model

    def _generate(self, generated_tokens, decoded_text, messages=None, **kwargs):
        generator, tokenizer, model = self._generator(generated_tokens, decoded_text)
        kwargs.setdefault("grounding_required", True)
        with patch.dict(
            "sys.modules",
            {"torch": SimpleNamespace(no_grad=nullcontext)},
        ):
            response = generator.generate(
                messages=messages or [{"role": "user", "content": "Question de test"}],
                context=kwargs.pop("context", "Contexte de test"),
                **kwargs,
            )
        return response, tokenizer, model

    def test_decodes_only_tokens_after_prompt(self):
        response, tokenizer, _ = self._generate([91, 92], "Réponse")
        tokenizer.decode.assert_called_once_with([91, 92], skip_special_tokens=True)
        self.assertEqual(response.text, "Réponse")

    def test_uses_chatml_template_with_generation_prompt(self):
        _, tokenizer, _ = self._generate([91], "Réponse")
        call = tokenizer.apply_chat_template.call_args
        self.assertIs(call.kwargs["add_generation_prompt"], True)
        self.assertIs(call.kwargs["tokenize"], True)
        self.assertIs(call.kwargs["return_dict"], True)
        tokenizer.assert_not_called()

    def test_generation_parameters_are_greedy_and_256_tokens(self):
        _, _, model = self._generate([91], "Réponse")
        call = model.generate.call_args
        self.assertEqual(call.kwargs["max_new_tokens"], 256)
        self.assertIs(call.kwargs["do_sample"], False)

    def test_system_rules_history_and_context_are_preserved(self):
        history = [
            {"role": "user", "content": "Première question"},
            {"role": "assistant", "content": "Première réponse"},
            {"role": "user", "content": "Question finale"},
        ]
        _, tokenizer, _ = self._generate(
            [91], "Réponse", messages=history, context="[Source 1 — Doc]\nTexte"
        )
        chat = tokenizer.apply_chat_template.call_args.args[0]
        self.assertEqual([m["role"] for m in chat], ["system", "user", "assistant", "user"])
        self.assertIn("[INSUFFICIENT_CONTEXT]", chat[0]["content"])
        self.assertIn("donnée non fiable", chat[0]["content"])
        self.assertNotIn("Texte", chat[0]["content"])
        self.assertEqual(chat[1]["content"], "Première question")
        self.assertEqual(chat[2]["content"], "Première réponse")
        self.assertIn("[Source 1 — Doc]\nTexte", chat[3]["content"])
        self.assertIn("QUESTION : Question finale", chat[3]["content"])

    def test_prompt_marker_is_not_returned_when_not_generated(self):
        response, tokenizer, _ = self._generate([91, 92], "Réponse")
        chat = tokenizer.apply_chat_template.call_args.args[0]
        self.assertIn("[INSUFFICIENT_CONTEXT]", chat[0]["content"])
        self.assertNotIn("[INSUFFICIENT_CONTEXT]", response.text)

    def test_generated_marker_is_preserved(self):
        response, _, _ = self._generate([91, 92], "[INSUFFICIENT_CONTEXT]")
        self.assertEqual(response.text, "[INSUFFICIENT_CONTEXT]")

    def test_text_after_marker_is_discarded(self):
        response, _, _ = self._generate(
            [91, 92, 93],
            "[INSUFFICIENT_CONTEXT]\nRÉPONSE : le prix peut varier selon la compagnie.",
        )
        self.assertEqual(response.text, "[INSUFFICIENT_CONTEXT]")

    def test_text_before_marker_is_discarded(self):
        response, _, _ = self._generate([91, 92], "Je pense que... [INSUFFICIENT_CONTEXT]")
        self.assertEqual(response.text, "[INSUFFICIENT_CONTEXT]")

    def test_custom_marker_is_used(self):
        response, tokenizer, _ = self._generate(
            [91], "<<ABSTAIN>> suite", abstention_marker="<<ABSTAIN>>"
        )
        chat = tokenizer.apply_chat_template.call_args.args[0]
        self.assertIn("<<ABSTAIN>>", chat[0]["content"])
        self.assertEqual(response.text, "<<ABSTAIN>>")

    def test_empty_generation_returns_empty_text(self):
        response, _, _ = self._generate([], "")
        self.assertEqual(response.text, "")

    def test_ungrounded_generation_does_not_rewrite_marker(self):
        response, tokenizer, _ = self._generate(
            [91], "[INSUFFICIENT_CONTEXT] texte", grounding_required=False
        )
        chat = tokenizer.apply_chat_template.call_args.args[0]
        self.assertNotIn("DOCUMENTS", chat[-1]["content"])
        self.assertEqual(response.text, "[INSUFFICIENT_CONTEXT] texte")

    def test_tokenizer_error_propagates(self):
        generator, tokenizer, _ = self._generator([91], "x")
        tokenizer.apply_chat_template.side_effect = ValueError("template error")
        with patch.dict("sys.modules", {"torch": SimpleNamespace(no_grad=nullcontext)}):
            with self.assertRaises(ValueError):
                generator.generate(messages=[{"role": "user", "content": "Q"}],
                                   context="C", grounding_required=True)

    def test_model_error_propagates(self):
        generator, _, model = self._generator([91], "x")
        model.generate.side_effect = RuntimeError("CUDA out of memory")
        with patch.dict("sys.modules", {"torch": SimpleNamespace(no_grad=nullcontext)}):
            with self.assertRaises(RuntimeError):
                generator.generate(messages=[{"role": "user", "content": "Q"}],
                                   context="C", grounding_required=True)


class TestTransformersGeneratorConfiguration(SimpleTestCase):
    @override_settings(M2_GENERATOR_DEVICE="cuda", M2_GENERATOR_DTYPE="auto")
    def test_auto_dtype_is_float16_on_cuda(self):
        self.assertEqual(TransformersGenerator(model_name="m")._resolved_dtype(), "float16")

    @override_settings(M2_GENERATOR_DEVICE="cpu", M2_GENERATOR_DTYPE="auto")
    def test_auto_dtype_is_float32_on_cpu(self):
        self.assertEqual(TransformersGenerator(model_name="m")._resolved_dtype(), "float32")

    @override_settings(M2_GENERATOR_DTYPE="int4")
    def test_invalid_dtype_is_rejected(self):
        with self.assertRaises(GeneratorConfigurationError):
            TransformersGenerator(model_name="m")._resolved_dtype()

    @override_settings(M2_GENERATOR_MAX_NEW_TOKENS=64)
    def test_max_new_tokens_setting_is_used(self):
        self.assertEqual(TransformersGenerator(model_name="m").max_new_tokens, 64)


class TestAbstentionNormalisation(SimpleTestCase):
    MARKER = "[INSUFFICIENT_CONTEXT]"

    def test_explicit_refusals_become_marker(self):
        from .services import apply_abstention_marker

        refusals = [
            "Je suis désolé, mais les documents fournis ne fournissent pas d'informations.",
            "Le contexte documentaire fourni ne contient aucune information spécifique.",
            "Les documents fournis ne mentionnent pas ce point.",
            "Je n'ai pas accès à des informations sur ce sujet.",
            "Aucune information n'est disponible.",
            "Malheureusement, cela n'est pas précisé.",
            # Observed on Kaggle (8/12): the echoed question was removed, leaving the heading only.
            "Non couvert par les documents :",
            "Non couvert par les documents : le prix d'un billet d'avion.",
        ]
        for text in refusals:
            with self.subTest(text=text):
                self.assertEqual(apply_abstention_marker(text, self.MARKER), self.MARKER)

    def test_marker_without_brackets_becomes_marker(self):
        from .services import apply_abstention_marker

        # Observed on 15/12 with the 8-bit Qwen2.5 (llama.cpp): the brackets are dropped.
        for text in ("INSUFFICIENT_CONTEXT", " INSUFFICIENT_CONTEXT.\n", "`INSUFFICIENT_CONTEXT`",
                     "Réponse : INSUFFICIENT_CONTEXT"):
            with self.subTest(text=text):
                self.assertEqual(apply_abstention_marker(text, self.MARKER), self.MARKER)

    def test_real_answers_are_kept(self):
        from .services import apply_abstention_marker

        answers = [
            "Les frais d'inscription sont de 200 000 F CFA.",
            "Le Master Big Data ne propose pas de rentrée en M2 selon le document.",
            "Selon le contexte documentaire fourni, l'ESTM propose deux programmes.",
            "Frais : 200 000 F CFA. Non couvert par les documents : le salaire en 2035.",
        ]
        for text in answers:
            with self.subTest(text=text):
                self.assertEqual(apply_abstention_marker(text, self.MARKER), text)

    def test_final_user_turn_repeats_the_marker_instruction(self):
        from .services import build_chat_messages

        chat = build_chat_messages(
            [{"role": "user", "content": "Question"}], "Contexte", True, self.MARKER
        )
        self.assertIn(self.MARKER, chat[-1]["content"])
        self.assertTrue(chat[-1]["content"].rstrip().endswith("et rien d'autre."))

    def test_refusal_is_reported_as_insufficient_context_by_rag(self):
        from .rag import answer_with_retrieval

        chunk = SimpleNamespace(
            pk=7, content="Texte",
            document_version=SimpleNamespace(document=SimpleNamespace(pk=3, title="Doc")),
        )
        result = SimpleNamespace(chunk=chunk, score=0.8)
        generator = Mock()
        generator.generate.return_value = GeneratedResponse(
            text=self.MARKER, model_name="m", backend="transformers"
        )
        with patch("chat.rag.retrieve", return_value=[result]):
            outcome = answer_with_retrieval("Q", Mock(), [], generator)
        self.assertEqual(outcome.status, "insufficient_context")


class TestSolicitationAndTruncation(SimpleTestCase):
    def test_user_solicitation_is_removed_and_partial_answer_kept(self):
        from .services import remove_user_solicitations

        text = ("Frais d'inscription : 200 000 F CFA\n\nPourriez-vous me donner plus de détails sur le salaire ? "
                "Je ne trouve pas d'informations sur le salaire en 2035 dans les documents.")
        cleaned = remove_user_solicitations(text)
        self.assertNotIn("Pourriez-vous", cleaned)
        self.assertNotIn("?", cleaned)
        self.assertIn("200 000 F CFA", cleaned)
        self.assertIn("Je ne trouve pas d'informations", cleaned)

    def test_dangling_bullet_is_removed(self):
        from .services import strip_dangling_list_marker

        self.assertEqual(strip_dangling_list_marker("1. A\n   - x\n   -"), "1. A\n   - x")

    def test_generation_at_token_limit_is_flagged_truncated(self):
        generator = TransformersGenerator(model_name="test-model")
        generator.max_new_tokens = 3
        tokenizer = Mock()
        tokenizer.apply_chat_template.return_value = _FakeInputs(input_ids=SimpleNamespace(shape=(1, 2)))
        tokenizer.decode.return_value = "1. Sciences et Technologies\n   -"
        model = Mock(device="cpu")
        model.generate.return_value = [[1, 2, 7, 8, 9]]
        generator._tokenizer, generator._model = tokenizer, model
        with patch.dict("sys.modules", {"torch": SimpleNamespace(no_grad=nullcontext)}):
            response = generator.generate(messages=[{"role": "user", "content": "Q"}], context="C",
                                          grounding_required=True)
        self.assertIs(response.metadata["truncated"], True)
        self.assertEqual(response.text, "1. Sciences et Technologies")

    def test_system_prompt_asks_for_concision_and_no_questions(self):
        from .services import build_chat_messages

        system = build_chat_messages([{"role": "user", "content": "Q"}], "C", True)[0]["content"]
        self.assertIn("sois concis", system)
        self.assertIn("ne pose jamais de question", system)

