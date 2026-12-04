from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from .rag import answer_with_retrieval
from .services import GeneratedResponse
from .structured import find_item_blocks, requested_category, structured_list_answer

FORMATION = (
    "TITLE: Formation initiale\nID: ESTM_001\n"
    "Le programme Sciences et Technologies est un cursus ouvert de BAC+1 à Bac+5. "
    "Découvrez ci-dessous les différentes filières de ce programme :\n"
    "Licence Télécommunications - Réseaux & Cybersécurité (Bac+3)\n"
    "Licence Génie logiciel et Réseaux (ex Téléinformatique - Bac+3)\n"
    "Licence Communication, Informatique et Multimédia (Bac+3)\n"
    "Licence Génie Électrique et Energies Renouvelables (Bac+3)\n"
    "Master Big data & Intelligence artificielle (Bac+5)\n"
    "Master Monétique et Transactions Sécurisées (Bac+5)\n"
    "Le programme Management - Communication est un cursus ouvert de BAC+1 à Bac+5. "
    "Découvrez ci-dessous les différentes filières de ce programme :\n"
    "Licence Sciences de gestion (avec 6 spécialisations - Bac+3)\n"
    "Licence Finance-Comptabilité (Bac+3)\n"
    "Master Ingénierie des Ressources Humaines (Bac+5)\n"
    "Licence Droit - 2 spécialisations (Bac+3)"
)
ST_LICENCES = [
    "Licence Télécommunications - Réseaux & Cybersécurité (Bac+3)",
    "Licence Génie logiciel et Réseaux (ex Téléinformatique - Bac+3)",
    "Licence Communication, Informatique et Multimédia (Bac+3)",
    "Licence Génie Électrique et Energies Renouvelables (Bac+3)",
]


def result(text, chunk_id=1, title="Formation initiale", document_id=1, score=0.9):
    document = SimpleNamespace(pk=document_id, title=title)
    chunk = SimpleNamespace(pk=chunk_id, content=text, document_version=SimpleNamespace(document=document))
    return SimpleNamespace(chunk=chunk, score=score, model_name="m", model_revision="r")


class StructuredListExtractionTests(SimpleTestCase):
    def test_blocks_and_categories_are_detected(self):
        blocks, keys = find_item_blocks(FORMATION)
        self.assertEqual(keys, {"licence", "master"})
        self.assertEqual(len(blocks), 2)

    def test_requested_licences_of_the_named_programme_are_returned_verbatim(self):
        answer = structured_list_answer(
            "Quelles filières de licence sont disponibles dans le programme Sciences et Technologies de l'ESTM ?",
            [result(FORMATION)],
        )
        self.assertEqual(answer["items"], ST_LICENCES)
        for item in ST_LICENCES:
            self.assertIn(item, answer["text"])

    def test_categories_are_never_mixed(self):
        answer = structured_list_answer(
            "Quelles filières de licence sont disponibles dans le programme Sciences et Technologies ?",
            [result(FORMATION)],
        )
        self.assertNotIn("Master", answer["text"])
        self.assertNotIn("Sciences de gestion", answer["text"])

    def test_masters_of_the_other_programme(self):
        answer = structured_list_answer(
            "Quels masters propose le programme Management - Communication ?", [result(FORMATION)]
        )
        self.assertEqual(answer["items"], ["Master Ingénierie des Ressources Humaines (Bac+5)"])

    def test_specific_item_question_is_not_a_list_request(self):
        self.assertIsNone(structured_list_answer(
            "Quels sont les frais du Master Génie Logiciel et Administration Réseau ?", [result(FORMATION)]
        ))

    def test_non_list_question_is_ignored(self):
        self.assertIsNone(structured_list_answer("Combien coûte la licence ?", [result(FORMATION)]))

    def test_ambiguous_programme_returns_none(self):
        self.assertIsNone(structured_list_answer(
            "Quelles filières de licence propose l'ESTM ?", [result(FORMATION)]
        ))

    def test_no_item_is_invented(self):
        answer = structured_list_answer(
            "Quelles licences sont proposées dans le programme Sciences et Technologies ?", [result(FORMATION)]
        )
        source_lines = set(FORMATION.split("\n"))
        self.assertTrue(all(item in source_lines for item in answer["items"]))

    def test_requested_category_requires_common_noun(self):
        self.assertEqual(requested_category("Quelles licences existent ?", {"licence", "master"}), "licence")
        self.assertIsNone(requested_category("Quel est le prix du Master Big Data ?", {"licence", "master"}))
        self.assertIsNone(requested_category("Quelles licences et quels masters ?", {"licence", "master"}))


class StructuredAnswerThroughRagTests(SimpleTestCase):
    class Generator:
        def __init__(self):
            self.calls = 0

        def generate(self, **kwargs):
            self.calls += 1
            return GeneratedResponse("généré", "fake", "fake", [])

    def test_structured_answer_bypasses_generation_and_keeps_provenance(self):
        generator = self.Generator()
        other = result("Notre école forme des ingénieurs.", chunk_id=9, title="Notre École", document_id=9)
        with patch("chat.rag.retrieve", return_value=[result(FORMATION, chunk_id=30), other]):
            outcome = answer_with_retrieval(
                "Quelles filières de licence sont disponibles dans le programme Sciences et Technologies ?",
                object(), [], generator,
            )
        self.assertEqual(generator.calls, 0)
        self.assertEqual(outcome.status, "answered")
        self.assertEqual(outcome.mode, "structured_list")
        self.assertEqual(outcome.response.backend, "extraction")
        self.assertIn("passage 30", outcome.response.text)
        matches = {s["chunk_id"]: s["text_match"] for s in outcome.sources}
        self.assertEqual(matches, {30: True, 9: False})
        self.assertEqual([s["document_id"] for s in outcome.sources], [1, 9])

    def test_non_list_question_uses_generation(self):
        generator = self.Generator()
        with patch("chat.rag.retrieve", return_value=[result(FORMATION)]):
            outcome = answer_with_retrieval("Quels sont les deux grands programmes ?", object(), [], generator)
        self.assertEqual(generator.calls, 1)
        self.assertEqual(outcome.mode, "generation")
