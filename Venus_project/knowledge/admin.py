from django import forms
from django.contrib import admin, messages

from .access import (
    foreign_private_q,
    is_document_administrator,
    is_foreign_private,
    record_document_event,
)
from .models import (
    Category,
    Document,
    DocumentAccessAudit,
    DocumentChunk,
    DocumentVersion,
)
from .publication import change_document_status


class DocumentAdminPermissionsMixin:
    # Relation prefix from the administered model to Document, or None when
    # the model is not attached to a document.  Private documents of other
    # users are removed from every queryset, so that list, search, change
    # form, history and direct /admin/.../<pk>/ URLs never expose them.
    document_prefix = None

    def _is_foreign_private_obj(self, request, obj):
        if obj is None or self.document_prefix is None:
            return False
        document = obj
        for part in filter(None, self.document_prefix.split('__')):
            document = getattr(document, part)
        return is_foreign_private(request.user, document)

    def has_module_permission(self, request):
        return is_document_administrator(request.user)

    def has_view_permission(self, request, obj=None):
        return (
            is_document_administrator(request.user)
            and not self._is_foreign_private_obj(request, obj)
        )

    def has_add_permission(self, request):
        return is_document_administrator(request.user)

    def has_change_permission(self, request, obj=None):
        return (
            is_document_administrator(request.user)
            and not self._is_foreign_private_obj(request, obj)
        )

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if not is_document_administrator(request.user):
            return queryset.none()
        if self.document_prefix is not None:
            queryset = queryset.exclude(
                foreign_private_q(request.user, prefix=self.document_prefix)
            )
        return queryset


class ReadOnlyAdminMixin:
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Category)
class CategoryAdmin(DocumentAdminPermissionsMixin, admin.ModelAdmin):
    list_display = ('name', 'slug', 'is_active', 'created_at')
    search_fields = ('name', 'slug')
    list_filter = ('is_active',)
    ordering = ('name',)


def _validate_document_scope(form, cleaned):
    """Exactly the existing rules of the web form
    (knowledge.views.DocumentCreateForm.clean), applied to the admin form so
    that both channels share them.  No new rule: in particular a private
    document may be created for a third party (D-S2 not retained)."""
    access_level = cleaned.get('access_level')
    owner = cleaned.get('owner')
    if access_level == Document.AccessLevel.PRIVATE and not owner:
        form.add_error(
            'owner',
            'Un document de portée « private » doit avoir un propriétaire.',
        )
    if access_level == Document.AccessLevel.GROUP and not cleaned.get('allowed_groups'):
        form.add_error(
            'allowed_groups',
            'Un document de portée « group » doit avoir au moins un groupe autorisé.',
        )


@admin.register(Document)
class DocumentAdmin(DocumentAdminPermissionsMixin, admin.ModelAdmin):
    document_prefix = ''
    list_display = ('title', 'nature', 'category', 'status', 'access_level', 'owner', 'created_at')
    search_fields = ('title', 'description')
    # S-15: the category filter only offers categories of documents present in
    # the ACL-filtered queryset (a category used only by another user's
    # private document is never listed).  CategoryAdmin keeps the global
    # taxonomy: category names must stay generic and never nominative.
    list_filter = ('nature', 'status', 'access_level', ('category', admin.RelatedOnlyFieldListFilter))
    ordering = ('title',)
    filter_horizontal = ('allowed_groups',)
    # The status is never editable in a form: it changes only through the
    # actions below, which apply knowledge.publication business rules.
    readonly_fields = ('status',)
    actions = ('publish_documents', 'deactivate_documents', 'archive_documents')

    def has_change_permission(self, request, obj=None):
        # Decision and event documents are generated from their record
        # (direction app): read-only here, never edited by hand.
        if obj is not None and obj.is_managed:
            return False
        return super().has_change_permission(request, obj)

    def get_form(self, request, obj=None, change=False, **kwargs):
        form_class = super().get_form(request, obj, change=change, **kwargs)

        class ScopedDocumentForm(form_class):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                field = self.fields.get('nature')
                if field is not None:
                    # A document created by hand is an archive out of the
                    # assistant's scope: the règlement is loaded from the
                    # corpus, decisions and events come from their records.
                    # An omitted value keeps the current nature.
                    field.required = False
                    field.choices = [
                        (Document.Nature.HORS_PERIMETRE,
                         Document.Nature.HORS_PERIMETRE.label),
                    ]

            def clean_nature(self):
                value = self.cleaned_data.get('nature')
                if not value:
                    if self.instance.pk:
                        return self.instance.nature
                    return Document.Nature.HORS_PERIMETRE
                if value != Document.Nature.HORS_PERIMETRE:
                    raise forms.ValidationError(
                        'Le règlement intérieur se charge depuis le corpus ; les '
                        'décisions et les événements se saisissent dans leurs pages dédiées.'
                    )
                return value

            def clean(self):
                cleaned = super().clean()
                _validate_document_scope(self, cleaned)
                return cleaned

        return ScopedDocumentForm

    def save_model(self, request, obj, form, change):
        if not change:
            # Same as the web creation view: a new document is a draft;
            # publication goes through knowledge.publication only.
            obj.status = Document.Status.DRAFT
        super().save_model(request, obj, form, change)
        record_document_event(
            request.user,
            obj,
            action='update' if change else 'create',
            result=DocumentAccessAudit.Result.ALLOWED,
        )

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        record_document_event(
            request.user,
            form.instance,
            action='sharing_updated',
            result=DocumentAccessAudit.Result.ALLOWED,
        )

    @admin.action(description='Publish selected documents')
    def publish_documents(self, request, queryset):
        self._set_status(request, queryset, Document.Status.ACTIVE)

    @admin.action(description='Deactivate selected documents')
    def deactivate_documents(self, request, queryset):
        self._set_status(request, queryset, Document.Status.INACTIVE)

    @admin.action(description='Archive selected documents')
    def archive_documents(self, request, queryset):
        self._set_status(request, queryset, Document.Status.ARCHIVED)

    def _set_status(self, request, queryset, status):
        changed = 0
        refused = []
        for document in queryset:
            result = change_document_status(request.user, document, status)
            if result.ok:
                changed += 1
            else:
                refused.append(f'#{document.pk} ({result.code})')
        if changed:
            self.message_user(
                request, f'{changed} document(s) mis à jour.', messages.SUCCESS,
                fail_silently=True,
            )
        if refused:
            self.message_user(
                request,
                'Refusé(s) : ' + ', '.join(refused),
                messages.ERROR,
                fail_silently=True,
            )


@admin.register(DocumentVersion)
class DocumentVersionAdmin(ReadOnlyAdminMixin, DocumentAdminPermissionsMixin, admin.ModelAdmin):
    """Read-only: versions are created by the validated upload view only
    (size limit, extension and magic-byte checks)."""

    document_prefix = 'document__'
    list_display = ('document', 'version_number', 'original_filename', 'checksum', 'created_at')
    # The file field is not shown: its URL would bypass the ACL-checked
    # download view if MEDIA_ROOT were ever served by a web server.
    fields = ('document', 'version_number', 'original_filename', 'checksum', 'uploaded_by', 'created_at')
    readonly_fields = fields
    search_fields = ('document__title', 'original_filename', 'checksum')
    # S-15: categories of accessible versions only (see DocumentAdmin).
    list_filter = (('document__category', admin.RelatedOnlyFieldListFilter),)
    ordering = ('document__title', '-version_number')


@admin.register(DocumentChunk)
class DocumentChunkAdmin(ReadOnlyAdminMixin, DocumentAdminPermissionsMixin, admin.ModelAdmin):
    """Read-only: chunks are produced by ingest_document_version only."""

    document_prefix = 'document_version__document__'
    list_display = ('document_version', 'chunk_index', 'page_number', 'section')
    search_fields = ('content', 'section')
    # S-15: categories of accessible chunks only (see DocumentAdmin).
    list_filter = (
        ('document_version__document__category', admin.RelatedOnlyFieldListFilter),
        'page_number',
    )
    ordering = ('document_version__document__title', 'chunk_index')


@admin.register(DocumentAccessAudit)
class DocumentAccessAuditAdmin(ReadOnlyAdminMixin, DocumentAdminPermissionsMixin, admin.ModelAdmin):
    """Read-only audit trail for document administrators (list only).

    Events about the private documents of other users stay listed (the
    trail must be complete) but their title and the acting user are masked.
    No search, no detail page (no link; direct detail URLs of such events
    are refused), so neither titles nor identities can leak from a detail
    form.
    """

    list_filter = ('result', 'action')
    list_select_related = ('user', 'document')
    ordering = ('-created_at',)
    fields = ('created_at', 'action', 'result', 'user_id', 'document_id')
    readonly_fields = fields

    def has_view_permission(self, request, obj=None):
        if obj is not None and is_foreign_private(request.user, obj.document):
            return False
        return is_document_administrator(request.user)

    def get_list_display(self, request):
        def document_label(event):
            document = event.document
            if document is None:
                return '—'
            if is_foreign_private(request.user, document):
                return f'Document privé #{document.pk}'
            return document.title

        def actor_label(event):
            if is_foreign_private(request.user, event.document):
                return 'masqué'
            return event.user.username if event.user else 'anonyme'

        document_label.short_description = 'Document'
        actor_label.short_description = 'Utilisateur'
        return ('created_at', 'action', 'result', actor_label, document_label)

    def get_list_display_links(self, request, list_display):
        return None
