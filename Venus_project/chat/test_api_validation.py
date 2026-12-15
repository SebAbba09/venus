"""Contract tests for the input validation of POST /chat/message/ (variant A).

conversation_id accepts a positive JSON integer or a string of ASCII digits
("12", "0012"). Anything else gives HTTP 400; only an absent or null field
starts a new conversation. Invalid input never gives HTTP 500, persists
nothing and does not call the RAG. No PostgreSQL, no model.
"""
import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from users.models import User

from .models import Conversation, Message
from .rag import RagOutcome
from .services import GeneratedResponse, StubGenerator
from .views import _MAX_CONVERSATION_ID_STRING_LENGTH, _parse_conversation_id


def _answered_outcome():
    return RagOutcome(
        "answered",
        GeneratedResponse(
            text="Réponse valide.",
            model_name="test-generator",
            backend="stub",
            sources=[],
        ),
        [],
        1,
    )


class ParseConversationIdTests(SimpleTestCase):
    def test_accepted_forms(self):
        for value, expected in (
            (1, 1),
            (12, 12),
            (2**63 - 1, 2**63 - 1),
            ("1", 1),
            ("12", 12),
            ("0012", 12),
            ("9223372036854775807", 2**63 - 1),
            ("0" * (_MAX_CONVERSATION_ID_STRING_LENGTH - 1) + "7", 7),
        ):
            with self.subTest(value=value):
                self.assertEqual(_parse_conversation_id(value), expected)

    def test_rejected_forms(self):
        for value in (
            True, False, 1.5, 12.0, [1], {"id": 1}, "",
            " 12", "12 ", "+12", "-12", "1e3", "1_000", "12.0", "0x1F",
            "\u0661\u0662",  # Arabic-Indic digits, not ASCII
            "\uff11\uff12",  # full-width digits, not ASCII
            0, -1, "0", "000",
            2**63, "9223372036854775808",
        ):
            with self.subTest(value=value):
                self.assertIsNone(_parse_conversation_id(value))

    def test_overlong_numeric_string_is_rejected_before_conversion(self):
        # Strings above 4300 digits make int() raise ValueError (Python's
        # default int_max_str_digits): returning None here, instead of
        # raising, proves the length check runs before any conversion.
        for value in (
            "0" * _MAX_CONVERSATION_ID_STRING_LENGTH + "1",
            "1" * 5000,
            "9" * 100_000,
        ):
            with self.subTest(length=len(value)):
                self.assertIsNone(_parse_conversation_id(value))


@patch("chat.views.get_generator", return_value=StubGenerator())
@patch("chat.views.answer_with_retrieval", return_value=_answered_outcome())
class MessageInputValidationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="validation_user", password="A secure password 123!"
        )
        self.client.force_login(self.user)
        self.url = reverse("chat:message")

    def _post_raw(self, body):
        return self.client.post(self.url, data=body, content_type="application/json")

    def _post(self, payload):
        return self._post_raw(json.dumps(payload))

    def _assert_rejected(self, response, status, code, rag):
        self.assertEqual(response.status_code, status)
        data = response.json()
        self.assertEqual(data["code"], code)
        self.assertIsInstance(data["error"], str)
        self.assertNotIn("response", data)
        rag.assert_not_called()
        self.assertFalse(Message.objects.exists())
        self.assertFalse(Conversation.objects.filter(user=self.user).exists())

    # --- body -------------------------------------------------------------

    def test_malformed_json_is_400(self, rag, _):
        response = self._post_raw("not-json")
        self._assert_rejected(response, 400, "invalid_json", rag)
        self.assertIn("Invalid JSON", response.json()["error"])

    def test_non_utf8_body_is_400(self, rag, _):
        response = self._post_raw(b'{"message": "\xff"}')
        self._assert_rejected(response, 400, "invalid_json", rag)

    def test_valid_json_that_is_not_an_object_is_400(self, rag, _):
        for body in ("[]", '["Bonjour"]', '"Bonjour"', "42", "null", "true"):
            with self.subTest(body=body):
                response = self._post_raw(body)
                self._assert_rejected(response, 400, "invalid_payload", rag)

    def test_missing_or_blank_message_is_400(self, rag, _):
        for payload in ({}, {"message": ""}, {"message": "   "}, {"message": 3}):
            with self.subTest(payload=payload):
                response = self._post(payload)
                self._assert_rejected(response, 400, "empty_message", rag)

    # --- conversation_id: rejected forms ----------------------------------

    def test_conversation_id_of_unexpected_type_or_format_is_400(self, rag, _):
        for value in (
            "abc", "", " 12", "12 ", "+12", "-12", "1e3", "12.0",
            1.5, [1], {"id": 1}, True, False,
        ):
            with self.subTest(value=value):
                response = self._post({"message": "Bonjour", "conversation_id": value})
                self._assert_rejected(response, 400, "invalid_conversation_id", rag)

    def test_conversation_id_zero_or_out_of_range_is_400(self, rag, _):
        for value in (0, -1, "0", "000", 2**63, "9223372036854775808"):
            with self.subTest(value=value):
                response = self._post({"message": "Bonjour", "conversation_id": value})
                self._assert_rejected(response, 400, "invalid_conversation_id", rag)

    def test_overlong_numeric_string_conversation_id_is_400(self, rag, _):
        for value in ("0" * _MAX_CONVERSATION_ID_STRING_LENGTH + "1", "1" * 5000):
            with self.subTest(length=len(value)):
                response = self._post({"message": "Bonjour", "conversation_id": value})
                self._assert_rejected(response, 400, "invalid_conversation_id", rag)

    def test_unknown_conversation_id_is_404(self, rag, _):
        for value in (2**62, str(2**62)):
            with self.subTest(value=value):
                response = self._post({"message": "Bonjour", "conversation_id": value})
                self._assert_rejected(response, 404, "conversation_not_found", rag)

    def test_other_user_conversation_is_404_and_untouched(self, rag, _):
        other = User.objects.create_user(
            username="validation_other", password="A secure password 123!"
        )
        conversation = Conversation.objects.create(user=other)
        for value in (conversation.pk, str(conversation.pk)):
            with self.subTest(value=value):
                response = self._post({"message": "Bonjour", "conversation_id": value})
                self._assert_rejected(response, 404, "conversation_not_found", rag)
        self.assertEqual(conversation.messages.count(), 0)

    # --- valid requests ----------------------------------------------------

    def test_absent_or_null_conversation_id_starts_a_new_conversation(self, rag, _):
        for payload in ({"message": "Bonjour"}, {"message": "Bonjour", "conversation_id": None}):
            with self.subTest(payload=payload):
                before = Conversation.objects.filter(user=self.user).count()
                response = self._post(payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    Conversation.objects.filter(user=self.user).count(), before + 1
                )

    def test_numeric_string_conversation_id_reuses_the_conversation(self, rag, _):
        first = self._post({"message": "Bonjour"})
        conversation_id = first.json()["conversation_id"]
        for value in (str(conversation_id), "00" + str(conversation_id)):
            with self.subTest(value=value):
                response = self._post({"message": "Suite", "conversation_id": value})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["conversation_id"], conversation_id)
        self.assertEqual(Conversation.objects.filter(user=self.user).count(), 1)
        self.assertEqual(Message.objects.filter(conversation_id=conversation_id).count(), 6)

    def test_valid_request_keeps_the_response_contract(self, rag, _):
        first = self._post({"message": "Bonjour"})
        self.assertEqual(first.status_code, 200)
        conversation_id = first.json()["conversation_id"]

        response = self._post({"message": "Suite", "conversation_id": conversation_id})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            set(data),
            # message_id (15/12/2026): lets the page send « utile / pas utile ».
            {"conversation_id", "message_id", "response", "model", "backend", "sources", "rag"},
        )
        self.assertIsInstance(data["conversation_id"], int)
        self.assertIsInstance(data["message_id"], int)
        self.assertEqual(data["conversation_id"], conversation_id)
        self.assertEqual(Message.objects.filter(conversation_id=conversation_id).count(), 4)
