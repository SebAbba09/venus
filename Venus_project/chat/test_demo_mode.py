"""Demo option B display: Stub generator announced, never presented as a real answer.

The flag must be true exactly when get_generator() yields the Stub. Reads
settings only; no generator is loaded (the transformers backend is never
instantiated here). No PostgreSQL needed.
"""
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from users.models import User

from .services import GeneratorConfigurationError, get_generator, reset_generator_cache
from .views import _generation_disabled

BANNER = "Mode démonstration"


class GenerationDisabledFlagTests(SimpleTestCase):
    def test_flag_follows_the_backend_setting(self):
        for value, expected in (
            ("stub", True), (" STUB ", True), ("Stub", True),
            ("", False), ("   ", False), (None, False), (0, False),
            ("transformers", False), ("Transformers", False), ("stubb", False),
        ):
            with self.subTest(value=value):
                with override_settings(M2_GENERATOR_BACKEND=value):
                    self.assertIs(_generation_disabled(), expected)

    @patch("chat.views.settings", SimpleNamespace())
    def test_missing_setting_defaults_to_stub_like_get_generator(self):
        self.assertIs(_generation_disabled(), True)

    def test_flag_matches_get_generator_without_loading_a_model(self):
        # "transformers" is excluded: building it would validate a snapshot.
        for value in ("stub", " STUB ", "", "   ", "stubb", "unknown"):
            with self.subTest(value=value):
                with override_settings(M2_GENERATOR_BACKEND=value):
                    reset_generator_cache()
                    try:
                        is_stub = get_generator().backend_name == "stub"
                    except GeneratorConfigurationError:
                        is_stub = False
                    finally:
                        reset_generator_cache()
                    self.assertIs(_generation_disabled(), is_stub)


@patch("chat.views.get_generator", side_effect=AssertionError("generator must not be built"))
class ConversationPageDemoModeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="demo_mode_user", password="A secure password 123!"
        )
        self.client.force_login(self.user)
        self.url = reverse("chat:conversation")

    @override_settings(M2_GENERATOR_BACKEND="stub")
    def test_stub_backend_shows_banner_and_flag(self, get_generator_mock):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-generation-disabled="true"')
        self.assertContains(response, BANNER)
        get_generator_mock.assert_not_called()

    @override_settings(M2_GENERATOR_BACKEND="transformers")
    def test_real_backend_has_no_banner(self, get_generator_mock):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-generation-disabled="false"')
        self.assertNotContains(response, BANNER)
        get_generator_mock.assert_not_called()

    @override_settings(M2_GENERATOR_BACKEND="")
    def test_empty_backend_shows_no_demo_banner(self, get_generator_mock):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-generation-disabled="false"')
        self.assertNotContains(response, BANNER)
        get_generator_mock.assert_not_called()
