import logging

from django.db.models import OuterRef, Q, QuerySet, Subquery

from .models import Document, DocumentAccessAudit, DocumentChunk, DocumentVersion


STUDENT_GROUP = 'Étudiant'
STAFF_GROUP = 'Personnel'
DOCUMENT_ADMIN_GROUP = 'Administrateur documentaire'

audit_logger = logging.getLogger('knowledge.audit')


def _is_authenticated(user):
    return bool(user and user.is_authenticated)


def is_document_administrator(user):
    if not _is_authenticated(user):
        return False
    return user.groups.filter(name=DOCUMENT_ADMIN_GROUP).exists()


def is_foreign_private(user, document):
    """True when *document* is private and *user* is not its owner.

    CONFIDENTIALITY RULE (author decision, 2026-12-03) — a private document
    is readable by its owner only.  No role (document administrator,
    is_staff, is_superuser, superuser member of the document-admin group)
    grants an exception.  A private document without owner is readable by
    nobody.
    """
    if document is None or document.access_level != Document.AccessLevel.PRIVATE:
        return False
    if not _is_authenticated(user):
        return True
    return document.owner_id is None or document.owner_id != user.pk


def foreign_private_q(user, prefix=''):
    """Q matching private documents that *user* does not own.

    ``prefix`` applies the rule through a relation, e.g. ``'document__'``
    for DocumentVersion or ``'document_version__document__'`` for
    DocumentChunk.  A private document without owner always matches.
    """
    private = Q(**{f'{prefix}access_level': Document.AccessLevel.PRIVATE})
    if not _is_authenticated(user):
        return private
    return private & ~Q(**{f'{prefix}owner': user})


def can_manage_document(user, document):
    return is_document_administrator(user)


def can_change_document_status(user, document):
    """Lifecycle management (publish / deactivate / archive).

    A status change exposes no content: document administrators keep it for
    every document, including the private documents of other users
    (decision D-S1).  Business rules live in knowledge.publication.
    """
    return is_document_administrator(user)


def can_view_document(user, document):
    if not _is_authenticated(user):
        return False
    if is_foreign_private(user, document):
        return False
    if is_document_administrator(user):
        return True
    if document.status != Document.Status.ACTIVE:
        return False

    if document.access_level == Document.AccessLevel.STUDENT:
        return user.groups.filter(name__in=(STUDENT_GROUP, STAFF_GROUP)).exists()
    if document.access_level == Document.AccessLevel.STAFF:
        return user.groups.filter(name=STAFF_GROUP).exists()
    if document.access_level == Document.AccessLevel.ADMIN:
        return False
    if document.access_level == Document.AccessLevel.PRIVATE:
        return document.owner_id == user.pk
    if document.access_level == Document.AccessLevel.GROUP:
        return document.allowed_groups.filter(pk__in=user.groups.values('pk')).exists()
    return False


def visible_documents_for_user(user) -> QuerySet:
    documents = Document.objects.filter(status=Document.Status.ACTIVE)
    if not _is_authenticated(user):
        return documents.none()
    if is_document_administrator(user):
        # No exception for the private documents of other users.
        return documents.exclude(foreign_private_q(user))

    user_groups = user.groups.all()
    group_names = user.groups.values_list('name', flat=True)
    visibility = Q(access_level=Document.AccessLevel.PRIVATE, owner=user)

    if user.groups.filter(name__in=(STUDENT_GROUP, STAFF_GROUP)).exists():
        visibility |= Q(access_level=Document.AccessLevel.STUDENT)
    if user.groups.filter(name=STAFF_GROUP).exists():
        visibility |= Q(access_level=Document.AccessLevel.STAFF)
    if user_groups.exists():
        visibility |= Q(
            access_level=Document.AccessLevel.GROUP,
            allowed_groups__in=user_groups,
        )

    return documents.filter(visibility).distinct()


def authorized_chunks_for_retrieval(user, embedding_space=None) -> QuerySet:
    """Return the QuerySet of DocumentChunk instances admissible for a future
    vector search.

    SECURITY CONTRACT — this queryset MUST be applied before any similarity
    computation.  No chunk outside this set may ever enter a ranking stage,
    be compared against a query vector, reach the generator context, or appear
    in citations.  Filtering after a global ranking is forbidden.

    Selection rules (all conditions are AND-ed at the database level):
    1. The user must be authenticated.  Anonymous users receive an empty set.
    2. The parent document must be visible to the user according to the ACL
       defined in ``visible_documents_for_user`` (status=active + access level).
       Private documents of other users are never visible, whatever the role.
    3. The parent document must have status=active independently of the ACL
       check, so that a future document-administrator path cannot accidentally
       widen the corpus (document admins see non-active docs via can_view but
       must not expose them to retrieval).
    4. Only chunks belonging to the *current version* of the document are
       included.  The current version is determined deterministically as the
       DocumentVersion with the highest version_number for that document.
       Chunks from any older version are excluded even if the document is
       active and accessible.
    5. The corpus is never widened when empty: if no authorised chunk exists,
       an empty QuerySet is returned without fallback.

    ``embedding_space`` is accepted as an optional parameter for forward
    compatibility with future vector-index partitioning.  It is not used until
    a real embedding model is chosen and integrated.
    """
    if not _is_authenticated(user):
        return DocumentChunk.objects.none()

    # Step 1 – documents that are both active AND visible to this user.
    # visible_documents_for_user already enforces status=active for
    # non-administrators; the explicit active filter below makes this
    # invariant unconditional regardless of future ACL changes.
    visible_active_docs = visible_documents_for_user(user).filter(
        status=Document.Status.ACTIVE
    )

    # Step 2 – for each authorised document, identify its current version pk
    # via a correlated subquery.  OuterRef is resolved from the outer queryset
    # (DocumentChunk), so we traverse: document_version__document to reach the
    # Document pk, then match the highest version_number for that document.
    # This is a pure SQL operation: no Python loop iterates over forbidden rows.
    current_version_subquery = (
        DocumentVersion.objects
        .filter(document=OuterRef('document_version__document'))
        .order_by('-version_number')
        .values('pk')[:1]
    )

    # Step 3 – return only chunks whose version is both:
    #   a) the current version of its document (subquery above), and
    #   b) part of an authorised active document.
    return (
        DocumentChunk.objects
        .filter(
            document_version__document__in=visible_active_docs,
            document_version__pk=Subquery(current_version_subquery),
        )
    )


def record_document_event(user, document, action, result):
    event = DocumentAccessAudit.objects.create(
        user=user if _is_authenticated(user) else None,
        document=document,
        action=action,
        result=result,
    )
    # Identifiers only: never titles, file names or content.
    audit_logger.info(
        'document_event action=%s result=%s user_id=%s document_id=%s',
        action,
        result,
        event.user_id,
        event.document_id,
    )
    return event
