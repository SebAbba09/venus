"""Version of the CSS/JS files, added to their URLs (?v=...) so that every
browser loads a changed file at once instead of an old copy from its cache."""
from pathlib import Path

from django.conf import settings

_DOSSIERS = ('css', 'js')


def _version():
    plus_recent = 0
    for racine in getattr(settings, 'STATICFILES_DIRS', []):
        for dossier in _DOSSIERS:
            for fichier in Path(racine, dossier).glob('*.*'):
                plus_recent = max(plus_recent, int(fichier.stat().st_mtime))
    return str(plus_recent)


def statiques(request):
    # Recomputed per request in development (files change), once in production.
    if settings.DEBUG or not hasattr(statiques, 'version'):
        statiques.version = _version()
    return {'vm_v': statiques.version}
