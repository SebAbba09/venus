from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from .rag import answer_with_retrieval
from knowledge.retrieval import RetrievalConfigurationError, RetrievalError
from .services import GeneratedResponse, StubGenerator


class FakeGenerator:
    def __init__(self, text="grounded answer"):
        self.text = text
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        return GeneratedResponse(self.text, "fake", "fake", [])


def result(text="document evidence", score=0.9, chunk_id=2):
    document = SimpleNamespace(pk=1, title="Document")
    version = SimpleNamespace(document=document)
    chunk = SimpleNamespace(pk=chunk_id, content=text, document_version=version)
    return SimpleNamespace(
        chunk=chunk, score=score, model_name="model", model_revision="rev"
    )


class RagOutcomeTests(SimpleTestCase):
    def test_grounded_stub_never_echoes_the_question(self):
        question = "Which undocumented fact should be invented?"
        response = StubGenerator().generate(
            messages=[{"role": "user", "content": question}],
            context="document evidence",
            grounding_required=True,
            abstention_marker="[INSUFFICIENT_CONTEXT]",
        )

        self.assertEqual(response.text, "[INSUFFICIENT_CONTEXT]")
        self.assertNotIn(question, response.text)

    @patch(
        "chat.rag.retrieve",
        return_value=[
            result(chunk_id=2),
            result(text="additional document evidence", chunk_id=3),
        ],
    )
    def test_grounded_stub_keeps_sources_and_retrieved_count_coherent(
        self, retrieve_mock
    ):
        outcome = answer_with_retrieval(
            "question",
            object(),
            [{"role": "user", "content": "question"}],
            StubGenerator(),
        )

        self.assertEqual(outcome.status, "insufficient_context")
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.retrieved_count, 2)
        self.assertEqual(len(outcome.sources), outcome.retrieved_count)
        self.assertEqual(
            [source["chunk_id"] for source in outcome.sources],
            [2, 3],
        )

    def test_ungrounded_stub_ignores_the_abstention_marker(self):
        question = "Question de démonstration"
        marker = "[INSUFFICIENT_CONTEXT]"
        response = StubGenerator().generate(
            messages=[{"role": "user", "content": question}],
            grounding_required=False,
            abstention_marker=marker,
        )

        self.assertEqual(response.text, f"Réponse M2 pour : {question}")
        self.assertNotEqual(response.text, marker)

    def test_stub_preserves_demo_response_without_grounding(self):
        messages = [{"role": "user", "content": "Bonjour"}]
        for grounding_kwargs in ({}, {"grounding_required": False}):
            with self.subTest(grounding_kwargs=grounding_kwargs):
                response = StubGenerator().generate(
                    messages=messages,
                    context="document evidence",
                    **grounding_kwargs,
                )
                self.assertEqual(response.text, "Réponse M2 pour : Bonjour")

        self.assertEqual(
            StubGenerator().generate().text,
            "Réponse de démonstration M2.",
        )

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_stub_grounded_request_abstains_with_retrieved_sources(
        self, retrieve_mock
    ):
        outcome = answer_with_retrieval(
            "question",
            object(),
            [{"role": "user", "content": "question"}],
            StubGenerator(),
        )

        self.assertEqual(outcome.status, "insufficient_context")
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.retrieved_count, 1)
        self.assertEqual(len(outcome.sources), 1)

    def test_stub_uses_custom_abstention_marker(self):
        response = StubGenerator().generate(
            messages=[{"role": "user", "content": "question"}],
            context="document evidence",
            grounding_required=True,
            abstention_marker="[NO_DOCUMENTARY_EVIDENCE]",
        )

        self.assertEqual(response.text, "[NO_DOCUMENTARY_EVIDENCE]")

    def test_stub_uses_default_marker_when_custom_marker_is_missing_or_empty(self):
        marker_options = (
            {},
            {"abstention_marker": None},
            {"abstention_marker": ""},
            {"abstention_marker": "   "},
            {"abstention_marker": 123},
        )
        for options in marker_options:
            with self.subTest(options=options):
                response = StubGenerator().generate(
                    messages=[{"role": "user", "content": "question"}],
                    context="document evidence",
                    grounding_required=True,
                    **options,
                )
                self.assertEqual(response.text, "[INSUFFICIENT_CONTEXT]")

    @patch("chat.rag.retrieve", return_value=[])
    def test_no_results_abstains_without_generation(self, retrieve_mock):
        generator = FakeGenerator()
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "insufficient_context")
        self.assertIsNone(outcome.response)
        self.assertEqual(generator.calls, [])

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_empty_generation_is_a_generation_error(self, retrieve_mock):
        generator = FakeGenerator("")
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "error")
        self.assertEqual(outcome.error_code, "generation_unavailable")
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.retrieved_count, 1)

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_whitespace_generation_is_a_generation_error(self, retrieve_mock):
        generator = FakeGenerator("   \n  ")
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "error")
        self.assertEqual(outcome.error_code, "generation_unavailable")
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.retrieved_count, 1)

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_grounded_answer_is_answered_and_has_sources(self, retrieve_mock):
        generator = FakeGenerator()
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "answered")
        self.assertEqual(len(outcome.sources), 1)
        self.assertTrue(generator.calls[0]["context"])

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_generator_marker_becomes_abstention(self, retrieve_mock):
        generator = FakeGenerator("[INSUFFICIENT_CONTEXT]")
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "insufficient_context")
        self.assertIsNone(outcome.response)

    @patch("chat.rag.retrieve", side_effect=RetrievalError("database down"))
    def test_technical_error_is_not_documentary_abstention(self, retrieve_mock):
        generator = FakeGenerator()
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "error")
        self.assertEqual(outcome.error_code, "retrieval_unavailable")

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_context_is_bounded(self, retrieve_mock):
        generator = FakeGenerator()
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertLessEqual(len(generator.calls[0]["context"]), 12000)


    @patch("chat.rag.retrieve", side_effect=RetrievalConfigurationError("bad config"))
    def test_configuration_error_is_also_status_error(self, retrieve_mock):
        generator = FakeGenerator()
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(outcome.status, "error")
        self.assertEqual(outcome.error_code, "retrieval_not_configured")
        self.assertIsNone(outcome.response)
        self.assertEqual(generator.calls, [])

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_generator_exception_is_status_error_with_retrieved_count(self, retrieve_mock):
        class BrokenGenerator:
            def generate(self, **kwargs):
                raise RuntimeError("model crash")
        outcome = answer_with_retrieval("question", object(), [], BrokenGenerator())
        self.assertEqual(outcome.status, "error")
        self.assertEqual(outcome.error_code, "generation_unavailable")
        self.assertIsNone(outcome.response)
        self.assertEqual(outcome.retrieved_count, 1)

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_sources_list_contains_expected_fields(self, retrieve_mock):
        generator = FakeGenerator()
        outcome = answer_with_retrieval("question", object(), [], generator)
        self.assertEqual(len(outcome.sources), 1)
        src = outcome.sources[0]
        self.assertIn("document_id", src)
        self.assertIn("chunk_id", src)
        self.assertIn("title", src)
        self.assertIn("score", src)

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_grounding_flag_and_marker_are_transmitted_to_generator(self, retrieve_mock):
        generator = FakeGenerator()
        answer_with_retrieval("question", object(), [], generator)
        call = generator.calls[0]
        self.assertTrue(call.get("grounding_required"))
        self.assertEqual(call.get("abstention_marker"), "[INSUFFICIENT_CONTEXT]")

    @patch("chat.rag.retrieve", return_value=[result()])
    def test_messages_are_forwarded_to_generator(self, retrieve_mock):
        generator = FakeGenerator()
        msgs = [{"role": "user", "content": "bonjour"}]
        answer_with_retrieval("question", object(), msgs, generator)
        self.assertEqual(generator.calls[0]["messages"], msgs)


class SourceUsageAndCoverageTests(SimpleTestCase):
    FEES = ("Frais d'inscription : 200 000 F CFA. Scolarité annuelle : 1 200 000 F CFA, "
            "soit 120 000 F CFA par mois.")
    OTHER = "Le Master Ressources Humaines forme des cadres en gestion du personnel."

    def _answer(self, text, results):
        with patch("chat.rag.retrieve", return_value=results):
            return answer_with_retrieval("Question", object(), [], FakeGenerator(text))

    def test_source_sharing_wording_with_answer_is_marked_used(self):
        outcome = self._answer(
            "Les frais d'inscription sont de 200 000 F CFA et la scolarité annuelle de 1 200 000 F CFA, soit 120 000 F CFA par mois.",
            [result(self.FEES, chunk_id=2), result(self.OTHER, chunk_id=5)],
        )
        used = {s["chunk_id"]: s["text_match"] for s in outcome.sources}
        self.assertEqual(used, {2: True, 5: False})

    def test_no_source_marked_used_when_answer_shares_no_wording(self):
        outcome = self._answer("Réponse sans recoupement textuel.", [result(self.FEES)])
        self.assertEqual([s["text_match"] for s in outcome.sources], [False])

    def test_complete_answer_coverage(self):
        outcome = self._answer("Les frais d'inscription sont de 200 000 F CFA.", [result(self.FEES)])
        self.assertEqual(outcome.status, "answered")
        self.assertEqual(outcome.coverage, "complete")

    def test_partial_answer_is_flagged_but_still_answered(self):
        for text in (
            "Frais : 200 000 F CFA. Non couvert par les documents : le salaire en 2035.",
            "Frais : 200 000 F CFA. Je ne trouve pas d'informations sur le salaire en 2035 dans ces documents.",
            "Frais : 200 000 F CFA. Les informations sur le salaire ne sont pas disponibles dans les documents fournis.",
        ):
            with self.subTest(text=text):
                outcome = self._answer(text, [result(self.FEES)])
                self.assertEqual(outcome.status, "answered")
                self.assertEqual(outcome.coverage, "partial")

    def test_abstention_and_error_have_no_coverage(self):
        outcome = self._answer("[INSUFFICIENT_CONTEXT]", [result(self.FEES)])
        self.assertEqual(outcome.status, "insufficient_context")
        self.assertIsNone(outcome.coverage)
        with patch("chat.rag.retrieve", side_effect=RetrievalError("db")):
            outcome = answer_with_retrieval("Q", object(), [], FakeGenerator())
        self.assertEqual(outcome.status, "error")
        self.assertIsNone(outcome.coverage)

    def test_truncated_generation_is_reported(self):
        class Truncating(FakeGenerator):
            def generate(self, **kwargs):
                return GeneratedResponse("Réponse coupée", "fake", "fake", [], metadata={"truncated": True})

        with patch("chat.rag.retrieve", return_value=[result(self.FEES)]):
            outcome = answer_with_retrieval("Q", object(), [], Truncating())
        self.assertTrue(outcome.truncated)
        self.assertEqual(outcome.mode, "generation")

