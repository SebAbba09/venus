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
        # The worker closes stale connections between tasks; inside a test
        # transaction that would close the test connection (PostgreSQL).
        patcher = mock.patch('taches.management.commands.lancer_worker.close_old_connections')
        patcher.start()
        self.addCleanup(patcher.stop)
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

    def test_idle_worker_releases_resources_once(self):
        liberations = []
        anciennes = list(services._LIBERATIONS)
        services._LIBERATIONS.clear()
        self.addCleanup(lambda: (services._LIBERATIONS.clear(),
                                 services._LIBERATIONS.extend(anciennes)))
        services.enregistrer_liberation(lambda: liberations.append(1))
        self._enregistrer(lambda parametres: self.appels.append(parametres))
        services.enfiler('essai', {'n': 1})
        sortie = StringIO()
        call_command('lancer_worker', '--une-fois', '--liberer-apres', '0', stdout=sortie)
        self.assertEqual(self.appels, [{'n': 1}])
        self.assertEqual(liberations, [1])
        self.assertIn('Ressources libérées', sortie.getvalue())

    def test_worker_without_work_does_not_release(self):
        liberations = []
        anciennes = list(services._LIBERATIONS)
        services._LIBERATIONS.clear()
        self.addCleanup(lambda: (services._LIBERATIONS.clear(),
                                 services._LIBERATIONS.extend(anciennes)))
        services.enregistrer_liberation(lambda: liberations.append(1))
        call_command('lancer_worker', '--une-fois', '--liberer-apres', '0', stdout=StringIO())
        self.assertEqual(liberations, [])

    def test_knowledge_registers_embedding_release(self):
        from knowledge.embeddings import reset_embedding_provider_cache
        self.assertIn(reset_embedding_provider_cache, services._LIBERATIONS)

    def test_integrated_worker_disabled_by_default(self):
        from django.test import override_settings
        from taches import integre

        with override_settings(M2_WORKER_INTEGRE=False):
            self.assertIsNone(integre.demarrer_worker_integre())

    def test_integrated_worker_loop_processes_tasks_until_stopped(self):
        import threading
        from taches import integre

        arret = threading.Event()

        def traiter(parametres):
            self.appels.append(parametres)
            arret.set()  # stop the loop after the first task

        self._enregistrer(traiter)
        services.enfiler('essai', {'n': 1})
        with mock.patch('taches.integre.close_old_connections'):
            integre.boucle(arret, intervalle=0.01, worker='test')
        self.assertEqual(self.appels, [{'n': 1}])
        self.assertEqual(Tache.objects.get().etat, Tache.Etat.TERMINEE)

    def test_integrated_worker_survives_unexpected_errors(self):
        import threading
        from taches import integre

        arret = threading.Event()
        appels = []

        def executer(worker):
            appels.append(worker)
            if len(appels) == 1:
                raise RuntimeError('base indisponible')
            arret.set()

        with mock.patch('taches.integre.close_old_connections'), \
                mock.patch('taches.integre.services.executer_prochaine_tache', side_effect=executer), \
                mock.patch('taches.integre.services.reprendre_taches_bloquees', return_value=0):
            with self.assertLogs('taches.integre', level='ERROR'):
                integre.boucle(arret, intervalle=0.01, worker='test')
        self.assertEqual(len(appels), 2)

    def test_worker_command_once_processes_available_tasks(self):
        self._enregistrer(lambda parametres: self.appels.append(parametres))
        services.enfiler('essai', {'n': 1})
        services.enfiler('essai', {'n': 2})
        sortie = StringIO()
        call_command('lancer_worker', '--une-fois', stdout=sortie)
        self.assertEqual(self.appels, [{'n': 1}, {'n': 2}])
        self.assertEqual(Tache.objects.filter(etat=Tache.Etat.TERMINEE).count(), 2)
        self.assertIn('2 tâche(s) traitée(s)', sortie.getvalue())
