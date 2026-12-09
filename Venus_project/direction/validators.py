"""Refuse personal contact data in the records published to the assistant.

The ESTM corpus may be indexed only if it identifies nobody (INDEX.txt of the
corpus).  Decisions and events are therefore general announcements: an e-mail
address or a Senegalese phone number in a field is refused.  Names cannot be
detected reliably and remain the publisher's responsibility (help texts).
"""
import re

from django.core.exceptions import ValidationError

_EMAIL = re.compile(r'[\w.%+-]+@[\w-]+(?:\.[\w-]+)+')
# Senegalese numbers: optional +221 / 00221, then 7x (mobile) or 33 (fixed),
# followed by 7 digits that may be separated by spaces, dots or dashes.
_PHONE_SN = re.compile(
    r'(?<!\d)(?:(?:\+|00)221[\s.-]?)?(?:7[05678]|33)(?:[\s.-]?\d){7}(?!\d)'
)


def refuser_coordonnees_personnelles(value):
    if not value:
        return
    if _EMAIL.search(value):
        raise ValidationError(
            'Aucune adresse électronique : la fiche est diffusée par '
            'l’assistant et ne doit identifier personne.',
            code='email',
        )
    if _PHONE_SN.search(value):
        raise ValidationError(
            'Aucun numéro de téléphone : indiquez plutôt le service à '
            'contacter.',
            code='phone',
        )
