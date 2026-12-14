from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from . import services
from .models import Tache


class FileDeTachesTests(TestCase):
    def setUp(self):
        self.appels = []
        self.echecs = []
        self._registre = dict(services._REGISTRE)
        services._REGISTRE.clear()

    def tearDown(self):
        services._REGISTRE.clear()
        services._REGISTRE.update(self._registre)

    def _enregistrer(self, fonction):
        services.enregistrer(
            'essai', fonction,
            en_echec=lambda parametres, message: self.echecs.append((parametres, message)),
        )

    def test_task_runs_and_is_marked_done(self):
        self._enregistrer(lambda parametres: self.appels.append(parametres))
        tache = services.enfiler('essai', {'x': 1})
        self.assertEqual(tache.etat, Tache.Etat.EN_ATTENTE)
        traitee = services.executer_prochaine_tache(worker='w1')
        self.assertEqual(traitee.pk, tache.pk)
        tache.refresh_from_db()
        self.assertEqual(tache.etat, Tache.Etat.TERMINEE)
        self.assertEqual(tache.tentatives, 1)
        self.assertIsNotNone(tache.termine_le)
        self.assertEqual(self.appels, [{'x': 1}])

    def test_no_task_returns_none(self):
        self.assertIsNone(services.executer_prochaine_tache())

    def test_unknown_type_is_refused(self):
        with self.assertRaises(ValueError):
            services.enfiler('inconnu', {})

    def test_transient_error_is_retried_after_delay(self):
        def echoue(parametres):
            raise RuntimeError('panne passagère')
        self._enregistrer(echoue)
        tache = services.enfiler('essai', {})
        avant = timezone.now()
        services.executer_prochaine_tache()
        tache.refresh_from_db()
        self.assertEqual(tache.etat, Tache.Etat.EN_ATTENTE)
        self.assertEqual(tache.tentatives, 1)
        self.assertIn('panne passagère', tache.erreur)
        self.assertGreaterEqual(tache.executer_apres, avant + timedelta(seconds=29))
        self.assertEqual(self.echecs, [])

    def test_delayed_task_is_not_taken_early(self):
        self._enregistrer(lambda parametres: self.appels.append(parametres))
        tache = services.enfiler('essai', {})
        Tache.objects.filter(pk=tache.pk).update(
            executer_apres=timezone.now() + timedelta(minutes=5)
        )
        self.assertIsNone(services.executer_prochaine_tache())
        self.assertEqual(self.appels, [])

    def test_third_failure_is_final_and_calls_failure_hook(self):
        def echoue(parametres):
            raise RuntimeError('toujours en panne')
        self._enregistrer(echoue)
        tache = services.enfiler('essai', {'version_id': 7})
        for _ in range(3):
            Tache.objects.filter(pk=tache.pk).update(executer_apres=timezone.now())
            services.executer_prochaine_tache()
        tache.refresh_from_db()
        self.assertEqual(tache.etat, Tache.Etat.ECHEC)
        self.assertEqual(tache.tentatives, 3)
        self.assertEqual(len(self.echecs), 1)
        self.assertEqual(self.echecs[0][0], {'version_id': 7})
        self.assertIn('toujours en panne', self.echecs[0][1])

    def test_definitive_error_fails_at_once(self):
        def echoue(parametres):
            raise services.ErreurDefinitive('fichier illisible')
        self._enregistrer(echoue)
        tache = services.enfiler('essai', {})
        services.executer_prochaine_tache()
        tache.refresh_from_db()
        self.assertEqual(tache.etat, Tache.Etat.ECHEC)
        self.assertEqual(tache.tentatives, 1)
        self.assertEqual(len(self.echecs), 1)
        self.assertIn('fichier illisible', self.echecs[0][1])

    def test_task_already_claimed_is_not_run_twice(self):
        self._enregistrer(lambda parametres: self.appels.append(parametres))
        tache = services.enfiler('essai', {})
        original_update = services._reserver

        def reservation_concurrente(candidat, worker):
            # Another worker claims the task between selection and update.
            Tache.objects.filter(pk=candidat.pk).update(etat=Tache.Etat.EN_COURS)
            return original_update(candidat, worker)

        with mock.patch.object(services, '_reserver', side_effect=reservation_concurrente):
            self.assertIsNone(services.executer_prochaine_tache())
        self.assertEqual(self.appels, [])
        tache.refresh_from_db()
        self.assertEqual(tache.tentatives, 0)

    def test_stuck_task_is_requeued(self):
        self._enregistrer(lambda parametres: None)
        tache = services.enfiler('essai', {})
        Tache.objects.filter(pk=tache.pk).update(
            etat=Tache.Etat.EN_COURS,
            verrouille_le=timezone.now() - timedelta(minutes=31),
            verrouille_par='worker-mort',
        )
        self.assertEqual(services.reprendre_taches_bloquees(), 1)
        tache.refresh_from_db()
        self.assertEqual(tache.etat, Tache.Etat.EN_ATTENTE)
        self.assertEqual(tache.verrouille_par, '')

    def test_recent_running_task_is_not_requeued(self):
        self._enregistrer(lambda parametres: None)
        tache = services.enfiler('essai', {})
        Tache.objects.filter(pk=tache.pk).update(
            etat=Tache.Etat.EN_COURS, verrouille_le=timezone.now(),
        )
        self.assertEqual(services.reprendre_taches_bloquees(), 0)

    def test_worker_command_once_processes_available_tasks(self):
        self._enregistrer(lambda parametres: self.appels.append(parametres))
        services.enfiler('essai', {'n': 1})
        services.enfiler('essai', {'n': 2})
        sortie = StringIO()
        call_command('lancer_worker', '--une-fois', stdout=sortie)
        self.assertEqual(self.appels, [{'n': 1}, {'n': 2}])
        self.assertEqual(Tache.objects.filter(etat=Tache.Etat.TERMINEE).count(), 2)
        self.assertIn('2 tâche(s) traitée(s)', sortie.getvalue())
