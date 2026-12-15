from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    """Minimal account model for the Venus M2 baseline."""

    pass


class VerrouillageConnexion(models.Model):
    """Failed password attempts per login name (users.securite).

    Keyed by the typed login name, whether an account exists or not, so that
    the lock never tells an attacker which accounts exist.
    """

    identifiant = models.CharField(max_length=150, unique=True)
    echecs = models.PositiveIntegerField(default=0)
    dernier_echec = models.DateTimeField(null=True, blank=True)
    verrouille_jusqua = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'verrouillage de connexion'
        verbose_name_plural = 'verrouillages de connexion'

    def __str__(self):
        return f'{self.identifiant} ({self.echecs} échec(s))'
