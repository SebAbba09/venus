"""Roles and members of Venus, for the administrators (15/12/2026).

A role is one of the six business groups of Venus.  Who may manage them:
the accounts with the Django permission ``users.change_user``.  This page
never touches super-administrators nor the account of the person using it,
and only assigns the six roles below.
"""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from knowledge.access import (
    COMMUNICATION_GROUP,
    DIRECTION_GROUP,
    DOCUMENT_ADMIN_GROUP,
    STAFF_GROUP,
    STUDENT_GROUP,
    TEACHER_GROUP,
)

from . import securite
from .models import User

# code, group name, label, what the role gives access to
ROLES = (
    ('etudiant', STUDENT_GROUP, 'Étudiant', 'Assistant, informations'),
    ('personnel', STAFF_GROUP, 'Personnel', 'Assistant, téléversement'),
    ('enseignant', TEACHER_GROUP, 'Enseignant', 'Assistant, téléversement'),
    ('direction', DIRECTION_GROUP, 'Direction des études', 'Décisions, téléversement'),
    ('communication', COMMUNICATION_GROUP, 'Communication', 'Vie étudiante, téléversement'),
    ('admin-doc', DOCUMENT_ADMIN_GROUP, 'Administrateur documentaire', 'Bibliothèque, validation'),
)
_PAR_CODE = {code: (groupe, libelle) for code, groupe, libelle, _acces in ROLES}
_PAR_GROUPE = {groupe: (code, libelle) for code, groupe, libelle, _acces in ROLES}


def peut_gerer_membres(user):
    return bool(user and user.is_authenticated and user.has_perm('users.change_user'))


def _reserve(view_fn):
    def wrapper(request, *args, **kwargs):
        if not peut_gerer_membres(request.user):
            raise PermissionDenied('Page réservée aux administrateurs des comptes.')
        return view_fn(request, *args, **kwargs)
    wrapper.__name__ = view_fn.__name__
    return login_required(wrapper)


def _modifiable(request, cible):
    return not cible.is_superuser and cible.pk != request.user.pk


@_reserve
def roles_view(request):
    groupes = {
        g.name: g for g in Group.objects.filter(name__in=_PAR_GROUPE).annotate(
            membres=Count('user', filter=Q(user__is_active=True), distinct=True),
        )
    }
    q = (request.GET.get('q') or '').strip().lower()
    lignes = []
    for code, nom_groupe, libelle, acces in ROLES:
        groupe = groupes.get(nom_groupe)
        if q and q not in libelle.lower() and q not in code:
            continue
        lignes.append({
            'code': code,
            'nom': libelle,
            'membres': groupe.membres if groupe else 0,
            'acces': acces,
        })
    try:
        par_page = int(request.GET.get('par_page', 10))
    except ValueError:
        par_page = 10
    par_page = par_page if par_page in (5, 10, 25) else 10
    page = Paginator(lignes, par_page).get_page(request.GET.get('page'))
    en_attente = User.objects.filter(is_active=False).count()
    return render(request, 'users/roles.html', {
        'roles': list(page), 'page': page, 'par_page': par_page, 'q': q, 'total': len(lignes),
        'en_attente': en_attente,
    })


@_reserve
def membres_view(request):
    filtre = request.GET.get('role', '')
    utilisateurs = User.objects.prefetch_related('groups').order_by('-is_active', 'last_name', 'username')
    membres = []
    for user in utilisateurs:
        roles = [_PAR_GROUPE[g.name] for g in user.groups.all() if g.name in _PAR_GROUPE]
        code, libelle = roles[0] if roles else ('sans-role', 'Sans rôle')
        en_attente = not user.is_active
        if filtre == 'attente' and not en_attente:
            continue
        if filtre and filtre != 'attente' and filtre != code:
            continue
        membres.append({
            'user': user,
            'code': code,
            'libelle': 'Administrateur' if user.is_superuser and not roles else libelle,
            'en_attente': en_attente,
            'modifiable': _modifiable(request, user),
        })
    return render(request, 'users/membres.html', {
        'membres': membres, 'filtre': filtre, 'roles': ROLES,
    })


@_reserve
@require_POST
def changer_role_view(request, user_id):
    cible = get_object_or_404(User, pk=user_id)
    code = request.POST.get('role', '')
    if not _modifiable(request, cible) or code not in _PAR_CODE:
        messages.error(request, 'Ce changement de rôle n’est pas autorisé.')
        return redirect('users:membres')
    nom_groupe, libelle = _PAR_CODE[code]
    groupe, _ = Group.objects.get_or_create(name=nom_groupe)
    cible.groups.remove(*Group.objects.filter(name__in=_PAR_GROUPE))
    cible.groups.add(groupe)
    if not cible.is_active:
        cible.is_active = True
        cible.save(update_fields=['is_active'])
    securite.logger.info('role_change admin_id=%s user_id=%s role=%s', request.user.pk, cible.pk, code)
    messages.success(request, f'{cible.get_full_name() or cible.get_username()} : {libelle}.')
    return redirect('users:membres')


@_reserve
@require_POST
def desactiver_view(request, user_id):
    cible = get_object_or_404(User, pk=user_id)
    if not _modifiable(request, cible):
        messages.error(request, 'Ce compte ne peut pas être désactivé ici.')
        return redirect('users:membres')
    cible.is_active = False
    cible.save(update_fields=['is_active'])
    securite.logger.info('desactivation admin_id=%s user_id=%s', request.user.pk, cible.pk)
    messages.success(request, f'{cible.get_full_name() or cible.get_username()} est désactivé.')
    return redirect('users:membres')
