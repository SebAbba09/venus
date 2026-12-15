from django.conf import settings
from django.db import models


class Conversation(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="conversations",
    )
    # First question, shortened: name of the conversation in the side list.
    titre = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class Message(models.Model):
    class Role(models.TextChoices):
        USER = "user", "User"
        ASSISTANT = "assistant", "Assistant"

    conversation = models.ForeignKey(
        Conversation,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    role = models.CharField(max_length=16, choices=Role.choices)
    content = models.TextField()
    # Sources of an answer, shown again when the conversation is reopened.
    sources = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class AvisReponse(models.Model):
    """« Utile / pas utile » given by a user on one of the assistant's answers.

    One opinion per answer (the conversation has a single user); changing it
    updates the row.  Read in the admin to follow the quality of the answers.
    """

    message = models.OneToOneField(Message, on_delete=models.CASCADE, related_name='avis')
    utile = models.BooleanField()
    cree_le = models.DateTimeField(auto_now_add=True)
    modifie_le = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'avis sur une réponse'
        verbose_name_plural = 'avis sur les réponses'

    def __str__(self):
        return f"{'Utile' if self.utile else 'Pas utile'} — message {self.message_id}"
