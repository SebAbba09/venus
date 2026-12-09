"""Single entry point for document status changes.

Every status change — web interface, Django admin bulk actions, internal
services — goes through ``change_document_status``.  The Django admin form
no longer edits ``Document.status`` directly (read-only field).

The rules are exactly those the web interface already applied before the
closure review; this module introduces no new business restriction:

1. only document administrators may change a status;
2. publication (-> active) requires that the latest version has a stored
   file (refusal code ``no_version``, audit action
   ``publish_refused_no_version``, unchanged);
3. every other transition stays allowed, in any direction, as before
   (including archived -> active and re-applying the current status);
4. each change and each refusal is written to DocumentAccessAudit.

Readiness for retrieval (ingestion, indexing) is NOT checked here: this is a
documented limit of the prototype.

Documents generated from the records of the ``direction`` application
(natures DECISION and EVENEMENT) change status only through that
application (``synchronised=True``), by the role that owns the record:
Direction des études for decisions, Communication for student-life events.
Any other path (web interface, Django admin) is refused with
the code ``synchronised`` so that a document never contradicts its record.
"""
from dataclasses import dataclass

from django.db import transaction

from .access import (
    can_change_document_status,
    can_manage_synchronised,
    record_document_event,
)
from .models import SYNCHRONISED_NATURES, Document, DocumentAccessAudit


ACTION_FOR_STATUS = {
    Document.Status.ACTIVE: 'publish',
    Document.Status.INACTIVE: 'deactivate',
    Document.Status.ARCHIVED: 'archive',
}

# code -> (audit action, user message); audit actions are <= 32 characters.
REFUSALS = {
    'forbidden': (
        'status_refused_forbidden',
        'action réservée aux Administrateurs documentaires.',
    ),
    'no_version': (
        'publish_refused_no_version',
        'aucune version de fichier n’existe. '
        'Uploadez un fichier avant de publier.',
    ),
    'synchronised': (
        'status_refused_synchronised',
        'ce document est géré depuis les décisions (Direction des études) '
        'ou les événements de la vie étudiante (Communication).',
    ),
    'forbidden_record': (
        'status_refused_forbidden',
        'action réservée au rôle qui publie cette décision ou cet événement.',
    ),
    'reglement': (
        'status_refused_reglement',
        'le règlement intérieur chargé depuis le corpus ne peut pas être modifié.',
    ),
}


@dataclass(frozen=True)
class LifecycleResult:
    ok: bool
    code: str
    message: str


def has_publishable_version(document):
    """Same guard as the historical web view: latest version with a file."""
    latest = document.versions.order_by('-version_number').first()
    return latest is not None and bool(latest.file) and bool(latest.file.name)


def _refuse(user, document, code):
    action, message = REFUSALS[code]
    record_document_event(
        user, document, action=action, result=DocumentAccessAudit.Result.DENIED,
    )
    return LifecycleResult(False, code, message)


def change_document_status(user, document, target, *, synchronised=False):
    """Apply one status change under the rules above.

    ``synchronised`` is passed only by ``direction.services`` when it keeps
    the document of a decision or an event in step with its record.
    """
    if target not in ACTION_FOR_STATUS:
        raise ValueError(f'Unsupported target status: {target!r}')
    if document.is_loaded_reglement:
        # Loaded once from the corpus, active for good (direction.reglement).
        return _refuse(user, document, 'reglement')
    if document.nature in SYNCHRONISED_NATURES:
        if not synchronised:
            return _refuse(user, document, 'synchronised')
        if not can_manage_synchronised(user, document):
            return _refuse(user, document, 'forbidden_record')
    elif not can_change_document_status(user, document):
        return _refuse(user, document, 'forbidden')

    with transaction.atomic():
        locked = Document.objects.select_for_update().get(pk=document.pk)
        if target == Document.Status.ACTIVE and not has_publishable_version(locked):
            return _refuse(user, locked, 'no_version')
        locked.status = target
        locked.save(update_fields=('status', 'updated_at'))
        record_document_event(
            user,
            locked,
            action=ACTION_FOR_STATUS[target],
            result=DocumentAccessAudit.Result.ALLOWED,
        )
    document.status = locked.status
    return LifecycleResult(True, ACTION_FOR_STATUS[target], '')
