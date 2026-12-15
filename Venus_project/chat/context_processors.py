from django.conf import settings

from .models import Conversation


def conversations_recentes(request):
    """Last conversations of the user, for the side list (lazy: one query when shown)."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        "vm_conversations_recentes": Conversation.objects.filter(
            user=user,
            updated_at__gte=settings.M2_CHAT_HISTORY_NOT_BEFORE,
        ).exclude(titre="").order_by("-updated_at")[:12],
    }
