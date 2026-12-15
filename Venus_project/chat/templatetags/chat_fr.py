"""Short French times for the side list of conversations: « 5 min », « 2 h », « Hier »."""
from django import template
from django.utils import timezone

from direction.templatetags.direction_fr import mois_court

register = template.Library()


@register.filter
def depuis_court(value, maintenant=None):
    if not value:
        return ''
    maintenant = maintenant or timezone.now()
    ecart = (maintenant - value).total_seconds()
    if ecart < 60:
        return 'à l’instant'
    if ecart < 3600:
        return f'{int(ecart // 60)} min'
    local, jour = timezone.localtime(value).date(), timezone.localtime(maintenant).date()
    jours = (jour - local).days
    if jours == 0:
        return f'{int(ecart // 3600)} h'
    if jours == 1:
        return 'Hier'
    if jours < 7:
        return f'{jours} j'
    return f'{local.day} {mois_court(local)}'
