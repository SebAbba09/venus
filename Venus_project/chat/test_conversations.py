"""Several conversations per user: list, reopen, search, delete (15/12/2026).

Only messages created after the R1 cutoff (M2_CHAT_HISTORY_NOT_BEFORE) are
ever shown again or searched, like the context given to the generator.
"""
import json
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from chat.models import Conversation, Message
from chat.test_views import _answered_outcome
from users.models import User


def _conversation(user, *echanges):
    conversation = Conversation.objects.create(user=user, titre=echanges[0][:80] if echanges else '')
    for numero, texte in enumerate(echanges):
        Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER if numero % 2 == 0 else Message.Role.ASSISTANT,
            content=texte,
        )
    return conversation


class ConversationsTests(TestCase):
    def setUp(self):
        self.awa = User.objects.create_user(username='awa', password='p')
        self.moussa = User.objects.create_user(username='moussa', password='p')
        self.client.force_login(self.awa)

    def test_new_conversation_gets_its_title_and_stores_sources(self):
        with patch('chat.views.answer_with_retrieval', return_value=_answered_outcome()):
            reponse = self.client.post(reverse('chat:message'), data=json.dumps(
                {'message': 'Quelle est la tolérance de retard pour un cours de 3 heures ?'}),
                content_type='application/json')
        donnees = reponse.json()
        conversation = Conversation.objects.get(pk=donnees['conversation_id'])
        self.assertEqual(conversation.titre, 'Quelle est la tolérance de retard pour un cours de 3 heures ?')
        reponse_venus = Message.objects.get(pk=donnees['message_id'])
        self.assertEqual(reponse_venus.sources[0]['title'], 'Doc')

    def test_reopened_conversation_shows_its_messages(self):
        conversation = _conversation(self.awa, 'Délai pour une absence ?', '7 jours calendaires.')
        reponse = self.client.get(reverse('chat:conversation-ouvrir', args=[conversation.pk]))
        self.assertContains(reponse, 'Délai pour une absence ?')
        self.assertContains(reponse, '7 jours calendaires.')
        self.assertContains(reponse, f'data-conversation-id="{conversation.pk}"')

    def test_reopened_answer_keeps_its_sources(self):
        conversation = _conversation(self.awa, 'Retard ?')
        Message.objects.create(conversation=conversation, role=Message.Role.ASSISTANT, content='30 minutes.',
                               sources=[{'document_id': 1, 'chunk_id': 9, 'title': 'Règlement intérieur', 'score': 0.8}])
        reponse = self.client.get(reverse('chat:conversation-ouvrir', args=[conversation.pk]))
        self.assertContains(reponse, 'Règlement intérieur')

    def test_conversation_of_someone_else_is_not_found(self):
        autre = _conversation(self.moussa, 'Question privée de Moussa')
        self.assertEqual(self.client.get(reverse('chat:conversation-ouvrir', args=[autre.pk])).status_code, 404)

    def test_messages_before_the_r1_cutoff_are_never_shown_again(self):
        conversation = _conversation(self.awa, 'Question récente')
        ancien = Message.objects.create(conversation=conversation, role=Message.Role.ASSISTANT, content='Ancienne réponse')
        Message.objects.filter(pk=ancien.pk).update(
            created_at=settings.M2_CHAT_HISTORY_NOT_BEFORE - timedelta(days=1))
        reponse = self.client.get(reverse('chat:conversation-ouvrir', args=[conversation.pk]))
        self.assertNotContains(reponse, 'Ancienne réponse')

    def test_sidebar_lists_recent_conversations_of_the_user_only(self):
        _conversation(self.awa, 'Frais de rattrapage ?')
        _conversation(self.moussa, 'Question de Moussa')
        reponse = self.client.get(reverse('chat:conversation'))
        self.assertContains(reponse, 'Frais de rattrapage ?')
        self.assertNotContains(reponse, 'Question de Moussa')

    def test_continuing_a_conversation_moves_it_to_the_top(self):
        ancienne = _conversation(self.awa, 'Première question')
        Conversation.objects.filter(pk=ancienne.pk).update(updated_at=timezone.now() - timedelta(days=2))
        _conversation(self.awa, 'Deuxième question')
        with patch('chat.views.answer_with_retrieval', return_value=_answered_outcome()):
            self.client.post(reverse('chat:message'), data=json.dumps(
                {'message': 'Suite', 'conversation_id': ancienne.pk}), content_type='application/json')
        self.assertEqual(Conversation.objects.filter(user=self.awa).order_by('-updated_at').first(), ancienne)


class RechercheConversationsTests(TestCase):
    def setUp(self):
        self.awa = User.objects.create_user(username='awa', password='p')
        self.moussa = User.objects.create_user(username='moussa', password='p')
        self.client.force_login(self.awa)
        self.retard = _conversation(self.awa, 'Tolérance de retard ?', 'Un retard de 30 minutes est toléré.')
        _conversation(self.awa, 'Frais de rattrapage ?', '10 000 FCFA par matière.')
        _conversation(self.moussa, 'Retard au stage ?', 'Prévenir le tuteur.')

    def test_search_finds_own_conversations_by_keyword(self):
        reponse = self.client.get(reverse('chat:recherche'), {'q': 'retard'})
        # The side list shows every recent conversation: check the results only.
        titres = [r['conversation'].titre for r in reponse.context['resultats']]
        self.assertEqual(titres, ['Tolérance de retard ?'])
        self.assertNotContains(reponse, 'Retard au stage ?')
        self.assertContains(reponse, reverse('chat:conversation-ouvrir', args=[self.retard.pk]))

    def test_search_looks_into_answers_too(self):
        reponse = self.client.get(reverse('chat:recherche'), {'q': 'FCFA'})
        titres = [r['conversation'].titre for r in reponse.context['resultats']]
        self.assertEqual(titres, ['Frais de rattrapage ?'])

    def test_empty_search_lists_recent_conversations(self):
        reponse = self.client.get(reverse('chat:recherche'))
        self.assertContains(reponse, 'Tolérance de retard ?')
        self.assertContains(reponse, 'Frais de rattrapage ?')


class SuppressionConversationTests(TestCase):
    def setUp(self):
        self.awa = User.objects.create_user(username='awa', password='p')
        self.moussa = User.objects.create_user(username='moussa', password='p')

    def test_owner_deletes_a_conversation(self):
        conversation = _conversation(self.awa, 'À supprimer')
        self.client.force_login(self.awa)
        reponse = self.client.post(reverse('chat:conversation-supprimer', args=[conversation.pk]))
        self.assertRedirects(reponse, reverse('chat:conversation'), fetch_redirect_response=False)
        self.assertFalse(Conversation.objects.filter(pk=conversation.pk).exists())

    def test_others_cannot_delete_and_get_is_refused(self):
        conversation = _conversation(self.moussa, 'Pas à toi')
        self.client.force_login(self.awa)
        self.assertEqual(self.client.post(reverse('chat:conversation-supprimer', args=[conversation.pk])).status_code, 404)
        self.client.force_login(self.moussa)
        self.assertEqual(self.client.get(reverse('chat:conversation-supprimer', args=[conversation.pk])).status_code, 405)
        self.assertTrue(Conversation.objects.filter(pk=conversation.pk).exists())
