"""Publication of decisions and events to the assistant's corpus.

Every published record owns one ``knowledge.Document`` (nature DECISION or
EVENEMENT).  Publishing or updating a record:

1. renders the record as a plain French text (``rendre_decision`` /
   ``rendre_evenement``);
2. stores that text as a new ``DocumentVersion`` (.txt) when it differs from
   the current version, then splits it into chunks with the existing
   ``knowledge.services.ingest_document_version`` (no model is loaded);
3. sets the document status through ``knowledge.publication`` with
   ``synchronised=True`` (audit included).

Embeddings are NOT computed here: as for every document of the prototype,
the Qwen3 indexing stays an explicit operator step
(``manage.py indexer_direction`` or ``index_document_embeddings``).  Until it
runs, the new version is not retrievable.

Which statuses reach the assistant:

- decision EN_VIGUEUR → document active; ABROGEE → document archived (an
  abrogated decision must never be presented as applicable);
- event PREVU, REPORTE or ANNULE → document active, the text states the
  status (students must learn that an outing is postponed or cancelled).
"""
import hashlib
from dataclasses import dataclass

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from knowledge.access import (
    can_manage_decisions,
    can_manage_events,
    record_document_event,
)
from knowledge.models import Category, Document, DocumentAccessAudit, DocumentVersion
from knowledge.publication import change_document_status
from knowledge.services import ingest_document_version
from knowledge.traitement import enfiler_preparation

from .models import DecisionAdministrative, EvenementScolaire

CATEGORIES = {
    Document.Nature.DECISION: (
        'decisions-direction-des-etudes', 'Décisions de la Direction des études',
    ),
    Document.Nature.EVENEMENT: (
        'vie-etudiante-et-associative', 'Vie étudiante et associative',
    ),
}

_MOIS = (
    'janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet',
    'août', 'septembre', 'octobre', 'novembre', 'décembre',
)


@dataclass(frozen=True)
class ResultatPublication:
    ok: bool
    code: str
    message: str = ''
    version_creee: bool = False


# ---------------------------------------------------------------------------
# Rendering (deterministic: the same record always gives the same text)
# ---------------------------------------------------------------------------

def _date(value):
    return f'{value.day} {_MOIS[value.month - 1]} {value.year}'


def _date_heure(value):
    local = timezone.localtime(value) if timezone.is_aware(value) else value
    return f'{_date(local)} à {local:%H:%M}'


def _public(record):
    text = record.get_public_concerne_display()
    if record.precision_public:
        text += f' ({record.precision_public})'
    return text


def rendre_decision(decision):
    lignes = [
        f'Décision de la Direction des études : {decision.titre}',
        f'Référence : {decision.reference}',
        f'Type : {decision.get_type_decision_display()}',
        f'Date de la décision : {_date(decision.date_decision)}',
        f'Entrée en vigueur : {_date(decision.date_effet or decision.date_decision)}',
    ]
    if decision.date_fin_validite:
        lignes.append(f'Fin de validité : {_date(decision.date_fin_validite)}')
    lignes.append(f'Public concerné : {_public(decision)}')
    if decision.article_reglement_id:
        article = decision.article_reglement
        lignes.append(
            'Article du règlement intérieur concerné : '
            f'article {article.numero} ({article.titre})'
        )
    lignes.append(f'Statut : {decision.get_statut_display().lower()}')
    lignes.append('Texte de la décision :')
    lignes.append(decision.objet.strip())
    return '\n'.join(lignes) + '\n'


def rendre_evenement(evenement):
    if evenement.date_fin:
        quand = (
            f'du {_date_heure(evenement.date_debut)} '
            f'au {_date_heure(evenement.date_fin)}'
        )
    else:
        quand = f'le {_date_heure(evenement.date_debut)}'
    lignes = [
        f'Événement de la vie étudiante : {evenement.titre}',
        f'Type : {evenement.get_type_evenement_display()}',
        f'Date : {quand}',
    ]
    if evenement.lieu:
        lignes.append(f'Lieu : {evenement.lieu}')
    if evenement.organisateur:
        lignes.append(f'Organisé par : {evenement.organisateur}')
    lignes.append(f'Public concerné : {_public(evenement)}')
    if evenement.inscription_requise:
        inscription = 'Inscription : obligatoire'
        if evenement.date_limite_inscription:
            inscription += f', avant le {_date_heure(evenement.date_limite_inscription)}'
        lignes.append(inscription)
    else:
        lignes.append('Inscription : non requise')
    if evenement.participation_financiere:
        montant = f'{evenement.participation_financiere:,}'.replace(',', ' ')
        lignes.append(f'Participation financière : {montant} FCFA')
    statut = {
        EvenementScolaire.Statut.PREVU: 'prévu',
        EvenementScolaire.Statut.REPORTE: 'REPORTÉ (les dates ci-dessus sont les nouvelles dates)',
        EvenementScolaire.Statut.ANNULE: "ANNULÉ : cet événement n'aura pas lieu",
    }.get(evenement.statut, evenement.get_statut_display().lower())
    lignes.append(f'Statut : {statut}')
    if evenement.motif_changement and evenement.statut in (
        EvenementScolaire.Statut.REPORTE, EvenementScolaire.Statut.ANNULE,
    ):
        lignes.append(f'Motif : {evenement.motif_changement}')
    if evenement.decision_id:
        lignes.append(
            f'Décision associée de la Direction des études : {evenement.decision.reference}'
        )
    lignes.append('Description :')
    lignes.append(evenement.description.strip())
    return '\n'.join(lignes) + '\n'


# ---------------------------------------------------------------------------
# Synchronisation with knowledge.Document
# ---------------------------------------------------------------------------

def _titre_document(record, nature):
    if nature == Document.Nature.DECISION:
        titre = f'Décision {record.reference} — {record.titre}'
    else:
        titre = f'Événement du {_date(timezone.localtime(record.date_debut))} — {record.titre}'
    return titre[:250]


def _categorie(nature):
    slug, name = CATEGORIES[nature]
    category, _ = Category.objects.get_or_create(slug=slug, defaults={'name': name})
    return category


def _synchroniser(user, record, nature, texte, cible):
    """Create or update the document of *record*; return ResultatPublication."""
    contenu = texte.encode('utf-8')
    empreinte = hashlib.sha256(contenu).hexdigest()
    with transaction.atomic():
        document = record.document
        if document is None:
            document = Document(nature=nature, status=Document.Status.DRAFT, created_by=user)
        document.title = _titre_document(record, nature)
        document.description = ''
        document.category = _categorie(nature)
        document.access_level = record.niveau_acces
        document.owner = None
        document.save()
        if record.document_id != document.pk:
            record.document = document
            record.save(update_fields=['document', 'updated_at'])

        courante = document.versions.order_by('-version_number').first()
        version_creee = courante is None or courante.checksum != empreinte
        if version_creee:
            numero = (document.versions.aggregate(m=Max('version_number'))['m'] or 0) + 1
            prefixe = 'decision' if nature == Document.Nature.DECISION else 'evenement'
            nom = f'{prefixe}-{record.pk}-v{numero}.txt'
            version = DocumentVersion(
                document=document,
                version_number=numero,
                original_filename=nom,
                uploaded_by=user,
            )
            version.file.save(nom, ContentFile(contenu), save=False)
            version.save()
            ingest_document_version(version)
            # Indexing runs in the task queue; the task is rolled back with
            # this transaction if the publication is refused below.
            enfiler_preparation(version)
            record_document_event(
                user, document, action='direction_version',
                result=DocumentAccessAudit.Result.ALLOWED,
            )

        statut = change_document_status(user, document, cible, synchronised=True)
        if not statut.ok:
            # Roll back the record/document changes: nothing half-published.
            transaction.set_rollback(True)
            return ResultatPublication(False, statut.code, statut.message)
    return ResultatPublication(True, statut.code, version_creee=version_creee)


def _refus(user, record, code, message):
    record_document_event(
        user, getattr(record, 'document', None), action=f'direction_{code}'[:32],
        result=DocumentAccessAudit.Result.DENIED,
    )
    return ResultatPublication(False, code, message)


def publier_decision(user, decision):
    """Publish (or republish after an edit) a decision: it becomes in force."""
    if not can_manage_decisions(user):
        return _refus(user, decision, 'refus_role',
                      'Action réservée à la Direction des études.')
    if decision.statut == DecisionAdministrative.Statut.ABROGEE:
        return _refus(user, decision, 'refus_abrogee',
                      'Une décision abrogée ne peut pas être republiée ; '
                      'créez une nouvelle décision.')
    with transaction.atomic():
        decision.statut = DecisionAdministrative.Statut.EN_VIGUEUR
        decision.publiee_le = decision.publiee_le or timezone.now()
        if decision.cree_par_id is None:
            decision.cree_par = user
        decision.save()
        resultat = _synchroniser(
            user, decision, Document.Nature.DECISION,
            rendre_decision(decision), Document.Status.ACTIVE,
        )
        if not resultat.ok:
            transaction.set_rollback(True)
    return resultat


def abroger_decision(user, decision):
    """Abrogate a decision: its document leaves the assistant's corpus."""
    if not can_manage_decisions(user):
        return _refus(user, decision, 'refus_role',
                      'Action réservée à la Direction des études.')
    if decision.statut != DecisionAdministrative.Statut.EN_VIGUEUR:
        return _refus(user, decision, 'refus_statut',
                      'Seule une décision en vigueur peut être abrogée.')
    with transaction.atomic():
        decision.statut = DecisionAdministrative.Statut.ABROGEE
        decision.abrogee_le = timezone.now()
        decision.save()
        resultat = _synchroniser(
            user, decision, Document.Nature.DECISION,
            rendre_decision(decision), Document.Status.ARCHIVED,
        )
        if not resultat.ok:
            transaction.set_rollback(True)
    return resultat


def _publier_evenement_avec_statut(user, evenement, statut):
    if not can_manage_events(user):
        return _refus(user, evenement, 'refus_role',
                      'Action réservée à la Communication.')
    with transaction.atomic():
        evenement.statut = statut
        evenement.publie_le = evenement.publie_le or timezone.now()
        if evenement.cree_par_id is None:
            evenement.cree_par = user
        evenement.save()
        resultat = _synchroniser(
            user, evenement, Document.Nature.EVENEMENT,
            rendre_evenement(evenement), Document.Status.ACTIVE,
        )
        if not resultat.ok:
            transaction.set_rollback(True)
    return resultat


def publier_evenement(user, evenement):
    """Publish an event (or republish it after an edit, keeping its status)."""
    statut = evenement.statut
    if statut == EvenementScolaire.Statut.BROUILLON:
        statut = EvenementScolaire.Statut.PREVU
    return _publier_evenement_avec_statut(user, evenement, statut)


def reporter_evenement(user, evenement):
    """Mark a published event as postponed (its dates were edited first)."""
    if evenement.statut == EvenementScolaire.Statut.BROUILLON:
        return _refus(user, evenement, 'refus_statut',
                      'Publiez d’abord l’événement.')
    return _publier_evenement_avec_statut(user, evenement, EvenementScolaire.Statut.REPORTE)


def annuler_evenement(user, evenement):
    """Cancel an event: it stays in the corpus, announced as cancelled."""
    if evenement.statut == EvenementScolaire.Statut.BROUILLON:
        return _refus(user, evenement, 'refus_statut',
                      'Un brouillon se supprime ou se modifie ; il ne s’annule pas.')
    return _publier_evenement_avec_statut(user, evenement, EvenementScolaire.Statut.ANNULE)


def est_publie(record):
    if isinstance(record, DecisionAdministrative):
        return record.statut == DecisionAdministrative.Statut.EN_VIGUEUR
    return record.statut != EvenementScolaire.Statut.BROUILLON
