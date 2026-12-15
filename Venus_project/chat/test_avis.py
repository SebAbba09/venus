"""« Utile / pas utile » on the assistant's answers (15/12/2026)."""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from chat.models import AvisReponse, Conversation, Message
from chat.test_views import _answered_outcome

User = get_user_model()


class AvisReponseTests(TestCase):
    def setUp(self):
        self.auteur = User.objects.create_user(username='avis_auteur', password='p')
        self.autre = User.objects.create_user(username='avis_autre', password='p')
        conversation = Conversation.objects.create(user=self.auteur)
        self.question = Message.objects.create(
            conversation=conversation, role=Message.Role.USER, content='Retard toléré ?')
        self.reponse = Message.objects.create(
            conversation=conversation, role=Message.Role.ASSISTANT, content='30 minutes.')

    def _avis(self, message, valeur, utilisateur=None):
        self.client.force_login(utilisateur or self.auteur)
        return self.client.post(
            reverse('chat:avis', args=[message.pk]),
            data=json.dumps({'utile': valeur}), content_type='application/json',
        )

    def test_author_records_then_changes_their_opinion(self):
        reponse = self._avis(self.reponse, True)
        self.assertEqual(reponse.status_code, 200)
        self.assertEqual(reponse.json(), {'avis': 'utile'})
        self.assertTrue(AvisReponse.objects.get(message=self.reponse).utile)
        self.assertEqual(self._avis(self.reponse, False).json(), {'avis': 'pas_utile'})
        self.assertEqual(AvisReponse.objects.count(), 1)
        self.assertFalse(AvisReponse.objects.get().utile)

    def test_only_the_author_of_the_conversation_can_give_an_opinion(self):
        self.assertEqual(self._avis(self.reponse, True, utilisateur=self.autre).status_code, 404)
        self.assertFalse(AvisReponse.objects.exists())

    def test_questions_cannot_be_rated(self):
        self.assertEqual(self._avis(self.question, True).status_code, 404)

    def test_value_must_be_a_boolean(self):
        for valeur in ('oui', 1, None):
            with self.subTest(valeur=valeur):
                self.assertEqual(self._avis(self.reponse, valeur).status_code, 400)
        self.assertFalse(AvisReponse.objects.exists())

    def test_anonymous_and_get_are_refused(self):
        reponse = self.client.post(reverse('chat:avis', args=[self.reponse.pk]),
                                   data='{"utile": true}', content_type='application/json')
        self.assertNotEqual(reponse.status_code, 200)
        self.client.force_login(self.auteur)
        self.assertEqual(self.client.get(reverse('chat:avis', args=[self.reponse.pk])).status_code, 405)

    @patch('chat.views.answer_with_retrieval', return_value=_answered_outcome())
    def test_answer_payload_gives_the_assistant_message_id(self, _):
        self.client.force_login(self.auteur)
        reponse = self.client.post(reverse('chat:message'), data=json.dumps({'message': 'Bonjour'}),
                                   content_type='application/json')
        self.assertEqual(reponse.status_code, 200)
        donnees = reponse.json()
        message = Message.objects.get(pk=donnees['message_id'])
        self.assertEqual(message.role, Message.Role.ASSISTANT)
        self.assertEqual(message.conversation_id, donnees['conversation_id'])
