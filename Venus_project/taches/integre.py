"""Worker running inside the web server process (opt-in).

With ``M2_WORKER_INTEGRE=1`` the WSGI entry point (Venus_project/wsgi.py)
starts a background thread that processes the task queue.  The tasks then
use the embedding model already loaded by the web server (one copy in
memory, about 2.8 GB for Qwen3, instead of one per process).  The separate
command ``manage.py lancer_worker`` remains available for a dedicated
worker process; both can run together, a task is never run twice
(taches.services reserves each task with a conditional update).
"""
import logging
import os
import socket
import threading

from django.conf import settings
from django.db import close_old_connections

from . import services


logger = logging.getLogger(__name__)


def boucle(arret, intervalle=2.0, worker='integre'):
    """Process tasks until *arret* (threading.Event) is set."""
    while not arret.is_set():
        travail = False
        try:
            close_old_connections()
            services.reprendre_taches_bloquees()
            travail = services.executer_prochaine_tache(worker=worker) is not None
        except Exception:  # keep the thread alive (database restarting...)
            logger.exception('Erreur du worker intégré ; nouvel essai dans %s s.', intervalle)
        finally:
            close_old_connections()
        if not travail:
            arret.wait(intervalle)


def demarrer_worker_integre():
    """Start the worker thread when enabled; return (thread, stop event) or None."""
    if not getattr(settings, 'M2_WORKER_INTEGRE', False):
        return None
    arret = threading.Event()
    worker = f'{socket.gethostname()}:{os.getpid()}:integre'
    thread = threading.Thread(
        target=boucle, args=(arret,), kwargs={'worker': worker},
        name='worker-integre', daemon=True,
    )
    thread.start()
    logger.info('Worker intégré démarré (%s).', worker)
    return thread, arret
