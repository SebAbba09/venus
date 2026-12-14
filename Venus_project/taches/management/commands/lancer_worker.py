"""Run the database task queue.

    python manage.py lancer_worker              # runs until Ctrl+C
    python manage.py lancer_worker --une-fois   # processes what is available, then stops
"""
import os
import socket
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from taches import services


class Command(BaseCommand):
    help = 'Traite les tâches en attente (ingestion et indexation des documents).'

    def add_arguments(self, parser):
        parser.add_argument('--une-fois', action='store_true',
                            help='Traite les tâches disponibles puis s’arrête.')
        parser.add_argument('--intervalle', type=float, default=2.0,
                            help='Secondes d’attente quand la file est vide (défaut : 2).')
        parser.add_argument('--liberer-apres', type=float, default=300.0,
                            help='Secondes d’inactivité avant de libérer la mémoire des modèles '
                                 '(défaut : 300).')

    def handle(self, *args, **options):
        worker = f'{socket.gethostname()}:{os.getpid()}'
        traitees = 0
        # Release the models (several hundred MB to GB) once the queue has
        # been empty for a while; they are reloaded at the next task.
        a_liberer = False
        derniere_activite = time.monotonic()
        self.stdout.write(f'Worker {worker} démarré.')
        try:
            while True:
                close_old_connections()
                reprises = services.reprendre_taches_bloquees()
                if reprises:
                    self.stdout.write(f'{reprises} tâche(s) bloquée(s) remise(s) en file.')
                tache = services.executer_prochaine_tache(worker=worker)
                if tache is not None:
                    traitees += 1
                    a_liberer = True
                    derniere_activite = time.monotonic()
                    self.stdout.write(
                        f'Tâche {tache.pk} ({tache.type_tache}) : {tache.get_etat_display()}.'
                    )
                    continue
                if a_liberer and time.monotonic() - derniere_activite >= options['liberer_apres']:
                    services.liberer_ressources()
                    a_liberer = False
                    self.stdout.write('Ressources libérées (file vide).')
                if options['une_fois']:
                    break
                time.sleep(options['intervalle'])
        except KeyboardInterrupt:
            self.stdout.write('Arrêt demandé.')
        self.stdout.write(f'{traitees} tâche(s) traitée(s).')
