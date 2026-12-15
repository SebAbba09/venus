"""Source marks in answers and the passages given to the model (15/12/2026)."""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from .rag import answer_with_retrieval, nettoyer_marques_sources
from .services import GeneratedResponse


class _Generateur:
    def __init__(self, texte):
        self.texte = texte
        self.appels = []

    def generate(self, **kwargs):
        self.appels.append(kwargs)
        return GeneratedResponse(self.texte, "essai", "essai", [])


def _passage(texte="Le tournoi est reporté car le terrain est indisponible.", numero=1):
    document = SimpleNamespace(pk=numero, title=f"Document {numero}")
    version = SimpleNamespace(document=document)
    chunk = SimpleNamespace(pk=numero, content=texte, document_version=version)
    return SimpleNamespace(chunk=chunk, score=0.9, model_name="m", model_revision="r")


class NettoyageMarquesTests(SimpleTestCase):
    def test_placeholder_copied_from_the_instructions_is_removed(self):
        texte = "Oui, le tournoi a été reporté. [Source N]"
        self.assertEqual(nettoyer_marques_sources(texte, 5), "Oui, le tournoi a été reporté.")

    def test_placeholder_before_punctuation_leaves_no_space(self):
        self.assertEqual(nettoyer_marques_sources("Il dure 30 minutes [Source N].", 3),
                         "Il dure 30 minutes.")

    def test_valid_reference_is_kept(self):
        self.assertEqual(nettoyer_marques_sources("30 minutes [Source 1].", 5),
                         "30 minutes [Source 1].")

    def test_number_beyond_the_given_passages_is_removed(self):
        self.assertEqual(nettoyer_marques_sources("30 minutes [Source 7].", 5), "30 minutes.")
        self.assertEqual(nettoyer_marques_sources("30 minutes [Source 0].", 5), "30 minutes.")

    def test_several_references_are_written_in_one_form(self):
        self.assertEqual(nettoyer_marques_sources("Oui [Source 1, 2] et [sources 2 et 3].", 3),
                         "Oui [Sources 1, 2] et [Sources 2, 3].")

    def test_list_with_an_invalid_number_is_removed(self):
        self.assertEqual(nettoyer_marques_sources("Oui [Sources 2 et 9].", 3), "Oui.")

    def test_document_title_after_the_number_is_dropped(self):
        self.assertEqual(
            nettoyer_marques_sources("7 jours [Source 2 — Règlement intérieur].", 3),
            "7 jours [Source 2].")

    def test_other_forms_without_number_are_removed(self):
        for marque in ("[Source]", "[Source X]", "[source n°]", "[Extrait N]"):
            with self.subTest(marque=marque):
                self.assertEqual(nettoyer_marques_sources(f"Réponse {marque}.", 3), "Réponse.")

    def test_lists_and_lines_are_preserved(self):
        texte = "Les sorties :\n- Gorée [Source N]\n- Musée [Source 2]"
        self.assertEqual(nettoyer_marques_sources(texte, 2),
                         "Les sorties :\n- Gorée\n- Musée [Source 2]")

    def test_ordinary_brackets_are_untouched(self):
        texte = "Voir l'article 9 [alinéa 2] du règlement."
        self.assertEqual(nettoyer_marques_sources(texte, 3), texte)


class FinalisationTests(SimpleTestCase):
    @patch("chat.rag.retrieve", return_value=[_passage()])
    def test_final_answer_has_no_placeholder(self, retrieve_mock):
        generateur = _Generateur("Oui, le tournoi est reporté. [Source N]")
        outcome = answer_with_retrieval("Le tournoi est-il reporté ?", object(), [], generateur)
        self.assertEqual(outcome.status, "answered")
        self.assertEqual(outcome.response.text, "Oui, le tournoi est reporté.")

    @patch("chat.rag.retrieve", return_value=[_passage()])
    def test_answer_made_only_of_marks_is_a_generation_error(self, retrieve_mock):
        outcome = answer_with_retrieval("question", object(), [], _Generateur("[Source N]"))
        self.assertEqual(outcome.status, "error")
        self.assertEqual(outcome.error_code, "generation_unavailable")

    @patch("chat.rag.retrieve", return_value=[_passage()])
    def test_abstention_is_still_detected(self, retrieve_mock):
        outcome = answer_with_retrieval("question", object(), [],
                                        _Generateur("[INSUFFICIENT_CONTEXT]"))
        self.assertEqual(outcome.status, "insufficient_context")


class PassagesDonnesAuModeleTests(SimpleTestCase):
    @override_settings(M2_RAG_NOMBRE_PASSAGES=3)
    @patch("chat.rag.retrieve", return_value=[_passage()])
    def test_number_of_passages_comes_from_the_settings(self, retrieve_mock):
        answer_with_retrieval("question", object(), [], _Generateur("Oui."))
        self.assertEqual(retrieve_mock.call_args.kwargs["top_k"], 3)

    @patch("chat.rag.retrieve", return_value=[_passage()])
    def test_default_is_three_passages(self, retrieve_mock):
        answer_with_retrieval("question", object(), [], _Generateur("Oui."))
        self.assertEqual(retrieve_mock.call_args.kwargs["top_k"], 3)

    @override_settings(M2_RAG_CONTEXTE_MAX_CARACTERES=900)
    @patch("chat.rag.retrieve",
           return_value=[_passage("mot " * 400, numero=n) for n in (1, 2, 3)])
    def test_context_size_comes_from_the_settings(self, retrieve_mock):
        generateur = _Generateur("Oui.")
        answer_with_retrieval("question", object(), [], generateur)
        self.assertLessEqual(len(generateur.appels[0]["context"]), 900)

    @override_settings(M2_RAG_CONTEXTE_MAX_CARACTERES=900)
    @patch("chat.rag.retrieve",
           return_value=[_passage("mot " * 100, numero=n) for n in (1, 2, 3, 4)])
    def test_reference_to_a_passage_cut_by_the_size_is_removed(self, retrieve_mock):
        # 4 passages of about 420 characters: only 3 fit in 900 characters (the third cut).
        outcome = answer_with_retrieval("question", object(), [],
                                        _Generateur("Oui [Source 4]. Et [Source 3]."))
        self.assertEqual(outcome.response.text, "Oui. Et [Source 3].")
