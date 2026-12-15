from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings

from knowledge.access import DIRECTION_GROUP, STAFF_GROUP, STUDENT_GROUP
from django.urls import NoReverseMatch, reverse

from .models import User


VALID_SIGNUP = {
    "username": "nouvel.etudiant",
    "first_name": "Awa",
    "last_name": "Diop",
    "email": "awa.diop@example.org",
    "password1": "Un mot de passe solide 2026!",
    "password2": "Un mot de passe solide 2026!",
}


class InscriptionTests(TestCase):
    """Inscription publique, option A : compte inactif, sans rôle, activé par un administrateur."""

    def test_inscription_page_is_accessible(self):
        response = self.client.get(reverse("users:inscription"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Créer un compte")

    def test_valid_signup_creates_inactive_account_without_role(self):
        response = self.client.post(reverse("users:inscription"), VALID_SIGNUP)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "activé par un administrateur")
        user = User.objects.get(username="nouvel.etudiant")
        self.assertFalse(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.groups.count(), 0)
        self.assertEqual(user.email, "awa.diop@example.org")
        self.assertTrue(user.check_password("Un mot de passe solide 2026!"))

    def test_injected_privilege_fields_are_ignored(self):
        group = Group.objects.get(name=STAFF_GROUP)
        payload = dict(VALID_SIGNUP, is_staff="on", is_superuser="on",
                       is_active="on", groups=[group.pk])
        self.client.post(reverse("users:inscription"), payload)
        user = User.objects.get(username="nouvel.etudiant")
        self.assertFalse(user.is_active)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(user.groups.count(), 0)

    def test_signed_up_account_cannot_log_in_before_activation(self):
        self.client.post(reverse("users:inscription"), VALID_SIGNUP)
        response = self.client.post(
            reverse("users:login"),
            {"username": "nouvel.etudiant", "password": "Un mot de passe solide 2026!"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_email_is_required(self):
        payload = dict(VALID_SIGNUP, email="")
        response = self.client.post(reverse("users:inscription"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="nouvel.etudiant").exists())

    def test_email_must_be_unique_case_insensitive(self):
        User.objects.create_user(username="existant", email="Awa.Diop@Example.org",
                                 password="Autre mot de passe 2026!")
        response = self.client.post(reverse("users:inscription"), VALID_SIGNUP)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="nouvel.etudiant").exists())
        self.assertContains(response, "déjà utilisée")

    def test_weak_password_is_refused(self):
        payload = dict(VALID_SIGNUP, password1="1234", password2="1234")
        self.client.post(reverse("users:inscription"), payload)
        self.assertFalse(User.objects.filter(username="nouvel.etudiant").exists())

    def test_authenticated_user_is_redirected_to_chat(self):
        user = User.objects.create_user(username="deja", password="Mot de passe 2026!")
        self.client.force_login(user)
        response = self.client.get(reverse("users:inscription"))
        self.assertRedirects(response, reverse("chat:conversation"),
                             fetch_redirect_response=False)

    def test_old_register_url_still_returns_404(self):
        response = self.client.get("/users/register/")
        self.assertEqual(response.status_code, 404)
        with self.assertRaises(NoReverseMatch):
            reverse("users:register")

    def test_login_page_links_to_inscription(self):
        response = self.client.get(reverse("users:login"))
        self.assertContains(response, reverse("users:inscription"))


class ActivationAdminTests(TestCase):
    """Un administrateur active le compte et lui attribue un rôle."""

    def setUp(self):
        self.admin_user = User.objects.create_superuser(
            username="admin", email="admin@example.org", password="Admin mot de passe 2026!"
        )
        self.pending = User.objects.create_user(
            username="en.attente", password="Mot de passe 2026!", is_active=False
        )
        self.client.force_login(self.admin_user)

    def _run_action(self, action):
        return self.client.post(
            reverse("admin:users_user_changelist"),
            {"action": action, "_selected_action": [self.pending.pk]},
        )

    def test_activate_as_student(self):
        self._run_action("activer_comme_etudiant")
        self.pending.refresh_from_db()
        self.assertTrue(self.pending.is_active)
        self.assertEqual(
            list(self.pending.groups.values_list("name", flat=True)), [STUDENT_GROUP]
        )

    def test_activate_as_direction(self):
        self._run_action("activer_comme_direction_des_etudes")
        self.pending.refresh_from_db()
        self.assertTrue(self.pending.is_active)
        self.assertTrue(self.pending.groups.filter(name=DIRECTION_GROUP).exists())

    def test_view_only_staff_cannot_use_activation_actions(self):
        from django.contrib.auth.models import Permission

        viewer = User.objects.create_user(username="lecteur", password="Mot de passe 2026!",
                                          is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_user"))
        self.client.force_login(viewer)
        self.client.post(
            reverse("admin:users_user_changelist"),
            {"action": "activer_comme_administrateur_documentaire",
             "_selected_action": [self.pending.pk]},
        )
        self.pending.refresh_from_db()
        self.assertFalse(self.pending.is_active)
        self.assertEqual(self.pending.groups.count(), 0)

    def test_every_role_has_an_activation_action(self):
        from django.contrib import admin as django_admin
        actions = django_admin.site._registry[User].get_actions(
            self.client.get(reverse("admin:users_user_changelist")).wsgi_request
        )
        for name in (
            "activer_comme_etudiant", "activer_comme_personnel",
            "activer_comme_enseignant", "activer_comme_direction_des_etudes",
            "activer_comme_communication", "activer_comme_administrateur_documentaire",
        ):
            self.assertIn(name, actions)


@override_settings(M2_DOUBLE_AUTH=True)  # these tests check the e-mailed code
class AuthenticationTests(TestCase):
    """login/logout continuent de fonctionner normalement."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", password="A secure password 123!"
        )

    def test_login_with_valid_credentials_redirects(self):
        # Since 15/12/2026 the password leads to the e-mailed code (mandatory
        # double authentication, users.test_securite_connexion).
        self.user.email = "alice@estm.sn"
        self.user.save()
        response = self.client.post(
            reverse("users:login"),
            {"username": "alice", "password": "A secure password 123!"},
        )
        self.assertRedirects(response, reverse("users:verification"), fetch_redirect_response=False)

    def test_login_with_invalid_credentials_stays_on_login(self):
        response = self.client.post(
            reverse("users:login"),
            {"username": "alice", "password": "wrong"},
        )
        self.assertEqual(response.status_code, 200)

    def test_login_page_is_accessible(self):
        response = self.client.get(reverse("users:login"))
        self.assertEqual(response.status_code, 200)

    def test_logout_redirects_to_login(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("users:logout"))
        self.assertRedirects(response, reverse("users:login"))

    def test_password_is_hashed_not_stored_in_clear(self):
        self.assertTrue(self.user.check_password("A secure password 123!"))
        self.assertNotEqual(self.user.password, "A secure password 123!")


@override_settings(M2_DOUBLE_AUTH=True)  # these tests check the e-mailed code
class AdminRegistrationTests(TestCase):
    """Le modèle User est disponible dans Django Admin."""

    def test_user_model_is_registered_in_admin(self):
        from django.contrib import admin as django_admin
        self.assertIn(User, django_admin.site._registry)

    def test_user_admin_uses_django_user_admin(self):
        from django.contrib import admin as django_admin
        registered_admin = django_admin.site._registry[User]
        self.assertIsInstance(registered_admin, DjangoUserAdmin)

    def test_admin_created_user_can_login(self):
        """Un utilisateur créé programmatiquement (comme le ferait l'admin) peut se connecter."""
        from django.core import mail
        import re
        User.objects.create_user(
            username="bob_admin_created",
            password="SecurePass456!",
            email="bob@estm.sn",
        )
        self.client.post(
            reverse("users:login"),
            {"username": "bob_admin_created", "password": "SecurePass456!"},
        )
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(reverse("users:verification"), {"code": code})
        self.assertRedirects(response, reverse("chat:conversation"), fetch_redirect_response=False)
        self.assertEqual(self.client.session["_auth_user_id"],
                         str(User.objects.get(username="bob_admin_created").pk))


class AffichageMotDePasseTests(TestCase):
    """The password fields get an eye button (static/js/venus-auth.js)."""

    def test_login_and_signup_pages_load_the_password_toggle(self):
        for nom in ('users:login', 'users:inscription'):
            with self.subTest(page=nom):
                reponse = self.client.get(reverse(nom))
                self.assertContains(reponse, 'js/venus-auth.js')
                self.assertContains(reponse, 'type="password"')


class PasDeJavascriptEnLigneTests(TestCase):
    """The Content-Security-Policy blocks onclick=/onchange= attributes: none may remain."""

    def test_templates_have_no_inline_event_handlers(self):
        import re
        from pathlib import Path
        from django.conf import settings

        fautifs = []
        for gabarit in Path(settings.BASE_DIR, "templates").rglob("*.html"):
            for numero, ligne in enumerate(gabarit.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"\son[a-z]+\s*=", ligne):
                    fautifs.append(f"{gabarit.name}:{numero}")
        self.assertEqual(fautifs, [])
