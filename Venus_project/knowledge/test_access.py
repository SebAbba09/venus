from django.contrib import admin
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase
from django.urls import reverse

from users.models import User

from .access import (
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    authorized_chunks_for_retrieval,
    can_manage_document,
    can_view_document,
    is_document_administrator,
    visible_documents_for_user,
)
from .admin import DocumentAdmin
from .models import Category, Document, DocumentAccessAudit, DocumentChunk, DocumentVersion


class DocumentAccessTests(TestCase):
    def setUp(self):
        self.student_group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        self.staff_group, _ = Group.objects.get_or_create(name=STAFF_GROUP)
        self.admin_group, _ = Group.objects.get_or_create(name=DOCUMENT_ADMIN_GROUP)
        self.student = User.objects.create_user(username='access_student', password='test-pass-123')
        self.staff = User.objects.create_user(username='access_staff', password='test-pass-123')
        self.document_admin = User.objects.create_user(
            username='access_document_admin',
            password='test-pass-123',
            is_staff=True,
        )
        self.is_staff_only = User.objects.create_user(
            username='access_is_staff_only',
            password='test-pass-123',
            is_staff=True,
        )
        self.other_user = User.objects.create_user(username='access_other', password='test-pass-123')
        self.student.groups.add(self.student_group)
        self.staff.groups.add(self.staff_group)
        self.document_admin.groups.add(self.admin_group)
        self.category = Category.objects.create(
            name='DEMO - Access policy',
            slug='demo-access-policy',
        )

    def make_document(self, access_level, status=Document.Status.ACTIVE, **kwargs):
        return Document.objects.create(
            title=f'DEMO - {access_level} - {status}',
            category=self.category,
            access_level=access_level,
            status=status,
            **kwargs,
        )

    def test_student_scope_is_available_to_students_and_staff_only_when_active(self):
        active = self.make_document(Document.AccessLevel.STUDENT)
        draft = self.make_document(
            Document.AccessLevel.STUDENT,
            status=Document.Status.DRAFT,
        )

        self.assertTrue(can_view_document(self.student, active))
        self.assertTrue(can_view_document(self.staff, active))
        self.assertFalse(can_view_document(self.other_user, active))
        self.assertFalse(can_view_document(self.student, draft))
        self.assertNotIn(draft, visible_documents_for_user(self.student))

    def test_staff_scope_excludes_students_and_users_with_only_is_staff(self):
        document = self.make_document(Document.AccessLevel.STAFF)

        self.assertTrue(can_view_document(self.staff, document))
        self.assertFalse(can_view_document(self.student, document))
        self.assertFalse(can_view_document(self.is_staff_only, document))

    def test_admin_scope_is_for_document_administrators_not_is_staff(self):
        document = self.make_document(Document.AccessLevel.ADMIN)

        self.assertTrue(can_view_document(self.document_admin, document))
        self.assertTrue(can_manage_document(self.document_admin, document))
        self.assertFalse(can_view_document(self.is_staff_only, document))
        self.assertFalse(can_manage_document(self.is_staff_only, document))

    def test_superuser_without_document_admin_group_does_not_get_business_role(self):
        superuser = User.objects.create_superuser(
            username='access_maintenance_superuser',
            password='test-pass-123',
        )
        document = self.make_document(Document.AccessLevel.ADMIN)

        self.assertTrue(superuser.is_superuser)
        self.assertFalse(superuser.groups.filter(name=DOCUMENT_ADMIN_GROUP).exists())
        self.assertFalse(is_document_administrator(superuser))
        self.assertFalse(can_manage_document(superuser, document))
        self.assertFalse(can_view_document(superuser, document))
        self.assertFalse(
            visible_documents_for_user(superuser).filter(pk=document.pk).exists()
        )

    def test_private_scope_uses_owner_not_created_by(self):
        document = self.make_document(
            Document.AccessLevel.PRIVATE,
            owner=self.student,
            created_by=self.other_user,
        )

        self.assertTrue(can_view_document(self.student, document))
        self.assertFalse(can_view_document(self.other_user, document))
        # Confidentiality rule: no exception for document administrators.
        self.assertFalse(can_view_document(self.document_admin, document))
        self.assertEqual(document.created_by, self.other_user)
        self.assertEqual(document.owner, self.student)

    def test_group_scope_requires_explicit_membership_and_group_assignment(self):
        group = Group.objects.create(name='DEMO - restricted readers')
        document = self.make_document(Document.AccessLevel.GROUP)
        document.allowed_groups.add(group)
        self.student.groups.add(group)

        self.assertTrue(can_view_document(self.student, document))
        self.assertFalse(can_view_document(self.staff, document))
        self.assertTrue(can_view_document(self.document_admin, document))

    def test_group_scope_without_associated_group_is_denied(self):
        document = self.make_document(Document.AccessLevel.GROUP)

        self.assertFalse(can_view_document(self.student, document))
        self.assertFalse(visible_documents_for_user(self.student).filter(pk=document.pk).exists())

    def test_visible_queryset_applies_all_scopes_before_returning_documents(self):
        student_document = self.make_document(Document.AccessLevel.STUDENT)
        private_document = self.make_document(
            Document.AccessLevel.PRIVATE,
            owner=self.student,
        )
        staff_document = self.make_document(Document.AccessLevel.STAFF)
        self.make_document(Document.AccessLevel.ADMIN)

        visible_ids = set(
            visible_documents_for_user(self.student).values_list('pk', flat=True)
        )

        self.assertEqual(visible_ids, {student_document.pk, private_document.pk})
        self.assertNotIn(staff_document.pk, visible_ids)

    def test_non_active_documents_are_hidden_from_users_but_manageable_by_admin(self):
        for status in (
            Document.Status.DRAFT,
            Document.Status.INACTIVE,
            Document.Status.ARCHIVED,
        ):
            with self.subTest(status=status):
                document = self.make_document(
                    Document.AccessLevel.STUDENT,
                    status=status,
                )
                self.assertFalse(can_view_document(self.student, document))
                self.assertFalse(
                    visible_documents_for_user(self.student).filter(pk=document.pk).exists()
                )
                self.assertTrue(can_view_document(self.document_admin, document))
                self.assertTrue(can_manage_document(self.document_admin, document))

    def test_anonymous_users_cannot_view_or_list_documents(self):
        document = self.make_document(Document.AccessLevel.STUDENT)

        self.assertFalse(can_view_document(None, document))
        self.assertFalse(visible_documents_for_user(None).exists())

    def test_direct_access_returns_404_and_records_denial(self):
        document = self.make_document(
            Document.AccessLevel.PRIVATE,
            owner=self.student,
        )
        self.client.force_login(self.other_user)

        response = self.client.get(
            reverse('knowledge:document-detail', args=[document.pk])
        )

        self.assertEqual(response.status_code, 404)
        event = DocumentAccessAudit.objects.get(document=document)
        self.assertEqual(event.user, self.other_user)
        self.assertEqual(event.action, 'view')
        self.assertEqual(event.result, DocumentAccessAudit.Result.DENIED)

    def test_direct_access_to_missing_document_returns_404(self):
        self.client.force_login(self.student)

        response = self.client.get(
            reverse('knowledge:document-detail', args=[999999])
        )

        self.assertEqual(response.status_code, 404)
        event = DocumentAccessAudit.objects.get(document=None)
        self.assertEqual(event.result, DocumentAccessAudit.Result.DENIED)

    def test_anonymous_direct_access_returns_404_and_records_denial(self):
        document = self.make_document(Document.AccessLevel.STUDENT)

        response = self.client.get(
            reverse('knowledge:document-detail', args=[document.pk])
        )

        self.assertEqual(response.status_code, 404)
        event = DocumentAccessAudit.objects.get(document=document)
        self.assertIsNone(event.user)
        self.assertEqual(event.result, DocumentAccessAudit.Result.DENIED)

    def test_authorized_direct_access_returns_only_document_metadata(self):
        document = self.make_document(Document.AccessLevel.STUDENT)
        self.client.force_login(self.student)

        response = self.client.get(
            reverse('knowledge:document-detail', args=[document.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'id': document.pk, 'title': document.title})
        self.assertTrue(
            DocumentAccessAudit.objects.filter(
                user=self.student,
                document=document,
                result=DocumentAccessAudit.Result.ALLOWED,
            ).exists()
        )

    def test_document_admin_permissions_do_not_follow_is_staff_alone(self):
        model_admin = DocumentAdmin(Document, admin.site)
        request = RequestFactory().get('/admin/knowledge/document/')
        request.user = self.is_staff_only

        self.assertFalse(model_admin.has_module_permission(request))
        self.assertFalse(model_admin.get_queryset(request).exists())
        self.assertFalse(model_admin.has_delete_permission(request))

    def test_document_admin_group_can_manage_but_cannot_physically_delete(self):
        model_admin = DocumentAdmin(Document, admin.site)
        request = RequestFactory().get('/admin/knowledge/document/')
        request.user = self.document_admin
        document = self.make_document(Document.AccessLevel.STUDENT)

        self.assertTrue(model_admin.has_module_permission(request))
        self.assertTrue(model_admin.has_change_permission(request, document))
        self.assertFalse(model_admin.has_delete_permission(request, document))
        self.assertTrue(model_admin.get_queryset(request).filter(pk=document.pk).exists())

    def test_document_admin_can_archive_and_action_is_audited(self):
        model_admin = DocumentAdmin(Document, admin.site)
        request = RequestFactory().post('/admin/knowledge/document/')
        request.user = self.document_admin
        document = self.make_document(Document.AccessLevel.STUDENT)

        model_admin.archive_documents(request, Document.objects.filter(pk=document.pk))

        document.refresh_from_db()
        event = DocumentAccessAudit.objects.get(document=document)
        self.assertEqual(document.status, Document.Status.ARCHIVED)
        self.assertEqual(event.user, self.document_admin)
        self.assertEqual(event.action, 'archive')
        self.assertEqual(event.result, DocumentAccessAudit.Result.ALLOWED)


class AuthorizedChunksForRetrievalTests(TestCase):
    """Tests for the authorized_chunks_for_retrieval security boundary.

    Each test creates only in-memory test data inside the test transaction and
    verifies that the queryset returned matches exactly the expected set of
    chunks — no more, no less.  No persistent data is created outside the test
    database.
    """

    def setUp(self):
        self.student_group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        self.staff_group, _ = Group.objects.get_or_create(name=STAFF_GROUP)
        self.admin_group, _ = Group.objects.get_or_create(name=DOCUMENT_ADMIN_GROUP)

        self.student = User.objects.create_user(username='chunks_student', password='test-pass-123')
        self.staff = User.objects.create_user(username='chunks_staff', password='test-pass-123')
        self.document_admin = User.objects.create_user(
            username='chunks_doc_admin', password='test-pass-123'
        )
        self.other_user = User.objects.create_user(username='chunks_other', password='test-pass-123')
        self.owner = User.objects.create_user(username='chunks_owner', password='test-pass-123')

        self.student.groups.add(self.student_group)
        self.staff.groups.add(self.staff_group)
        self.document_admin.groups.add(self.admin_group)

        self.category = Category.objects.create(
            name='DEMO - Chunks',
            slug='demo-chunks',
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def make_document(self, access_level, status=Document.Status.ACTIVE, **kwargs):
        return Document.objects.create(
            title=f'DEMO - chunk - {access_level} - {status}',
            category=self.category,
            access_level=access_level,
            status=status,
            **kwargs,
        )

    def make_version(self, document, version_number=1):
        import io
        from django.core.files.base import ContentFile
        return DocumentVersion.objects.create(
            document=document,
            version_number=version_number,
            file=ContentFile(b'dummy content', name=f'doc_{document.pk}_v{version_number}.txt'),
            original_filename=f'doc_v{version_number}.txt',
        )

    def make_chunk(self, version, chunk_index=0, content='Test chunk content.'):
        return DocumentChunk.objects.create(
            document_version=version,
            chunk_index=chunk_index,
            content=content,
        )

    def chunk_ids(self, user, **kwargs):
        return set(
            authorized_chunks_for_retrieval(user, **kwargs)
            .values_list('pk', flat=True)
        )

    # ------------------------------------------------------------------
    # Tests
    # ------------------------------------------------------------------

    def test_student_can_retrieve_chunks_from_active_student_document(self):
        """Un étudiant obtient les chunks d'un document student actif."""
        doc = self.make_document(Document.AccessLevel.STUDENT)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        self.assertIn(chunk.pk, self.chunk_ids(self.student))

    def test_staff_can_retrieve_chunks_from_student_and_staff_documents(self):
        """Le personnel obtient les chunks des documents student et staff actifs."""
        student_doc = self.make_document(Document.AccessLevel.STUDENT)
        staff_doc = self.make_document(Document.AccessLevel.STAFF)
        v_student = self.make_version(student_doc)
        v_staff = self.make_version(staff_doc)
        c_student = self.make_chunk(v_student, chunk_index=0)
        c_staff = self.make_chunk(v_staff, chunk_index=0)

        ids = self.chunk_ids(self.staff)
        self.assertIn(c_student.pk, ids)
        self.assertIn(c_staff.pk, ids)

    def test_student_cannot_retrieve_chunks_from_staff_document(self):
        """Un étudiant ne voit pas les chunks d'un document staff."""
        doc = self.make_document(Document.AccessLevel.STAFF)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        self.assertNotIn(chunk.pk, self.chunk_ids(self.student))

    def test_user_outside_group_cannot_retrieve_chunks(self):
        """Un utilisateur sans groupe métier ne voit aucun chunk."""
        doc = self.make_document(Document.AccessLevel.STUDENT)
        version = self.make_version(doc)
        self.make_chunk(version)

        self.assertEqual(self.chunk_ids(self.other_user), set())

    def test_owner_can_retrieve_chunks_from_private_document(self):
        """Le propriétaire d'un document private accède à ses chunks."""
        doc = self.make_document(Document.AccessLevel.PRIVATE, owner=self.owner)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        self.assertIn(chunk.pk, self.chunk_ids(self.owner))

    def test_non_owner_cannot_retrieve_chunks_from_private_document(self):
        """Un autre utilisateur ne voit pas les chunks d'un document private."""
        doc = self.make_document(Document.AccessLevel.PRIVATE, owner=self.owner)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        self.assertNotIn(chunk.pk, self.chunk_ids(self.student))
        self.assertNotIn(chunk.pk, self.chunk_ids(self.other_user))

    def test_group_member_can_retrieve_chunks_from_group_document(self):
        """Un membre du groupe autorisé voit les chunks d'un document group."""
        restricted = Group.objects.create(name='DEMO - chunk restricted')
        doc = self.make_document(Document.AccessLevel.GROUP)
        doc.allowed_groups.add(restricted)
        self.student.groups.add(restricted)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        self.assertIn(chunk.pk, self.chunk_ids(self.student))

    def test_non_group_member_cannot_retrieve_chunks_from_group_document(self):
        """Un utilisateur hors groupe ne voit pas les chunks d'un document group."""
        restricted = Group.objects.create(name='DEMO - chunk restricted 2')
        doc = self.make_document(Document.AccessLevel.GROUP)
        doc.allowed_groups.add(restricted)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        # self.staff n'appartient pas à restricted
        self.assertNotIn(chunk.pk, self.chunk_ids(self.staff))

    def test_group_document_without_associated_group_yields_no_chunks(self):
        """Un document group sans groupe associé n'expose aucun chunk."""
        doc = self.make_document(Document.AccessLevel.GROUP)
        version = self.make_version(doc)
        self.make_chunk(version)

        self.assertNotIn(doc.pk, self.chunk_ids(self.student))
        self.assertEqual(
            authorized_chunks_for_retrieval(self.student)
            .filter(document_version__document=doc)
            .count(),
            0,
        )

    def test_non_active_documents_are_excluded_from_retrieval(self):
        """Les documents draft, inactive et archived n'exposent aucun chunk."""
        for status in (
            Document.Status.DRAFT,
            Document.Status.INACTIVE,
            Document.Status.ARCHIVED,
        ):
            with self.subTest(status=status):
                doc = self.make_document(Document.AccessLevel.STUDENT, status=status)
                version = self.make_version(doc)
                chunk = self.make_chunk(version)

                self.assertNotIn(chunk.pk, self.chunk_ids(self.student))
                # L'admin documentaire gère ces docs mais ne les expose pas au retrieval
                self.assertNotIn(chunk.pk, self.chunk_ids(self.document_admin))

    def test_only_current_version_chunks_are_returned(self):
        """Les chunks d'une ancienne version sont exclus quand une version plus récente existe."""
        doc = self.make_document(Document.AccessLevel.STUDENT)
        old_version = self.make_version(doc, version_number=1)
        new_version = self.make_version(doc, version_number=2)
        old_chunk = self.make_chunk(old_version, chunk_index=0, content='old version chunk')
        new_chunk = self.make_chunk(new_version, chunk_index=0, content='new version chunk')

        ids = self.chunk_ids(self.student)
        self.assertIn(new_chunk.pk, ids)
        self.assertNotIn(old_chunk.pk, ids)

    def test_active_document_without_chunks_yields_empty_queryset(self):
        """Un document actif sans aucun chunk retourne un queryset vide — pas d'élargissement."""
        doc = self.make_document(Document.AccessLevel.STUDENT)
        self.make_version(doc)  # version sans chunk

        qs = authorized_chunks_for_retrieval(self.student).filter(
            document_version__document=doc
        )
        self.assertEqual(qs.count(), 0)

    def test_anonymous_user_receives_empty_queryset(self):
        """Un utilisateur anonyme reçoit un queryset vide."""
        doc = self.make_document(Document.AccessLevel.STUDENT)
        version = self.make_version(doc)
        self.make_chunk(version)

        self.assertEqual(self.chunk_ids(None), set())
        self.assertFalse(authorized_chunks_for_retrieval(None).exists())

    def test_document_admin_sees_only_active_document_chunks(self):
        """L'administrateur documentaire accède aux chunks actifs mais jamais aux non-actifs."""
        active_doc = self.make_document(Document.AccessLevel.STUDENT)
        draft_doc = self.make_document(
            Document.AccessLevel.STUDENT, status=Document.Status.DRAFT
        )
        v_active = self.make_version(active_doc)
        v_draft = self.make_version(draft_doc)
        chunk_active = self.make_chunk(v_active, chunk_index=0)
        chunk_draft = self.make_chunk(v_draft, chunk_index=0)

        ids = self.chunk_ids(self.document_admin)
        self.assertIn(chunk_active.pk, ids)
        self.assertNotIn(chunk_draft.pk, ids)

    def test_embedding_space_parameter_is_accepted_without_effect(self):
        """embedding_space peut être passé sans erreur ; pas d'effet tant qu'aucun modèle n'est choisi."""
        doc = self.make_document(Document.AccessLevel.STUDENT)
        version = self.make_version(doc)
        chunk = self.make_chunk(version)

        ids_without = self.chunk_ids(self.student)
        ids_with = self.chunk_ids(self.student, embedding_space='gte-multilingual')
        self.assertEqual(ids_without, ids_with)
        self.assertIn(chunk.pk, ids_with)
