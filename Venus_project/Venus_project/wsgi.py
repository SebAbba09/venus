import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'Venus_project.settings')

application = get_wsgi_application()

# Optional: load the embedding model in the background at start-up
# (M2_PRECHARGER_EMBEDDINGS=1) so that the first question does not wait.
from knowledge.prechargement import demarrer_prechargement  # noqa: E402
from taches.integre import demarrer_worker_integre  # noqa: E402

demarrer_prechargement()
# Optional: process the task queue in this process (M2_WORKER_INTEGRE=1),
# sharing the embedding model already loaded for the questions.
demarrer_worker_integre()
