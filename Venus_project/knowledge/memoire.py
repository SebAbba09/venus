"""Memory available for loading a model (no extra dependency).

On Windows the limit that matters is the commit charge (RAM + page file):
when it is exhausted, allocations fail in every process, PostgreSQL
included.  ``memoire_disponible_mo`` reports the commit memory still
available on Windows and ``MemAvailable`` on Linux; None when unknown.
"""
import ctypes
import sys

from django.conf import settings

from .qwen_embeddings import EmbeddingModelUnavailableError


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ('dwLength', ctypes.c_ulong),
        ('dwMemoryLoad', ctypes.c_ulong),
        ('ullTotalPhys', ctypes.c_ulonglong),
        ('ullAvailPhys', ctypes.c_ulonglong),
        ('ullTotalPageFile', ctypes.c_ulonglong),
        ('ullAvailPageFile', ctypes.c_ulonglong),
        ('ullTotalVirtual', ctypes.c_ulonglong),
        ('ullAvailVirtual', ctypes.c_ulonglong),
        ('ullAvailExtendedVirtual', ctypes.c_ulonglong),
    ]


def memoire_disponible_mo():
    """Available memory in MB (commit memory on Windows), or None."""
    try:
        if sys.platform == 'win32':
            statut = _MemoryStatusEx()
            statut.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(statut)):
                return None
            return statut.ullAvailPageFile // (1024 * 1024)
        with open('/proc/meminfo', encoding='ascii') as meminfo:
            for ligne in meminfo:
                if ligne.startswith('MemAvailable:'):
                    return int(ligne.split()[1]) // 1024
    except (OSError, ValueError, AttributeError):
        return None
    return None


def verifier_memoire_pour_chargement(nom_modele):
    """Refuse to load *nom_modele* when less memory than configured is available."""
    minimum = int(getattr(settings, 'M2_MEMOIRE_MIN_CHARGEMENT_MO', 0) or 0)
    if minimum <= 0:
        return
    disponible = memoire_disponible_mo()
    if disponible is not None and disponible < minimum:
        raise EmbeddingModelUnavailableError(
            f'Mémoire insuffisante pour charger {nom_modele} : {disponible} Mo disponibles, '
            f'{minimum} Mo requis (M2_MEMOIRE_MIN_CHARGEMENT_MO). Fermez des applications '
            'puis réessayez.'
        )
