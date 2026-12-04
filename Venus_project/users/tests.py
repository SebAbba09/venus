from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from .models import User


class RegistrationDisabledTests(TestCase):
    """L'inscription publique est désactivée.

    /users/register/ doit retourner 404.
    Aucun compte ne peut être créé par HTTP public.
    """

    def test_register_url_returns_404(self):
        response = self.client.get("/users/register/")
        self.assertEqual(response.status_code, 404)

    def test_register_url_post_returns_404(self):
        response = self.client.post(
            "/users/register/",
            {"username": "intrus", "password1": "TestPass123!", "password2": "TestPass123!"},
        )
        self.assertEqual(response.status_code, 404)

    def test_register_url_post_creates_no_account(self):
        self.client.post(
            "/users/register/",
            {"username": "intrus", "password1": "TestPass123!", "password2": "TestPass123!"},
        )
        self.assertFalse(User.objects.filter(username="intrus").exists())

    def test_register_name_has_no_route(self):
        with self.assertRaises(NoReverseMatch):
            reverse("users:register")


class AuthenticationTests(TestCase):
    """login/logout continuent de fonctionner normalement."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice", password="A secure password 123!"
        )

    def test_login_with_valid_credentials_redirects(self):
        response = self.client.post(
            reverse("users:login"),
            {"username": "alice", "password": "A secure password 123!"},
        )
        self.assertRedirects(response, reverse("chat:conversation"))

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
        admin_created = User.objects.create_user(
            username="bob_admin_created",
            password="SecurePass456!",
        )
        response = self.client.post(
            reverse("users:login"),
            {"username": "bob_admin_created", "password": "SecurePass456!"},
        )
        self.assertRedirects(response, reverse("chat:conversation"))
        self.assertEqual(response.wsgi_request.user, admin_created)
