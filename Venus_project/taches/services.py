"""Enqueue, claim and run tasks of the database queue.

Error policy:
- ``ErreurDefinitive``: the task fails at once (retrying cannot help);
- any other exception: new attempt after a delay (30 s, then 120 s), up to
  ``max_tentatives``; the last failure is final.
On a final failure the ``en_echec`` hook registered for the task type is
called with the parameters and the error message.
"""
import gc
import logging
import traceback
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable

from django.db import connection, transaction
from django.utils import timezone

from .models import Tache


logger = logging.getLogger(__name__)

DELAIS_REPRISE = (timedelta(seconds=30), timedelta(seconds=120))
DELAI_BLOCAGE = timedelta(minutes=30)
LONGUEUR_ERREUR = 4000


class ErreurDefinitive(Exception):
    """The task cannot succeed by being retried."""


@dataclass(frozen=True)
class _Gestionnaire:
    fonction: Callable[[dict], None]
    en_echec: Callable[[dict, str], None] | None


_REGISTRE: dict[str, _Gestionnaire] = {}
# Functions that free memory held between tasks (e.g. a loaded model); the
# worker calls them once it has been idle for a while.
_LIBERATIONS: list[Callable[[], None]] = []


def enregistrer(type_tache, fonction, en_echec=None):
    """Declare the function that runs tasks of *type_tache*."""
    _REGISTRE[type_tache] = _Gestionnaire(fonction, en_echec)


def enregistrer_liberation(fonction):
    """Declare a function that frees memory when the worker is idle."""
    if fonction not in _LIBERATIONS:
        _LIBERATIONS.append(fonction)


def liberer_ressources():
    """Call every release function; return how many ran without error."""
    reussies = 0
    for fonction in list(_LIBERATIONS):
        try:
            fonction()
            reussies += 1
        except Exception:
            logger.exception('Échec de la libération de ressources %r', fonction)
    gc.collect()
    return reussies


def enfiler(type_tache, parametres):
    """Create a pending task; call it inside the caller's transaction."""
    if type_tache not in _REGISTRE:
        raise ValueError(f'Type de tâche inconnu : {type_tache!r}.')
    return Tache.objects.create(type_tache=type_tache, parametres=dict(parametres))


def _candidat():
    disponibles = Tache.objects.filter(
        etat=Tache.Etat.EN_ATTENTE, executer_apres__lte=timezone.now(),
    ).order_by('executer_apres', 'pk')
    if connection.features.has_select_for_update_skip_locked:
        with transaction.atomic():
            return disponibles.select_for_update(skip_locked=True).first()
    return disponibles.first()


def _reserver(candidat, worker):
    """Claim *candidat*; return False when another worker got it first."""
    return Tache.objects.filter(pk=candidat.pk, etat=Tache.Etat.EN_ATTENTE).update(
        etat=Tache.Etat.EN_COURS,
        verrouille_par=worker[:128],
        verrouille_le=timezone.now(),
        tentatives=candidat.tentatives + 1,
    ) == 1


def _message(exc):
    texte = f'{type(exc).__name__}: {exc}'
    return texte[:LONGUEUR_ERREUR]


def _echec_final(tache, gestionnaire, message):
    Tache.objects.filter(pk=tache.pk).update(
        etat=Tache.Etat.ECHEC, erreur=message, termine_le=timezone.now(),
        verrouille_par='',
    )
    if gestionnaire is not None and gestionnaire.en_echec is not None:
        try:
            gestionnaire.en_echec(tache.parametres, message)
        except Exception:  # the hook must never lose the task state
            logger.exception('Échec du gestionnaire en_echec de la tâche %s', tache.pk)


def executer_prochaine_tache(worker='local'):
    """Run the next available task; return it, or None if there is none."""
    candidat = _candidat()
    if candidat is None or not _reserver(candidat, worker):
        return None
    tache = Tache.objects.get(pk=candidat.pk)
    gestionnaire = _REGISTRE.get(tache.type_tache)
    if gestionnaire is None:
        _echec_final(tache, None, f'Type de tâche non enregistré : {tache.type_tache!r}.')
        return tache

    try:
        gestionnaire.fonction(tache.parametres)
    except ErreurDefinitive as exc:
        logger.warning('Tâche %s en échec définitif : %s', tache.pk, exc)
        _echec_final(tache, gestionnaire, _message(exc))
    except Exception as exc:
        message = _message(exc)
        logger.warning('Tâche %s en erreur (tentative %s) :\n%s',
                       tache.pk, tache.tentatives, traceback.format_exc())
        if tache.tentatives >= tache.max_tentatives:
            _echec_final(tache, gestionnaire, message)
        else:
            delai = DELAIS_REPRISE[min(tache.tentatives, len(DELAIS_REPRISE)) - 1]
            Tache.objects.filter(pk=tache.pk).update(
                etat=Tache.Etat.EN_ATTENTE, erreur=message,
                executer_apres=timezone.now() + delai, verrouille_par='',
            )
    else:
        Tache.objects.filter(pk=tache.pk).update(
            etat=Tache.Etat.TERMINEE, erreur='', termine_le=timezone.now(),
            verrouille_par='',
        )
    tache.refresh_from_db()
    return tache


def reprendre_taches_bloquees(delai=DELAI_BLOCAGE):
    """Put back in the queue the tasks of a worker that stopped mid-task."""
    return Tache.objects.filter(
        etat=Tache.Etat.EN_COURS, verrouille_le__lt=timezone.now() - delai,
    ).update(
        etat=Tache.Etat.EN_ATTENTE, verrouille_par='', verrouille_le=None,
        executer_apres=timezone.now(),
    )
