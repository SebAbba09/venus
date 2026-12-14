"""Database task queue (no broker, no extra dependency).

A ``Tache`` is created in the same transaction as the data it processes: if
that transaction rolls back, the task disappears with it.  Workers
(``manage.py lancer_worker``) claim pending tasks one at a time.
"""
from django.db import models
from django.utils import timezone


class Tache(models.Model):
    class Etat(models.TextChoices):
        EN_ATTENTE = 'en_attente', 'En attente'
        EN_COURS = 'en_cours', 'En cours'
        TERMINEE = 'terminee', 'Terminée'
        ECHEC = 'echec', 'Échec'

    type_tache = models.CharField('type de tâche', max_length=64)
    parametres = models.JSONField('paramètres', default=dict, blank=True)
    etat = models.CharField(
        'état', max_length=16, choices=Etat.choices, default=Etat.EN_ATTENTE,
    )
    tentatives = models.PositiveSmallIntegerField(default=0)
    max_tentatives = models.PositiveSmallIntegerField('tentatives maximales', default=3)
    erreur = models.TextField('dernière erreur', blank=True, default='')
    executer_apres = models.DateTimeField('exécuter après', default=timezone.now)
    verrouille_par = models.CharField('worker', max_length=128, blank=True, default='')
    verrouille_le = models.DateTimeField('réservée le', null=True, blank=True)
    cree_le = models.DateTimeField('créée le', auto_now_add=True)
    termine_le = models.DateTimeField('terminée le', null=True, blank=True)

    class Meta:
        verbose_name = 'tâche'
        ordering = ['cree_le', 'pk']
        indexes = [
            models.Index(fields=['etat', 'executer_apres'], name='tache_file_idx'),
        ]

    def __str__(self):
        return f'{self.type_tache} #{self.pk} ({self.get_etat_display()})'
