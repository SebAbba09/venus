"""Tests of the Direction des études refocusing (decisions, events, scope)."""
import datetime
import importlib
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from knowledge.access import (
    COMMUNICATION_GROUP,
    DIRECTION_GROUP,
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    TEACHER_GROUP,
    authorized_chunks_for_retrieval,
    can_view_document,
    visible_documents_for_user,
)
from knowledge.admin import DocumentAdmin
from knowledge.models import (
    Category,
    Document,
    DocumentAccessAudit,
    DocumentChunk,
    DocumentVersion,
)
from knowledge.publication import change_document_status
from taches.models import Tache
from taches.services import executer_prochaine_tache
from users.models import User

from . import services
from .models import (
    ArticleReglement,
    DecisionAdministrative,
    EvenementScolaire,
    ReglementImmuableError,
    ReglementInterieur,
)
from .reglement import ReglementError, analyser, charger
from .validators import refuser_coordonnees_personnelles

roles_migration = importlib.import_module('users.migrations.0004_create_direction_roles')
nature_migration = importlib.import_module('knowledge.migrations.0005_document_nature')

_MEDIA = tempfile.mkdtemp(prefix='venus_direction_tests_')
_FICHIER_REGLEMENT = 'Reglement_interieur_projet_du_11-11-2026.docx'


def _user(username, *groups):
    user = User.objects.create_user(username, password='pass-1234')
    for name in groups:
        user.groups.add(Group.objects.get(name=name))
    return user


def _reglement_docx(dossier, dernier_article='Tout étudiant cumulant 3 absences '
                    'non justifiées dans un module est renvoyé au rattrapage.'):
    """A small règlement with the layout of the ESTM .docx (titles, articles, visa)."""
    from docx import Document as DocxDocument

    docx = DocxDocument()
    docx.add_paragraph('RÈGLEMENT INTÉRIEUR')
    docx.add_heading('TITRE I : DISPOSITIONS GÉNÉRALES', level=1)
    docx.add_paragraph('Article 1 : Objet du règlement')
    docx.add_paragraph('Le présent règlement fixe les modalités de fonctionnement de l’école.')
    docx.add_heading('TITRE IV : ORGANISATION DE LA SCOLARITÉ', level=1)
    docx.add_paragraph('Article 2 : Frais pour activités pédagogiques supplémentaires')
    docx.add_paragraph('L’inscription à la session de rattrapage est conditionnée au '
                       'paiement de frais fixés par la Direction des Études.')
    docx.add_paragraph('Article 3 : Assiduité')
    docx.add_paragraph(dernier_article)
    docx.add_paragraph('Visa du Directeur des Études')
    # Same content, same bytes: fixed dates in the document and in the zip, so
    # that generating it twice gives the same SHA-256 (the loader compares it).
    docx.core_properties.created = docx.core_properties.modified = datetime.datetime(2026, 1, 1)
    chemin = Path(dossier) / _FICHIER_REGLEMENT
    docx.save(chemin)
    _figer_dates_zip(chemin)
    return chemin


def _figer_dates_zip(chemin):
    import zipfile
    with zipfile.ZipFile(chemin) as archive:
        entrees = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    with zipfile.ZipFile(chemin, 'w', zipfile.ZIP_DEFLATED) as archive:
        for nom, contenu in entrees:
            archive.writestr(zipfile.ZipInfo(nom, date_time=(2026, 1, 1, 0, 0, 0)), contenu,
                             compress_type=zipfile.ZIP_DEFLATED)


def _traiter_file():
    """Run the task queue with indexing simulated (pgvector is not available here)."""
    with mock.patch('knowledge.traitement.get_embedding_provider'), mock.patch(
        'knowledge.traitement.persist_document_version_embeddings',
        return_value={'total': 1, 'created': 1, 'reused': 0},
    ):
        while executer_prochaine_tache() is not None:
            pass


def _charger_reglement():
    dossier = tempfile.mkdtemp(prefix='venus_reglement_', dir=_MEDIA)
    reglement = charger(_reglement_docx(dossier)).reglement
    _traiter_file()
    return reglement


def _decision(**kwargs):
    values = dict(
        reference='DE-2027-001',
        titre='Frais de la session de rattrapage',
        type_decision=DecisionAdministrative.Type.FRAIS,
        objet='Les frais d’inscription à la session de rattrapage sont fixés '
              'à 15 000 FCFA par unité d’enseignement.',
        date_decision=datetime.date(2027, 1, 10),
    )
    values.update(kwargs)
    return DecisionAdministrative.objects.create(**values)


def _evenement(**kwargs):
    debut = timezone.make_aware(datetime.datetime(2027, 3, 12, 8, 0))
    values = dict(
        titre='Sortie détente au lac Rose',
        type_evenement=EvenementScolaire.Type.SORTIE,
        description='Journée de détente : baignade, jeux et déjeuner partagé.',
        date_debut=debut,
        date_fin=debut + datetime.timedelta(hours=9),
        lieu='Lac Rose',
        organisateur='Amicale des étudiants',
        public_concerne='tous',
        inscription_requise=True,
        date_limite_inscription=debut - datetime.timedelta(days=5),
        participation_financiere=5000,
    )
    values.update(kwargs)
    return EvenementScolaire.objects.create(**values)


def _chunk_text(document):
    version = document.versions.order_by('-version_number').first()
    return '\n'.join(version.chunks.values_list('content', flat=True))


def tearDownModule():
    shutil.rmtree(_MEDIA, ignore_errors=True)


class RoleGroupsTests(TestCase):
    def test_groups_exist_after_migrate(self):
        names = set(Group.objects.values_list('name', flat=True))
        self.assertTrue({DIRECTION_GROUP, COMMUNICATION_GROUP, TEACHER_GROUP} <= names)

    def test_migration_constants_match_access_constants(self):
        self.assertEqual(
            set(roles_migration.ROLE_GROUP_NAMES),
            {DIRECTION_GROUP, COMMUNICATION_GROUP, TEACHER_GROUP},
        )

    def test_rerun_is_idempotent(self):
        roles_migration.create_role_groups(apps, SimpleNamespace(connection=connection))
        self.assertEqual(Group.objects.filter(name=DIRECTION_GROUP).count(), 1)


class ScopeTests(TestCase):
    """Only règlement, decisions and events reach the readers."""

    def setUp(self):
        self.category = Category.objects.create(name='Textes', slug='textes')
        self.student = _user('scope_student', STUDENT_GROUP)
        self.teacher = _user('scope_teacher', TEACHER_GROUP)

    def _document(self, nature, access_level='student'):
        document = Document.objects.create(
            title=f'Doc {nature} {access_level}', category=self.category,
            access_level=access_level, status=Document.Status.ACTIVE, nature=nature,
        )
        version = DocumentVersion.objects.create(
            document=document, version_number=1, original_filename='a.txt',
            file='knowledge/documents/a.txt', checksum='0' * 64,
        )
        DocumentChunk.objects.create(document_version=version, chunk_index=0,
                                     content=f'contenu {nature}')
        return document

    def test_new_documents_default_to_reglement(self):
        document = Document.objects.create(title='Règlement', category=self.category)
        self.assertEqual(document.nature, Document.Nature.REGLEMENT)

    def test_out_of_scope_document_is_never_visible_nor_retrievable(self):
        hors = self._document(Document.Nature.HORS_PERIMETRE)
        reglement = self._document(Document.Nature.REGLEMENT)

        visible = set(visible_documents_for_user(self.student))
        self.assertIn(reglement, visible)
        self.assertNotIn(hors, visible)
        self.assertFalse(can_view_document(self.student, hors))
        chunks = authorized_chunks_for_retrieval(self.student)
        self.assertFalse(chunks.filter(document_version__document=hors).exists())
        self.assertTrue(chunks.filter(document_version__document=reglement).exists())

    def test_teacher_reads_staff_level_and_student_does_not(self):
        staff_doc = self._document(Document.Nature.REGLEMENT, access_level='staff')
        self.assertTrue(can_view_document(self.teacher, staff_doc))
        self.assertFalse(can_view_document(self.student, staff_doc))
        self.assertTrue(
            authorized_chunks_for_retrieval(self.teacher)
            .filter(document_version__document=staff_doc).exists()
        )

    def test_nature_migration_moves_existing_documents_out_of_scope(self):
        document = self._document(Document.Nature.REGLEMENT)
        nature_migration.classer_documents_existants(
            apps, SimpleNamespace(connection=connection)
        )
        document.refresh_from_db()
        self.assertEqual(document.nature, Document.Nature.HORS_PERIMETRE)


@override_settings(MEDIA_ROOT=_MEDIA)
class DecisionPublicationTests(TestCase):
    def setUp(self):
        self.direction = _user('dir_etudes', DIRECTION_GROUP)
        self.communication = _user('dir_com', COMMUNICATION_GROUP)
        self.student = _user('dir_student', STUDENT_GROUP)
        self.teacher = _user('dir_teacher', TEACHER_GROUP)
        self.reglement = _charger_reglement()
        self.decision = _decision(
            article_reglement=self.reglement.articles.get(numero=2),
        )

    def test_publication_creates_active_document_with_chunk(self):
        resultat = services.publier_decision(self.direction, self.decision)

        self.assertTrue(resultat.ok, resultat)
        self.decision.refresh_from_db()
        document = self.decision.document
        self.assertEqual(self.decision.statut, DecisionAdministrative.Statut.EN_VIGUEUR)
        self.assertEqual(document.nature, Document.Nature.DECISION)
        self.assertEqual(document.status, Document.Status.ACTIVE)
        self.assertEqual(document.access_level, Document.AccessLevel.STUDENT)
        self.assertEqual(document.category.slug, 'decisions-direction-des-etudes')
        texte = _chunk_text(document)
        self.assertIn('Référence : DE-2027-001', texte)
        self.assertIn('10 janvier 2027', texte)
        self.assertIn('article 2 (Frais pour activités pédagogiques supplémentaires)', texte)
        self.assertIn('15 000 FCFA', texte)
        # Usable by the assistant only once the queue has indexed it.
        version = document.versions.get()
        self.assertEqual(version.etat_traitement, DocumentVersion.EtatTraitement.RECUE)
        self.assertEqual(
            list(Tache.objects.filter(etat=Tache.Etat.EN_ATTENTE)
                 .values_list('parametres', flat=True)),
            [{'version_id': version.pk}],
        )
        self.assertFalse(
            authorized_chunks_for_retrieval(self.student)
            .filter(document_version__document=document).exists()
        )
        _traiter_file()
        version.refresh_from_db()
        self.assertEqual(version.etat_traitement, DocumentVersion.EtatTraitement.PRETE)
        self.assertTrue(
            authorized_chunks_for_retrieval(self.student)
            .filter(document_version__document=document).exists()
        )
        actions = set(DocumentAccessAudit.objects.filter(document=document)
                      .values_list('action', flat=True))
        self.assertTrue({'direction_version', 'publish'} <= actions)

    def test_republication_without_change_creates_no_version(self):
        services.publier_decision(self.direction, self.decision)
        taches_avant = Tache.objects.count()
        resultat = services.publier_decision(self.direction, self.decision)
        self.assertTrue(resultat.ok)
        self.assertFalse(resultat.version_creee)
        self.assertEqual(self.decision.document.versions.count(), 1)
        self.assertEqual(Tache.objects.count(), taches_avant)

    def test_edit_then_republication_creates_new_current_version(self):
        services.publier_decision(self.direction, self.decision)
        _traiter_file()
        self.decision.objet = 'Les frais sont fixés à 20 000 FCFA par unité d’enseignement.'
        self.decision.save()
        resultat = services.publier_decision(self.direction, self.decision)

        self.assertTrue(resultat.version_creee)
        document = self.decision.document
        self.assertEqual(document.versions.count(), 2)
        self.assertIn('20 000 FCFA', _chunk_text(document))

        def versions_utilisees():
            retrievable = authorized_chunks_for_retrieval(self.student).filter(
                document_version__document=document
            )
            return set(retrievable.values_list('document_version__version_number', flat=True))

        # The decision does not disappear: version 1 answers until version 2 is ready.
        self.assertEqual(versions_utilisees(), {1})
        _traiter_file()
        self.assertEqual(versions_utilisees(), {2})

    def test_only_direction_publishes_decisions(self):
        for user in (self.communication, self.student):
            resultat = services.publier_decision(user, self.decision)
            self.assertFalse(resultat.ok)
            self.assertEqual(resultat.code, 'refus_role')
        self.decision.refresh_from_db()
        self.assertIsNone(self.decision.document)
        self.assertEqual(self.decision.statut, DecisionAdministrative.Statut.BROUILLON)
        self.assertFalse(Tache.objects.filter(etat=Tache.Etat.EN_ATTENTE).exists())

    def test_abrogation_removes_decision_from_corpus(self):
        services.publier_decision(self.direction, self.decision)
        resultat = services.abroger_decision(self.direction, self.decision)

        self.assertTrue(resultat.ok, resultat)
        document = self.decision.document
        document.refresh_from_db()
        self.assertEqual(document.status, Document.Status.ARCHIVED)
        self.assertFalse(
            authorized_chunks_for_retrieval(self.student)
            .filter(document_version__document=document).exists()
        )
        self.assertFalse(services.publier_decision(self.direction, self.decision).ok)

    def test_staff_only_decision_is_hidden_from_students(self):
        decision = _decision(reference='DE-2027-002', niveau_acces='staff',
                             public_concerne='enseignants')
        services.publier_decision(self.direction, decision)
        document = decision.document
        self.assertFalse(can_view_document(self.student, document))
        self.assertTrue(can_view_document(self.teacher, document))

    def test_synchronised_document_status_cannot_be_changed_by_hand(self):
        services.publier_decision(self.direction, self.decision)
        document = self.decision.document
        admin_doc = _user('dir_admin_doc', DOCUMENT_ADMIN_GROUP)
        for user in (admin_doc, self.direction):
            resultat = change_document_status(user, document, Document.Status.INACTIVE)
            self.assertFalse(resultat.ok)
            self.assertEqual(resultat.code, 'synchronised')
        document.refresh_from_db()
        self.assertEqual(document.status, Document.Status.ACTIVE)

    def test_document_admin_cannot_upload_a_version_of_a_decision(self):
        services.publier_decision(self.direction, self.decision)
        document = self.decision.document
        admin_doc = _user('dir_admin_upload', DOCUMENT_ADMIN_GROUP)
        self.client.force_login(admin_doc)
        response = self.client.get(reverse('knowledge:document-upload', args=[document.pk]))
        self.assertRedirects(response, reverse('knowledge:document-list'),
                             fetch_redirect_response=False)
        self.assertEqual(document.versions.count(), 1)

    def test_django_admin_keeps_synchronised_document_read_only(self):
        services.publier_decision(self.direction, self.decision)
        admin_doc = _user('dir_admin_site', DOCUMENT_ADMIN_GROUP)
        request = RequestFactory().get('/')
        request.user = admin_doc
        model_admin = DocumentAdmin(Document, AdminSite())
        self.assertFalse(model_admin.has_change_permission(request, self.decision.document))


@override_settings(MEDIA_ROOT=_MEDIA)
class EvenementPublicationTests(TestCase):
    def setUp(self):
        self.communication = _user('ev_com', COMMUNICATION_GROUP)
        self.direction = _user('ev_dir', DIRECTION_GROUP)
        self.student = _user('ev_student', STUDENT_GROUP)
        self.evenement = _evenement()

    def test_communication_publishes_event_with_details(self):
        resultat = services.publier_evenement(self.communication, self.evenement)

        self.assertTrue(resultat.ok, resultat)
        self.evenement.refresh_from_db()
        self.assertEqual(self.evenement.statut, EvenementScolaire.Statut.PREVU)
        document = self.evenement.document
        self.assertEqual(document.nature, Document.Nature.EVENEMENT)
        self.assertEqual(document.category.slug, 'vie-etudiante-et-associative')
        texte = _chunk_text(document)
        self.assertIn('Événement de la vie étudiante : Sortie détente au lac Rose', texte)
        self.assertIn('Type : Sortie ou excursion', texte)
        self.assertIn('12 mars 2027 à 08:00', texte)
        self.assertIn('Lieu : Lac Rose', texte)
        self.assertIn('Organisé par : Amicale des étudiants', texte)
        self.assertIn('Inscription : obligatoire, avant le 7 mars 2027', texte)
        self.assertIn('5 000 FCFA', texte)
        self.assertTrue(can_view_document(self.student, document))

    def test_only_communication_publishes_events(self):
        soiree = _evenement(titre='Soirée de gala de l’amicale',
                            type_evenement=EvenementScolaire.Type.SOIREE,
                            inscription_requise=False, date_limite_inscription=None)
        for user in (self.direction, self.student):
            resultat = services.publier_evenement(user, soiree)
            self.assertFalse(resultat.ok)
            self.assertEqual(resultat.code, 'refus_role')
        soiree.refresh_from_db()
        self.assertIsNone(soiree.document)
        self.assertEqual(soiree.statut, EvenementScolaire.Statut.BROUILLON)

    def test_direction_does_not_manage_events_in_admin(self):
        from django.contrib.admin.sites import site
        request = RequestFactory().get('/')
        request.user = self.direction
        model_admin = site._registry[EvenementScolaire]
        self.assertFalse(model_admin.has_module_permission(request))
        request.user = self.communication
        self.assertTrue(model_admin.has_module_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))

    def test_cancelled_event_stays_in_corpus_and_says_so(self):
        services.publier_evenement(self.communication, self.evenement)
        self.evenement.motif_changement = 'Prévisions météorologiques défavorables.'
        resultat = services.annuler_evenement(self.communication, self.evenement)

        self.assertTrue(resultat.ok, resultat)
        document = self.evenement.document
        document.refresh_from_db()
        self.assertEqual(document.status, Document.Status.ACTIVE)
        texte = _chunk_text(document)
        self.assertIn('ANNULÉ', texte)
        self.assertIn('Motif : Prévisions météorologiques défavorables.', texte)

    def test_postponed_event_shows_new_dates(self):
        services.publier_evenement(self.communication, self.evenement)
        self.evenement.date_debut += datetime.timedelta(days=7)
        self.evenement.date_fin += datetime.timedelta(days=7)
        self.evenement.date_limite_inscription += datetime.timedelta(days=7)
        services.reporter_evenement(self.communication, self.evenement)

        texte = _chunk_text(self.evenement.document)
        self.assertIn('REPORTÉ', texte)
        self.assertIn('19 mars 2027', texte)
        self.assertEqual(self.evenement.document.versions.count(), 2)

    def test_draft_cannot_be_cancelled(self):
        resultat = services.annuler_evenement(self.communication, self.evenement)
        self.assertFalse(resultat.ok)
        self.assertEqual(resultat.code, 'refus_statut')


class ValidationTests(TestCase):
    def test_contact_data_is_refused(self):
        for value in ('Écrire à scolarite@example.org', 'Appeler le 77 123 45 67',
                      'Contact : +221 33 869 70 00'):
            with self.assertRaises(ValidationError, msg=value):
                refuser_coordonnees_personnelles(value)

    def test_amounts_and_dates_are_accepted(self):
        for value in ('Frais : 15 000 FCFA', 'Le 12/03/2027 à 08:00', 'Salle 207, bâtiment B'):
            refuser_coordonnees_personnelles(value)

    def test_event_date_rules(self):
        debut = timezone.make_aware(datetime.datetime(2027, 3, 12, 8, 0))
        evenement = EvenementScolaire(
            titre='Conférence', type_evenement=EvenementScolaire.Type.CONFERENCE,
            description='Conférence métiers.', date_debut=debut,
            date_fin=debut - datetime.timedelta(hours=1),
            inscription_requise=False,
            date_limite_inscription=debut - datetime.timedelta(days=1),
        )
        with self.assertRaises(ValidationError) as caught:
            evenement.full_clean()
        self.assertIn('date_fin', caught.exception.message_dict)
        self.assertIn('date_limite_inscription', caught.exception.message_dict)

    def test_decision_validity_rule(self):
        decision = DecisionAdministrative(
            reference='DE-2027-009', titre='Calendrier',
            type_decision=DecisionAdministrative.Type.CALENDRIER,
            objet='Calendrier du second semestre.',
            date_decision=datetime.date(2027, 1, 10),
            date_effet=datetime.date(2027, 2, 1),
            date_fin_validite=datetime.date(2027, 1, 20),
        )
        with self.assertRaises(ValidationError) as caught:
            decision.full_clean()
        self.assertIn('date_fin_validite', caught.exception.message_dict)


@override_settings(MEDIA_ROOT=_MEDIA)
class ReglementInterieurTests(TestCase):
    def setUp(self):
        self.student = _user('rg_student', STUDENT_GROUP)
        self.admin_doc = _user('rg_admin_doc', DOCUMENT_ADMIN_GROUP)
        self.reglement = _charger_reglement()
        self.document = self.reglement.document

    def test_loading_creates_one_locked_document_and_one_chunk_per_article(self):
        self.assertEqual(self.reglement.articles.count(), 3)
        self.assertEqual(self.reglement.intitule_version, 'projet du 11/11/2026')
        self.assertEqual(self.reglement.visa, 'Visa du Directeur des Études')
        self.assertEqual(self.document.nature, Document.Nature.REGLEMENT)
        self.assertEqual(self.document.status, Document.Status.ACTIVE)
        self.assertTrue(self.document.is_managed)
        version = self.document.versions.get()
        self.assertEqual(version.original_filename, _FICHIER_REGLEMENT)
        self.assertEqual(version.checksum, self.reglement.sha256)
        chunk = self.reglement.articles.get(numero=3).chunk
        self.assertIn('TITRE IV : ORGANISATION DE LA SCOLARITÉ', chunk.content)
        self.assertIn('Article 3 : Assiduité', chunk.content)
        self.assertEqual(chunk.metadata['article'], 3)
        self.assertEqual(version.etat_traitement, DocumentVersion.EtatTraitement.PRETE)
        self.assertEqual(
            Tache.objects.get(parametres={'version_id': version.pk}).etat,
            Tache.Etat.TERMINEE,
        )
        self.assertEqual(
            authorized_chunks_for_retrieval(self.student)
            .filter(document_version__document=self.document).count(), 3,
        )

    def test_same_file_again_changes_nothing_and_another_file_is_refused(self):
        dossier = tempfile.mkdtemp(dir=_MEDIA)
        identique = charger(_reglement_docx(dossier))
        self.assertFalse(identique.cree)
        self.assertEqual(ReglementInterieur.objects.count(), 1)

        autre = _reglement_docx(tempfile.mkdtemp(dir=_MEDIA),
                                dernier_article='Texte différent.')
        with self.assertRaises(ReglementError):
            charger(autre)
        self.assertEqual(ArticleReglement.objects.count(), 3)

    def test_rows_cannot_be_modified_or_deleted(self):
        article = self.reglement.articles.get(numero=1)
        article.texte = 'Texte réécrit.'
        with self.assertRaises(ReglementImmuableError):
            article.save()
        with self.assertRaises(ReglementImmuableError):
            ArticleReglement.objects.filter(pk=article.pk).update(texte='x')
        with self.assertRaises(ReglementImmuableError):
            self.reglement.delete()

    def test_document_cannot_change_status_nor_receive_a_version(self):
        for user in (self.admin_doc, None):
            resultat = change_document_status(user, self.document, Document.Status.ARCHIVED)
            self.assertFalse(resultat.ok)
            self.assertEqual(resultat.code, 'reglement')
        self.client.force_login(self.admin_doc)
        response = self.client.get(reverse('knowledge:document-upload', args=[self.document.pk]))
        self.assertRedirects(response, reverse('knowledge:document-list'),
                             fetch_redirect_response=False)
        self.assertEqual(self.document.versions.count(), 1)
        self.document.refresh_from_db()
        self.assertEqual(self.document.status, Document.Status.ACTIVE)

    def test_analysis_rejects_badly_numbered_or_headless_texts(self):
        with self.assertRaises(ReglementError):
            analyser(['RÈGLEMENT', 'TITRE I : A', 'Article 1 : X', 'texte', 'Article 3 : Y', 'texte'])
        with self.assertRaises(ReglementError):
            analyser(['RÈGLEMENT', 'Un paragraphe avant tout article'])
        with self.assertRaises(ReglementError):
            analyser(['RÈGLEMENT', 'Article 1 : Sans titre de section', 'texte'])

    def test_web_creation_makes_out_of_scope_archives_only(self):
        self.client.force_login(self.admin_doc)
        category = Category.objects.create(name='Archives', slug='archives')
        self.client.post(reverse('knowledge:document-create'), {
            'title': 'Ancienne note', 'description': '', 'category': category.pk,
            'access_level': 'student',
        })
        document = Document.objects.get(title='Ancienne note')
        self.assertEqual(document.nature, Document.Nature.HORS_PERIMETRE)


@override_settings(MEDIA_ROOT=_MEDIA)
class PagesConsultationTests(TestCase):
    def setUp(self):
        self.direction = _user('pc_dir', DIRECTION_GROUP)
        self.communication = _user('pc_com', COMMUNICATION_GROUP)
        self.student = _user('pc_student', STUDENT_GROUP)
        self.teacher = _user('pc_teacher', TEACHER_GROUP)
        self.reglement = _charger_reglement()
        self.publiee = _decision(reference='DE-2027-010', titre='Frais de rattrapage publiés')
        services.publier_decision(self.direction, self.publiee)
        self.brouillon = _decision(reference='DE-2027-011', titre='Brouillon confidentiel')
        self.interne = _decision(reference='DE-2027-012', titre='Note aux enseignants',
                                 niveau_acces='staff')
        services.publier_decision(self.direction, self.interne)
        self.sortie = _evenement()
        services.publier_evenement(self.communication, self.sortie)
        self.passe = _evenement(
            titre='Tournoi de l’an dernier',
            date_debut=timezone.now() - datetime.timedelta(days=40),
            date_fin=timezone.now() - datetime.timedelta(days=39),
            inscription_requise=False, date_limite_inscription=None,
        )
        services.publier_evenement(self.communication, self.passe)

    def test_anonymous_is_sent_to_login(self):
        response = self.client.get(reverse('direction:informations'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('users:login'), response['Location'])

    def test_student_sees_published_and_allowed_information_only(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('direction:informations'))
        self.assertContains(response, 'Frais de rattrapage publiés')
        self.assertContains(response, 'Sortie détente au lac Rose')
        self.assertContains(response, '12 mars 2027 à 08:00')
        self.assertContains(response, '5 000 FCFA')
        self.assertContains(response, 'projet du 11/11/2026')
        self.assertNotContains(response, 'Brouillon confidentiel')
        self.assertNotContains(response, 'Note aux enseignants')
        self.assertNotContains(response, 'Tournoi de l’an dernier')

    def test_teacher_sees_staff_only_decision(self):
        self.client.force_login(self.teacher)
        response = self.client.get(reverse('direction:informations'))
        self.assertContains(response, 'Note aux enseignants')

    def test_reglement_page_lists_articles_by_section(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('direction:reglement'))
        self.assertContains(response, 'Titre IV')
        self.assertContains(response, 'Organisation de la scolarité')
        self.assertContains(response, 'id="article-3"')
        self.assertContains(response, 'version de travail')
        self.assertContains(response, reverse('knowledge:document-download',
                                              args=[self.reglement.document_id]))

    def test_chat_page_links_to_the_pages_of_each_role(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('chat:conversation'))
        self.assertContains(response, reverse('direction:informations'))
        self.assertNotContains(response, reverse('direction:decision-liste'))
        self.client.force_login(self.direction)
        response = self.client.get(reverse('chat:conversation'))
        self.assertContains(response, reverse('direction:decision-liste'))
        self.assertNotContains(response, reverse('direction:evenement-liste'))


@override_settings(MEDIA_ROOT=_MEDIA)
class ReglementLectureTests(TestCase):
    """Reading layout of the règlement (15/12/2026): titles, lists, decisions."""

    def setUp(self):
        self.direction = _user('rl_dir', DIRECTION_GROUP)
        self.student = _user('rl_student', STUDENT_GROUP)
        self.reglement = _charger_reglement()

    def _page(self):
        self.client.force_login(self.student)
        return self.client.get(reverse('direction:reglement'))

    def test_titles_are_numbered_and_in_sentence_case(self):
        page = self._page()
        sections = page.context['sections']
        self.assertEqual([s['numero'] for s in sections], ['I', 'IV'])
        self.assertEqual(sections[1]['libelle'], 'Organisation de la scolarité')
        self.assertContains(page, 'id="section-2"')
        self.assertContains(page, 'id="article-3"')
        self.assertEqual(page.context['nb_articles'], 3)
        self.assertGreaterEqual(page.context['minutes_lecture'], 1)
        self.assertContains(page, 'js/venus-reglement.js')

    def test_lines_after_a_colon_become_a_list(self):
        from direction.views import _blocs
        blocs = _blocs('Les sanctions peuvent inclure :\nUn avertissement ;\n'
                       'Une exclusion temporaire ;\nOu toute autre mesure.\nTexte qui suit.')
        self.assertEqual([b['type'] for b in blocs], ['p', 'liste', 'p'])
        self.assertEqual(blocs[1]['items'],
                         ['Un avertissement ;', 'Une exclusion temporaire ;', 'Ou toute autre mesure.'])

    def test_ordinary_paragraphs_stay_paragraphs(self):
        from direction.views import _blocs
        blocs = _blocs('Premier paragraphe.\nLa tolérance s’établit comme suit : 30 mn pour 3 h.')
        self.assertEqual([b['type'] for b in blocs], ['p', 'p'])

    def test_the_text_itself_is_never_changed(self):
        from direction.views import _blocs
        texte = 'Intro :\nA ;\nB.\nSuite.'
        lignes = []
        for bloc in _blocs(texte):
            lignes += bloc['items'] if bloc['type'] == 'liste' else [bloc['texte']]
        self.assertEqual(lignes, texte.splitlines())

    def test_published_decision_is_shown_under_its_article(self):
        article = self.reglement.articles.get(numero=2)
        publiee = _decision(reference='DE-2027-020', titre='Frais précisés', article_reglement=article)
        services.publier_decision(self.direction, publiee)
        _decision(reference='DE-2027-021', titre='Brouillon caché', article_reglement=article)
        page = self._page()
        self.assertContains(page, 'DE-2027-020')
        self.assertNotContains(page, 'DE-2027-021')


class SourcesVersReglementTests(TestCase):
    """Sources of the assistant lead to the article read (15/12/2026)."""

    def setUp(self):
        self.student = _user('sr_student', STUDENT_GROUP)
        self.reglement = _charger_reglement()
        self.article = self.reglement.articles.get(numero=3)

    def _source(self, **valeurs):
        source = {'document_id': self.reglement.document_id, 'chunk_id': self.article.chunk_id,
                  'title': 'Règlement intérieur', 'score': 0.9}
        source.update(valeurs)
        return source

    def test_reglement_passage_links_to_its_article(self):
        from chat.sources import enrichir_sources
        [source] = enrichir_sources([self._source()])
        self.assertEqual(source['article'], 3)
        self.assertEqual(source['article_titre'], self.article.titre)
        self.assertEqual(source['url'], reverse('direction:reglement') + '#article-3')

    def test_other_document_links_to_its_preview(self):
        from chat.sources import enrichir_sources
        [source] = enrichir_sources([self._source(document_id=42, chunk_id=987654)])
        self.assertEqual(source['url'], reverse('knowledge:document-apercu', args=[42]))
        self.assertNotIn('article', source)

    def test_saved_answer_shows_the_article_link(self):
        from chat.models import Conversation, Message
        conversation = Conversation.objects.create(user=self.student, titre='Assiduité')
        Message.objects.create(conversation=conversation, role=Message.Role.USER, content='Assiduité ?')
        Message.objects.create(conversation=conversation, role=Message.Role.ASSISTANT,
                               content='Voir l’article 3.', sources=[self._source()])
        self.client.force_login(self.student)
        page = self.client.get(reverse('chat:conversation-ouvrir', args=[conversation.pk]))
        self.assertContains(page, reverse('direction:reglement') + '#article-3')
        self.assertContains(page, 'Article 3')
        self.assertNotContains(page, 'Passage ')


class PagesGestionTests(TestCase):
    def setUp(self):
        self.direction = _user('pg_dir', DIRECTION_GROUP)
        self.communication = _user('pg_com', COMMUNICATION_GROUP)
        self.student = _user('pg_student', STUDENT_GROUP)
        self.reglement = _charger_reglement()

    def _decision_data(self, **kwargs):
        data = {
            'reference': 'DE-2027-020', 'titre': 'Calendrier du second semestre',
            'type_decision': 'calendrier',
            'objet': 'Les cours du second semestre reprennent le 1er février 2027.',
            'article_reglement': '', 'date_decision': '2027-01-15', 'date_effet': '',
            'date_fin_validite': '', 'public_concerne': 'tous', 'precision_public': '',
            'niveau_acces': 'student',
        }
        data.update(kwargs)
        return data

    def _evenement_data(self, **kwargs):
        data = {
            'titre': 'Tournoi de football inter-classes', 'type_evenement': 'sport',
            'description': 'Tournoi amical, inscriptions par équipe de 7.',
            'date_debut': '2027-04-10T09:00', 'date_fin': '2027-04-10T17:00',
            'lieu': 'Terrain du complexe sportif', 'organisateur': 'Club sportif',
            'inscription_requise': 'on', 'date_limite_inscription': '2027-04-05T18:00',
            'participation_financiere': '', 'public_concerne': 'tous',
            'precision_public': '', 'niveau_acces': 'student', 'decision': '',
            'motif_changement': '',
        }
        data.update(kwargs)
        return data

    def test_each_role_reaches_only_its_pages(self):
        cases = (
            (self.student, 'direction:decision-liste', 403),
            (self.student, 'direction:evenement-liste', 403),
            (self.communication, 'direction:decision-liste', 403),
            (self.direction, 'direction:evenement-liste', 403),
            (self.direction, 'direction:decision-liste', 200),
            (self.direction, 'direction:decision-creer', 200),
            (self.communication, 'direction:evenement-liste', 200),
            (self.communication, 'direction:evenement-creer', 200),
        )
        for user, name, status in cases:
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse(name)).status_code, status,
                             (user.username, name))

    def test_refusal_page_explains_and_offers_a_way_back(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('direction:decision-liste'))
        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, 'direction/acces_refuse.html')
        self.assertContains(response, 'Cette page est réservée : Direction des études',
                            status_code=403)
        self.assertContains(response, reverse('direction:informations'), status_code=403)

    def test_direction_saves_draft_then_publishes(self):
        self.client.force_login(self.direction)
        response = self.client.post(reverse('direction:decision-creer'), self._decision_data())
        self.assertRedirects(response, reverse('direction:decision-liste'))
        decision = DecisionAdministrative.objects.get(reference='DE-2027-020')
        self.assertEqual(decision.statut, DecisionAdministrative.Statut.BROUILLON)
        self.assertIsNone(decision.document)
        self.assertEqual(decision.cree_par, self.direction)

        self.client.post(reverse('direction:decision-publier', args=[decision.pk]))
        decision.refresh_from_db()
        self.assertEqual(decision.statut, DecisionAdministrative.Statut.EN_VIGUEUR)
        self.assertEqual(decision.document.status, Document.Status.ACTIVE)

    def test_direct_publication_links_the_article_and_edit_republishes(self):
        self.client.force_login(self.direction)
        article = self.reglement.articles.get(numero=2)
        self.client.post(reverse('direction:decision-creer'),
                         self._decision_data(article_reglement=article.pk, publier='1'))
        decision = DecisionAdministrative.objects.get(reference='DE-2027-020')
        self.assertEqual(decision.statut, DecisionAdministrative.Statut.EN_VIGUEUR)
        self.assertIn('article 2', _chunk_text(decision.document))

        self.client.post(reverse('direction:decision-modifier', args=[decision.pk]),
                         self._decision_data(objet='Reprise des cours le 8 février 2027.',
                                             article_reglement=article.pk))
        decision.refresh_from_db()
        self.assertEqual(decision.document.versions.count(), 2)
        self.assertIn('8 février 2027', _chunk_text(decision.document))

    def test_form_refuses_contact_details(self):
        self.client.force_login(self.direction)
        response = self.client.post(
            reverse('direction:decision-creer'),
            self._decision_data(objet='Contacter la scolarité : scolarite@example.org'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(DecisionAdministrative.objects.exists())

    def test_abrogated_decision_is_no_longer_editable(self):
        decision = _decision()
        services.publier_decision(self.direction, decision)
        self.client.force_login(self.direction)
        self.client.post(reverse('direction:decision-abroger', args=[decision.pk]))
        decision.refresh_from_db()
        self.assertEqual(decision.statut, DecisionAdministrative.Statut.ABROGEE)
        response = self.client.get(reverse('direction:decision-modifier', args=[decision.pk]))
        self.assertRedirects(response, reverse('direction:decision-liste'))

    def test_communication_publishes_then_cancels_an_event(self):
        self.client.force_login(self.communication)
        self.client.post(reverse('direction:evenement-creer'),
                         self._evenement_data(publier='1'))
        evenement = EvenementScolaire.objects.get()
        self.assertEqual(evenement.statut, EvenementScolaire.Statut.PREVU)
        self.assertIn('Tournoi ou activité sportive', _chunk_text(evenement.document))

        self.client.post(reverse('direction:evenement-annuler', args=[evenement.pk]))
        evenement.refresh_from_db()
        self.assertEqual(evenement.statut, EvenementScolaire.Statut.ANNULE)
        self.assertIn('ANNULÉ', _chunk_text(evenement.document))

    def test_event_form_checks_dates(self):
        self.client.force_login(self.communication)
        response = self.client.post(
            reverse('direction:evenement-creer'),
            self._evenement_data(date_fin='2027-04-09T17:00'),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(EvenementScolaire.objects.exists())

    def test_actions_require_post(self):
        decision = _decision()
        self.client.force_login(self.direction)
        response = self.client.get(reverse('direction:decision-publier', args=[decision.pk]))
        self.assertEqual(response.status_code, 405)
