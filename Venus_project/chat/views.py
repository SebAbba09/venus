import json
import logging

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST
from django.db import transaction

from .sources import enrichir_sources, grouper_sources
from .models import AvisReponse, Conversation, Message
from .rag import INSUFFICIENT_CONTEXT_MESSAGE, answer_with_retrieval
from .services import GeneratorConfigurationError, get_generator


logger = logging.getLogger(__name__)

QWEN3_PROVIDER = "qwen3"
ERROR_MESSAGES = {
    "retrieval_not_configured": (
        "La recherche documentaire n\u2019est pas configurée sur ce serveur : "
        "l\u2019assistant ne peut pas encore répondre à partir des documents. "
        "Prévenez l\u2019administrateur."
    ),
}


def _retrieval_configured():
    """True when the embedding provider setting selects Qwen3, the only profile
    retrieval accepts (knowledge.retrieval). Reads the setting only."""
    provider = getattr(settings, "M2_EMBEDDING_PROVIDER", "stub")
    return isinstance(provider, str) and provider.strip().lower() == QWEN3_PROVIDER


def _generation_disabled():
    """True only when get_generator() would return the offline Stub (option B).

    Mirrors chat.services.get_generator(): a missing setting defaults to
    "stub"; an empty, non-string or unknown value is NOT the Stub (the API
    then answers 503 generator_configuration_error), so no demo banner is
    shown. Reads the setting only; never instantiates or loads a generator.
    """
    backend = getattr(settings, "M2_GENERATOR_BACKEND", "stub")
    if not isinstance(backend, str):
        return False
    return backend.strip().lower() == "stub"


def _messages_visibles(conversation):
    """Messages shown again: only those after the R1 cutoff, in order."""
    return conversation.messages.filter(
        created_at__gte=settings.M2_CHAT_HISTORY_NOT_BEFORE,
    ).order_by("created_at", "pk")


@login_required
def conversation_view(request, conversation_id=None):
    conversation = None
    messages_affiches = []
    if conversation_id is not None:
        conversation = get_object_or_404(Conversation, pk=conversation_id, user=request.user)
        messages_affiches = list(_messages_visibles(conversation))
        for message in messages_affiches:
            message.groupes_sources = grouper_sources(message.sources) if message.sources else []
    return render(
        request,
        "chat/conversation.html",
        {
            "generation_disabled": _generation_disabled(),
            "retrieval_configured": _retrieval_configured(),
            "conversation": conversation,
            "messages_affiches": messages_affiches,
        },
    )


@login_required
def recherche_view(request):
    """Find a conversation of the user by a word of a question or an answer."""
    q = (request.GET.get("q") or "").strip()[:200]
    conversations = Conversation.objects.filter(
        user=request.user,
        updated_at__gte=settings.M2_CHAT_HISTORY_NOT_BEFORE,
    ).exclude(titre="")
    resultats = []
    if q:
        correspondances = Message.objects.filter(
            conversation__in=conversations,
            created_at__gte=settings.M2_CHAT_HISTORY_NOT_BEFORE,
            content__icontains=q,
        ).select_related("conversation").order_by("-created_at")
        vues = set()
        for message in correspondances[:300]:
            if message.conversation_id in vues:
                continue
            vues.add(message.conversation_id)
            position = message.content.lower().find(q.lower())
            debut = max(0, position - 60)
            extrait = ("…" if debut else "") + message.content[debut:position + len(q) + 90]
            resultats.append({"conversation": message.conversation, "extrait": extrait.strip()})
            if len(resultats) >= 50:
                break
    else:
        resultats = [{"conversation": c, "extrait": ""} for c in conversations.order_by("-updated_at")[:50]]
    return render(request, "chat/recherche.html", {"q": q, "resultats": resultats})


@login_required
@require_POST
def supprimer_conversation_view(request, conversation_id):
    conversation = get_object_or_404(Conversation, pk=conversation_id, user=request.user)
    conversation.delete()
    return redirect("chat:conversation")


def _get_recent_messages(conversation, limit=None):
    limit = limit or getattr(settings, 'M2_CONTEXT_MESSAGE_LIMIT', 8)
    # R1: messages older than the confidentiality fix are never re-injected
    # into the generator context (they may quote documents this user can no
    # longer read).  The filter runs BEFORE the limit; nothing is deleted.
    # The setting is mandatory: no fallback re-enables the old history.
    not_before = settings.M2_CHAT_HISTORY_NOT_BEFORE
    messages = list(
        conversation.messages.filter(created_at__gte=not_before)
        .order_by('-created_at')
        .values('role', 'content')[:limit]
    )
    return [
        {"role": item["role"], "content": item["content"]}
        for item in reversed(messages)
    ]


# Upper bound of the BigAutoField primary key (signed 64-bit integer).
_MAX_CONVERSATION_ID = 2**63 - 1
# Longest accepted numeric string. 2**63 - 1 has 19 digits; the margin allows
# a few leading zeros ("0012") while refusing excessively long strings before
# any int() conversion.
_MAX_CONVERSATION_ID_STRING_LENGTH = 25


def _bad_request(message, code):
    return JsonResponse({"error": message, "code": code}, status=400)


def _parse_conversation_id(value):
    """Return a positive int id, or None if `value` is not an accepted form.

    Accepted: a JSON integer, or a non-empty string of ASCII digits only
    (e.g. "12", "0012"), within [1, 2**63 - 1].
    Rejected: booleans, floats, signs, spaces, empty or overlong strings,
    non-ASCII digits and any other type.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        candidate = value
    elif isinstance(value, str):
        if not (
            0 < len(value) <= _MAX_CONVERSATION_ID_STRING_LENGTH
            and value.isascii()
            and value.isdigit()
        ):
            return None
        candidate = int(value)
    else:
        return None
    if not 1 <= candidate <= _MAX_CONVERSATION_ID:
        return None
    return candidate


@login_required
@require_http_methods(["POST"])
def message_view(request):
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _bad_request("Invalid JSON.", "invalid_json")
    if not isinstance(payload, dict):
        return _bad_request("JSON body must be an object.", "invalid_payload")

    content = payload.get("message", "")
    if not isinstance(content, str) or not content.strip():
        return _bad_request("Message cannot be empty.", "empty_message")

    # Only an absent or null conversation_id starts a new conversation.
    raw_conversation_id = payload.get("conversation_id")
    conversation_id = None
    if raw_conversation_id is not None:
        conversation_id = _parse_conversation_id(raw_conversation_id)
        if conversation_id is None:
            return _bad_request(
                "conversation_id must be a positive integer.",
                "invalid_conversation_id",
            )

    if conversation_id is not None:
        conversation = Conversation.objects.filter(
            id=conversation_id,
            user=request.user,
        ).first()
        if conversation is None:
            return JsonResponse(
                {"error": "Conversation not found.", "code": "conversation_not_found"},
                status=404,
            )
        recent_messages = _get_recent_messages(conversation)
    else:
        conversation = None
        recent_messages = []
    recent_messages.append({"role": Message.Role.USER, "content": content.strip()})
    try:
        generator = get_generator()
    except GeneratorConfigurationError:
        logger.exception("Chat generator configuration error")
        return JsonResponse(
            {
                "error": "Text generation is temporarily unavailable.",
                "code": "generator_configuration_error",
            },
            status=503,
        )
    outcome = answer_with_retrieval(
        content.strip(), request.user, recent_messages, generator
    )
    if outcome.status == "error":
        code = outcome.error_code or "rag_unavailable"
        return JsonResponse(
            {
                "error": ERROR_MESSAGES.get(code, "Document response temporarily unavailable."),
                "code": code,
            },
            status=503,
        )
    if outcome.status == "insufficient_context":
        response_text = INSUFFICIENT_CONTEXT_MESSAGE
        response_model = "rag-abstention"
        response_backend = None
    else:
        response_text = outcome.response.text
        response_model = outcome.response.model_name
        response_backend = outcome.response.backend

    sources = enrichir_sources(outcome.sources or [])
    with transaction.atomic():
        if conversation is None:
            conversation = Conversation.objects.create(user=request.user)
        Message.objects.create(
            conversation=conversation,
            role=Message.Role.USER,
            content=content.strip(),
        )
        assistant_message = Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content=response_text,
            sources=sources,
        )
        # Most recent conversations first in the side list.
        if not conversation.titre:
            conversation.titre = " ".join(content.split())[:120]
        conversation.updated_at = timezone.now()
        conversation.save(update_fields=["titre", "updated_at"])

    return JsonResponse(
        {
            "conversation_id": conversation.id,
            # Lets the page send « utile / pas utile » on this answer.
            "message_id": assistant_message.id,
            "response": response_text,
            "model": response_model,
            "backend": response_backend or "rag-abstention",
            "sources": sources,
            "rag": {
                "status": outcome.status,
                "retrieved_count": outcome.retrieved_count,
                "coverage": getattr(outcome, "coverage", None),
                "mode": getattr(outcome, "mode", None),
                "truncated": bool(getattr(outcome, "truncated", False)),
            },
        }
    )


@login_required
@require_http_methods(["POST"])
def avis_view(request, message_id):
    """Record « utile » (true) or « pas utile » (false) on one answer of the user."""
    message = Message.objects.filter(
        pk=message_id,
        role=Message.Role.ASSISTANT,
        conversation__user=request.user,
    ).first()
    if message is None:
        return JsonResponse({"error": "Answer not found.", "code": "message_not_found"}, status=404)
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _bad_request("Invalid JSON body.", "invalid_json")
    utile = payload.get("utile") if isinstance(payload, dict) else None
    if not isinstance(utile, bool):
        return _bad_request("Field 'utile' must be true or false.", "invalid_opinion")
    AvisReponse.objects.update_or_create(message=message, defaults={"utile": utile})
    return JsonResponse({"avis": "utile" if utile else "pas_utile"})
