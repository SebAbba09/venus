"""Forgotten password (15/12/2026).

Django's reset views, with:
* the same answer whether the address belongs to an account or not;
* limits per address (requests) and per mailbox (e-mails);
* a link valid one hour and only once (PASSWORD_RESET_TIMEOUT, token);
* the login lock cleared and the user told once the password is changed.
After the change the user signs in normally, e-mailed code included.
"""
from django.contrib.auth import views as auth_views
from django.shortcuts import render
from django.urls import reverse_lazy

from . import securite
from .forms import FormulaireMotDePasseOublie, FormulaireNouveauMotDePasse


def _adresse_ip(request):
    return request.META.get('REMOTE_ADDR', '')


class OubliView(auth_views.PasswordResetView):
    template_name = 'users/mdp_oublie.html'
    form_class = FormulaireMotDePasseOublie
    email_template_name = 'users/emails/mdp_reinitialisation.txt'
    subject_template_name = 'users/emails/mdp_reinitialisation_sujet.txt'
    success_url = reverse_lazy('users:mdp-envoye')

    def post(self, request, *args, **kwargs):
        if not securite.reinitialisation_autorisee(_adresse_ip(request)):
            return render(request, self.template_name, {
                'form': self.form_class(),
                'limite': 'Trop de demandes en peu de temps. Réessayez dans une minute.',
            }, status=429)
        return super().post(request, *args, **kwargs)


class EnvoyeView(auth_views.PasswordResetDoneView):
    template_name = 'users/mdp_envoye.html'


class NouveauView(auth_views.PasswordResetConfirmView):
    template_name = 'users/mdp_nouveau.html'
    form_class = FormulaireNouveauMotDePasse
    success_url = reverse_lazy('users:mdp-modifie')

    def form_valid(self, form):
        reponse = super().form_valid(form)
        user = form.user
        securite.effacer_echecs(user.get_username())
        securite.notifier_mot_de_passe_modifie(user, _adresse_ip(self.request))
        securite.logger.info('mot_de_passe_reinitialise user_id=%s', user.pk)
        return reponse


class ModifieView(auth_views.PasswordResetCompleteView):
    template_name = 'users/mdp_modifie.html'
