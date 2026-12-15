from django import forms
from django.contrib.auth.forms import (
    AuthenticationForm,
    PasswordResetForm,
    SetPasswordForm,
    UserCreationForm,
)

from . import securite
from .models import User


class LoginForm(AuthenticationForm):
    # Same message for a wrong password, an unknown or an inactive account:
    # nothing tells which accounts exist.
    error_messages = {
        "invalid_login": "Identifiant ou mot de passe incorrect.",
        "inactive": "Identifiant ou mot de passe incorrect.",
    }

    class Meta:
        model = User
        fields = ("username", "password")


_MESSAGES_MOT_DE_PASSE = {
    'password_too_short': 'Ce mot de passe est trop court : 12 caractères au minimum.',
    'password_too_similar': 'Ce mot de passe ressemble trop à vos informations personnelles.',
    'password_too_common': 'Ce mot de passe est trop courant : choisissez-en un autre.',
    'password_entirely_numeric': 'Ce mot de passe ne peut pas contenir que des chiffres.',
    'password_mismatch': 'Les deux mots de passe ne correspondent pas.',
}


class MessagesMotDePasseFr:
    """Django runs here in English: password errors are given in French."""

    def full_clean(self):
        super().full_clean()
        if not self._errors:
            return
        for champ, erreurs in list(self._errors.as_data().items()):
            self._errors[champ] = self.error_class([
                forms.ValidationError(_MESSAGES_MOT_DE_PASSE[e.code], code=e.code)
                if e.code in _MESSAGES_MOT_DE_PASSE else e
                for e in erreurs
            ])


class FormulaireMotDePasseOublie(PasswordResetForm):
    email = forms.EmailField(
        label='Adresse e-mail du compte', max_length=254,
        widget=forms.EmailInput(attrs={'autocomplete': 'email', 'autofocus': True}),
    )

    def send_mail(self, subject_template_name, email_template_name, context,
                  from_email, to_email, html_email_template_name=None):
        if not securite.reinitialisation_par_email_autorisee(to_email):
            securite.logger.warning('reinitialisation_ignoree user_id=%s (trop de demandes)',
                                    context['user'].pk)
            return
        try:
            super().send_mail(subject_template_name, email_template_name, context,
                              from_email, to_email, html_email_template_name)
        except Exception as exc:  # the page must not reveal or crash on an SMTP error
            securite.logger.error('envoi_reinitialisation_echoue user_id=%s erreur=%s',
                                  context['user'].pk, exc.__class__.__name__)
            return
        securite.logger.info('reinitialisation_envoyee user_id=%s', context['user'].pk)


class FormulaireNouveauMotDePasse(MessagesMotDePasseFr, SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_password1'].label = 'Nouveau mot de passe'
        self.fields['new_password1'].help_text = '12 caractères au minimum.'
        self.fields['new_password2'].label = 'Confirmation du mot de passe'
        self.fields['new_password2'].help_text = ''


class InscriptionForm(MessagesMotDePasseFr, UserCreationForm):
    """Public sign-up (option A, 14/12/2026).

    The account is created inactive, without any group and without staff or
    superuser rights: nobody can grant themselves access.  An administrator
    activates it and assigns its role (users.admin actions).  Only the fields
    listed in Meta are read from the request; any other posted field
    (is_active, is_staff, groups...) is ignored by the ModelForm.
    """

    first_name = forms.CharField(label="Prénom", max_length=150)
    last_name = forms.CharField(label="Nom", max_length=150)
    email = forms.EmailField(label="Adresse e-mail", max_length=254)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email")
        labels = {"username": "Identifiant"}

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("Cette adresse e-mail est déjà utilisée.")
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.is_active = False
        user.is_staff = False
        user.is_superuser = False
        if commit:
            user.save()
            user.groups.clear()
        return user


class CodeConnexionForm(forms.Form):
    """Second step of the login: the 6-digit code received by e-mail."""

    code = forms.RegexField(
        label='Code reçu par e-mail',
        regex=r'^\s*\d{6}\s*$',
        error_messages={'invalid': 'Le code contient 6 chiffres.'},
        widget=forms.TextInput(attrs={
            'inputmode': 'numeric', 'autocomplete': 'one-time-code', 'maxlength': '6',
            'pattern': '[0-9]{6}', 'autofocus': True,
        }),
    )
