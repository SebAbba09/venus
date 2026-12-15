"""Dedicated web pages.

- Consultation (any authenticated user, within the ACL of the account):
  règlement intérieur, decisions in force, coming student-life events.
- Direction des études: create, edit, publish and abrogate decisions.
- Communication: create, edit, publish, postpone and cancel events.

Every publication goes through ``direction.services`` (role check, text
rendering, ingestion, audit).  What readers see is filtered through
``knowledge.access.visible_documents_for_user``: the same rule as the
assistant, so a page never shows what the assistant may not use.
"""
import re
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from knowledge.access import (
    can_manage_decisions,
    can_manage_events,
    can_view_document,
    visible_documents_for_user,
)
from knowledge.models import Document

from . import services
from .forms import DecisionForm, EvenementForm
from .models import DecisionAdministrative, EvenementScolaire, ReglementInterieur


def _role_requis(check, libelle):
    def decorateur(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if not check(request.user):
                return render(request, 'direction/acces_refuse.html',
                              {'libelle': libelle}, status=403)
            return view(request, *args, **kwargs)
        return wrapper
    return decorateur


decisions_requises = _role_requis(can_manage_decisions, 'Direction des études')
evenements_requis = _role_requis(can_manage_events, 'Communication')


def _annoncer(request, resultat, succes):
    if resultat.ok:
        messages.success(request, succes)
        if resultat.version_creee:
            messages.info(
                request,
                'Le texte a changé : il sera retrouvé par l’assistant après la '
                'prochaine indexation (manage.py indexer_direction).',
            )
    else:
        messages.error(request, resultat.message or resultat.code)


# ---------------------------------------------------------------------------
# Consultation
# ---------------------------------------------------------------------------

def _reglement_visible(user):
    reglement = ReglementInterieur.objects.select_related('document').first()
    if reglement is None or not can_view_document(user, reglement.document):
        return None
    return reglement


@login_required
def informations(request):
    visibles = visible_documents_for_user(request.user)
    aujourd_hui = timezone.localdate()
    decisions = (
        DecisionAdministrative.objects
        .filter(statut=DecisionAdministrative.Statut.EN_VIGUEUR, document__in=visibles)
        .filter(Q(date_fin_validite__isnull=True) | Q(date_fin_validite__gte=aujourd_hui))
        .select_related('article_reglement', 'document')
        .order_by('-date_decision', 'reference')
    )
    maintenant = timezone.now()
    evenements = (
        EvenementScolaire.objects
        .filter(document__in=visibles)
        .exclude(statut=EvenementScolaire.Statut.BROUILLON)
        .filter(Q(date_fin__gte=maintenant) | Q(date_fin__isnull=True, date_debut__gte=maintenant))
        .order_by('date_debut')
    )
    # Reference texts and documents to consult (validated uploads); the
    # loaded règlement intérieur has its own page.
    documents = (
        visible_documents_for_user(
            request.user, natures=(Document.Nature.REGLEMENT, Document.Nature.CONSULTATION),
        )
        .filter(reglement_interieur__isnull=True)
        .select_related('category')
        .order_by('title')
    )
    return render(request, 'direction/informations.html', {
        'reglement': _reglement_visible(request.user),
        'decisions': decisions,
        'evenements': evenements,
        'documents': documents,
    })


_TITRE_SECTION = re.compile(r'^\s*TITRE\s+([IVXLC]+)\s*[:.\-–]\s*(.+?)\s*$', re.IGNORECASE)
_MOTS_PAR_MINUTE = 200


def _phrase(texte):
    """'DISPOSITIONS GÉNÉRALES' -> 'Dispositions générales' (titles typed in capitals)."""
    if texte != texte.upper():
        return texte
    bas = texte.lower()
    return bas[:1].upper() + bas[1:]


def _titre_section(brut):
    """'TITRE IV : ORGANISATION ...' -> ('IV', 'Organisation ...'); otherwise ('', brut)."""
    trouve = _TITRE_SECTION.match(brut or '')
    if not trouve:
        return '', _phrase(brut or '')
    return trouve.group(1).upper(), _phrase(trouve.group(2))


def _blocs(texte):
    """Paragraphs of an article, for display only (the words are never changed).

    A line ending with ':' followed by short lines ending with ';' (the last one
    may end otherwise) is an enumeration: those lines are shown as a list.
    """
    lignes = [ligne.strip() for ligne in (texte or '').splitlines() if ligne.strip()]
    blocs, i = [], 0
    while i < len(lignes):
        blocs.append({'type': 'p', 'texte': lignes[i]})
        if lignes[i].endswith(':'):
            items, j = [], i + 1
            while j < len(lignes) and len(lignes[j]) <= 200:
                items.append(lignes[j])
                j += 1
                if not lignes[j - 1].endswith((';', ',')):
                    break
            if len(items) >= 2:
                blocs.append({'type': 'liste', 'items': items})
                i = j
                continue
        i += 1
    return blocs


@login_required
def reglement(request):
    reglement = _reglement_visible(request.user)
    sections, nb_mots, nb_articles = [], 0, 0
    if reglement is not None:
        # Decisions in force that the user may read, shown under their article.
        decisions = {}
        for decision in (
            DecisionAdministrative.objects
            .filter(statut=DecisionAdministrative.Statut.EN_VIGUEUR,
                    document__in=visible_documents_for_user(request.user),
                    article_reglement__reglement=reglement)
            .order_by('-date_decision', 'reference')
        ):
            decisions.setdefault(decision.article_reglement_id, []).append(decision)
        for article in reglement.articles.order_by('numero'):
            if not sections or sections[-1]['titre'] != article.titre_section:
                numero, libelle = _titre_section(article.titre_section)
                sections.append({'titre': article.titre_section, 'numero': numero,
                                 'libelle': libelle, 'articles': []})
            article.blocs = _blocs(article.texte)
            article.decisions_liees = decisions.get(article.pk, [])
            sections[-1]['articles'].append(article)
            nb_mots += len(article.texte.split())
            nb_articles += 1
    return render(request, 'direction/reglement.html', {
        'reglement': reglement,
        'sections': sections,
        'nb_articles': nb_articles,
        'minutes_lecture': max(1, round(nb_mots / _MOTS_PAR_MINUTE)),
    })


# ---------------------------------------------------------------------------
# Direction des études: decisions
# ---------------------------------------------------------------------------

@decisions_requises
def decision_liste(request):
    decisions = DecisionAdministrative.objects.select_related('article_reglement')
    return render(request, 'direction/decision_liste.html', {'decisions': decisions})


def _enregistrer_decision(request, form, decision=None):
    nouvelle = decision is None
    obj = form.save(commit=False)
    if obj.cree_par_id is None:
        obj.cree_par = request.user
    obj.save()
    if obj.statut == DecisionAdministrative.Statut.EN_VIGUEUR:
        # Already published: the assistant must never serve the old text.
        _annoncer(request, services.publier_decision(request.user, obj),
                  f'Décision {obj.reference} mise à jour et republiée.')
    elif 'publier' in request.POST:
        _annoncer(request, services.publier_decision(request.user, obj),
                  f'Décision {obj.reference} publiée : elle est en vigueur.')
    else:
        messages.success(
            request,
            f'Décision {obj.reference} enregistrée en brouillon.' if nouvelle
            else f'Brouillon {obj.reference} modifié.',
        )
    return redirect('direction:decision-liste')


@decisions_requises
def decision_creer(request):
    form = DecisionForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        return _enregistrer_decision(request, form)
    return render(request, 'direction/decision_form.html', {'form': form, 'decision': None})


@decisions_requises
def decision_modifier(request, pk):
    decision = get_object_or_404(DecisionAdministrative, pk=pk)
    if decision.statut == DecisionAdministrative.Statut.ABROGEE:
        messages.error(request, 'Une décision abrogée ne se modifie plus.')
        return redirect('direction:decision-liste')
    form = DecisionForm(request.POST or None, instance=decision)
    if request.method == 'POST' and form.is_valid():
        return _enregistrer_decision(request, form, decision)
    return render(request, 'direction/decision_form.html', {'form': form, 'decision': decision})


@require_POST
@decisions_requises
def decision_publier(request, pk):
    decision = get_object_or_404(DecisionAdministrative, pk=pk)
    _annoncer(request, services.publier_decision(request.user, decision),
              f'Décision {decision.reference} publiée : elle est en vigueur.')
    return redirect('direction:decision-liste')


@require_POST
@decisions_requises
def decision_abroger(request, pk):
    decision = get_object_or_404(DecisionAdministrative, pk=pk)
    _annoncer(request, services.abroger_decision(request.user, decision),
              f'Décision {decision.reference} abrogée : l’assistant ne l’utilise plus.')
    return redirect('direction:decision-liste')


# ---------------------------------------------------------------------------
# Communication: student-life events
# ---------------------------------------------------------------------------

@evenements_requis
def evenement_liste(request):
    evenements = EvenementScolaire.objects.all()
    return render(request, 'direction/evenement_liste.html', {'evenements': evenements})


def _enregistrer_evenement(request, form, evenement=None):
    nouveau = evenement is None
    obj = form.save(commit=False)
    if obj.cree_par_id is None:
        obj.cree_par = request.user
    obj.save()
    if services.est_publie(obj):
        _annoncer(request, services.publier_evenement(request.user, obj),
                  f'« {obj.titre} » mis à jour et republié.')
    elif 'publier' in request.POST:
        _annoncer(request, services.publier_evenement(request.user, obj),
                  f'« {obj.titre} » publié.')
    else:
        messages.success(
            request,
            f'« {obj.titre} » enregistré en brouillon.' if nouveau
            else f'Brouillon « {obj.titre} » modifié.',
        )
    return redirect('direction:evenement-liste')


@evenements_requis
def evenement_creer(request):
    form = EvenementForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        return _enregistrer_evenement(request, form)
    return render(request, 'direction/evenement_form.html', {'form': form, 'evenement': None})


@evenements_requis
def evenement_modifier(request, pk):
    evenement = get_object_or_404(EvenementScolaire, pk=pk)
    form = EvenementForm(request.POST or None, instance=evenement)
    if request.method == 'POST' and form.is_valid():
        return _enregistrer_evenement(request, form, evenement)
    return render(request, 'direction/evenement_form.html', {'form': form, 'evenement': evenement})


@require_POST
@evenements_requis
def evenement_publier(request, pk):
    evenement = get_object_or_404(EvenementScolaire, pk=pk)
    _annoncer(request, services.publier_evenement(request.user, evenement),
              f'« {evenement.titre} » publié.')
    return redirect('direction:evenement-liste')


@require_POST
@evenements_requis
def evenement_reporter(request, pk):
    evenement = get_object_or_404(EvenementScolaire, pk=pk)
    _annoncer(request, services.reporter_evenement(request.user, evenement),
              f'« {evenement.titre} » marqué comme reporté.')
    return redirect('direction:evenement-liste')


@require_POST
@evenements_requis
def evenement_annuler(request, pk):
    evenement = get_object_or_404(EvenementScolaire, pk=pk)
    _annoncer(request, services.annuler_evenement(request.user, evenement),
              f'« {evenement.titre} » annulé : l’assistant l’annoncera comme tel.')
    return redirect('direction:evenement-liste')
