from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm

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


class InscriptionForm(UserCreationForm):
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
