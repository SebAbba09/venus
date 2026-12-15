from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from . import securite

from .forms import CodeConnexionForm, InscriptionForm, LoginForm


def _adresse_ip(request):
    return request.META.get('REMOTE_ADDR', '')


def _page_suivante(request):
    """``next`` when it stays on this site, otherwise the assistant."""
    suite = request.POST.get('next') or request.GET.get('next') or ''
    if suite and url_has_allowed_host_and_scheme(
        suite, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return suite
    return reverse('chat:conversation')


def _ouvrir_session(request, user, backend, suite):
    """Log the user in (new session key), start the 8 h clock, notify."""
    login(request, user, backend=backend)
    request.session['vm_connecte_le'] = timezone.now().isoformat()
    securite.effacer_echecs(user.get_username())
    securite.notifier_connexion(user, _adresse_ip(request))
    securite.logger.info('connexion_reussie user_id=%s ip=%s', user.pk, _adresse_ip(request))
    return redirect(suite or reverse('chat:conversation'))


def login_view(request):
    """Step 1: password (with lock).  Step 2 is the e-mailed code."""
    if request.user.is_authenticated:
        return redirect('chat:conversation')
    if request.method == "POST":
        identifiant = request.POST.get('username', '')
        attente = securite.secondes_de_blocage(identifiant)
        if attente:
            return render(request, "users/login.html", {
                "form": LoginForm(request),
                "suite": _page_suivante(request),
                "blocage": f'Trop de tentatives : la connexion est bloquée pendant encore '
                           f'{attente} seconde{"s" if attente > 1 else ""}.',
            })
        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            if not securite.double_auth_active():
                # Development machine with M2_DOUBLE_AUTH=0: no e-mailed code.
                securite.logger.warning('connexion_sans_code user_id=%s (M2_DOUBLE_AUTH=0)', user.pk)
                return _ouvrir_session(request, user, user.backend, _page_suivante(request))
            if not user.email:
                form.add_error(None, 'Aucune adresse e-mail n’est associée à ce compte : la double '
                                     'authentification est impossible. Contactez l’administration.')
            else:
                securite.demarrer_verification(request, user, _page_suivante(request))
                return redirect('users:verification')
        else:
            securite.enregistrer_echec(identifiant, _adresse_ip(request))
    else:
        form = LoginForm(request)
    return render(request, "users/login.html", {
        "form": form, "suite": _page_suivante(request), "double_auth": securite.double_auth_active(),
    })


def verification_view(request):
    """Step 2: the 6-digit code sent by e-mail (mandatory for every account)."""
    en_cours = securite.verification_en_cours(request)
    if not en_cours:
        return redirect('users:login')
    user = get_user_model().objects.filter(pk=en_cours['user_id'], is_active=True).first()
    if user is None:
        securite.abandonner_verification(request)
        return redirect('users:login')

    form = CodeConnexionForm()
    if request.method == 'POST' and request.POST.get('renvoyer'):
        attente = securite.renvoyer_code(request, user)
        if attente > 0:
            messages.info(request, f'Patientez encore {attente} s avant de demander un nouveau code.')
        elif attente < 0:
            messages.error(request, 'Nombre maximal de renvois atteint : recommencez la connexion.')
        elif not securite.verification_en_cours(request).get('envoi_echoue'):
            messages.success(request, 'Un nouveau code vient d’être envoyé.')
        return redirect('users:verification')

    if request.method == 'POST':
        form = CodeConnexionForm(request.POST)
        if form.is_valid():
            resultat = securite.controler_code(request, form.cleaned_data['code'])
            if resultat == 'ok':
                suite = en_cours.get('suite') or reverse('chat:conversation')
                securite.abandonner_verification(request)
                return _ouvrir_session(request, user, en_cours['backend'], suite)
            if resultat == 'epuise':
                securite.abandonner_verification(request)
                securite.enregistrer_echec(user.get_username(), _adresse_ip(request))
                messages.error(request, 'Trop de codes erronés : recommencez la connexion.')
                return redirect('users:login')
            if resultat == 'expire':
                form.add_error('code', 'Ce code a expiré : demandez-en un nouveau.')
            else:
                form.add_error('code', 'Code incorrect.')
    etat = securite.etat_verification(securite.verification_en_cours(request))
    return render(request, 'users/verification.html', {
        'form': form,
        'email_masque': securite.masquer_email(user.email),
        'validite_minutes': int(securite.VALIDITE_CODE.total_seconds() // 60),
        'compteur': f"{etat['secondes_restantes'] // 60:02d}:{etat['secondes_restantes'] % 60:02d}",
        **etat,
    })


def inscription_view(request):
    """Create an inactive account without role; an administrator activates it."""
    if request.user.is_authenticated:
        return redirect("chat:conversation")
    if request.method == "POST":
        if not securite.inscription_autorisee(_adresse_ip(request)):
            return render(request, "users/register.html", {
                "form": InscriptionForm(),
                "limite": "Trop de demandes d’inscription en peu de temps. Réessayez dans une minute.",
            }, status=429)
        form = InscriptionForm(request.POST)
        if form.is_valid():
            form.save()
            return render(request, "users/register.html", {"inscription_enregistree": True})
    else:
        form = InscriptionForm()
    return render(request, "users/register.html", {"form": form})


@login_required
def logout_view(request):
    if request.method == "POST":
        logout(request)
    return redirect("users:login")
