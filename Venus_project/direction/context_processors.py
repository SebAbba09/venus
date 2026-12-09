from knowledge.access import (
    can_manage_decisions,
    can_manage_events,
    is_document_administrator,
)


def roles(request):
    """Navigation flags for the templates (links shown per role)."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        'vm_peut_gerer_decisions': can_manage_decisions(user),
        'vm_peut_gerer_evenements': can_manage_events(user),
        'vm_est_admin_documentaire': is_document_administrator(user),
    }
