"""Tests for the knowledge document management web interface.

Coverage:
- Access control (authentication, document administrator role)
- Document list with filters
- Document creation (POST valid/invalid, draft default, created_by set)
- Version upload (POST valid/invalid, version number increment)
- Lifecycle actions (publish, deactivate, archive) — POST only
- Secure download (ACL per scope, active-only for ordinary users,
  missing file, missing version)
- document_detail JSON endpoint (preserved from v1)
- Audit trail recorded for key actions
"""

import os
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.urls import reverse

from users.models import User

from .access import DOCUMENT_ADMIN_GROUP, STAFF_GROUP, STUDENT_GROUP
from .models import (
    Category,
    Document,
    DocumentAccessAudit,
    DocumentVersion,
)


# ---------------------------------------------------------------------------
# Shared fixture mixin
# ---------------------------------------------------------------------------

class DocumentManagementFixtures(TestCase):
    """Common setUp shared by all test classes in this module."""

    def setUp(self):
        self.student_group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        self.staff_group, _ = Group.objects.get_or_create(name=STAFF_GROUP)
        self.admin_group, _ = Group.objects.get_or_create(name=DOCUMENT_ADMIN_GROUP)

        self.student = User.objects.create_user(username='tv_student', password='pass-1234')
        self.staff_user = User.objects.create_user(username='tv_staff', password='pass-1234')
        self.doc_admin = User.objects.create_user(username='tv_doc_admin', password='pass-1234')
        self.other = User.objects.create_user(username='tv_other', password='pass-1234')

        self.student.groups.add(self.student_group)
        self.staff_user.groups.add(self.staff_group)
        self.doc_admin.groups.add(self.admin_group)

        self.category = Category.objects.create(
            name='DEMO - Views', slug='demo-views'
        )

    def make_doc(self, access_level=Document.AccessLevel.STUDENT,
                 status=Document.Status.ACTIVE, owner=None, **kwargs):
        return Document.objects.create(
            title='DEMO - view test doc',
            category=self.category,
            access_level=access_level,
            status=status,
            owner=owner,
            **kwargs,
        )

    def make_version(self, document, content=b'test file content', version_number=1):
        v = DocumentVersion(
            document=document,
            version_number=version_number,
            original_filename='test.txt',
            uploaded_by=self.doc_admin,
        )
        v.file.save(f'test_{document.pk}_v{version_number}.txt',
                    ContentFile(content), save=True)
        return v


# ---------------------------------------------------------------------------
# 1. Access control — document list
# ---------------------------------------------------------------------------

class DocumentListAccessTests(DocumentManagementFixtures):

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse('knowledge:document-list'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('/users/', response['Location'])

    def test_student_gets_403(self):
        self.client.force_login(self.student)
        response = self.client.get(reverse('knowledge:document-list'))
        self.assertEqual(response.status_code, 403)

    def test_staff_gets_403(self):
        self.client.force_login(self.staff_user)
        response = self.client.get(reverse('knowledge:document-list'))
        self.assertEqual(response.status_code, 403)

    def test_is_staff_flag_alone_gets_403(self):
        is_staff_only = User.objects.create_user(
            username='tv_is_staff_only', password='pass-1234', is_staff=True
        )
        self.client.force_login(is_staff_only)
        response = self.client.get(reverse('knowledge:document-list'))
        self.assertEqual(response.status_code, 403)

    def test_document_admin_gets_200(self):
        self.client.force_login(self.doc_admin)
        response = self.client.get(reverse('knowledge:document-list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Gestion documentaire')

    def test_list_shows_all_statuses_to_admin(self):
        """Document administrator sees draft, active, inactive, archived."""
        active = self.make_doc(status=Document.Status.ACTIVE)
        draft = self.make_doc(status=Document.Status.DRAFT)
        inactive = self.make_doc(status=Document.Status.INACTIVE)
        archived = self.make_doc(status=Document.Status.ARCHIVED)

        self.client.force_login(self.doc_admin)
        response = self.client.get(reverse('knowledge:document-list'))

        content = response.content.decode()
        self.assertIn(active.title, content)
        self.assertIn(draft.title, content)
        self.assertIn(inactive.title, content)
        self.assertIn(archived.title, content)

    def test_status_filter_returns_only_matching_documents(self):
        active = Document.objects.create(
            title='DEMO - filter active doc',
            category=self.category,
            access_level=Document.AccessLevel.STUDENT,
            status=Document.Status.ACTIVE,
        )
        draft = Document.objects.create(
            title='DEMO - filter draft doc',
            category=self.category,
            access_level=Document.AccessLevel.STUDENT,
            status=Document.Status.DRAFT,
        )

        self.client.force_login(self.doc_admin)
        url = reverse('knowledge:document-list') + '?status=active'
        response = self.client.get(url)
        content = response.content.decode()

        self.assertIn(active.title, content)
        self.assertNotIn(draft.title, content)


# ---------------------------------------------------------------------------
# 2. Document creation
# ---------------------------------------------------------------------------

class DocumentCreateTests(DocumentManagementFixtures):

    def test_anonymous_redirected(self):
        response = self.client.post(reverse('knowledge:document-create'), {})
        self.assertEqual(response.status_code, 302)

    def test_non_admin_gets_403(self):
        self.client.force_login(self.student)
        response = self.client.post(reverse('knowledge:document-create'), {})
        self.assertEqual(response.status_code, 403)

    def test_get_shows_form(self):
        self.client.force_login(self.doc_admin)
        response = self.client.get(reverse('knowledge:document-create'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<form')

    def test_valid_post_creates_draft_document(self):
        self.client.force_login(self.doc_admin)
        response = self.client.post(reverse('knowledge:document-create'), {
            'title': 'Test create doc',
            'description': 'Created in test',
            'category': self.category.pk,
            'access_level': Document.AccessLevel.STUDENT,
        })
        self.assertRedirects(response, reverse('knowledge:document-list'))
        doc = Document.objects.get(title='Test create doc')
        self.assertEqual(doc.status, Document.Status.DRAFT)
        self.assertEqual(doc.created_by, self.doc_admin)

    def test_created_document_has_audit_event(self):
        self.client.force_login(self.doc_admin)
        self.client.post(reverse('knowledge:document-create'), {
            'title': 'Audit test doc',
            'description': '',
            'category': self.category.pk,
            'access_level': Document.AccessLevel.STUDENT,
        })
        doc = Document.objects.get(title='Audit test doc')
        event = DocumentAccessAudit.objects.filter(document=doc, action='create').first()
        self.assertIsNotNone(event)
        self.assertEqual(event.result, DocumentAccessAudit.Result.ALLOWED)
        self.assertEqual(event.user, self.doc_admin)

    def test_invalid_post_redisplays_form_with_errors(self):
        self.client.force_login(self.doc_admin)
        response = self.client.post(reverse('knowledge:document-create'), {
            'title': '',           # required
            'category': '',        # required
            'access_level': '',    # required
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<form')
        self.assertFalse(Document.objects.filter(title='').exists())


# ---------------------------------------------------------------------------
# 3. Version upload
# ---------------------------------------------------------------------------

@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class DocumentUploadTests(DocumentManagementFixtures):

    def test_anonymous_redirected(self):
        doc = self.make_doc()
        response = self.client.get(
            reverse('knowledge:document-upload', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 302)

    def test_non_admin_gets_403(self):
        doc = self.make_doc()
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-upload', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 403)

    def test_get_shows_upload_form(self):
        doc = self.make_doc()
        self.client.force_login(self.doc_admin)
        response = self.client.get(
            reverse('knowledge:document-upload', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'enctype="multipart/form-data"')

    def test_valid_upload_creates_version_and_increments_number(self):
        doc = self.make_doc()
        self.client.force_login(self.doc_admin)

        from django.core.files.uploadedfile import SimpleUploadedFile
        f = SimpleUploadedFile('doc.txt', b'hello world', content_type='text/plain')
        response = self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]),
            {'file': f},
        )
        self.assertRedirects(response, reverse('knowledge:document-list'))
        version = doc.versions.order_by('-version_number').first()
        self.assertIsNotNone(version)
        self.assertEqual(version.version_number, 1)
        self.assertEqual(version.original_filename, 'doc.txt')
        self.assertEqual(version.uploaded_by, self.doc_admin)

    def test_second_upload_increments_version_number(self):
        doc = self.make_doc()
        self.make_version(doc, version_number=1)
        self.client.force_login(self.doc_admin)

        from django.core.files.uploadedfile import SimpleUploadedFile
        f = SimpleUploadedFile('doc_v2.txt', b'v2 content', content_type='text/plain')
        self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]),
            {'file': f},
        )
        self.assertEqual(doc.versions.count(), 2)
        self.assertEqual(doc.versions.order_by('-version_number').first().version_number, 2)

    def test_invalid_extension_rejected(self):
        doc = self.make_doc()
        self.client.force_login(self.doc_admin)

        from django.core.files.uploadedfile import SimpleUploadedFile
        f = SimpleUploadedFile('script.py', b'evil', content_type='text/plain')
        response = self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]),
            {'file': f},
        )
        self.assertEqual(response.status_code, 200)  # form re-displayed
        self.assertEqual(doc.versions.count(), 0)

    def test_upload_recorded_in_audit(self):
        doc = self.make_doc()
        self.client.force_login(self.doc_admin)

        from django.core.files.uploadedfile import SimpleUploadedFile
        f = SimpleUploadedFile('audit.txt', b'audit content', content_type='text/plain')
        self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]),
            {'file': f},
        )
        event = DocumentAccessAudit.objects.filter(
            document=doc, action='upload_version'
        ).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.result, DocumentAccessAudit.Result.ALLOWED)

    def test_upload_enqueues_preparation_of_the_new_version(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from taches.models import Tache

        doc = self.make_doc()
        self.client.force_login(self.doc_admin)
        f = SimpleUploadedFile('file.txt', b'contenu a indexer', content_type='text/plain')
        response = self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]), {'file': f}, follow=True,
        )
        version = doc.versions.get()
        self.assertEqual(version.etat_traitement, DocumentVersion.EtatTraitement.RECUE)
        tache = Tache.objects.get()
        self.assertEqual(tache.type_tache, 'preparer_version')
        self.assertEqual(tache.parametres, {'version_id': version.pk})
        self.assertContains(response, 'indexée automatiquement')

    def test_document_list_shows_processing_state_of_current_version(self):
        ready_doc = self.make_doc()
        failed_doc = self.make_doc()
        self.make_version(ready_doc)
        failed = self.make_version(failed_doc)
        DocumentVersion.objects.filter(pk=failed.pk).update(
            etat_traitement=DocumentVersion.EtatTraitement.ECHEC
        )
        DocumentVersion.objects.filter(document=ready_doc).update(
            etat_traitement=DocumentVersion.EtatTraitement.PRETE
        )
        self.client.force_login(self.doc_admin)
        response = self.client.get(reverse('knowledge:document-list'))
        self.assertContains(response, 'vm-doc-etat--echec')
        self.assertContains(response, 'Traitement en échec')
        self.assertContains(response, 'vm-doc-etat--prete')

    def test_document_list_query_count_does_not_grow_with_documents(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.client.force_login(self.doc_admin)

        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                response = self.client.get(reverse('knowledge:document-list'))
            self.assertEqual(response.status_code, 200)
            return len(ctx.captured_queries)

        for _ in range(2):
            self.make_version(self.make_doc())
        with_two = count_queries()
        for _ in range(8):
            self.make_version(self.make_doc())
        self.assertEqual(count_queries(), with_two)

    def test_rejected_upload_enqueues_nothing(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from taches.models import Tache

        doc = self.make_doc()
        self.client.force_login(self.doc_admin)
        f = SimpleUploadedFile('script.py', b'evil', content_type='text/plain')
        self.client.post(reverse('knowledge:document-upload', args=[doc.pk]), {'file': f})
        self.assertFalse(Tache.objects.exists())


# ---------------------------------------------------------------------------
# 4. Lifecycle actions
# ---------------------------------------------------------------------------

class DocumentLifecycleTests(DocumentManagementFixtures):

    def _post(self, url_name, doc):
        return self.client.post(reverse(f'knowledge:{url_name}', args=[doc.pk]))

    def test_publish_requires_post(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)
        response = self.client.get(reverse('knowledge:document-publish', args=[doc.pk]))
        self.assertEqual(response.status_code, 405)

    def test_anonymous_publish_redirected(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        response = self._post('document-publish', doc)
        self.assertEqual(response.status_code, 302)

    def test_non_admin_publish_gets_403(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.student)
        response = self._post('document-publish', doc)
        self.assertEqual(response.status_code, 403)

    def test_publish_sets_active_status(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.make_version(doc)   # version required since publish guard was added
        self.client.force_login(self.doc_admin)
        response = self._post('document-publish', doc)
        self.assertRedirects(response, reverse('knowledge:document-list'))
        doc.refresh_from_db()
        self.assertEqual(doc.status, Document.Status.ACTIVE)

    def test_deactivate_sets_inactive_status(self):
        doc = self.make_doc(status=Document.Status.ACTIVE)
        self.client.force_login(self.doc_admin)
        self._post('document-deactivate', doc)
        doc.refresh_from_db()
        self.assertEqual(doc.status, Document.Status.INACTIVE)

    def test_archive_sets_archived_status(self):
        doc = self.make_doc(status=Document.Status.ACTIVE)
        self.client.force_login(self.doc_admin)
        self._post('document-archive', doc)
        doc.refresh_from_db()
        self.assertEqual(doc.status, Document.Status.ARCHIVED)

    def test_lifecycle_actions_recorded_in_audit(self):
        for action_name, url_name, initial_status in (
            ('publish',    'document-publish',    Document.Status.DRAFT),
            ('deactivate', 'document-deactivate', Document.Status.ACTIVE),
            ('archive',    'document-archive',    Document.Status.ACTIVE),
        ):
            with self.subTest(action=action_name):
                doc = self.make_doc(status=initial_status)
                if action_name == 'publish':
                    self.make_version(doc)   # publish guard requires a version
                self.client.force_login(self.doc_admin)
                self.client.post(reverse(f'knowledge:{url_name}', args=[doc.pk]))
                event = DocumentAccessAudit.objects.filter(
                    document=doc, action=action_name
                ).first()
                self.assertIsNotNone(event, f'No audit event for {action_name}')
                self.assertEqual(event.result, DocumentAccessAudit.Result.ALLOWED)


# ---------------------------------------------------------------------------
# 5. Secure download
# ---------------------------------------------------------------------------

@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class DocumentDownloadTests(DocumentManagementFixtures):

    def test_anonymous_redirected_to_login(self):
        doc = self.make_doc()
        self.make_version(doc)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('/users/', response['Location'])

    def test_student_can_download_active_student_document(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STUDENT,
                            status=Document.Status.ACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Disposition'],
                         'attachment; filename="test.txt"')

    def test_student_cannot_download_staff_document(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STAFF,
                            status=Document.Status.ACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_staff_can_download_student_and_staff_documents(self):
        for level in (Document.AccessLevel.STUDENT, Document.AccessLevel.STAFF):
            with self.subTest(level=level):
                doc = self.make_doc(access_level=level, status=Document.Status.ACTIVE)
                self.make_version(doc)
                self.client.force_login(self.staff_user)
                response = self.client.get(
                    reverse('knowledge:document-download', args=[doc.pk])
                )
                self.assertEqual(response.status_code, 200)

    def test_draft_document_returns_404_for_ordinary_user(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_inactive_document_returns_404_for_ordinary_user(self):
        doc = self.make_doc(status=Document.Status.INACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_archived_document_returns_404_for_ordinary_user(self):
        doc = self.make_doc(status=Document.Status.ARCHIVED)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_owner_can_download_private_document(self):
        doc = self.make_doc(access_level=Document.AccessLevel.PRIVATE,
                            owner=self.student)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)

    def test_non_owner_cannot_download_private_document(self):
        doc = self.make_doc(access_level=Document.AccessLevel.PRIVATE,
                            owner=self.student)
        self.make_version(doc)
        self.client.force_login(self.other)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_group_member_can_download_group_document(self):
        restricted = Group.objects.create(name='DEMO - download restricted')
        doc = self.make_doc(access_level=Document.AccessLevel.GROUP)
        doc.allowed_groups.add(restricted)
        self.student.groups.add(restricted)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)

    def test_non_group_member_cannot_download_group_document(self):
        restricted = Group.objects.create(name='DEMO - download restricted 2')
        doc = self.make_doc(access_level=Document.AccessLevel.GROUP)
        doc.allowed_groups.add(restricted)
        self.make_version(doc)
        self.client.force_login(self.staff_user)  # not in restricted
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_document_admin_can_download_any_active_document(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STUDENT,
                            status=Document.Status.ACTIVE)
        self.make_version(doc)
        self.client.force_login(self.doc_admin)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)

    def test_document_with_no_version_returns_404(self):
        doc = self.make_doc(status=Document.Status.ACTIVE)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_missing_document_returns_404(self):
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[999999])
        )
        self.assertEqual(response.status_code, 404)

    def test_download_recorded_in_audit_allowed(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STUDENT,
                            status=Document.Status.ACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)
        self.client.get(reverse('knowledge:document-download', args=[doc.pk]))
        event = DocumentAccessAudit.objects.filter(
            document=doc, action='download', result='allowed'
        ).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.user, self.student)

    def test_denied_download_recorded_in_audit(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STAFF,
                            status=Document.Status.ACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)
        self.client.get(reverse('knowledge:document-download', args=[doc.pk]))
        event = DocumentAccessAudit.objects.filter(
            document=doc, action='download', result='denied'
        ).first()
        self.assertIsNotNone(event)

    def test_file_served_without_going_through_media_url(self):
        """The download URL is under /knowledge/, never /media/."""
        doc = self.make_doc(status=Document.Status.ACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)
        # No redirect to /media/
        self.assertFalse(
            response.get('Location', '').startswith('/media/'),
            'File was served via MEDIA_URL — ACL bypass possible.',
        )


# ---------------------------------------------------------------------------
# 6. document_detail JSON — preserved from v1
# ---------------------------------------------------------------------------

class DocumentDetailJsonTests(DocumentManagementFixtures):

    def test_anonymous_returns_404(self):
        doc = self.make_doc()
        response = self.client.get(
            reverse('knowledge:document-detail', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_authorised_student_returns_metadata(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STUDENT,
                            status=Document.Status.ACTIVE)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-detail', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['id'], doc.pk)
        self.assertEqual(data['title'], doc.title)

    def test_unauthorised_user_returns_404(self):
        doc = self.make_doc(access_level=Document.AccessLevel.STAFF,
                            status=Document.Status.ACTIVE)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-detail', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_draft_document_returns_404_for_student(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.student)
        response = self.client.get(
            reverse('knowledge:document-detail', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_post_method_not_allowed(self):
        doc = self.make_doc()
        self.client.force_login(self.student)
        response = self.client.post(
            reverse('knowledge:document-detail', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 405)


# ---------------------------------------------------------------------------
# 7. Publish guard — no version / valid version
# ---------------------------------------------------------------------------

@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class DocumentPublishGuardTests(DocumentManagementFixtures):
    """Tests for the publication guard that requires a valid file version."""

    def _post_publish(self, doc):
        return self.client.post(
            reverse('knowledge:document-publish', args=[doc.pk])
        )

    # --- Publish without any version ----------------------------------------

    def test_publish_without_version_is_refused(self):
        """A document with no version must not become active."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)

        response = self._post_publish(doc)

        # Redirects back to list (no 500, no 404)
        self.assertRedirects(response, reverse('knowledge:document-list'))
        # Status unchanged
        doc.refresh_from_db()
        self.assertEqual(doc.status, Document.Status.DRAFT)

    def test_publish_without_version_shows_error_message(self):
        """The refusal must surface an error message to the administrator."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)

        response = self._post_publish(doc)
        # Follow redirect to read messages
        follow_response = self.client.get(reverse('knowledge:document-list'))
        self.assertContains(follow_response, 'aucune version de fichier')

    def test_publish_without_version_records_denied_audit(self):
        """Refusal must be journalised with action publish_refused_no_version."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)

        self._post_publish(doc)

        event = DocumentAccessAudit.objects.filter(
            document=doc,
            action='publish_refused_no_version',
            result=DocumentAccessAudit.Result.DENIED,
        ).first()
        self.assertIsNotNone(event, 'Expected denied audit event for publish without version')
        self.assertEqual(event.user, self.doc_admin)

    def test_publish_without_version_no_allowed_audit(self):
        """No allowed publish audit must be created when version is missing."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)

        self._post_publish(doc)

        self.assertFalse(
            DocumentAccessAudit.objects.filter(
                document=doc,
                action='publish',
                result=DocumentAccessAudit.Result.ALLOWED,
            ).exists()
        )

    # --- Publish with a valid version ----------------------------------------

    def test_publish_with_version_succeeds(self):
        """A document with a valid version file must become active."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.make_version(doc)
        self.client.force_login(self.doc_admin)

        response = self._post_publish(doc)

        self.assertRedirects(response, reverse('knowledge:document-list'))
        doc.refresh_from_db()
        self.assertEqual(doc.status, Document.Status.ACTIVE)

    def test_publish_with_version_records_allowed_audit(self):
        """A successful publish must record an allowed audit event."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.make_version(doc)
        self.client.force_login(self.doc_admin)

        self._post_publish(doc)

        event = DocumentAccessAudit.objects.filter(
            document=doc,
            action='publish',
            result=DocumentAccessAudit.Result.ALLOWED,
        ).first()
        self.assertIsNotNone(event)
        self.assertEqual(event.user, self.doc_admin)

    def test_publish_with_version_no_denied_audit(self):
        """No denied audit event must exist after a successful publish."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.make_version(doc)
        self.client.force_login(self.doc_admin)

        self._post_publish(doc)

        self.assertFalse(
            DocumentAccessAudit.objects.filter(
                document=doc,
                action='publish_refused_no_version',
            ).exists()
        )

    # --- Access control on publish ------------------------------------------

    def test_anonymous_publish_redirected_to_login(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        response = self._post_publish(doc)
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response['Location'])

    def test_student_publish_gets_403(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.student)
        response = self._post_publish(doc)
        self.assertEqual(response.status_code, 403)
        doc.refresh_from_db()
        self.assertEqual(doc.status, Document.Status.DRAFT)

    def test_get_publish_returns_405(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)
        response = self.client.get(
            reverse('knowledge:document-publish', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 405)

    # --- UI: list shows disabled publish button when no version ---------------

    def test_list_shows_disabled_publish_when_no_version(self):
        """document_list must display 'Publier (aucune version)' for versionless docs."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)

        response = self.client.get(reverse('knowledge:document-list'))
        self.assertContains(response, 'Publier (aucune version)')

    def test_list_shows_active_publish_button_when_version_exists(self):
        """document_list must show a real submit button when a version exists."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.make_version(doc)
        self.client.force_login(self.doc_admin)

        response = self.client.get(reverse('knowledge:document-list'))
        # A form pointing to the publish URL must be present
        self.assertContains(
            response,
            f'action="/knowledge/documents/{doc.pk}/publish/"',
        )
        # No disabled indicator for this document
        content = response.content.decode()
        # The disabled span should not appear alongside a versioned doc
        # (it may appear for other versionless docs — check per-doc context)
        self.assertIn('vm-doc-button--success', content)

    # --- Deactivated / archived doc: download refused -----------------------

    def test_download_refused_after_deactivation(self):
        """After deactivation an ordinary user must get 404 on download."""
        doc = self.make_doc(status=Document.Status.INACTIVE)
        self.make_version(doc)
        self.client.force_login(self.student)

        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_download_refused_after_archiving(self):
        """After archiving an ordinary user must get 404 on download."""
        doc = self.make_doc(status=Document.Status.ARCHIVED)
        self.make_version(doc)
        self.client.force_login(self.student)

        response = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(response.status_code, 404)

    # --- URL bypass attempt -------------------------------------------------

    def test_direct_publish_url_without_version_keeps_draft(self):
        """Calling the publish URL directly without a version must not bypass the guard."""
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.doc_admin)

        # Direct POST — no form, no UI — simulates a bypass attempt
        self.client.post(reverse('knowledge:document-publish', args=[doc.pk]))

        doc.refresh_from_db()
        self.assertNotEqual(
            doc.status, Document.Status.ACTIVE,
            'Publish guard bypassed via direct URL POST without a version file',
        )


# ---------------------------------------------------------------------------
# 8. Cross-field validation — access level constraints
# ---------------------------------------------------------------------------

class DocumentCreateValidationTests(DocumentManagementFixtures):
    """Tests for the cross-field validation rules added to DocumentCreateForm.

    Rules under test:
    - PRIVATE without owner  -> rejected, form re-displayed with error on owner field
    - PRIVATE with owner     -> accepted, document created as draft
    - GROUP without groups   -> rejected, form re-displayed with error on allowed_groups
    - GROUP with groups      -> accepted, document created as draft
    - STUDENT without groups -> accepted (no constraint)
    - STAFF without groups   -> accepted (no constraint)
    - ADMIN without groups   -> accepted (no constraint)
    """

    def _post_create(self, data):
        self.client.force_login(self.doc_admin)
        return self.client.post(reverse('knowledge:document-create'), data)

    def _base_data(self, access_level, **overrides):
        data = {
            'title': f'Validation test — {access_level}',
            'description': '',
            'category': self.category.pk,
            'access_level': access_level,
        }
        data.update(overrides)
        return data

    # --- PRIVATE scope -------------------------------------------------------

    def test_private_without_owner_is_rejected(self):
        """PRIVATE without owner: form invalid, document not created."""
        r = self._post_create(self._base_data('private'))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(
            Document.objects.filter(title='Validation test — private').exists()
        )

    def test_private_without_owner_shows_field_error(self):
        """PRIVATE without owner: 'owner' field error is present in response."""
        r = self._post_create(self._base_data('private'))
        self.assertContains(r, 'propri\u00e9taire')   # 'propriétaire' in error msg

    def test_private_without_owner_status_unchanged(self):
        """No document must be created; in particular no active document."""
        self._post_create(self._base_data('private'))
        self.assertFalse(Document.objects.filter(access_level='private').exists())

    def test_private_with_owner_is_accepted(self):
        """PRIVATE with owner: document created as draft."""
        r = self._post_create(self._base_data('private', owner=self.doc_admin.pk))
        self.assertRedirects(r, reverse('knowledge:document-list'))
        doc = Document.objects.get(title='Validation test — private')
        self.assertEqual(doc.status, Document.Status.DRAFT)
        self.assertEqual(doc.owner, self.doc_admin)

    def test_private_with_owner_audit_created(self):
        """Successful PRIVATE creation must produce an audit event."""
        self._post_create(self._base_data('private', owner=self.doc_admin.pk))
        doc = Document.objects.get(title='Validation test — private')
        self.assertTrue(
            DocumentAccessAudit.objects.filter(document=doc, action='create').exists()
        )

    # --- GROUP scope ---------------------------------------------------------

    def test_group_without_groups_is_rejected(self):
        """GROUP without allowed_groups: form invalid, document not created."""
        r = self._post_create(self._base_data('group'))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(
            Document.objects.filter(title='Validation test — group').exists()
        )

    def test_group_without_groups_shows_field_error(self):
        """GROUP without allowed_groups: error on allowed_groups field."""
        r = self._post_create(self._base_data('group'))
        self.assertContains(r, 'groupe autoris\u00e9')   # 'groupe autorisé' in msg

    def test_group_without_groups_status_unchanged(self):
        """No document must be created when GROUP validation fails."""
        self._post_create(self._base_data('group'))
        self.assertFalse(Document.objects.filter(access_level='group').exists())

    def test_group_with_groups_is_accepted(self):
        """GROUP with at least one allowed_group: document created as draft."""
        r = self._post_create(
            self._base_data('group', allowed_groups=[self.student_group.pk])
        )
        self.assertRedirects(r, reverse('knowledge:document-list'))
        doc = Document.objects.get(title='Validation test — group')
        self.assertEqual(doc.status, Document.Status.DRAFT)
        self.assertIn(self.student_group, doc.allowed_groups.all())

    def test_group_with_groups_audit_created(self):
        """Successful GROUP creation must produce an audit event."""
        self._post_create(
            self._base_data('group', allowed_groups=[self.student_group.pk])
        )
        doc = Document.objects.get(title='Validation test — group')
        self.assertTrue(
            DocumentAccessAudit.objects.filter(document=doc, action='create').exists()
        )

    # --- Scopes that do not require owner or groups --------------------------

    def test_student_without_groups_is_accepted(self):
        """STUDENT scope: owner and groups are optional."""
        r = self._post_create(self._base_data('student'))
        self.assertRedirects(r, reverse('knowledge:document-list'))
        self.assertTrue(
            Document.objects.filter(title='Validation test — student').exists()
        )

    def test_staff_without_groups_is_accepted(self):
        """STAFF scope: owner and groups are optional."""
        r = self._post_create(self._base_data('staff'))
        self.assertRedirects(r, reverse('knowledge:document-list'))
        self.assertTrue(
            Document.objects.filter(title='Validation test — staff').exists()
        )

    def test_admin_scope_without_groups_is_accepted(self):
        """ADMIN scope: owner and groups are optional."""
        r = self._post_create(self._base_data('admin'))
        self.assertRedirects(r, reverse('knowledge:document-list'))
        self.assertTrue(
            Document.objects.filter(title='Validation test — admin').exists()
        )

    # --- Role gate -----------------------------------------------------------

    def test_non_admin_create_post_rejected(self):
        """Ordinary users must be rejected on POST create."""
        self.client.force_login(self.student)
        r = self.client.post(
            reverse('knowledge:document-create'),
            self._base_data('student'),
        )
        self.assertEqual(r.status_code, 403)
        self.assertFalse(
            Document.objects.filter(title='Validation test — student').exists()
        )

    def test_is_staff_only_create_post_rejected(self):
        """is_staff alone (no document-admin group) must be rejected."""
        is_staff_only = User.objects.create_user(
            username='tv_is_staff_only_v', password='pass-1234', is_staff=True
        )
        self.client.force_login(is_staff_only)
        r = self.client.post(
            reverse('knowledge:document-create'),
            self._base_data('student'),
        )
        self.assertEqual(r.status_code, 403)


# ---------------------------------------------------------------------------
# 9. File upload — magic bytes validation
# ---------------------------------------------------------------------------

@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class DocumentUploadMagicBytesTests(DocumentManagementFixtures):
    """Tests for the magic-byte validation added to DocumentVersionUploadForm."""

    def _post_upload(self, doc, file_obj):
        self.client.force_login(self.doc_admin)
        return self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]),
            {'file': file_obj},
        )

    # --- TXT -----------------------------------------------------------------

    def test_valid_txt_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        f = SimpleUploadedFile('doc.txt', b'Hello world', content_type='text/plain')
        r = self._post_upload(doc, f)
        self.assertRedirects(r, reverse('knowledge:document-list'))
        self.assertEqual(doc.versions.count(), 1)

    def test_file_smaller_than_limit_is_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from knowledge.views import MAX_DOCUMENT_UPLOAD_BYTES

        doc = self.make_doc(status=Document.Status.DRAFT)
        response = self._post_upload(
            doc,
            SimpleUploadedFile(
                'under-limit.txt',
                b'a' * (MAX_DOCUMENT_UPLOAD_BYTES - 1),
                content_type='text/plain',
            ),
        )

        self.assertRedirects(response, reverse('knowledge:document-list'))
        self.assertEqual(doc.versions.count(), 1)

    def test_file_at_limit_is_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from knowledge.views import MAX_DOCUMENT_UPLOAD_BYTES

        doc = self.make_doc(status=Document.Status.DRAFT)
        response = self._post_upload(
            doc,
            SimpleUploadedFile(
                'at-limit.txt',
                b'a' * MAX_DOCUMENT_UPLOAD_BYTES,
                content_type='text/plain',
            ),
        )

        self.assertRedirects(response, reverse('knowledge:document-list'))
        self.assertEqual(doc.versions.count(), 1)

    def test_file_above_limit_is_rejected_without_creating_version(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from knowledge.views import MAX_DOCUMENT_UPLOAD_BYTES

        doc = self.make_doc(status=Document.Status.DRAFT)
        media_root = Path(settings.MEDIA_ROOT)
        files_before = {
            path.relative_to(media_root)
            for path in media_root.rglob('*')
            if path.is_file()
        }
        response = self._post_upload(
            doc,
            SimpleUploadedFile(
                'over-limit.txt',
                b'a' * (MAX_DOCUMENT_UPLOAD_BYTES + 1),
                content_type='text/plain',
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Le fichier dépasse la taille maximale autorisée (10 Mio).',
        )
        self.assertEqual(doc.versions.count(), 0)

        files_after = {
            path.relative_to(media_root)
            for path in media_root.rglob('*')
            if path.is_file()
        }
        self.assertEqual(files_after, files_before)

    def test_non_utf8_txt_rejected(self):
        """A .txt file with non-UTF-8 bytes must be rejected by the magic check."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        # Latin-1 byte that is invalid UTF-8
        f = SimpleUploadedFile('bad.txt', b'\xff\xfe binary content', content_type='text/plain')
        r = self._post_upload(doc, f)
        self.assertEqual(r.status_code, 200)   # form re-displayed
        self.assertEqual(doc.versions.count(), 0)

    # --- PDF -----------------------------------------------------------------

    def test_valid_pdf_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        # Minimal valid PDF header
        content = b'%PDF-1.4\n%%EOF'
        f = SimpleUploadedFile('doc.pdf', content, content_type='application/pdf')
        r = self._post_upload(doc, f)
        self.assertRedirects(r, reverse('knowledge:document-list'))
        self.assertEqual(doc.versions.count(), 1)

    def test_pdf_wrong_magic_rejected(self):
        """A .pdf file without the %PDF- header must be rejected."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        f = SimpleUploadedFile('fake.pdf', b'Not a PDF file at all', content_type='application/pdf')
        r = self._post_upload(doc, f)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(doc.versions.count(), 0)

    def test_txt_renamed_as_pdf_rejected(self):
        """A plain-text file with .pdf extension must be rejected by magic check."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        f = SimpleUploadedFile('trick.pdf', b'Hello I am text', content_type='application/pdf')
        r = self._post_upload(doc, f)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(doc.versions.count(), 0)

    # --- DOCX ----------------------------------------------------------------

    def test_valid_docx_accepted(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        # Minimal ZIP/DOCX magic header (PK\x03\x04) followed by dummy content
        content = b'PK\x03\x04' + b'\x00' * 100
        f = SimpleUploadedFile('doc.docx', content,
                               content_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')
        r = self._post_upload(doc, f)
        self.assertRedirects(r, reverse('knowledge:document-list'))
        self.assertEqual(doc.versions.count(), 1)

    def test_docx_wrong_magic_rejected(self):
        """A .docx file without the PK\\x03\\x04 header must be rejected."""
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        f = SimpleUploadedFile('fake.docx', b'Not a zip file at all', content_type='application/octet-stream')
        r = self._post_upload(doc, f)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(doc.versions.count(), 0)

    # --- Wrong extension still rejected -------------------------------------

    def test_exe_extension_rejected(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        doc = self.make_doc(status=Document.Status.DRAFT)
        f = SimpleUploadedFile('malware.exe', b'MZ\x90\x00', content_type='application/octet-stream')
        r = self._post_upload(doc, f)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(doc.versions.count(), 0)

    # --- ACL: access and download still protected ----------------------------

    def test_non_admin_cannot_upload(self):
        doc = self.make_doc(status=Document.Status.DRAFT)
        self.client.force_login(self.student)
        from django.core.files.uploadedfile import SimpleUploadedFile
        f = SimpleUploadedFile('doc.txt', b'hello', content_type='text/plain')
        r = self.client.post(
            reverse('knowledge:document-upload', args=[doc.pk]),
            {'file': f},
        )
        self.assertEqual(r.status_code, 403)
        self.assertEqual(doc.versions.count(), 0)

    def test_download_requires_acl_after_valid_upload(self):
        """A successfully uploaded file is still gated by ACL on download."""
        doc = self.make_doc(
            access_level=Document.AccessLevel.STAFF,
            status=Document.Status.ACTIVE,
        )
        self.make_version(doc)
        self.client.force_login(self.student)   # student cannot access STAFF doc
        r = self.client.get(
            reverse('knowledge:document-download', args=[doc.pk])
        )
        self.assertEqual(r.status_code, 404)
