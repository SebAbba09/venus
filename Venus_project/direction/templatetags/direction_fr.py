"""French date and amount display, independent of LANGUAGE_CODE (en-us).

Same wording as the text given to the assistant (direction.services), so that
the page and the assistant's answer say exactly the same thing.
"""
from django import template

from ..services import _date, _date_heure

register = template.Library()


@register.filter
def date_fr(value):
    return _date(value) if value else ''


@register.filter
def date_heure_fr(value):
    return _date_heure(value) if value else ''


@register.filter
def fcfa(value):
    if value in (None, ''):
        return ''
    return f'{int(value):,}'.replace(',', ' ') + ' FCFA'


_MOIS_COURTS = ('janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin',
                'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.')


@register.filter
def mois_court(value):
    """Short French month, for the date tiles of events: « déc. »."""
    if not value:
        return ''
    if hasattr(value, 'tzinfo') and value.tzinfo is not None:
        from django.utils import timezone
        value = timezone.localtime(value)
    return _MOIS_COURTS[value.month - 1]


@register.filter
def jour(value):
    """Day of the month for the date tiles (local time for datetimes)."""
    if not value:
        return ''
    if hasattr(value, 'tzinfo') and value.tzinfo is not None:
        from django.utils import timezone
        value = timezone.localtime(value)
    return value.day
