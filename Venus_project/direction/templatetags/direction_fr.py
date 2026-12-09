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
