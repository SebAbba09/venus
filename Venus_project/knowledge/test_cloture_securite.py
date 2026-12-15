"""Closure V2 tests: confidentiality of private documents and publication
controls.  Scenario ids S-xx refer to PLAN_TESTS_CIBLES_V2.md.
SQLite-compatible (the PostgreSQL chat scenarios S-25/S-26 live in
knowledge/test_e2e_rag.py).
"""
import shutil
import tempfile

from django.contrib import admin as django_admin
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from chat.models import Conversation, Message
from users.models import User

from .access import (
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    authorized_chunks_for_retrieval,
    can_view_document,
    visible_documents_for_user,
)
from .admin import DocumentAdmin, DocumentChunkAdmin, DocumentVersionAdmin
from .models import (
    Category,
    Document,
    DocumentAccessAudit,
    DocumentChunk,
    DocumentVersion,
)
from .publication import change_document_status

SECRET_TITLE = 'SECRET - dossier personnel owner'
SECRET_DESCRIPTION = 'Description confidentielle'
SECRET_CATEGORY = 'DEMO - Categorie confidentielle'
SECRET_FILENAME = 'secret-owner-file.txt'
SECRET_PASSAGE = 'Passage confidentiel unique zq7 du proprietaire.'


class _PrivacyFixtures(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp(prefix='venus-cloture-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.student_group, _ = Group.objects.get_or_create(name=STUDENT_GROUP)
        self.staff_group, _ = Group.objects.get_or_create(name=STAFF_GROUP)
        self.admin_group, _ = Group.objects.get_or_create(name=DOCUMENT_ADMIN_GROUP)

        self.owner = User.objects.create_user('cl_owner', password='pass-1234')
        self.owner.groups.add(self.student_group)
        self.other = User.objects.create_user('cl_other', password='pass-1234')
        self.other.groups.add(self.student_group)
        self.doc_admin = User.objects.create_user(
            'cl_doc_admin', password='pass-1234', is_staff=True,
        )
        self.doc_admin.groups.add(self.admin_group)
        self.operator = User.objects.create_user(
            'cl_operator', password='pass-1234', is_staff=True,
        )
        self.superuser = User.objects.create_superuser('cl_root', password='pass-1234')
        self.super_doc_admin = User.objects.create_superuser(
            'cl_root_docadmin', password='pass-1234',
        )
        self.super_doc_admin.groups.add(self.admin_group)

        self.secret_category = Category.objects.create(
            name=SECRET_CATEGORY, slug='demo-categorie-confidentielle',
        )
        self.category = Category.objects.create(name='DEMO - Cloture', slug='demo-cloture')
        self.private_doc = Document.objects.create(
            title=SECRET_TITLE,
            description=SECRET_DESCRIPTION,
            category=self.secret_category,
            access_level=Document.AccessLevel.PRIVATE,
            owner=self.owner,
            created_by=self.doc_admin,
            status=Document.Status.ACTIVE,
        )
        self.private_version = DocumentVersion.objects.create(
            document=self.private_doc,
            version_number=1,
            file=SimpleUploadedFile(SECRET_FILENAME, b'contenu prive'),
            original_filename=SECRET_FILENAME,
            uploaded_by=self.owner,
        )
        self.private_chunk = DocumentChunk.objects.create(
            document_version=self.private_version,
            chunk_index=0,
            content=SECRET_PASSAGE,
        )

    def non_owner_profiles(self):
        return {
            'other_user': self.other,
            'document_admin': self.doc_admin,
            'technical_operator': self.operator,
            'superuser': self.superuser,
            'superuser_document_admin': self.super_doc_admin,
        }

    def assert_no_secret(self, text):
        for secret in (SECRET_TITLE, SECRET_DESCRIPTION, SECRET_CATEGORY,
                       SECRET_FILENAME, SECRET_PASSAGE):
            self.assertNotIn(secret, text)


class PrivateDocumentAclMatrixTests(_PrivacyFixtures):
    """S-01 to S-06."""

    def test_s01_owner_keeps_full_access(self):
        self.assertTrue(can_view_document(self.owner, self.private_doc))
        self.assertIn(self.private_doc, visible_documents_for_user(self.owner))
        self.assertIn(
            self.private_chunk.pk,
            set(authorized_chunks_for_retrieval(self.owner).values_list('pk', flat=True)),
        )

    def test_s02_no_other_profile_gets_any_access(self):
        for name, user in self.non_owner_profiles().items():
            with self.subTest(profile=name):
                self.assertFalse(can_view_document(user, self.private_doc))
                self.assertNotIn(self.private_doc, visible_documents_for_user(user))
                self.assertNotIn(
                    self.private_chunk.pk,
                    set(authorized_chunks_for_retrieval(user).values_list('pk', flat=True)),
                )

    def test_s03_anonymous_gets_nothing(self):
        self.assertFalse(can_view_document(None, self.private_doc))
        self.assertFalse(authorized_chunks_for_retrieval(None).exists())

    def test_s04_private_without_owner_is_readable_by_nobody(self):
        orphan = Document.objects.create(
            title='DEMO - orphan private', category=self.category,
            access_level=Document.AccessLevel.PRIVATE, owner=None,
            status=Document.Status.ACTIVE,
        )
        for user in (self.owner, self.doc_admin, self.super_doc_admin):
            with self.subTest(user=user.username):
                self.assertFalse(can_view_document(user, orphan))
                self.assertNotIn(orphan, visible_documents_for_user(user))

    def test_s05_document_admin_still_sees_shared_documents(self):
        for level in (Document.AccessLevel.STUDENT, Document.AccessLevel.STAFF,
                      Document.AccessLevel.ADMIN):
            with self.subTest(level=level):
                doc = Document.objects.create(
                    title=f'DEMO - shared {level}', category=self.category,
                    access_level=level, status=Document.Status.ACTIVE,
                )
                self.assertTrue(can_view_document(self.doc_admin, doc))
                self.assertIn(doc, visible_documents_for_user(self.doc_admin))

    def test_s06_document_admin_keeps_own_private_document(self):
        own = Document.objects.create(
            title='DEMO - admin own private', category=self.category,
            access_level=Document.AccessLevel.PRIVATE, owner=self.doc_admin,
            status=Document.Status.DRAFT,
        )
        self.assertTrue(can_view_document(self.doc_admin, own))


class PrivateDocumentHttpTests(_PrivacyFixtures):
    """S-07 to S-13."""

    def test_s07_detail_and_download_return_404_for_every_non_owner(self):
        for name, user in self.non_owner_profiles().items():
            with self.subTest(profile=name):
                self.client.force_login(user)
                for route in ('knowledge:document-detail', 'knowledge:document-download'):
                    response = self.client.get(reverse(route, args=[self.private_doc.pk]))
                    self.assertEqual(response.status_code, 404)
                    self.assertNotIn(SECRET_TITLE, response.content.decode(errors='ignore'))

    def test_s08_owner_can_read_metadata_and_download(self):
        self.client.force_login(self.owner)
        detail = self.client.get(reverse('knowledge:document-detail', args=[self.private_doc.pk]))
        self.assertEqual(detail.json(), {'id': self.private_doc.pk, 'title': SECRET_TITLE})
        download = self.client.get(reverse('knowledge:document-download', args=[self.private_doc.pk]))
        self.assertEqual(download.status_code, 200)

    def test_s09_denials_are_audited(self):
        self.client.force_login(self.doc_admin)
        self.client.get(reverse('knowledge:document-download', args=[self.private_doc.pk]))
        event = DocumentAccessAudit.objects.get(
            user=self.doc_admin, document=self.private_doc, action='download',
        )
        self.assertEqual(event.result, DocumentAccessAudit.Result.DENIED)

    def test_s10_management_list_shows_a_neutral_row_only(self):
        Document.objects.create(title='AAA - shared', category=self.category,
                                access_level='student', status='active')
        Document.objects.create(title='ZZZ - shared', category=self.category,
                                access_level='student', status='active')
        for user in (self.doc_admin, self.super_doc_admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                content = self.client.get(reverse('knowledge:document-list')).content.decode()
                label = f'Document privé #{self.private_doc.pk}'
                self.assertIn(label, content)
                self.assert_no_secret(content)
                self.assertNotIn(self.owner.username, content)
                self.assertNotIn(
                    reverse('knowledge:document-download', args=[self.private_doc.pk]),
                    content,
                )
                # masked rows come after the others: no hint from title order
                self.assertGreater(content.index(label), content.index('ZZZ - shared'))
                # status management stays possible
                self.assertIn(
                    reverse('knowledge:document-archive', args=[self.private_doc.pk]),
                    content,
                )

    def test_s11_masked_upload_page_and_upload_still_possible(self):
        """A-01 (validated) and its five safeguards."""
        self.client.force_login(self.doc_admin)
        url = reverse('knowledge:document-upload', args=[self.private_doc.pk])
        download_url = reverse('knowledge:document-download', args=[self.private_doc.pk])
        page = self.client.get(url)
        content = page.content.decode()
        self.assertEqual(page.status_code, 200)
        # (2) nothing about title, owner, file names or existing content
        self.assert_no_secret(content)
        self.assertNotIn(self.owner.username, content)
        # (3) no way to consult or download the previous version
        self.assertNotIn(download_url, content)
        # (5) warning shown and confirmation requested before submitting
        self.assertIn('temporairement indisponible', content)
        # The upload still asks for confirmation: since 15/12/2026 through
        # data-confirm-message handled by static/js/venus-commun.js (the
        # Content-Security-Policy forbids inline onsubmit handlers).
        self.assertRegex(content, r'<form[^>]*data-confirm-message="[^"]+"')
        self.assertIn('js/venus-commun.js', content)
        # (4) the upload is journaled with identifiers only
        with self.assertLogs('knowledge.audit', level='INFO') as captured:
            response = self.client.post(
                url, {'file': SimpleUploadedFile('v2.txt', b'texte utf8')}, follow=True,
            )
        self.assertEqual(self.private_doc.versions.count(), 2)
        self.assert_no_secret(response.content.decode())
        self.assert_no_secret(' '.join(captured.output))
        self.assertNotIn('v2.txt', ' '.join(captured.output))
        self.assertTrue(any(
            'action=upload_version result=allowed' in line for line in captured.output
        ))
        self.assertTrue(DocumentAccessAudit.objects.filter(
            user=self.doc_admin, document=self.private_doc,
            action='upload_version', result=DocumentAccessAudit.Result.ALLOWED,
        ).exists())
        # (3) the new and previous versions stay unreadable for the admin
        self.assertEqual(self.client.get(download_url).status_code, 404)

    def test_s12_lifecycle_message_never_reveals_title(self):
        self.client.force_login(self.doc_admin)
        response = self.client.post(
            reverse('knowledge:document-archive', args=[self.private_doc.pk]), follow=True,
        )
        self.private_doc.refresh_from_db()
        self.assertEqual(self.private_doc.status, Document.Status.ARCHIVED)
        self.assert_no_secret(response.content.decode())

    def test_s13_private_document_for_third_party_has_a_complete_path(self):
        """D-S2 not retained: creation for a third party stays allowed, and
        the masked upload lets the document be fed and published.

        Since the Direction des études refocus (2026-12-07), a document
        created from the web form is an out-of-scope archive: published, but
        never readable by ordinary users, its owner included."""
        self.client.force_login(self.doc_admin)
        self.client.post(reverse('knowledge:document-create'), {
            'title': 'DEMO - private for other', 'description': '',
            'category': self.category.pk, 'access_level': 'private',
            'owner': self.owner.pk,
        })
        created = Document.objects.get(title='DEMO - private for other')
        self.assertEqual(created.owner, self.owner)
        self.client.post(
            reverse('knowledge:document-upload', args=[created.pk]),
            {'file': SimpleUploadedFile('third.txt', b'texte utf8')},
        )
        self.client.post(reverse('knowledge:document-publish', args=[created.pk]))
        created.refresh_from_db()
        self.assertEqual(created.status, Document.Status.ACTIVE)
        self.assertEqual(created.nature, Document.Nature.HORS_PERIMETRE)
        self.assertFalse(can_view_document(self.doc_admin, created))
        self.assertFalse(can_view_document(self.owner, created))


class PrivateDocumentDjangoAdminTests(_PrivacyFixtures):
    """S-14 to S-18."""

    def _request(self, user):
        request = RequestFactory().get('/admin/')
        request.user = user
        return request

    def test_s14_admin_querysets_exclude_foreign_private_rows(self):
        for admin_class, model, pk in (
            (DocumentAdmin, Document, self.private_doc.pk),
            (DocumentVersionAdmin, DocumentVersion, self.private_version.pk),
            (DocumentChunkAdmin, DocumentChunk, self.private_chunk.pk),
        ):
            for user in (self.doc_admin, self.super_doc_admin, self.superuser, self.operator):
                with self.subTest(admin=admin_class.__name__, user=user.username):
                    model_admin = admin_class(model, django_admin.site)
                    queryset = model_admin.get_queryset(self._request(user))
                    self.assertFalse(queryset.filter(pk=pk).exists())

    def test_s15_admin_change_url_and_search_do_not_leak(self):
        for user in (self.doc_admin, self.super_doc_admin):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                change = self.client.get(
                    reverse('admin:knowledge_document_change', args=[self.private_doc.pk]),
                    follow=True,
                )
                self.assert_no_secret(change.content.decode())
                for name in ('documentchunk', 'documentversion', 'document'):
                    search = self.client.get(
                        reverse(f'admin:knowledge_{name}_changelist'), {'q': 'zq7'},
                    )
                    self.assert_no_secret(search.content.decode())

    def test_s15b_category_filters_only_offer_accessible_categories(self):
        """S-15, option (a): RelatedOnlyFieldListFilter on the three admins.

        A category used only by another user's private document is never
        offered; categories of visible documents remain selectable.  Two
        visible categories are needed: Django hides a filter with one choice.
        """
        other_category = Category.objects.create(
            name='DEMO - Cloture bis', slug='demo-cloture-bis',
        )
        visible_categories = (self.category, other_category)
        for index, category in enumerate(visible_categories):
            shared = Document.objects.create(
                title=f'DEMO - shared visible {index}', category=category,
                access_level=Document.AccessLevel.STUDENT, status=Document.Status.ACTIVE,
            )
            version = DocumentVersion.objects.create(
                document=shared, version_number=1,
                file=SimpleUploadedFile(f'shared{index}.txt', b'public'),
                original_filename=f'shared{index}.txt',
            )
            DocumentChunk.objects.create(
                document_version=version, chunk_index=0, content='Passage public.',
            )
        lookups = {
            'document': 'category__id__exact',
            'documentversion': 'document__category__id__exact',
            'documentchunk': 'document_version__document__category__id__exact',
        }
        for user in (self.doc_admin, self.super_doc_admin):
            self.client.force_login(user)
            for name, lookup in lookups.items():
                with self.subTest(user=user.username, admin=name):
                    response = self.client.get(reverse(f'admin:knowledge_{name}_changelist'))
                    self.assertEqual(response.status_code, 200)
                    content = response.content.decode()
                    self.assert_no_secret(content)
                    self.assertNotIn(self.owner.username, content)
                    self.assertNotIn(f'{lookup}={self.secret_category.pk}"', content)
                    for category in visible_categories:
                        self.assertIn(category.name, content)
                        self.assertIn(f'{lookup}={category.pk}"', content)

    def test_s16_versions_and_chunks_are_read_only(self):
        request = self._request(self.doc_admin)
        for admin_class, model in ((DocumentVersionAdmin, DocumentVersion),
                                   (DocumentChunkAdmin, DocumentChunk)):
            with self.subTest(admin=admin_class.__name__):
                model_admin = admin_class(model, django_admin.site)
                self.assertFalse(model_admin.has_add_permission(request))
                self.assertFalse(model_admin.has_change_permission(request))

    def test_s17_audit_admin_masks_list_and_refuses_detail(self):
        self.client.force_login(self.other)
        self.client.get(reverse('knowledge:document-detail', args=[self.private_doc.pk]))
        event = DocumentAccessAudit.objects.get(user=self.other, document=self.private_doc)
        self.client.force_login(self.doc_admin)
        listing = self.client.get(reverse('admin:knowledge_documentaccessaudit_changelist'))
        content = listing.content.decode()
        self.assertEqual(listing.status_code, 200)
        self.assertIn(f'Document privé #{self.private_doc.pk}', content)
        self.assert_no_secret(content)
        self.assertNotIn(self.other.username, content)
        self.assertNotIn(self.owner.username, content)
        detail = self.client.get(
            reverse('admin:knowledge_documentaccessaudit_change', args=[event.pk]),
        )
        self.assertEqual(detail.status_code, 403)

    def test_s18_chat_messages_are_not_exposed_in_admin(self):
        conversation = Conversation.objects.create(user=self.owner)
        Message.objects.create(conversation=conversation, role='assistant', content=SECRET_PASSAGE)
        self.assertNotIn(Message, django_admin.site._registry)
        self.client.force_login(self.superuser)
        response = self.client.get(
            reverse('admin:chat_conversation_change', args=[conversation.pk]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECRET_PASSAGE, response.content.decode())


class PublicationControlTests(_PrivacyFixtures):
    """S-19 to S-24: one rule set (the historical web rules) for every channel."""

    def setUp(self):
        super().setUp()
        self.draft = Document.objects.create(
            title='DEMO - draft without version', category=self.category,
            access_level=Document.AccessLevel.STUDENT, status=Document.Status.DRAFT,
        )

    def _admin_request(self):
        request = RequestFactory().post('/admin/knowledge/document/')
        request.user = self.doc_admin
        return request

    def test_s19_admin_bulk_publish_applies_the_version_guard(self):
        model_admin = DocumentAdmin(Document, django_admin.site)
        model_admin.publish_documents(
            self._admin_request(), Document.objects.filter(pk=self.draft.pk),
        )
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, Document.Status.DRAFT)
        self.assertTrue(DocumentAccessAudit.objects.filter(
            document=self.draft, action='publish_refused_no_version',
            result=DocumentAccessAudit.Result.DENIED,
        ).exists())

    def test_s20_admin_change_form_cannot_set_status(self):
        self.client.force_login(self.doc_admin)
        self.client.post(
            reverse('admin:knowledge_document_change', args=[self.draft.pk]),
            {'title': self.draft.title, 'description': '', 'category': self.category.pk,
             'access_level': 'student', 'status': 'active', 'created_by': '', 'owner': ''},
        )
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, Document.Status.DRAFT)

    def test_s21_admin_add_form_always_creates_a_draft(self):
        self.client.force_login(self.doc_admin)
        self.client.post(reverse('admin:knowledge_document_add'), {
            'title': 'DEMO - admin add', 'description': '', 'category': self.category.pk,
            'access_level': 'student', 'status': 'active', 'created_by': '', 'owner': '',
        })
        self.assertEqual(
            Document.objects.get(title='DEMO - admin add').status, Document.Status.DRAFT,
        )

    def test_s22_admin_form_accepts_private_for_third_party_then_masks_it(self):
        """D-S2 not retained: same behaviour as the web form."""
        self.client.force_login(self.doc_admin)
        self.client.post(reverse('admin:knowledge_document_add'), {
            'title': 'DEMO - admin private other', 'description': '',
            'category': self.category.pk, 'access_level': 'private',
            'owner': self.owner.pk, 'created_by': '',
        })
        created = Document.objects.get(title='DEMO - admin private other')
        model_admin = DocumentAdmin(Document, django_admin.site)
        request = RequestFactory().get('/admin/')
        request.user = self.doc_admin
        self.assertFalse(model_admin.get_queryset(request).filter(pk=created.pk).exists())

    def test_s23_archived_document_can_still_be_republished(self):
        """D-S3 not approved: the historical behaviour is preserved."""
        self.private_doc.status = Document.Status.ARCHIVED
        self.private_doc.save(update_fields=['status'])
        result = change_document_status(
            self.doc_admin, self.private_doc, Document.Status.ACTIVE,
        )
        self.assertTrue(result.ok)
        self.private_doc.refresh_from_db()
        self.assertEqual(self.private_doc.status, Document.Status.ACTIVE)

    def test_s24_non_administrator_cannot_change_status_through_service(self):
        for user in (self.other, self.superuser, self.operator):
            with self.subTest(user=user.username):
                result = change_document_status(user, self.draft, Document.Status.ARCHIVED)
                self.assertEqual(result.code, 'forbidden')
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, Document.Status.DRAFT)
