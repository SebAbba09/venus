"""Remembered answers, waiting line and live answers (15/12/2026)."""
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from chat.file_generation import FileGenerations
from chat.models import Message
from chat.rag import INSUFFICIENT_CONTEXT_MESSAGE, answer_with_retrieval
from chat.services import GeneratedResponse, TextGenerator
from users.models import User

QUESTION = 'Combien d’absences sont tolérées ?'
REPONSE = 'Au-delà de 3 absences non justifiées dans un module, l’étudiant passe au rattrapage.'


def _resultat(pk=7, contenu='Trois absences non justifiées renvoient au rattrapage.'):
    chunk = SimpleNamespace(
        pk=pk, content=contenu, document_version_id=11,
        document_version=SimpleNamespace(pk=11, document=SimpleNamespace(pk=3, title='Règlement')),
    )
    return SimpleNamespace(chunk=chunk, score=0.8)


class GenerateurCompteur(TextGenerator):
    backend_name = 'compteur'
    model_name = 'compteur-1'

    def __init__(self, texte=REPONSE, morceaux=None, tronque=False, erreur=False):
        self.texte, self.morceaux, self.tronque, self.erreur = texte, morceaux, tronque, erreur
        self.appels = 0

    def generate(self, messages=None, context=None, **kwargs):
        self.appels += 1
        if self.erreur:
            raise RuntimeError('modèle arrêté')
        return GeneratedResponse(text=self.texte, model_name=self.model_name, backend=self.backend_name,
                                 sources=[], metadata={'truncated': self.tronque})

    def generate_stream(self, messages=None, context=None, **kwargs):
        for morceau in self.morceaux or []:
            yield 'delta', morceau
        yield 'fin', self.generate(messages, context, **kwargs)


def _premiere(question=QUESTION):
    return [{'role': 'user', 'content': question}]


@override_settings(M2_CACHE_REPONSES_SECONDES=3600)
class MemoireTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        recherche = patch('chat.rag.retrieve', return_value=[_resultat()])
        self.retrieve = recherche.start()
        self.addCleanup(recherche.stop)
        liste = patch('chat.rag.structured_list_answer', return_value=None)
        liste.start()
        self.addCleanup(liste.stop)

    def _demander(self, generateur, question=QUESTION, messages=None):
        return answer_with_retrieval(question, SimpleNamespace(pk=1), messages or _premiere(question), generateur)

    def test_same_first_question_is_generated_once(self):
        g = GenerateurCompteur()
        premiere = self._demander(g)
        seconde = self._demander(g)
        self.assertEqual(g.appels, 1)
        self.assertEqual(seconde.status, 'answered')
        self.assertEqual(seconde.mode, 'memoire')
        self.assertEqual(seconde.response.text, premiere.response.text)
        self.assertEqual(seconde.sources, premiere.sources)

    def test_spacing_capitals_and_final_mark_do_not_matter(self):
        g = GenerateurCompteur()
        self._demander(g, QUESTION)
        self._demander(g, '  COMBIEN d’absences   sont tolérées  ')
        self.assertEqual(g.appels, 1)

    def test_follow_up_question_is_always_generated(self):
        g = GenerateurCompteur()
        suite = [{'role': 'user', 'content': 'Bonjour'}, {'role': 'assistant', 'content': 'Bonjour !'},
                 {'role': 'user', 'content': QUESTION}]
        self._demander(g, messages=suite)
        self._demander(g, messages=suite)
        self.assertEqual(g.appels, 2)

    def test_other_passages_give_another_answer(self):
        g = GenerateurCompteur()
        self._demander(g)
        self.retrieve.return_value = [_resultat(pk=8)]
        self._demander(g)
        self.assertEqual(g.appels, 2)

    def test_truncated_answers_and_errors_are_not_kept(self):
        g = GenerateurCompteur(tronque=True)
        self._demander(g)
        self._demander(g)
        self.assertEqual(g.appels, 2)
        en_panne = GenerateurCompteur(erreur=True)
        self.assertEqual(self._demander(en_panne).status, 'error')
        g2 = GenerateurCompteur()
        self._demander(g2)
        self.assertEqual(g2.appels, 1)

    def test_abstention_is_remembered_too(self):
        g = GenerateurCompteur(texte='[INSUFFICIENT_CONTEXT]')
        self.assertEqual(self._demander(g).status, 'insufficient_context')
        self.assertEqual(self._demander(g).status, 'insufficient_context')
        self.assertEqual(g.appels, 1)

    @override_settings(M2_CACHE_REPONSES_SECONDES=0)
    def test_zero_switches_the_memory_off(self):
        g = GenerateurCompteur()
        self._demander(g)
        self._demander(g)
        self.assertEqual(g.appels, 2)


class FileGenerationsTests(SimpleTestCase):
    def test_first_come_first_served(self):
        file = FileGenerations(1)
        t1, t2 = file.entrer(), file.entrer()
        self.assertTrue(file.essayer_demarrer(t1, 0))
        self.assertEqual(file.position(t2), 1)
        self.assertFalse(file.essayer_demarrer(t2, 0))
        file.sortir(t1)
        self.assertTrue(file.essayer_demarrer(t2, 0))
        self.assertEqual(file.position(t2), 0)

    def test_someone_leaving_the_line_does_not_block_the_others(self):
        file = FileGenerations(1)
        t1, t2, t3 = file.entrer(), file.entrer(), file.entrer()
        self.assertTrue(file.essayer_demarrer(t1, 0))
        self.assertEqual(file.position(t3), 2)
        file.sortir(t2)  # left before its turn
        self.assertEqual(file.position(t3), 1)
        file.sortir(t1)
        self.assertTrue(file.essayer_demarrer(t3, 0))


def _evenements(reponse):
    texte = b''.join(reponse.streaming_content).decode('utf-8')
    return [json.loads(bloc[len('data: '):]) for bloc in texte.split('\n\n') if bloc.startswith('data: ')]


@override_settings(M2_CACHE_REPONSES_SECONDES=0, M2_ATTENTE_INTERVALLE_SECONDES=0.1)
class FluxTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='flux', password='p')
        self.client.force_login(self.user)
        for cible, valeur in (('chat.rag.retrieve', [_resultat()]), ('chat.rag.structured_list_answer', None)):
            p = patch(cible, return_value=valeur)
            p.start()
            self.addCleanup(p.stop)

    def _envoyer(self, generateur, **donnees):
        corps = {'message': QUESTION}
        corps.update(donnees)
        with patch('chat.views.get_generator', return_value=generateur):
            return self.client.post(reverse('chat:message-flux'), json.dumps(corps),
                                    content_type='application/json')

    def test_text_arrives_in_pieces_then_the_final_answer(self):
        g = GenerateurCompteur(morceaux=['Au-delà de 3 absences ', 'non justifiées dans un module, ',
                                         'l’étudiant passe au rattrapage.'])
        reponse = self._envoyer(g)
        self.assertEqual(reponse.status_code, 200)
        self.assertTrue(reponse['Content-Type'].startswith('text/event-stream'))
        self.assertEqual(reponse['Cache-Control'], 'no-cache')
        evenements = _evenements(reponse)
        types = [e['type'] for e in evenements]
        self.assertIn('texte', types)
        self.assertEqual(types[-1], 'fin')
        fin = evenements[-1]
        self.assertEqual(fin['response'], REPONSE)
        self.assertEqual(''.join(e['delta'] for e in evenements if e['type'] == 'texte'), REPONSE)
        self.assertTrue(fin['message_id'] and fin['conversation_id'])
        self.assertEqual(Message.objects.filter(conversation_id=fin['conversation_id']).count(), 2)

    def test_abstention_marker_is_never_shown_while_writing(self):
        g = GenerateurCompteur(texte='[INSUFFICIENT_CONTEXT]', morceaux=['[INSUFF', 'ICIENT_CONTEXT]'])
        evenements = _evenements(self._envoyer(g))
        self.assertNotIn('texte', [e['type'] for e in evenements])
        self.assertEqual(evenements[-1]['response'], INSUFFICIENT_CONTEXT_MESSAGE)

    def test_generation_error_ends_with_an_error_event(self):
        evenements = _evenements(self._envoyer(GenerateurCompteur(erreur=True)))
        self.assertEqual(evenements[-1]['type'], 'erreur')
        self.assertEqual(evenements[-1]['code'], 'generation_unavailable')
        self.assertEqual(Message.objects.count(), 0)

    def test_invalid_request_is_refused_before_streaming(self):
        reponse = self.client.post(reverse('chat:message-flux'), '{', content_type='application/json')
        self.assertEqual(reponse.status_code, 400)
        self.assertEqual(reponse.json()['code'], 'invalid_json')

    def test_waiting_position_is_sent_while_the_model_is_busy(self):
        file = FileGenerations(1)
        occupant = file.entrer()
        self.assertTrue(file.essayer_demarrer(occupant, 0))
        threading.Timer(0.35, file.sortir, args=[occupant]).start()
        with patch('chat.views.FILE_GENERATIONS', file):
            evenements = _evenements(self._envoyer(GenerateurCompteur(morceaux=[REPONSE])))
        attentes = [e for e in evenements if e['type'] == 'attente']
        self.assertTrue(attentes)
        self.assertEqual(attentes[0]['position'], 1)
        self.assertEqual(evenements[-1]['type'], 'fin')

    def test_login_is_required(self):
        self.client.logout()
        reponse = self.client.post(reverse('chat:message-flux'), json.dumps({'message': 'x'}),
                                   content_type='application/json')
        self.assertEqual(reponse.status_code, 302)


class GenerateurLent(TextGenerator):
    """Writes one piece, then waits: the page can leave in the meantime."""
    backend_name = 'lent'
    model_name = 'lent-1'

    def __init__(self, lecture=0.0):
        self.lecture = lecture
        self.suite = threading.Event()
        self.ferme = threading.Event()

    def generate(self, messages=None, context=None, **kwargs):
        return GeneratedResponse(text=REPONSE, model_name=self.model_name, backend=self.backend_name,
                                 sources=[], metadata={})

    def generate_stream(self, messages=None, context=None, **kwargs):
        try:
            if self.lecture:
                time.sleep(self.lecture)  # the model reads the passages, silently
            yield 'delta', 'Au-delà de 3 absences non justifiées dans un module, '
            self.suite.wait(5)
            yield 'delta', 'l’étudiant passe au rattrapage.'
            yield 'fin', self.generate()
        finally:
            self.ferme.set()


@override_settings(M2_CACHE_REPONSES_SECONDES=0, M2_ATTENTE_INTERVALLE_SECONDES=0.1)
class ArretTests(TestCase):
    """Button « Arrêter » (15/12/2026): the page closes the connection."""

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='arret', password='p')
        self.client.force_login(self.user)
        for cible, valeur in (('chat.rag.retrieve', [_resultat()]), ('chat.rag.structured_list_answer', None)):
            p = patch(cible, return_value=valeur)
            p.start()
            self.addCleanup(p.stop)
        self.file = FileGenerations(1)
        p = patch('chat.views.FILE_GENERATIONS', self.file)
        p.start()
        self.addCleanup(p.stop)

    def _envoyer(self, generateur):
        with patch('chat.views.get_generator', return_value=generateur):
            return self.client.post(reverse('chat:message-flux'), json.dumps({'message': QUESTION}),
                                    content_type='application/json')

    def test_leaving_page_stops_the_model_and_frees_the_turn(self):
        g = GenerateurLent()
        reponse = self._envoyer(g)
        morceaux = iter(reponse.streaming_content)
        for bloc in morceaux:
            if b'"texte"' in bloc:
                break
        reponse.close()  # what the server does when the page has left
        g.suite.set()
        self.assertTrue(g.ferme.wait(3), 'the model was not stopped')
        suivant = self.file.entrer()
        self.assertTrue(self.file.essayer_demarrer(suivant, 3), 'the turn was not given back')
        self.assertEqual(Message.objects.count(), 0)

    def test_leaving_while_waiting_in_line_frees_the_place(self):
        occupant = self.file.entrer()
        self.assertTrue(self.file.essayer_demarrer(occupant, 0))
        reponse = self._envoyer(GenerateurLent())
        morceaux = iter(reponse.streaming_content)
        for bloc in morceaux:
            if b'"attente"' in bloc:
                break
        reponse.close()
        self.file.sortir(occupant)
        suivant = self.file.entrer()
        self.assertTrue(self.file.essayer_demarrer(suivant, 1))

    def test_signs_of_life_while_the_model_reads(self):
        g = GenerateurLent(lecture=0.35)
        g.suite.set()
        texte = b''.join(self._envoyer(g).streaming_content).decode('utf-8')
        avant_texte = texte.split('"texte"')[0]
        self.assertIn(':\n\n', avant_texte)
        self.assertEqual(_evenements(SimpleNamespace(streaming_content=[texte.encode()]))[-1]['type'], 'fin')
